"""
Static checks that the HUD follows the server's provider modes (GET /config).

The behaviour itself (recognition results reaching /chat, sentence-queued
speechSynthesis, cancel on Escape / VOICE OUT / a new directive, the
unsupported-browser message) was verified in Chromium with the Web Speech
APIs stubbed; these pin the wiring so a refactor cannot quietly drop it.
"""

import re
from pathlib import Path

INDEX_HTML = Path(__file__).parent.parent / "static" / "index.html"


def _html():
    return INDEX_HTML.read_text(encoding="utf-8")


def _script():
    html = _html()
    return html[html.index("<script>"):html.index("</script>")]


def test_config_is_fetched_with_a_relative_url():
    js = _script()
    assert "fetch('/config')" in js
    # OriginGuard: every request stays same-origin.
    for url in re.findall(r"fetch\(\s*['\"`]([^'\"`]+)", js):
        assert url.startswith("/"), url


def test_no_html_parsing_sinks_in_script():
    # Comments explain why innerHTML is banned; only code counts.
    js = re.sub(r"/\*.*?\*/", "", _script(), flags=re.S)
    js = re.sub(r"(?m)^\s*//.*$|\s//\s.*$", "", js)
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in js, sink


def test_browser_speech_recognition_wiring():
    js = _script()
    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in js
    assert "rec.continuous = false" in js
    assert "rec.interimResults = true" in js
    assert "CONFIG.language || navigator.language" in js
    # The final transcript goes through the same path as typed input.
    assert "sendMessage(text, true)" in js
    for code in ("not-allowed", "no-speech", "network"):
        assert f"'{code}'" in js


def test_unsupported_browser_keeps_mic_focusable_and_explains():
    js = _script()
    assert "setAttribute('aria-disabled', 'true')" in js
    assert "not available in this browser" in js
    assert '.btn.mic[aria-disabled="true"]' in _html()


def test_browser_speech_synthesis_wiring():
    js = _script()
    assert "voiceschanged" in js
    assert "new SpeechSynthesisUtterance" in js
    assert "VOICE_PITCH = 0.7" in js and "VOICE_RATE = 0.95" in js
    # Sentence queue against Chrome's ~15s utterance cutoff.
    assert "function speechChunks" in js
    # Same length cap as the server-side engines.
    assert "CONFIG.tts_max_chars" in js
    # Cancelled on a new request, on Escape and when VOICE OUT goes off.
    assert js.count("stopSpeech()") >= 4
    assert "synth.cancel()" in js


def test_active_modes_are_shown_in_the_top_rail():
    html = _html()
    for id_ in ("model-chip", "stt-chip", "tts-chip"):
        assert f'id="{id_}"' in html
    # A hidden VOICE OUT toggle (TTS_PROVIDER=none) must really disappear,
    # despite .toggle setting display.
    assert "[hidden] { display: none !important; }" in html
    assert "voiceToggle.hidden" in _script()


def test_replies_stream_from_chat_stream_with_a_chat_fallback():
    js = _script()
    assert "fetch('/chat/stream', request)" in js
    assert "res.body.getReader()" in js and "new TextDecoder()" in js
    # Older servers (404) or a stream that fails before any event: POST /chat.
    assert "fetch('/chat', request)" in js
    assert "StreamUnavailable" in js
    # The SSE parser copes with \r\n, \r and \n line endings and split chunks.
    assert r"/\r\n|\r|\n/" in js
    for event in ("'delta'", "'sentence'", "'error'", "'done'"):
        assert f"name === {event}" in js, event


def test_streamed_text_is_appended_as_text_and_announced_once():
    js = _script()
    assert "body.textContent += piece" in js
    assert "setAttribute('aria-busy', 'true')" in js
    assert "setAttribute('aria-busy', 'false')" in js
    # Deltas fill a quiet entry; the complete reply is announced at `done`,
    # and a failed turn goes to the assertive region.
    assert "makeEntry('ai', 'ULTRON: ', { quiet: true })" in js
    assert "announce(`ULTRON: ${said}`)" in js
    assert "announce(String(data.message ?? 'Deep Core error.'), true)" in js
    # Latency readout: time to first token, then total.
    assert "recordLatency(ttft)" in js


def test_streamed_reply_is_spoken_per_sentence_and_cancellable():
    js = _script()
    assert "function speechQueue()" in js
    assert "speech.queue(sentence)" in js
    # The tts_max_chars cap stops queuing further sentences.
    assert "speechCapped = true" in js
    # A request in flight is aborted on a new directive, Escape, VOICE OUT
    # off and mic start.
    assert "new AbortController()" in js and "signal: ctrl.signal" in js
    assert js.count("abortChat()") >= 4
