# Bigbox Remote for Android

The private Android client connects to the user's local Bigbox through
`https://relay.openboxskill.cn`. The relay can see routing metadata, ciphertext
sizes, and timing, but not message or attachment plaintext.

## Install and pair

1. Install `release/Bigbox-Remote-v0.2.0-debug.apk` on the Android phone.
2. In the app, scan `mobile/private/phone-pairing.png` once.
3. Keep Bigbox and the Windows connector running on the computer.

The pairing QR and connector environment file are private credentials and must
not be shared or committed.

## Current features

- Encrypted text chat with online/offline status.
- Push-to-talk input and Android text-to-speech replies.
- Explicit `存入知识库` notes, stored locally first and then indexed by the
  configured Bigbox memory backend.
- Images, documents, audio, and video files up to 500 MB. Files are encrypted
  before resumable 1 MiB cloud upload and decrypted only on the computer.
- The real desktop task catalog: open and continue a task, rename, pin, archive
  or restore, switch Plan/Build, fork, and permanently delete an eligible task.
- Reviewed task project migration. The phone first shows linked Goal,
  Automation, and worktree effects, then submits the same revision and move-ID
  transaction as the desktop. Unsafe linked objects block confirmation.
- Projects are referenced by opaque project/host IDs. Local paths are neither
  required by the Android app nor returned through the connector. A foreign
  project must already have an explicitly confirmed local binding.

Move messages are `task_project_move_preview` and
`task_project_move_execute`. Rejections are returned inside the encrypted
envelope as a bounded `request_error`; relay-visible metadata never contains the
task, project, or error details.

For a standalone development connector:

```powershell
python -m mobile.connector.main
```
