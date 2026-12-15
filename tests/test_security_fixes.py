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
