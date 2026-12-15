from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# This machine's TLS is intercepted (antivirus/proxy), so the intercepting CA
# lives in the Windows trust store but not in certifi's bundle. Libraries that
# pin certifi - huggingface_hub in particular - fail to download models without
# this. truststore routes verification through the OS store instead of
# disabling it. No-op if truststore is absent or the platform has no OS store.
try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

# Everything is anchored to the project, not the working directory, so the
# `ultron` command behaves the same from any folder.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    # P1 Strict Constraints
    MAX_INPUT_LENGTH: int = Field(2000, ge=1, description="Max characters after normalization")
    MAX_RAW_LENGTH: int = Field(10000, ge=1, description="Max characters before normalization")

    # Ollama Settings
    OLLAMA_HOST: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5:14b"
    # Per-read timeout for replies. Generous because the first reply after a
    # restart can include loading the model, but finite so a wedged Ollama
    # cannot hold a session's turn lock forever. Warm-up has no limit.
    OLLAMA_TIMEOUT: float = Field(180.0, gt=0)
    # Ollama unloads an idle model after ~4 minutes by default. Reloading 9GB
    # costs over two minutes, so the first message after any pause would hang.
    # This must be a duration WITH a unit - a bare "-1" is rejected with
    # 'missing unit in duration'. Use "-1s" to pin it indefinitely.
    OLLAMA_KEEP_ALIVE: str = "24h"
    # Every reply is spoken aloud and TTS latency scales with length
    # (eleven_v3 costs roughly 28ms per character), so this doubles as the
    # main latency control. ~90 tokens lands around 250-350 characters.
    OLLAMA_NUM_PREDICT: int = Field(90, description="Max response tokens from Deep Core")

    # Voice (ElevenLabs). Set these in .env - never commit them.
    ELEVENLABS_API_KEY: str = ""
    ULTRON_VOICE_ID: str = ""
    # multilingual_v2 is the high-fidelity model. The turbo/flash models trade
    # voice similarity for latency, which makes a Voice Design ("generated")
    # voice drift noticeably away from the preview it was designed against.
    ELEVENLABS_MODEL: str = "eleven_multilingual_v2"

    # Voice settings. The 'Ultron' voice has none saved server-side, so without
    # these ElevenLabs applies its own generic defaults and the character of the
    # designed voice is lost. Set any to None to fall back to that behaviour.
    ELEVENLABS_STABILITY: float | None = 0.45
    ELEVENLABS_SIMILARITY: float | None = 0.95
    ELEVENLABS_STYLE: float | None = 0.25
    ELEVENLABS_SPEAKER_BOOST: bool = True

    # ElevenLabs bills per character. Tool output - file dumps, directory
    # trees, search hits - is both expensive and pointless to speak aloud:
    # one 2.2KB file read cost 2,262 credits of a 10,000 credit quota. Replies
    # longer than this are delivered as text only.
    TTS_MAX_CHARS: int = Field(600, ge=0, description="Skip speech synthesis above this length")

    # Pitch depth applied after synthesis. ElevenLabs has no pitch control, so
    # this is a local libavfilter pass. 1.0 = untouched, lower = deeper.
    VOICE_PITCH: float = Field(1.0, ge=0.7, le=1.0)

    # Speech-to-text (local faster-whisper - audio never leaves the machine)
    STT_DEVICE: Literal["auto", "cuda", "cpu"] = "auto"
    STT_MODEL_GPU: str = "distil-large-v3"
    STT_MODEL_CPU: str = "small.en"
    STT_BEAM_SIZE: int = 1
    STT_LANGUAGE: str = Field("en", description="Empty string = autodetect")
    STT_MAX_UPLOAD_BYTES: int = Field(25 * 1024 * 1024, description="Reject oversized audio uploads")

    # --- Providers: local (default) or cloud ---
    # Deep Core: "ollama" (local) | "anthropic" | "openai" (any OpenAI-compatible
    # endpoint: OpenAI, Groq, OpenRouter, LM Studio... pick one with LLM_BASE_URL).
    LLM_PROVIDER: Literal["ollama", "anthropic", "openai"] = "ollama"
    LLM_MODEL: str = Field("", description="Empty = the provider's default")
    LLM_BASE_URL: str = Field("", description="Empty = the provider's official endpoint")
    LLM_TIMEOUT: float = 30.0
    # Empty = OLLAMA_NUM_PREDICT, which predates the other providers.
    LLM_MAX_TOKENS: int | None = None
    ANTHROPIC_API_KEY: str = ""
    # Shared by every OpenAI-compatible service: LLM, STT and TTS.
    OPENAI_API_KEY: str = ""

    # "local" (faster-whisper) | "openai" (/audio/transcriptions) | "browser"
    # (the HUD uses the Web Speech API and never calls /transcribe).
    STT_PROVIDER: Literal["local", "openai", "browser"] = "local"
    STT_MODEL: str = "gpt-4o-mini-transcribe"
    STT_BASE_URL: str = ""

    # "elevenlabs" | "openai" (/audio/speech) | "browser" (speechSynthesis in
    # the HUD) | "none". Empty = elevenlabs when its keys are set, else browser.
    TTS_PROVIDER: Literal["", "elevenlabs", "openai", "browser", "none"] = ""
    TTS_MODEL: str = "gpt-4o-mini-tts"
    TTS_VOICE: str = "onyx"
    TTS_BASE_URL: str = ""

    # Paths
    AUDIT_LOG_PATH: Path = Field(PROJECT_ROOT / "logs" / "audit.jsonl")
    AUDIT_MAX_BYTES: int = Field(2_000_000, description="Rotate the audit log past this size")
    AUDIT_BACKUP_COUNT: int = Field(3, description="Rotated audit logs to keep")

    # Hostnames the HUD server answers to. Anything else is refused, which
    # blocks DNS rebinding. Add your machine's LAN name here only if you
    # deliberately expose the HUD on your network.
    ALLOWED_HOSTS: list[str] = ["localhost", "127.0.0.1", "::1"]

    # Telemetry push interval for the HUD websocket, in seconds.
    TELEMETRY_INTERVAL: float = Field(2.0, ge=0.25)

    # Stored memory limits. Every fact is injected into every system message,
    # so an unbounded store is paid for on every single turn.
    MEMORY_MAX_FACTS: int = Field(40, ge=1, description="Keep only the newest N facts")
    MEMORY_MAX_FACT_LENGTH: int = Field(300, ge=1, description="Reject facts longer than this")

    # Anchored to the project root, not the working directory: a relative path
    # meant launching from anywhere else silently started an empty memory.
    MEMORY_DB_PATH: Path = Field(
        PROJECT_ROOT / "ultron_memory.db",
        description="SQLite file for stored facts",
    )

    # Policy. Tier 0 = read-only, no side effects (clock, telemetry).
    # Tier 1 = read-only filesystem access, confined to TOOL_ROOT.
    # Nothing that writes, deletes, or executes exists yet; when it does it
    # belongs at Tier 2 and must not be enabled by default.
    ALLOWED_TIERS: list[int] = [0, 1]

    # Sandbox root for Tier 1 tools. Everything outside this is unreachable.
    TOOL_ROOT: Path = Field(PROJECT_ROOT, description="Project directory Ultron may read")
    FS_MAX_READ_BYTES: int = Field(100_000, ge=1, description="Refuse to read files larger than this")
    FS_MAX_LINES: int = Field(300, ge=1, description="Max lines returned from one file")
    FS_MAX_RESULTS: int = Field(60, ge=1, description="Max entries from a list/find/search")

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @field_validator("LLM_PROVIDER", "STT_PROVIDER", "TTS_PROVIDER", "STT_DEVICE", mode="before")
    @classmethod
    def _lowercase_choice(cls, value):
        # "Anthropic" in .env should not be a startup error.
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def voice_enabled(self) -> bool:
        """True only when both credentials are actually configured."""
        return bool(self.ELEVENLABS_API_KEY and self.ULTRON_VOICE_ID)

    @property
    def tts_provider(self) -> str:
        if self.TTS_PROVIDER:
            return self.TTS_PROVIDER
        return "elevenlabs" if self.voice_enabled else "browser"

    @property
    def llm_max_tokens(self) -> int:
        return self.LLM_MAX_TOKENS or self.OLLAMA_NUM_PREDICT

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

settings = Settings()
