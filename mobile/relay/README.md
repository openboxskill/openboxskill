# Bigbox Relay

This service forwards encrypted Bigbox Remote envelopes. It must not receive
the conversation encryption key.

## Local run

```powershell
$env:BIGBOX_RELAY_PHONE_TOKEN = "replace-with-random-token"
$env:BIGBOX_RELAY_COMPUTER_TOKEN = "replace-with-another-random-token"
python -m uvicorn mobile.relay.app.main:app_from_environment --factory --port 8100
```

## Shanghai server layout

Deploy this directory as `/home/ubuntu/bigbox-relay`. Copy `.env.example` to
`.env`, replace both tokens, and restrict the file to its owner. The Compose
service exposes only `127.0.0.1:8100`; Nginx owns the public HTTPS endpoint.

The relay has a separate Docker network and no access to `market-data-net`.
Opaque message envelopes are stored in SQLite on the `bigbox-relay-data`
volume. Encrypted attachments use the same persistent volume, support resumable
1 MiB chunks, and are limited to 500 MB each. Blob reservations also have
per-party and total quotas, expire by TTL, and are removed on startup and by a
periodic cleanup loop. `/ready` verifies the blob directory is writable and has
the configured disk headroom. The recipient deletes each cloud blob only after
Bigbox has produced and published its encrypted response.
