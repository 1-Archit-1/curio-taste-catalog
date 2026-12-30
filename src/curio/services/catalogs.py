"""Catalog, preset, slot, veto, and Stremio addon protocol business logic."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import unquote
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio import schedules
from curio.db.models.catalogs import CatalogPreset, Veto
from curio.db.models.jobs import Job
from curio.recipes import Recipe, blank_recipe
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import sources as sources_repo
from curio.repositories.catalogs import (
    FIXED_SLOTS,
    FIXED_SLOTS_BY_ID,
    UNSET,
    AntiTasteRow,
    CatalogItemRow,
    ExcludedTitleRow,
    PresetTitleRow,
    SlotDefinition,
    SlotRow,
    UnsetType,
)
from curio.services import jobs as jobs_service

VALID_MEDIA_TYPES = frozenset({"movie", "series"})
VALID_VETO_KINDS = frozenset({"seen", "not_for_me"})
log = logging.getLogger(__name__)

__all__ = [
    "FIXED_SLOTS",
    "FIXED_SLOTS_BY_ID",
    "CatalogPreset",
    "InvalidPickListError",
    "RecipeEditsWouldBeLostError",
    "SlotDefinition",
    "SlotRow",
    "assign_slot",
    "create_preset",
    "delete_preset",
    "delete_veto",
    "get_preset",
    "get_slot",
    "list_anti_taste",
    "list_excluded_titles",
    "list_preset_titles",
    "list_presets",
    "list_slots",
    "parse_skip_extra",
    "query_slot_catalog",
    "recompile_preset",
    "record_served_titles_best_effort",
    "resolve_poster_url",
    "set_recipe",
    "update_preset",
    "upsert_veto",
]


class RecipeEditsWouldBeLostError(Exception):
    """Raised when a prompt edit would discard a hand-edited recipe without the discard flag."""


class InvalidPickListError(ValueError):
    """Raised when a preset is linked to a source that isn't one of the user's Pick lists."""


def _require_slot(slot_id: str) -> SlotDefinition:
    slot_def = FIXED_SLOTS_BY_ID.get(slot_id)
    if slot_def is None:
        raise ValueError(f"unknown slot '{slot_id}'")
    return slot_def


def parse_skip_extra(extra: str | None, query_skip: int | None = None) -> int:
    """Parse Stremio `extra` path segment (e.g. `skip=20` or `genre=Drama&skip=20`).

    Falls back to `query_skip` when `extra` has no `skip` key, and clamps to `>= 0`.
    Raises `ValueError` if `skip` is present in `extra` with a non-integer value.
    """
    if extra:
        decoded = unquote(extra)
        for part in decoded.split("&"):
            if "=" not in part:
                continue
            key, value = part.split("=", 1)
            if key == "skip":
                try:
                    parsed = int(value)
                except ValueError as exc:
                    raise ValueError(f"invalid skip value: {value!r}") from exc
                return max(0, parsed)

    if query_skip is not None:
        return max(0, query_skip)
    return 0


def resolve_poster_url(poster_url: str | None, *, base_url: str) -> str:
    """Return `poster_url` if non-empty, otherwise the local SVG fallback URL."""
    if poster_url and poster_url.strip():
        return poster_url
    return f"{base_url.rstrip('/')}/addon-assets/poster-fallback.svg"


async def list_presets(session: AsyncSession, *, user_id: UUID) -> list[CatalogPreset]:
    return await catalogs_repo.list_presets(session, user_id=user_id)


async def get_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> CatalogPreset | None:
    return await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)


def _check_refresh_schedule(refresh_schedule: str) -> schedules.RefreshSchedule:
    if refresh_schedule not in schedules.REFRESH_SCHEDULES:
        raise ValueError(f"invalid refresh_schedule '{refresh_schedule}'")
    return cast(schedules.RefreshSchedule, refresh_schedule)


def _normalize_prompt(prompt: str | None) -> str | None:
    """A blank prompt is stored as NULL."""
    if prompt is None:
        return None
    return prompt.strip() or None


async def _check_pick_list(session: AsyncSession, *, user_id: UUID, source_id: UUID) -> None:
    pair = await sources_repo.get_user_source(session, user_id=user_id, source_id=source_id)
    if pair is None or pair[1].role != "pick_list":
        raise InvalidPickListError("Choose one of your Pick list sources.")


async def create_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    name: str,
    media_type: str,
    min_rating: float | None = None,
    prompt: str | None = None,
    pick_list_source_id: UUID | None = None,
    refresh_schedule: str = schedules.DEFAULT_REFRESH_SCHEDULE,
    compile_cooldown_seconds: int = 0,
) -> CatalogPreset:
    """Create a preset. A blank prompt gets the ready `taste_led` recipe at once (no LLM); any
    other prompt enqueues a `compile` job, which needs the TMDB and LLM keys."""
    if media_type not in VALID_MEDIA_TYPES:
        raise ValueError(f"invalid media_type '{media_type}'")
    _check_refresh_schedule(refresh_schedule)
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("preset name cannot be empty")
    if pick_list_source_id is not None:
        await _check_pick_list(session, user_id=user_id, source_id=pick_list_source_id)
    prompt = _normalize_prompt(prompt)
    blank = prompt is None
    # One savepoint: if the compile can't be queued (missing or paused key), no preset is left.
    async with session.begin_nested():
        preset = await catalogs_repo.create_preset(
            session,
            user_id=user_id,
            name=cleaned_name,
            media_type=media_type,
            min_rating=min_rating,
            prompt=prompt,
            pick_list_source_id=pick_list_source_id,
            recipe=blank_recipe().model_dump(mode="json") if blank else None,
            recipe_status="ready" if blank else "compiling",
            refresh_schedule=refresh_schedule,
        )
        if not blank:
            await jobs_service.enqueue_compile_job(
                session,
                user_id=user_id,
                preset_id=preset.id,
                cooldown_seconds=compile_cooldown_seconds,
            )
    return preset


async def update_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    name: str | UnsetType = UNSET,
    min_rating: float | None | UnsetType = UNSET,
    prompt: str | None | UnsetType = UNSET,
    pick_list_source_id: UUID | None | UnsetType = UNSET,
    refresh_schedule: str | UnsetType = UNSET,
    discard_recipe_edits: bool = False,
    compile_cooldown_seconds: int = 0,
) -> CatalogPreset | None:
    """Partially update a preset.

    Changing the prompt of a hand-edited recipe raises `RecipeEditsWouldBeLostError` unless
    `discard_recipe_edits` is set (ADR 0008 §2). Clearing the prompt replaces the recipe with the
    blank `taste_led` one. Any other new prompt enqueues a `compile`; the previous recipe, and any
    hand edits, stay until that compile succeeds. A new refresh schedule moves the next scheduled
    refresh to one new interval after the titles were saved.
    """
    if not isinstance(name, UnsetType):
        name = name.strip()
        if not name:
            raise ValueError("preset name cannot be empty")
    if not isinstance(pick_list_source_id, UnsetType) and pick_list_source_id is not None:
        await _check_pick_list(session, user_id=user_id, source_id=pick_list_source_id)
    recipe: dict[str, Any] | None | UnsetType = UNSET
    recipe_status: str | None | UnsetType = UNSET
    recipe_error: str | None | UnsetType = UNSET
    recipe_edited: bool | UnsetType = UNSET
    compile_needed = False
    next_refresh_at: datetime | None | UnsetType = UNSET
    if not isinstance(refresh_schedule, UnsetType):
        schedule = _check_refresh_schedule(refresh_schedule)
        current = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
        if current is None:
            return None
        if schedule != current.refresh_schedule:
            next_refresh_at = schedules.next_refresh_at(
                schedule,
                refreshed_at=current.titles_refreshed_at,
                exhausted_until=current.exhausted_until,
            )
    if not isinstance(prompt, UnsetType):
        prompt = _normalize_prompt(prompt)
        current = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
        if current is None:
            return None
        if prompt != current.prompt:
            if current.recipe_edited and not discard_recipe_edits:
                raise RecipeEditsWouldBeLostError(
                    "This preset's recipe was edited by hand. Changing the prompt replaces "
                    "those edits; set discard_recipe_edits to confirm."
                )
            if prompt is None:
                recipe = blank_recipe().model_dump(mode="json")
                recipe_status, recipe_error, recipe_edited = "ready", None, False
            else:
                recipe_status, recipe_error, compile_needed = "compiling", None, True
    # One savepoint: if the compile can't be queued, the prompt edit isn't saved either.
    async with session.begin_nested():
        updated = await catalogs_repo.update_preset(
            session,
            user_id=user_id,
            preset_id=preset_id,
            name=name,
            min_rating=min_rating,
            prompt=prompt,
            pick_list_source_id=pick_list_source_id,
            recipe=recipe,
            recipe_status=recipe_status,
            recipe_error=recipe_error,
            recipe_edited=recipe_edited,
            refresh_schedule=refresh_schedule,
            next_refresh_at=next_refresh_at,
        )
        if updated is not None and compile_needed:
            await jobs_service.enqueue_compile_job(
                session,
                user_id=user_id,
                preset_id=preset_id,
                cooldown_seconds=compile_cooldown_seconds,
            )
        elif updated is not None and not isinstance(recipe, UnsetType):
            # The prompt was cleared: the blank recipe applies at once.
            await jobs_service.regenerate_after_recipe_change(
                session, user_id=user_id, preset_id=preset_id
            )
    return updated


async def recompile_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    compile_cooldown_seconds: int = 0,
) -> tuple[CatalogPreset, Job | None] | None:
    """Recompile the prompt on the user's request. The new recipe replaces any hand edits.

    A blank prompt gets the blank recipe at once and no job. `None` if the preset doesn't exist.
    """
    preset = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
    if preset is None:
        return None
    if preset.prompt is None:
        updated = await catalogs_repo.update_preset(
            session,
            user_id=user_id,
            preset_id=preset_id,
            recipe=blank_recipe().model_dump(mode="json"),
            recipe_status="ready",
            recipe_error=None,
            recipe_edited=False,
        )
        assert updated is not None
        return updated, None
    async with session.begin_nested():
        updated = await catalogs_repo.update_preset(
            session,
            user_id=user_id,
            preset_id=preset_id,
            recipe_status="compiling",
            recipe_error=None,
        )
        assert updated is not None
        job = await jobs_service.enqueue_compile_job(
            session,
            user_id=user_id,
            preset_id=preset_id,
            cooldown_seconds=compile_cooldown_seconds,
        )
    return updated, job


async def set_recipe(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    recipe: Recipe,
) -> CatalogPreset | None:
    """Store a hand-edited recipe. It is ready at once and survives prompt edits until the user
    recompiles (ADR 0008 §2), so an active compile is cancelled rather than let it overwrite the
    edit."""
    await jobs_service.cancel_compile(session, user_id=user_id, preset_id=preset_id)
    updated = await catalogs_repo.update_preset(
        session,
        user_id=user_id,
        preset_id=preset_id,
        recipe=recipe.model_dump(mode="json"),
        recipe_status="ready",
        recipe_error=None,
        recipe_edited=True,
    )
    if updated is not None:
        await jobs_service.regenerate_after_recipe_change(
            session, user_id=user_id, preset_id=preset_id
        )
    return updated


async def delete_preset(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> bool:
    return await catalogs_repo.delete_preset(session, user_id=user_id, preset_id=preset_id)


async def list_slots(session: AsyncSession, *, user_id: UUID) -> list[SlotRow]:
    return await catalogs_repo.list_slots(session, user_id=user_id)


async def get_slot(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
) -> SlotRow:
    _require_slot(slot_id)
    slot = await catalogs_repo.get_slot(session, user_id=user_id, slot_id=slot_id)
    assert slot is not None
    return slot


async def assign_slot(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
    preset_id: UUID | None,
) -> SlotRow:
    """Put a preset into a slot (or empty it). A preset whose titles are older than its refresh
    schedule, or that was never generated, regenerates at once (trigger `scheduled`), unless it
    is waiting out an exhausted backoff."""
    slot_def = _require_slot(slot_id)
    preset: CatalogPreset | None = None
    if preset_id is not None:
        preset = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
        if preset is None:
            raise ValueError(f"preset '{preset_id}' not found")
        if preset.media_type != slot_def.media_type:
            raise ValueError(
                f"preset media_type '{preset.media_type}' does not match "
                f"slot '{slot_id}' media_type '{slot_def.media_type}'"
            )
    slot = await catalogs_repo.assign_slot(
        session,
        user_id=user_id,
        slot_id=slot_id,
        preset_id=preset_id,
    )
    if preset is not None and schedules.refresh_due(
        cast(schedules.RefreshSchedule, preset.refresh_schedule),
        refreshed_at=preset.titles_refreshed_at,
        exhausted_until=preset.exhausted_until,
        now=datetime.now(UTC),
    ):
        await jobs_service.regenerate_if_possible(
            session, user_id=user_id, preset_id=preset.id, trigger="scheduled"
        )
    return slot


async def list_preset_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
) -> list[PresetTitleRow]:
    return await catalogs_repo.list_preset_titles(
        session,
        user_id=user_id,
        preset_id=preset_id,
    )


async def count_remaining_titles(
    session: AsyncSession, *, user_id: UUID, preset_ids: Sequence[UUID]
) -> dict[UUID, int]:
    return await catalogs_repo.count_remaining_titles(
        session, user_id=user_id, preset_ids=preset_ids
    )


async def query_slot_catalog(
    session: AsyncSession,
    *,
    user_id: UUID,
    slot_id: str,
    skip: int = 0,
    limit: int = 20,
) -> list[CatalogItemRow]:
    _require_slot(slot_id)
    return await catalogs_repo.query_slot_catalog(
        session,
        user_id=user_id,
        slot_id=slot_id,
        skip=max(0, skip),
        limit=limit,
    )


async def upsert_veto(
    session: AsyncSession,
    *,
    user_id: UUID,
    media_type: str,
    tmdb_id: int,
    kind: str,
    low_pool_ratio: float,
) -> Veto:
    """Veto a title, then refill the user's presets in a slot that run low because of it."""
    if kind not in VALID_VETO_KINDS:
        raise ValueError(f"invalid veto kind '{kind}'")
    if not await catalogs_repo.media_item_exists(session, media_type=media_type, tmdb_id=tmdb_id):
        raise LookupError(f"media item '{media_type}/{tmdb_id}' not found")
    veto = await catalogs_repo.upsert_veto(
        session,
        user_id=user_id,
        media_type=media_type,
        tmdb_id=tmdb_id,
        kind=kind,
    )
    await jobs_service.refill_low_pools(session, user_id=user_id, ratio=low_pool_ratio)
    return veto


async def delete_veto(
    session: AsyncSession,
    *,
    user_id: UUID,
    media_type: str,
    tmdb_id: int,
) -> bool:
    return await catalogs_repo.delete_veto(
        session, user_id=user_id, media_type=media_type, tmdb_id=tmdb_id
    )


async def list_excluded_titles(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[ExcludedTitleRow]:
    return await catalogs_repo.list_excluded_titles(session, user_id=user_id)


async def list_anti_taste(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[AntiTasteRow]:
    return await catalogs_repo.list_anti_taste(session, user_id=user_id)


async def record_served_titles_best_effort(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: UUID,
    items: Sequence[tuple[UUID, str, int]],
    timeout_seconds: float = 2.0,
) -> None:
    """Persist served-title counts on a fresh session, logging and dropping any failure.

    The write is abandoned after `timeout_seconds` so a slow database cannot hold up requests.
    """
    if not items:
        return

    async def write() -> None:
        async with session_factory() as session:
            await catalogs_repo.record_served_titles(session, user_id=user_id, items=items)
            await session.commit()

    try:
        await asyncio.wait_for(write(), timeout=timeout_seconds)
    except TimeoutError:
        log.warning(
            "timed out after %.1fs recording served titles for user %s; dropped",
            timeout_seconds,
            user_id,
        )
    except Exception:
        log.warning("failed to record served titles for user %s", user_id, exc_info=True)
