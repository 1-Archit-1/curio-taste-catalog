"""The baseline pipeline (#7, ADR 0008 §6): a preset's recipe in, up to 50 preset titles out.

No chat LLM is called, so it needs only the user's TMDB key; embeddings are local (ADR 0011).

1. **Pool.** Titles are gathered from the pool sources (ADR 0008 §3) in the recipe's pool shares
   (`recipes.pool_shares`): recipe queries (the seeds' recommendations and similar titles, and
   TMDB discover with the hard constraints), recommendations for the user's top favourites, the
   preset's linked Pick list, and titles the user's Inspiration sources rated highly. A source with
   nothing to offer gives its share to the others in proportion. Every title must pass the
   recipe's hard constraints and the preset's minimum rating, whichever source found it, and
   excluded titles (watched, dropped, vetoed) are skipped before they are hydrated.
2. **Hydrate and embed.** Pool titles, the user's favourites and disliked titles (often bare
   stubs from Simkl or Letterboxd) and the seeds are hydrated and embedded. That is shared cache
   work, so it runs on short-lived sessions that commit as they go and survives a failure.
3. **Score and pick** with the shared scorer (`services/scoring.py`), then save the picks on the
   job session, uncommitted, so they commit with `finish_job` (#32). A run that adds fewer than
   `EXHAUSTED_MIN_NEW_TITLES` titles that weren't in the preset before marks it exhausted, and
   automatic refills back off (`exhaustion_after_run`, ADR 0008 §7).

If too few titles pass, the preset gets fewer titles rather than off-prompt filler.
"""

import contextlib
import copy
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio import schedules
from curio.clients.ratelimit import RateLimiter
from curio.clients.tmdb import MediaType, TmdbClient, TmdbRef
from curio.db.models.catalogs import CatalogPreset, MediaItem
from curio.db.models.jobs import Job
from curio.recipes import (
    HardConstraints,
    PoolSource,
    Recipe,
    passes_hard_constraints,
    pool_shares,
    score_weights,
)
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import media as media_repo
from curio.repositories import sources as sources_repo
from curio.repositories.catalogs import HistoryTitle
from curio.services import keys as keys_service
from curio.services import media as media_service
from curio.services import scoring
from curio.settings import Settings

MediaKey = tuple[str, int]
EmitStep = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]
StepEvent = tuple[str, str, dict[str, Any] | None]

TITLE_LIMIT = 50
NO_RECIPE_MESSAGE = "Curio hasn't read this prompt yet. Use Read prompt, then try again."
# Pick list and Inspiration titles are walked in pages of this size, like TMDB lists.
LIST_PAGE_SIZE = 20

_SOURCE_LABELS: dict[PoolSource, str] = {
    "recipe": "the prompt's searches",
    "taste_recs": "your favourites' recommendations",
    "pick_list": "the Pick list",
    "inspiration": "your Inspiration sources",
}


class BaselineError(Exception):
    """A baseline failure that retrying can't fix. The message is shown to the user."""


class RecipeChangedError(Exception):
    """The recipe changed while the titles were being picked. The job retries with the new one,
    so the newest recipe wins (the same rule as `recipe_compile.PromptChangedError`)."""


def discover_filters(hard: HardConstraints, media_type: MediaType) -> dict[str, object]:
    """TMDB discover parameters for a recipe's hard constraints. Empty when there are none.

    Required genres are ANDed (`,`) and required keywords ORed (`|`), matching
    `passes_hard_constraints`. TMDB has no popularity ceiling filter, so a recipe with one sorts
    by rating among titles with enough votes instead of by popularity, which puts lesser-known
    titles on the first pages; the ceiling itself is checked after hydration.
    """
    filters: dict[str, object] = {}
    if hard.required_genres:
        filters["with_genres"] = ",".join(str(g.id) for g in hard.required_genres)
    if hard.excluded_genres:
        filters["without_genres"] = ",".join(str(g.id) for g in hard.excluded_genres)
    if hard.required_keywords:
        filters["with_keywords"] = "|".join(str(k.id) for k in hard.required_keywords)
    if hard.excluded_keywords:
        filters["without_keywords"] = ",".join(str(k.id) for k in hard.excluded_keywords)
    date_field = "primary_release_date" if media_type == "movie" else "first_air_date"
    if hard.year_from is not None:
        filters[f"{date_field}.gte"] = f"{hard.year_from}-01-01"
    if hard.year_to is not None:
        filters[f"{date_field}.lte"] = f"{hard.year_to}-12-31"
    if hard.original_language is not None:
        filters["with_original_language"] = hard.original_language
    if hard.runtime_min is not None:
        filters["with_runtime.gte"] = hard.runtime_min
    if hard.runtime_max is not None:
        filters["with_runtime.lte"] = hard.runtime_max
    if hard.min_vote_count is not None:
        filters["vote_count.gte"] = hard.min_vote_count
    if hard.max_popularity is not None:
        filters["sort_by"] = "vote_average.desc"
        filters.setdefault("vote_count.gte", 20)
    if filters:
        filters.setdefault("sort_by", "popularity.desc")
    return filters


def source_quotas(
    shares: dict[PoolSource, float], available: set[PoolSource], target: int
) -> dict[PoolSource, int]:
    """How many titles each available source should supply. Shares of sources with nothing to
    offer go to the others in proportion. Empty when no source is available."""
    usable = {s: share for s, share in shares.items() if s in available and share > 0}
    total = sum(usable.values())
    if total <= 0:
        return {}
    return {s: math.ceil(target * share / total) for s, share in usable.items()}


def disliked_weight(title: HistoryTitle) -> float:
    """How strongly a disliked title counts: a "Not for me" veto or dropped series fully, a low
    rating more the lower it is (5/10 counts half, 0/10 fully)."""
    if title.reason != "low_rating" or title.rating is None:
        return 1.0
    return 0.5 + 0.5 * max(0.0, min(5.0, 5.0 - title.rating)) / 5.0


def _passes(recipe: Recipe, min_rating: float | None) -> Callable[[MediaItem], bool]:
    def accept(item: MediaItem) -> bool:
        if min_rating is not None and (item.rating is None or item.rating < min_rating):
            return False
        return passes_hard_constraints(recipe.hard, item)

    return accept


def _list_pages(
    media_type: MediaType, tmdb_ids: Sequence[int]
) -> Callable[[int], Awaitable[list[TmdbRef]]]:
    """A stored list (Pick list, Inspiration titles) as 1-based pages of refs."""

    async def fetch_page(page: int) -> list[TmdbRef]:
        start = (page - 1) * LIST_PAGE_SIZE
        return [TmdbRef(media_type, i) for i in tmdb_ids[start : start + LIST_PAGE_SIZE]]

    return fetch_page


@contextlib.asynccontextmanager
async def _cache_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A short-lived session for shared `media_items` work. It commits on the way out, also when
    the work fails, so titles already hydrated or embedded are kept."""
    async with session_factory() as cache:
        try:
            yield cache
        finally:
            await cache.commit()


async def run_baseline_pipeline(
    session: AsyncSession,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    rate_limiter: RateLimiter,
    job: Job,
    emit_step: EmitStep,
) -> StepEvent:
    """The `regenerate` job handler. Writes the preset titles on `session`, uncommitted."""
    if job.preset_id is None:
        raise BaselineError("This job has no preset.")
    preset = await catalogs_repo.get_preset(session, user_id=job.user_id, preset_id=job.preset_id)
    if preset is None:
        raise BaselineError("The preset no longer exists.")
    if preset.recipe is None:
        raise BaselineError(NO_RECIPE_MESSAGE)
    # Kept to check, before saving, that the recipe is still the one these titles were picked for.
    started_recipe = copy.deepcopy(preset.recipe)
    recipe = Recipe.model_validate(preset.recipe)
    media_type = cast(MediaType, preset.media_type)

    favourites = await catalogs_repo.list_favourites(
        session,
        user_id=job.user_id,
        media_type=media_type,
        limit=settings.baseline_favourites_limit,
    )
    disliked = await catalogs_repo.list_disliked(
        session,
        user_id=job.user_id,
        media_type=media_type,
        limit=settings.baseline_disliked_limit,
    )
    excluded = await _excluded_keys(session, job.user_id)
    seed_keys = [
        (s.match.media_type, s.match.tmdb_id)
        for s in recipe.seeds
        if s.match.media_type == media_type
    ]
    pick_list_ids: list[int] = []
    if preset.pick_list_source_id is not None:
        pick_list_ids = await sources_repo.list_source_titles_newest_first(
            session,
            source_id=preset.pick_list_source_id,
            media_type=media_type,
            limit=settings.tmdb_max_pages * LIST_PAGE_SIZE * 5,
        )
    inspiration_ids = await sources_repo.list_role_rated_titles(
        session,
        user_id=job.user_id,
        role="taste",
        media_type=media_type,
        min_rating=settings.baseline_inspiration_min_rating,
        limit=settings.tmdb_max_pages * LIST_PAGE_SIZE * 5,
    )
    pick_list_ids = [i for i in pick_list_ids if (media_type, i) not in excluded]
    inspiration_ids = [i for i in inspiration_ids if (media_type, i) not in excluded]
    taste_seed_ids = [f.tmdb_id for f in favourites[: settings.baseline_taste_rec_seeds]]
    filters = discover_filters(recipe.hard, media_type)

    available: set[PoolSource] = set()
    if seed_keys or filters:
        available.add("recipe")
    if taste_seed_ids:
        available.add("taste_recs")
    if pick_list_ids:
        available.add("pick_list")
    if inspiration_ids:
        available.add("inspiration")
    quotas = source_quotas(pool_shares(recipe), available, settings.baseline_pool_target)
    if not quotas:
        await _save_titles(
            session, job=job, started_recipe=started_recipe, picked=[], pool={}, settings=settings
        )
        return (
            "saved",
            "Nothing to build this preset from yet: add a source with your watch history, or a "
            "prompt that names titles, genres or keywords. 0 preset titles saved.",
            {"saved_count": 0, "pool_size": 0, "pool_by_source": {}},
        )

    tmdb_key = await keys_service.get_tmdb_key(
        session,
        audit_session_factory=session_factory,
        user_id=job.user_id,
        job_id=str(job.id),
        reason="baseline pipeline",
        private_key=settings.key_private_key,
    )
    accept = _passes(recipe, preset.min_rating)
    # Seeds are reference points, not recommendations.
    skip = excluded | set(seed_keys)
    pool: dict[MediaKey, set[PoolSource]] = {}
    async with TmdbClient(tmdb_key, rate_limiter, base_url=settings.tmdb_api_base_url) as client:
        for source, quota in quotas.items():
            await emit_step(
                "pool",
                f"Gathering up to {quota} titles from {_SOURCE_LABELS[source]}",
                {"source": source, "quota": quota},
            )
            async with _cache_session(session_factory) as cache:
                items = await _gather(
                    cache,
                    client,
                    source,
                    quota=quota,
                    media_type=media_type,
                    recipe=recipe,
                    filters=filters,
                    seed_keys=seed_keys,
                    taste_seed_ids=taste_seed_ids,
                    pick_list_ids=pick_list_ids,
                    inspiration_ids=inspiration_ids,
                    skip=skip,
                    accept=accept,
                    settings=settings,
                )
            for key in items:
                pool.setdefault(key, set()).add(source)

        history_keys = [(media_type, t.tmdb_id) for t in [*favourites, *disliked]]
        await emit_step(
            "embed",
            f"Preparing {len(pool)} pool titles and {len(history_keys)} titles from your history",
            {"pool_size": len(pool), "history_count": len(history_keys)},
        )
        async with _cache_session(session_factory) as cache:
            await media_service.hydrate_titles(
                cache,
                client,
                [TmdbRef(k[0], k[1]) for k in [*history_keys, *seed_keys]],  # type: ignore[arg-type]
                settings=settings,
            )

    all_keys = list(dict.fromkeys([*pool, *history_keys, *seed_keys]))
    embedder = media_service.get_embedder(settings)
    async with _cache_session(session_factory) as cache:
        await media_service.embed_missing(cache, embedder, all_keys)
    mood = None
    if recipe.soft.mood_text:
        mood = (await embedder.embed_queries([recipe.soft.mood_text]))[0]

    await emit_step("score", f"Scoring {len(pool)} titles", {"pool_size": len(pool)})
    rows = await media_repo.get_items(session, all_keys)
    # Exclusions may have changed while the pool was gathered.
    excluded = await _excluded_keys(session, job.user_id)
    picked = _score_and_pick(
        recipe,
        pool=[rows[k] for k in pool if k in rows and k not in excluded],
        favourites=favourites,
        disliked=disliked,
        seeds=[rows[k] for k in seed_keys if k in rows],
        rows=rows,
        media_type=media_type,
        mood=mood,
        settings=settings,
    )
    new_count = await _save_titles(
        session,
        job=job,
        started_recipe=started_recipe,
        picked=picked,
        pool=pool,
        settings=settings,
    )
    return _summary(preset, picked=picked, pool=pool, new_count=new_count, settings=settings)


async def _save_titles(
    session: AsyncSession,
    *,
    job: Job,
    started_recipe: dict[str, Any],
    picked: list[MediaKey],
    pool: dict[MediaKey, set[PoolSource]],
    settings: Settings,
) -> int:
    """Replace the preset titles, if the recipe is still the one they were picked for, and
    update whether the preset is exhausted. Returns how many picks weren't in the preset before.

    The row lock makes a concurrent recipe change (compile, hand edit, prompt edit) wait, so the
    check and the write see the same recipe. If it changed, the job retries with the new one.
    """
    assert job.preset_id is not None
    current = await catalogs_repo.lock_preset(session, user_id=job.user_id, preset_id=job.preset_id)
    if current is None:
        raise BaselineError("The preset no longer exists.")
    if current.recipe != started_recipe:
        raise RecipeChangedError(
            "The preset's recipe changed while its titles were being picked. Picking again."
        )
    previous = await catalogs_repo.list_preset_title_keys(
        session, user_id=job.user_id, preset_id=job.preset_id
    )
    new_count = sum(1 for key in picked if key not in previous)
    now = datetime.now(UTC)
    streak, until = exhaustion_after_run(
        current.exhausted_streak, new_count, now=now, settings=settings
    )
    await catalogs_repo.set_exhaustion(
        session, user_id=job.user_id, preset_id=job.preset_id, streak=streak, until=until
    )
    # Any saved run restarts the schedule; an exhausted preset's wait can push it further out.
    await catalogs_repo.set_titles_refreshed(
        session,
        user_id=job.user_id,
        preset_id=job.preset_id,
        refreshed_at=now,
        next_refresh_at=schedules.next_refresh_at(
            cast(schedules.RefreshSchedule, current.refresh_schedule),
            refreshed_at=now,
            exhausted_until=until,
        ),
    )
    await catalogs_repo.replace_preset_titles(
        session,
        user_id=job.user_id,
        preset_id=job.preset_id,
        items=picked,
        pool_sources={k: sorted(pool[k]) for k in picked},
    )
    return new_count


def exhaustion_after_run(
    streak: int, new_count: int, *, now: datetime, settings: Settings
) -> tuple[int, datetime | None]:
    """The preset's exhausted streak and `exhausted_until` after a run that added `new_count`
    titles that weren't in the preset before. A productive run clears both. Otherwise automatic
    refills wait `exhausted_backoff_hours`, doubled for each earlier such run in a row, up to
    `exhausted_backoff_max_hours`. Manual runs count too, so they never wait."""
    if new_count >= settings.exhausted_min_new_titles:
        return 0, None
    streak += 1
    hours = min(
        settings.exhausted_backoff_hours * 2 ** min(streak - 1, 30),
        settings.exhausted_backoff_max_hours,
    )
    return streak, now + timedelta(hours=hours)


async def _excluded_keys(session: AsyncSession, user_id: Any) -> set[MediaKey]:
    rows = await catalogs_repo.list_excluded_titles(session, user_id=user_id)
    return {(row.media_type, row.tmdb_id) for row in rows}


async def _gather(
    cache: AsyncSession,
    client: TmdbClient,
    source: PoolSource,
    *,
    quota: int,
    media_type: MediaType,
    recipe: Recipe,
    filters: dict[str, object],
    seed_keys: list[MediaKey],
    taste_seed_ids: list[int],
    pick_list_ids: list[int],
    inspiration_ids: list[int],
    skip: set[MediaKey],
    accept: Callable[[MediaItem], bool],
    settings: Settings,
) -> list[MediaKey]:
    """Up to `quota` titles from one pool source that pass `accept` and aren't in `skip`."""
    queries: list[Callable[[int], Awaitable[list[TmdbRef]]]] = []
    if source == "recipe":
        for _, tmdb_id in seed_keys:
            queries.append(lambda page, i=tmdb_id: client.recommendations(media_type, i, page=page))
            queries.append(lambda page, i=tmdb_id: client.similar(media_type, i, page=page))
        if filters:
            queries.append(lambda page: client.discover(media_type, page=page, **filters))
    elif source == "taste_recs":
        for tmdb_id in taste_seed_ids:
            queries.append(lambda page, i=tmdb_id: client.recommendations(media_type, i, page=page))
    elif source == "pick_list":
        queries.append(_list_pages(media_type, pick_list_ids))
    else:
        queries.append(_list_pages(media_type, inspiration_ids))
    per_query = math.ceil(quota / len(queries))
    found: list[MediaKey] = []
    for fetch_page in queries:
        items = await media_service.collect_unexcluded_titles(
            cache,
            client,
            fetch_page,
            limit=per_query,
            excluded_keys=skip,
            settings=settings,
            accept=accept,
        )
        found.extend((i.media_type, i.tmdb_id) for i in items)
    return list(dict.fromkeys(found))


def _score_and_pick(
    recipe: Recipe,
    *,
    pool: list[MediaItem],
    favourites: list[HistoryTitle],
    disliked: list[HistoryTitle],
    seeds: list[MediaItem],
    rows: dict[MediaKey, MediaItem],
    media_type: MediaType,
    mood: Sequence[float] | None,
    settings: Settings,
) -> list[MediaKey]:
    """Score the pool against the recipe and the user's taste, then pick the row."""
    config = scoring.ScoringConfig.from_settings(settings)
    now = datetime.now(UTC)
    pool_titles = [
        scoring.PoolTitle(
            key=(item.media_type, item.tmdb_id),
            embedding=item.embedding,
            rating=item.rating,
            vote_count=item.vote_count,
            popularity=item.popularity,
            genre_ids=item.genre_ids or (),
            keyword_ids=item.keyword_ids or (),
            people=[*(item.cast_names or ()), *(item.directors or ())],
            directors=item.directors or (),
            collection_id=item.collection_id,
        )
        for item in pool
        if item.embedding is not None
    ]
    embeddings = {
        tmdb_id: row.embedding
        for (row_type, tmdb_id), row in rows.items()
        if row_type == media_type and row.embedding is not None
    }
    liked = [
        scoring.TasteTitle(
            embeddings[f.tmdb_id],
            scoring.favourite_weight(f.rating, f.watched_at, now=now, config=config),
        )
        for f in favourites
        if f.tmdb_id in embeddings
    ]
    anti = [
        scoring.TasteTitle(embeddings[d.tmdb_id], disliked_weight(d))
        for d in disliked
        if d.tmdb_id in embeddings
    ]
    people = frozenset(p.name.casefold() for p in recipe.soft.people)
    query = scoring.PromptQuery(
        mood=mood,
        seeds=[s.embedding for s in seeds if s.embedding is not None],
        genre_ids=frozenset(g.id for g in recipe.soft.genres),
        keyword_ids=frozenset(k.id for k in recipe.soft.keywords),
        people=people,
    )
    scores = scoring.score_pool(
        pool_titles,
        query=query,
        liked=liked,
        disliked=anti,
        weights=score_weights(recipe),
        config=config,
    )
    return scoring.pick_diverse(
        pool_titles,
        scores,
        limit=TITLE_LIMIT,
        config=config,
        exempt_collections=frozenset(s.collection_id for s in seeds if s.collection_id is not None),
        exempt_directors=people,
    )


def _summary(
    preset: CatalogPreset,
    *,
    picked: list[MediaKey],
    pool: dict[MediaKey, set[PoolSource]],
    new_count: int,
    settings: Settings,
) -> StepEvent:
    by_source: dict[str, int] = {}
    for sources in pool.values():
        for source in sources:
            by_source[source] = by_source.get(source, 0) + 1
    message = f"Saved {len(picked)} preset titles from a pool of {len(pool)}"
    message += f", {new_count} of them new"
    if len(picked) < TITLE_LIMIT:
        message += ". Fewer titles matched this prompt than a full catalog holds"
    if new_count < settings.exhausted_min_new_titles:
        message += ". Out of new titles: automatic refills will wait before trying again"
    return (
        "saved",
        message + ".",
        {
            "saved_count": len(picked),
            "new_count": new_count,
            "pool_size": len(pool),
            "pool_by_source": by_source,
            "preset_id": str(preset.id),
        },
    )
