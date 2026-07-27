# Bigbox Android Remote Design

## Product scope

Bigbox remains the authoritative Agent runtime on the user's Windows computer.
The Android app is a private remote terminal for one user, one computer, and one
phone. A relay on the existing Shanghai Ubuntu server forwards encrypted
messages and encrypted media without receiving the conversation key.

The first release supports text, images, recorded audio, recorded video, and
general files. Voice interaction uses push-to-talk: the phone records and sends
one voice message, Bigbox processes it, and the phone receives both text and
spoken output. Real-time audio calls and video calls are outside the first
release.

## Architecture

```text
Android app
  | HTTPS + WebSocket, encrypted envelopes
  v
relay.openboxskill.cn
  | Nginx TLS termination
  v
Bigbox Relay container + isolated Redis + encrypted blob volume
  ^
  | outbound WebSocket, encrypted envelopes
  |
Windows Bigbox Connector -> local Bigbox HTTP API -> Agent runtime / MemPalace
```

The relay runs under `/home/ubuntu/bigbox-relay` and binds only to
`127.0.0.1:8100`. It does not join `market-data-net`, reuse OpenBox databases,
or read any OpenBox secrets. Nginx owns public ports 80 and 443.

## Pairing and encryption

The Windows connector creates a device identifier, a 256-bit random pairing
secret, and a short-lived pairing payload. The desktop UI displays this payload
as a QR code. The phone scans it once and stores the secret in Android Keystore
protected storage. The relay receives only a verifier derived from the secret.

Message bodies and attachment metadata use AES-256-GCM with a fresh 96-bit
nonce per envelope. Associated data binds protocol version, device, message ID,
direction, and content type. Attachments are encrypted on the sending device
before upload. The relay may observe ciphertext size, timestamps, device IDs,
and network addresses, but cannot read filenames or content.

Every envelope has a unique message ID. Delivery is at-least-once and both
clients deduplicate by ID. Relay records expire automatically after successful
delivery or a bounded retention period.

## Message and media flow

The Android app keeps one conversation thread for the MVP. It writes an
encrypted outbound envelope, uploads encrypted blobs when needed, and signals
the relay. The Windows connector maintains an outbound WebSocket, downloads and
decrypts the message, stages decrypted attachments through Bigbox's existing
attachment store, invokes the AG-UI endpoint, and encrypts the final response.

Small text envelopes travel through the relay API. Large media uses chunked
blob upload with resumable offsets and a final SHA-256 integrity check over the
ciphertext. The decrypted file never exists on the relay.

Push-to-talk produces an audio attachment. The connector transcribes it before
Agent invocation. Bigbox's response is always returned as text; text-to-speech
adds an optional audio attachment. Speech failures degrade to text rather than
failing the conversation.

## Reliability and safety

The app explicitly shows computer online, computer offline, queued, delivered,
running, failed, and expired states. Offline messages remain encrypted on the
relay for a configurable period. Upload limits, rate limits, MIME-independent
file validation, bounded decompression, and filename sanitization apply at the
endpoints that can read plaintext.

Loss of the relay does not affect the local Bigbox UI, JSONL audit trail,
Agent execution, or MemPalace. Loss of MemPalace still follows Bigbox's current
graceful fallback. Device revocation rotates credentials and blocks new relay
sessions; old encrypted records expire without becoming readable.

## Testing

Unit tests cover envelope validation, authentication, expiry, idempotency,
encryption round trips, tamper rejection, attachment integrity, and connector
translation to Bigbox requests. Integration tests run relay, fake Bigbox, and
two in-memory clients to prove phone-to-Agent-to-phone delivery, retry, offline
queueing, and duplicate suppression. Android tests cover local encryption,
pairing payload validation, persistence, and ViewModel state transitions.

