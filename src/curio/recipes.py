"""Recipes: the structured form of a catalog preset's prompt (ADR 0008, GLOSSARY.md).

A recipe is stored as JSON on `catalog_presets.recipe` and read by both generation pipelines (the
baseline, #7, and the agent, #8). It holds TMDB IDs, never bare names, so the pipelines can query
TMDB without guessing. Each ID keeps the name it was resolved from, for display.

This module is pure: Pydantic models and rules, no database or HTTP. Services, repositories and
the API schemas all import it.

Changing the shape of `Recipe` means bumping `RECIPE_SCHEMA_VERSION` and migrating or recompiling
the stored recipes (ADR 0008, Consequences).
"""

from collections.abc import Sequence
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

RECIPE_SCHEMA_VERSION = 1

PROMPT_MAX_LENGTH = 300
MOOD_TEXT_MAX_LENGTH = 200

PromptType = Literal["like_title", "topic", "mood", "taste_led", "mixed"]
RecipeStatus = Literal["compiling", "ready", "failed"]
MediaType = Literal["movie", "series"]

# Where pool titles come from (ADR 0008 §3). Cache search is planned, not built, so it has no
# quota yet.
PoolSource = Literal["recipe", "taste_recs", "pick_list", "inspiration"]
# The scorer's parts (ADR 0008 §5, docs/overview.md). #7 defines them and #11 tunes the defaults.
ScoreWeight = Literal["prompt_match", "taste", "rating", "popularity"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TmdbEntity(_Model):
    """A TMDB keyword, genre or person: its ID, and the name it was resolved from."""

    id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=200)


class TitleRef(_Model):
    """A TMDB title."""

    media_type: MediaType
    tmdb_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=300)
    year: int | None = None
    # TMDB image path ("/abc.jpg"), for showing the poster. None when TMDB has none.
    poster_path: str | None = Field(default=None, max_length=300)


class SeedTitle(_Model):
    """A title the prompt names as a reference point ("like Bodies Bodies Bodies").

    `query` is the name as the prompt wrote it. `match` is the best TMDB match by title, year and
    popularity, and `alternatives` are the other likely matches, so the user can swap with one
    click (ADR 0008 §2).
    """

    query: str = Field(min_length=1, max_length=300)
    match: TitleRef
    alternatives: list[TitleRef] = Field(default_factory=list, max_length=5)


class HardConstraints(_Model):
    """Rules every preset title must pass, whichever pool source found it (ADR 0008 §4).

    - `required_genres`: a title must have every one.
    - `required_keywords`: a title must have at least one. TMDB has many near-synonym keywords
      ("christmas", "christmas eve", "christmas party"), so requiring all of them would match
      almost nothing.
    - `excluded_genres` / `excluded_keywords`: a title must have none.
    - Years, runtime (minutes) and bounds are inclusive. `None` means no limit.
    - `original_language` is an ISO 639-1 code, as TMDB uses (`ko`, `fr`).
    - `max_popularity` is a ceiling on TMDB's popularity score ("hidden gems").

    Anything exact or negated in a prompt belongs here, never in the mood text. See
    `SoftPreferences`.
    """

    required_genres: list[TmdbEntity] = Field(default_factory=list, max_length=10)
    excluded_genres: list[TmdbEntity] = Field(default_factory=list, max_length=20)
    required_keywords: list[TmdbEntity] = Field(default_factory=list, max_length=20)
    excluded_keywords: list[TmdbEntity] = Field(default_factory=list, max_length=20)
    year_from: int | None = Field(default=None, ge=1870, le=2100)
    year_to: int | None = Field(default=None, ge=1870, le=2100)
    original_language: str | None = Field(default=None, pattern=r"^[a-z]{2}$")
    runtime_min: int | None = Field(default=None, ge=1, le=1000)
    runtime_max: int | None = Field(default=None, ge=1, le=1000)
    min_vote_count: int | None = Field(default=None, ge=0)
    max_popularity: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (
            self.year_from is not None
            and self.year_to is not None
            and self.year_from > self.year_to
        ):
            raise ValueError("year_from must not be after year_to")
        if (
            self.runtime_min is not None
            and self.runtime_max is not None
            and self.runtime_min > self.runtime_max
        ):
            raise ValueError("runtime_min must not be greater than runtime_max")
        for kind, required, excluded in (
            ("genre", self.required_genres, self.excluded_genres),
            ("keyword", self.required_keywords, self.excluded_keywords),
        ):
            both = {e.id for e in required} & {e.id for e in excluded}
            if both:
                raise ValueError(f"a {kind} can't be both required and excluded: {sorted(both)}")
        return self


class TitleFacts(Protocol):
    """The title fields hard constraints are checked against (a hydrated `MediaItem` has them)."""

    genre_ids: Sequence[int]
    keyword_ids: Sequence[int]
    year: int | None
    original_language: str | None
    runtime: int | None
    vote_count: int | None
    popularity: float | None


def passes_hard_constraints(hard: HardConstraints, title: TitleFacts) -> bool:
    """Whether `title` passes every hard constraint (ADR 0008 §4).

    A bound on a fact the title doesn't have (no year, language, runtime or vote count) fails,
    since the title can't be shown to pass it. A title with no popularity passes the ceiling:
    TMDB leaves it out for titles almost nobody looks at.
    """
    genres = set(title.genre_ids)
    keywords = set(title.keyword_ids)
    if any(g.id not in genres for g in hard.required_genres):
        return False
    if any(g.id in genres for g in hard.excluded_genres):
        return False
    if hard.required_keywords and not any(k.id in keywords for k in hard.required_keywords):
        return False
    if any(k.id in keywords for k in hard.excluded_keywords):
        return False
    if hard.year_from is not None or hard.year_to is not None:
        if title.year is None:
            return False
        if hard.year_from is not None and title.year < hard.year_from:
            return False
        if hard.year_to is not None and title.year > hard.year_to:
            return False
    if hard.original_language is not None and title.original_language != hard.original_language:
        return False
    if hard.runtime_min is not None or hard.runtime_max is not None:
        if title.runtime is None:
            return False
        if hard.runtime_min is not None and title.runtime < hard.runtime_min:
            return False
        if hard.runtime_max is not None and title.runtime > hard.runtime_max:
            return False
    if hard.min_vote_count is not None and (title.vote_count or 0) < hard.min_vote_count:
        return False
    return (
        hard.max_popularity is None
        or title.popularity is None
        or title.popularity <= hard.max_popularity
    )


class SoftPreferences(_Model):
    """Parts of a recipe that only affect ranking, never what is allowed.

    `mood_text` is the "feel" of the prompt, shown to users as "Feel". The scorer embeds it and
    compares it with title embeddings (ADR 0011), so it may hold only topic, mood and style, for
    example "melancholic road thrillers" or "Korean thrillers". Years, runtimes, languages and
    anything negated must be hard constraints:

    - Embeddings can't do negation. "no horror" in the mood text pulls titles *toward* horror.
    - Constraint words ("1990s", "under 100 minutes") dilute the match without filtering anything.

    A national style may stay in the mood text ("Korean thrillers"), because it describes a feel
    the embeddings can match. The language itself is still the `original_language` constraint.

    `people` are preferred cast or crew ("Villeneuve-style"), not required ones.
    """

    keywords: list[TmdbEntity] = Field(default_factory=list, max_length=20)
    genres: list[TmdbEntity] = Field(default_factory=list, max_length=10)
    people: list[TmdbEntity] = Field(default_factory=list, max_length=10)
    mood_text: str | None = Field(default=None, min_length=1, max_length=MOOD_TEXT_MAX_LENGTH)


class Overrides(_Model):
    """User-only changes to the pipeline defaults. Only a hand edit sets these; compile never does.

    `pool_shares` replaces the prompt type's default shares (`DEFAULT_POOL_SHARES`): the fraction
    of the pool each source supplies, summing to 1. `weights` replaces individual scorer weights
    and leaves the rest at the prompt type's defaults.
    """

    pool_shares: dict[PoolSource, float] | None = None
    weights: dict[ScoreWeight, float] | None = None

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if self.pool_shares is not None:
            if any(share < 0 for share in self.pool_shares.values()):
                raise ValueError("pool shares must not be negative")
            if abs(sum(self.pool_shares.values()) - 1.0) > 1e-6:
                raise ValueError("pool shares must sum to 1")
        if self.weights is not None and any(w < 0 for w in self.weights.values()):
            raise ValueError("weights must not be negative")
        return self


class RecipeWarning(_Model):
    """A name from the prompt that compile couldn't resolve and dropped (ADR 0008 §2)."""

    kind: Literal["keyword", "person", "seed", "genre"]
    name: str = Field(min_length=1, max_length=300)


class Recipe(_Model):
    """The structured form of a catalog preset's prompt. See the module docstring."""

    schema_version: Literal[1] = RECIPE_SCHEMA_VERSION
    prompt_type: PromptType
    seeds: list[SeedTitle] = Field(default_factory=list, max_length=5)
    hard: HardConstraints = Field(default_factory=HardConstraints)
    soft: SoftPreferences = Field(default_factory=SoftPreferences)
    overrides: Overrides = Field(default_factory=Overrides)
    warnings: list[RecipeWarning] = Field(default_factory=list, max_length=50)


def blank_recipe() -> Recipe:
    """The recipe for a blank prompt: follow the user's taste alone. Needs no LLM."""
    return Recipe(prompt_type="taste_led")


# Default share of the pool each source supplies, per prompt type (ADR 0008 §3). Starting values
# for #7 and #8; #11 tunes them. A source with nothing to offer (no linked pick list, no
# Inspiration sources) gives its share to the others in proportion.
DEFAULT_POOL_SHARES: dict[PromptType, dict[PoolSource, float]] = {
    # The seeds' recommendations and similar titles carry the prompt.
    "like_title": {"recipe": 0.6, "taste_recs": 0.2, "pick_list": 0.1, "inspiration": 0.1},
    # Keyword and genre discover answers a topic directly.
    "topic": {"recipe": 0.6, "taste_recs": 0.2, "pick_list": 0.1, "inspiration": 0.1},
    # A mood has weak TMDB filters, so taste fills more of the pool and the scorer's mood match
    # does the work.
    "mood": {"recipe": 0.4, "taste_recs": 0.3, "pick_list": 0.15, "inspiration": 0.15},
    # Taste leads. Recipe queries still run when there are hard constraints ("hidden gems").
    "taste_led": {"recipe": 0.2, "taste_recs": 0.5, "pick_list": 0.15, "inspiration": 0.15},
    "mixed": {"recipe": 0.5, "taste_recs": 0.25, "pick_list": 0.125, "inspiration": 0.125},
}


def pool_shares(recipe: Recipe) -> dict[PoolSource, float]:
    """The recipe's pool shares: the user's override, or its prompt type's defaults."""
    if recipe.overrides.pool_shares is not None:
        return dict(recipe.overrides.pool_shares)
    return dict(DEFAULT_POOL_SHARES[recipe.prompt_type])


# Default scorer weights per prompt type (ADR 0008 §5). Starting values for #7 and #8; #11 tunes
# them. The scorer divides by the sum of the weights of the parts it can compute, so only the
# ratios matter. `popularity` is a penalty: the higher it is, the more popular titles sink.
DEFAULT_WEIGHTS: dict[PromptType, dict[ScoreWeight, float]] = {
    # The seeds define the request, and taste breaks ties between their neighbours.
    "like_title": {"prompt_match": 0.5, "taste": 0.25, "rating": 0.2, "popularity": 0.05},
    # The hard constraints already keep the pool on topic, so taste and rating count more, and
    # popular titles on the topic are fine.
    "topic": {"prompt_match": 0.4, "taste": 0.35, "rating": 0.25, "popularity": 0.0},
    # Mood has weak TMDB filters, so the mood-text match does most of the work.
    "mood": {"prompt_match": 0.45, "taste": 0.3, "rating": 0.2, "popularity": 0.05},
    # Taste leads, and a clear popularity penalty keeps the row from being the usual hits.
    "taste_led": {"prompt_match": 0.1, "taste": 0.55, "rating": 0.2, "popularity": 0.15},
    "mixed": {"prompt_match": 0.4, "taste": 0.3, "rating": 0.2, "popularity": 0.1},
}


def score_weights(recipe: Recipe) -> dict[ScoreWeight, float]:
    """The recipe's scorer weights: its prompt type's defaults, with the user's overrides."""
    return {**DEFAULT_WEIGHTS[recipe.prompt_type], **(recipe.overrides.weights or {})}
