"""n8n webhook adapter using only the Python standard library."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen

from ..tools import Tool


class N8nWebhookTool:
    def __init__(self, url: str, api_key: str | None = None, timeout: float = 30.0) -> None:
        self.url = url
        self.api_key = api_key
        self.timeout = timeout

    def invoke(self, payload: dict[str, object]) -> object:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=self.timeout) as response:
            body = response.read().decode("utf-8")
        return json.loads(body) if body else {"status": "ok"}

    def as_tool(self, name: str = "trigger_n8n") -> Tool:
        return Tool(
            name=name,
            description="Trigger an n8n workflow through a webhook.",
            handler=self.invoke,
            parameters={
                "type": "object",
                "properties": {"payload": {"type": "object"}},
                "required": ["payload"],
            },
        )

