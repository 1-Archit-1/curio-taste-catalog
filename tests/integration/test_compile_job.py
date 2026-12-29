"""The `compile` job (#23): prompt -> LLM (fake) -> TMDB names (recorded) -> stored recipe."""

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import httpx2
import pytest
import respx
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients import llm as llm_client
from curio.clients.providers import KeyType
from curio.clients.ratelimit import RateLimiter
from curio.crypto import Keypair
from curio.db.models.catalogs import CatalogPreset
from curio.db.models.jobs import Job, RunEvent
from curio.db.models.llm import LlmUsage
from curio.db.models.users import User
from curio.recipes import Recipe
from curio.repositories import jobs as jobs_repo
from curio.services import catalogs as catalogs_service
from curio.services import jobs as jobs_service
from curio.services import keys as keys_service
from curio.services.users import ProvisionedUser
from tests.integration.compile_support import (
    FakeLlm,
    answer,
    fixture,
    install_fake_llm,
    mock_tmdb,
    save_keys,
)
from tests.integration.lb_support import worker_settings

MakeUser = Callable[[str], Awaitable[ProvisionedUser]]
SessionFactory = async_sessionmaker[AsyncSession]


@pytest.fixture
async def user(
    make_committed_user: MakeUser, audit_session_factory: SessionFactory, keypair: Keypair
) -> UUID:
    provisioned = await make_committed_user("compile_user")
    await save_keys(
        audit_session_factory, user_id=provisioned.user.id, public_key=keypair.public_key
    )
    return provisioned.user.id


@pytest.fixture
def settings(migrated_database_url: str, keypair: Keypair):
    return worker_settings(migrated_database_url, keypair)


async def _create(
    sf: SessionFactory, user_id: UUID, prompt: str | None, media_type: str = "movie"
) -> UUID:
    async with sf() as s:
        preset = await catalogs_service.create_preset(
            s, user_id=user_id, name="P", media_type=media_type, prompt=prompt
        )
        await s.commit()
        return preset.id


async def _edit_prompt(
    sf: SessionFactory, user_id: UUID, preset_id: UUID, prompt: str | None, **kwargs
) -> None:
    async with sf() as s:
        await catalogs_service.update_preset(
            s, user_id=user_id, preset_id=preset_id, prompt=prompt, **kwargs
        )
        await s.commit()


async def _run_one(sf: SessionFactory, settings) -> bool:
    """Run one compile. The regenerate a successful compile queues is left alone."""
    return await jobs_service.process_one_job(
        sf,
        settings=settings,
        rate_limiter=RateLimiter(1000),
        worker_id="w1",
        job_kinds=("compile",),
    )


async def _preset(sf: SessionFactory, user_id: UUID, preset_id: UUID) -> CatalogPreset:
    async with sf() as s:
        preset = await catalogs_service.get_preset(s, user_id=user_id, preset_id=preset_id)
        assert preset is not None
        return preset


async def _compile_job(sf: SessionFactory, user_id: UUID, preset_id: UUID) -> Job:
    async with sf() as s:
        job = await jobs_repo.get_latest_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="compile"
        )
        assert job is not None
        return job


async def _compile(
    sf: SessionFactory, settings, user_id: UUID, prompt: str, media_type: str = "movie"
) -> Recipe:
    preset_id = await _create(sf, user_id, prompt, media_type)
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user_id, preset_id)
    job = await _compile_job(sf, user_id, preset_id)
    assert (job.status, job.last_error, preset.recipe_status) == ("succeeded", None, "ready")
    # A successful compile queues a regenerate so the titles follow the new recipe.
    assert await _active_regenerate_trigger(sf, user_id, preset_id) == "preset_edit"
    return Recipe.model_validate(preset.recipe)


async def _active_regenerate_trigger(sf: SessionFactory, user_id: UUID, preset_id: UUID):
    async with sf() as s:
        job = await jobs_repo.get_active_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
        )
        return job.trigger if job else None


def _exact(fixture_name: str, field: str, name: str) -> dict:
    return next(r for r in fixture(fixture_name)["results"] if r[field].casefold() == name)


# --- The example prompts from the issue ------------------------------------------------------


EXAMPLES = {
    "movies like Bodies Bodies Bodies": answer(
        prompt_type="like_title",
        seeds=[{"title": "Bodies Bodies Bodies", "year": 2022, "media_type": None}],
    ),
    "shows which are christmas themed": answer(
        prompt_type="topic", required_keywords=["christmas"], mood_text="christmas"
    ),
    "melancholic road thrillers": answer(
        prompt_type="mood",
        required_genres=["Thriller"],
        preferred_keywords=["road trip"],
        mood_text="melancholic road thrillers",
    ),
    "90s Korean thrillers under 100 minutes": answer(
        prompt_type="topic",
        required_genres=["Thriller"],
        year_from=1990,
        year_to=1999,
        runtime_max=100,
        original_language="ko",
        mood_text="Korean thrillers",
    ),
    "Villeneuve-style sci-fi": answer(
        prompt_type="mixed",
        required_genres=["Science Fiction"],
        people=["Denis Villeneuve"],
        mood_text="cerebral, atmospheric sci-fi",
    ),
    "something I'd love": answer(prompt_type="taste_led"),
    "hidden gems, no horror": answer(
        prompt_type="taste_led", excluded_genres=["Horror"], popularity="lesser_known"
    ),
}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeLlm:
    return install_fake_llm(monkeypatch, FakeLlm(answers=dict(EXAMPLES)))


async def test_like_title_resolves_the_seed_with_alternatives(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(
        audit_session_factory, settings, user, "movies like Bodies Bodies Bodies"
    )
    expected = _exact("search_movie_bodies.json", "title", "bodies bodies bodies")
    assert recipe.prompt_type == "like_title"
    [seed] = recipe.seeds
    assert (seed.query, seed.match.tmdb_id, seed.match.year) == (
        "Bodies Bodies Bodies",
        expected["id"],
        2022,
    )
    assert seed.match.poster_path == expected["poster_path"]
    assert seed.match.tmdb_id not in {a.tmdb_id for a in seed.alternatives}
    assert recipe.soft.mood_text is None
    assert recipe.warnings == []


async def test_topic_prompt_requires_the_keyword(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(
        audit_session_factory, settings, user, "shows which are christmas themed", "series"
    )
    christmas = _exact("search_keyword_christmas.json", "name", "christmas")
    assert recipe.prompt_type == "topic"
    assert [(k.id, k.name) for k in recipe.hard.required_keywords] == [
        (christmas["id"], "christmas")
    ]
    assert recipe.soft.mood_text == "christmas"


async def test_mood_prompt_requires_the_genre_and_prefers_the_keyword(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(audit_session_factory, settings, user, "melancholic road thrillers")
    road_trip = _exact("search_keyword_road_trip.json", "name", "road trip")
    assert recipe.prompt_type == "mood"
    assert [g.name for g in recipe.hard.required_genres] == ["Thriller"]
    assert [k.id for k in recipe.soft.keywords] == [road_trip["id"]]
    assert recipe.hard.required_keywords == []
    assert recipe.soft.mood_text == "melancholic road thrillers"


async def test_constraints_stay_out_of_the_mood_text(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(
        audit_session_factory, settings, user, "90s Korean thrillers under 100 minutes"
    )
    hard = recipe.hard
    assert (hard.year_from, hard.year_to, hard.original_language, hard.runtime_max) == (
        1990,
        1999,
        "ko",
        100,
    )
    assert [(g.id, g.name) for g in hard.required_genres] == [(53, "Thriller")]
    assert recipe.soft.mood_text == "Korean thrillers"


async def test_style_of_a_person_is_a_preference(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(audit_session_factory, settings, user, "Villeneuve-style sci-fi")
    villeneuve = _exact("search_person_villeneuve.json", "name", "denis villeneuve")
    assert recipe.prompt_type == "mixed"
    assert [g.name for g in recipe.hard.required_genres] == ["Science Fiction"]
    assert [(p.id, p.name) for p in recipe.soft.people] == [(villeneuve["id"], "Denis Villeneuve")]


async def test_taste_led_prompt_has_no_constraints(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(audit_session_factory, settings, user, "something I'd love")
    assert recipe == Recipe(prompt_type="taste_led")


async def test_negation_becomes_an_excluded_genre(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    recipe = await _compile(audit_session_factory, settings, user, "hidden gems, no horror")
    assert [(g.id, g.name) for g in recipe.hard.excluded_genres] == [(27, "Horror")]
    assert (recipe.hard.max_popularity, recipe.hard.min_vote_count) == (15.0, 50)
    assert recipe.soft.mood_text is None


# --- Name resolution failures (ADR 0008 §2) -------------------------------------------------


async def test_unresolvable_names_are_dropped_with_warnings(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    fake.answers["gen z satire with Nobody Atall"] = answer(
        prompt_type="mood",
        preferred_keywords=["zzz no such keyword"],
        people=["Nobody Atall"],
        mood_text="gen z satire",
    )
    recipe = await _compile(audit_session_factory, settings, user, "gen z satire with Nobody Atall")
    assert [(w.kind, w.name) for w in recipe.warnings] == [
        ("keyword", "zzz no such keyword"),
        ("person", "Nobody Atall"),
    ]
    assert recipe.soft.keywords == [] and recipe.soft.people == []
    assert recipe.soft.mood_text == "gen z satire"


async def test_ambiguous_seed_takes_the_best_match_and_keeps_alternatives(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    fake.answers["like Drive"] = answer(
        prompt_type="like_title", seeds=[{"title": "Drive", "year": None, "media_type": None}]
    )
    recipe = await _compile(audit_session_factory, settings, user, "like Drive")
    results = fixture("search_movie_drive.json")["results"]
    exact = [r for r in results if r["title"] == "Drive"]
    most_popular = max(exact, key=lambda r: r["popularity"])
    [seed] = recipe.seeds
    assert seed.match.tmdb_id == most_popular["id"]
    assert len(seed.alternatives) == min(5, len(results) - 1)


async def test_like_title_fails_when_no_seed_resolves_and_keeps_the_previous_recipe(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    assert await _run_one(sf, settings)
    previous = (await _preset(sf, user, preset_id)).recipe
    async with sf() as s:  # clear the regenerate the first compile queued
        await jobs_repo.cancel_active_preset_jobs(
            s, user_id=user, preset_id=preset_id, job_kind="regenerate"
        )
        await s.commit()

    fake.answers["like Qwzx Plorb"] = answer(
        prompt_type="like_title", seeds=[{"title": "Qwzx Plorb", "year": 1999, "media_type": None}]
    )
    await _edit_prompt(sf, user, preset_id, "like Qwzx Plorb")
    assert (await _preset(sf, user, preset_id)).recipe_status == "compiling"
    assert await _run_one(sf, settings)

    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "failed"
    assert preset.recipe_error == (
        'Couldn\'t find "Qwzx Plorb" on TMDB. Check the spelling, or add the year.'
    )
    assert preset.recipe == previous
    job = await _compile_job(sf, user, preset_id)
    assert (job.status, job.attempts) == ("failed", 1)  # permanent: no retries
    # A failed compile changes no recipe, so nothing regenerates.
    assert await _active_regenerate_trigger(sf, user, preset_id) is None


# --- Validation, tokens and budget ----------------------------------------------------------


async def test_answer_outside_the_schema_fails_and_its_tokens_are_counted(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    fake.answers["broken"] = "unparseable"
    preset_id = await _create(sf, user, "broken")
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "failed"
    assert "didn't answer in the expected format" in (preset.recipe_error or "")
    async with sf() as s:
        usage = (await s.execute(select(LlmUsage).where(LlmUsage.user_id == user))).scalars().all()
    assert [(u.job_kind, u.provider, u.input_tokens, u.output_tokens) for u in usage] == [
        ("compile", "gemini", 120, 30)
    ]


async def test_inconsistent_answer_fails_with_a_reason(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    fake.answers["backwards years"] = answer(prompt_type="topic", year_from=2000, year_to=1990)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "backwards years")
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "failed"
    assert "year_from must not be after year_to" in (preset.recipe_error or "")


async def test_tokens_are_recorded_and_survive_preset_deletion(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    assert await _run_one(sf, settings)
    async with sf() as s:
        await catalogs_service.delete_preset(s, user_id=user, preset_id=preset_id)
        await s.commit()
        rows = (await s.execute(select(LlmUsage).where(LlmUsage.user_id == user))).scalars().all()
    assert [(r.model, r.input_tokens + r.output_tokens, r.run_id) for r in rows] == [
        ("gemini-3.5-flash-lite", 150, None)
    ]


async def test_compile_stops_at_the_monthly_budget(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    async with sf() as s:
        await s.execute(update(User).where(User.id == user).values(monthly_token_budget=200))
        await s.commit()
    first = await _create(sf, user, "something I'd love")  # 150 tokens: under budget
    assert await _run_one(sf, settings)
    assert (await _preset(sf, user, first)).recipe_status == "ready"
    second = await _create(sf, user, "hidden gems, no horror")  # also allowed: 150 < 200
    assert await _run_one(sf, settings)
    third = await _create(sf, user, "melancholic road thrillers")  # 300 spent >= 200
    assert await _run_one(sf, settings)

    assert (await _preset(sf, user, second)).recipe_status == "ready"
    preset = await _preset(sf, user, third)
    assert preset.recipe_status == "failed"
    assert preset.recipe_error == (
        "You've used your monthly token budget (300 of 200 tokens). Raise it in Settings, "
        "or wait until next month."
    )
    assert len(fake.calls) == 2  # the third compile never called the LLM


async def test_last_month_s_tokens_do_not_count(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    async with sf() as s:
        await s.execute(update(User).where(User.id == user).values(monthly_token_budget=200))
        await s.execute(
            LlmUsage.__table__.insert().values(
                user_id=user,
                job_kind="compile",
                provider="gemini",
                model="m",
                input_tokens=500,
                output_tokens=0,
                created_at=text("date_trunc('month', now()) - interval '1 day'"),
            )
        )
        await s.commit()
    await _compile(audit_session_factory, settings, user, "something I'd love")


# --- Status, edits and the queue ------------------------------------------------------------


async def test_prompt_edit_keeps_the_recipe_until_the_new_one_is_ready(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    assert await _run_one(sf, settings)
    await _edit_prompt(sf, user, preset_id, "hidden gems, no horror")
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "compiling"
    assert Recipe.model_validate(preset.recipe) == Recipe(prompt_type="taste_led")
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "ready"
    assert Recipe.model_validate(preset.recipe).hard.excluded_genres[0].name == "Horror"


async def test_hand_edits_need_the_discard_flag_and_recompiling_replaces_them(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    assert await _run_one(sf, settings)
    edited = Recipe(prompt_type="mood", soft={"mood_text": "cozy"})
    async with sf() as s:
        await catalogs_service.set_recipe(s, user_id=user, preset_id=preset_id, recipe=edited)
        await s.commit()

    with pytest.raises(catalogs_service.RecipeEditsWouldBeLostError):
        await _edit_prompt(sf, user, preset_id, "hidden gems, no horror")
    await _edit_prompt(sf, user, preset_id, "hidden gems, no horror", discard_recipe_edits=True)
    preset = await _preset(sf, user, preset_id)
    # The edits stay until the new compile succeeds.
    assert (preset.recipe_edited, Recipe.model_validate(preset.recipe)) == (True, edited)
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert (preset.recipe_status, preset.recipe_edited) == ("ready", False)

    # An explicit recompile also replaces a hand edit.
    async with sf() as s:
        await catalogs_service.set_recipe(s, user_id=user, preset_id=preset_id, recipe=edited)
        result = await catalogs_service.recompile_preset(s, user_id=user, preset_id=preset_id)
        await s.commit()
    assert result is not None and result[1] is not None
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert (preset.recipe_edited, preset.recipe_status) == (False, "ready")


async def test_hand_edit_cancels_an_active_compile(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    sf = audit_session_factory
    preset_id = await _create(sf, user, "hidden gems, no horror")
    edited = Recipe(prompt_type="mood", soft={"mood_text": "cozy"})
    async with sf() as s:
        await catalogs_service.set_recipe(s, user_id=user, preset_id=preset_id, recipe=edited)
        await s.commit()
    assert (await _compile_job(sf, user, preset_id)).status == "cancelled"
    assert not await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert (preset.recipe_status, Recipe.model_validate(preset.recipe)) == ("ready", edited)


async def test_one_active_compile_per_preset_and_edits_share_it(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    first = await _compile_job(sf, user, preset_id)
    await _edit_prompt(sf, user, preset_id, "hidden gems, no horror")
    assert (await _compile_job(sf, user, preset_id)).id == first.id  # reused, not duplicated

    async with sf() as s:
        with pytest.raises(jobs_service.DuplicateJobError):
            await jobs_service.enqueue_job(s, user_id=user, job_kind="compile", preset_id=preset_id)

    assert await _run_one(sf, settings)
    assert not await _run_one(sf, settings)
    recipe = Recipe.model_validate((await _preset(sf, user, preset_id)).recipe)
    assert recipe.hard.excluded_genres[0].name == "Horror"  # the queued job read the new prompt
    assert len(fake.calls) == 1


async def test_cooldown_delays_the_next_compile(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    assert await _run_one(sf, settings)
    first = await _compile_job(sf, user, preset_id)
    await _edit_prompt(sf, user, preset_id, "hidden gems, no horror", compile_cooldown_seconds=3600)
    second = await _compile_job(sf, user, preset_id)
    assert second.id != first.id
    assert second.run_at == first.created_at + timedelta(seconds=3600)
    assert not await _run_one(sf, settings)  # not due yet


async def test_prompt_changed_during_compile_retries_with_the_new_prompt(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")

    async def edit_while_reading() -> dict:
        await _edit_prompt(sf, user, preset_id, "hidden gems, no horror")
        return EXAMPLES["something I'd love"]

    fake.answers["something I'd love"] = edit_while_reading
    assert await _run_one(sf, settings)
    job = await _compile_job(sf, user, preset_id)
    assert (job.status, job.last_error) == (
        "queued",
        "The prompt changed while it was being read. Reading it again.",
    )
    async with sf() as s:
        await s.execute(update(Job).where(Job.id == job.id).values(run_at=text("now()")))
        await s.commit()
    assert await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "ready"
    assert Recipe.model_validate(preset.recipe).hard.excluded_genres[0].name == "Horror"


async def test_blank_prompt_needs_no_llm(user, audit_session_factory, settings, fake) -> None:
    sf = audit_session_factory
    preset_id = await _create(sf, user, None)
    assert not await _run_one(sf, settings)
    preset = await _preset(sf, user, preset_id)
    assert preset.recipe_status == "ready" and fake.calls == []


# --- Keys ----------------------------------------------------------------------------------


async def test_a_prompt_needs_the_llm_key(
    make_committed_user: MakeUser, audit_session_factory: SessionFactory, keypair: Keypair
) -> None:
    provisioned = await make_committed_user("compile_no_llm_key")
    await save_keys(
        audit_session_factory,
        user_id=provisioned.user.id,
        public_key=keypair.public_key,
        keys={KeyType.TMDB: "tmdb-only-1234"},
    )
    with pytest.raises(jobs_service.MissingRequiredKeysError) as exc:
        await _create(audit_session_factory, provisioned.user.id, "melancholic road thrillers")
    assert exc.value.missing_keys == ["gemini"]
    # A blank prompt still works with TMDB alone.
    await _create(audit_session_factory, provisioned.user.id, None)


async def test_rejected_llm_key_pauses_the_compile(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    fake.answers["rejected"] = llm_client.LlmAuthError(
        "Gemini rejected the API key.", KeyType.GEMINI
    )
    preset_id = await _create(sf, user, "rejected")
    assert await _run_one(sf, settings)
    job = await _compile_job(sf, user, preset_id)
    assert (job.status, job.paused_key_type) == ("paused", "gemini")
    assert (await _preset(sf, user, preset_id)).recipe_status == "compiling"

    # Deleting the paused key cancels the compile and says why.
    async with sf() as s:
        await keys_service.delete_user_api_key(s, user_id=user, key_type=KeyType.GEMINI)
        await s.commit()
    preset = await _preset(sf, user, preset_id)
    assert (preset.recipe_status, preset.recipe_error) == (
        "failed",
        "Compile cancelled: the gemini key was removed.",
    )


async def test_busy_provider_retries(user, audit_session_factory, settings, fake) -> None:
    sf = audit_session_factory
    fake.answers["busy"] = llm_client.LlmUnavailableError("Gemini is busy or unreachable.")
    preset_id = await _create(sf, user, "busy")
    assert await _run_one(sf, settings)
    job = await _compile_job(sf, user, preset_id)
    assert (job.status, job.attempts) == ("queued", 1)
    assert (await _preset(sf, user, preset_id)).recipe_status == "compiling"


async def test_unknown_model_fails_without_pausing_the_key(
    user, audit_session_factory, settings, fake
) -> None:
    sf = audit_session_factory
    fake.answers["typo"] = llm_client.LlmModelNotFoundError("The model 'x' isn't available.")
    preset_id = await _create(sf, user, "typo")
    assert await _run_one(sf, settings)
    assert (await _compile_job(sf, user, preset_id)).status == "failed"
    async with sf() as s:
        keys = await keys_service.list_user_key_metadata(s, user_id=user)
    assert keys[KeyType.GEMINI].paused_reason is None


async def test_job_keeps_the_provider_it_was_queued_with(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    sf = audit_session_factory
    preset_id = await _create(sf, user, "something I'd love")
    async with sf() as s:
        await s.execute(
            update(User).where(User.id == user).values(llm_provider="openai", llm_model="gpt-x")
        )
        await s.commit()
    assert await _run_one(sf, settings)
    assert (await _compile_job(sf, user, preset_id)).required_keys == ["tmdb", "gemini"]
    [built] = fake.built_with
    assert (built["provider"], built["model"]) == (KeyType.GEMINI, "gemini-3.5-flash-lite")


async def test_user_model_override_is_used(
    user, audit_session_factory, settings, fake, respx_mock
) -> None:
    mock_tmdb(respx_mock)
    async with audit_session_factory() as s:
        await s.execute(update(User).where(User.id == user).values(llm_model="gemini-3.6-flash"))
        await s.commit()
    await _compile(audit_session_factory, settings, user, "something I'd love")
    assert fake.built_with[0]["model"] == "gemini-3.6-flash"


async def test_no_api_key_reaches_rows_events_or_logs(
    make_committed_user: MakeUser,
    audit_session_factory: SessionFactory,
    keypair: Keypair,
    settings,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Runs the real OpenAI client (mock transport), once succeeding and once with a 401."""
    secret = "sk-proj-NEVER-LOG-THIS-9f8e7d"
    provisioned = await make_committed_user("compile_secret_user")
    user_id = provisioned.user.id
    sf = audit_session_factory
    await save_keys(
        sf,
        user_id=user_id,
        public_key=keypair.public_key,
        keys={KeyType.TMDB: "tmdb-NEVER-LOG-1234", KeyType.OPENAI: secret},
    )
    async with sf() as s:
        await s.execute(update(User).where(User.id == user_id).values(llm_provider="openai"))
        await s.commit()
    mock_tmdb(respx_mock)

    statuses = iter([200, 401])
    seen_auth: list[str] = []

    def openai_handler(request: httpx2.Request) -> httpx2.Response:
        seen_auth.append(request.headers["authorization"])
        status = next(statuses)
        if status == 401:
            return httpx2.Response(
                401, json={"error": {"message": f"Incorrect API key provided: {secret}"}}
            )
        content = (
            '{"prompt_type": "taste_led", "seeds": [], "required_genres": [], '
            '"excluded_genres": ["Horror"], "preferred_genres": [], "required_keywords": [], '
            '"excluded_keywords": [], "preferred_keywords": [], "people": [], '
            '"year_from": null, "year_to": null, "runtime_min": null, "runtime_max": null, '
            '"original_language": null, "popularity": "lesser_known", "mood_text": null}'
        )
        return httpx2.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-6-luna",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980},
            },
        )

    real_chat_model = llm_client.chat_model

    def chat_model_with_mock_transport(provider, **kwargs):
        transport = httpx2.MockTransport(openai_handler)
        return real_chat_model(
            provider,
            **kwargs,
            max_retries=0,
            http_async_client=httpx2.AsyncClient(transport=transport),
        )

    monkeypatch.setattr(llm_client, "chat_model", chat_model_with_mock_transport)
    caplog.set_level(logging.DEBUG)

    ok_preset = await _create(sf, user_id, "hidden gems, no horror")
    assert await _run_one(sf, settings)
    assert (await _preset(sf, user_id, ok_preset)).recipe_status == "ready"
    bad_preset = await _create(sf, user_id, "something I'd love")
    assert await _run_one(sf, settings)
    assert (await _compile_job(sf, user_id, bad_preset)).status == "paused"
    assert seen_auth == [f"Bearer {secret}"] * 2

    async with sf() as s:
        stored = [
            repr(row)
            for model in (Job, RunEvent, LlmUsage, CatalogPreset)
            for row in (
                await s.execute(select(model.__table__).where(model.user_id == user_id))
            ).all()
        ]
        runs = (
            await s.execute(text("SELECT error FROM runs WHERE user_id = :u"), {"u": user_id})
        ).all()
    dump = "\n".join(stored + [repr(r) for r in runs] + [caplog.text])
    assert "NEVER-LOG" not in dump
    assert "OpenAI rejected the API key." in dump  # the reason the user sees
