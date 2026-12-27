import httpx
import pytest

from curio.clients.providers import (
    KeyType,
    ProviderEndpoints,
    openrouter_model_exists,
    validate_provider_key,
)
from curio.services.keys import provider_endpoints

ENDPOINTS = provider_endpoints()


@pytest.mark.parametrize(
    ("key_type", "url", "api_key"),
    [
        (KeyType.TMDB, "https://api.themoviedb.org/3/configuration", "tmdb-v3-key-1234"),
        (
            KeyType.TMDB,
            "https://api.themoviedb.org/3/configuration",
            "eyJhbGciOiJIUzI1NiJ9.eyJhdWQiOiJ0ZXN0In0.signature",
        ),
        (
            KeyType.GEMINI,
            "https://generativelanguage.googleapis.com/v1beta/models",
            "AIzaSyTestGeminiKey1234",
        ),
        (KeyType.OPENAI, "https://api.openai.com/v1/models", "sk-proj-openai-test-5678"),
        (KeyType.ANTHROPIC, "https://api.anthropic.com/v1/models", "sk-ant-api03-test-9012"),
        (KeyType.OPENROUTER, "https://openrouter.ai/api/v1/auth/key", "sk-or-v1-test-3456"),
    ],
)
async def test_validate_provider_key_success(respx_mock, key_type, url, api_key):
    route = respx_mock.get(url).mock(return_value=httpx.Response(200, json={"ok": True}))

    result = await validate_provider_key(key_type, api_key, endpoints=ENDPOINTS)

    assert result.ok is True
    assert result.status_code == 200
    assert route.called


async def test_validate_provider_key_rejects_401_without_leaking_secret(respx_mock):
    secret = "sk-ant-never-leak-this-secret-9999"
    respx_mock.get("https://api.anthropic.com/v1/models").mock(
        return_value=httpx.Response(401, json={"error": "invalid"})
    )

    result = await validate_provider_key(KeyType.ANTHROPIC, secret, endpoints=ENDPOINTS)

    assert result.ok is False
    assert result.status_code == 401
    assert secret not in result.detail


async def test_validate_provider_key_handles_network_error_without_leaking_secret(respx_mock):
    secret = "tmdb-secret-v3-key-7777"
    respx_mock.get("https://api.themoviedb.org/3/configuration").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    result = await validate_provider_key(KeyType.TMDB, secret, endpoints=ENDPOINTS)

    assert result.ok is False
    assert secret not in result.detail


async def test_validate_provider_key_empty_makes_no_network_call(respx_mock):
    result = await validate_provider_key(KeyType.OPENAI, "   ", endpoints=ENDPOINTS)
    assert result.ok is False
    assert len(respx_mock.calls) == 0


@pytest.mark.parametrize(
    ("key_type", "url", "listing", "model"),
    [
        (
            KeyType.GEMINI,
            "https://generativelanguage.googleapis.com/v1beta/models",
            {"models": [{"name": "models/gemini-3.5-flash-lite"}]},
            "gemini-3.5-flash-lite",
        ),
        (
            KeyType.OPENAI,
            "https://api.openai.com/v1/models",
            {"data": [{"id": "gpt-6-luna"}]},
            "gpt-6-luna",
        ),
        (
            KeyType.ANTHROPIC,
            "https://api.anthropic.com/v1/models",
            {"data": [{"id": "claude-haiku-5-5"}]},
            "claude-haiku-5-5",
        ),
    ],
)
async def test_key_test_checks_the_model_against_the_key_s_model_list(
    respx_mock, key_type, url, listing, model
):
    respx_mock.get(url).mock(return_value=httpx.Response(200, json=listing))

    found = await validate_provider_key(key_type, "key-1234", endpoints=ENDPOINTS, model=model)
    assert (found.ok, found.model_available) == (True, True)

    typo = await validate_provider_key(
        key_type, "key-1234", endpoints=ENDPOINTS, model=model + "-typo"
    )
    assert (typo.ok, typo.model_available) == (True, False)
    assert f"'{model}-typo' isn't available" in typo.detail


async def test_unreadable_model_list_leaves_the_model_unchecked(respx_mock):
    respx_mock.get("https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(200, json={"unexpected": True})
    )
    result = await validate_provider_key(
        KeyType.OPENAI, "sk-1234", endpoints=ENDPOINTS, model="gpt-6-luna"
    )
    assert (result.ok, result.model_available) == (True, None)


async def test_openrouter_model_is_checked_against_the_public_list(respx_mock):
    respx_mock.get("https://openrouter.ai/api/v1/auth/key").mock(
        return_value=httpx.Response(200, json={"data": {}})
    )
    models = respx_mock.get("https://openrouter.ai/api/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "google/gemini-3.5-flash-lite"}]})
    )
    result = await validate_provider_key(
        KeyType.OPENROUTER, "sk-or-1234", endpoints=ENDPOINTS, model="google/nope"
    )
    assert (result.ok, result.model_available) == (True, False)
    # The public list is fetched without the key.
    assert "authorization" not in models.calls.last.request.headers

    assert await openrouter_model_exists("google/gemini-3.5-flash-lite", endpoints=ENDPOINTS)
    assert await openrouter_model_exists("google/nope", endpoints=ENDPOINTS) is False


async def test_openrouter_outage_never_blocks(respx_mock):
    respx_mock.get("https://openrouter.ai/api/v1/models").mock(
        side_effect=httpx.ConnectError("down")
    )
    assert await openrouter_model_exists("any/model", endpoints=ENDPOINTS) is None


async def test_provider_urls_come_from_configuration(respx_mock):
    custom = ProviderEndpoints(
        tmdb="https://tmdb.example/3",
        gemini="https://gemini.example",
        openai="https://openai.example/v1",
        anthropic="https://anthropic.example",
        openrouter="https://router.example/api/v1",
    )
    route = respx_mock.get("https://router.example/api/v1/auth/key").mock(
        return_value=httpx.Response(200, json={"data": {}})
    )
    result = await validate_provider_key(KeyType.OPENROUTER, "sk-or-1234", endpoints=custom)
    assert result.ok and route.called
    tmdb = respx_mock.get("https://tmdb.example/3/configuration").mock(
        return_value=httpx.Response(200, json={})
    )
    assert (await validate_provider_key(KeyType.TMDB, "abc123", endpoints=custom)).ok
    assert tmdb.called
