"""Pool depletion (#7, ADR 0008 §7): remaining titles, `low_pool` refills and exhausted presets
with backoff. TMDB is the in-memory fake from `baseline_support`; no network or model is used."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients.ratelimit import RateLimiter
from curio.db.models.catalogs import CatalogPreset, MediaItem, WatchHistory
from curio.db.models.jobs import Job
from curio.recipes import Recipe
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import jobs as jobs_repo
from curio.repositories import sources as sources_repo
from curio.services import catalogs as catalogs_service
from curio.services import jobs as jobs_service
from curio.services import simkl_sync
from curio.services import sources as sources_service
from curio.settings import Settings
from tests.integration.baseline_support import (
    FakeTitle,
    FakeTmdb,
    WordEmbedder,
    install_fake_tmdb,
    install_word_embedder,
)
from tests.integration.lb_support import (
    LB_FIXTURES,
    RSS_URL,
    login,
    save_committed_tmdb_key,
    worker_settings,
)

SessionFactory = async_sessionmaker[AsyncSession]


@pytest.fixture
def settings(migrated_database_url: str, keypair: Any) -> Settings:
    return worker_settings(migrated_database_url, keypair)


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> WordEmbedder:
    return install_word_embedder(monkeypatch, settings)


@pytest.fixture
def tmdb(respx_mock: Any) -> FakeTmdb:
    return install_fake_tmdb(respx_mock, FakeTmdb())


async def _user(
    sf: SessionFactory, make_committed_user: Callable[[str], Awaitable[Any]], keypair: Any
) -> Any:
    provisioned = await make_committed_user(f"depletion_{uuid4().hex[:8]}")
    await save_committed_tmdb_key(sf, user_id=provisioned.user.id, keypair=keypair)
    return provisioned


async def _preset(
    sf: SessionFactory,
    user_id: UUID,
    *,
    slot_id: str | None = "curio_movie_1",
    min_rating: float | None = None,
) -> UUID:
    """A blank-prompt movie preset (ready `taste_led` recipe), optionally put in a slot. It counts
    as just generated, so putting it in the slot doesn't queue a `scheduled` regenerate."""
    async with sf() as s:
        preset = await catalogs_service.create_preset(
            s,
            user_id=user_id,
            name=f"Preset {uuid4().hex[:6]}",
            media_type="movie",
            min_rating=min_rating,
        )
        await catalogs_repo.set_titles_refreshed(
            s,
            user_id=user_id,
            preset_id=preset.id,
            refreshed_at=datetime.now(UTC),
            next_refresh_at=None,
        )
        if slot_id is not None:
            await catalogs_service.assign_slot(
                s, user_id=user_id, slot_id=slot_id, preset_id=preset.id
            )
        await s.commit()
        return preset.id


async def _give_titles(
    sf: SessionFactory, user_id: UUID, preset_id: UUID, tmdb_ids: list[int], **item: Any
) -> None:
    """Saved preset titles, as a finished run leaves them."""
    async with sf() as s:
        for tmdb_id in tmdb_ids:
            if await s.get(MediaItem, ("movie", tmdb_id)) is None:
                s.add(
                    MediaItem(
                        media_type="movie",
                        tmdb_id=tmdb_id,
                        imdb_id=f"tt{tmdb_id:08d}",
                        name=f"Title {tmdb_id}",
                        **item,
                    )
                )
        await s.flush()
        await catalogs_repo.replace_preset_titles(
            s, user_id=user_id, preset_id=preset_id, items=[("movie", i) for i in tmdb_ids]
        )
        await s.commit()


async def _preset_row(sf: SessionFactory, preset_id: UUID) -> CatalogPreset:
    async with sf() as s:
        preset = await s.scalar(select(CatalogPreset).where(CatalogPreset.id == preset_id))
    assert preset is not None
    return preset


async def _active_regenerate(sf: SessionFactory, user_id: UUID, preset_id: UUID) -> Job | None:
    async with sf() as s:
        return await jobs_repo.get_active_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
        )


async def _regenerate(sf: SessionFactory, settings: Settings, user_id: UUID, preset_id: UUID):
    async with sf() as s:
        await jobs_service.enqueue_regenerate_job(s, user_id=user_id, preset_id=preset_id)
        await s.commit()
    assert await jobs_service.process_one_job(
        sf, settings=settings, rate_limiter=RateLimiter(1000), worker_id="w1"
    )


async def test_runs_that_find_too_few_new_titles_back_off_until_a_new_recipe(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb, committed_client
) -> None:
    sf = audit_session_factory
    user = await _user(sf, make_committed_user, keypair)
    user_id = user.user.id
    tmdb.add(FakeTitle(81000), *(FakeTitle(81001 + i) for i in range(16)))
    tmdb.recommendations[("movie", 81000)] = list(range(81001, 81011))
    async with sf() as s:
        s.add(MediaItem(media_type="movie", tmdb_id=81000, name="Stub"))
        await s.flush()
        s.add(WatchHistory(user_id=user_id, media_type="movie", tmdb_id=81000, rating=9.0))
        await s.commit()
    preset_id = await _preset(sf, user_id, slot_id=None)
    async with sf() as s:
        await catalogs_repo.update_preset(
            s, user_id=user_id, preset_id=preset_id, refresh_schedule="daily"
        )
        await s.commit()

    # The first run fills the preset: every title is new. The next refresh is a day later.
    await _regenerate(sf, settings, user_id, preset_id)
    preset = await _preset_row(sf, preset_id)
    assert (preset.exhausted_streak, preset.exhausted_until) == (0, None)
    assert preset.titles_refreshed_at is not None
    assert preset.next_refresh_at == preset.titles_refreshed_at + timedelta(days=1)

    # The same pool again: nothing new, so automatic refills wait a day, then two.
    before = datetime.now(UTC)
    await _regenerate(sf, settings, user_id, preset_id)
    preset = await _preset_row(sf, preset_id)
    assert preset.exhausted_streak == 1 and preset.exhausted_until is not None
    assert before + timedelta(hours=24) <= preset.exhausted_until
    assert preset.exhausted_until <= datetime.now(UTC) + timedelta(hours=24)
    await _regenerate(sf, settings, user_id, preset_id)
    preset = await _preset_row(sf, preset_id)
    assert preset.exhausted_streak == 2 and preset.exhausted_until is not None
    assert preset.exhausted_until >= before + timedelta(hours=48)
    # A daily refresh would come sooner, so the wait decides the next scheduled refresh.
    assert preset.next_refresh_at == preset.exhausted_until

    await login(committed_client, user.login_token)
    listed = (await committed_client.get("/api/presets")).json()["presets"]
    out = next(p for p in listed if p["id"] == str(preset_id))
    assert (out["remaining_count"], out["exhausted"]) == (10, True)
    assert out["exhausted_until"] is not None

    # New titles appear (new releases, a taste change): a productive run clears it.
    tmdb.recommendations[("movie", 81000)] = list(range(81001, 81017))
    await _regenerate(sf, settings, user_id, preset_id)
    preset = await _preset_row(sf, preset_id)
    assert (preset.exhausted_streak, preset.exhausted_until) == (0, None)

    # A new recipe clears it too.
    async with sf() as s:
        await catalogs_repo.set_exhaustion(
            s, user_id=user_id, preset_id=preset_id, streak=3, until=datetime.now(UTC)
        )
        await catalogs_service.set_recipe(
            s, user_id=user_id, preset_id=preset_id, recipe=Recipe(prompt_type="mood")
        )
        await s.commit()
    preset = await _preset_row(sf, preset_id)
    assert (preset.exhausted_streak, preset.exhausted_until) == (0, None)


async def test_low_pool_refills_only_slotted_presets_that_run_low_and_are_not_waiting(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    full = list(range(82000, 82030))
    good = list(range(82100, 82114))
    # 14 of its 30 saved titles still pass its minimum rating: under half, so it runs low.
    low = await _preset(sf, user_id, slot_id="curio_movie_1", min_rating=7.5)
    plenty = await _preset(sf, user_id, slot_id="curio_movie_2")
    # Empty, so low, but waiting out an exhausted backoff.
    waiting = await _preset(sf, user_id, slot_id="curio_movie_3")
    unslotted = await _preset(sf, user_id, slot_id=None)
    for preset_id in (plenty, unslotted):
        await _give_titles(sf, user_id, preset_id, full, rating=7.0)
    await _give_titles(sf, user_id, low, good, rating=8.0)
    await _give_titles(sf, user_id, low, good + full[:16])
    async with sf() as s:
        await catalogs_repo.set_exhaustion(
            s,
            user_id=user_id,
            preset_id=waiting,
            streak=1,
            until=datetime.now(UTC) + timedelta(hours=1),
        )
        queued = await jobs_service.refill_low_pools(s, user_id=user_id, ratio=0.5)
        await s.commit()

    assert [j.preset_id for j in queued] == [low]
    assert queued[0].trigger == "low_pool"
    # Once the wait is over the exhausted preset is refilled again; an active job isn't repeated.
    async with sf() as s:
        await catalogs_repo.set_exhaustion(
            s,
            user_id=user_id,
            preset_id=waiting,
            streak=1,
            until=datetime.now(UTC) - timedelta(minutes=1),
        )
        queued = await jobs_service.refill_low_pools(s, user_id=user_id, ratio=0.5)
        await s.commit()
    assert [j.preset_id for j in queued] == [waiting]


async def test_remaining_titles_skip_vetoed_and_low_rated_ones_and_a_veto_can_refill(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    preset_id = await _preset(sf, user_id, min_rating=7.0)
    await _give_titles(sf, user_id, preset_id, list(range(83000, 83026)), rating=8.0)
    await _give_titles(sf, user_id, preset_id, list(range(83000, 83030)), rating=6.0)
    async with sf() as s:
        counts = await catalogs_repo.count_remaining_titles(
            s, user_id=user_id, preset_ids=[preset_id]
        )
    assert counts == {preset_id: 26}  # 83026-83029 are below the minimum rating
    # Low under 0.82 x 30 saved titles = 24.6 remaining.

    async with sf() as s:
        await catalogs_service.upsert_veto(
            s,
            user_id=user_id,
            media_type="movie",
            tmdb_id=83000,
            kind="seen",
            low_pool_ratio=0.82,
        )
        await s.commit()
    assert await _active_regenerate(sf, user_id, preset_id) is None  # 25 left: not low yet

    async with sf() as s:
        await catalogs_service.upsert_veto(
            s,
            user_id=user_id,
            media_type="movie",
            tmdb_id=83001,
            kind="not_for_me",
            low_pool_ratio=0.82,
        )
        await s.commit()
    job = await _active_regenerate(sf, user_id, preset_id)
    assert job is not None and job.trigger == "low_pool"


async def test_an_rss_poll_refills_its_self_subscribers_presets(
    audit_session_factory,
    migrated_database_url,
    make_committed_user,
    keypair,
    respx_mock: respx.MockRouter,
    clean_lb_data,
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    preset_id = await _preset(sf, user_id)
    respx_mock.get(RSS_URL).mock(
        return_value=httpx.Response(
            200, text=(LB_FIXTURES / "diary_rss.xml").read_text(encoding="utf-8")
        )
    )
    async with sf() as s:
        source = await sources_repo.get_or_create_source(
            s,
            kind="lb_diary_rss",
            owner_user_id=None,
            external_key="alice",
            label="Letterboxd RSS (@alice)",
            url="https://letterboxd.com/alice/rss/",
        )
        await sources_service.subscribe_user_to_source(
            s, user_id=user_id, source=source, role="self"
        )
        await s.commit()

    async def refill(session: AsyncSession, uid: UUID) -> None:
        await jobs_service.refill_low_pools(session, user_id=uid, ratio=0.5)

    assert await sources_service.poll_due_rss_sources(
        sf,
        settings=Settings(_env_file=None, database_url=migrated_database_url),
        max_sources=1,
        on_history_changed=refill,
    )
    job = await _active_regenerate(sf, user_id, preset_id)
    assert job is not None and job.trigger == "low_pool"


@pytest.mark.parametrize(
    ("handler", "module", "attr"),
    [
        (jobs_service._run_simkl_sync, simkl_sync, "run_sync_job"),
        (jobs_service._run_lb_import, sources_service, "run_lb_import_job"),
    ],
)
async def test_a_sync_or_import_refills_low_presets_with_its_own_writes(
    audit_session_factory,
    make_committed_user,
    keypair,
    settings,
    monkeypatch: pytest.MonkeyPatch,
    handler,
    module,
    attr,
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    preset_id = await _preset(sf, user_id)

    async def fake_handler(session: AsyncSession, **_: Any):
        return ("done", "Done.", None)

    monkeypatch.setattr(module, attr, fake_handler)
    async with sf() as s:
        ctx = jobs_service.JobContext(
            session=s,
            session_factory=sf,
            settings=settings,
            rate_limiter=RateLimiter(1000),
            job=Job(user_id=user_id, job_kind="simkl_sync"),
            run=None,  # type: ignore[arg-type]
            emit_step=None,  # type: ignore[arg-type]
        )
        assert await handler(ctx) == ("done", "Done.", None)
        # The refill is left on the handler's session, so it commits with `finish_job`.
        await s.commit()
    job = await _active_regenerate(sf, user_id, preset_id)
    assert job is not None and job.trigger == "low_pool"
