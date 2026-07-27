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

For a standalone development connector:

```powershell
python -m mobile.connector.main
```
