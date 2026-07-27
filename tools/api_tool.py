"""Generic JSON API connector for n8n, Codex, Factory.ai, and Web APIs."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen


class ExternalAPITool:
    """Call a preconfigured external JSON endpoint."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def post(self, path: str, payload: dict[str, object]) -> object:
        """POST JSON to a configured service endpoint."""
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(
            (
                f"{self.base_url}/{path.lstrip('/')}"
                if path
                else self.base_url
            ),
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=self.timeout) as response:
            body = response.read().decode("utf-8")
        return json.loads(body) if body else {"status": "ok"}
