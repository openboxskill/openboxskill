"""Validate, persist, and extract user-supplied chat attachments."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

# openpyxl imports NumPy when available. OpenBLAS otherwise creates a worker
# pool sized to the host CPU and can reserve hundreds of MiB in this long-lived
# desktop process. Preserve an explicit operator setting, but keep the personal
# desktop default intentionally small.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

DOCUMENT_EXTENSIONS = {
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac"}
ALLOWED_EXTENSIONS = (
    DOCUMENT_EXTENSIONS | IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
)


class AttachmentStore:
    """Store attachments under an opaque ID and produce model-ready context."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_file_bytes: int = 500 * 1024 * 1024,
    ) -> None:
        self.root = Path(root).resolve()
        self.max_file_bytes = max_file_bytes

    def save(self, filename: str, content_type: str, data_base64: str) -> dict[str, Any]:
        """Validate and persist one base64-encoded browser upload."""
        safe_name = Path(filename).name
        suffix = Path(safe_name).suffix.casefold()
        if not safe_name or suffix not in ALLOWED_EXTENSIONS:
            raise ValueError(f"Unsupported attachment type: {suffix or 'unknown'}")
        try:
            content = base64.b64decode(data_base64, validate=True)
        except ValueError as exc:
            raise ValueError("Invalid base64 attachment") from exc
        if not content or len(content) > self.max_file_bytes:
            raise ValueError("Attachment is empty or exceeds 500 MB")

        return self._persist(safe_name, content_type, len(content), content=content)

    def save_path(
        self,
        filename: str,
        content_type: str,
        source: str | Path,
    ) -> dict[str, Any]:
        """Stream-copy one already decrypted, trusted local connector upload."""
        source_path = Path(source).resolve()
        safe_name = Path(filename).name
        suffix = Path(safe_name).suffix.casefold()
        if not source_path.is_file():
            raise ValueError("Local attachment source was not found")
        if not safe_name or suffix not in ALLOWED_EXTENSIONS:
            raise ValueError(f"Unsupported attachment type: {suffix or 'unknown'}")
        size = source_path.stat().st_size
        if not size or size > self.max_file_bytes:
            raise ValueError("Attachment is empty or exceeds 500 MB")
        return self._persist(
            safe_name,
            content_type,
            size,
            source_path=source_path,
        )

    def _persist(
        self,
        safe_name: str,
        content_type: str,
        size: int,
        *,
        content: bytes | None = None,
        source_path: Path | None = None,
    ) -> dict[str, Any]:
        suffix = Path(safe_name).suffix.casefold()

        attachment_id = uuid4().hex
        directory = self.root / attachment_id
        directory.mkdir(parents=True, exist_ok=False)
        path = directory / f"source{suffix}"
        if source_path is not None:
            with source_path.open("rb") as incoming, path.open("wb") as outgoing:
                shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
        elif content is not None:
            path.write_bytes(content)
        else:
            raise TypeError("Attachment content is required")
        kind = (
            "image"
            if suffix in IMAGE_EXTENSIONS
            else "video"
            if suffix in VIDEO_EXTENSIONS
            else "audio"
            if suffix in AUDIO_EXTENSIONS
            else "document"
        )
        metadata = {
            "id": attachment_id,
            "name": safe_name,
            "content_type": content_type
            or mimetypes.guess_type(safe_name)[0]
            or "application/octet-stream",
            "size": size,
            "kind": kind,
            "path": path.name,
        }
        (directory / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False),
            encoding="utf-8",
        )
        return {key: metadata[key] for key in ("id", "name", "size", "kind")}

    def prepare(self, attachment_ids: list[str]) -> dict[str, Any]:
        """Build extracted text and image data URLs for a model request."""
        text_parts: list[str] = []
        images: list[dict[str, str]] = []
        names: list[str] = []
        for attachment_id in attachment_ids[:8]:
            metadata, path = self._load(attachment_id)
            names.append(metadata["name"])
            kind = metadata["kind"]
            if kind == "document":
                extracted = self._extract_document(path)
                text_parts.append(
                    f"\n[附件：{metadata['name']}]\n{extracted[:60_000]}"
                )
            elif kind == "image":
                images.append(self._image_block(path))
            elif kind == "video":
                frames = self._extract_video_frames(path)
                text_parts.append(
                    f"\n[视频附件：{metadata['name']}，已抽取 {len(frames)} 个关键帧]"
                )
                images.extend(self._image_block(frame) for frame in frames)
            elif kind == "audio":
                text_parts.append(
                    f"\n[音频附件：{metadata['name']}，文件已安全保存；"
                    "按住说话产生的语音会直接转成文本处理。]"
                )
        return {"text": "\n".join(text_parts), "images": images[:8], "names": names}

    def content(self, attachment_id: str) -> tuple[dict[str, Any], Path]:
        """Return validated metadata and content for local authenticated UI display."""
        return self._load(attachment_id)

    def _load(self, attachment_id: str) -> tuple[dict[str, Any], Path]:
        if not attachment_id.isalnum() or len(attachment_id) != 32:
            raise ValueError("Invalid attachment id")
        directory = (self.root / attachment_id).resolve()
        if directory.parent != self.root or not directory.is_dir():
            raise ValueError("Attachment not found")
        metadata = json.loads(
            (directory / "metadata.json").read_text(encoding="utf-8")
        )
        path = (directory / metadata["path"]).resolve()
        if path.parent != directory or not path.is_file():
            raise ValueError("Attachment file is invalid")
        return metadata, path

    @staticmethod
    def _image_block(path: Path) -> dict[str, str]:
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode()
        return {"url": f"data:{mime};base64,{encoded}", "name": path.name}

    @staticmethod
    def _extract_document(path: Path) -> str:
        suffix = path.suffix.casefold()
        if suffix in {".txt", ".md", ".csv", ".json", ".yaml", ".yml"}:
            return path.read_text(encoding="utf-8", errors="replace")
        if suffix == ".pdf":
            from pypdf import PdfReader

            return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
        if suffix == ".docx":
            from docx import Document

            return "\n".join(paragraph.text for paragraph in Document(path).paragraphs)
        if suffix == ".xlsx":
            from openpyxl import load_workbook

            workbook = load_workbook(path, read_only=True, data_only=True)
            lines = []
            for sheet in workbook.worksheets:
                lines.append(f"# Sheet: {sheet.title}")
                lines.extend(
                    "\t".join("" if value is None else str(value) for value in row)
                    for row in sheet.iter_rows(values_only=True)
                )
            return "\n".join(lines)
        if suffix == ".pptx":
            from pptx import Presentation

            presentation = Presentation(path)
            return "\n".join(
                shape.text
                for slide in presentation.slides
                for shape in slide.shapes
                if hasattr(shape, "text") and shape.text
            )
        return ""

    @staticmethod
    def _extract_video_frames(path: Path) -> list[Path]:
        output_pattern = path.parent / "frame-%02d.jpg"
        completed = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-vf",
                "fps=1/10,scale=1280:-2",
                "-frames:v",
                "6",
                str(output_pattern),
            ],
            capture_output=True,
            text=True,
            timeout=90,
            shell=False,
            check=False,
        )
        if completed.returncode != 0:
            raise ValueError("Video frame extraction failed")
        return sorted(path.parent.glob("frame-*.jpg"))
