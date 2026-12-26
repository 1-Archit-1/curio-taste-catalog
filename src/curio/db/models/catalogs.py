"""Catalog, preset, slot, watch-history, and veto models."""

from datetime import date, datetime
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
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
from sqlalchemy.orm import Mapped, mapped_column

from curio.db.models import Base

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
    criteria: Mapped[str | None] = mapped_column(Text, nullable=True)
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
