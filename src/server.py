import asyncio
import json
import re
import threading
import uuid
from contextlib import aclosing, asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, File, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.config import settings
from src.llm import active_model
from src.main import ErrorReply, process_input, process_input_stream, warm_deep_core
from src.security.audit import audit
from src.security.origin_guard import OriginGuard
from src.tools.p1_tools import read_cpu_percent, read_ram_percent
from src.voice import stt, tts
from src.voice.audio_fx import deepen

BASE_DIR = Path(__file__).parent.parent
STATIC_DIR = BASE_DIR / "static"
AUDIO_DIR = STATIC_DIR / "audio"
AUDIO_DIR.mkdir(parents=True, exist_ok=True)

# Number of generated clips to keep on disk before pruning the oldest.
AUDIO_RETENTION = 30

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Warm both models in the background so the first message and the first
    # utterance are not charged the full load time. Separate threads: a 9GB
    # LLM load must not delay speech being ready. Cloud and browser speech
    # have nothing to load.
    if settings.STT_PROVIDER == "local":
        threading.Thread(target=_safe_warmup, daemon=True).start()
    threading.Thread(target=warm_deep_core, daemon=True).start()
    yield


def _safe_warmup():
    try:
        stt.transcriber.load()
    except Exception as e:
        audit.log_event("stt.warmup_failed", {"error": str(e)})


app = FastAPI(title="ULTRON HUD", lifespan=lifespan)

# Local-only HUD: no wildcard origin, no credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
# Added last so it runs first: nothing reaches a route from a foreign host
# or origin.
app.add_middleware(OriginGuard)

# StaticFiles resolves and confines paths itself - no hand-rolled traversal risk.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatMessage(BaseModel):
    text: str = Field(max_length=settings.MAX_RAW_LENGTH)
    # Per-tab conversation. Absent or unknown ids get their own session rather
    # than sharing one global history.
    session_id: str = Field("default", max_length=64)


_prune_lock = threading.Lock()


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:   # pruned by another request in the meantime
        return 0.0


def _prune_old_audio() -> None:
    with _prune_lock:
        clips = sorted(AUDIO_DIR.glob("response_*.mp3"), key=_mtime)
        for stale in clips[:-AUDIO_RETENTION]:
            stale.unlink(missing_ok=True)


def _synthesize(text: str) -> str:
    """Blocking server-side TTS plus local pitch pass. Run off the event loop."""
    audio_bytes = deepen(tts.synthesize(text), settings.VOICE_PITCH)

    audio_path = AUDIO_DIR / f"response_{uuid.uuid4().hex}.mp3"
    audio_path.write_bytes(audio_bytes)
    _prune_old_audio()
    return audio_path.name


@app.get("/")
async def read_root():
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


def _telemetry() -> dict:
    """
    Live host and stack state for the HUD. The model names are reported from
    the running configuration rather than hardcoded in the page, so the
    readout cannot drift from what is actually loaded.
    """
    engine = stt.engine()
    return {
        "cpu": read_cpu_percent(),
        "ram": read_ram_percent(),
        "model": active_model(),
        "stt": engine.label if engine else "browser",
    }


@app.get("/stats")
async def stats():
    """Real host telemetry for the HUD readouts."""
    return await asyncio.to_thread(_telemetry)


@app.get("/config")
async def config():
    """Which voice and model modes are active, so the HUD knows what to do itself. No secrets."""
    return {
        "stt": settings.STT_PROVIDER,
        "tts": settings.tts_provider,
        "llm_provider": settings.LLM_PROVIDER,
        "model": active_model(),
        "tts_max_chars": settings.TTS_MAX_CHARS,
        "language": settings.STT_LANGUAGE,
    }


@app.post("/transcribe")
async def transcribe_endpoint(audio: UploadFile = File(...)):
    """Speech to text via STT_PROVIDER. Returns {"text": ...}."""
    engine = stt.engine()
    if engine is None:
        error = "Speech recognition runs in the browser (STT_PROVIDER=browser)."
        return JSONResponse(status_code=501, content={"error": error})

    # Refuse on the declared size before buffering, and never read past the cap.
    if audio.size is not None and audio.size > settings.STT_MAX_UPLOAD_BYTES:
        return JSONResponse(status_code=413, content={"error": "Audio upload too large."})
    raw = await audio.read(settings.STT_MAX_UPLOAD_BYTES + 1)

    if not raw:
        return JSONResponse(status_code=400, content={"error": "Empty audio upload."})
    if len(raw) > settings.STT_MAX_UPLOAD_BYTES:
        return JSONResponse(status_code=413, content={"error": "Audio upload too large."})

    try:
        text = await asyncio.to_thread(engine.transcribe, raw, audio.filename or "")
    except Exception as e:
        audit.log_event("stt.error", {"error": str(e)})
        return JSONResponse(status_code=503, content={"error": "Speech recognition unavailable."})

    audit.log_event("stt.transcribed", {
        "bytes": len(raw),
        "chars": len(text),
        "device": engine.device,
    })
    return {"text": text}


async def _speak(text: str) -> str | None:
    """audio_url for a finished reply, or None: too long, client-side TTS, or a TTS failure."""
    speakable = bool(text) and len(text) <= settings.TTS_MAX_CHARS
    if text and not speakable:
        audit.log_event("tts.skipped", {"chars": len(text), "reason": "too_long"})
    if not (speakable and tts.server_side()):
        return None
    try:
        filename = await asyncio.to_thread(_synthesize, text)
    except Exception as e:
        audit.log_event("tts.error", {"error": str(e)})
        return None
    return f"/static/audio/{filename}"


@app.post("/chat")
async def chat_endpoint(message: ChatMessage):
    response_text = await asyncio.to_thread(process_input, message.text, message.session_id)
    return {"response": response_text, "audio_url": await _speak(response_text)}


# A sentence ends at terminal punctuation (plus closing quotes/brackets)
# followed by whitespace, or at a newline.
_SENTENCE = re.compile(r".*?(?:[.!?\u2026]+[\"')\]]*(?=\s)|\n)", re.S)


class SentenceSplitter:
    """Cut streamed text into whole sentences as soon as each one is complete."""

    def __init__(self):
        self._buffer = ""

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        sentences = []
        while match := _SENTENCE.match(self._buffer):
            self._buffer = self._buffer[match.end():]
            if sentence := match.group().strip():
                sentences.append(sentence)
        return sentences

    def flush(self) -> list[str]:
        rest, self._buffer = self._buffer.strip(), ""
        return [rest] if rest else []


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _reply_chunks(message: ChatMessage):
    chunks = process_input_stream(message.text, message.session_id)
    try:
        # Each next() runs in a worker thread: providers block on the network.
        while (chunk := await anyio.to_thread.run_sync(next, chunks, None)) is not None:
            yield chunk
    except Exception as e:
        # Headers are already sent, so a fault can only be reported in-stream.
        audit.log_event("chat_stream.error", {"error": type(e).__name__})
        yield ErrorReply("System fault while generating the reply.")
    finally:
        # Close in a thread, shielded from cancellation: closing rolls back an
        # unfinished turn and releases its session's turn lock.
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(chunks.close)


async def _chat_events(message: ChatMessage):
    sentences = SentenceSplitter()
    parts = []
    broken = False
    async with aclosing(_reply_chunks(message)) as chunks:
        async for chunk in chunks:
            if isinstance(chunk, ErrorReply):
                broken = broken or bool(parts)
                yield _sse("error", {"message": chunk.strip(), "partial": bool(parts)})
            parts.append(chunk)
            yield _sse("delta", {"text": chunk})
            for sentence in sentences.feed(chunk):
                yield _sse("sentence", {"text": sentence})
    for sentence in sentences.flush():
        yield _sse("sentence", {"text": sentence})

    response_text = "".join(parts)
    # A reply cut off mid-stream is not spoken, matching browser speech, which
    # stops at the error event.
    audio_url = None if broken else await _speak(response_text)
    yield _sse("done", {"response": response_text, "audio_url": audio_url})


@app.post("/chat/stream")
async def chat_stream_endpoint(message: ChatMessage):
    """/chat as Server-Sent Events; the event contract is in the README."""
    return StreamingResponse(
        _chat_events(message),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Pushes telemetry so the HUD does not poll /stats on a timer."""
    await websocket.accept()
    try:
        while True:
            # psutil can take a 100ms sample; keep it off the event loop.
            await websocket.send_json({"type": "telemetry", **await asyncio.to_thread(_telemetry)})
            await asyncio.sleep(settings.TELEMETRY_INTERVAL)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        # Anything else is a real fault worth recording, not swallowing.
        audit.log_event("ws.error", {"error": str(e)})
