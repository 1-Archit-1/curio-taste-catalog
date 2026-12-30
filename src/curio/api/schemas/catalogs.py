"""Catalog preset, catalog slot, preset title, and veto schemas for the control-plane API."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from curio.recipes import PROMPT_MAX_LENGTH, Recipe, RecipeStatus
from curio.schedules import DEFAULT_REFRESH_SCHEDULE, RefreshSchedule

MediaType = Literal["movie", "series"]
VetoKind = Literal["seen", "not_for_me"]


def _strip_non_empty(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("must not be empty")
    return cleaned


class MessageResponse(BaseModel):
    message: str


class PresetCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    media_type: MediaType
    min_rating: float | None = Field(default=None, ge=0.0, le=10.0)
    # Blank or omitted: the preset follows the user's taste alone (a ready `taste_led` recipe).
    prompt: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH)
    pick_list_source_id: UUID | None = None
    # How often the preset refreshes on its own while it is in a catalog slot.
    refresh_schedule: RefreshSchedule = DEFAULT_REFRESH_SCHEDULE

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _strip_non_empty(value)


class PresetUpdateRequest(BaseModel):
    """Partial update: omitted fields are left unchanged; `null` clears a nullable field."""

    # Optional but not nullable. The default is never validated, so omitting `name` is
    # allowed while an explicit `null` fails `str` validation with a 422.
    name: str = Field(default=None, min_length=1)  # type: ignore[assignment]
    min_rating: float | None = Field(default=None, ge=0.0, le=10.0)
    prompt: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH)
    pick_list_source_id: UUID | None = None
    # Optional but not nullable, like `name`.
    refresh_schedule: RefreshSchedule = Field(default=None)  # type: ignore[assignment]
    # Required to change the prompt of a hand-edited recipe (`recipe_edited`); otherwise 409.
    discard_recipe_edits: bool = False

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _strip_non_empty(value)


class PresetOut(BaseModel):
    id: UUID
    name: str
    media_type: MediaType
    min_rating: float | None = None
    prompt: str | None = None
    pick_list_source_id: UUID | None = None
    # The last good recipe ("How Curio read your prompt"). Kept while a compile runs and after one
    # fails. `null` means the preset can't generate yet.
    recipe: Recipe | None = None
    # `null` until a non-empty prompt is first compiled.
    recipe_status: RecipeStatus | None = None
    recipe_error: str | None = None
    recipe_edited: bool = False
    # How often the preset refreshes on its own while it is in a catalog slot (#54).
    refresh_schedule: RefreshSchedule = DEFAULT_REFRESH_SCHEDULE
    # When the preset's titles were last saved; `null` if it was never generated.
    titles_refreshed_at: datetime | None = None
    # Preset titles that can still be served (not watched, dropped or vetoed, at least
    # `min_rating`). Below `LOW_POOL_RATIO` of the titles its last run saved, a preset in a
    # catalog slot refills automatically.
    remaining_count: int = 0
    # "Out of new titles": the last run added too few new titles. Automatic refills wait until
    # `exhausted_until`; Regenerate still works, and a new recipe clears it.
    exhausted: bool = False
    exhausted_until: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PresetCompileResponse(BaseModel):
    preset: PresetOut
    # The compile job to follow over SSE. null for a blank prompt, which needs no compile.
    job_id: UUID | None = None


class PresetListResponse(BaseModel):
    presets: list[PresetOut]


class SlotAssignRequest(BaseModel):
    preset_id: UUID | None = None


class SlotOut(BaseModel):
    slot_id: str
    name: str
    media_type: MediaType
    preset_id: UUID | None = None
    preset_name: str | None = None


class SlotListResponse(BaseModel):
    slots: list[SlotOut]


class PresetTitleOut(BaseModel):
    media_type: MediaType
    tmdb_id: int
    imdb_id: str | None = None
    name: str
    year: int | None = None
    poster: str
    description: str | None = None
    rating: float | None = None
    blurb: str | None = None
    rank: int
    watch_status: str | None = None
    veto_kind: VetoKind | None = None


class PresetTitleListResponse(BaseModel):
    preset_id: UUID
    titles: list[PresetTitleOut]


class VetoRequest(BaseModel):
    kind: VetoKind


class VetoOut(BaseModel):
    media_type: MediaType
    tmdb_id: int
    kind: VetoKind
