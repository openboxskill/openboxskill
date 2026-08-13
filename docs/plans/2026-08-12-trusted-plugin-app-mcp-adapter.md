# Trusted Codex plugin App/MCP adapter

## Contract

Bigbox reads the current Codex plugin package shape: `.codex-plugin/plugin.json`,
`skills`, `mcpServers` pointing to `.mcp.json`, and the compatibility `apps`
field pointing to `.app.json`. MCP files may use a direct map, `mcpServers`, or
`mcp_servers`. App files are registered connector mappings only; Bigbox never
executes `.app.json` as code.

## Trust boundary

Every plugin tree has one bounded SHA-256 fingerprint. The optional
`.plugin-signature.json` is excluded from that fingerprint to avoid a circular
digest and signs a canonical JSON envelope using Ed25519. Bigbox stores public
publisher keys only. Trust can be explicitly pinned to the current content or
bound to a verified publisher key. Content changes, invalid signatures, unknown
publishers, and key revocation all make publisher-bound plugins ineffective.

Signed provenance is an authenticated publisher claim (`git`, `https`, or
`npm`, plus an immutable SHA/version). It is displayed as provenance and is not
misrepresented as proof that Bigbox downloaded the bytes from that URL.

## Runtime loading

Only trusted and enabled plugins contribute Skills, Apps, or MCP servers.
Bundled MCP servers receive stable plugin-scoped IDs and are immutable through
the standalone MCP editor. Plugin environment values must be `${ENV_VAR}`
references; literal values are rejected during discovery/install and values are
resolved only for the private runtime definition. Public capability responses
return environment key names but never values.

Malformed component files and escaping/non-`./` paths fail closed for that
plugin. Symlinks, excessive trees, oversized component files, and embedded URL
credentials remain rejected by the existing safety validators.

## Rotation and audit

The capability API can add an Ed25519 public key and explicitly revoke it. Key
IDs are derived from the raw public key, private keys are never accepted, and
add/revoke actions are audit events. Revocation triggers a transactional runtime
generation rebuild so live tools disappear with the same lease discipline as
other capability changes.
