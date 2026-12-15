import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import src.main as ultron
from src.config import settings
from src.core.memory import MemoryManager
from src.server import app
from src.tools.tier1_tools import read_file_handler


@pytest.fixture
def client():
    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


@pytest.fixture
def isolated_memory(tmp_path, monkeypatch):
    mm = MemoryManager(tmp_path / "m.db")
    monkeypatch.setattr(ultron, "memory", mm)
    return mm


@pytest.mark.parametrize("host", ["attacker.example", "evil.localhost.example", "192.168.1.5:8000"])
def test_foreign_host_header_is_refused(client, host):
    r = client.post("/chat", json={"text": "time"}, headers={"Host": host})
    assert r.status_code == 403


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000"])
def test_local_host_header_is_accepted(client, host):
    assert client.post("/chat", json={"text": "time"}, headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:3000", "null", "file://"])
def test_foreign_origin_post_is_refused(client, origin):
    r = client.post("/transcribe", files={"audio": ("a.webm", b"x")}, headers={"Origin": origin})
    assert r.status_code == 403


def test_same_origin_post_is_accepted(client):
    r = client.post("/chat", json={"text": "time"}, headers={"Origin": "http://localhost:8000"})
    assert r.status_code == 200


def test_websocket_from_foreign_origin_is_refused(client):
    url, evil = "ws://localhost:8000/ws", {"Origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(url, headers=evil) as ws:
        ws.receive_json()


def test_websocket_from_hud_origin_is_accepted(client):
    hud = {"Origin": "http://localhost:8000"}
    with client.websocket_connect("ws://localhost:8000/ws", headers=hud) as ws:
        assert ws.receive_json()["type"] == "telemetry"


def test_audit_log_directory_is_not_readable(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "audit.jsonl").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(settings, "TOOL_ROOT", tmp_path)
    assert "not readable" in read_file_handler("logs/audit.jsonl")


def test_audit_log_does_not_record_what_was_said(isolated_memory, monkeypatch):
    events = []
    monkeypatch.setattr(ultron.audit, "log_event", lambda kind, details: events.append((kind, details)))
    ultron.process_input("remember: my secret word is marmalade")
    ultron.process_input("time")
    assert "marmalade" not in json.dumps(events)
    assert all("tokens" not in d for k, d in events if k == "router.decision")


@pytest.mark.parametrize("keyword", ["%", "_", "%%%", "___"])
def test_forget_wildcards_are_literal(isolated_memory, keyword):
    for fact in ["I like tea", "My dog is Rex", "I live in Pune"]:
        isolated_memory.add_memory(fact)
    ultron.process_input(f"forget: {keyword}")
    assert all(f in isolated_memory.get_all_memories() for f in ["tea", "Rex", "Pune"])


def test_forget_short_keyword_is_refused(isolated_memory):
    isolated_memory.add_memory("I like tea")
    assert "at least" in ultron.process_input("forget: a")
    assert "tea" in isolated_memory.get_all_memories()


def test_forget_literal_percent_matches_only_that_fact(isolated_memory):
    isolated_memory.add_memory("battery at 50% means charge it")
    isolated_memory.add_memory("I like tea")
    assert "purged" in ultron.process_input("forget: 50%")
    mems = isolated_memory.get_all_memories()
    assert "battery" not in mems and "tea" in mems


@pytest.mark.parametrize("name", ["ultron_memory.db-journal", "ultron_memory.db-wal", "ultron_memory.db-shm"])
def test_sqlite_side_files_are_not_readable(tmp_path, monkeypatch, name):
    (tmp_path / name).write_text("fact", encoding="utf-8")
    monkeypatch.setattr(settings, "TOOL_ROOT", tmp_path)
    assert "not readable" in read_file_handler(name)


# --- Review round: sandbox walkers, denylist, config bounds ---

def _sandbox(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env").write_text("ELEVENLABS_API_KEY=sk_ENVSECRET\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("OUTSIDE_SECRET passwords\n", encoding="utf-8")
    monkeypatch.setattr(settings, "TOOL_ROOT", root)
    return root


def _symlink(link, target, target_is_directory=False):
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError:
        pytest.skip("symlinks unavailable")


def test_search_does_not_follow_a_link_out_of_the_sandbox(tmp_path, monkeypatch):
    from src.tools.tier1_tools import find_files_handler, search_files_handler

    root = _sandbox(tmp_path, monkeypatch)
    _symlink(root / "notes.md", tmp_path / "outside.txt")
    _symlink(root / "config.txt", root / ".env")
    _symlink(root / "linked", tmp_path, target_is_directory=True)
    assert "No matches" in search_files_handler("OUTSIDE_SECRET")
    assert "No matches" in search_files_handler("sk_ENV")
    assert "Nothing matches" in find_files_handler("outside")


def test_walkers_do_not_descend_into_junction_like_dirs(tmp_path, monkeypatch):
    import os

    from src.tools import fs_sandbox
    from src.tools.tier1_tools import search_files_handler, tree_handler

    root = _sandbox(tmp_path, monkeypatch)
    junction = root / "junction"
    _symlink(junction, tmp_path, target_is_directory=True)
    # Simulate Windows, where os.walk does not see a junction as a link.
    real_islink = os.path.islink
    monkeypatch.setattr(os.path, "isjunction", lambda p: os.path.abspath(p) == str(junction), raising=False)
    fake_islink = lambda p: False if p == str(junction) else real_islink(p)  # noqa: E731
    monkeypatch.setattr(fs_sandbox.os.path, "islink", fake_islink)
    assert "No matches" in search_files_handler("OUTSIDE_SECRET")
    assert "junction" not in tree_handler(".")


@pytest.mark.parametrize("name", [
    ".envrc", "prod.env", "id_ecdsa", "id_rsa.pub", ".git-credentials", "secret.txt",
    "token.json", "api_tokens.json", "vault.kdbx", "key.ppk",
])
def test_more_credential_files_are_denied(tmp_path, monkeypatch, name):
    root = _sandbox(tmp_path, monkeypatch)
    (root / name).write_text("hunter2", encoding="utf-8")
    assert "hunter2" not in read_file_handler(name)


@pytest.mark.parametrize("directory", [".claude", ".ssh", ".aws"])
def test_credential_directories_are_denied(tmp_path, monkeypatch, directory):
    root = _sandbox(tmp_path, monkeypatch)
    (root / directory).mkdir()
    (root / directory / "settings.json").write_text("hunter2", encoding="utf-8")
    assert "hunter2" not in read_file_handler(f"{directory}/settings.json")


def test_dangling_link_does_not_break_list(tmp_path, monkeypatch):
    from src.tools.tier1_tools import list_files_handler

    root = _sandbox(tmp_path, monkeypatch)
    (root / "real.txt").write_text("x", encoding="utf-8")
    _symlink(root / "gone.txt", root / "missing.txt")
    out = list_files_handler(".")
    assert "real.txt" in out and "failed" not in out


def test_read_refuses_non_regular_files(tmp_path, monkeypatch):
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("no FIFOs on this platform")
    root = _sandbox(tmp_path, monkeypatch)
    os.mkfifo(root / "pipe")
    assert "not a regular file" in read_file_handler("pipe")


@pytest.mark.parametrize("env", [
    {"MEMORY_MAX_FACTS": "0"}, {"STT_DEVICE": "gpu"}, {"TELEMETRY_INTERVAL": "0"},
    {"TTS_MAX_CHARS": "-5"}, {"FS_MAX_RESULTS": "0"},
])
def test_nonsense_config_is_rejected(monkeypatch, env):
    from pydantic import ValidationError

    from src.config import Settings

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        Settings()


def test_provider_names_are_case_insensitive(monkeypatch):
    from src.config import Settings

    monkeypatch.setenv("LLM_PROVIDER", "Anthropic")
    monkeypatch.setenv("STT_PROVIDER", "BROWSER")
    fresh = Settings()
    assert (fresh.LLM_PROVIDER, fresh.STT_PROVIDER) == ("anthropic", "browser")


# --- Review round: server limits, audio pruning, redaction, timeouts ---

def test_oversized_chat_text_is_rejected_before_processing(client):
    r = client.post("/chat", json={"text": "x" * (settings.MAX_RAW_LENGTH + 1)})
    assert r.status_code == 422


def test_oversized_upload_is_refused(client, monkeypatch):
    import src.server as server

    class Engine:
        label, device = "fake", "cpu"

        def transcribe(self, raw, filename):
            raise AssertionError("must not transcribe an oversized upload")

    monkeypatch.setattr(server.stt, "engine", lambda: Engine())
    monkeypatch.setattr(settings, "STT_MAX_UPLOAD_BYTES", 1024)
    r = client.post("/transcribe", files={"audio": ("a.webm", b"x" * 4096)})
    assert r.status_code == 413


def test_concurrent_audio_pruning_never_raises():
    from concurrent.futures import ThreadPoolExecutor

    import src.server as server

    def cycle(i):
        for j in range(40):
            (server.AUDIO_DIR / f"response_{i}_{j}.mp3").write_bytes(b"x")
            server._prune_old_audio()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(cycle, range(8)))
    assert len(list(server.AUDIO_DIR.glob("response_*.mp3"))) <= server.AUDIO_RETENTION + 8


def test_secrets_are_redacted_from_any_audit_event(monkeypatch, tmp_path):
    import logging

    from src.security.audit import audit

    secret = "sk-ant-THISISASECRETKEY123"
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", secret)
    lines = []

    class Capture(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Capture()
    audit.logger.addHandler(handler)
    try:
        audit.log_event("llm.error", {"details": f"401 for https://api.example/?key={secret}"})
    finally:
        audit.logger.removeHandler(handler)
    assert lines and secret not in lines[0] and "[REDACTED]" in lines[0]


def test_ollama_replies_time_out_but_warmup_does_not(monkeypatch):
    import sys
    import types

    made = []

    class Client:
        def __init__(self, host=None, **kwargs):
            made.append(kwargs)

    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=Client, ResponseError=Exception))
    from src.llm.providers import OllamaProvider

    OllamaProvider("m")
    assert {"timeout": settings.OLLAMA_TIMEOUT} in made and {} in made


@pytest.mark.parametrize("path", [".env::$DATA", ".env:stream", "src/.env::$DATA", "notes.txt:hidden"])
def test_ntfs_alternate_data_streams_are_refused(tmp_path, monkeypatch, path):
    from src.tools.fs_sandbox import SandboxError, resolve_path

    monkeypatch.setattr(settings, "TOOL_ROOT", tmp_path)
    with pytest.raises(SandboxError):
        resolve_path(path, must_exist=False)
