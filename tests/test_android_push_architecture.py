from pathlib import Path

ANDROID = Path("mobile/android/app/src/main")


def test_push_service_is_the_only_relay_consumer():
    kotlin_files = list((ANDROID / "java").rglob("*.kt"))
    consumers = [
        path
        for path in kotlin_files
        if ".next()" in path.read_text(encoding="utf-8")
    ]
    assert [path.name for path in consumers] == ["PushPollingService.kt"]


def test_push_ack_happens_after_durable_inbox_commit():
    service = (
        ANDROID
        / "java/com/bigbox/remote/service/PushPollingService.kt"
    ).read_text(encoding="utf-8")
    assert service.index("inbox.append") < service.index("api.acknowledge")


def test_manifest_contains_notification_service_without_microphone():
    manifest = (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "android.permission.POST_NOTIFICATIONS" in manifest
    assert "android.permission.FOREGROUND_SERVICE_DATA_SYNC" in manifest
    assert ".service.PushPollingService" in manifest
    assert "android.permission.RECORD_AUDIO" not in manifest


def test_chat_ui_consumes_local_inbox_not_relay_queue():
    main = (
        ANDROID / "java/com/bigbox/remote/MainActivity.kt"
    ).read_text(encoding="utf-8")
    assert "inbox.pending()" in main
    assert "api.next()" not in main
    assert "HoldToTalkButton" not in main
