"""Regression checks for phone-to-desktop conversation synchronization."""

from pathlib import Path

APP_JS = Path(__file__).parents[1] / "web" / "static" / "app.js"


def test_remote_mobile_thread_is_restored_and_polled_on_desktop():
    script = APP_JS.read_text(encoding="utf-8")

    assert 'const REMOTE_THREAD_ID = "remote-mobile";' in script
    assert "await restoreThread(REMOTE_THREAD_ID);" in script
    assert "function scheduleRemoteSync()" in script
    assert "document.hidden ? 30_000 : 2_000" in script
    assert "scheduleRemoteSync();" in script
    assert 'document.addEventListener("visibilitychange"' in script
    assert "syncRemoteConversation();" in script
    assert 'sessionStorage.getItem("bigbox-thread-id") !== REMOTE_THREAD_ID' in script


def test_remote_sync_does_not_rerender_unchanged_sessions():
    script = APP_JS.read_text(encoding="utf-8")

    assert "session.updated_at === renderedSessionUpdatedAt" in script
    assert "renderedSessionUpdatedAt = session.updated_at;" in script
