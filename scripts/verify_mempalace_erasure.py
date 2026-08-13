"""Verify physical MemPalace erasure in an isolated temporary palace."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "memory" / "mempalace_bridge.py"


def bridge(python: Path, request: dict) -> dict:
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", encoding="utf-8", delete=False
    ) as handle:
        json.dump(request, handle, ensure_ascii=False)
        request_path = Path(handle.name)
    try:
        result = subprocess.run(
            [str(python), str(BRIDGE), "--request", str(request_path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    finally:
        request_path.unlink(missing_ok=True)
    lines = result.stdout.strip().splitlines()
    if not lines:
        raise RuntimeError(result.stderr.strip() or "MemPalace bridge returned no data")
    payload = json.loads(lines[-1])
    if result.returncode or not payload.get("ok"):
        raise RuntimeError(
            str(payload.get("error") or result.stderr.strip() or "MemPalace bridge failed")
        )
    return payload["result"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--python",
        type=Path,
        default=ROOT / ".mempalace-venv" / "Scripts" / "python.exe",
    )
    args = parser.parse_args()
    python = args.python.resolve()
    if not python.is_file():
        raise SystemExit(f"MemPalace Python not found: {python}")

    marker = f"erasure-{uuid4().hex}"
    source_file = f"{marker}.md"
    with tempfile.TemporaryDirectory(prefix="bigbox-erasure-proof-") as directory:
        palace = Path(directory) / "palace"
        seed = (
            "from mempalace.palace import get_collection;"
            "import sys;"
            "c=get_collection(palace_path=sys.argv[1],create=True);"
            "c.add(documents=['temporary erasure verification record'],"
            "ids=['drawer-proof'],metadatas=[{'source_file':sys.argv[2]}]);"
            "print(c.count());c.close()"
        )
        seeded = subprocess.run(
            [str(python), "-c", seed, str(palace), source_file],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        if seeded.stdout.strip() != "1":
            raise RuntimeError("Temporary palace seed did not create exactly one drawer")

        capabilities = bridge(
            python, {"operation": "capabilities", "palace_path": str(palace)}
        )
        if not capabilities.get("delete_supported"):
            raise RuntimeError("MemPalace backend does not support physical deletion")
        erased = bridge(
            python,
            {
                "operation": "erase",
                "palace_path": str(palace),
                "memory_id": marker,
                "source_files": [source_file],
            },
        )
        verify = (
            "from mempalace.palace import get_collection;"
            "import sys;"
            "c=get_collection(palace_path=sys.argv[1],create=False);"
            "print(len(c.get(where={'source_file':sys.argv[2]},include=[]).ids));"
            "c.close()"
        )
        remaining = subprocess.run(
            [str(python), "-c", verify, str(palace), source_file],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        ).stdout.strip()
        if remaining != "0" or erased.get("deleted") != 1:
            raise RuntimeError("Physical erasure verification failed")

        receipt = {
            "status": "verified",
            "backend": capabilities.get("backend"),
            "result_code": erased.get("result_code"),
            "deleted": erased.get("deleted"),
            "remaining": 0,
            "source_digest": hashlib.sha256(source_file.encode()).hexdigest(),
            "verified_at": datetime.now(UTC).isoformat(),
        }
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
