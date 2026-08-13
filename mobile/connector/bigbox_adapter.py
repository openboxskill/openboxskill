"""Adapter from remote messages to the existing local Bigbox HTTP API."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from mobile.connector.task_protocol import invoke_task_message
from mobile.connector.views import (
    sanitize_guidance_response,
    sanitize_guidance_sync_response,
    sanitize_project,
)

JsonPost = Callable[[str, dict[str, Any]], dict[str, Any]]
JsonGet = Callable[[str], dict[str, Any]]
JsonDelete = Callable[[str, dict[str, Any]], dict[str, Any]]
JsonMutation = Callable[[str, dict[str, Any]], dict[str, Any]]

SAFE_LOCAL_ERRORS = {
    "project_binding_required": "Select and confirm a local checkout before moving the task",
    "project_binding_changed": "The project binding changed; review and confirm it again",
    "project_target_invalid": "The selected target project is unavailable or invalid",
    "task_busy": "Stop the task run and clear queued messages before moving it",
    "recoverable_run": "Resume or cancel the recoverable run before moving the task",
    "revision_conflict": "The task changed; refresh the review and try again",
    "linked_goal": "Review and approve the Goal semantic restart before moving",
    "linked_automations": "Review and approve Automation retargeting before moving",
    "linked_worktrees": "Review and approve clean worktree removal before moving",
    "linked_object_busy": "A linked Goal or Automation is currently running",
    "unsafe_worktrees": "Resolve dirty, missing, or errored worktrees on the computer",
}


class LocalApiError(RuntimeError):
    """A content-minimized local API rejection safe for an encrypted reply."""

    def __init__(self, status: int, *, code: str, message: str) -> None:
        super().__init__(message)
        self.status = max(400, min(int(status), 599))
        self.code = str(code)[:80]
        self.message = str(message)[:300]


class BigboxAdapter:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        post_json: JsonPost | None = None,
        get_json: JsonGet | None = None,
        delete_json: JsonDelete | None = None,
        patch_json: JsonMutation | None = None,
        put_json: JsonMutation | None = None,
        api_token: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self._post_json = post_json or self._default_post_json
        self._get_json = get_json or self._default_get_json
        self._delete_json = delete_json or self._default_delete_json
        self._patch_json = patch_json or self._default_patch_json
        self._put_json = put_json or self._default_put_json

    def invoke(self, payload: dict[str, Any]) -> dict[str, Any]:
        message_type = payload.get("type")
        attachment_ids: list[str] = []
        if message_type == "task_continue":
            payload = {
                **payload,
                "type": "text",
                "thread_id": str(payload.get("thread_id") or "remote-mobile"),
            }
            message_type = "text"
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
            sanitized = [sanitize_project(item) for item in items]
            return {
                "type": "projects",
                "items": sanitized,
                "count": len(sanitized),
            }
        if message_type == "project_tree_request":
            tree = self._post_json(
                f"{self.base_url}/api/mobile-project-tree",
                {
                    **self._project_reference(payload),
                    "relative_path": str(payload.get("relative_path") or "."),
                },
            )
            entries = tree.get("entries")
            if not isinstance(entries, list):
                raise TypeError("Bigbox mobile project tree is invalid")
            return {
                "type": "project_tree",
                "project": sanitize_project(tree.get("project") or {}),
                "relative_path": tree.get("relative_path", "."),
                "entries": entries,
            }
        task_result = invoke_task_message(
            payload,
            base_url=self.base_url,
            get_json=self._get_json,
            post_json=self._post_json,
            patch_json=self._patch_json,
            put_json=self._put_json,
            delete_json=self._delete_json,
        )
        if task_result is not None:
            return task_result
        if message_type in {
            "project_profile_request",
            "guidance_file_request",
            "guidance_history_request",
            "guidance_version_request",
        }:
            endpoint = {
                "project_profile_request": "/api/projects/profile",
                "guidance_file_request": "/api/projects/guidance/file",
                "guidance_history_request": "/api/projects/guidance/history",
                "guidance_version_request": (
                    "/api/projects/guidance/history/"
                    f"{urllib.parse.quote(str(payload.get('version_id', '')), safe='')}"
                ),
            }[str(message_type)]
            query = self._guidance_query(payload, include_filename=message_type != "project_profile_request")
            result = self._get_json(f"{self.base_url}{endpoint}?{urllib.parse.urlencode(query)}")
            return sanitize_guidance_response(str(message_type), result)
        if message_type == "project_binding_candidates":
            portable_key = str(payload.get("portable_key") or "")
            result = self._get_json(
                f"{self.base_url}/api/projects/binding-candidates?"
                f"{urllib.parse.urlencode({'portable_key': portable_key})}"
            )
            return sanitize_guidance_response(message_type, result)
        if message_type == "project_bindings_request":
            result = self._get_json(f"{self.base_url}/api/projects/bindings")
            return sanitize_guidance_response(message_type, result)
        if message_type == "project_binding_confirm":
            result = self._post_json(
                f"{self.base_url}/api/projects/bindings",
                {
                    "source_host_id": str(payload.get("source_host_id") or ""),
                    "source_project_id": str(payload.get("source_project_id") or ""),
                    "portable_key": str(payload.get("portable_key") or ""),
                    "local_project_id": str(payload.get("local_project_id") or ""),
                    "confirmed": payload.get("confirmed") is True,
                },
            )
            return sanitize_guidance_response(message_type, result)
        if message_type == "project_binding_delete":
            result = self._delete_json(
                f"{self.base_url}/api/projects/bindings",
                {
                    "source_host_id": str(payload.get("source_host_id") or ""),
                    "source_project_id": str(payload.get("source_project_id") or ""),
                    "confirmed": payload.get("confirmed") is True,
                },
            )
            return sanitize_guidance_response(message_type, result)
        if message_type in {"guidance_preview", "guidance_apply"}:
            endpoint = "/api/projects/guidance/preview" if message_type == "guidance_preview" else "/api/projects/guidance/apply"
            body = {
                **self._project_reference(payload),
                "relative_path": str(payload.get("relative_path") or "."),
                "filename": str(payload.get("filename") or "AGENTS.md"),
                "content": str(payload.get("content", "")),
                "expected_sha256": payload.get("expected_sha256"),
                "thread_id": str(payload.get("thread_id") or "remote-mobile"),
            }
            if message_type == "guidance_apply":
                body.update(
                    {
                        "confirmed": payload.get("confirmed") is True,
                        "preview_token": str(payload.get("preview_token", "")),
                    }
                )
            result = self._post_json(f"{self.base_url}{endpoint}", body)
            return sanitize_guidance_response(str(message_type), result)
        if message_type == "guidance_history_delete":
            version_id = str(payload.get("version_id") or "")
            endpoint = "/api/projects/guidance/history"
            if version_id:
                endpoint += f"/{urllib.parse.quote(version_id, safe='')}"
            result = self._delete_json(
                f"{self.base_url}{endpoint}",
                {
                    **self._project_reference(payload),
                    "relative_path": str(payload.get("relative_path") or "."),
                    "filename": str(payload.get("filename") or "AGENTS.md"),
                    "confirmed": payload.get("confirmed") is True,
                },
            )
            return sanitize_guidance_response(message_type, result)
        if message_type in {
            "guidance_sync_imports_request",
            "guidance_sync_receipts_request",
            "guidance_sync_import_request",
        }:
            endpoint = {
                "guidance_sync_imports_request": "/api/projects/guidance/sync/imports",
                "guidance_sync_receipts_request": "/api/projects/guidance/sync/receipts",
                "guidance_sync_import_request": (
                    "/api/projects/guidance/sync/imports/"
                    f"{urllib.parse.quote(str(payload.get('import_id', '')), safe='')}"
                ),
            }[str(message_type)]
            result = self._get_json(f"{self.base_url}{endpoint}")
            return sanitize_guidance_sync_response(str(message_type), result)
        if message_type == "guidance_sync_import":
            bundle = payload.get("bundle")
            if not isinstance(bundle, dict):
                raise ValueError("Guidance sync import requires a bundle object")
            result = self._post_json(
                f"{self.base_url}/api/projects/guidance/sync/imports",
                {"bundle": bundle},
            )
            return sanitize_guidance_sync_response(message_type, result)
        if message_type in {"guidance_sync_commit", "guidance_sync_discard"}:
            import_id = urllib.parse.quote(
                str(payload.get("import_id") or ""), safe=""
            )
            action = "commit" if message_type == "guidance_sync_commit" else "discard"
            body: dict[str, Any] = {"confirmed": payload.get("confirmed") is True}
            if message_type == "guidance_sync_commit":
                body["thread_id"] = str(payload.get("thread_id") or "remote-mobile")
                if payload.get("resolved_content") is not None:
                    body["resolved_content"] = str(payload["resolved_content"])
            result = self._post_json(
                f"{self.base_url}/api/projects/guidance/sync/imports/{import_id}/{action}",
                body,
            )
            return sanitize_guidance_sync_response(message_type, result)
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

    @staticmethod
    def _project_reference(payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("project_id"):
            return {
                "project_id": str(payload["project_id"]),
                **(
                    {"project_host_id": str(payload["project_host_id"])}
                    if payload.get("project_host_id")
                    else {}
                ),
                **(
                    {"portable_key": str(payload["portable_key"])}
                    if payload.get("portable_key")
                    else {}
                ),
            }
        return {"project_path": str(payload.get("project_path", ""))}

    def _guidance_query(
        self, payload: dict[str, Any], *, include_filename: bool
    ) -> dict[str, Any]:
        query = {
            **self._project_reference(payload),
            "relative_path": str(payload.get("relative_path") or "."),
        }
        if include_filename:
            query["filename"] = str(payload.get("filename") or "AGENTS.md")
        return query

    def _default_post_json(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self._default_json_request(url, "POST", payload)

    def _default_get_json(self, url: str) -> dict[str, Any]:
        return self._default_json_request(url, "GET", None)

    def _default_delete_json(
        self, url: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._default_json_request(url, "DELETE", payload)

    def _default_patch_json(
        self, url: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._default_json_request(url, "PATCH", payload)

    def _default_put_json(
        self, url: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._default_json_request(url, "PUT", payload)

    def _default_json_request(
        self, url: str, method: str, payload: dict[str, Any] | None
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        request = urllib.request.Request(
            url,
            data=(
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
                if payload is not None
                else None
            ),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                raw = response.read()
                value = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail: Any = None
            try:
                parsed = json.loads(exc.read())
                if isinstance(parsed, dict):
                    detail = parsed.get("detail")
            except (OSError, TypeError, ValueError):
                detail = None
            if isinstance(detail, dict):
                code = str(detail.get("code") or "request_rejected")
                message = SAFE_LOCAL_ERRORS.get(code)
                if message is None:
                    code = "request_rejected"
                    message = "The local Bigbox request was rejected"
            else:
                code = "request_rejected"
                message = "The local Bigbox request was rejected"
            raise LocalApiError(
                exc.code,
                code=code,
                message=message,
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Local Bigbox is unavailable") from exc
        except TimeoutError as exc:
            raise RuntimeError("Local Bigbox timed out") from exc
        if not isinstance(value, dict):
            raise TypeError("Local Bigbox returned an invalid JSON response")
        return value
