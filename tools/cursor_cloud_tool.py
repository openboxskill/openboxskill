"""Cursor Cloud Agents v1 API integration."""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


class CursorCloudTool:
    """Create Cursor Cloud Agents and retrieve their provider usage."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.cursor.com",
        default_model: str | None = None,
        timeout: int = 30,
    ) -> None:
        if not api_key:
            raise ValueError("Cursor API key is required")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        encoded = base64.b64encode(f"{self.api_key}:".encode()).decode()
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Basic {encoded}",
                "Content-Type": "application/json",
                "User-Agent": "Bigbox-AI-Agent/0.1",
            },
        )
        with urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def create_agent(
        self,
        instruction: str,
        repository_url: str,
        starting_ref: str = "main",
        auto_create_pr: bool = False,
        model: str | None = None,
    ) -> str:
        """Launch a cloud coding task against an explicitly named repository."""
        if not repository_url.startswith("https://github.com/"):
            raise ValueError("Cursor Cloud repository must be a GitHub HTTPS URL")
        payload: dict[str, Any] = {
            "prompt": {"text": instruction},
            "repos": [{"url": repository_url, "startingRef": starting_ref}],
            "autoCreatePR": auto_create_pr,
        }
        selected_model = model or self.default_model
        if selected_model:
            payload["model"] = {"id": selected_model}
        result = self._request("POST", "/v1/agents", payload)
        return json.dumps(result, ensure_ascii=False)

    def get_usage(self, agent_id: str, run_id: str | None = None) -> str:
        """Return token usage reported by Cursor for one cloud Agent."""
        if not agent_id.startswith("bc-"):
            raise ValueError("Invalid Cursor Cloud agent id")
        query = f"?{urlencode({'runId': run_id})}" if run_id else ""
        path = f"/v1/agents/{quote(agent_id, safe='')}/usage{query}"
        return json.dumps(self._request("GET", path), ensure_ascii=False)
