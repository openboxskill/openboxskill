# Codex Marketplace Supply-Chain Layer

## Outcome

Bigbox discovers Codex-compatible project and personal marketplace manifests and can install local, Git, and NPM entries without equating download with trust.

## Security contract

- Marketplace manifests must be inside the workspace, an authorized root, or the personal marketplace directory.
- Git refs resolve to a full commit SHA recorded in SQLite. Plain HTTP is accepted only when the manifest already pins a full SHA.
- Git metadata is removed before validation and installation.
- NPM selectors resolve to an exact version and registry SHA-512 integrity. Packaging runs with lifecycle scripts disabled.
- Tar extraction rejects traversal, links, devices, duplicate targets, oversized members, and oversized archives.
- Staging is temporary; only a fully validated plugin is atomically copied into the managed root.
- Source type, locator, resolved revision, integrity, marketplace, and installation time are persisted as a source receipt.
- A failed or changed upgrade never replaces an installed version. New provenance creates a separate managed version.
- Every new installed version remains untrusted and disabled until the existing trust lifecycle approves its exact content fingerprint.

## Verification

Targeted tests cover Git revision resolution, NPM no-script packaging and integrity, traversal rejection, policy denial, credential rejection, metadata removal, Windows path normalization, tamper detection, HTTP pinning, UI wiring, route bounds, and the HTTP trust boundary.
