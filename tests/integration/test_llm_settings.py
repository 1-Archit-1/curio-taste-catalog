"""The user's LLM model in Settings, and the model check in key tests (#23)."""

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from curio.services import users as users_service

GEMINI_MODELS = "https://generativelanguage.googleapis.com/v1beta/models"
OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"


async def _login(client: httpx.AsyncClient, session: AsyncSession, username: str) -> None:
    provisioned = await users_service.create_user_with_login_token(session, username=username)
    resp = await client.post("/api/auth/login", json={"token": provisioned.login_token})
    assert resp.status_code == 200


async def test_settings_show_default_models_and_save_the_user_s_model(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login(client, session, "llm_model_u")
    body = (await client.get("/api/settings")).json()
    assert body["llm_model"] is None
    assert body["llm_default_models"] == {
        "gemini": "gemini-3.5-flash-lite",
        "openai": "gpt-6-luna",
        "anthropic": "claude-haiku-5-5",
        "openrouter": "google/gemini-3.5-flash-lite",
    }

    saved = await client.patch(
        "/api/settings", json={"llm_provider": "gemini", "llm_model": " gemini-3.6-flash "}
    )
    assert saved.json()["llm_model"] == "gemini-3.6-flash"
    # Same provider, model not sent: kept.
    kept = await client.patch(
        "/api/settings", json={"llm_provider": "gemini", "monthly_token_budget": 5000}
    )
    assert kept.json()["llm_model"] == "gemini-3.6-flash"
    # A blank model goes back to the default.
    cleared = await client.patch("/api/settings", json={"llm_provider": "gemini", "llm_model": ""})
    assert cleared.json()["llm_model"] is None


async def test_changing_provider_clears_the_model(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login(client, session, "llm_switch_u")
    await client.patch("/api/settings", json={"llm_provider": "gemini", "llm_model": "gemini-x"})
    switched = await client.patch("/api/settings", json={"llm_provider": "anthropic"})
    assert switched.json()["llm_model"] is None


async def test_openrouter_model_is_checked_on_save(
    client: httpx.AsyncClient, session: AsyncSession, respx_mock
) -> None:
    await _login(client, session, "llm_openrouter_u")
    respx_mock.get(OPENROUTER_MODELS).mock(
        return_value=httpx.Response(200, json={"data": [{"id": "google/gemini-3.5-flash-lite"}]})
    )
    typo = await client.patch(
        "/api/settings", json={"llm_provider": "openrouter", "llm_model": "google/gemini-typo"}
    )
    assert typo.status_code == 422
    assert typo.json()["detail"] == "OpenRouter has no model 'google/gemini-typo'."
    ok = await client.patch(
        "/api/settings",
        json={"llm_provider": "openrouter", "llm_model": "google/gemini-3.5-flash-lite"},
    )
    assert ok.json()["llm_model"] == "google/gemini-3.5-flash-lite"


async def test_openrouter_outage_does_not_block_saving(
    client: httpx.AsyncClient, session: AsyncSession, respx_mock
) -> None:
    await _login(client, session, "llm_openrouter_down_u")
    respx_mock.get(OPENROUTER_MODELS).mock(return_value=httpx.Response(503))
    ok = await client.patch(
        "/api/settings", json={"llm_provider": "openrouter", "llm_model": "any/model"}
    )
    assert ok.status_code == 200


async def test_key_test_reports_an_unavailable_model(
    client: httpx.AsyncClient, session: AsyncSession, respx_mock
) -> None:
    await _login(client, session, "llm_key_test_u")
    await client.patch("/api/settings", json={"llm_provider": "gemini", "llm_model": "gemini-x"})
    respx_mock.get(GEMINI_MODELS).mock(
        return_value=httpx.Response(
            200, json={"models": [{"name": "models/gemini-3.5-flash-lite"}]}
        )
    )
    tested = (
        await client.post("/api/settings/keys/gemini/test", json={"api_key": "AIza-test-1234"})
    ).json()
    assert tested["ok"] is True
    assert tested["model_available"] is False
    assert "'gemini-x' isn't available" in tested["detail"]

    # With the default model, the same key passes the model check.
    await client.patch("/api/settings", json={"llm_provider": "gemini", "llm_model": None})
    tested = (
        await client.post("/api/settings/keys/gemini/test", json={"api_key": "AIza-test-1234"})
    ).json()
    assert (tested["ok"], tested["model_available"]) == (True, True)

    # TMDB keys have no model.
    respx_mock.get("https://api.themoviedb.org/3/configuration").mock(
        return_value=httpx.Response(200, json={})
    )
    tmdb = (await client.post("/api/settings/keys/tmdb/test", json={"api_key": "abc"})).json()
    assert tmdb["model_available"] is None
