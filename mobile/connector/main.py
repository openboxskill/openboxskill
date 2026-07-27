"""Command-line entrypoint for the Windows Bigbox connector."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import dotenv_values

from .bigbox_adapter import BigboxAdapter
from .client import Connector, RelayHttpClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Connect local Bigbox to its remote relay")
    parser.add_argument(
        "--relay-url",
        default=os.getenv("BIGBOX_RELAY_URL", "https://relay.openboxskill.cn"),
    )
    parser.add_argument(
        "--bigbox-url",
        default=os.getenv("BIGBOX_LOCAL_URL", "http://127.0.0.1:8000"),
    )
    parser.add_argument(
        "--env-file",
        default="mobile/private/connector.env",
        help="Private connector configuration file",
    )
    args = parser.parse_args()

    values = dotenv_values(Path(args.env_file))
    relay_url = str(values.get("BIGBOX_RELAY_URL") or args.relay_url)
    bigbox_url = str(values.get("BIGBOX_LOCAL_URL") or args.bigbox_url)
    token = str(
        values.get("BIGBOX_RELAY_COMPUTER_TOKEN")
        or os.getenv("BIGBOX_RELAY_COMPUTER_TOKEN", "")
    )
    encryption_key = str(
        values.get("BIGBOX_REMOTE_ENCRYPTION_KEY")
        or os.getenv("BIGBOX_REMOTE_ENCRYPTION_KEY", "")
    )
    api_token = str(
        values.get("BIGBOX_LOCAL_API_TOKEN")
        or os.getenv("BIGBOX_LOCAL_API_TOKEN", "")
    )
    if not token or not encryption_key:
        raise SystemExit(
            "BIGBOX_RELAY_COMPUTER_TOKEN and BIGBOX_REMOTE_ENCRYPTION_KEY are required"
        )

    connector = Connector(
        RelayHttpClient(relay_url, token),
        BigboxAdapter(bigbox_url, api_token=api_token or None),
        encryption_key,
    )
    connector.run_forever()


if __name__ == "__main__":
    main()
