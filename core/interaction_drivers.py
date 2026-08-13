"""Built-in Browser/Computer driver plans, install pipeline, and gating.

Drivers are installed only through an explicit user action. Packages come from
a fixed, configured source (local package directory), are pinned to a version,
verified by SHA-256, unpacked safely (no path traversal), and swapped into
place atomically with rollback. Installed drivers are re-verified on demand so
post-install drift is detected before any session is resumed on top of them.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any

DRIVER_STATUSES = ("not_installed", "installing", "installed", "failed", "drifted")
LOCK_FILE_NAMES = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile")
BROWSER_DRIVER = "edge_cdp_attach"
COMPUTER_DRIVER = "windows_uia"


@dataclass(frozen=True, slots=True)
class DriverPlan:
    driver_id: str
    surface: str
    name: str
    package_mb: float
    extra_permissions: tuple[str, ...]
    offline_installable: bool
    evidence_capability: str
    is_default: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["extra_permissions"] = list(self.extra_permissions)
        return payload


def driver_plans() -> list[DriverPlan]:
    """Compare the installable driver options per surface."""
    return [
        DriverPlan(
            driver_id=BROWSER_DRIVER,
            surface="browser",
            name="系统浏览器 CDP 附加",
            package_mb=0.5,
            extra_permissions=("loopback_debug_port",),
            offline_installable=True,
            evidence_capability="observe→navigate/act 证据链 + 页面摘要哈希",
            is_default=True,
            summary=(
                "附加到用户已安装的 Edge/Chrome，只开放本机回环调试端口；"
                "不下载浏览器二进制，体积与额外权限最小。"
            ),
        ),
        DriverPlan(
            driver_id="webview2_runtime",
            surface="browser",
            name="WebView2 受控容器",
            package_mb=190.0,
            extra_permissions=("embedded_webview",),
            offline_installable=True,
            evidence_capability="observe→navigate/act 证据链 + 独立 profile 隔离",
            is_default=False,
            summary="使用本机 WebView2 运行时承载受控页面，离线引导包可安装。",
        ),
        DriverPlan(
            driver_id="playwright_bundle",
            surface="browser",
            name="Playwright 完整浏览器",
            package_mb=420.0,
            extra_permissions=("bundled_browser", "browser_download"),
            offline_installable=False,
            evidence_capability="完整自动化 API + 截图/快照哈希",
            is_default=False,
            summary="捆绑完整浏览器二进制，能力最全但体积最大且需联网下载。",
        ),
        DriverPlan(
            driver_id=COMPUTER_DRIVER,
            surface="computer",
            name="Windows UI Automation",
            package_mb=2.0,
            extra_permissions=("ui_automation", "foreground_window", "screenshot"),
            offline_installable=True,
            evidence_capability="前台窗口元数据 + 截图哈希证据",
            is_default=True,
            summary="仅 Windows；驱动明确安装后才开放桌面观察与操作。",
        ),
    ]


class DriverInstallError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).replace("\\", "/").encode())
        digest.update(_sha256_file(path).encode())
    return digest.hexdigest()


class DriverInstallManager:
    """State machine and filesystem pipeline for built-in interaction drivers."""

    def __init__(
        self,
        database: str | Path,
        *,
        install_root: str | Path,
        profile_root: str | Path | None = None,
        process_terminator: Callable[[str], list[str]] | None = None,
        plans: list[DriverPlan] | None = None,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.install_root = Path(install_root)
        self.install_root.mkdir(parents=True, exist_ok=True)
        self.profile_root = Path(profile_root) if profile_root is not None else None
        self._terminator = process_terminator
        self._plans = {plan.driver_id: plan for plan in (plans or driver_plans())}
        self._lock = RLock()
        self._connection = sqlite3.connect(self.database, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS interaction_drivers (
                    driver_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    version TEXT,
                    source TEXT,
                    sha256 TEXT,
                    fingerprint TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS interaction_driver_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            for plan in self._plans.values():
                self._connection.execute(
                    "INSERT OR IGNORE INTO interaction_drivers "
                    "(driver_id, status, updated_at) VALUES (?, 'not_installed', ?)",
                    (plan.driver_id, _utcnow()),
                )
            self._connection.execute(
                "INSERT OR REPLACE INTO interaction_driver_meta (key, value) "
                "VALUES ('plan_comparison', ?)",
                (
                    json.dumps(
                        {
                            "generated_at": _utcnow(),
                            "plans": [p.to_dict() for p in self._plans.values()],
                        },
                        ensure_ascii=False,
                    ),
                ),
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def plan(self, driver_id: str) -> DriverPlan:
        try:
            return self._plans[driver_id]
        except KeyError as exc:
            raise DriverInstallError("unknown_driver", f"Unknown driver: {driver_id}") from exc

    def plan_comparison(self) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM interaction_driver_meta WHERE key = 'plan_comparison'"
            ).fetchone()
        return json.loads(row["value"])

    def _row(self, driver_id: str) -> dict[str, Any]:
        self.plan(driver_id)
        row = self._connection.execute(
            "SELECT * FROM interaction_drivers WHERE driver_id = ?", (driver_id,)
        ).fetchone()
        return dict(row)

    def _write(self, driver_id: str, **fields: Any) -> None:
        fields["updated_at"] = _utcnow()
        assignments = ", ".join(f"{key} = :{key}" for key in fields)
        fields["driver_id"] = driver_id
        with self._lock, self._connection:
            self._connection.execute(
                f"UPDATE interaction_drivers SET {assignments} WHERE driver_id = :driver_id",
                fields,
            )

    def _state(self, row: dict[str, Any]) -> dict[str, Any]:
        plan = self._plans[row["driver_id"]]
        return {
            **plan.to_dict(),
            "status": row["status"],
            "installed_version": row["version"],
            "source": row["source"],
            "sha256": row["sha256"],
            "fingerprint": row["fingerprint"],
            "error": row["error"],
            "updated_at": row["updated_at"],
        }

    def state(self, driver_id: str) -> dict[str, Any]:
        with self._lock:
            return self._state(self._row(driver_id))

    def states(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM interaction_drivers ORDER BY driver_id"
            ).fetchall()
        return [self._state(dict(row)) for row in rows]

    def _target(self, driver_id: str) -> Path:
        return self.install_root / driver_id

    @staticmethod
    def _safe_extract(package: Path, staging: Path) -> None:
        staging_resolved = staging.resolve()
        with zipfile.ZipFile(package) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                if not name or name.endswith("/"):
                    continue
                candidate = (staging / name).resolve()
                if candidate != staging_resolved and staging_resolved not in candidate.parents:
                    raise DriverInstallError(
                        "unsafe_package_entry",
                        f"Package entry escapes the staging directory: {info.filename}",
                    )
            archive.extractall(staging)

    def _swap(self, staging: Path, target: Path) -> None:
        backup = target.with_name(f".{target.name}.backup")
        if backup.exists():
            shutil.rmtree(backup)
        moved = False
        try:
            if target.exists():
                target.rename(backup)
                moved = True
            staging.rename(target)
        except OSError as exc:
            if moved and not target.exists() and backup.exists():
                backup.rename(target)
            raise DriverInstallError(
                "install_swap_failed", f"Atomic install swap failed: {exc}"
            ) from exc
        shutil.rmtree(backup, ignore_errors=True)

    def install(
        self,
        driver_id: str,
        *,
        package_path: str | Path,
        sha256: str,
        version: str,
        source: str | None = None,
    ) -> dict[str, Any]:
        """Install a pinned, hash-verified package; roll back on any failure."""
        self.plan(driver_id)
        if not version.strip():
            raise DriverInstallError("version_required", "A pinned version is required")
        expected = sha256.strip().lower()
        if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise DriverInstallError("invalid_sha256", "sha256 must be 64 hex characters")
        with self._lock:
            previous = self._row(driver_id)
            if previous["status"] == "installing":
                raise DriverInstallError("install_in_progress", "Install already running")
            self._write(driver_id, status="installing", error=None)
            staging = self.install_root / f".staging-{driver_id}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True)
            try:
                package = Path(package_path)
                if not package.is_file():
                    raise DriverInstallError(
                        "package_missing", f"Package not found: {package}"
                    )
                if _sha256_file(package) != expected:
                    raise DriverInstallError(
                        "hash_mismatch", "Package SHA-256 does not match the pinned digest"
                    )
                self._safe_extract(package, staging)
                manifest_path = staging / "driver.json"
                if not manifest_path.is_file():
                    raise DriverInstallError(
                        "manifest_missing", "Package lacks a driver.json manifest"
                    )
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest.get("driver_id") != driver_id:
                    raise DriverInstallError(
                        "manifest_mismatch", "Manifest driver_id does not match"
                    )
                if str(manifest.get("version")) != version:
                    raise DriverInstallError(
                        "version_mismatch", "Manifest version does not match the pinned version"
                    )
                fingerprint = _fingerprint(staging)
                self._swap(staging, self._target(driver_id))
                self._write(
                    driver_id,
                    status="installed",
                    version=version,
                    source=source or str(package),
                    sha256=expected,
                    fingerprint=fingerprint,
                    error=None,
                )
            except Exception as exc:
                shutil.rmtree(staging, ignore_errors=True)
                code = exc.code if isinstance(exc, DriverInstallError) else "install_failed"
                message = str(exc)
                if previous["status"] == "installed" and self._target(driver_id).exists():
                    # Roll back: the previous working installation stays authoritative.
                    self._write(
                        driver_id,
                        status="installed",
                        version=previous["version"],
                        source=previous["source"],
                        sha256=previous["sha256"],
                        fingerprint=previous["fingerprint"],
                        error=message,
                    )
                else:
                    self._write(
                        driver_id,
                        status="failed",
                        version=None,
                        source=None,
                        sha256=None,
                        fingerprint=None,
                        error=message,
                    )
                if isinstance(exc, DriverInstallError):
                    raise
                raise DriverInstallError(code, message) from exc
        return self.state(driver_id)

    def verify(self, driver_id: str) -> dict[str, Any]:
        """Re-hash the installed tree; flip installed<->drifted accordingly."""
        with self._lock:
            row = self._row(driver_id)
            if row["status"] not in {"installed", "drifted"}:
                return self._state(row)
            target = self._target(driver_id)
            if not target.is_dir():
                self._write(driver_id, status="drifted", error="install directory missing")
            elif _fingerprint(target) != row["fingerprint"]:
                self._write(driver_id, status="drifted", error="install fingerprint mismatch")
            else:
                self._write(driver_id, status="installed", error=None)
        return self.state(driver_id)

    def _clean_profile_locks(self) -> list[str]:
        removed: list[str] = []
        if self.profile_root is None or not self.profile_root.is_dir():
            return removed
        for name in LOCK_FILE_NAMES:
            for lock in self.profile_root.rglob(name):
                lock.unlink(missing_ok=True)
                removed.append(lock.name)
        return removed

    def uninstall(self, driver_id: str) -> dict[str, Any]:
        """Terminate processes, remove the install tree, and clear lock files."""
        self.plan(driver_id)
        with self._lock:
            row = self._row(driver_id)
            if row["status"] == "installing":
                raise DriverInstallError("install_in_progress", "Install already running")
            terminated: list[str] = []
            if self._terminator is not None:
                try:
                    terminated = list(self._terminator(driver_id))
                except Exception as exc:
                    self._write(driver_id, error=f"process termination failed: {exc}")
                    raise DriverInstallError(
                        "process_termination_failed",
                        f"Could not terminate driver processes: {exc}",
                    ) from exc
            target = self._target(driver_id)
            if target.exists():
                try:
                    shutil.rmtree(target)
                except OSError as exc:
                    self._write(driver_id, error=f"uninstall failed: {exc}")
                    raise DriverInstallError(
                        "uninstall_failed", f"Could not remove {target}: {exc}"
                    ) from exc
            locks = self._clean_profile_locks()
            self._write(
                driver_id,
                status="not_installed",
                version=None,
                source=None,
                sha256=None,
                fingerprint=None,
                error=None,
            )
        state = self.state(driver_id)
        state["terminated_processes"] = terminated
        state["removed_lock_files"] = locks
        return state


def computer_use_status(
    manager: DriverInstallManager, *, platform: str | None = None
) -> dict[str, Any]:
    """Gate Computer Use behind Windows plus an explicitly installed driver."""
    platform = platform or sys.platform
    is_windows = platform.startswith("win")
    driver = manager.state(COMPUTER_DRIVER)
    installed = driver["status"] == "installed"
    reasons: list[str] = []
    if not is_windows:
        reasons.append("requires_windows")
    if not installed:
        reasons.append("driver_not_installed")
    return {
        "available": is_windows and installed,
        "platform": platform,
        "driver": driver,
        "reasons": reasons,
        "permission_scope": ["ui_automation", "foreground_window", "screenshot"],
        "evidence": "observe→act 证据链；截图只以哈希留存，不保存图像内容",
        "notice": (
            "Computer Use 只作用于前台窗口；每次操作前必须重新观察，"
            "所有键鼠动作仍逐条走审批链，知知不会静默控制桌面。"
        ),
    }
