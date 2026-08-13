"""JSON bridge executed by the isolated MemPalace Python environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

# Direct execution places this directory first on sys.path, where memory.py can
# shadow a package named memory. Resolve imports from the project parent.
if __package__ in {None, ""}:
    bridge_directory = Path(__file__).resolve().parent
    sys.path = [
        item
        for item in sys.path
        if Path(item or ".").resolve() != bridge_directory
    ]
    sys.path.insert(0, str(bridge_directory.parent))


def execute(request: dict[str, Any]) -> dict[str, Any]:
    """Execute one MemoryStack operation and return JSON-safe data."""
    from mempalace.layers import MemoryStack

    stack = MemoryStack(palace_path=request.get("palace_path"))
    operation = request["operation"]
    if operation == "status":
        return {"ok": True, "result": stack.status()}
    if operation == "wake_up":
        return {
            "ok": True,
            "result": stack.wake_up(wing=request.get("wing")),
        }
    if operation == "search":
        from mempalace.config import MempalaceConfig
        from mempalace.searcher import search_memories

        palace_path = request.get("palace_path") or str(MempalaceConfig().palace_path)
        response = search_memories(
            query=request["query"],
            palace_path=palace_path,
            wing=request.get("wing"),
            room=request.get("room"),
            n_results=request.get("limit", 5),
        )
        if error := response.get("error"):
            raise RuntimeError(error)
        return {"ok": True, "result": response.get("results", [])}
    if operation == "capabilities":
        return {"ok": True, "result": _capabilities(request.get("palace_path"))}
    if operation == "erase":
        return {"ok": True, "result": _erase(request)}
    raise ValueError(f"Unsupported operation: {operation}")


_MISSING_PALACE_MARKERS = (
    "PalaceNotFoundError",
    "CollectionNotInitializedError",
    "does not exist",
    "no such collection",
)


def _is_missing_palace(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}"
    return any(marker in text for marker in _MISSING_PALACE_MARKERS)


def _locate_collection(palace_path: str | None):
    """Open the configured palace collection without creating it."""
    from mempalace.config import MempalaceConfig
    from mempalace.palace import get_collection

    path = palace_path or str(MempalaceConfig().palace_path)
    return path, get_collection(palace_path=path, create=False)


def _capabilities(palace_path: str | None) -> dict[str, Any]:
    """Report whether physical drawer deletion is verifiably available."""
    from mempalace.config import MempalaceConfig, get_configured_collection_name
    from mempalace.palace import get_backend_for_palace

    path = palace_path or str(MempalaceConfig().palace_path)
    backend = get_backend_for_palace(path)
    result: dict[str, Any] = {
        "palace_path": path,
        "collection_name": get_configured_collection_name(),
        "backend": getattr(backend, "name", type(backend).__name__),
        "collection_available": False,
        "delete_supported": False,
        "verified": False,
        "status": "unsupported",
    }
    try:
        _, collection = _locate_collection(path)
    except Exception as exc:
        if not _is_missing_palace(exc):
            raise
        # Every in-tree backend collection implements the abstract
        # BaseCollection.delete() contract, so an uninitialized palace is
        # erasable-in-principle; the erase itself then completes as not_found.
        result["delete_supported"] = True
        result["status"] = "supported"
        return result
    result["collection_available"] = True
    result["delete_supported"] = callable(getattr(collection, "delete", None))
    result["verified"] = result["delete_supported"]
    result["status"] = "supported" if result["delete_supported"] else "unsupported"
    return result


def _matching_drawer_ids(collection: Any, source_file: str) -> list[str]:
    """Page through drawer IDs whose source_file metadata matches exactly."""
    ids: list[str] = []
    offset = 0
    while True:
        batch = collection.get(
            where={"source_file": source_file},
            include=[],
            limit=1000,
            offset=offset,
        )
        batch_ids = list(batch.get("ids") or [])
        ids.extend(str(item) for item in batch_ids)
        if len(batch_ids) < 1000:
            return ids
        offset += len(batch_ids)


def _erase(request: dict[str, Any]) -> dict[str, Any]:
    """Physically delete every drawer mined from the given source files."""
    memory_id = str(request["memory_id"])
    source_files = [str(item) for item in request.get("source_files") or []]
    digest = hashlib.sha256(memory_id.encode())
    for source_file in sorted(source_files):
        digest.update(source_file.encode())
    if not source_files:
        return {
            "memory_id": memory_id,
            "result_code": "not_found",
            "deleted": 0,
            "files": [],
            "ids_digest": digest.hexdigest(),
        }
    try:
        _, collection = _locate_collection(request.get("palace_path"))
    except Exception as exc:
        if not _is_missing_palace(exc):
            raise
        return {
            "memory_id": memory_id,
            "result_code": "not_found",
            "deleted": 0,
            "files": [
                {"source_file": item, "deleted": 0} for item in source_files
            ],
            "ids_digest": digest.hexdigest(),
        }
    if not callable(getattr(collection, "delete", None)):
        raise RuntimeError(  # noqa: TRY004 - capability absence is not a type error
            "MemPalace backend does not support physical deletion"
        )
    deleted = 0
    files: list[dict[str, Any]] = []
    for source_file in source_files:
        ids = _matching_drawer_ids(collection, source_file)
        if ids:
            collection.delete(where={"source_file": source_file})
        for drawer_id in sorted(ids):
            digest.update(drawer_id.encode())
        deleted += len(ids)
        files.append({"source_file": source_file, "deleted": len(ids)})
    return {
        "memory_id": memory_id,
        "result_code": "deleted" if deleted else "not_found",
        "deleted": deleted,
        "files": files,
        "ids_digest": digest.hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, help="Path to a JSON request")
    args = parser.parse_args()
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    try:
        response = execute(request)
    except Exception as exc:  # noqa: BLE001 - bridge must serialize dependency failures
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    # ASCII-safe transport avoids Windows pipe code-page disagreements. JSON
    # decoding restores the original Unicode text in the Bigbox process.
    print(json.dumps(response, ensure_ascii=True))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
