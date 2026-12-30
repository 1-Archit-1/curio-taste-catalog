"""Catalog, preset, slot, watch-history, and veto persistence using SQLAlchemy 2.0."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    and_,
    column,
    delete,
    exists,
    func,
    insert,
    select,
    table,
    text,
    update,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from curio.db.models.catalogs import (
    CatalogPreset,
    CatalogSlot,
    MediaItem,
    PresetTitle,
    ServedTitle,
    Veto,
    WatchHistory,
)
from curio.db.models.users import User

MediaType = Literal["movie", "series"]
VetoKind = Literal["seen", "not_for_me"]


class UnsetType:
    """Type of `UNSET`: marks a partial-update argument the caller did not supply."""


UNSET = UnsetType()


@dataclass(frozen=True)
class SlotDefinition:
    """Static definition of one of the 6 fixed Stremio catalog slots."""

    slot_id: str
    name: str
    media_type: MediaType


FIXED_SLOTS: tuple[SlotDefinition, ...] = (
    SlotDefinition(slot_id="curio_movie_1", name="Curio Movies 1", media_type="movie"),
    SlotDefinition(slot_id="curio_movie_2", name="Curio Movies 2", media_type="movie"),
    SlotDefinition(slot_id="curio_movie_3", name="Curio Movies 3", media_type="movie"),
    SlotDefinition(slot_id="curio_series_1", name="Curio Series 1", media_type="series"),
    SlotDefinition(slot_id="curio_series_2", name="Curio Series 2", media_type="series"),
    SlotDefinition(slot_id="curio_series_3", name="Curio Series 3", media_type="series"),
)

FIXED_SLOTS_BY_ID: dict[str, SlotDefinition] = {slot.slot_id: slot for slot in FIXED_SLOTS}


def _same_title(a: Any, b: Any) -> ColumnElement[bool]:
    """Join condition on the TMDB title key `(media_type, tmdb_id)`."""
    return and_(a.media_type == b.media_type, a.tmdb_id == b.tmdb_id)


@dataclass(frozen=True)
class SlotRow:
    slot_id: str
    name: str
    media_type: MediaType
    preset_id: UUID | None
    preset_name: str | None


@dataclass(frozen=True)
class PresetTitleRow:
    media_type: MediaType
    tmdb_id: int
    imdb_id: str | None
    name: str
    year: int | None
    poster_url: str | None
    description: str | None
    rating: float | None
    rank: int
    blurb: str | None
    watch_status: str | None
    watch_rating: float | None
    veto_kind: VetoKind | None


@dataclass(frozen=True)
class CatalogItemRow:
    preset_id: UUID
    tmdb_id: int
    imdb_id: str
    media_type: str
    name: str
    year: int | None
    poster_url: str | None
    description: str | None
    blurb: str | None
    rating: float | None


@dataclass(frozen=True)
class ExcludedTitleRow:
    media_type: str
    tmdb_id: int
    reason: str


@dataclass(frozen=True)
class AntiTasteRow:
    media_type: str
    tmdb_id: int
    reason: str
    rating: float | None


async def list_presets(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[CatalogPreset]:
    stmt = (
        select(CatalogPreset)
        .where(CatalogPreset.user_id == user_id)
        .order_by(CatalogPreset.created_at, CatalogPreset.name)
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> CatalogPreset | None:
    stmt = select(CatalogPreset).where(
        CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_preset_by_name(
    session: AsyncSession,
    *,
    user_id: UUID,
    name: str,
    media_type: str,
) -> CatalogPreset | None:
    stmt = select(CatalogPreset).where(
        CatalogPreset.user_id == user_id,
        CatalogPreset.name == name,
        CatalogPreset.media_type == media_type,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    name: str,
    media_type: str,
    min_rating: float | None = None,
    prompt: str | None = None,
    pick_list_source_id: UUID | None = None,
    recipe: dict[str, Any] | None = None,
    recipe_status: str | None = None,
    refresh_schedule: str = "weekly",
) -> CatalogPreset:
    stmt = (
        insert(CatalogPreset)
        .values(
            user_id=user_id,
            name=name,
            media_type=media_type,
            min_rating=min_rating,
            prompt=prompt,
            pick_list_source_id=pick_list_source_id,
            recipe=recipe,
            recipe_status=recipe_status,
            refresh_schedule=refresh_schedule,
        )
        .returning(CatalogPreset)
    )
    return (await session.execute(stmt)).scalar_one()


async def update_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    name: str | UnsetType = UNSET,
    min_rating: float | None | UnsetType = UNSET,
    prompt: str | None | UnsetType = UNSET,
    pick_list_source_id: UUID | None | UnsetType = UNSET,
    recipe: dict[str, Any] | None | UnsetType = UNSET,
    recipe_status: str | None | UnsetType = UNSET,
    recipe_error: str | None | UnsetType = UNSET,
    recipe_edited: bool | UnsetType = UNSET,
    refresh_schedule: str | UnsetType = UNSET,
    next_refresh_at: datetime | None | UnsetType = UNSET,
) -> CatalogPreset | None:
    supplied: dict[str, object] = {
        "name": name,
        "min_rating": min_rating,
        "prompt": prompt,
        "pick_list_source_id": pick_list_source_id,
        "recipe": recipe,
        "recipe_status": recipe_status,
        "recipe_error": recipe_error,
        "recipe_edited": recipe_edited,
        "refresh_schedule": refresh_schedule,
        "next_refresh_at": next_refresh_at,
    }
    values = {col: val for col, val in supplied.items() if not isinstance(val, UnsetType)}
    values["updated_at"] = func.now()
    if not isinstance(recipe, UnsetType):
        # A new recipe gathers a different pool, so it is no longer known to be exhausted.
        values["exhausted_streak"] = 0
        values["exhausted_until"] = None

    stmt = (
        update(CatalogPreset)
        .where(CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id)
        .values(**values)
        .returning(CatalogPreset)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def delete_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> bool:
    stmt = delete(CatalogPreset).where(
        CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id
    )
    result = await session.execute(stmt)
    return (result.rowcount or 0) > 0


async def lock_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> CatalogPreset | None:
    """Read the preset with a row lock held until the transaction ends."""
    stmt = (
        select(CatalogPreset)
        .where(CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def fail_compiling_recipe(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    error: str,
) -> None:
    """Mark a `compiling` recipe as failed. The previous recipe, if any, is kept."""
    await session.execute(
        update(CatalogPreset)
        .where(
            CatalogPreset.user_id == user_id,
            CatalogPreset.id == preset_id,
            CatalogPreset.recipe_status == "compiling",
        )
        .values(recipe_status="failed", recipe_error=error, updated_at=func.now())
    )


async def set_exhaustion(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    streak: int,
    until: datetime | None,
) -> None:
    await session.execute(
        update(CatalogPreset)
        .where(CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id)
        .values(exhausted_streak=streak, exhausted_until=until)
    )


async def set_titles_refreshed(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    refreshed_at: datetime,
    next_refresh_at: datetime | None,
) -> None:
    """Record that a run saved the preset's titles, and when the scheduler refreshes it next."""
    await session.execute(
        update(CatalogPreset)
        .where(CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id)
        .values(titles_refreshed_at=refreshed_at, next_refresh_at=next_refresh_at)
    )


async def set_next_refresh_at(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    next_refresh_at: datetime | None,
) -> None:
    await session.execute(
        update(CatalogPreset)
        .where(CatalogPreset.user_id == user_id, CatalogPreset.id == preset_id)
        .values(next_refresh_at=next_refresh_at)
    )


async def claim_due_preset(
    session: AsyncSession, *, active_since: datetime
) -> CatalogPreset | None:
    """Lock one preset that is due a scheduled refresh: it has a schedule and a recipe, fills a
    catalog slot, its `next_refresh_at` is unset or past, and its user was active since
    `active_since`. `FOR UPDATE SKIP LOCKED` lets concurrent workers each take a different
    preset; the caller pushes `next_refresh_at` out and commits to release it."""
    slotted = exists().where(
        CatalogSlot.user_id == CatalogPreset.user_id, CatalogSlot.preset_id == CatalogPreset.id
    )
    active = exists().where(User.id == CatalogPreset.user_id, User.last_active_at >= active_since)
    return await session.scalar(
        select(CatalogPreset)
        .where(
            CatalogPreset.refresh_schedule != "off",
            CatalogPreset.recipe.is_not(None),
            (CatalogPreset.next_refresh_at.is_(None))
            | (CatalogPreset.next_refresh_at <= func.now()),
            slotted,
            active,
        )
        .order_by(CatalogPreset.next_refresh_at.asc().nullsfirst(), CatalogPreset.created_at)
        .limit(1)
        .with_for_update(skip_locked=True, of=CatalogPreset)
    )


async def unlink_pick_list_source(
    session: AsyncSession,
    *,
    user_id: UUID,
    source_id: UUID,
) -> None:
    """Clear `source_id` as the linked Pick list of the user's presets."""
    await session.execute(
        update(CatalogPreset)
        .where(
            CatalogPreset.user_id == user_id,
            CatalogPreset.pick_list_source_id == source_id,
        )
        .values(pick_list_source_id=None, updated_at=func.now())
    )


async def list_slots(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[SlotRow]:
    stmt = (
        select(CatalogSlot.slot_id, CatalogSlot.preset_id, CatalogPreset.name.label("preset_name"))
        .select_from(CatalogSlot)
        .outerjoin(
            CatalogPreset,
            (CatalogSlot.user_id == CatalogPreset.user_id)
            & (CatalogSlot.preset_id == CatalogPreset.id),
        )
        .where(CatalogSlot.user_id == user_id)
    )
    rows = {row.slot_id: row for row in (await session.execute(stmt)).all()}
    return [
        SlotRow(
            slot_id=slot_def.slot_id,
            name=slot_def.name,
            media_type=slot_def.media_type,
            preset_id=rows[slot_def.slot_id].preset_id if slot_def.slot_id in rows else None,
            preset_name=rows[slot_def.slot_id].preset_name if slot_def.slot_id in rows else None,
        )
        for slot_def in FIXED_SLOTS
    ]


async def get_slot(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
) -> SlotRow | None:
    slot_def = FIXED_SLOTS_BY_ID.get(slot_id)
    if slot_def is None:
        return None

    stmt = (
        select(CatalogSlot.preset_id, CatalogPreset.name.label("preset_name"))
        .select_from(CatalogSlot)
        .outerjoin(
            CatalogPreset,
            (CatalogSlot.user_id == CatalogPreset.user_id)
            & (CatalogSlot.preset_id == CatalogPreset.id),
        )
        .where(CatalogSlot.user_id == user_id, CatalogSlot.slot_id == slot_id)
    )
    row = (await session.execute(stmt)).one_or_none()
    return SlotRow(
        slot_id=slot_def.slot_id,
        name=slot_def.name,
        media_type=slot_def.media_type,
        preset_id=row.preset_id if row is not None else None,
        preset_name=row.preset_name if row is not None else None,
    )


async def assign_slot(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
    preset_id: UUID | None,
) -> SlotRow:
    slot_def = FIXED_SLOTS_BY_ID[slot_id]
    insert_stmt = postgresql.insert(CatalogSlot).values(
        user_id=user_id,
        slot_id=slot_id,
        media_type=slot_def.media_type,
        preset_id=preset_id,
    )
    stmt = insert_stmt.on_conflict_do_update(
        index_elements=[CatalogSlot.user_id, CatalogSlot.slot_id],
        set_={
            "preset_id": insert_stmt.excluded.preset_id,
            "updated_at": func.now(),
        },
    )
    await session.execute(stmt)
    slot_row = await get_slot(session, user_id=user_id, slot_id=slot_id)
    assert slot_row is not None
    return slot_row


async def list_preset_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> list[PresetTitleRow]:
    stmt = (
        select(
            MediaItem.media_type,
            MediaItem.tmdb_id,
            MediaItem.imdb_id,
            MediaItem.name,
            MediaItem.year,
            MediaItem.poster_url,
            MediaItem.description,
            MediaItem.rating,
            PresetTitle.rank,
            PresetTitle.blurb,
            WatchHistory.status.label("watch_status"),
            WatchHistory.rating.label("watch_rating"),
            Veto.kind.label("veto_kind"),
        )
        .select_from(PresetTitle)
        .join(MediaItem, _same_title(PresetTitle, MediaItem))
        .outerjoin(
            WatchHistory,
            (WatchHistory.user_id == user_id) & _same_title(WatchHistory, PresetTitle),
        )
        .outerjoin(
            Veto,
            (Veto.user_id == user_id) & _same_title(Veto, PresetTitle),
        )
        .where(
            PresetTitle.user_id == user_id,
            PresetTitle.preset_id == preset_id,
        )
        .order_by(PresetTitle.rank, PresetTitle.tmdb_id)
    )
    rows = (await session.execute(stmt)).all()
    return [
        PresetTitleRow(
            media_type=cast(MediaType, row.media_type),
            tmdb_id=row.tmdb_id,
            imdb_id=row.imdb_id,
            name=row.name,
            year=row.year,
            poster_url=row.poster_url,
            description=row.description,
            rating=row.rating,
            rank=row.rank,
            blurb=row.blurb,
            watch_status=row.watch_status,
            watch_rating=row.watch_rating,
            veto_kind=cast(VetoKind | None, row.veto_kind),
        )
        for row in rows
    ]


def _is_excluded_preset_title(user_id: UUID) -> ColumnElement[bool]:
    """Whether the `PresetTitle` row's title is excluded for the user (watched, dropped, vetoed)."""
    excluded_titles = table(
        "excluded_titles", column("user_id"), column("media_type"), column("tmdb_id")
    )
    return exists(
        select(1)
        .select_from(excluded_titles)
        .where(
            excluded_titles.c.user_id == user_id,
            _same_title(excluded_titles.c, PresetTitle),
        )
    )


async def count_remaining_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_ids: Sequence[UUID],
) -> dict[UUID, int]:
    """How many of each preset's titles can still be served: the titles `query_slot_catalog`
    would return (an IMDb ID, not excluded, at least the preset's minimum rating). Presets with
    none are left out."""
    if not preset_ids:
        return {}
    stmt = (
        select(PresetTitle.preset_id, func.count())
        .select_from(PresetTitle)
        .join(MediaItem, _same_title(PresetTitle, MediaItem))
        .join(
            CatalogPreset,
            (CatalogPreset.user_id == PresetTitle.user_id)
            & (CatalogPreset.id == PresetTitle.preset_id),
        )
        .where(
            PresetTitle.user_id == user_id,
            PresetTitle.preset_id.in_(preset_ids),
            MediaItem.imdb_id.is_not(None),
            ~_is_excluded_preset_title(user_id),
            CatalogPreset.min_rating.is_(None) | (MediaItem.rating >= CatalogPreset.min_rating),
        )
        .group_by(PresetTitle.preset_id)
    )
    return {preset_id: count for preset_id, count in (await session.execute(stmt)).all()}


async def count_preset_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_ids: Sequence[UUID],
) -> dict[UUID, int]:
    """How many titles each preset's last run saved, served or not. Presets with none are left
    out."""
    if not preset_ids:
        return {}
    stmt = (
        select(PresetTitle.preset_id, func.count())
        .where(PresetTitle.user_id == user_id, PresetTitle.preset_id.in_(preset_ids))
        .group_by(PresetTitle.preset_id)
    )
    return {preset_id: count for preset_id, count in (await session.execute(stmt)).all()}


async def list_preset_title_keys(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> set[tuple[str, int]]:
    stmt = select(PresetTitle.media_type, PresetTitle.tmdb_id).where(
        PresetTitle.user_id == user_id, PresetTitle.preset_id == preset_id
    )
    return {(row.media_type, row.tmdb_id) for row in (await session.execute(stmt)).all()}


async def list_slotted_preset_ids(session: AsyncSession, *, user_id: UUID) -> set[UUID]:
    """The user's presets that fill at least one catalog slot."""
    stmt = select(CatalogSlot.preset_id).where(
        CatalogSlot.user_id == user_id, CatalogSlot.preset_id.is_not(None)
    )
    return {preset_id for preset_id in (await session.execute(stmt)).scalars().all()}


async def query_slot_catalog(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
    skip: int = 0,
    limit: int = 20,
) -> list[CatalogItemRow]:
    preset_stmt = (
        select(CatalogPreset.id, CatalogPreset.min_rating)
        .select_from(CatalogSlot)
        .join(
            CatalogPreset,
            (CatalogSlot.user_id == CatalogPreset.user_id)
            & (CatalogSlot.preset_id == CatalogPreset.id),
        )
        .where(
            CatalogSlot.user_id == user_id,
            CatalogSlot.slot_id == slot_id,
            CatalogSlot.preset_id.is_not(None),
        )
    )
    preset_row = (await session.execute(preset_stmt)).one_or_none()
    if preset_row is None:
        return []

    is_excluded = _is_excluded_preset_title(user_id)

    stmt = (
        select(
            PresetTitle.preset_id,
            MediaItem.tmdb_id,
            MediaItem.imdb_id,
            MediaItem.media_type,
            MediaItem.name,
            MediaItem.year,
            MediaItem.poster_url,
            MediaItem.description,
            PresetTitle.blurb,
            MediaItem.rating,
        )
        .select_from(PresetTitle)
        .join(MediaItem, _same_title(PresetTitle, MediaItem))
        .where(
            PresetTitle.user_id == user_id,
            PresetTitle.preset_id == preset_row.id,
            # Stremio/Nuvio address items by IMDb ID, so titles without one can't be served.
            MediaItem.imdb_id.is_not(None),
            ~is_excluded,
        )
    )
    if preset_row.min_rating is not None:
        stmt = stmt.where(
            MediaItem.rating.is_not(None),
            MediaItem.rating >= preset_row.min_rating,
        )

    stmt = stmt.order_by(PresetTitle.rank, PresetTitle.tmdb_id).offset(skip).limit(limit)
    rows = (await session.execute(stmt)).all()
    return [
        CatalogItemRow(
            preset_id=row.preset_id,
            tmdb_id=row.tmdb_id,
            imdb_id=cast(str, row.imdb_id),
            media_type=row.media_type,
            name=row.name,
            year=row.year,
            poster_url=row.poster_url,
            description=row.description,
            blurb=row.blurb,
            rating=row.rating,
        )
        for row in rows
    ]


async def upsert_veto(
    session: AsyncSession,
    *,
    user_id: UUID,
    media_type: str,
    tmdb_id: int,
    kind: str,
) -> Veto:
    insert_stmt = postgresql.insert(Veto).values(
        user_id=user_id,
        media_type=media_type,
        tmdb_id=tmdb_id,
        kind=kind,
    )
    stmt = (
        insert_stmt.on_conflict_do_update(
            index_elements=[Veto.user_id, Veto.media_type, Veto.tmdb_id],
            set_={
                "kind": insert_stmt.excluded.kind,
                "updated_at": func.now(),
            },
        )
        .returning(Veto)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one()


async def delete_veto(
    session: AsyncSession,
    *,
    user_id: UUID,
    media_type: str,
    tmdb_id: int,
) -> bool:
    stmt = delete(Veto).where(
        Veto.user_id == user_id,
        Veto.media_type == media_type,
        Veto.tmdb_id == tmdb_id,
    )
    result = await session.execute(stmt)
    return (result.rowcount or 0) > 0


async def list_excluded_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[ExcludedTitleRow]:
    stmt = text(
        "SELECT media_type, tmdb_id, reason FROM excluded_titles "
        "WHERE user_id = :user_id ORDER BY media_type, tmdb_id, reason"
    )
    rows = (await session.execute(stmt, {"user_id": user_id})).all()
    return [
        ExcludedTitleRow(media_type=row.media_type, tmdb_id=row.tmdb_id, reason=row.reason)
        for row in rows
    ]


async def list_anti_taste(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[AntiTasteRow]:
    stmt = text(
        "SELECT media_type, tmdb_id, reason, rating FROM anti_taste "
        "WHERE user_id = :user_id ORDER BY media_type, tmdb_id, reason"
    )
    rows = (await session.execute(stmt, {"user_id": user_id})).all()
    return [
        AntiTasteRow(
            media_type=row.media_type,
            tmdb_id=row.tmdb_id,
            reason=row.reason,
            rating=row.rating,
        )
        for row in rows
    ]


@dataclass(frozen=True)
class HistoryTitle:
    """A title from watch history used for taste or anti-taste."""

    tmdb_id: int
    rating: float | None
    watched_at: datetime | None
    # For anti-taste: `low_rating`, `dropped_series` or `not_for_me`. None for favourites.
    reason: str | None = None


# Ratings at or below this (0-10) are anti-taste (the `anti_taste` view), so never favourites.
ANTI_TASTE_MAX_RATING = 5.0
# How an unrated favourite sorts among rated ones (`scoring.UNRATED_FAVOURITE_RATING`).
UNRATED_SORT_RATING = 7.0


async def list_favourites(
    session: AsyncSession, *, user_id: UUID, media_type: MediaType, limit: int
) -> list[HistoryTitle]:
    """The user's best liked titles of `media_type`: watched or watching, not rated as
    anti-taste, best rating first (unrated counts as 7/10), then most recently watched."""
    rows = await session.execute(
        select(WatchHistory.tmdb_id, WatchHistory.rating, WatchHistory.watched_at)
        .where(
            WatchHistory.user_id == user_id,
            WatchHistory.media_type == media_type,
            WatchHistory.status.in_(("watched", "watching")),
            (WatchHistory.rating.is_(None)) | (WatchHistory.rating > ANTI_TASTE_MAX_RATING),
        )
        .order_by(
            func.coalesce(WatchHistory.rating, UNRATED_SORT_RATING).desc(),
            WatchHistory.watched_at.desc().nullslast(),
            WatchHistory.tmdb_id,
        )
        .limit(limit)
    )
    return [HistoryTitle(tmdb_id=r[0], rating=r[1], watched_at=r[2]) for r in rows.all()]


async def list_disliked(
    session: AsyncSession, *, user_id: UUID, media_type: MediaType, limit: int
) -> list[HistoryTitle]:
    """The user's anti-taste titles of `media_type` (the `anti_taste` view), one row per title:
    "Not for me" vetoes and dropped series first, then the lowest ratings."""
    stmt = text(
        "SELECT DISTINCT ON (tmdb_id) tmdb_id, rating, reason FROM anti_taste "
        "WHERE user_id = :user_id AND media_type = :media_type "
        "ORDER BY tmdb_id, (reason = 'low_rating'), rating NULLS FIRST"
    )
    rows = (await session.execute(stmt, {"user_id": user_id, "media_type": media_type})).all()
    titles = [
        HistoryTitle(tmdb_id=r.tmdb_id, rating=r.rating, watched_at=None, reason=r.reason)
        for r in rows
    ]
    titles.sort(
        key=lambda t: (
            t.reason == "low_rating",
            t.rating if t.rating is not None else -1,
            t.tmdb_id,
        )
    )
    return titles[:limit]


async def media_item_exists(
    session: AsyncSession,
    *,
    media_type: str,
    tmdb_id: int,
) -> bool:
    stmt = (
        select(1)
        .select_from(MediaItem)
        .where(MediaItem.media_type == media_type, MediaItem.tmdb_id == tmdb_id)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def insert_media_items_ignore_conflicts(
    session: AsyncSession,
    rows: list[dict[str, object]],
) -> None:
    if not rows:
        return
    stmt = (
        postgresql.insert(MediaItem)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["media_type", "tmdb_id"])
    )
    await session.execute(stmt)


async def insert_slots_ignore_conflicts(
    session: AsyncSession,
    rows: list[dict[str, object]],
) -> None:
    if not rows:
        return
    stmt = (
        postgresql.insert(CatalogSlot)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["user_id", "slot_id"])
    )
    await session.execute(stmt)


async def insert_preset_titles_ignore_conflicts(
    session: AsyncSession,
    rows: list[dict[str, object]],
) -> None:
    if not rows:
        return
    stmt = (
        postgresql.insert(PresetTitle)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["user_id", "preset_id", "media_type", "tmdb_id"])
    )
    await session.execute(stmt)


async def insert_watch_history_ignore_conflicts(
    session: AsyncSession,
    rows: list[dict[str, object]],
) -> None:
    if not rows:
        return
    stmt = (
        postgresql.insert(WatchHistory)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["user_id", "media_type", "tmdb_id"])
    )
    await session.execute(stmt)


async def insert_vetoes_ignore_conflicts(
    session: AsyncSession,
    rows: list[dict[str, object]],
) -> None:
    if not rows:
        return
    stmt = (
        postgresql.insert(Veto)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["user_id", "media_type", "tmdb_id"])
    )
    await session.execute(stmt)


async def list_top_rated_watched_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    media_type: MediaType,
    limit: int = 5,
) -> list[int]:
    rated_stmt = (
        select(WatchHistory.tmdb_id)
        .where(
            WatchHistory.user_id == user_id,
            WatchHistory.media_type == media_type,
            WatchHistory.status == "watched",
            WatchHistory.rating.is_not(None),
        )
        .order_by(
            WatchHistory.rating.desc(),
            WatchHistory.watched_at.desc().nullslast(),
            WatchHistory.tmdb_id.asc(),
        )
        .limit(limit)
    )
    tmdb_ids = list((await session.execute(rated_stmt)).scalars().all())
    if tmdb_ids:
        return tmdb_ids

    fallback_stmt = (
        select(WatchHistory.tmdb_id)
        .where(
            WatchHistory.user_id == user_id,
            WatchHistory.media_type == media_type,
            WatchHistory.status == "watched",
        )
        .order_by(
            WatchHistory.watched_at.desc().nullslast(),
            WatchHistory.tmdb_id.asc(),
        )
        .limit(limit)
    )
    return list((await session.execute(fallback_stmt)).scalars().all())


async def replace_preset_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    items: Sequence[tuple[str, int]],
    pool_sources: Mapping[tuple[str, int], Sequence[str]] | None = None,
) -> int:
    """Replace the preset's titles with `items`, ranked in order. `pool_sources` names the pool
    sources that found each title (ADR 0008 §3)."""
    await session.execute(
        delete(PresetTitle).where(
            PresetTitle.user_id == user_id,
            PresetTitle.preset_id == preset_id,
        )
    )
    if not items:
        return 0
    rows = [
        {
            "user_id": user_id,
            "preset_id": preset_id,
            "media_type": media_type,
            "tmdb_id": tmdb_id,
            "rank": idx,
            "pool_sources": sorted((pool_sources or {}).get((media_type, tmdb_id), ())),
        }
        for idx, (media_type, tmdb_id) in enumerate(items)
    ]
    await session.execute(insert(PresetTitle).values(rows))
    return len(rows)


async def record_served_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    items: Sequence[tuple[UUID, str, int]],
) -> None:
    unique_items = list(dict.fromkeys(items))
    if not unique_items:
        return
    rows = [
        {
            "user_id": user_id,
            "preset_id": preset_id,
            "media_type": media_type,
            "tmdb_id": tmdb_id,
        }
        for preset_id, media_type, tmdb_id in unique_items
    ]
    insert_stmt = postgresql.insert(ServedTitle).values(rows)
    stmt = insert_stmt.on_conflict_do_update(
        index_elements=[
            ServedTitle.user_id,
            ServedTitle.preset_id,
            ServedTitle.media_type,
            ServedTitle.tmdb_id,
        ],
        set_={
            "last_served_at": func.now(),
            "serve_count": ServedTitle.serve_count + 1,
        },
    )
    await session.execute(stmt)
