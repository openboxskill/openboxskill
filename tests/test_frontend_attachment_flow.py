"""Regression checks for the attachment submission user experience."""

from pathlib import Path

APP_JS = Path(__file__).parents[1] / "web" / "static" / "app.js"


def test_attachment_submission_snapshots_and_clears_composer_immediately():
    script = APP_JS.read_text(encoding="utf-8")

    snapshot = script.index("const submittedAttachments = [...pendingAttachments];")
    clear = script.index("pendingAttachments = [];", snapshot)
    request = script.index('apiFetch("/api/ag-ui"', snapshot)

    assert snapshot < clear < request
    assert "attachment_ids: submittedAttachments.map((item) => item.id)" in script
    assert "正在读取附件并处理…" in script
    assert 'streamMessage.querySelector(".message-meta strong")' in script
