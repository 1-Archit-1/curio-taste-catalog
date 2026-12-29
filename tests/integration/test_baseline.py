"""Integration tests for the baseline pipeline (#7): recipe-driven pool, hard constraints, scoring
and the saved preset titles. TMDB is the in-memory fake from `baseline_support`, and embeddings
come from `WordEmbedder`, so no network or model is used."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients.providers import KeyType
from curio.clients.ratelimit import RateLimiter
from curio.crypto import KeyEncryptor
from curio.db.models.catalogs import MediaItem, PresetTitle, Veto, WatchHistory
from curio.db.models.sources import Source, SourceItem, UserSource
from curio.recipes import HardConstraints, Recipe, SeedTitle, SoftPreferences, TitleRef, TmdbEntity
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import jobs as jobs_repo
from curio.repositories import keys as keys_repo
from curio.services import catalogs as catalogs_service
from curio.services import jobs as jobs_service
from curio.settings import Settings
from tests.integration.baseline_support import (
    FakeTitle,
    FakeTmdb,
    WordEmbedder,
    install_fake_tmdb,
    install_word_embedder,
)

SessionFactory = async_sessionmaker[AsyncSession]
CHRISTMAS = (207317, "christmas")
SLASHER = (12339, "slasher")
HORROR = 27
COMEDY = 35


@pytest.fixture
def settings(migrated_database_url: str, keypair: Any) -> Settings:
    return Settings(
        _env_file=None,
        database_url=migrated_database_url,
        key_public_key=keypair.public_key,
        key_private_key=keypair.private_key,
    )


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> WordEmbedder:
    return install_word_embedder(monkeypatch, settings)


@pytest.fixture
def tmdb(respx_mock: Any) -> FakeTmdb:
    return install_fake_tmdb(respx_mock, FakeTmdb())


async def _user(
    sf: SessionFactory, make_committed_user: Callable[[str], Awaitable[Any]], keypair: Any
) -> UUID:
    """A committed user with only a TMDB key: no LLM key at all."""
    provisioned = await make_committed_user(f"baseline_{uuid4().hex[:8]}")
    async with sf() as s:
        await keys_repo.upsert_api_key(
            s,
            user_id=provisioned.user.id,
            key_type=KeyType.TMDB.value,
            encrypted_key=KeyEncryptor(keypair.public_key).encrypt("tmdb-secret-key-1234"),
            last4="1234",
        )
        await s.commit()
    return provisioned.user.id


async def _preset(
    sf: SessionFactory,
    user_id: UUID,
    *,
    media_type: str = "movie",
    recipe: Recipe | None = None,
    min_rating: float | None = None,
    pick_list_source_id: UUID | None = None,
) -> UUID:
    async with sf() as s:
        preset = await catalogs_service.create_preset(
            s,
            user_id=user_id,
            name=f"Preset {uuid4().hex[:6]}",
            media_type=media_type,
            min_rating=min_rating,
            pick_list_source_id=pick_list_source_id,
        )
        if recipe is not None:
            await catalogs_repo.update_preset(
                s, user_id=user_id, preset_id=preset.id, recipe=recipe.model_dump(mode="json")
            )
        await s.commit()
        return preset.id


async def _history(
    sf: SessionFactory,
    user_id: UUID,
    rows: list[tuple[str, int, float | None, str]],
) -> None:
    """Watch history as bare stubs, the way Simkl and Letterboxd write it."""
    async with sf() as s:
        for media_type, tmdb_id, _, _ in rows:
            if await s.get(MediaItem, (media_type, tmdb_id)) is None:
                s.add(MediaItem(media_type=media_type, tmdb_id=tmdb_id, name=f"Stub {tmdb_id}"))
        await s.flush()
        for media_type, tmdb_id, rating, status in rows:
            s.add(
                WatchHistory(
                    user_id=user_id,
                    media_type=media_type,
                    tmdb_id=tmdb_id,
                    rating=rating,
                    status=status,
                )
            )
        await s.commit()


async def _regenerate(sf: SessionFactory, settings: Settings, user_id: UUID, preset_id: UUID):
    async with sf() as s:
        job = await jobs_service.enqueue_regenerate_job(s, user_id=user_id, preset_id=preset_id)
        await s.commit()
    assert await jobs_service.process_one_job(
        sf, settings=settings, rate_limiter=RateLimiter(1000), worker_id="w1"
    )
    async with sf() as s:
        return await jobs_repo.get_run_for_job(s, user_id=user_id, job_id=job.id)


async def _titles(sf: SessionFactory, preset_id: UUID) -> list[PresetTitle]:
    async with sf() as s:
        return list(
            await s.scalars(
                select(PresetTitle)
                .where(PresetTitle.preset_id == preset_id)
                .order_by(PresetTitle.rank)
            )
        )


async def test_fills_movie_and_series_presets_from_taste_with_only_a_tmdb_key(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    tmdb.add(
        FakeTitle(71001),
        FakeTitle(71010, rating=8.0),
        FakeTitle(71003, rating=9.0),  # vetoed as Seen: excluded, not anti-taste
        FakeTitle(71011, rating=7.8),
        FakeTitle(71012, rating=6.0),  # below the preset's minimum rating
        FakeTitle(71013, imdb=False),  # can't be served
        FakeTitle(72001, media_type="series"),
        FakeTitle(72010, media_type="series", rating=8.7),
    )
    tmdb.recommendations[("movie", 71001)] = [71010, 71003, 71011, 71012, 71013]
    tmdb.recommendations[("series", 72001)] = [72010]
    await _history(
        sf, user_id, [("movie", 71001, 9.0, "watched"), ("series", 72001, 9.0, "watched")]
    )
    async with sf() as s:
        s.add(MediaItem(media_type="movie", tmdb_id=71003, name="Vetoed"))
        await s.flush()
        s.add(Veto(user_id=user_id, media_type="movie", tmdb_id=71003, kind="seen"))
        await s.commit()
    movie_preset = await _preset(sf, user_id, min_rating=7.0)
    series_preset = await _preset(sf, user_id, media_type="series")

    movie_run = await _regenerate(sf, settings, user_id, movie_preset)
    series_run = await _regenerate(sf, settings, user_id, series_preset)

    movie_titles = await _titles(sf, movie_preset)
    assert {t.tmdb_id for t in movie_titles} == {71010, 71011}
    assert all(t.pool_sources == ["taste_recs"] for t in movie_titles)
    assert [t.tmdb_id for t in await _titles(sf, series_preset)] == [72010]
    # Excluded titles are skipped before hydration.
    assert ("movie", 71003) not in tmdb.detail_calls
    for run in (movie_run, series_run):
        assert run is not None
        assert (run.pipeline, run.trigger, run.status) == ("baseline", "manual", "succeeded")
    # The history stub was hydrated and embedded, so taste could use it.
    async with sf() as s:
        favourite = await s.get(MediaItem, ("movie", 71001))
        assert favourite is not None
        assert favourite.hydrated_at is not None and favourite.embedding is not None


async def test_hard_constraints_apply_to_every_source_and_contrasting_prompts_differ(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    christmas = [FakeTitle(73000 + i, genres=(COMEDY,), keywords=[CHRISTMAS]) for i in range(30)]
    horror = [FakeTitle(73100 + i, genres=(HORROR,), keywords=[SLASHER]) for i in range(30)]
    drama = [FakeTitle(73200 + i) for i in range(30)]
    tmdb.add(FakeTitle(73500), FakeTitle(73501, genres=(HORROR,)), *christmas, *horror, *drama)
    # The favourites' recommendations mix every kind: hard constraints must still hold.
    tmdb.recommendations[("movie", 73500)] = [t.tmdb_id for t in [*drama[:10], *christmas[:5]]]
    tmdb.recommendations[("movie", 73501)] = [t.tmdb_id for t in [*horror[:5], *drama[10:20]]]
    await _history(
        sf, user_id, [("movie", 73500, 9.0, "watched"), ("movie", 73501, 8.0, "watched")]
    )
    christmas_preset = await _preset(
        sf,
        user_id,
        recipe=Recipe(
            prompt_type="topic",
            hard=HardConstraints(required_keywords=[TmdbEntity(id=CHRISTMAS[0], name="christmas")]),
            soft=SoftPreferences(mood_text="christmas"),
        ),
    )
    horror_preset = await _preset(
        sf,
        user_id,
        recipe=Recipe(
            prompt_type="topic",
            hard=HardConstraints(required_genres=[TmdbEntity(id=HORROR, name="Horror")]),
        ),
    )

    await _regenerate(sf, settings, user_id, christmas_preset)
    await _regenerate(sf, settings, user_id, horror_preset)

    christmas_titles = await _titles(sf, christmas_preset)
    horror_titles = await _titles(sf, horror_preset)
    assert {t.tmdb_id for t in christmas_titles} == {t.tmdb_id for t in christmas}
    assert {t.tmdb_id for t in horror_titles} == {t.tmdb_id for t in horror}
    overlap = {t.tmdb_id for t in christmas_titles} & {t.tmdb_id for t in horror_titles}
    assert len(overlap) / len(christmas_titles) < 0.1
    # Titles found by both discover and the favourites' recommendations record both.
    sources = {t.tmdb_id: t.pool_sources for t in christmas_titles}
    assert all(sources[t.tmdb_id] == ["recipe", "taste_recs"] for t in christmas[:5])
    assert all(sources[t.tmdb_id] == ["recipe"] for t in christmas[5:])
    assert any(p.get("with_keywords") == str(CHRISTMAS[0]) for p in tmdb.discover_params)
    assert embedder.queries == ["christmas"]


async def test_seeds_lead_a_like_title_prompt_and_franchise_caps_spare_the_seeds_collection(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    seed = FakeTitle(74001, genres=(HORROR,), collection_id=900)
    sequels = [FakeTitle(74010 + i, genres=(HORROR,), collection_id=900) for i in range(4)]
    other_franchise = [FakeTitle(74020 + i, genres=(HORROR,), collection_id=901) for i in range(4)]
    one_director = [FakeTitle(74030 + i, genres=(HORROR,), directors=["Ann Lee"]) for i in range(5)]
    tmdb.add(seed, *sequels, *other_franchise, *one_director)
    tmdb.recommendations[("movie", 74001)] = [t.tmdb_id for t in [*sequels, *other_franchise]]
    tmdb.similar[("movie", 74001)] = [74001, *(t.tmdb_id for t in one_director)]
    preset_id = await _preset(
        sf,
        user_id,
        recipe=Recipe(
            prompt_type="like_title",
            seeds=[
                SeedTitle(
                    query="Seed",
                    match=TitleRef(media_type="movie", tmdb_id=74001, name="Seed"),
                )
            ],
        ),
    )

    await _regenerate(sf, settings, user_id, preset_id)

    picked = {t.tmdb_id for t in await _titles(sf, preset_id)}
    assert 74001 not in picked  # the seed is a reference point, not a recommendation
    assert {t.tmdb_id for t in sequels} <= picked  # the seed's own franchise has no cap
    assert len(picked & {t.tmdb_id for t in other_franchise}) == 2
    assert len(picked & {t.tmdb_id for t in one_director}) == 3
    assert ("movie", 74001) in tmdb.detail_calls  # hydrated so its embedding can be compared


async def test_pick_list_and_inspiration_titles_join_the_pool_with_their_sources(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    tmdb.add(*(FakeTitle(75000 + i) for i in range(10)))
    async with sf() as s:
        for i in range(10):
            s.add(MediaItem(media_type="movie", tmdb_id=75000 + i, name=f"Stub {75000 + i}"))
        pick_list = Source(
            kind="lb_list_csv", owner_user_id=user_id, external_key=f"list-{uuid4()}", label="L"
        )
        friend = Source(kind="lb_diary_rss", external_key=f"friend-{uuid4()}", label="Friend")
        s.add_all([pick_list, friend])
        await s.flush()
        s.add_all(
            [
                UserSource(user_id=user_id, source_id=pick_list.id, role="pick_list"),
                UserSource(user_id=user_id, source_id=friend.id, role="taste"),
                *(
                    SourceItem(
                        source_id=pick_list.id,
                        media_type="movie",
                        tmdb_id=75000 + i,
                        item_kind="list",
                    )
                    for i in range(3)
                ),
                # The friend loved 75005 and 75006 and only liked 75007 (below 8/10).
                *(
                    SourceItem(
                        source_id=friend.id,
                        media_type="movie",
                        tmdb_id=75000 + i,
                        item_kind="rating",
                        rating=rating,
                    )
                    for i, rating in ((5, 9.0), (6, 8.0), (7, 6.0))
                ),
            ]
        )
        await s.commit()
    preset_id = await _preset(sf, user_id, pick_list_source_id=pick_list.id)

    await _regenerate(sf, settings, user_id, preset_id)

    sources = {t.tmdb_id: t.pool_sources for t in await _titles(sf, preset_id)}
    assert sources == {
        75000: ["pick_list"],
        75001: ["pick_list"],
        75002: ["pick_list"],
        75005: ["inspiration"],
        75006: ["inspiration"],
    }


async def test_runs_while_the_llm_key_is_paused(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    async with sf() as s:
        await keys_repo.upsert_api_key(
            s,
            user_id=user_id,
            key_type=KeyType.GEMINI.value,
            encrypted_key=KeyEncryptor(keypair.public_key).encrypt("AIza-gemini-0000"),
            last4="0000",
        )
        await keys_repo.set_key_paused(
            s, user_id=user_id, key_type=KeyType.GEMINI.value, reason="rejected"
        )
        await s.commit()
    tmdb.add(FakeTitle(76001), FakeTitle(76002))
    tmdb.recommendations[("movie", 76001)] = [76002]
    await _history(sf, user_id, [("movie", 76001, 9.0, "watched")])
    preset_id = await _preset(sf, user_id)

    run = await _regenerate(sf, settings, user_id, preset_id)

    assert run is not None and run.status == "succeeded"
    assert [t.tmdb_id for t in await _titles(sf, preset_id)] == [76002]


async def test_nothing_to_build_from_saves_an_empty_row_and_says_why(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    preset_id = await _preset(sf, user_id)

    run = await _regenerate(sf, settings, user_id, preset_id)

    assert run is not None and run.status == "succeeded"
    assert await _titles(sf, preset_id) == []
    async with sf() as s:
        events = await jobs_repo.list_run_events_for_job(s, user_id=user_id, job_id=run.job_id)
    assert any("Nothing to build this preset from" in e.message for e in events)


async def test_a_preset_without_a_recipe_cant_regenerate(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    preset_id = await _preset(sf, user_id)
    async with sf() as s:
        job = await jobs_service.enqueue_regenerate_job(s, user_id=user_id, preset_id=preset_id)
        await catalogs_repo.update_preset(s, user_id=user_id, preset_id=preset_id, recipe=None)
        await s.commit()
    async with sf() as s:
        with pytest.raises(jobs_service.RecipeNotReadyError, match="hasn't read this prompt"):
            await jobs_service.enqueue_regenerate_job(s, user_id=user_id, preset_id=preset_id)

    # A job queued before the recipe went away fails at once, without retrying.
    assert await jobs_service.process_one_job(
        sf, settings=settings, rate_limiter=RateLimiter(1000), worker_id="w1"
    )
    async with sf() as s:
        stored = await jobs_repo.get_job(s, user_id=user_id, job_id=job.id)
    assert stored is not None
    assert (stored.status, stored.attempts) == ("failed", 1)
    assert "hasn't read this prompt" in (stored.last_error or "")


async def test_hand_edits_and_cleared_prompts_queue_a_preset_edit_regenerate(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    preset_id = await _preset(sf, user_id)
    async with sf() as s:
        assert (
            await jobs_repo.get_active_preset_job(
                s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
            )
            is None
        )
        await catalogs_service.set_recipe(
            s, user_id=user_id, preset_id=preset_id, recipe=Recipe(prompt_type="mood")
        )
        await s.commit()
    async with sf() as s:
        job = await jobs_repo.get_active_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
        )
        assert job is not None and job.trigger == "preset_edit"
        # A second edit while that one is queued shares it.
        await catalogs_service.set_recipe(
            s, user_id=user_id, preset_id=preset_id, recipe=Recipe(prompt_type="topic")
        )
        await s.commit()
        again = await jobs_repo.get_active_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
        )
        assert again is not None and again.id == job.id


async def test_a_recipe_change_during_a_run_retries_with_the_new_recipe(
    audit_session_factory, make_committed_user, keypair, settings, embedder, tmdb
) -> None:
    sf = audit_session_factory
    user_id = await _user(sf, make_committed_user, keypair)
    horror = [FakeTitle(77000 + i, genres=(HORROR,)) for i in range(5)]
    comedy = [FakeTitle(77100 + i, genres=(COMEDY,)) for i in range(5)]
    tmdb.add(*horror, *comedy)

    def only(genre_id: int, name: str) -> Recipe:
        return Recipe(
            prompt_type="topic",
            hard=HardConstraints(required_genres=[TmdbEntity(id=genre_id, name=name)]),
        )

    preset_id = await _preset(sf, user_id, recipe=only(HORROR, "Horror"))
    # While the first run embeds its horror pool, the user hand-edits the recipe to comedy.
    original = embedder.embed_documents
    edited = False

    async def edit_mid_run(texts):
        nonlocal edited
        if not edited:
            edited = True
            async with sf() as s:
                await catalogs_service.set_recipe(
                    s, user_id=user_id, preset_id=preset_id, recipe=only(COMEDY, "Comedy")
                )
                await s.commit()
        return await original(texts)

    embedder.embed_documents = edit_mid_run  # type: ignore[method-assign]

    first = await _regenerate(sf, settings, user_id, preset_id)

    assert first is not None and first.status == "failed"
    assert "recipe changed while its titles were being picked" in (first.error or "")
    assert await _titles(sf, preset_id) == []  # the horror picks were not saved
    async with sf() as s:
        job = await jobs_repo.get_job(s, user_id=user_id, job_id=first.job_id)
        assert job is not None and job.status == "queued"  # retrying, not failed
        # The hand edit's own regenerate was skipped: this job already covers it.
        active = await jobs_repo.get_active_preset_job(
            s, user_id=user_id, preset_id=preset_id, job_kind="regenerate"
        )
        assert active is not None and active.id == job.id
        job.run_at = job.created_at
        await s.commit()

    assert await jobs_service.process_one_job(
        sf, settings=settings, rate_limiter=RateLimiter(1000), worker_id="w1"
    )
    assert {t.tmdb_id for t in await _titles(sf, preset_id)} == {t.tmdb_id for t in comedy}
