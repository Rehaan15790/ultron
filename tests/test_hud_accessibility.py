"""
Static accessibility checks for the HUD (static/index.html).

These pin the WCAG 2.2 AA work so a later restyle cannot silently undo it.
They are deliberately structural; the behaviour (announcements, reflow,
reduced motion, forced colours) was verified in a real browser with axe-core.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

INDEX_HTML = Path(__file__).parent.parent / "static" / "index.html"


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []  # (tag, attrs dict)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def _html():
    return INDEX_HTML.read_text(encoding="utf-8")


def _tags():
    c = _Collector()
    c.feed(_html())
    return c.tags


def _by_id(id_):
    for tag, attrs in _tags():
        if attrs.get("id") == id_:
            return tag, attrs
    raise AssertionError(f"#{id_} not found")


def _css_var(name):
    m = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", _html())
    assert m, f"--{name} not defined"
    return m.group(1)


def _luminance(hex_):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_document_language_and_title():
    tags = _tags()
    html_attrs = next(a for t, a in tags if t == "html")
    assert html_attrs.get("lang") == "en"
    assert re.search(r"<title>[^<]+</title>", _html())


def test_landmarks_headings_and_skip_link():
    names = [t for t, _ in _tags()]
    for landmark in ("header", "main", "footer"):
        assert landmark in names
    assert names.count("h1") == 1
    assert names.count("h2") >= 3
    first_link = next(a for t, a in _tags() if t == "a")
    assert first_link.get("class") == "skip-link"
    assert first_link.get("href") == "#userInput"


def test_text_input_has_a_label():
    labels = [a for t, a in _tags() if t == "label"]
    assert any(a.get("for") == "userInput" for a in labels)


def test_feed_is_a_polite_log_and_alerts_are_assertive():
    _, feed = _by_id("terminal-log")
    assert feed.get("role") == "log"
    assert feed.get("aria-live") == "polite"
    assert feed.get("tabindex") == "0"  # scrollable region reachable by keyboard
    _, alert = _by_id("sr-alert")
    assert alert.get("role") == "alert"
    _, status = _by_id("sr-status")
    assert status.get("role") == "status"


def test_typewriter_does_not_announce_character_by_character():
    html = _html()
    # The visible, typing copy is hidden from AT; the full text is inserted once.
    assert "body.setAttribute('aria-hidden', 'true')" in html
    assert "spoken.textContent = text" in html


def test_telemetry_is_not_live():
    html = _html()
    start = html.index('class="telemetry-body"')
    end = html.index("</section>", start)
    assert "aria-live" not in html[start:end]


def test_mic_button_state_and_shortcut():
    tag, mic = _by_id("micButton")
    assert tag == "button"
    assert mic.get("type") == "button"
    assert mic.get("aria-pressed") == "false"
    assert "Alt+M" in mic.get("aria-keyshortcuts", "")
    # The shortcut is documented visibly, and the description is wired up.
    _, hint = _by_id("mic-hint")
    assert mic.get("aria-describedby") == "mic-hint"
    assert "ALT+M" in _html()
    assert "setAttribute('aria-pressed', 'true')" in _html()


def test_settings_toggles_are_persisted():
    for id_ in ("voiceToggle", "motionToggle"):
        tag, attrs = _by_id(id_)
        assert tag == "button" and "aria-pressed" in attrs
    html = _html()
    assert "ultron_voice_out" in html and "ultron_motion" in html
    assert "localStorage" in html


def test_reduced_motion_and_forced_colors_are_handled():
    html = _html()
    assert "@media (prefers-reduced-motion: reduce)" in html
    assert "@media (forced-colors: active)" in html
    assert ":focus-visible" in html


def test_decorative_visuals_are_hidden_from_assistive_tech():
    html = _html()
    for cls in ("substrate", "scanline", "core-stage"):
        assert re.search(rf'class="{cls}"[^>]*aria-hidden="true"', html), cls


def test_palette_contrast():
    surfaces = ["#050507", "#0b0b0f", "#0d0d12", "#121219", "#180e14"]
    for name in ("text", "text-dim", "text-mute", "crimson", "crimson-text", "amber", "ice"):
        fg = _css_var(name)
        worst = min(_contrast(fg, bg) for bg in surfaces)
        assert worst >= 4.5, f"--{name} {fg} is only {worst:.2f}:1"
    # Text field boundary: non-text contrast >= 3:1 (WCAG 1.4.11).
    edge = _css_var("field-edge")
    assert min(_contrast(edge, bg) for bg in ("#0b0b0f", "#121219")) >= 3.0


def test_no_dimming_opacity_on_feed_timestamps():
    html = _html()
    block = re.search(r"\.log-entry \.timestamp \{[^}]*\}", html).group(0)
    assert "opacity" not in block
