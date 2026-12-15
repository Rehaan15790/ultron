"""Concrete Deep Core backends. Each imports its SDK in __init__, not at module load."""
from src.config import settings
from src.llm import LLMResponseError

# Thinking spends from the same max_tokens budget as the reply on models that
# think by default, so a 90-token cap could be used up before any text appears.
THINKING_HEADROOM = 2048


class OllamaProvider:
    name = "ollama"

    @staticmethod
    def default_model() -> str:
        return settings.OLLAMA_MODEL

    def __init__(self, model: str, base_url: str = ""):
        import ollama

        self._sdk = ollama
        # No timeout: a cold 14B load legitimately takes minutes.
        self._client = ollama.Client(host=base_url or settings.OLLAMA_HOST)
        self.model = model

    def _chat(self, messages, num_predict):
        return self._client.chat(
            model=self.model,
            messages=messages,
            options={"num_predict": num_predict},
            keep_alive=settings.OLLAMA_KEEP_ALIVE,
        )

    def chat(self, messages: list[dict], max_tokens: int) -> str:
        try:
            response = self._chat(messages, max_tokens)
        except self._sdk.ResponseError as e:
            raise LLMResponseError(str(e)) from e
        return response["message"]["content"]

    def warm(self) -> None:
        """
        Load the model into VRAM ahead of the first message. A 14B model takes
        over two minutes to load cold, which the user would otherwise pay for
        on their first question.
        """
        self._chat([{"role": "user", "content": "ok"}], 1)


class AnthropicProvider:
    name = "anthropic"

    @staticmethod
    def default_model() -> str:
        return "claude-haiku-5-5"

    def __init__(self, model: str, base_url: str = ""):
        import anthropic

        self._sdk = anthropic
        # An empty key lets the SDK fall back to its own credential lookup
        # (ANTHROPIC_API_KEY in the environment, or an `ant auth login` profile).
        self._client = anthropic.Anthropic(
            api_key=settings.ANTHROPIC_API_KEY or None,
            timeout=settings.LLM_TIMEOUT,
            **({"base_url": base_url} if base_url else {}),
        )
        self.model = model

    def _tuning(self, max_tokens: int) -> dict:
        # Replies are spoken, so latency beats depth. Haiku 5.x accepts thinking
        # switched off at low effort; Opus/Sonnet 5.5 reject that, so any other
        # model keeps its defaults and gets room for thinking instead.
        if self.model.startswith("claude-haiku-5"):
            return {"max_tokens": max_tokens, "thinking": {"type": "disabled"},
                    "output_config": {"effort": "low"}}
        return {"max_tokens": max(max_tokens, THINKING_HEADROOM)}

    def chat(self, messages: list[dict], max_tokens: int) -> str:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        turns = [m for m in messages if m["role"] != "system"]
        try:
            response = self._client.messages.create(
                model=self.model,
                messages=turns,
                **({"system": system} if system else {}),
                **self._tuning(max_tokens),
            )
        except self._sdk.APIStatusError as e:
            raise LLMResponseError(f"{e.status_code}: {type(e).__name__}") from e

        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "refusal" or not text:
            raise LLMResponseError(f"no usable text (stop_reason={response.stop_reason})")
        return text

    def warm(self) -> None:
        """Nothing to load; a request here would only spend tokens."""


class OpenAICompatibleProvider:
    name = "openai"

    @staticmethod
    def default_model() -> str:
        return "gpt-4o-mini"

    def __init__(self, model: str, base_url: str = ""):
        self._sdk, self._client = openai_client(base_url, settings.LLM_TIMEOUT)
        self.model = model

    def chat(self, messages: list[dict], max_tokens: int) -> str:
        try:
            response = self._client.chat.completions.create(
                model=self.model, messages=messages, max_tokens=max_tokens,
            )
        except self._sdk.APIStatusError as e:
            raise LLMResponseError(f"{e.status_code}: {type(e).__name__}") from e

        text = (response.choices[0].message.content or "").strip() if response.choices else ""
        if not text:
            raise LLMResponseError("no usable text")
        return text

    def warm(self) -> None:
        """Nothing to load; a request here would only spend tokens."""


def openai_client(base_url: str, timeout: float):
    """An OpenAI SDK client for any compatible endpoint, shared by LLM, STT and TTS."""
    import openai

    # Local servers (LM Studio, llama.cpp) take no key, but the SDK refuses to
    # start without one.
    api_key = settings.OPENAI_API_KEY or ("not-needed" if base_url else None)
    kwargs = {"api_key": api_key, "timeout": timeout}
    if base_url:
        kwargs["base_url"] = base_url
    return openai, openai.OpenAI(**kwargs)


PROVIDERS = {p.name: p for p in (OllamaProvider, AnthropicProvider, OpenAICompatibleProvider)}
