"""Server-side text-to-speech.

TTS_PROVIDER picks the engine. "elevenlabs" and "openai" return MP3 bytes from
here; "browser" means the HUD speaks the reply itself with speechSynthesis, and
"none" means nothing speaks. Either way the reply text leaves the machine for
the two server-side engines.
"""
import threading

from src.config import settings

SERVER_SIDE = ("elevenlabs", "openai")

_clients: dict = {}
_lock = threading.Lock()


def server_side() -> bool:
    """True when this process should synthesize audio for /chat replies."""
    provider = settings.tts_provider
    if provider == "elevenlabs":
        # Selecting ElevenLabs without credentials degrades to text only.
        return settings.voice_enabled
    return provider in SERVER_SIDE


def _client(provider: str):
    with _lock:
        if provider not in _clients:
            if provider == "elevenlabs":
                from elevenlabs import ElevenLabs
                _clients[provider] = ElevenLabs(api_key=settings.ELEVENLABS_API_KEY)
            else:
                from src.llm.providers import openai_client
                _clients[provider] = openai_client(settings.TTS_BASE_URL, settings.LLM_TIMEOUT)[1]
        return _clients[provider]


def _voice_settings():
    """
    Explicit voice settings. The configured voice has none saved on ElevenLabs'
    side, so omitting these silently applies generic defaults and the designed
    voice comes out sounding wrong.
    """
    if settings.ELEVENLABS_STABILITY is None:
        return None

    from elevenlabs import VoiceSettings
    return VoiceSettings(
        stability=settings.ELEVENLABS_STABILITY,
        similarity_boost=settings.ELEVENLABS_SIMILARITY,
        style=settings.ELEVENLABS_STYLE,
        use_speaker_boost=settings.ELEVENLABS_SPEAKER_BOOST,
    )


def synthesize(text: str) -> bytes:
    """MP3 bytes for `text` from the configured server-side engine. Blocking."""
    provider = settings.tts_provider
    if provider == "elevenlabs":
        kwargs = dict(voice_id=settings.ULTRON_VOICE_ID, text=text, model_id=settings.ELEVENLABS_MODEL)
        voice_settings = _voice_settings()
        if voice_settings is not None:
            kwargs["voice_settings"] = voice_settings
        return b"".join(_client(provider).text_to_speech.convert(**kwargs))
    if provider == "openai":
        return _client(provider).audio.speech.create(
            model=settings.TTS_MODEL, voice=settings.TTS_VOICE, input=text, response_format="mp3",
        ).content
    raise RuntimeError(f"TTS_PROVIDER={provider} does not synthesize on the server")
