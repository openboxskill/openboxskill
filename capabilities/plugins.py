"""Codex-manifest-compatible plugin discovery, trust, and local installation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from base64 import b64decode
from binascii import Error as Base64Error
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from capabilities.org_plugin_policy import (
    empty_effective_policy,
    plugin_org_decision,
)

MAX_PLUGINS = 200
MAX_SCAN_DIRECTORIES = 5_000
MAX_PLUGIN_ENTRIES = 10_000
MAX_PLUGIN_FILES = 2_000
MAX_PLUGIN_BYTES = 100 * 1024 * 1024
MAX_COMPONENT_BYTES = 2 * 1024 * 1024
SIGNATURE_FILE = ".plugin-signature.json"


class PluginError(RuntimeError):
    pass


class PluginManager:
    def __init__(
        self,
        database: str | Path,
        *,
        discovery_roots: list[str | Path],
        managed_root: str | Path,
        allowed_source_roots: list[str | Path],
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.discovery_roots = [Path(item).expanduser().resolve() for item in discovery_roots]
        self.managed_root = Path(managed_root).expanduser().resolve()
        self.managed_root.mkdir(parents=True, exist_ok=True)
        self.allowed_source_roots = [
            Path(item).expanduser().resolve() for item in allowed_source_roots
        ]
        # Optional organization plugin policy provider (task 09); when set it
        # can only tighten local trust decisions, never widen them.
        self.org_policy_provider: Any = None
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS plugin_state (
                    plugin_id TEXT PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    trusted_fingerprint TEXT,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    managed INTEGER NOT NULL DEFAULT 0,
                    removed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS plugin_events (
                    event_id TEXT PRIMARY KEY,
                    plugin_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    fingerprint TEXT,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plugin_publishers (
                    key_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    public_key TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS plugin_sources (
                    plugin_id TEXT PRIMARY KEY,
                    marketplace TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_locator TEXT NOT NULL,
                    resolved_revision TEXT NOT NULL,
                    integrity TEXT NOT NULL,
                    installed_at TEXT NOT NULL
                );
                """
            )
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(plugin_state)")
            }
            if "trust_method" not in columns:
                connection.execute("ALTER TABLE plugin_state ADD COLUMN trust_method TEXT")
            if "trusted_key_id" not in columns:
                connection.execute("ALTER TABLE plugin_state ADD COLUMN trusted_key_id TEXT")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def set_org_policy_provider(self, provider: Any) -> None:
        """Install a zero-arg callable returning the effective org plugin policy."""
        self.org_policy_provider = provider

    def _org_policy(self) -> dict[str, Any]:
        if self.org_policy_provider is None:
            return empty_effective_policy()
        policy = self.org_policy_provider()
        return policy if isinstance(policy, dict) else empty_effective_policy()

    def discover(self) -> list[dict[str, Any]]:
        manifests = []
        seen = set()
        org_policy = self._org_policy()
        for root in [*self.discovery_roots, self.managed_root]:
            if not root.is_dir():
                continue
            for manifest in self._manifest_paths(root):
                plugin_root = manifest.parent.parent.resolve()
                key = str(plugin_root).casefold()
                if key in seen:
                    continue
                seen.add(key)
                try:
                    manifests.append(
                        self._plugin(plugin_root, manifest, org_policy=org_policy)
                    )
                except (OSError, ValueError, json.JSONDecodeError, PluginError):
                    continue
                if len(manifests) >= MAX_PLUGINS:
                    break
            if len(manifests) >= MAX_PLUGINS:
                break
        return sorted(manifests, key=lambda item: (item["name"].casefold(), item["path"]))

    def get(self, plugin_id: str) -> dict[str, Any]:
        for plugin in self.discover():
            if plugin["id"] == plugin_id:
                return plugin
        raise KeyError(plugin_id)

    def fingerprint_path(self, plugin_root: str | Path) -> str:
        """Recompute one plugin content fingerprint without scanning unrelated plugins."""
        return self._fingerprint(Path(plugin_root).expanduser().resolve())

    def set_trusted(
        self, plugin_id: str, trusted: bool, *, method: str = "manual"
    ) -> dict[str, Any]:
        plugin = self.get(plugin_id)
        if method not in {"manual", "publisher"}:
            raise PluginError("Unsupported plugin trust method")
        if trusted and method == "publisher" and plugin["signature_status"] != "verified":
            raise PluginError("Plugin publisher signature is not verified")
        if trusted:
            self._org_gate(plugin)
        fingerprint = plugin["fingerprint"] if trusted else None
        trusted_key_id = (
            plugin.get("signature_key_id")
            if trusted and method == "publisher"
            else None
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO plugin_state
                    (plugin_id, path, trusted_fingerprint, enabled, managed,
                     trust_method, trusted_key_id)
                VALUES (?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    path=excluded.path,
                    trusted_fingerprint=excluded.trusted_fingerprint,
                    enabled=CASE WHEN excluded.trusted_fingerprint IS NULL THEN 0 ELSE enabled END,
                    managed=excluded.managed,
                    trust_method=excluded.trust_method,
                    trusted_key_id=excluded.trusted_key_id,
                    removed_at=NULL
                """,
                (
                    plugin_id,
                    plugin["path"],
                    fingerprint,
                    int(plugin["managed"]),
                    method if trusted else None,
                    trusted_key_id,
                ),
            )
            self._event(
                connection,
                plugin_id,
                ("trust_publisher" if method == "publisher" else "trust")
                if trusted
                else "untrust",
                fingerprint,
                plugin["source"],
            )
        return self.get(plugin_id)

    def add_publisher(self, label: str, public_key: str) -> dict[str, Any]:
        raw = self._decode_public_key(public_key)
        key_id = hashlib.sha256(raw).hexdigest()[:24]
        clean_label = str(label).strip()
        if not clean_label or len(clean_label) > 120:
            raise PluginError("Publisher label is required and must be bounded")
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO plugin_publishers "
                "(key_id, label, public_key, enabled, created_at, revoked_at) "
                "VALUES (?, ?, ?, 1, ?, NULL) "
                "ON CONFLICT(key_id) DO UPDATE SET label=excluded.label, "
                "public_key=excluded.public_key, enabled=1, revoked_at=NULL",
                (key_id, clean_label, public_key.strip(), self._now()),
            )
            self._event(connection, f"publisher:{key_id}", "publisher_add", None, "local")
        return self.publisher(key_id)

    def revoke_publisher(self, key_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE plugin_publishers SET enabled=0, revoked_at=? "
                "WHERE key_id=? AND enabled=1",
                (self._now(), key_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(key_id)
            self._event(connection, f"publisher:{key_id}", "publisher_revoke", None, "local")
        return self.publisher(key_id)

    def publisher(self, key_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT key_id, label, enabled, created_at, revoked_at "
                "FROM plugin_publishers WHERE key_id=?", (key_id,)
            ).fetchone()
        if row is None:
            raise KeyError(key_id)
        return dict(row)

    def publishers(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key_id, label, enabled, created_at, revoked_at "
                "FROM plugin_publishers ORDER BY created_at, key_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        plugin = self.get(plugin_id)
        if enabled and plugin["trust_status"] != "trusted":
            raise PluginError("Plugin must be trusted at its current fingerprint before enabling")
        if enabled:
            self._org_gate(plugin)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE plugin_state SET enabled = ? WHERE plugin_id = ?",
                (int(enabled), plugin_id),
            )
            if cursor.rowcount != 1:
                raise PluginError("Plugin trust state is missing")
            self._event(
                connection,
                plugin_id,
                "enable" if enabled else "disable",
                plugin["fingerprint"],
                plugin["source"],
            )
        return self.get(plugin_id)

    def _org_gate(self, plugin: dict[str, Any]) -> None:
        """Fail closed on organization transitions; org policy only tightens."""
        policy = self._org_policy()
        if policy["new_trust_blocked"]:
            raise PluginError(
                "Organization policy is not currently verified; "
                "new plugin trust is blocked"
            )
        allowed, reason = plugin_org_decision(policy, plugin)
        if not allowed:
            raise PluginError(f"Organization policy denies this plugin ({reason})")

    def install(self, source: str | Path) -> dict[str, Any]:
        source_root = Path(source).expanduser().resolve()
        if not any(
            source_root == root or root in source_root.parents
            for root in self.allowed_source_roots
        ):
            raise PermissionError("Plugin source is outside authorized roots")
        manifest = source_root / ".codex-plugin" / "plugin.json"
        if not manifest.is_file():
            raise PluginError("Plugin source requires .codex-plugin/plugin.json")
        plugin = self._plugin(source_root, manifest, state=False)
        self._validate_tree(source_root)
        slug = re.sub(r"[^a-z0-9._-]+", "-", plugin["name"].casefold()).strip("-.")
        if not slug:
            raise PluginError("Plugin name cannot form a safe install directory")
        version_slug = re.sub(
            r"[^a-z0-9._-]+", "-", plugin["version"].casefold()
        ).strip("-.")
        if not version_slug:
            raise PluginError("Plugin version cannot form a safe install directory")
        target = (self.managed_root / f"{slug}-{version_slug}").resolve()
        return self._install_copy(source_root, target, source_receipt=None)

    def install_staged(
        self, source: str | Path, receipt: dict[str, str]
    ) -> dict[str, Any]:
        source_root = Path(source).resolve()
        manifest = source_root / ".codex-plugin" / "plugin.json"
        if not manifest.is_file():
            raise PluginError("Marketplace plugin requires .codex-plugin/plugin.json")
        plugin = self._plugin(source_root, manifest, state=False)
        self._validate_tree(source_root)
        slug = re.sub(r"[^a-z0-9._-]+", "-", plugin["name"].casefold()).strip("-.")
        version_slug = re.sub(
            r"[^a-z0-9._-]+", "-", plugin["version"].casefold()
        ).strip("-.")
        receipt_identity = {
            key: str(receipt.get(key) or "")
            for key in (
                "marketplace",
                "source_type",
                "source_locator",
                "resolved_revision",
                "integrity",
            )
        }
        if not slug or not version_slug or not all(receipt_identity.values()):
            raise PluginError("Marketplace plugin identity cannot form a safe install directory")
        provenance_slug = hashlib.sha256(
            json.dumps(receipt_identity, sort_keys=True).encode()
        ).hexdigest()[:24]
        target = (
            self.managed_root / f"{slug}-{version_slug}-{provenance_slug}"
        ).resolve()
        if target.is_dir():
            existing_manifest = target / ".codex-plugin" / "plugin.json"
            existing = self._plugin(target, existing_manifest)
            existing_receipt = existing.get("source_receipt") or {}
            same_receipt = all(
                existing_receipt.get(key) == value
                for key, value in receipt_identity.items()
            )
            if same_receipt and existing["fingerprint"] == plugin["fingerprint"]:
                return existing
            if same_receipt:
                raise PluginError(
                    "Marketplace install target was modified after installation"
                )
            raise PluginError("Marketplace install target already exists with different provenance")
        return self._install_copy(source_root, target, source_receipt=receipt)

    def _install_copy(
        self,
        source_root: Path,
        target: Path,
        *,
        source_receipt: dict[str, str] | None,
    ) -> dict[str, Any]:
        if target == self.managed_root or self.managed_root not in target.parents:
            raise PluginError("Plugin install target escapes managed root")
        if target.exists():
            raise PluginError("Plugin install target already exists")
        temporary = (self.managed_root / f".install-{uuid4().hex}").resolve()
        if self.managed_root not in temporary.parents:
            raise PluginError("Plugin temporary target escapes managed root")
        try:
            shutil.copytree(source_root, temporary, symlinks=False)
            self._validate_tree(temporary)
            installed_manifest = temporary / ".codex-plugin" / "plugin.json"
            self._plugin(temporary, installed_manifest, state=False)
            temporary.replace(target)
        except Exception:
            if temporary.is_dir() and self.managed_root in temporary.parents:
                shutil.rmtree(temporary)
            raise
        installed_manifest = target / ".codex-plugin" / "plugin.json"
        installed = self._plugin(target, installed_manifest, state=False)
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO plugin_state "
                "(plugin_id, path, trusted_fingerprint, enabled, managed, removed_at) "
                "VALUES (?, ?, NULL, 0, 1, NULL)",
                (installed["id"], installed["path"]),
            )
            self._event(
                connection,
                installed["id"],
                "install",
                installed["fingerprint"],
                "bigbox_managed",
            )
            if source_receipt is not None:
                connection.execute(
                    "INSERT OR REPLACE INTO plugin_sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        installed["id"],
                        source_receipt["marketplace"],
                        source_receipt["source_type"],
                        source_receipt["source_locator"],
                        source_receipt["resolved_revision"],
                        source_receipt["integrity"],
                        self._now(),
                    ),
                )
                self._event(
                    connection,
                    installed["id"],
                    "install_marketplace",
                    installed["fingerprint"],
                    source_receipt["source_type"],
                )
        return self.get(installed["id"])

    def remove(self, plugin_id: str) -> dict[str, Any]:
        plugin = self.get(plugin_id)
        source = Path(plugin["path"]).resolve()
        if not plugin["managed"] or self.managed_root not in source.parents:
            raise PluginError("Only Bigbox-managed plugins can be removed")
        trash_root = (self.managed_root / ".trash").resolve()
        trash_root.mkdir(parents=True, exist_ok=True)
        target = (trash_root / f"{source.name}-{uuid4().hex[:8]}").resolve()
        if trash_root not in target.parents:
            raise PluginError("Plugin trash target escapes managed root")
        source.replace(target)
        now = self._now()
        with self._connect() as connection:
            connection.execute(
                "UPDATE plugin_state SET enabled = 0, removed_at = ? WHERE plugin_id = ?",
                (now, plugin_id),
            )
            self._event(
                connection,
                plugin_id,
                "remove",
                plugin["fingerprint"],
                plugin["source"],
            )
        return {**plugin, "enabled": False, "effective_enabled": False, "removed_at": now}

    def events(self, plugin_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if plugin_id is None:
                rows = connection.execute(
                    "SELECT * FROM plugin_events ORDER BY created_at, event_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM plugin_events WHERE plugin_id = ? "
                    "ORDER BY created_at, event_id",
                    (plugin_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def _plugin(
        self,
        plugin_root: Path,
        manifest_path: Path,
        *,
        state: bool = True,
        org_policy: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        name = str(payload.get("name") or "").strip()
        version = str(payload.get("version") or "").strip()
        if not name or not version or len(name) > 120 or len(version) > 100:
            raise PluginError("Plugin manifest requires bounded name and version")
        plugin_id = hashlib.sha256(str(plugin_root).casefold().encode()).hexdigest()[:24]
        fingerprint = self._fingerprint(plugin_root)
        component_error: str | None = None
        skills_path = apps_path = mcp_path = None
        apps: list[dict[str, Any]] = []
        mcp_servers: list[dict[str, Any]] = []
        try:
            skills_path = self._declared_path(
                plugin_root, payload.get("skills"), directory=True
            )
            apps_path = self._declared_path(
                plugin_root, payload.get("apps"), directory=False
            )
            mcp_path = self._declared_path(
                plugin_root, payload.get("mcpServers"), directory=False
            )
            apps = self._read_apps(apps_path) if apps_path else []
            mcp_servers = self._read_mcp_servers(mcp_path) if mcp_path else []
        except PluginError as exc:
            if not state:
                raise
            component_error = str(exc)[:500]
        signature = self._signature_status(plugin_root, fingerprint)
        persisted = self._state(plugin_id) if state else None
        source_receipt = self._source_receipt(plugin_id) if state else None
        trusted = persisted.get("trusted_fingerprint") if persisted else None
        trust_method = persisted.get("trust_method") if persisted else None
        trusted_key_id = persisted.get("trusted_key_id") if persisted else None
        publisher_trust_valid = not (
            trust_method == "publisher"
            and (
                signature["status"] != "verified"
                or signature.get("key_id") != trusted_key_id
            )
        )
        trust_status = "discovered"
        if trusted:
            trust_status = (
                "trusted"
                if trusted == fingerprint and publisher_trust_valid
                else "modified"
            )
        requested_enabled = bool(persisted and persisted.get("enabled"))
        managed = self.managed_root in plugin_root.parents
        source = "bigbox_managed" if managed else "codex_or_external"
        interface = payload.get("interface") if isinstance(payload.get("interface"), dict) else {}
        result = {
            "id": plugin_id,
            "name": name,
            "version": version,
            "description": str(payload.get("description") or "")[:1_000],
            "path": str(plugin_root),
            "manifest_path": str(manifest_path),
            "fingerprint": fingerprint,
            "trust_status": trust_status,
            "enabled": requested_enabled,
            "effective_enabled": (
                requested_enabled
                and trust_status == "trusted"
                and component_error is None
            ),
            "managed": managed,
            "source": source,
            "source_receipt": source_receipt,
            "skills_path": str(skills_path) if skills_path else None,
            "apps_declared": bool(apps_path),
            "apps": apps,
            "mcp_declared": bool(mcp_path),
            "mcp_servers": [self._public_mcp_component(item) for item in mcp_servers],
            "_mcp_servers_private": mcp_servers,
            "trust_method": trust_method,
            "signature_status": signature["status"],
            "signature_key_id": signature.get("key_id"),
            "signed_source": signature.get("source"),
            "load_status": "invalid" if component_error else "ready",
            "load_error": component_error,
            "interface_capabilities": [
                str(item)[:100] for item in (interface.get("capabilities") or [])[:20]
            ],
        }
        org_status: str | None = None
        org_reason: str | None = None
        if state and org_policy is not None and org_policy.get("status") != "none":
            allowed, org_reason = plugin_org_decision(org_policy, result)
            org_status = "allowed" if allowed else "denied"
            if not allowed:
                # Organization deny wins over local trust: the plugin stays in
                # its last verified state but the denied capability never runs.
                result["effective_enabled"] = False
        result["org_status"] = org_status
        result["org_reason"] = org_reason
        return result

    @staticmethod
    def _public_mcp_component(server: dict[str, Any]) -> dict[str, Any]:
        return {
            key: server.get(key)
            for key in ("name", "type", "transport", "command", "args", "url")
            if server.get(key) not in (None, "", [])
        } | {
            "environment_keys": sorted(
                dict(server.get("env", server.get("environment", {})) or {}).keys()
            )
        }

    @staticmethod
    def _read_json_file(path: Path) -> Any:
        if path.stat().st_size > MAX_COMPONENT_BYTES:
            raise PluginError("Plugin component file exceeds safety limits")
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_apps(self, path: Path) -> list[dict[str, Any]]:
        payload = self._read_json_file(path)
        mappings = payload.get("apps") if isinstance(payload, dict) else None
        if not isinstance(mappings, dict):
            raise PluginError("Plugin .app.json requires an apps object")
        result = []
        for name, item in list(mappings.items())[:100]:
            if not isinstance(item, dict):
                raise PluginError("Plugin app mapping must be an object")
            app_id = str(item.get("id") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", app_id):
                raise PluginError("Plugin app mapping has an invalid registered id")
            result.append(
                {"name": str(name)[:120], "id": app_id, "required": bool(item.get("required"))}
            )
        return result

    def _read_mcp_servers(self, path: Path) -> list[dict[str, Any]]:
        payload = self._read_json_file(path)
        if not isinstance(payload, dict):
            raise PluginError("Plugin .mcp.json must be an object")
        mappings = payload.get("mcpServers", payload.get("mcp_servers", payload))
        if not isinstance(mappings, dict):
            raise PluginError("Plugin .mcp.json requires a server map")
        result = []
        for name, item in list(mappings.items())[:100]:
            if not isinstance(item, dict):
                raise PluginError("Plugin MCP server definition must be an object")
            environment = item.get("env", item.get("environment", {})) or {}
            if not isinstance(environment, dict):
                raise PluginError("Plugin MCP environment must be an object")
            for value in environment.values():
                if not re.fullmatch(
                    r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", str(value)
                ):
                    raise PluginError(
                        "Plugin MCP environment values must use ${ENV_VAR} references"
                    )
            result.append({"name": str(name)[:120], **item})
        return result

    def _signature_status(self, plugin_root: Path, fingerprint: str) -> dict[str, Any]:
        path = plugin_root / SIGNATURE_FILE
        if not path.is_file():
            return {"status": "unsigned"}
        try:
            envelope = self._read_json_file(path)
            if not isinstance(envelope, dict):
                raise PluginError("Plugin signature envelope must be an object")
            if envelope.get("schema_version") != 1 or envelope.get("algorithm") != "ed25519":
                return {"status": "invalid"}
            key_id = str(envelope.get("key_id") or "")
            if envelope.get("fingerprint") != fingerprint:
                return {"status": "invalid", "key_id": key_id}
            publisher = self._publisher_secret(key_id)
            if publisher is None:
                return {"status": "unknown_publisher", "key_id": key_id}
            if not publisher["enabled"]:
                return {"status": "revoked", "key_id": key_id}
            signature = b64decode(str(envelope.get("signature") or ""), validate=True)
            signed = {key: value for key, value in envelope.items() if key != "signature"}
            message = json.dumps(
                signed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            Ed25519PublicKey.from_public_bytes(
                self._decode_public_key(publisher["public_key"])
            ).verify(signature, message)
            source = envelope.get("source")
            if source is not None and not self._valid_signed_source(source):
                return {"status": "invalid", "key_id": key_id}
            return {"status": "verified", "key_id": key_id, "source": source}
        except (OSError, ValueError, KeyError, Base64Error, InvalidSignature, PluginError):
            return {"status": "invalid"}

    def _publisher_secret(self, key_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM plugin_publishers WHERE key_id=?", (key_id,)
            ).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def _decode_public_key(value: str) -> bytes:
        try:
            raw = b64decode(str(value).strip(), validate=True)
        except (ValueError, Base64Error) as exc:
            raise PluginError("Publisher public key is not valid base64") from exc
        if len(raw) != 32:
            raise PluginError("Publisher public key must be an Ed25519 key")
        return raw

    @staticmethod
    def _valid_signed_source(source: Any) -> bool:
        if not isinstance(source, dict):
            return False
        kind = source.get("type")
        url = str(source.get("url") or "")
        if kind not in {"git", "https", "npm"} or not url.startswith("https://"):
            return False
        revision = str(source.get("sha") or source.get("version") or "")
        return bool(revision) and len(revision) <= 200

    def _state(self, plugin_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM plugin_state WHERE plugin_id = ? AND removed_at IS NULL",
                (plugin_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def _source_receipt(self, plugin_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT marketplace, source_type, source_locator, resolved_revision, "
                "integrity, installed_at FROM plugin_sources WHERE plugin_id=?",
                (plugin_id,),
            ).fetchone()
        return None if row is None else dict(row)

    @staticmethod
    def _declared_path(
        plugin_root: Path,
        value: Any,
        *,
        directory: bool,
    ) -> Path | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise PluginError("Plugin manifest component path must be a string")
        if not value.startswith("./"):
            raise PluginError("Plugin manifest paths must start with ./")
        candidate = (plugin_root / value).resolve()
        if candidate != plugin_root and plugin_root not in candidate.parents:
            raise PluginError("Plugin manifest path escapes plugin root")
        if directory and not candidate.is_dir():
            raise PluginError("Plugin manifest directory does not exist")
        if not directory and not candidate.is_file():
            raise PluginError("Plugin manifest component file does not exist")
        return candidate

    def _fingerprint(self, plugin_root: Path) -> str:
        digest = hashlib.sha256()
        count = total = 0
        for path in self._tree_paths(plugin_root):
            if not path.is_file():
                continue
            if path.relative_to(plugin_root).as_posix() == SIGNATURE_FILE:
                continue
            count += 1
            size = path.stat().st_size
            total += size
            if count > MAX_PLUGIN_FILES or total > MAX_PLUGIN_BYTES:
                raise PluginError("Plugin fingerprint scope exceeds safety limits")
            digest.update(path.relative_to(plugin_root).as_posix().encode())
            digest.update(path.read_bytes())
        return digest.hexdigest()

    def _validate_tree(self, plugin_root: Path) -> None:
        count = total = 0
        for path in self._tree_paths(plugin_root):
            if path.is_file():
                count += 1
                total += path.stat().st_size
                if count > MAX_PLUGIN_FILES or total > MAX_PLUGIN_BYTES:
                    raise PluginError("Plugin installation exceeds safety limits")

    @staticmethod
    def _tree_paths(plugin_root: Path) -> list[Path]:
        paths: list[Path] = []
        entries = 0
        for current, directories, files in os.walk(plugin_root, followlinks=False):
            current_path = Path(current)
            names = [*directories, *files]
            entries += len(names)
            if entries > MAX_PLUGIN_ENTRIES:
                raise PluginError("Plugin tree exceeds safety limits")
            for name in names:
                path = current_path / name
                if path.is_symlink():
                    raise PluginError("Plugin symlinks are not trusted")
                paths.append(path)
        return sorted(paths, key=lambda path: path.relative_to(plugin_root).as_posix())

    @staticmethod
    def _manifest_paths(root: Path):
        visited = 0
        for current, directories, files in os.walk(root):
            visited += 1
            if visited > MAX_SCAN_DIRECTORIES:
                return
            current_path = Path(current)
            depth = len(current_path.relative_to(root).parts)
            if depth > 7 or current_path.name == ".trash":
                directories[:] = []
                continue
            if current_path.name == ".codex-plugin" and "plugin.json" in files:
                yield current_path / "plugin.json"
                directories[:] = []

    def _event(
        self,
        connection: sqlite3.Connection,
        plugin_id: str,
        action: str,
        fingerprint: str | None,
        source: str,
    ) -> None:
        connection.execute(
            "INSERT INTO plugin_events VALUES (?, ?, ?, ?, ?, ?)",
            (
                f"plugin_event_{uuid4().hex}",
                plugin_id,
                action,
                fingerprint,
                source,
                self._now(),
            ),
        )
