"""The shared scorer and diversity pass (ADR 0008 §5, #7). Shared by the baseline and agent (#8).

`score_pool` gives every pool title a score built from four parts, weighted by the recipe's
prompt type (`recipes.score_weights`):

- **Prompt match**: closeness of the title's embedding to the mood text and to the nearest seed
  title, plus a small bonus for the share of the recipe's soft preferences it has.
- **Taste**: closeness to the user's few nearest favourites, each weighted by rating and how
  recently it was watched, minus closeness to the nearest anti-taste titles. Comparing against
  the nearest titles rather than one averaged taste vector means a user with two distinct tastes
  gets titles near each of them, not between them, and one disliked horror film only pushes down
  titles close to that film.
- **Rating**: an IMDb-style Bayesian weighted rating, `(v / (v + m)) * R + (m / (v + m)) * C`, so
  a high rating with few votes is pulled toward the prior mean `C`.
- **Popularity**: a penalty on `log(1 + popularity)`.

Each part is rescaled to 0..1 across the pool before weighting, so the weights compare like with
like whatever the raw ranges are (cosine similarities of this model sit in a narrow band). A part
that can't be computed (no mood text, seeds or soft preferences; no taste titles) drops out and its
weight with it.

`pick_diverse` then picks the row with MMR, trading score against similarity to titles already
picked, with caps per TMDB collection and per director.

Pure: numpy only, no database or HTTP. Embeddings are L2-normalized 768-d vectors (ADR 0011), so a
dot product is a cosine similarity. The numbers in `ScoringConfig` are settings (#11 tunes them).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from curio.recipes import ScoreWeight
from curio.settings import Settings

MediaKey = tuple[str, int]

# An unrated watch in My history counts like a 7/10 when weighting favourites.
UNRATED_FAVOURITE_RATING = 7.0


@dataclass(frozen=True)
class ScoringConfig:
    """Install-wide scorer and diversity numbers. Built from `Settings`; see the fields there."""

    taste_neighbours: int = 3
    recency_half_life_days: float = 730.0
    recency_floor: float = 0.3
    anti_taste_factor: float = 0.5
    soft_preference_share: float = 0.25
    rating_prior_mean: Mapping[str, float] = field(
        default_factory=lambda: {"movie": 6.5, "series": 6.5}
    )
    rating_prior_votes: Mapping[str, int] = field(
        default_factory=lambda: {"movie": 200, "series": 100}
    )
    mmr_lambda: float = 0.7
    max_per_collection: int = 2
    max_per_director: int = 3

    @classmethod
    def from_settings(cls, settings: Settings) -> "ScoringConfig":
        return cls(
            taste_neighbours=settings.scorer_taste_neighbours,
            recency_half_life_days=settings.scorer_recency_half_life_days,
            recency_floor=settings.scorer_recency_floor,
            anti_taste_factor=settings.scorer_anti_taste_factor,
            soft_preference_share=settings.scorer_soft_preference_share,
            rating_prior_mean={
                "movie": settings.scorer_rating_prior_mean_movie,
                "series": settings.scorer_rating_prior_mean_series,
            },
            rating_prior_votes={
                "movie": settings.scorer_rating_prior_votes_movie,
                "series": settings.scorer_rating_prior_votes_series,
            },
            mmr_lambda=settings.diversity_mmr_lambda,
            max_per_collection=settings.diversity_max_per_collection,
            max_per_director=settings.diversity_max_per_director,
        )


@dataclass(frozen=True)
class PoolTitle:
    """A hydrated, embedded title in the pool. `key` is `(media_type, tmdb_id)`."""

    key: MediaKey
    embedding: Sequence[float]
    rating: float | None = None
    vote_count: int | None = None
    popularity: float | None = None
    genre_ids: Sequence[int] = ()
    keyword_ids: Sequence[int] = ()
    # Cast and directors (creators for series), for soft people preferences.
    people: Sequence[str] = ()
    directors: Sequence[str] = ()
    collection_id: int | None = None


@dataclass(frozen=True)
class TasteTitle:
    """A title from the user's history used for taste or anti-taste, with its weight (0..1]."""

    embedding: Sequence[float]
    weight: float = 1.0


@dataclass(frozen=True)
class PromptQuery:
    """The prompt side of the score: embedded mood text and seeds, and the soft preferences."""

    mood: Sequence[float] | None = None
    seeds: Sequence[Sequence[float]] = ()
    genre_ids: frozenset[int] = frozenset()
    keyword_ids: frozenset[int] = frozenset()
    # Compared case-insensitively with `PoolTitle.people`.
    people: frozenset[str] = frozenset()

    @property
    def soft_count(self) -> int:
        return len(self.genre_ids) + len(self.keyword_ids) + len(self.people)


@dataclass(frozen=True)
class Score:
    """A pool title's score and its parts (each 0..1 across the pool, None when not computed)."""

    key: MediaKey
    total: float
    prompt_match: float | None
    taste: float | None
    rating: float
    popularity: float


def favourite_weight(
    rating: float | None,
    watched_at: datetime | None,
    *,
    now: datetime,
    config: ScoringConfig,
) -> float:
    """Weight of a liked title: its rating (0-10) over 10, times a recency factor.

    The recency factor halves every `recency_half_life_days` and never drops below
    `recency_floor`, so a favourite from years ago still counts. A watch with no date gets the
    factor of one half-life ago.
    """
    rating_part = (UNRATED_FAVOURITE_RATING if rating is None else rating) / 10.0
    if watched_at is None:
        recency = 0.5
    else:
        age_days = max(0.0, (now - watched_at).total_seconds() / 86400.0)
        recency = 0.5 ** (age_days / config.recency_half_life_days)
    return max(0.0, rating_part) * max(config.recency_floor, recency)


def bayesian_rating(
    rating: float | None, vote_count: int | None, *, prior_mean: float, prior_votes: int
) -> float:
    """`(v / (v + m)) * R + (m / (v + m)) * C`. A title with no rating or votes gets `C`."""
    votes = max(0, vote_count or 0)
    if rating is None or votes == 0:
        return prior_mean
    return (votes * rating + prior_votes * prior_mean) / (votes + prior_votes)


def _matrix(vectors: Sequence[Sequence[float]]) -> np.ndarray:
    if not vectors:
        return np.zeros((0, 0), dtype=np.float32)
    return np.asarray([np.asarray(v, dtype=np.float32) for v in vectors])


def _rescale(values: np.ndarray) -> np.ndarray:
    """Min-max to 0..1. A part with no spread across the pool tells titles nothing: all zero."""
    if values.size == 0:
        return values
    low, high = float(values.min()), float(values.max())
    if high - low < 1e-9:
        return np.zeros_like(values)
    return (values - low) / (high - low)


def nearest_similarity(
    pool: np.ndarray, references: np.ndarray, weights: np.ndarray, *, neighbours: int
) -> np.ndarray:
    """For each pool row: the mean of its `neighbours` highest weighted similarities.

    Similarity to a reference is its cosine times the reference's weight, so a title close to a
    recent 10/10 favourite beats one equally close to an old 6/10. When there are fewer
    references than `neighbours`, all of them are used.
    """
    if pool.shape[0] == 0 or references.shape[0] == 0:
        return np.zeros(pool.shape[0], dtype=np.float32)
    weighted = (pool @ references.T) * weights[np.newaxis, :]
    k = min(neighbours, references.shape[0])
    top = np.partition(weighted, weighted.shape[1] - k, axis=1)[:, -k:]
    return top.mean(axis=1)


def _soft_share(title: PoolTitle, query: PromptQuery) -> float:
    matched = (
        len(query.genre_ids.intersection(title.genre_ids))
        + len(query.keyword_ids.intersection(title.keyword_ids))
        + len(query.people.intersection(p.casefold() for p in title.people))
    )
    return matched / query.soft_count


def _prompt_parts(
    pool: Sequence[PoolTitle], embeddings: np.ndarray, query: PromptQuery, config: ScoringConfig
) -> np.ndarray | None:
    """Prompt match: a weighted mean of its mood, seed and soft parts, or None if none applies.

    Mood and seeds count 1 each when present; the soft-preference share counts
    `config.soft_preference_share`, so it nudges the order rather than leading it.
    """
    parts: list[tuple[float, np.ndarray]] = []
    if query.mood is not None:
        parts.append((1.0, _rescale(embeddings @ np.asarray(query.mood, dtype=np.float32))))
    if query.seeds:
        seeds = _matrix(query.seeds)
        parts.append((1.0, _rescale((embeddings @ seeds.T).max(axis=1))))
    if query.soft_count and config.soft_preference_share > 0:
        soft = np.asarray([_soft_share(t, query) for t in pool], dtype=np.float32)
        parts.append((config.soft_preference_share, soft))
    if not parts:
        return None
    total_weight = sum(w for w, _ in parts)
    return sum(w * values for w, values in parts) / total_weight


def score_pool(
    pool: Sequence[PoolTitle],
    *,
    query: PromptQuery,
    liked: Sequence[TasteTitle],
    disliked: Sequence[TasteTitle],
    weights: Mapping[ScoreWeight, float],
    config: ScoringConfig,
) -> list[Score]:
    """Score every pool title. Returns scores sorted best first (ties by key, for stability)."""
    if not pool:
        return []
    embeddings = _matrix([t.embedding for t in pool])

    prompt = _prompt_parts(pool, embeddings, query, config)

    taste: np.ndarray | None = None
    if liked:
        liked_vectors = _matrix([t.embedding for t in liked])
        liked_weights = np.asarray([t.weight for t in liked], dtype=np.float32)
        raw = nearest_similarity(
            embeddings, liked_vectors, liked_weights, neighbours=config.taste_neighbours
        )
        if disliked:
            disliked_vectors = _matrix([t.embedding for t in disliked])
            disliked_weights = np.asarray([t.weight for t in disliked], dtype=np.float32)
            raw = raw - config.anti_taste_factor * nearest_similarity(
                embeddings,
                disliked_vectors,
                disliked_weights,
                neighbours=config.taste_neighbours,
            )
        taste = _rescale(raw)

    rating = _rescale(
        np.asarray(
            [
                bayesian_rating(
                    t.rating,
                    t.vote_count,
                    prior_mean=config.rating_prior_mean[t.key[0]],
                    prior_votes=config.rating_prior_votes[t.key[0]],
                )
                for t in pool
            ],
            dtype=np.float32,
        )
    )
    popularity = _rescale(
        np.log1p(np.asarray([max(0.0, t.popularity or 0.0) for t in pool], dtype=np.float32))
    )

    w_prompt = weights.get("prompt_match", 0.0) if prompt is not None else 0.0
    w_taste = weights.get("taste", 0.0) if taste is not None else 0.0
    w_rating = weights.get("rating", 0.0)
    w_popularity = weights.get("popularity", 0.0)
    total_weight = w_prompt + w_taste + w_rating + w_popularity
    totals = w_rating * rating - w_popularity * popularity
    if prompt is not None:
        totals = totals + w_prompt * prompt
    if taste is not None:
        totals = totals + w_taste * taste
    if total_weight > 0:
        totals = totals / total_weight

    scores = [
        Score(
            key=t.key,
            total=float(totals[i]),
            prompt_match=None if prompt is None else float(prompt[i]),
            taste=None if taste is None else float(taste[i]),
            rating=float(rating[i]),
            popularity=float(popularity[i]),
        )
        for i, t in enumerate(pool)
    ]
    scores.sort(key=lambda s: (-s.total, s.key))
    return scores


def pick_diverse(
    pool: Sequence[PoolTitle],
    scores: Sequence[Score],
    *,
    limit: int,
    config: ScoringConfig,
    exempt_collections: frozenset[int] = frozenset(),
    exempt_directors: frozenset[str] = frozenset(),
) -> list[MediaKey]:
    """Pick up to `limit` titles with MMR and per-collection and per-director caps.

    Each pick maximises `λ * score - (1 - λ) * (highest similarity to a title already picked)`,
    with scores rescaled to 0..1 first so the two sides are comparable. A title is skipped while
    its collection already has `max_per_collection` picks, or any of its directors has
    `max_per_director`. Collections in `exempt_collections` (the seeds' own) and directors in
    `exempt_directors` (the recipe's preferred people, compared case-insensitively) have no cap,
    since the prompt asked for them. If the caps leave fewer than `limit` eligible titles, the
    row is short.
    """
    by_key = {t.key: t for t in pool}
    ranked = [s for s in scores if s.key in by_key]
    if limit <= 0 or not ranked:
        return []
    titles = [by_key[s.key] for s in ranked]
    embeddings = _matrix([t.embedding for t in titles])
    relevance = _rescale(np.asarray([s.total for s in ranked], dtype=np.float32))
    exempt_people = {d.casefold() for d in exempt_directors}

    picked: list[int] = []
    available = np.ones(len(titles), dtype=bool)
    # Highest similarity of each title to anything picked so far.
    closest = np.full(len(titles), -np.inf, dtype=np.float32)
    per_collection: dict[int, int] = {}
    per_director: dict[str, int] = {}

    def capped(title: PoolTitle) -> bool:
        cid = title.collection_id
        if (
            cid is not None
            and cid not in exempt_collections
            and per_collection.get(cid, 0) >= config.max_per_collection
        ):
            return True
        return any(
            d.casefold() not in exempt_people
            and per_director.get(d.casefold(), 0) >= config.max_per_director
            for d in title.directors
        )

    while len(picked) < limit:
        if picked:
            mmr = config.mmr_lambda * relevance - (1 - config.mmr_lambda) * closest
        else:
            mmr = relevance.copy()
        mmr[~available] = -np.inf
        choice = None
        # Best MMR first; ties go to the better-ranked title (stable argsort over `ranked`).
        for index in np.argsort(-mmr, kind="stable"):
            if not np.isfinite(mmr[index]):
                break
            if capped(titles[index]):
                available[index] = False
                continue
            choice = int(index)
            break
        if choice is None:
            break
        picked.append(choice)
        available[choice] = False
        title = titles[choice]
        if title.collection_id is not None:
            per_collection[title.collection_id] = per_collection.get(title.collection_id, 0) + 1
        for director in {d.casefold() for d in title.directors}:
            per_director[director] = per_director.get(director, 0) + 1
        closest = np.maximum(closest, embeddings @ embeddings[choice])
    return [titles[i].key for i in picked]
