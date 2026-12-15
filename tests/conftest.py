"""Keep the suite away from the owner's real data.

These variables are read when src.config is first imported, which happens
after this file loads, so nothing in a test run can touch the real memory
database or audit log.
"""
import os
import tempfile
from pathlib import Path

import pytest

_SCRATCH = Path(tempfile.mkdtemp(prefix="ultron-tests-"))
os.environ["MEMORY_DB_PATH"] = str(_SCRATCH / "memory.db")
os.environ["AUDIT_LOG_PATH"] = str(_SCRATCH / "logs" / "audit.jsonl")


@pytest.fixture(autouse=True)
def _isolated_audio_dir(tmp_path, monkeypatch):
    import src.server as server

    audio = tmp_path / "audio"
    audio.mkdir()
    monkeypatch.setattr(server, "AUDIO_DIR", audio)
