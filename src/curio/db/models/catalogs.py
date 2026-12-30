"""Catalog, preset, slot, watch-history, and veto models."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from curio.db.models import Base
from curio.recipes import PROMPT_MAX_LENGTH

_MEDIA_TYPE_CHECK = "media_type IN ('movie', 'series')"
_SLOT_ID_CHECK = (
    "slot_id IN ('curio_movie_1', 'curio_movie_2', 'curio_movie_3', "
    "'curio_series_1', 'curio_series_2', 'curio_series_3')"
)


class MediaItem(Base):
    """Shared catalog metadata for movies and series (no user_id).

    Keyed by TMDB `(media_type, tmdb_id)`: TMDB numbers movies and TV separately, and
    some TMDB titles have no IMDb ID. `imdb_id` is required only to serve a title to
    Stremio/Nuvio, which addresses items by `tt...` IDs.
    """

    __tablename__ = "media_items"
    __table_args__ = (
        CheckConstraint(_MEDIA_TYPE_CHECK, name="media_items_media_type_check"),
        CheckConstraint(
            "rating IS NULL OR (rating >= 0 AND rating <= 10)",
            name="media_items_rating_check",
        ),
    )

    media_type: Mapped[str] = mapped_column(Text, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    imdb_id: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    name: Mapped[str] = mapped_column(Text)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    poster_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Filled by TMDB hydration (#4). `hydrated_at` is NULL until then; hydrated rows are
    # cache hits and never fetched again.
    poster_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    genres: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    cast_names: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    directors: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    # TMDB IDs, in the same order as `genres` and `keywords`.
    genre_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), server_default=text("'{}'::integer[]")
    )
    keyword_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), server_default=text("'{}'::integer[]")
    )
    vote_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    popularity: Mapped[float | None] = mapped_column(Float, nullable=True)
    original_language: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Minutes. Series: first `episode_run_time` entry. NULL when TMDB has none or reports 0.
    runtime: Mapped[int | None] = mapped_column(Integer, nullable=True)
    release_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # TMDB collection (franchise), used to cap franchise clumps in a row. Movies only.
    collection_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collection_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    hydrated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # L2-normalized 768-d vector from the local model (ADR 0011). `embedding_model` records the
    # model and text version that produced it (`services.media.embedding_version`); a row whose
    # version differs from the configured one is treated as missing and re-embedded.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(768), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class CatalogPreset(Base):
    """A catalog preset: what one of a user's catalog slots shows (GLOSSARY.md)."""

    __tablename__ = "catalog_presets"
    __table_args__ = (
        CheckConstraint(_MEDIA_TYPE_CHECK, name="catalog_presets_media_type_check"),
        CheckConstraint(
            "min_rating IS NULL OR (min_rating >= 0 AND min_rating <= 10)",
            name="catalog_presets_min_rating_check",
        ),
        CheckConstraint(
            f"char_length(prompt) BETWEEN 1 AND {PROMPT_MAX_LENGTH}",
            name="catalog_presets_prompt_length_check",
        ),
        CheckConstraint(
            "recipe_status IN ('compiling', 'ready', 'failed')",
            name="catalog_presets_recipe_status_check",
        ),
        CheckConstraint(
            "recipe_status IS DISTINCT FROM 'ready' OR recipe IS NOT NULL",
            name="catalog_presets_ready_recipe_check",
        ),
        CheckConstraint("exhausted_streak >= 0", name="catalog_presets_exhausted_streak_check"),
        CheckConstraint(
            "refresh_schedule IN ('off', 'daily', 'weekly')",
            name="catalog_presets_refresh_schedule_check",
        ),
        # The linked Pick list is one of the user's own subscriptions, so unsubscribing clears it.
        # The role (`pick_list`) is checked in `services/catalogs.py`; changing a source's role
        # away from `pick_list` clears the link in `services/sources.py`.
        ForeignKeyConstraint(
            ["user_id", "pick_list_source_id"],
            ["user_sources.user_id", "user_sources.source_id"],
            ondelete="SET NULL (pick_list_source_id)",
            name="fk_catalog_presets_pick_list_source",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    id: Mapped[UUID] = mapped_column(
        Uuid,
        server_default=text("gen_random_uuid()"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(Text)
    min_rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    # NULL when blank. Non-empty prompts are compiled into `recipe` (ADR 0008).
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The last good recipe (`curio.recipes.Recipe` as JSON). It is kept while a new compile runs or
    # after one fails. A preset with no recipe can't generate.
    recipe: Mapped[dict[str, Any] | None] = mapped_column(postgresql.JSONB, nullable=True)
    # NULL until the prompt is first compiled (a non-empty prompt saved before compiling existed).
    recipe_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    recipe_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True after a hand edit. Hand edits survive prompt edits until the user recompiles.
    recipe_edited: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    pick_list_source_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    # Exhausted ("Out of new titles", ADR 0008 §7): runs in a row that added too few new titles.
    # 0 means not exhausted. Automatic refills wait until `exhausted_until`, which backs off with
    # each such run. A productive run or a new recipe resets both.
    exhausted_streak: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    exhausted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # How often the preset refreshes on its own while it is in a catalog slot (#54,
    # `curio.schedules`): `off`, `daily` or `weekly`.
    refresh_schedule: Mapped[str] = mapped_column(Text, server_default=text("'weekly'"))
    # When a run last saved the preset's titles. NULL: never generated.
    titles_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When the scheduler refreshes the preset next: one schedule interval after its titles were
    # saved, not before `exhausted_until`. NULL with a schedule: due now. Claiming a due preset
    # pushes it one interval out, so a failing refresh waits instead of retrying every loop.
    next_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class CatalogSlot(Base):
    """A catalog slot: one of the six fixed catalogs in the addon manifest, per user."""

    __tablename__ = "catalog_slots"
    __table_args__ = (
        CheckConstraint(_SLOT_ID_CHECK, name="catalog_slots_slot_id_check"),
        CheckConstraint(_MEDIA_TYPE_CHECK, name="catalog_slots_media_type_check"),
        ForeignKeyConstraint(
            ["user_id", "preset_id"],
            ["catalog_presets.user_id", "catalog_presets.id"],
            ondelete="SET NULL (preset_id)",
            name="fk_catalog_slots_user_preset",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    slot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    media_type: Mapped[str] = mapped_column(Text)
    preset_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class PresetTitle(Base):
    """Preset titles: the ranked titles stored for one catalog preset."""

    __tablename__ = "preset_titles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "preset_id"],
            ["catalog_presets.user_id", "catalog_presets.id"],
            ondelete="CASCADE",
            name="fk_preset_titles_user_preset",
        ),
        ForeignKeyConstraint(
            ["media_type", "tmdb_id"],
            ["media_items.media_type", "media_items.tmdb_id"],
            ondelete="CASCADE",
            name="fk_preset_titles_media_item",
        ),
        CheckConstraint(
            "pool_sources <@ ARRAY['recipe', 'taste_recs', 'pick_list', 'inspiration']",
            name="preset_titles_pool_sources_check",
        ),
        Index(
            "idx_preset_titles_preset_rank",
            "user_id",
            "preset_id",
            "rank",
            "media_type",
            "tmdb_id",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    preset_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    media_type: Mapped[str] = mapped_column(Text, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    blurb: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The pool sources that found this title (`curio.recipes.PoolSource`), ADR 0008 §3.
    pool_sources: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class WatchHistory(Base):
    """Per-user watch history and ratings."""

    __tablename__ = "watch_history"
    __table_args__ = (
        CheckConstraint(
            "status IN ('watched', 'dropped', 'watching')",
            name="watch_history_status_check",
        ),
        CheckConstraint(
            "rating IS NULL OR (rating >= 0 AND rating <= 10)",
            name="watch_history_rating_check",
        ),
        ForeignKeyConstraint(
            ["media_type", "tmdb_id"],
            ["media_items.media_type", "media_items.tmdb_id"],
            ondelete="CASCADE",
            name="fk_watch_history_media_item",
        ),
        Index(
            "idx_watch_history_source_id",
            "source_id",
            postgresql_where=text("source_id IS NOT NULL"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    media_type: Mapped[str] = mapped_column(Text, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(Text, server_default=text("'watched'"))
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    watched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(Text, server_default=text("'manual'"))
    # The `sources` row that wrote this row. NULL means manual or another origin (ADR 0009).
    source_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class Veto(Base):
    """Per-user explicit title vetoes (seen or not_for_me)."""

    __tablename__ = "vetoes"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('seen', 'not_for_me')",
            name="vetoes_kind_check",
        ),
        ForeignKeyConstraint(
            ["media_type", "tmdb_id"],
            ["media_items.media_type", "media_items.tmdb_id"],
            ondelete="CASCADE",
            name="fk_vetoes_media_item",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    media_type: Mapped[str] = mapped_column(Text, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
    )


class ServedTitle(Base):
    """Per-user, per-preset record of titles served to Stremio/Nuvio."""

    __tablename__ = "served_titles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "preset_id"],
            ["catalog_presets.user_id", "catalog_presets.id"],
            ondelete="CASCADE",
            name="fk_served_titles_preset",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    preset_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    media_type: Mapped[str] = mapped_column(Text, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    first_served_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    last_served_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    serve_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
