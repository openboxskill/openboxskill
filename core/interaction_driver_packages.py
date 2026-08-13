"""Build and install the real built-in driver packages from repo payloads.

The default Browser/Computer drivers are repo-defined helpers (see
``tools/driver_payloads/<driver_id>/``): the browser driver launches the user's
installed Edge/Chrome with a loopback-only DevTools port, the computer driver
observes the foreground window via ctypes. This module zips those payloads into
deterministic, version-pinned packages whose SHA-256 is stable across rebuilds,
so installation through :class:`DriverInstallManager` is fully hash-verified.

CLI (real install on this machine)::

    python -m core.interaction_driver_packages build edge_cdp_attach --out DIR
    python -m core.interaction_driver_packages install edge_cdp_attach --memory memory/data
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

from core.interaction_drivers import (
    BROWSER_DRIVER,
    COMPUTER_DRIVER,
    DriverInstallManager,
)

PAYLOAD_ROOT = Path(__file__).resolve().parents[1] / "tools" / "driver_payloads"

BUILTIN_PACKAGES: dict[str, dict[str, str]] = {
    BROWSER_DRIVER: {"version": "1.0.0", "entrypoint": "helper/cdp_attach.py"},
    COMPUTER_DRIVER: {"version": "1.0.0", "entrypoint": "helper/uia_helper.py"},
}

_FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


class PackageBuildError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _known(driver_id: str) -> dict[str, str]:
    try:
        return BUILTIN_PACKAGES[driver_id]
    except KeyError as exc:
        raise PackageBuildError(
            "no_builtin_payload",
            f"No repo-defined payload for driver {driver_id!r}; "
            f"built-in payloads exist for {sorted(BUILTIN_PACKAGES)}",
        ) from exc


def builtin_package_version(driver_id: str) -> str:
    return _known(driver_id)["version"]


def builtin_package_entrypoint(driver_id: str) -> str:
    return _known(driver_id)["entrypoint"]


def build_builtin_package(
    driver_id: str,
    *,
    output_dir: str | Path,
    version: str | None = None,
) -> tuple[Path, str]:
    """Zip the repo payload into a deterministic package; return (path, sha256)."""
    spec = _known(driver_id)
    version = version or spec["version"]
    payload_root = PAYLOAD_ROOT / driver_id
    if not payload_root.is_dir():
        raise PackageBuildError("payload_missing", f"No payload directory: {payload_root}")
    files = sorted(path for path in payload_root.rglob("*") if path.is_file())
    if not files:
        raise PackageBuildError("payload_empty", f"Payload directory is empty: {payload_root}")
    entrypoint = spec["entrypoint"]
    if not any(path.relative_to(payload_root).as_posix() == entrypoint for path in files):
        raise PackageBuildError(
            "entrypoint_missing", f"Payload lacks the declared entrypoint {entrypoint}"
        )
    manifest = {
        "driver_id": driver_id,
        "version": version,
        "entrypoint": entrypoint,
        "source": "repo-payload",
    }
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    package = output / f"{driver_id}-{version}.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("driver.json", date_time=_FIXED_ZIP_DATE)
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, json.dumps(manifest, ensure_ascii=False, indent=2))
        for path in files:
            relative = path.relative_to(payload_root).as_posix()
            info = zipfile.ZipInfo(relative, date_time=_FIXED_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    return package, digest


def install_builtin_driver(
    driver_id: str,
    *,
    memory_dir: str | Path,
    package_root: str | Path | None = None,
) -> dict:
    """Build the repo payload and install it through the real manager pipeline."""
    memory = Path(memory_dir)
    root = Path(package_root) if package_root is not None else memory / "driver_packages"
    package, digest = build_builtin_package(driver_id, output_dir=root)
    manager = DriverInstallManager(
        memory / "interaction_drivers.sqlite",
        install_root=memory / "drivers",
        profile_root=memory / "interaction_profiles",
    )
    try:
        return manager.install(
            driver_id,
            package_path=package,
            sha256=digest,
            version=builtin_package_version(driver_id),
            source=str(package),
        )
    finally:
        manager.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("driver_id", choices=sorted(BUILTIN_PACKAGES))
    build.add_argument("--out", required=True)
    install = commands.add_parser("install")
    install.add_argument("driver_id", choices=sorted(BUILTIN_PACKAGES))
    install.add_argument("--memory", required=True)
    install.add_argument("--package-root", default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            package, digest = build_builtin_package(args.driver_id, output_dir=args.out)
            payload = {
                "package": str(package),
                "sha256": digest,
                "version": builtin_package_version(args.driver_id),
            }
        else:
            payload = install_builtin_driver(
                args.driver_id, memory_dir=args.memory, package_root=args.package_root
            )
    except PackageBuildError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=True))
        return 1
    print(json.dumps(payload, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
