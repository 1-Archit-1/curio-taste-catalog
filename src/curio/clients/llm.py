"""Chat LLM clients (#23): one factory for every provider, structured output and token counts.

LangChain chat models give every provider the same interface, so the recipe compile (#23) and the
agent (#8) share this module:

- `chat_model` builds the provider's LangChain chat model for one job, with the key passed in by
  the caller. The key comes from the key-access function (ADR 0002). LangChain keeps it as a
  `SecretStr`, so it's hidden from `repr` and `model_dump`, and it's never logged here.
- `ChatLlm.structured` asks for output matching a Pydantic schema, using each provider's own
  mechanism, and returns the parsed value with its token counts.
- Provider errors are mapped to the `LlmError` types below, with messages written for users.
  The provider's exception is dropped (`from None`), because SDK messages can quote request
  details.

LangSmith tracing must stay off (`LANGCHAIN_TRACING_V2` unset): it would send prompts elsewhere.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx
import openai
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from pydantic import BaseModel, ValidationError

from curio.clients.providers import KeyType, ProviderEndpoints
from curio.clients.redaction import install_log_redaction

log = logging.getLogger(__name__)

# How many times the provider SDK retries a 429, 5xx or timeout itself, with backoff, before the
# job queue's own retry takes over.
SDK_MAX_RETRIES = 2
ANTHROPIC_MAX_OUTPUT_TOKENS = 2048

LABELS = {
    KeyType.GEMINI: "Gemini",
    KeyType.OPENAI: "OpenAI",
    KeyType.ANTHROPIC: "Anthropic",
    KeyType.OPENROUTER: "OpenRouter",
}


class LlmError(Exception):
    """An LLM call failed. The message is shown to the user."""


class LlmAuthError(LlmError):
    """The provider rejected the key. Pauses the work that uses this key (ADR 0008 §8)."""

    def __init__(self, message: str, key_type: KeyType) -> None:
        super().__init__(message)
        self.key_type = key_type


class LlmModelNotFoundError(LlmError):
    """The model doesn't exist or the key can't use it. The key itself is fine."""


class LlmUnavailableError(LlmError):
    """A rate limit, timeout or provider outage. Retrying later may work."""


class LlmOutputError(LlmError):
    """The model answered, but not in the requested shape. Carries the tokens it used."""

    def __init__(self, message: str, usage: "TokenUsage") -> None:
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @classmethod
    def from_message(cls, message: Any) -> "TokenUsage":
        """Read LangChain's provider-neutral `usage_metadata`. Output tokens include thinking."""
        usage = getattr(message, "usage_metadata", None) if isinstance(message, AIMessage) else None
        if not usage:
            log.warning("LLM response carried no token usage; recording 0")
            return cls()
        return cls(
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
        )


@dataclass(frozen=True)
class StructuredResult[T: BaseModel]:
    value: T
    usage: TokenUsage


def chat_model(
    provider: KeyType,
    *,
    model: str,
    api_key: str,
    endpoints: ProviderEndpoints,
    timeout: float,
    max_retries: int = SDK_MAX_RETRIES,
    http_async_client: Any = None,
) -> BaseChatModel:
    """Build the LangChain chat model for `provider`.

    Settings are for extraction, not creative writing: temperature 0 where the model accepts it,
    and the least reasoning effort the provider offers. `http_async_client` (an
    `httpx2.AsyncClient`) lets tests swap in a mock transport for OpenAI, OpenRouter and Anthropic.
    """
    install_log_redaction()
    common: dict[str, Any] = {"model": model, "timeout": timeout, "max_retries": max_retries}
    if http_async_client is not None and provider is not KeyType.GEMINI:
        common["http_async_client"] = http_async_client
    if provider is KeyType.GEMINI:
        from langchain_google_genai import ChatGoogleGenerativeAI

        # Gemini 3.x rejects a zero thinking budget, so ask for the minimal thinking level. Its
        # models fix the sampling temperature, so none is set.
        return ChatGoogleGenerativeAI(
            google_api_key=api_key,
            base_url=endpoints.gemini,
            reasoning_effort="minimal",
            **common,
        )
    if provider is KeyType.OPENAI:
        from langchain_openai import ChatOpenAI

        # Reasoning models fix the temperature; "none" skips reasoning for a plain extraction.
        return ChatOpenAI(
            api_key=api_key, base_url=endpoints.openai, reasoning_effort="none", **common
        )
    if provider is KeyType.OPENROUTER:
        from langchain_openai import ChatOpenAI

        # OpenRouter speaks the OpenAI API, for whichever model the user picked.
        return ChatOpenAI(api_key=api_key, base_url=endpoints.openrouter, temperature=0, **common)
    if provider is KeyType.ANTHROPIC:
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            api_key=api_key,
            base_url=endpoints.anthropic,
            temperature=0,
            max_tokens=ANTHROPIC_MAX_OUTPUT_TOKENS,
            **common,
        )
    raise ValueError(f"'{provider.value}' is not an LLM provider")


# How each provider is asked for structured output. Gemini, OpenAI and OpenRouter take the JSON
# schema natively; strict mode makes OpenAI guarantee the shape. Anthropic gets it as a tool
# definition that the model must call.
_STRUCTURED_OPTIONS: dict[KeyType, dict[str, Any]] = {
    KeyType.GEMINI: {"method": "json_schema"},
    KeyType.OPENAI: {"method": "json_schema", "strict": True},
    KeyType.OPENROUTER: {"method": "json_schema", "strict": True},
    KeyType.ANTHROPIC: {"method": "function_calling"},
}


@dataclass(frozen=True)
class ChatLlm:
    """A chat model for one provider and model, as used by one job."""

    provider: KeyType
    model: str
    chat: BaseChatModel

    @property
    def label(self) -> str:
        return LABELS[self.provider]

    async def structured[T: BaseModel](
        self, schema: type[T], messages: Sequence[BaseMessage]
    ) -> StructuredResult[T]:
        """Ask for output matching `schema`.

        The provider gets the schema as plain JSON Schema, and the answer is validated here.
        Given a Pydantic class, LangChain raises on an invalid answer and the token counts are
        lost. With `include_raw=True` and a dict schema, it returns the raw message (for token
        counts) and the parsed JSON, so a malformed answer still has its tokens recorded
        (`LlmOutputError.usage`). `$ref`s are inlined because not every provider resolves them.
        """
        runnable = self.chat.with_structured_output(
            _inline_refs(schema.model_json_schema()),
            include_raw=True,
            **_STRUCTURED_OPTIONS[self.provider],
        )
        try:
            result = await runnable.ainvoke(list(messages))
        except Exception as exc:
            raise self._map_error(exc) from None
        usage = TokenUsage.from_message(result.get("raw"))
        parsed = result.get("parsed")
        error = result.get("parsing_error")
        if isinstance(parsed, dict) and error is None:
            try:
                return StructuredResult(value=schema.model_validate(parsed), usage=usage)
            except ValidationError as exc:
                error = exc
        log.warning(
            "%s/%s answered outside the schema: %s",
            self.provider.value,
            self.model,
            type(error).__name__ if error else "no parsed output",
        )
        raise LlmOutputError(
            f"{self.label} ({self.model}) didn't answer in the expected format. "
            "Try compiling again, or choose another model in Settings.",
            usage,
        )

    def _map_error(self, exc: Exception) -> LlmError:
        if isinstance(exc, LlmError):
            return exc
        status = _status_code(exc)
        text = " ".join(str(e) for e in _chain(exc)).lower()
        name = f"{self.label} ({self.model})"
        log.warning(
            "%s/%s call failed: %s (HTTP %s)",
            self.provider.value,
            self.model,
            type(exc).__name__,
            status,
        )
        if status in (401, 403) or (
            status == 400 and ("api key" in text or "api_key_invalid" in text)
        ):
            # Gemini answers an invalid key with 400 API_KEY_INVALID, not 401.
            return LlmAuthError(f"{self.label} rejected the API key.", self.provider)
        if status == 404:
            return LlmModelNotFoundError(
                f"The model '{self.model}' isn't available for your {self.label} key. "
                "Check the model in Settings."
            )
        if status in (408, 429) or (status is not None and status >= 500) or _is_transient(exc):
            return LlmUnavailableError(f"{name} is busy or unreachable right now.")
        if status is not None:
            return LlmError(f"{name} returned HTTP {status}.")
        return LlmError(f"Calling {name} failed ({type(exc).__name__}).")


def _inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace `{"$ref": "#/$defs/X"}` with the definition itself. Schemas here aren't recursive."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                return resolve(defs[ref.removeprefix("#/$defs/")])
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


def _chain(exc: BaseException) -> list[BaseException]:
    """`exc` and the exceptions it was raised from. LangChain wraps the SDK's exception."""
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen and len(seen) < 10:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


def _status_code(exc: BaseException) -> int | None:
    for e in _chain(exc):
        for attr in ("status_code", "code"):
            value = getattr(e, attr, None)
            if isinstance(value, int) and 100 <= value < 600:
                return value
        response = getattr(e, "response", None)
        value = getattr(response, "status_code", None)
        if isinstance(value, int):
            return value
    return None


_TRANSIENT_TYPES: tuple[type[BaseException], ...] = (
    httpx.TransportError,
    openai.APIConnectionError,  # includes APITimeoutError
    anthropic.APIConnectionError,
    TimeoutError,
)


def _is_transient(exc: BaseException) -> bool:
    return any(
        isinstance(e, _TRANSIENT_TYPES) or "Timeout" in type(e).__name__ for e in _chain(exc)
    )
