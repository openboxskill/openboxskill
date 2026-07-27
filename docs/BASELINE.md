# Bigbox-AI-Agent Working Baseline

> Status: Initial Git baseline; security preflight passed before commit
>
> Audited: 2026-07-27
>
> Scope: `docs/ITERATION_MASTER_PLAN_V2.md` v0.2.1 Phase 0

## Current environment

| Item | Value |
|---|---|
| Supported product scope | Personal, single-user, single-machine Windows |
| Python used for verification | 3.13.5 |
| Git branch | `main` |
| Existing commits before this baseline | None |
| Test files | 34 |
| Collected tests | 181 |
| `web/app.py` size | 1047 lines |
| Repository text policy | LF for source/docs; CRLF working tree for `.bat` |

## Phase 0 findings

The repository had no commit, so every source file was untracked. The existing ignore rules correctly
excluded `.env`, `.mempalace-venv`, build/dist/release output, mobile private configuration, JSONL
memory data, uploads, MemPalace Markdown inbox entries, the durable outbox, and usage logs.

One material leak was found:

- `memory/data/*.json` does not match nested files.
- Fourteen real files under `memory/data/sessions/` were therefore visible to the first commit.
- Those files can contain private user and assistant messages and must never enter source control.

The first post-fix inventory exposed two additional classes of generated data that filename-oriented
checks had missed:

- `memory/tts_cache/` contained 23 generated MP3 files, including audio rendered from assistant
  responses; the directory was about 14 MB and may contain private spoken content.
- `mobile/android/.gradle/` plus two local `gradle-8.9-*-bin*.zip` files were build/download caches,
  not project source.

Git's default escaped display of non-ASCII paths exposed another mixed-ownership boundary:

- `memory/knowledge/` contains deliberate curated project knowledge that should remain reviewable.
- `/api/knowledge-notes` also writes private runtime notes into that same directory using
  `<UTC timestamp>-<8 hex UUID>-<title>.md`.
- Two existing `手机记录` files matched that runtime contract and were visible to the first commit.
- The ignore rule now excludes only the generated filename contract while preserving curated
  `ainews/`, `bigbox/`, `finance/`, `INDEX.md`, and `.gitkeep`.

The ignore policy was tightened to cover:

- `memory/data/sessions/`;
- current and planned checkpoint SQLite files;
- current and planned tool-output storage;
- the optional local Qdrant index;
- generated TTS audio;
- timestamp/UUID runtime knowledge notes without hiding curated knowledge;
- every MemPalace inbox payload except its `.gitkeep`;
- future attachment data;
- every runtime log except its `.gitkeep`;
- Android `.gradle`, `local.properties`, and locally downloaded Gradle ZIP files;
- mypy and coverage output.

No runtime file was deleted or moved. The MemPalace inbox, outbox, session history, uploads, logs,
build artifacts, release artifacts, virtual environment, and real `.env` remain in place.

## Credential preflight

- The real `.env` exists and is ignored.
- `mobile/private/` exists and is ignored.
- `.env.example` contains empty credential fields rather than live provider keys.
- Credential-shaped strings found in README/tests/scripts are documentation examples, redaction
  logic, or test fixtures; no matching file was promoted to the baseline without review.
- Curated Markdown under `memory/knowledge/` was checked for email addresses, Chinese mobile/identity
  number shapes, credential assignments, and absolute user-home paths; no match was found.
- No Android keystore, signing key, `local.properties`, or credential file is visible to Git.
- Secret values were not copied into this document or command output.

This preflight does not claim that a regex can prove the absence of every possible secret. The
initial commit must still be reviewed with `git diff --cached --stat` and a filename-only staged
credential scan before it is finalized.

## Data ownership boundaries

The initial baseline must preserve these boundaries:

| Data | Source-control policy |
|---|---|
| Python/JS source, tests, docs, prompts | Include |
| `.env.example` | Include |
| Real `.env` and `mobile/private/` | Exclude |
| `memory/data/.gitkeep` | Include |
| Session JSON and JSONL audit records | Exclude |
| `memory/knowledge/*.md` curated knowledge | Review individually; include only deliberate project knowledge |
| MemPalace inbox/outbox and palace data | Exclude |
| Build/dist/release artifacts | Exclude |
| `release-assets/` source packaging assets | Review and include if non-secret |
| Runtime logs and uploaded attachments | Exclude |

## Baseline verification commands

Run immediately before the initial commit:

```powershell
python --version
python -m pytest -q
python -m ruff check .
python -m compileall -q core agents config memory tools context capabilities web usage
git status --short --untracked-files=all
git status --short --ignored
```

Expected current test result:

```text
181 passed
```

Two known third-party deprecation warnings currently come from the websockets/uvicorn stack during
`tests/test_desktop.py::test_desktop_server_starts_on_dynamic_port`. They are baseline warnings, not
new failures.

## Initial commit gate

The initial commit is allowed only when all conditions are true:

1. `git status --short --untracked-files=all` contains no session JSON, `.env`, MemPalace payload,
   upload, log, private mobile configuration, or build/release artifact.
2. `.env.example` contains no live key.
3. All 181 baseline tests pass.
4. Ruff and compileall pass.
5. The staged diff has been reviewed without printing secret values.

The intended initial commit is:

```text
chore: import Bigbox v0.2 working baseline
```

The intended annotated tag is:

```text
v0.2-baseline
```

## Final candidate inventory

After all ignore corrections:

- 216 files are visible to the initial commit, including `.gitattributes`;
- their combined size is approximately 0.89 MB;
- no executable, library, archive, audio, image, document binary, database, keystore, or private-key
  extension is visible;
- the only remaining non-ASCII paths are the intentional source assets
  `release-assets/首次启动说明.txt` and `启动 Bigbox.bat`;
- the runtime-contract leak check is clean.

Phase 0 did not stage, commit, tag, delete, or move anything. Phase 1 stages this reviewed inventory
and creates the first commit and annotated baseline tag.

During Phase 1 staging, the system-wide `core.autocrlf=true` setting produced LF-to-CRLF warnings
for most source files. `.gitattributes` was added to make the repository contract explicit:
source/docs stay LF in Git and working trees, while the Windows launcher batch file uses CRLF.
