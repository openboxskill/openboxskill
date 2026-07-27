import json

from mobile.pairing import create_pairing_bundle, write_pairing_files
from mobile.protocol.envelope import decrypt_payload, encrypt_payload


def test_pairing_bundle_contains_independent_credentials_and_working_key():
    bundle = create_pairing_bundle("https://relay.example.com/")

    assert bundle["relay_url"] == "https://relay.example.com"
    assert bundle["phone_token"] != bundle["computer_token"]
    envelope = encrypt_payload(
        bundle["encryption_key"],
        {"type": "text", "text": "paired"},
        sender="phone",
        recipient="computer",
    )
    assert decrypt_payload(bundle["encryption_key"], envelope)["text"] == "paired"


def test_written_pairing_files_expose_only_each_roles_secrets(tmp_path):
    paths = write_pairing_files(tmp_path, "https://relay.example.com")
    relay = paths["relay_env"].read_text(encoding="utf-8")
    connector = paths["connector_env"].read_text(encoding="utf-8")
    phone = json.loads(paths["phone_pairing"].read_text(encoding="utf-8"))

    assert "BIGBOX_REMOTE_ENCRYPTION_KEY" not in relay
    assert "BIGBOX_RELAY_PHONE_TOKEN" not in connector
    assert "computer_token" not in phone
    assert phone["relay_url"] == "https://relay.example.com"
