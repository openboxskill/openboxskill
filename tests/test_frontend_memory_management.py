"""The local console exposes real memory-management controls."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")


def test_memory_pane_has_scope_status_and_knowledge_surfaces():
    for marker in (
        'data-config-tab="memory"',
        'data-config-pane="memory"',
        'id="memory-search"',
        'id="memory-status"',
        'id="memory-list"',
        'id="knowledge-list"',
        "可审计遗忘",
    ):
        assert marker in HTML


def test_memory_actions_call_authoritative_apis_with_confirmation():
    assert 'apiFetch(`/api/memories/${encodeURIComponent(item.memory_id)}/${action}`' in JS
    assert 'apiFetch(`/api/knowledge/${encodeURIComponent(item.name)}?confirm=true`' in JS
    assert "原始审计记录仍会保留" in JS
    assert "这会删除本机权威 Markdown 知识文件" in JS


def test_memory_cards_distinguish_physical_erasure_states():
    for marker in (
        "MEMORY_ERASURE_LABELS",
        "item.sidecar_erasure",
        "已从召回屏蔽，侧车擦除待执行",
        "侧车物理擦除排队中",
        "侧车物理擦除处理中",
        "侧车副本已物理擦除",
        "侧车擦除状态不可验证",
        "detail.message",
    ):
        assert marker in JS


def test_user_profile_pane_exposes_versioned_field_management():
    for marker in (
        'id="profile-revision"',
        'id="profile-field-form"',
        'id="profile-field-name"',
        'id="profile-field-type"',
        'id="profile-field-value"',
        'id="profile-field-list"',
        'id="profile-event-list"',
    ):
        assert marker in HTML


def test_user_profile_actions_use_revision_conflicts_and_explicit_delete_confirmation():
    assert 'apiFetch("/api/user-profile")' in JS
    assert 'expected_revision: profileRevision' in JS
    assert "expected_revision=${profileRevision}&confirm=true" in JS
    assert "encodeURIComponent(field.name)" in JS
    assert "await loadUserProfile()" in JS
    assert "JSON.parse(raw)" in JS
