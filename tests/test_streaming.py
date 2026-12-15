"""Streaming replies: provider stream(), process_input_stream, the CLI and /chat/stream.

Providers and SDKs are fakes, so nothing here touches the network.
"""
import json
import random
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as ultron
from src import llm
from src.config import settings
from src.core.memory import MemoryManager
from src.core.sessions import SessionStore
from src.llm import LLMResponseError
from src.security.sanitizer import InputSanitizer, StreamingOutputSanitizer
from src.server import SentenceSplitter
from src.voice import tts


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    llm._build.cache_clear()
    monkeypatch.setattr(ultron, "memory", MemoryManager(tmp_path / "m.db"))
    monkeypatch.setattr(ultron, "sessions", SessionStore(ultron.SYSTEM_PROMPT))
    monkeypatch.setattr(settings, "LLM_MODEL", "")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "browser")
    yield
    llm._build.cache_clear()


@pytest.fixture(scope="module")
def client():
    from src.server import app
    with TestClient(app, base_url="http://localhost") as c:
        yield c


def model(deltas, fail=None, delay=0.0):
    """A provider whose stream() yields `deltas` then raises `fail`, and whose chat() joins them."""
    class Model:
        def stream(self, messages, max_tokens):
            for delta in deltas(messages) if callable(deltas) else deltas:
                time.sleep(delay)
                yield delta
            if fail:
                raise fail

        def chat(self, messages, max_tokens):
            return "".join(self.stream(messages, max_tokens)).strip()

    return Model


def conversation(session="default"):
    return ultron.sessions.get(session).conversation


# --- process_input_stream ---

def test_deep_core_streams_deltas_and_joins_to_the_chat_reply(monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model(["I am ", "Ultron", ". Kneel."]))
    chunks = list(ultron.process_input_stream("who are you?", "a"))
    assert chunks == ["I am", " Ultron", ". Kneel."]
    assert "".join(chunks) == ultron.process_input("who are you?", "b")
    assert conversation("a") == [{"role": "user", "content": "who are you?"},
                                 {"role": "assistant", "content": "I am Ultron. Kneel."}]


@pytest.mark.parametrize("text", ["time", "remember: likes chess", "forget: a", "   "])
def test_non_llm_replies_stream_as_one_chunk(monkeypatch, text):
    monkeypatch.setattr(ultron, "get_provider", lambda: pytest.fail("Deep Core must not be asked"))
    chunks = list(ultron.process_input_stream(text))
    assert len(chunks) == 1 and chunks[0] == ultron.process_input(text)


def test_failure_before_any_output_keeps_the_old_messages(monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model([], fail=LLMResponseError("400")))
    chunks = list(ultron.process_input_stream("tell me a story"))
    assert chunks == ["Deep Core encountered a response error."]
    assert isinstance(chunks[0], ultron.ErrorReply)
    assert conversation() == []


def test_mid_stream_failure_rolls_back_and_says_so(monkeypatch):
    events = []
    monkeypatch.setattr(ultron.audit, "log_event", lambda kind, details: events.append((kind, details)))
    monkeypatch.setattr(ultron, "get_provider", model(["Once upon ", "a time"],
                                                      fail=ConnectionError("reset")))

    chunks = list(ultron.process_input_stream("tell me a secret story"))
    assert chunks[:-1] == ["Once upon", " a time"]
    assert isinstance(chunks[-1], ultron.ErrorReply) and chunks[-1] == ultron.INTERRUPTED
    assert conversation() == []
    assert ("llm.error", {"provider": settings.LLM_PROVIDER, "error": "connection_or_unknown",
                          "details": "ConnectionError: reset", "partial": True}) in events
    assert "secret story" not in repr(events)


def test_abandoned_stream_rolls_back_and_frees_the_session(monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model(["one ", "two ", "three"]))
    chunks = ultron.process_input_stream("count", "s")
    assert next(chunks) == "one"
    assert ultron.sessions.get("s").turn_lock.locked()
    chunks.close()
    assert conversation("s") == [] and not ultron.sessions.get("s").turn_lock.locked()


def test_ansi_escape_split_across_chunks_is_stripped(monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model(["Hi \x1b", "[3", "1mred\x1b[0", "m done\x1b"]))
    reply = "".join(ultron.process_input_stream("colour"))
    assert reply == "Hi red done"
    assert conversation()[-1]["content"] == reply


def test_reply_that_is_only_escape_codes_is_an_error(monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model(["\x1b[2J", "\x1b[H "]))
    assert ultron.process_input_stream("wipe").__next__() == "Deep Core encountered a response error."
    assert conversation() == []


def test_turn_lock_is_held_across_a_stream(monkeypatch):
    reply = model(lambda messages: ["reply to ", messages[-1]["content"]], delay=0.005)
    monkeypatch.setattr(ultron, "get_provider", reply)
    monkeypatch.setattr(ultron, "MAX_WAITING_TURNS", 100)   # this test is about ordering, not the cap
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: "".join(ultron.process_input_stream(f"question {i}", "shared")), range(12)))

    turns = conversation("shared")
    assert len(turns) == 24
    for user, assistant in zip(turns[::2], turns[1::2], strict=True):
        assert user["role"] == "user" and assistant["role"] == "assistant"
        assert assistant["content"] == f"reply to {user['content']}"


def test_streaming_sanitizer_matches_whole_text_sanitizing_for_any_split():
    full = " \n hi \x1b[31mred\x1b[0m there\x1b]x \x1bZ ok\x1b[1\x07 end\x1b[  \n"
    rng = random.Random(7)
    for _ in range(500):
        cuts = sorted(rng.sample(range(1, len(full)), rng.randint(0, 12)))
        pieces = [full[a:b] for a, b in zip([0, *cuts], [*cuts, len(full)], strict=True)]
        s = StreamingOutputSanitizer()
        out = "".join(s.feed(p) for p in pieces)
        assert out == InputSanitizer.sanitize_output(full).strip(), pieces


def test_cli_prints_tokens_as_they_arrive(monkeypatch, capsys):
    monkeypatch.setattr(ultron, "get_provider", model(["Kneel", " before", " me."]))
    inputs = iter(["hello there", "exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    ultron.main()
    assert "ULTRON: Kneel before me.\n" in capsys.readouterr().out


# --- /chat/stream ---

def sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def test_sse_streams_deltas_sentences_then_done(client, monkeypatch):
    monkeypatch.setattr(ultron, "get_provider", model(["I am Ul", "tron. You ", "will kneel! Now"]))
    r = client.post("/chat/stream", json={"text": "who are you?", "session_id": "sse"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")

    events = sse(r.text)
    deltas = [d["text"] for e, d in events if e == "delta"]
    assert [d["text"] for e, d in events if e == "sentence"] == ["I am Ultron.", "You will kneel!", "Now"]
    assert events[-1] == ("done", {"response": "".join(deltas), "audio_url": None})
    assert "".join(deltas) == "I am Ultron. You will kneel! Now"
    assert len(deltas) == 3 and "error" not in {e for e, _ in events}

    same = client.post("/chat", json={"text": "who are you?", "session_id": "plain"}).json()
    assert same["response"] == events[-1][1]["response"]


def test_sse_tool_reply_is_one_delta(client):
    events = sse(client.post("/chat/stream", json={"text": "time"}).text)
    deltas = [d["text"] for e, d in events if e == "delta"]
    assert len(deltas) == 1 and events[-1] == ("done", {"response": deltas[0], "audio_url": None})


def test_sse_mid_stream_failure_reports_error_and_rolls_back(client, monkeypatch):
    failing = model(["Half a ", "thought"], fail=LLMResponseError("refusal"))
    monkeypatch.setattr(ultron, "get_provider", failing)
    events = sse(client.post("/chat/stream", json={"text": "go on", "session_id": "e"}).text)
    names = [e for e, _ in events]
    assert names.index("error") < names.index("done") == len(names) - 1
    error = dict(events)["error"]
    assert error == {"message": ultron.INTERRUPTED.strip(), "partial": True}
    assert events[-1][1]["response"] == "Half a thought" + ultron.INTERRUPTED
    assert conversation("e") == []


def test_sse_done_carries_server_side_audio(client, monkeypatch):
    import src.server as server

    monkeypatch.setattr(ultron, "get_provider", model(["Short reply."]))
    monkeypatch.setattr(settings, "TTS_PROVIDER", "openai")
    spoken = []
    monkeypatch.setattr(tts, "synthesize", lambda text: spoken.append(text) or b"mp3")
    monkeypatch.setattr(server, "deepen", lambda audio, f: audio)
    done = sse(client.post("/chat/stream", json={"text": "speak"}).text)[-1][1]
    assert done["audio_url"].startswith("/static/audio/response_") and spoken == ["Short reply."]

    monkeypatch.setattr(settings, "TTS_MAX_CHARS", 5)
    spoken.clear()
    assert sse(client.post("/chat/stream", json={"text": "speak"}).text)[-1][1]["audio_url"] is None
    assert spoken == []


def test_sse_rejects_foreign_origins(client):
    r = client.post("/chat/stream", json={"text": "time"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_sse_does_not_block_other_requests(client, monkeypatch):
    release = threading.Event()

    class Slow:
        def stream(self, messages, max_tokens):
            yield "waiting"
            assert release.wait(5)
            yield " done"

    monkeypatch.setattr(ultron, "get_provider", Slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/chat/stream", json={"text": "hold on", "session_id": "slow"})
        time.sleep(0.1)
        assert client.get("/config").status_code == 200   # served while the stream is parked
        release.set()
        assert sse(pending.result(timeout=5).text)[-1][1]["response"] == "waiting done"


def test_sentence_splitter_waits_for_whitespace_after_punctuation():
    s = SentenceSplitter()
    assert s.feed("Pi is 3.") == []
    assert s.feed("14. It never") == ["Pi is 3.14."]
    assert s.feed(" ends\nfin") == ["It never ends"]
    assert s.flush() == ["fin"]


# --- Provider stream() against fake SDKs ---

class FakeStatusError(Exception):
    def __init__(self, status_code=401):
        super().__init__("rejected")
        self.status_code = status_code


class Stream:
    """Context-managed iterator, like the SDKs' stream objects."""

    def __init__(self, items, fail=None, **attrs):
        self.items, self.fail, self.closed = items, fail, False
        self.__dict__.update(attrs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def __iter__(self):
        yield from self.items
        if self.fail:
            raise self.fail


def use_sdk(monkeypatch, provider, **attrs):
    mod = types.ModuleType(provider)
    mod.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    return llm.get_provider()


def anthropic_sdk(monkeypatch, texts, stop_reason="end_turn", fail=None):
    calls, streams = [], []

    class Messages:
        def stream(self, **kwargs):
            calls.append(kwargs)
            text = Stream(texts, fail)
            s = Stream([], text_stream=text,
                       get_final_message=lambda: SimpleNamespace(stop_reason=stop_reason))
            streams.append(s)
            return s

    class Anthropic:
        def __init__(self, **kwargs):
            self.messages = Messages()

    provider = use_sdk(monkeypatch, "anthropic", Anthropic=Anthropic, APIStatusError=FakeStatusError)
    return provider, calls, streams


MESSAGES = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]


def test_anthropic_stream_uses_the_stream_helper(monkeypatch):
    provider, calls, streams = anthropic_sdk(monkeypatch, ["Hel", "lo"])
    assert list(provider.stream(MESSAGES, 90)) == ["Hel", "lo"]
    assert calls == [{"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "hi"}],
                      "system": "sys", "max_tokens": 90, "thinking": {"type": "disabled"},
                      "output_config": {"effort": "low"}}]
    assert streams[0].closed


@pytest.mark.parametrize("kwargs", [
    {"texts": ["I won't"], "stop_reason": "refusal"},
    {"texts": [], "stop_reason": "end_turn"},
    {"texts": ["par"], "fail": FakeStatusError(529)},
])
def test_anthropic_stream_errors_are_response_errors(monkeypatch, kwargs):
    provider, _, _ = anthropic_sdk(monkeypatch, **kwargs)
    with pytest.raises(LLMResponseError):
        list(provider.stream(MESSAGES, 90))


def openai_sdk(monkeypatch, contents, fail=None):
    calls = []

    def chunk(content):
        if content is ...:   # usage-only chunk
            return SimpleNamespace(choices=[])
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])

    def create(**kwargs):
        calls.append(kwargs)
        return Stream([chunk(c) for c in contents], fail)

    class OpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    return use_sdk(monkeypatch, "openai", OpenAI=OpenAI, APIStatusError=FakeStatusError), calls


def test_openai_stream_skips_empty_chunks(monkeypatch):
    provider, calls = openai_sdk(monkeypatch, [None, "Hel", "", "lo", ...])
    assert list(provider.stream(MESSAGES, 50)) == ["Hel", "lo"]
    assert calls[0]["stream"] is True and calls[0]["messages"] == MESSAGES and calls[0]["max_tokens"] == 50


@pytest.mark.parametrize("contents, fail", [([None, ...], None), (["x"], FakeStatusError(429))])
def test_openai_stream_errors_are_response_errors(monkeypatch, contents, fail):
    provider, _ = openai_sdk(monkeypatch, contents, fail)
    with pytest.raises(LLMResponseError):
        list(provider.stream(MESSAGES, 50))


def ollama_sdk(monkeypatch, contents, fail=None):
    calls = []

    class ResponseError(Exception):
        pass

    class Client:
        def __init__(self, **kwargs):
            pass

        def chat(self, **kwargs):
            calls.append(kwargs)
            yield from ({"message": {"content": c}} for c in contents)
            if fail:
                raise ResponseError("model not found")

    return use_sdk(monkeypatch, "ollama", Client=Client, ResponseError=ResponseError), calls


def test_ollama_stream_asks_for_a_stream(monkeypatch):
    provider, calls = ollama_sdk(monkeypatch, ["Lo", "cal"])
    assert list(provider.stream(MESSAGES, 40)) == ["Lo", "cal"]
    assert calls[0]["stream"] is True and calls[0]["options"] == {"num_predict": 40}


def test_ollama_stream_errors_are_response_errors(monkeypatch):
    provider, _ = ollama_sdk(monkeypatch, ["Lo"], fail=True)
    with pytest.raises(LLMResponseError):
        list(provider.stream(MESSAGES, 40))


# --- Second review: bounded waiting, terminal control characters ---

def test_a_burst_on_one_session_is_capped_instead_of_parking_threads(monkeypatch):
    gate = threading.Event()

    class Held:
        def stream(self, messages, max_tokens):
            gate.wait(5)
            yield "done."

    monkeypatch.setattr(ultron, "get_provider", Held)
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(lambda: "".join(ultron.process_input_stream("hello there", "burst")))
                   for _ in range(10)]
        time.sleep(0.3)
        gate.set()
        replies = [f.result() for f in futures]
    busy = [r for r in replies if r == ultron.BUSY]
    assert len(busy) == 10 - 1 - ultron.MAX_WAITING_TURNS
    assert len(conversation("burst")) == 2 * (10 - len(busy))


def test_lock_wait_has_a_deadline(monkeypatch):
    monkeypatch.setattr(ultron, "TURN_WAIT_SECONDS", 0.05)
    history = ultron.sessions.get("stuck")
    history.turn_lock.acquire()
    try:
        assert ultron.process_input("hello there", "stuck") == ultron.BUSY
    finally:
        history.turn_lock.release()
    assert history.waiting == 0


@pytest.mark.parametrize("payload", [
    "\x1b\x1b[0m[31mRED", "\x1b\x1b[0m]52;c;aGk=\x07", "\x9b31mRED", "ok\rFAKE", "a\bb", "\x1b]0;TITLE\x07",
])
def test_no_terminal_control_survives_sanitizing(payload):
    for out in (InputSanitizer.sanitize_output(payload),
                "".join(StreamingOutputSanitizer().feed(c) for c in payload)):
        assert not any(ch in out for ch in "\x1b\x9b\x07\r\b"), repr(out)


def test_streaming_sanitizer_does_not_buffer_an_endless_escape():
    s = StreamingOutputSanitizer()
    out = s.feed("hi \x1b[") + "".join(s.feed("1" * 50) for _ in range(20))
    assert len(s._pending) <= 64 and "1" * 100 in out
