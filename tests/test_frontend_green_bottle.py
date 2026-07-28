from pathlib import Path

ROOT = Path(__file__).parents[1] / "web" / "static"


def test_green_bottle_markup_is_accessible_and_lives_beside_composer():
    html = (ROOT / "index.html").read_text(encoding="utf-8")

    assert 'id="green-bottle-stage"' in html
    assert 'id="green-bottle-trigger"' in html
    assert 'aria-label="小绿瓶"' in html
    assert 'id="green-bottle-menu-toggle"' in html
    assert 'id="green-bottle-menu"' in html
    assert 'data-bottle-effect="heal"' in html
    assert 'data-bottle-effect="boost"' in html
    assert 'data-bottle-effect="memory"' in html
    assert 'id="green-bottle-slip"' in html
    assert 'aria-live="polite"' in html
    assert 'class="green-bottle-aura"' in html
    assert "green-bottle-ritual-ring-a" in html
    assert "green-bottle-rune-trace" in html
    assert 'id="green-bottle-gold"' in html
    assert html.index('id="green-bottle-stage"') < html.index('id="submit-button"')


def test_green_bottle_visual_system_covers_states_and_accessibility():
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    for state in (
        "healthy",
        "attention",
        "critical",
        "diagnosing",
        "applying",
        "boosted",
        "memory_ready",
    ):
        assert f'[data-state="{state}"]' in styles
    assert "@keyframes bottle-awaken" in styles
    assert "@keyframes bottle-idle-float" in styles
    assert "@keyframes bottle-liquid-front" in styles
    assert "@keyframes bottle-moonfall" in styles
    assert "@keyframes bottle-rune-inscribe" in styles
    assert "@keyframes bottle-ritual-ring" in styles
    assert "prefers-reduced-motion:reduce" in styles.replace(" ", "")
    assert ".green-bottle-slip" in styles
    assert ".green-bottle-effect-menu" in styles


def test_green_bottle_script_preserves_real_progress_and_confirmation():
    script = (ROOT / "app.js").read_text(encoding="utf-8")

    assert '"/api/green-bottle/diagnose"' in script
    assert '"/api/green-bottle/apply"' in script
    assert "GREEN_BOTTLE_RITUAL_MS = 2500" in script
    assert 'event.key === "Escape"' in script
    assert '"pointerdown"' in script
    assert "green-bottle-sound-enabled" in script
    assert "AudioContext" in script
    assert 'effect === "heal"' in script
    assert "requires_confirmation" in script
    assert "Promise.all" in script
    assert "finishGreenBottleAnimation" in script
