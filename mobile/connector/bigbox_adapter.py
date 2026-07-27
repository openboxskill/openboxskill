"""Adapter from remote messages to the existing local Bigbox HTTP API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

JsonPost = Callable[[str, dict[str, Any]], dict[str, Any]]


class BigboxAdapter:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        post_json: JsonPost | None = None,
        api_token: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self._post_json = post_json or self._default_post_json

    def invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        message_type = payload.get("type")
        attachment_ids: list[str] = []
        if message_type == "history_request":
            history = self._post_json(f"{self.base_url}/api/mobile-history", {})
            messages = history.get("messages")
            if not isinstance(messages, list):
                raise TypeError("Bigbox mobile history did not return messages")
            return {
                "type": "history",
                "messages": messages,
                "updated_at": history.get("updated_at"),
            }
        if message_type == "project_request":
            projects = self._post_json(f"{self.base_url}/api/mobile-projects", {})
            items = projects.get("items")
            if not isinstance(items, list):
                raise TypeError("Bigbox mobile project catalog is invalid")
            return {
                "type": "projects",
                "items": items,
                "count": len(items),
            }
        if message_type == "project_tree_request":
            tree = self._post_json(
                f"{self.base_url}/api/mobile-project-tree",
                {
                    "project_path": str(payload.get("project_path", "")),
                    "relative_path": str(payload.get("relative_path") or "."),
                },
            )
            entries = tree.get("entries")
            if not isinstance(entries, list):
                raise TypeError("Bigbox mobile project tree is invalid")
            return {
                "type": "project_tree",
                "project": tree.get("project"),
                "relative_path": tree.get("relative_path", "."),
                "entries": entries,
            }
        if message_type == "knowledge_note":
            saved = self._post_json(
                f"{self.base_url}/api/knowledge-notes",
                {
                    "content": str(payload.get("text", "")).strip(),
                    "title": str(payload.get("title") or "手机记录"),
                    "source": "android",
                },
            )
            if saved.get("status") != "saved":
                raise RuntimeError("Bigbox did not confirm knowledge storage")
            return {
                "type": "text",
                "text": "已存入 Bigbox 知识库",
                "agent": "knowledge_agent",
                "task_type": "knowledge_archive",
                "knowledge_name": saved.get("name"),
            }
        transcript: str | None = None
        if message_type == "local_voice":
            transcribed = self._post_json(
                f"{self.base_url}/api/transcribe",
                {"path": str(payload.get("path", ""))},
            )
            transcript = str(transcribed.get("text", "")).strip()
            if not transcript:
                raise RuntimeError("Bigbox did not return a voice transcript")
            payload = {**payload, "type": "text", "text": transcript}
            message_type = "text"
        if message_type in {"attachment", "local_attachment"}:
            endpoint = (
                "/api/attachments/local"
                if message_type == "local_attachment"
                else "/api/attachments"
            )
            upload_payload = {
                "filename": str(payload.get("filename", "")),
                "content_type": str(payload.get("content_type", "")),
            }
            if message_type == "local_attachment":
                upload_payload["path"] = str(payload.get("path", ""))
            else:
                upload_payload["data_base64"] = str(payload.get("data_base64", ""))
            uploaded = self._post_json(
                f"{self.base_url}{endpoint}",
                upload_payload,
            )
            attachment_id = uploaded.get("id")
            if not isinstance(attachment_id, str):
                raise TypeError("Bigbox attachment upload did not return an ID")
            attachment_ids.append(attachment_id)
            if str(payload.get("content_type", "")).startswith("image/"):
                marker = f"[bigbox-image:{attachment_id}]"
                original_text = str(payload.get("text", "")).strip()
                payload = {
                    **payload,
                    "text": f"{original_text}\n\n{marker}".strip(),
                }
        elif message_type != "text":
            raise ValueError(f"Unsupported connector message type: {message_type}")
        text = str(payload.get("text", "")).strip()
        if not text:
            text = "请分析这个附件。" if attachment_ids else ""
        if not text:
            raise ValueError("Remote message is empty")

        chat_payload = {
            "message": text,
            "attachment_ids": attachment_ids,
            "thread_id": str(payload.get("thread_id", "remote-mobile")),
        }
        if payload.get("project_context"):
            chat_payload["project_context"] = payload["project_context"]
        state = self._post_json(f"{self.base_url}/api/chat", chat_payload)
        final_result = state.get("final_result") or state.get("output")
        if not isinstance(final_result, dict) or not isinstance(final_result.get("result"), str):
            raise TypeError("Bigbox response did not include an output result")
        routing = state.get("routing")
        if not isinstance(routing, dict):
            routing = {}
        response_text = final_result["result"].strip()
        if not response_text:
            response_text = (
                "任务已经执行，但 Agent 没有返回文字结果。"
                "请重试一次，或补充更具体的要求。"
            )
        response = {
            "type": "text",
            "text": response_text,
            "agent": state.get("selected_agent") or routing.get("selected_agent"),
            "task_type": state.get("task_type") or routing.get("task_type"),
        }
        if transcript is not None:
            response["transcript"] = transcript
        return response

    def _default_post_json(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                value = json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Local Bigbox returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Local Bigbox is unavailable") from exc
        except TimeoutError as exc:
            raise RuntimeError("Local Bigbox timed out") from exc
        if not isinstance(value, dict):
            raise TypeError("Local Bigbox returned an invalid JSON response")
        return value
