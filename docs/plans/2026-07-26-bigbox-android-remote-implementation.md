# Bigbox Android Remote Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a private Android remote client that reaches the local Bigbox Agent through an end-to-end encrypted relay on the existing Shanghai Ubuntu server.

**Architecture:** A standalone FastAPI relay forwards opaque encrypted envelopes and blobs. A Windows connector keeps an outbound connection to the relay, decrypts work locally, calls the existing Bigbox API, and encrypts responses. A native Kotlin Android app pairs once, encrypts locally, supports text and media, and presents push-to-talk interaction.

**Tech Stack:** Python 3.11+, FastAPI, WebSocket, SQLite/Redis-compatible storage, AES-GCM, Docker Compose, Nginx, Kotlin, Jetpack Compose, Room, WorkManager, Android Keystore.

---

### Task 1: Relay protocol and storage

**Files:**
- Create: `mobile/relay/app/models.py`
- Create: `mobile/relay/app/store.py`
- Create: `mobile/relay/app/main.py`
- Create: `mobile/relay/tests/test_relay.py`

**Steps:**
1. Write failing tests for device authentication, enqueue, delivery acknowledgement,
   expiry, duplicate IDs, computer presence, and ciphertext-only validation.
2. Run `python -m pytest mobile/relay/tests/test_relay.py -q` and confirm failure.
3. Implement the smallest in-process store and FastAPI surface that satisfies the
   protocol.
4. Run the relay tests and confirm they pass.

### Task 2: Shared end-to-end encryption

**Files:**
- Create: `mobile/protocol/envelope.py`
- Create: `tests/test_mobile_envelope.py`

**Steps:**
1. Write failing tests for AES-GCM round trip, nonce uniqueness, associated-data
   binding, and tamper rejection.
2. Add the `cryptography` runtime dependency.
3. Implement a versioned JSON envelope using standard URL-safe base64 encoding.
4. Run `python -m pytest tests/test_mobile_envelope.py -q`.

### Task 3: Windows Bigbox connector

**Files:**
- Create: `mobile/connector/client.py`
- Create: `mobile/connector/bigbox_adapter.py`
- Create: `mobile/connector/main.py`
- Create: `tests/test_mobile_connector.py`
- Modify: `config/settings.py`

**Steps:**
1. Write failing adapter tests using a fake local Bigbox HTTP service.
2. Implement relay polling/WebSocket delivery, decryption, duplicate suppression,
   local attachment staging, Agent invocation, and encrypted response publishing.
3. Add connector status without changing the normal local Bigbox execution path.
4. Run the connector and existing web tests.

### Task 4: Relay deployment package

**Files:**
- Create: `mobile/relay/Dockerfile`
- Create: `mobile/relay/docker-compose.yml`
- Create: `mobile/relay/nginx/relay.openboxskill.cn.conf`
- Create: `mobile/relay/.env.example`
- Create: `mobile/relay/README.md`

**Steps:**
1. Bind the relay only to `127.0.0.1:8100`.
2. Define an isolated Docker network, Redis-compatible state, and encrypted blob
   volume with retention configuration.
3. Configure HTTPS, WebSocket upgrade, request limits, timeouts, and security
   headers in the Nginx site.
4. Validate Compose and Nginx syntax without deploying to production.

### Task 5: Native Android application core

**Files:**
- Create: `mobile/android/settings.gradle.kts`
- Create: `mobile/android/build.gradle.kts`
- Create: `mobile/android/app/build.gradle.kts`
- Create: `mobile/android/app/src/main/AndroidManifest.xml`
- Create: `mobile/android/app/src/main/java/com/bigbox/remote/...`

**Steps:**
1. Create a minimal Jetpack Compose project with chat, connection state, and
   settings screens.
2. Implement pairing payload validation, Keystore-backed secret wrapping,
   AES-GCM envelopes compatible with Python, and relay API calls.
3. Add local message persistence and retry work.
4. Add unit tests for pairing, envelopes, and state transitions.
5. Install or locate an Android SDK and run the debug build and tests.

### Task 6: Media and push-to-talk

**Files:**
- Modify: `mobile/android/app/src/main/java/com/bigbox/remote/...`
- Modify: `mobile/connector/bigbox_adapter.py`
- Modify: `attachments/store.py`
- Create: `tests/test_mobile_media.py`

**Steps:**
1. Add Android photo, video, document, camera, microphone, and media playback
   permissions using system pickers where possible.
2. Implement encrypted chunk upload, resumable offsets, progress, integrity
   verification, and expiry.
3. Implement press-and-hold recording with release-to-send.
4. Add connector transcription and optional text-to-speech adapters with
   text-only fallback.
5. Verify image, document, recorded audio, and recorded video flows.

### Task 7: End-to-end verification

**Files:**
- Create: `mobile/tests/test_end_to_end.py`
- Create: `mobile/README.md`

**Steps:**
1. Start a local relay and fake or test Bigbox runtime.
2. Pair a simulated phone and connector.
3. Verify online text round trip, offline queueing, retry, deduplication, tamper
   rejection, attachment transfer, and cleanup.
4. Run the full existing Bigbox test suite.
5. Document local startup, server deployment, certificate setup, pairing,
   revocation, backup, and rollback.

