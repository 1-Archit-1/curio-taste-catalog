"""External provider API key validation clients.

Rules (docs/architecture.md & ADR 0002):
- `clients` only use httpx and never touch the database.
- Never log API keys, auth headers, or URLs containing key query parameters.
"""

from dataclasses import dataclass
from enum import StrEnum

import httpx

DEFAULT_TIMEOUT_SECONDS = 10.0


class KeyType(StrEnum):
    TMDB = "tmdb"
    GEMINI = "gemini"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"
    # Not a pasted API key: the OAuth grant in `simkl_connections` (#6). It is a key type so that
    # job pausing, the decrypt audit and `jobs.required_keys` treat it like the others.
    SIMKL = "simkl"


# The keys a user pastes into Settings. `KeyType.SIMKL` is connected under Taste Sources instead.
API_KEY_TYPES: tuple[KeyType, ...] = (
    KeyType.TMDB,
    KeyType.GEMINI,
    KeyType.OPENAI,
    KeyType.ANTHROPIC,
    KeyType.OPENROUTER,
)
LLM_PROVIDERS: tuple[KeyType, ...] = (
    KeyType.GEMINI,
    KeyType.OPENAI,
    KeyType.ANTHROPIC,
    KeyType.OPENROUTER,
)


@dataclass(frozen=True)
class KeyValidationResult:
    ok: bool
    status_code: int | None = None
    detail: str = ""
    # For LLM keys: whether the model checked is available to the key. `None` when not checked.
    model_available: bool | None = None


def _interpret_status(provider: KeyType, status_code: int) -> KeyValidationResult:
    if 200 <= status_code < 300:
        return KeyValidationResult(ok=True, status_code=status_code, detail="Key is valid.")
    if status_code in (401, 403):
        return KeyValidationResult(
            ok=False,
            status_code=status_code,
            detail=f"{provider.value} rejected the API key (HTTP {status_code}).",
        )
    if status_code == 429:
        return KeyValidationResult(
            ok=False,
            status_code=status_code,
            detail=f"{provider.value} rate-limited or quota-exhausted (HTTP 429).",
        )
    return KeyValidationResult(
        ok=False,
        status_code=status_code,
        detail=f"{provider.value} returned unexpected HTTP {status_code}.",
    )


@dataclass(frozen=True)
class ProviderEndpoints:
    """TMDB and LLM provider API base URLs. Built from `Settings` (`*_API_BASE_URL`), the one place
    they're configured, and shared by key tests and the clients that call the APIs."""

    tmdb: str
    gemini: str
    openai: str
    anthropic: str
    openrouter: str


ANTHROPIC_API_VERSION = "2023-06-01"


async def validate_provider_key(
    key_type: KeyType,
    api_key: str,
    *,
    endpoints: ProviderEndpoints,
    model: str | None = None,
    request_timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> KeyValidationResult:
    """Make a lightweight authenticated call to verify an API key before storing it.

    For an LLM key, `model` is also checked against the models the key can use, from the same
    response (or OpenRouter's public model list). A missing model doesn't fail the key: the result
    is `ok` with `model_available=False` and a detail that says so.
    """
    cleaned = api_key.strip()
    if not cleaned:
        return KeyValidationResult(ok=False, detail="API key cannot be empty.")

    try:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            if key_type is KeyType.TMDB:
                # TMDB supports both v4 Read Access Tokens (Bearer JWT) and v3 API keys.
                if len(cleaned) > 64 or "." in cleaned:
                    resp = await client.get(
                        f"{endpoints.tmdb}/configuration",
                        headers={
                            "Authorization": f"Bearer {cleaned}",
                            "Accept": "application/json",
                        },
                    )
                else:
                    resp = await client.get(
                        f"{endpoints.tmdb}/configuration",
                        params={"api_key": cleaned},
                        headers={"Accept": "application/json"},
                    )
            elif key_type is KeyType.GEMINI:
                resp = await client.get(
                    f"{endpoints.gemini}/v1beta/models",
                    params={"pageSize": 1000},
                    headers={"x-goog-api-key": cleaned},
                )
            elif key_type is KeyType.OPENAI:
                resp = await client.get(
                    f"{endpoints.openai}/models",
                    headers={"Authorization": f"Bearer {cleaned}"},
                )
            elif key_type is KeyType.ANTHROPIC:
                resp = await client.get(
                    f"{endpoints.anthropic}/v1/models",
                    params={"limit": 1000},
                    headers={
                        "x-api-key": cleaned,
                        "anthropic-version": ANTHROPIC_API_VERSION,
                    },
                )
            elif key_type is KeyType.OPENROUTER:
                resp = await client.get(
                    f"{endpoints.openrouter}/auth/key",
                    headers={"Authorization": f"Bearer {cleaned}"},
                )
            else:  # pragma: no cover - exhaustive enum
                return KeyValidationResult(ok=False, detail=f"Unsupported key type: {key_type}")
            result = _interpret_status(key_type, resp.status_code)
            if not result.ok or model is None or key_type is KeyType.TMDB:
                return result
            if key_type is KeyType.OPENROUTER:
                available = await _openrouter_has_model(client, endpoints, model)
            else:
                available = _listed_model(key_type, resp, model)
    except httpx.TimeoutException:
        return KeyValidationResult(
            ok=False,
            detail=f"Timed out contacting {key_type.value}.",
        )
    except httpx.HTTPError:
        # Intentionally omit exception text so no request URL/headers can leak.
        return KeyValidationResult(
            ok=False,
            detail=f"Network error contacting {key_type.value}.",
        )

    if available is False:
        return KeyValidationResult(
            ok=True,
            status_code=result.status_code,
            detail=(
                f"Key is valid, but the model '{model}' isn't available to it. "
                "Choose another model in Settings."
            ),
            model_available=False,
        )
    return KeyValidationResult(
        ok=True,
        status_code=result.status_code,
        detail=result.detail,
        model_available=available,
    )


def _listed_model(key_type: KeyType, resp: httpx.Response, model: str) -> bool | None:
    """Whether `model` is in a list-models response. `None` if the response can't be read."""
    try:
        data = resp.json()
        if key_type is KeyType.GEMINI:
            names = {m["name"].removeprefix("models/") for m in data["models"]}
        else:
            names = {m["id"] for m in data["data"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return model in names


async def _openrouter_has_model(
    client: httpx.AsyncClient, endpoints: ProviderEndpoints, model: str
) -> bool | None:
    resp = await client.get(f"{endpoints.openrouter}/models")
    if resp.status_code != 200:
        return None
    try:
        return model in {m["id"] for m in resp.json()["data"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


async def openrouter_model_exists(
    model: str,
    *,
    endpoints: ProviderEndpoints,
    request_timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> bool | None:
    """Check `model` against OpenRouter's public model list, which needs no key.

    `None` when the list can't be fetched or read, so an OpenRouter outage never blocks a save.
    """
    try:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            return await _openrouter_has_model(client, endpoints, model)
    except httpx.HTTPError:
        return None
