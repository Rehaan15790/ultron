"""Deep Core backends behind one small interface.

Every provider takes OpenAI-style messages ({"role": "system"|"user"|"assistant",
"content": str}) and returns the reply text, either whole (chat) or as text
deltas while it is generated (stream). Both raise LLMResponseError for a
rejected request or an empty reply; stream() may raise after some deltas. SDKs are imported when a provider
is built, so only the chosen provider's package has to be installed.
"""
from collections.abc import Iterator
from functools import lru_cache
from typing import Protocol

from src.config import settings


class LLMResponseError(Exception):
    """The backend was reachable but rejected the request or returned nothing usable."""


class Provider(Protocol):
    name: str
    model: str

    def chat(self, messages: list[dict], max_tokens: int) -> str: ...

    def stream(self, messages: list[dict], max_tokens: int) -> Iterator[str]: ...

    def warm(self) -> None: ...


def get_provider() -> Provider:
    """The provider the current settings select, built once per configuration."""
    return _build(settings.LLM_PROVIDER, settings.LLM_MODEL, settings.LLM_BASE_URL)


@lru_cache(maxsize=4)
def _build(name: str, model: str, base_url: str) -> Provider:
    from src.llm import providers

    cls = providers.PROVIDERS[name]
    return cls(model or cls.default_model(), base_url)


def active_model() -> str:
    """The model name Deep Core will use, without importing any SDK."""
    from src.llm import providers

    return settings.LLM_MODEL or providers.PROVIDERS[settings.LLM_PROVIDER].default_model()
