"""Static regression checks for the Tianji Pavilion control center."""

from pathlib import Path

ROOT = Path(__file__).parents[1] / "web" / "static"


def test_capability_center_exposes_all_primary_realms():
    html = (ROOT / "index.html").read_text(encoding="utf-8")

    for pane in ("models", "agents", "permissions", "skills", "mcp", "integrations"):
        assert f'data-config-pane="{pane}"' in html
        assert f'data-config-tab="{pane}"' in html
    assert 'id="skill-list"' in html
    assert 'id="mcp-form"' in html
    assert 'id="mcp-list"' in html
    assert 'id="permission-form"' in html


def test_capability_center_frontend_calls_management_api():
    script = (ROOT / "app.js").read_text(encoding="utf-8")

    assert 'apiFetch("/api/capabilities")' in script
    assert "/api/capabilities/skills/" in script
    assert '"/api/capabilities/mcp"' in script
    assert 'apiFetch("/api/capabilities/permissions"' in script
    assert "testMcp" not in script  # action is handled by one delegated card listener


def test_cultivation_theme_has_responsive_and_motion_styles():
    styles = (ROOT / "usage.css").read_text(encoding="utf-8")

    assert ".model-panel.config-center" in styles
    assert ".array-glyph" in styles
    assert "@keyframes array-spin" in styles
    assert "@media(max-width:860px)" in styles


def test_main_console_uses_bright_cultivation_shell():
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    assert "/* Bright immortal-cultivation shell */" in styles
    assert ".chat-workspace" in styles
    assert ".message-body" in styles
    assert 'font-family:"STKaiti","KaiTi",serif' in styles
