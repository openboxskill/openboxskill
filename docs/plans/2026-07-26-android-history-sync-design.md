# Android History Synchronization

The local Bigbox `remote-mobile` thread remains authoritative. On pairing and
app startup, Android sends an encrypted `history_request`. The Windows
connector retrieves up to 100 non-empty user and assistant messages from the
loopback-only API and returns them in an encrypted response envelope.

Android replaces its transient message list with the restored thread. Historical
assistant messages are not passed to text-to-speech. The cloud relay continues
to receive ciphertext only, and no additional plaintext database is created on
the phone.
