# -*- mode: python ; coding: utf-8 -*-

import re
from pathlib import Path

from config.version import APP_VERSION

artifact_name = f"Bigbox-AI-Agent-{APP_VERSION}"

# `/api/knowledge-notes` writes private runtime notes into the curated knowledge
# root; they are gitignored and must never ship in the release package.
_PRIVATE_NOTE = re.compile(r"^\d{8}T\d{12,14}Z-.+")


def _knowledge_datas():
    root = Path("memory/knowledge")
    entries = []
    for path in root.rglob("*"):
        if path.is_file() and not _PRIVATE_NOTE.match(path.name):
            entries.append((str(path), str(path.parent)))
    return entries


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[
        (".env.example", "."),
        ("pyproject.toml", "."),
        ("README.md", "."),
        ("creative_agent.md", "."),
        ("knowledge_agent.md", "."),
        *_knowledge_datas(),
        ("memory\\mempalace_bridge.py", "memory"),
        ("soul.md", "."),
        ("web\\static", "web\\static"),
        ("work_agent.md", "."),
        ("workflows\\tasks.yaml", "workflows"),
        ("release-assets\\首次启动说明.txt", "."),
    ],
    hiddenimports=[
        "webview",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "uvicorn.lifespan.on",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.websockets_impl",
        "tiktoken_ext.openai_public",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "IPython",
        "jupyter",
        "matplotlib",
        "numba",
        "numpy",
        "pandas",
        "pyarrow",
        "pytest",
        "ruff",
        "scipy",
        "torch",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=artifact_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=artifact_name,
)
