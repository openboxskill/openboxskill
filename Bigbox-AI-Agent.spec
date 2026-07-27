# -*- mode: python ; coding: utf-8 -*-

from config.version import APP_VERSION

artifact_name = f"Bigbox-AI-Agent-{APP_VERSION}"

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
        ("memory\\knowledge", "memory\\knowledge"),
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
