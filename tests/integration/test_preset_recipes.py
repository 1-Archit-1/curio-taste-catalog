"""Preset prompts, recipes, hand edits and the linked Pick list (#23, ADR 0008)."""

from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from curio.clients.providers import KeyType
from curio.crypto import KeyEncryptor, generate_keypair
from curio.recipes import blank_recipe
from curio.repositories import keys as keys_repo
from curio.repositories import sources as sources_repo
from curio.services import sources as sources_service
from curio.services import users as users_service

# The API only stores keys here; no worker decrypts them.
_PUBLIC_KEY = generate_keypair().public_key

EDITED_RECIPE = {
    "prompt_type": "topic",
    "hard": {"required_keywords": [{"id": 207317, "name": "christmas"}]},
    "soft": {"mood_text": "cozy holiday comedies"},
}


async def _login_new_user(
    client: httpx.AsyncClient,
    session: AsyncSession,
    username: str,
    keys: tuple[KeyType, ...] = (KeyType.TMDB, KeyType.GEMINI),
) -> UUID:
    """A logged-in user with the keys a prompt needs (TMDB and Gemini) unless told otherwise."""
    provisioned = await users_service.create_user_with_login_token(session, username=username)
    for key_type in keys:
        await keys_repo.upsert_api_key(
            session,
            user_id=provisioned.user.id,
            key_type=key_type.value,
            encrypted_key=KeyEncryptor(_PUBLIC_KEY).encrypt("k-1234"),
            last4="1234",
        )
    resp = await client.post("/api/auth/login", json={"token": provisioned.login_token})
    assert resp.status_code == 200
    return provisioned.user.id


async def _create(client: httpx.AsyncClient, **fields: object) -> dict:
    resp = await client.post("/api/presets", json={"name": "P", "media_type": "movie", **fields})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _subscribe(session: AsyncSession, user_id: UUID, role: str, key: str = "list") -> UUID:
    source = await sources_repo.get_or_create_source(
        session,
        kind="lb_list_csv",
        owner_user_id=user_id,
        external_key=key,
        label="My list",
        url=None,
    )
    await sources_service.subscribe_user_to_source(
        session, user_id=user_id, source=source, role=role
    )
    return source.id


@pytest.mark.parametrize("prompt", [None, "", "   "])
async def test_blank_prompt_gets_a_ready_taste_led_recipe(
    client: httpx.AsyncClient, session: AsyncSession, prompt: str | None
) -> None:
    await _login_new_user(client, session, "blank_prompt_u")
    body = await _create(client, **({} if prompt is None else {"prompt": prompt}))
    assert body["prompt"] is None
    assert body["recipe"] == blank_recipe().model_dump(mode="json")
    assert body["recipe_status"] == "ready"
    assert body["recipe_error"] is None
    assert body["recipe_edited"] is False


async def test_non_empty_prompt_is_stripped_and_queues_a_compile(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "prompt_u")
    body = await _create(client, prompt="  melancholic road thrillers ")
    assert body["prompt"] == "melancholic road thrillers"
    assert body["recipe"] is None
    assert body["recipe_status"] == "compiling"
    latest = await client.get(f"/api/presets/{body['id']}/jobs/latest?job_kind=compile")
    job = latest.json()["job"]
    assert (job["job_kind"], job["status"]) == ("compile", "queued")
    other_kind = await client.get(f"/api/presets/{body['id']}/jobs/latest?job_kind=regenerate")
    assert other_kind.json()["job"] is None


async def test_prompt_needs_tmdb_and_llm_keys(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "no_llm_u", keys=(KeyType.TMDB,))
    resp = await client.post(
        "/api/presets", json={"name": "P", "media_type": "movie", "prompt": "noir"}
    )
    assert resp.status_code == 422
    assert "missing: gemini" in resp.json()["detail"]
    assert (await client.get("/api/presets")).json()["presets"] == []  # nothing was saved
    # A blank prompt needs no LLM key.
    await _create(client)


async def test_prompt_with_a_paused_llm_key_is_rejected(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _login_new_user(client, session, "paused_llm_u")
    await session.execute(
        text(
            "UPDATE user_api_keys SET paused_reason = 'Gemini rejected the API key.' "
            "WHERE user_id = :u AND key_type = 'gemini'"
        ),
        {"u": user_id},
    )
    resp = await client.post(
        "/api/presets", json={"name": "P", "media_type": "movie", "prompt": "noir"}
    )
    assert resp.status_code == 409
    assert "Gemini key paused" in resp.json()["detail"]


async def test_compile_route_recompiles_and_blank_prompts_need_no_job(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "compile_route_u")
    blank = await _create(client)
    resp = await client.post(f"/api/presets/{blank['id']}/compile")
    assert resp.status_code == 202
    assert resp.json()["job_id"] is None
    assert resp.json()["preset"]["recipe_status"] == "ready"

    prompted = await _create(client, prompt="noir")
    edited = await client.put(f"/api/presets/{prompted['id']}/recipe", json=EDITED_RECIPE)
    assert edited.json()["recipe_edited"] is True
    resp = await client.post(f"/api/presets/{prompted['id']}/compile")
    assert resp.status_code == 202
    assert resp.json()["job_id"] is not None
    assert resp.json()["preset"]["recipe_status"] == "compiling"

    assert (await client.post(f"/api/presets/{UUID(int=5)}/compile")).status_code == 404


async def test_prompt_length_is_capped(client: httpx.AsyncClient, session: AsyncSession) -> None:
    await _login_new_user(client, session, "long_prompt_u")
    resp = await client.post(
        "/api/presets", json={"name": "P", "media_type": "movie", "prompt": "x" * 301}
    )
    assert resp.status_code == 422
    await _create(client, prompt="x" * 300)


async def test_prompt_length_and_ready_recipe_are_enforced_by_the_database(
    session: AsyncSession,
) -> None:
    user = (await users_service.create_user_with_login_token(session, username="db_u")).user
    for values in (
        "'x', repeat('y', 301), NULL, NULL",  # prompt too long
        "'x', '', NULL, NULL",  # blank prompts are NULL
        "'x', NULL, NULL, 'ready'",  # ready without a recipe
        "'x', NULL, NULL, 'done'",  # unknown status
    ):
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                await session.execute(
                    text(
                        "INSERT INTO catalog_presets "
                        "(user_id, media_type, name, prompt, recipe, recipe_status) "
                        f"VALUES (:u, 'movie', {values})"
                    ),
                    {"u": user.id},
                )


async def test_hand_edit_is_ready_and_survives_until_discarded(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "edit_u")
    preset = await _create(client, prompt="shows which are christmas themed")
    pid = preset["id"]

    edited = await client.put(f"/api/presets/{pid}/recipe", json=EDITED_RECIPE)
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["recipe_status"] == "ready"
    assert body["recipe_edited"] is True
    assert body["recipe"]["prompt_type"] == "topic"
    assert body["recipe"]["schema_version"] == 1
    assert body["recipe"]["soft"]["mood_text"] == "cozy holiday comedies"

    # Other fields, and an unchanged prompt, leave the edits alone.
    renamed = await client.patch(
        f"/api/presets/{pid}",
        json={"name": "Christmas", "prompt": "shows which are christmas themed"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["recipe_edited"] is True

    conflict = await client.patch(f"/api/presets/{pid}", json={"prompt": "something I'd love"})
    assert conflict.status_code == 409
    assert "discard_recipe_edits" in conflict.json()["detail"]
    unchanged = (await client.get("/api/presets")).json()["presets"][0]
    assert unchanged["prompt"] == "shows which are christmas themed"

    cleared = await client.patch(
        f"/api/presets/{pid}", json={"prompt": None, "discard_recipe_edits": True}
    )
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["prompt"] is None
    assert body["recipe"] == blank_recipe().model_dump(mode="json")
    assert body["recipe_edited"] is False


async def test_invalid_recipe_edit_is_rejected(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "bad_edit_u")
    pid = (await _create(client))["id"]
    for recipe in (
        {"prompt_type": "vibes"},
        {"prompt_type": "topic", "hard": {"year_from": 2000, "year_to": 1990}},
        {"prompt_type": "topic", "schema_version": 2},
    ):
        resp = await client.put(f"/api/presets/{pid}/recipe", json=recipe)
        assert resp.status_code == 422, recipe


async def test_recipe_edit_of_another_users_preset_is_not_found(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    await _login_new_user(client, session, "owner_u")
    pid = (await _create(client))["id"]
    await _login_new_user(client, session, "intruder_u")
    resp = await client.put(f"/api/presets/{pid}/recipe", json=EDITED_RECIPE)
    assert resp.status_code == 404


async def test_preset_links_only_a_pick_list_source(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _login_new_user(client, session, "pick_list_u")
    pick_list = await _subscribe(session, user_id, "pick_list")
    inspiration = await _subscribe(session, user_id, "taste", key="friend")

    preset = await _create(client, pick_list_source_id=str(pick_list))
    assert preset["pick_list_source_id"] == str(pick_list)

    for source_id in (inspiration, UUID(int=1)):
        resp = await client.patch(
            f"/api/presets/{preset['id']}", json={"pick_list_source_id": str(source_id)}
        )
        assert resp.status_code == 422
        resp = await client.post(
            "/api/presets",
            json={"name": "Q", "media_type": "movie", "pick_list_source_id": str(source_id)},
        )
        assert resp.status_code == 422

    unlinked = await client.patch(
        f"/api/presets/{preset['id']}", json={"pick_list_source_id": None}
    )
    assert unlinked.json()["pick_list_source_id"] is None


async def _linked_source(client: httpx.AsyncClient) -> str | None:
    return (await client.get("/api/presets")).json()["presets"][0]["pick_list_source_id"]


async def test_changing_the_role_clears_the_link(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _login_new_user(client, session, "role_change_u")
    pick_list = await _subscribe(session, user_id, "pick_list")
    await _create(client, pick_list_source_id=str(pick_list))

    resp = await client.patch(f"/api/sources/{pick_list}", json={"role": "pick_list"})
    assert resp.status_code == 200
    assert await _linked_source(client) == str(pick_list)

    resp = await client.patch(f"/api/sources/{pick_list}", json={"role": "taste"})
    assert resp.status_code == 200
    assert await _linked_source(client) is None


async def test_resubscribing_with_another_role_clears_the_link(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _login_new_user(client, session, "resubscribe_u")
    pick_list = await _subscribe(session, user_id, "pick_list")
    await _create(client, pick_list_source_id=str(pick_list))
    await _subscribe(session, user_id, "self")
    assert await _linked_source(client) is None


async def test_removing_the_source_clears_the_link(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _login_new_user(client, session, "unsubscribe_u")
    pick_list = await _subscribe(session, user_id, "pick_list")
    await _create(client, pick_list_source_id=str(pick_list))
    resp = await client.delete(f"/api/sources/{pick_list}")
    assert resp.status_code == 200, resp.text
    assert await _linked_source(client) is None
