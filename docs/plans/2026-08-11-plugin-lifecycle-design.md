# Codex-compatible local plugin lifecycle

## Compatibility

Bigbox discovers existing `.codex-plugin/plugin.json` bundles without modifying
Codex's cache. Manifest identity is the canonical resolved path plus a SHA-256
fingerprint. Skills, apps, scripts, and interface capabilities are declarations;
none of them grants execution authority.

## Trust states

- `discovered`: manifest is valid but has never been trusted.
- `trusted`: the user explicitly trusted the current manifest fingerprint.
- `modified`: the path was trusted previously but its manifest fingerprint changed.
- `enabled`: trusted current fingerprint and user enabled the bundle.

Changing a manifest therefore disables effective loading until the new fingerprint
is explicitly trusted. Enable cannot imply trust.

## Installation and removal

Local installation copies a bounded, symlink-free plugin directory from an
authorized project root into Bigbox's managed plugin root. It rejects traversal,
oversized trees, invalid names, nested target escapes, and existing destinations.
New installs remain untrusted and disabled.

Removal only moves a plugin owned by the Bigbox managed root into that root's
`.trash` directory. Codex cache entries and arbitrary registered paths are never
deleted or moved.

## Capability loading

Only an enabled, trusted, fingerprint-matching plugin contributes its declared
Skills directory to discovery. Existing Skill adapters and ToolGrant rules still
control whether a discovered skill becomes executable. App and MCP declarations
are visible inventory only until a dedicated trusted adapter exists.

## Audit

Trust, enable, disable, install, and remove append bounded audit events containing
plugin ID, action, fingerprint, source, and timestamp. No manifest description,
environment, token, or plugin file content is copied into audit records.
