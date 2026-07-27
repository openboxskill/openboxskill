import threading
import time
from pathlib import Path
from typing import Any

from mobile.connector.bigbox_adapter import BigboxAdapter
from mobile.connector.client import Connector
from mobile.connector.service import start_remote_connector
from mobile.protocol.envelope import (
    EncryptedEnvelope,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
    generate_key,
)


class FakeRelay:
    def __init__(self, incoming: dict[str, Any] | None) -> None:
        self.incoming = incoming
        self.published: list[dict[str, Any]] = []
        self.acknowledged: list[str] = []
        self.heartbeats = 0
        self.blob_source = None
        self.deleted_blobs: list[str] = []

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def next_message(self) -> dict[str, Any] | None:
        return self.incoming

    def publish(self, envelope: dict[str, Any]) -> None:
        self.published.append(envelope)

    def acknowledge(self, message_id: str) -> None:
        self.acknowledged.append(message_id)

    def download_blob(self, _blob_id: str, destination) -> None:
        destination.write_bytes(self.blob_source.read_bytes())

    def delete_blob(self, blob_id: str) -> None:
        self.deleted_blobs.append(blob_id)


def test_bigbox_adapter_sends_local_api_bearer_token(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"status":"ok"}'

    def open_request(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(
        "mobile.connector.bigbox_adapter.urllib.request.urlopen",
        open_request,
    )
    adapter = BigboxAdapter(api_token="local-web-token")

    assert adapter._default_post_json(
        "http://127.0.0.1:8000/api/mobile-history",
        {},
    ) == {"status": "ok"}
    assert captured["request"].get_header("Authorization") == (
        "Bearer local-web-token"
    )


def test_bigbox_adapter_extracts_the_public_result():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "处理完成"},
        }

    adapter = BigboxAdapter("http://127.0.0.1:9876", post_json=post)

    assert adapter.invoke({"type": "text", "text": "执行任务"}) == {
        "type": "text",
        "text": "处理完成",
        "agent": "work_agent",
        "task_type": "work",
    }
    assert calls == [
        (
            "http://127.0.0.1:9876/api/chat",
            {
                "message": "执行任务",
                "attachment_ids": [],
                "thread_id": "remote-mobile",
            },
        )
    ]


def test_bigbox_adapter_returns_mobile_projects_and_forwards_selection():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/mobile-projects"):
            return {
                "items": [
                    {
                        "name": "demo",
                        "path": "C:\\Projects\\demo",
                        "kind": "Python",
                    }
                ]
            }
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "ok"},
        }

    adapter = BigboxAdapter(post_json=post)
    projects = adapter.invoke({"type": "project_request"})
    context = {
        "project_name": "demo",
        "project_path": "C:\\Projects\\demo",
        "relative_path": ".",
        "selected_files": [],
    }
    adapter.invoke({"type": "text", "text": "检查项目", "project_context": context})

    assert projects["items"][0]["name"] == "demo"
    assert calls[-1][1]["project_context"] == context


def test_bigbox_adapter_accepts_the_serialized_web_api_shape():
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "routing": {
                "selected_agent": "manager_agent",
                "task_type": "conversation",
            },
            "output": {"result": "远程连接成功"},
        }
    )

    assert adapter.invoke({"type": "text", "text": "测试"}) == {
        "type": "text",
        "text": "远程连接成功",
        "agent": "manager_agent",
        "task_type": "conversation",
    }


def test_bigbox_adapter_never_sends_an_empty_mobile_reply():
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "routing": {
                "selected_agent": "work_agent",
                "task_type": "coding",
            },
            "output": {"result": "   "},
        }
    )

    result = adapter.invoke({"type": "text", "text": "再看看 cursor"})

    assert result["text"] == (
        "任务已经执行，但 Agent 没有返回文字结果。"
        "请重试一次，或补充更具体的要求。"
    )


def test_bigbox_adapter_returns_history_without_running_an_agent():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {
            "messages": [
                {"id": "one", "role": "user", "content": "以前的问题"},
                {"id": "two", "role": "assistant", "content": "以前的回答"},
            ],
            "updated_at": "2026-07-26T12:00:00Z",
        }

    result = BigboxAdapter(post_json=post).invoke({"type": "history_request"})

    assert result["type"] == "history"
    assert len(result["messages"]) == 2
    assert calls == [("http://127.0.0.1:8000/api/mobile-history", {})]


def test_bigbox_adapter_stages_remote_attachment_before_chat():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/attachments"):
            return {"id": "a" * 32}
        return {
            "routing": {"selected_agent": "knowledge_agent", "task_type": "knowledge"},
            "output": {"result": "附件已分析"},
        }

    result = BigboxAdapter(post_json=post).invoke(
        {
            "type": "attachment",
            "text": "分析文件",
            "filename": "brief.md",
            "content_type": "text/markdown",
            "data_base64": "ZGVtbw==",
        }
    )

    assert result["text"] == "附件已分析"
    assert calls[0][0].endswith("/api/attachments")
    assert calls[1][1]["attachment_ids"] == ["a" * 32]


def test_bigbox_adapter_archives_knowledge_without_an_llm_chat():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {"status": "saved", "name": "note.md"}

    result = BigboxAdapter(post_json=post).invoke(
        {"type": "knowledge_note", "text": "客户更喜欢简洁的周报"}
    )

    assert result["task_type"] == "knowledge_archive"
    assert calls == [
        (
            "http://127.0.0.1:8000/api/knowledge-notes",
            {
                "content": "客户更喜欢简洁的周报",
                "title": "手机记录",
                "source": "android",
            },
        )
    ]


def test_connector_decrypts_invokes_encrypts_and_only_then_acknowledges():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "你好"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "selected_agent": "knowledge_agent",
            "task_type": "knowledge",
            "final_result": {"result": "你好，我在线"},
        }
    )

    handled = Connector(relay, adapter, key).process_once()

    assert handled is True
    assert relay.heartbeats == 1
    assert relay.acknowledged == [incoming.message_id]
    returned = EncryptedEnvelope.from_dict(relay.published[0])
    assert decrypt_payload(key, returned) == {
        "type": "text",
        "text": "你好，我在线",
        "agent": "knowledge_agent",
        "task_type": "knowledge",
        "in_reply_to": incoming.message_id,
    }


def test_connector_releases_queue_and_reports_when_bigbox_fails():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "你好"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})

    def fail(_url, _payload):
        raise RuntimeError("offline")

    adapter = BigboxAdapter(post_json=fail)

    assert Connector(relay, adapter, key).process_once() is True

    assert relay.acknowledged == [incoming.message_id]
    returned = EncryptedEnvelope.from_dict(relay.published[0])
    payload = decrypt_payload(key, returned)
    assert payload["task_type"] == "remote_processing_failed"
    assert payload["in_reply_to"] == incoming.message_id
    assert "消息已经送达电脑" in payload["text"]


def test_connector_heartbeat_continues_while_bigbox_is_busy():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "执行长任务"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    def slow_post(_url, _payload):
        entered.set()
        release.wait(timeout=2)
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "完成"},
        }

    connector = Connector(relay, BigboxAdapter(post_json=slow_post), key)
    worker = threading.Thread(
        target=connector.run_forever,
        kwargs={
            "stop_event": stopped,
            "poll_seconds": 0.01,
            "heartbeat_seconds": 0.02,
        },
    )
    worker.start()
    assert entered.wait(timeout=1)
    time.sleep(0.08)
    assert relay.heartbeats >= 3
    release.set()
    stopped.set()
    worker.join(timeout=1)
    assert not worker.is_alive()


def test_connector_stream_decrypts_blob_attachment_and_deletes_after_reply(tmp_path):
    key = generate_key()
    source = tmp_path / "phone-note.md"
    encrypted = tmp_path / "phone-note.blob"
    source.write_text("# 手机记录\n这是一个大文件链路测试。", encoding="utf-8")
    file_metadata = encrypt_file(key, source, encrypted)
    incoming = encrypt_payload(
        key,
        {
            "type": "blob_attachment",
            "blob_id": "blob-123",
            "nonce": file_metadata["nonce"],
            "filename": source.name,
            "content_type": "text/markdown",
            "text": "存入知识库并总结",
        },
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    relay.blob_source = encrypted
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/attachments/local"):
            assert Path(payload["path"]).read_text(encoding="utf-8") == source.read_text(
                encoding="utf-8"
            )
            return {"id": "b" * 32}
        return {
            "routing": {"selected_agent": "knowledge_agent", "task_type": "knowledge"},
            "output": {"result": "已完成"},
        }

    handled = Connector(
        relay,
        BigboxAdapter(post_json=post),
        key,
        download_dir=tmp_path / "downloads",
    ).process_once()

    assert handled is True
    assert calls[0][0].endswith("/api/attachments/local")
    assert relay.acknowledged == [incoming.message_id]
    assert relay.deleted_blobs == ["blob-123"]
    assert list((tmp_path / "downloads").iterdir()) == []


def test_remote_connector_is_disabled_without_private_config(tmp_path):
    assert (
        start_remote_connector(
            "http://127.0.0.1:8000",
            tmp_path / "missing.env",
        )
        is None
    )
