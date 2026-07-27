import json
from unittest.mock import patch

from tools.cursor_cloud_tool import CursorCloudTool


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return json.dumps(self.payload).encode()


@patch("tools.cursor_cloud_tool.urlopen")
def test_cursor_cloud_creates_v1_agent_with_basic_auth(urlopen):
    urlopen.return_value = FakeResponse(
        {"agent": {"id": "bc-123"}, "run": {"id": "run-123"}}
    )
    tool = CursorCloudTool("secret")

    result = json.loads(
        tool.create_agent(
            "Review and fix tests",
            "https://github.com/example/project",
        )
    )

    request = urlopen.call_args.args[0]
    body = json.loads(request.data)
    assert request.full_url == "https://api.cursor.com/v1/agents"
    assert request.headers["Authorization"].startswith("Basic ")
    assert "secret" not in request.headers["Authorization"]
    assert body["autoCreatePR"] is False
    assert result["agent"]["id"] == "bc-123"


@patch("tools.cursor_cloud_tool.urlopen")
def test_cursor_cloud_reads_official_run_usage(urlopen):
    urlopen.return_value = FakeResponse(
        {"totalUsage": {"inputTokens": 10, "outputTokens": 5}}
    )
    tool = CursorCloudTool("secret")

    result = json.loads(tool.get_usage("bc-123", "run-123"))

    request = urlopen.call_args.args[0]
    assert request.full_url.endswith("/v1/agents/bc-123/usage?runId=run-123")
    assert result["totalUsage"]["inputTokens"] == 10


def test_cursor_cloud_rejects_non_github_repository():
    tool = CursorCloudTool("secret")

    try:
        tool.create_agent("task", "https://example.com/repo")
    except ValueError as exc:
        assert "GitHub" in str(exc)
    else:
        raise AssertionError("non-GitHub repository should be rejected")
