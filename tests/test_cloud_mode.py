"""Cloud mode: provider selection, SDK call shapes, error handling, and voice routing.

Every SDK is replaced by a fake module in sys.modules, so nothing here needs
the real packages or the network.
"""
import os
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as ultron
from src import llm
from src.config import settings
from src.core.memory import MemoryManager
from src.core.sessions import SessionStore
from src.llm import providers
from src.voice import stt, tts

ROOT = Path(__file__).parent.parent
SECRET = "test-secret-value-123"


class FakeStatusError(Exception):
    def __init__(self, status_code=401):
        super().__init__("rejected")
        self.status_code = status_code


def fake_anthropic(reply="Hello, human.", stop_reason="end_turn", raises=None):
    calls = []

    class Messages:
        def create(self, **kwargs):
            calls.append(kwargs)
            if raises:
                raise raises
            return SimpleNamespace(
                content=[
                    SimpleNamespace(type="thinking", thinking=""),
                    SimpleNamespace(type="text", text=reply),
                ],
                stop_reason=stop_reason,
            )

    class Anthropic:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})
            self.messages = Messages()

    mod = types.ModuleType("anthropic")
    mod.Anthropic, mod.APIStatusError, mod.calls = Anthropic, FakeStatusError, calls
    return mod


def fake_openai(reply="Hello from a compatible endpoint.", raises=None):
    calls = []

    def record(kind, result):
        def create(**kwargs):
            calls.append((kind, kwargs))
            if raises:
                raise raises
            return result
        return SimpleNamespace(create=create)

    class OpenAI:
        def __init__(self, **kwargs):
            calls.append(("client", kwargs))
            choice = SimpleNamespace(message=SimpleNamespace(content=reply))
            self.chat = SimpleNamespace(completions=record("chat", SimpleNamespace(choices=[choice])))
            self.audio = SimpleNamespace(
                transcriptions=record("stt", SimpleNamespace(text=" I am Ultron. ")),
                speech=record("tts", SimpleNamespace(content=b"ID3-fake-mp3")),
            )

    mod = types.ModuleType("openai")
    mod.OpenAI, mod.APIStatusError, mod.calls = OpenAI, FakeStatusError, calls
    return mod


def fake_ollama(raises=None):
    calls = []

    class ResponseError(Exception):
        pass

    class Client:
        def __init__(self, **kwargs):
            calls.append({"client": kwargs})

        def chat(self, **kwargs):
            calls.append(kwargs)
            if raises:
                raise raises(ResponseError)
            return {"message": {"content": "Local reply."}}

    mod = types.ModuleType("ollama")
    mod.Client, mod.ResponseError, mod.calls = Client, ResponseError, calls
    return mod


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    llm._build.cache_clear()
    tts._clients.clear()
    stt.cloud_transcriber._client = None
    monkeypatch.setattr(ultron, "memory", MemoryManager(tmp_path / "m.db"))
    monkeypatch.setattr(ultron, "sessions", SessionStore(ultron.SYSTEM_PROMPT))
    blank = ("LLM_MODEL", "LLM_BASE_URL", "STT_BASE_URL", "TTS_BASE_URL",
             "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
    for name in blank:
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(settings, "LLM_MAX_TOKENS", None)
    yield
    llm._build.cache_clear()
    tts._clients.clear()
    stt.cloud_transcriber._client = None


def use(monkeypatch, provider, module):
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    return module


@pytest.fixture(scope="module")
def client():
    from src.server import app
    with TestClient(app, base_url="http://localhost") as c:
        yield c


# --- Provider selection ---

@pytest.mark.parametrize("name, fake, cls, default", [
    ("ollama", fake_ollama, providers.OllamaProvider, settings.OLLAMA_MODEL),
    ("anthropic", fake_anthropic, providers.AnthropicProvider, "claude-haiku-5-5"),
    ("openai", fake_openai, providers.OpenAICompatibleProvider, "gpt-4o-mini"),
])
def test_provider_is_selected_by_setting(monkeypatch, name, fake, cls, default):
    use(monkeypatch, name, fake())
    provider = llm.get_provider()
    assert isinstance(provider, cls)
    assert provider.model == default == llm.active_model()


def test_llm_model_overrides_the_default(monkeypatch):
    use(monkeypatch, "anthropic", fake_anthropic())
    monkeypatch.setattr(settings, "LLM_MODEL", "claude-sonnet-5-5")
    assert llm.get_provider().model == "claude-sonnet-5-5"


def test_ollama_keeps_its_legacy_settings(monkeypatch):
    sdk = use(monkeypatch, "ollama", fake_ollama())
    monkeypatch.setattr(settings, "OLLAMA_NUM_PREDICT", 77)
    assert ultron.process_input("tell me a story") == "Local reply."
    call = sdk.calls[-1]
    assert call["options"] == {"num_predict": 77}
    assert call["keep_alive"] == settings.OLLAMA_KEEP_ALIVE
    assert sdk.calls[0]["client"]["host"] == settings.OLLAMA_HOST


def test_ollama_warm_loads_the_model(monkeypatch):
    sdk = use(monkeypatch, "ollama", fake_ollama())
    assert ultron.warm_deep_core() is True
    assert sdk.calls[-1]["options"] == {"num_predict": 1}


def test_cloud_warm_spends_nothing(monkeypatch):
    sdk = use(monkeypatch, "anthropic", fake_anthropic())
    assert ultron.warm_deep_core() is True
    assert all("client" in c for c in sdk.calls)


# --- Message format ---

def test_anthropic_gets_system_as_a_parameter(monkeypatch):
    sdk = use(monkeypatch, "anthropic", fake_anthropic())
    ultron.memory.add_memory("likes chess", "user_provided")

    assert ultron.process_input("who am I?") == "Hello, human."
    call = sdk.calls[-1]
    assert "likes chess" in call["system"] and "YOUR ACTUAL CAPABILITIES" in call["system"]
    assert call["messages"] == [{"role": "user", "content": "who am I?"}]
    assert all(m["role"] != "system" for m in call["messages"])
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == settings.OLLAMA_NUM_PREDICT
    assert call["thinking"] == {"type": "disabled"}


def test_anthropic_non_haiku_models_get_room_to_think(monkeypatch):
    sdk = use(monkeypatch, "anthropic", fake_anthropic())
    monkeypatch.setattr(settings, "LLM_MODEL", "claude-opus-5-5")
    ultron.process_input("hello there")
    call = sdk.calls[-1]
    assert "thinking" not in call
    assert call["max_tokens"] >= providers.THINKING_HEADROOM


def test_anthropic_key_comes_from_settings(monkeypatch):
    sdk = use(monkeypatch, "anthropic", fake_anthropic())
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", SECRET)
    llm.get_provider()
    assert sdk.calls[0]["client"]["api_key"] == SECRET


def test_openai_passes_messages_through_with_base_url(monkeypatch):
    sdk = use(monkeypatch, "openai", fake_openai())
    monkeypatch.setattr(settings, "LLM_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(settings, "LLM_MAX_TOKENS", 120)

    assert ultron.process_input("hello there") == "Hello from a compatible endpoint."
    client_kwargs = sdk.calls[0][1]
    assert client_kwargs["base_url"] == "http://localhost:1234/v1"
    assert client_kwargs["api_key"] == "not-needed"   # local servers take no key
    call = sdk.calls[-1][1]
    assert [m["role"] for m in call["messages"]] == ["system", "user"]
    assert call["max_tokens"] == 120


# --- Errors map to the friendly messages and roll history back ---

@pytest.mark.parametrize("provider, sdk", [
    ("anthropic", fake_anthropic(raises=FakeStatusError(401))),
    ("anthropic", fake_anthropic(stop_reason="refusal", reply="")),
    ("openai", fake_openai(raises=FakeStatusError(429))),
    ("openai", fake_openai(reply=None)),
    ("ollama", fake_ollama(raises=lambda err: err("model not found"))),
])
def test_rejected_requests_are_response_errors(monkeypatch, provider, sdk):
    use(monkeypatch, provider, sdk)
    assert ultron.process_input("tell me a story") == "Deep Core encountered a response error."
    assert ultron.sessions.get("default").conversation == []


@pytest.mark.parametrize("provider, sdk", [
    ("anthropic", fake_anthropic(raises=ConnectionError("no route"))),
    ("openai", fake_openai(raises=TimeoutError("slow"))),
])
def test_unreachable_provider_is_offline(monkeypatch, provider, sdk):
    use(monkeypatch, provider, sdk)
    assert ultron.process_input("tell me a story").startswith("Deep Core is currently offline")
    assert ultron.sessions.get("default").conversation == []


def test_missing_sdk_is_reported_as_offline(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)   # import raises ImportError
    monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
    assert ultron.process_input("tell me a story").startswith("Deep Core is currently offline")
    assert ultron.sessions.get("default").conversation == []


def test_successful_turns_are_kept(monkeypatch):
    use(monkeypatch, "anthropic", fake_anthropic())
    ultron.process_input("first")
    assert [m["role"] for m in ultron.sessions.get("default").conversation] == ["user", "assistant"]


def test_api_keys_never_reach_the_audit_log(monkeypatch):
    events = []
    monkeypatch.setattr(ultron.audit, "log_event", lambda kind, details: events.append((kind, details)))
    use(monkeypatch, "anthropic", fake_anthropic(raises=FakeStatusError(401)))
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", SECRET)
    ultron.process_input("tell me a story")
    assert events and SECRET not in repr(events)


# --- /config and telemetry ---

def test_config_reports_modes_without_secrets(client, monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(settings, "STT_PROVIDER", "browser")
    monkeypatch.setattr(settings, "TTS_PROVIDER", "browser")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", SECRET)

    r = client.get("/config")
    assert r.status_code == 200
    body = r.json()
    assert {k: body[k] for k in ("stt", "tts", "llm_provider", "model")} == {
        "stt": "browser", "tts": "browser", "llm_provider": "anthropic", "model": "claude-haiku-5-5",
    }
    assert body["tts_max_chars"] == settings.TTS_MAX_CHARS
    assert SECRET not in r.text


def test_config_defaults_to_local_mode(client, monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "STT_PROVIDER", "local")
    body = client.get("/config").json()
    assert body["llm_provider"] == "ollama" and body["model"] == settings.OLLAMA_MODEL
    assert body["stt"] == "local"


@pytest.mark.parametrize(
    "mode, expected", [("browser", "browser"), ("openai", "whisper-large-v3-turbo/cloud")]
)
def test_stats_reflect_active_providers(client, monkeypatch, mode, expected):
    monkeypatch.setattr(settings, "STT_PROVIDER", mode)
    monkeypatch.setattr(settings, "STT_MODEL", "whisper-large-v3-turbo")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_MODEL", "llama-3.3-70b-versatile")
    body = client.get("/stats").json()
    assert body["stt"] == expected
    assert body["model"] == "llama-3.3-70b-versatile"


# --- Speech to text routing ---

def test_browser_stt_refuses_uploads(client, monkeypatch):
    monkeypatch.setattr(settings, "STT_PROVIDER", "browser")
    r = client.post("/transcribe", files={"audio": ("a.webm", b"audio", "audio/webm")})
    assert r.status_code == 501


def test_openai_stt_forwards_audio(client, monkeypatch):
    sdk = fake_openai()
    monkeypatch.setitem(sys.modules, "openai", sdk)
    monkeypatch.setattr(settings, "STT_PROVIDER", "openai")
    monkeypatch.setattr(settings, "STT_MODEL", "whisper-1")
    monkeypatch.setattr(settings, "STT_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", SECRET)

    r = client.post("/transcribe", files={"audio": ("../../x.webm", b"audio", "audio/webm")})
    assert r.status_code == 200 and r.json() == {"text": "I am Ultron."}
    (_, client_kwargs), (kind, call) = sdk.calls
    assert client_kwargs["base_url"] == "https://api.groq.com/openai/v1"
    assert kind == "stt" and call["model"] == "whisper-1"
    assert call["file"] == ("audio.webm", b"audio")   # extension kept, path dropped
    assert call["language"] == settings.STT_LANGUAGE


def test_openai_stt_failure_is_a_503(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "openai", fake_openai(raises=FakeStatusError(500)))
    monkeypatch.setattr(settings, "STT_PROVIDER", "openai")
    r = client.post("/transcribe", files={"audio": ("a.webm", b"audio", "audio/webm")})
    assert r.status_code == 503


# --- Text to speech routing ---

@pytest.mark.parametrize("key, voice, expected", [("", "", "browser"), ("k", "v", "elevenlabs")])
def test_tts_defaults_to_elevenlabs_only_when_configured(monkeypatch, key, voice, expected):
    monkeypatch.setattr(settings, "TTS_PROVIDER", "")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", key)
    monkeypatch.setattr(settings, "ULTRON_VOICE_ID", voice)
    assert settings.tts_provider == expected


@pytest.mark.parametrize("mode", ["browser", "none"])
def test_client_side_tts_returns_no_audio(client, monkeypatch, mode):
    monkeypatch.setattr(settings, "TTS_PROVIDER", mode)
    monkeypatch.setattr(tts, "synthesize", lambda text: pytest.fail("server must not synthesize"))
    body = client.post("/chat", json={"text": "time"}).json()
    assert body["response"] and body["audio_url"] is None


def test_elevenlabs_without_keys_stays_silent(monkeypatch):
    monkeypatch.setattr(settings, "TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    assert not tts.server_side()


def test_openai_tts_is_synthesized_and_pitch_shifted(client, monkeypatch):
    import src.server as server

    sdk = fake_openai()
    monkeypatch.setitem(sys.modules, "openai", sdk)
    monkeypatch.setattr(settings, "TTS_PROVIDER", "openai")
    monkeypatch.setattr(settings, "TTS_VOICE", "onyx")
    monkeypatch.setattr(settings, "VOICE_PITCH", 0.9)
    shifted = []
    monkeypatch.setattr(server, "deepen", lambda audio, f: shifted.append((audio, f)) or audio)

    body = client.post("/chat", json={"text": "time"}).json()
    assert body["audio_url"].startswith("/static/audio/response_")
    kind, call = sdk.calls[-1]
    assert kind == "tts" and call["voice"] == "onyx" and call["input"] == body["response"]
    assert shifted == [(b"ID3-fake-mp3", 0.9)]


def test_pitch_shift_without_pyav_passes_audio_through(monkeypatch):
    from src.voice.audio_fx import deepen

    monkeypatch.setitem(sys.modules, "av", None)
    assert deepen(b"mp3", 0.9) == b"mp3"
    assert deepen(b"mp3", 1.0) == b"mp3"


# --- Lazy imports ---

def test_cloud_mode_never_imports_local_packages():
    """Selecting cloud mode must work with none of the local packages installed."""
    script = (
        "import sys\n"
        "for name in ('faster_whisper', 'av', 'ollama', 'ctranslate2'):\n"
        "    sys.modules[name] = None\n"   # any import attempt raises
        "from fastapi.testclient import TestClient\n"
        "from src.server import app\n"
        "with TestClient(app, base_url='http://localhost') as c:\n"
        "    assert c.post('/chat', json={'text': 'time'}).status_code == 200\n"
        "    assert c.get('/config').json()['stt'] == 'browser'\n"
        "    assert c.get('/stats').json()['stt'] == 'browser'\n"
        "import src.voice.stt as stt\n"
        "assert stt.transcriber._model is None\n"
        "print('ok')\n"
    )
    env = {**os.environ, "LLM_PROVIDER": "anthropic", "STT_PROVIDER": "browser", "TTS_PROVIDER": "browser"}
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")
