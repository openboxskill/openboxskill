"""Create one Bigbox Remote pairing bundle without exposing it to the relay logs."""

from __future__ import annotations

import argparse
import json
import secrets
from pathlib import Path

from mobile.protocol.envelope import generate_key


def create_pairing_bundle(relay_url: str) -> dict[str, str]:
    return {
        "relay_url": relay_url.rstrip("/"),
        "phone_token": secrets.token_urlsafe(32),
        "computer_token": secrets.token_urlsafe(32),
        "encryption_key": generate_key(),
    }


def write_pairing_qr(pairing_file: str | Path) -> Path:
    import qrcode

    source = Path(pairing_file).resolve()
    target = source.with_suffix(".png")
    qrcode.make(source.read_text(encoding="utf-8")).save(target)
    return target


def write_pairing_files(output_dir: str | Path, relay_url: str) -> dict[str, Path]:
    """Write role-minimized secret files and return their paths."""
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    bundle = create_pairing_bundle(relay_url)
    relay_env = directory / "relay.env"
    connector_env = directory / "connector.env"
    phone_pairing = directory / "phone-pairing.json"
    relay_env.write_text(
        "\n".join(
            [
                f"BIGBOX_RELAY_PHONE_TOKEN={bundle['phone_token']}",
                f"BIGBOX_RELAY_COMPUTER_TOKEN={bundle['computer_token']}",
                "BIGBOX_RELAY_RETENTION_SECONDS=86400",
                "",
            ]
        ),
        encoding="utf-8",
    )
    connector_env.write_text(
        "\n".join(
            [
                f"BIGBOX_RELAY_URL={bundle['relay_url']}",
                f"BIGBOX_RELAY_COMPUTER_TOKEN={bundle['computer_token']}",
                f"BIGBOX_REMOTE_ENCRYPTION_KEY={bundle['encryption_key']}",
                "BIGBOX_LOCAL_URL=http://127.0.0.1:8000",
                "",
            ]
        ),
        encoding="utf-8",
    )
    phone_pairing.write_text(
        json.dumps(
            {
                "relay_url": bundle["relay_url"],
                "phone_token": bundle["phone_token"],
                "encryption_key": bundle["encryption_key"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    paths = {
        "relay_env": relay_env,
        "connector_env": connector_env,
        "phone_pairing": phone_pairing,
    }
    try:
        paths["pairing_qr"] = write_pairing_qr(phone_pairing)
    except ImportError:
        pass
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Bigbox Remote pairing secrets")
    parser.add_argument(
        "--relay-url",
        default="https://relay.openboxskill.cn",
    )
    parser.add_argument("--write-dir")
    args = parser.parse_args()
    if args.write_dir:
        paths = write_pairing_files(args.write_dir, args.relay_url)
        print("\n".join(f"{name}: {path}" for name, path in paths.items()))
        return
    print(json.dumps(create_pairing_bundle(args.relay_url), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
