"""Unit tests for the shared scorer and diversity pass (`curio.services.scoring`)."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from curio.recipes import DEFAULT_WEIGHTS
from curio.services.scoring import (
    PoolTitle,
    PromptQuery,
    Score,
    ScoringConfig,
    TasteTitle,
    bayesian_rating,
    favourite_weight,
    pick_diverse,
    score_pool,
)

DIMS = 768
CONFIG = ScoringConfig()
NOW = datetime(2027, 1, 1, tzinfo=UTC)
# Weights that isolate one part of the score.
TASTE_ONLY = {"prompt_match": 0.0, "taste": 1.0, "rating": 0.0, "popularity": 0.0}
PROMPT_ONLY = {"prompt_match": 1.0, "taste": 0.0, "rating": 0.0, "popularity": 0.0}


def axis(i: int) -> np.ndarray:
    v = np.zeros(DIMS, dtype=np.float32)
    v[i] = 1.0
    return v


def mix(*parts: tuple[float, np.ndarray]) -> list[float]:
    """An L2-normalized weighted sum of vectors, like the model's embeddings."""
    v = sum(w * p for w, p in parts)
    return list(v / np.linalg.norm(v))


HORROR, ROMCOM, DOCS, NOISE = axis(0), axis(1), axis(2), axis(3)


def title(tmdb_id: int, embedding: list[float], **fields) -> PoolTitle:
    return PoolTitle(key=("movie", tmdb_id), embedding=embedding, **fields)


def order(scores) -> list[int]:
    return [s.key[1] for s in scores]


# Rating confidence


def test_bayesian_rating_follows_the_imdb_formula() -> None:
    # (v / (v + m)) * R + (m / (v + m)) * C with v = 300, m = 200, R = 8, C = 6.5.
    assert bayesian_rating(8.0, 300, prior_mean=6.5, prior_votes=200) == pytest.approx(7.4)


@pytest.mark.parametrize(("rating", "votes"), [(None, 500), (9.0, 0), (9.0, None)])
def test_bayesian_rating_without_a_rating_or_votes_is_the_prior(rating, votes) -> None:
    assert bayesian_rating(rating, votes, prior_mean=6.5, prior_votes=200) == 6.5


def test_a_well_voted_title_beats_a_higher_rating_with_few_votes() -> None:
    pool = [
        title(1, mix((1, HORROR)), rating=9.5, vote_count=12),
        title(2, mix((1, HORROR)), rating=8.0, vote_count=50_000),
    ]
    rating_only = {"prompt_match": 0.0, "taste": 0.0, "rating": 1.0, "popularity": 0.0}
    scores = score_pool(
        pool, query=PromptQuery(), liked=[], disliked=[], weights=rating_only, config=CONFIG
    )
    assert order(scores) == [2, 1]


def test_rating_priors_are_per_media_type() -> None:
    config = ScoringConfig(
        rating_prior_mean={"movie": 6.5, "series": 6.5},
        rating_prior_votes={"movie": 10_000, "series": 1},
    )
    pool = [
        PoolTitle(key=("movie", 1), embedding=mix((1, HORROR)), rating=9.0, vote_count=100),
        PoolTitle(key=("series", 1), embedding=mix((1, HORROR)), rating=8.0, vote_count=100),
    ]
    rating_only = {"prompt_match": 0.0, "taste": 0.0, "rating": 1.0, "popularity": 0.0}
    scores = score_pool(
        pool, query=PromptQuery(), liked=[], disliked=[], weights=rating_only, config=config
    )
    # The movie's 9.0 is pulled almost to 6.5 by its 10,000-vote threshold; the series' isn't.
    assert scores[0].key == ("series", 1)


# Favourite weights


def test_favourite_weight_halves_each_half_life_down_to_the_floor() -> None:
    config = ScoringConfig(recency_half_life_days=365, recency_floor=0.2)
    fresh = favourite_weight(10.0, NOW, now=NOW, config=config)
    one_year = favourite_weight(10.0, NOW - timedelta(days=365), now=NOW, config=config)
    ten_years = favourite_weight(10.0, NOW - timedelta(days=3650), now=NOW, config=config)
    assert fresh == pytest.approx(1.0)
    assert one_year == pytest.approx(0.5)
    assert ten_years == pytest.approx(0.2)


def test_favourite_weight_scales_with_rating_and_treats_unrated_as_seven() -> None:
    assert favourite_weight(6.0, NOW, now=NOW, config=CONFIG) == pytest.approx(0.6)
    assert favourite_weight(None, NOW, now=NOW, config=CONFIG) == pytest.approx(0.7)
    # No date: as if watched one half-life ago.
    assert favourite_weight(10.0, None, now=NOW, config=CONFIG) == pytest.approx(0.5)


# Taste


def test_two_distinct_tastes_get_titles_near_each_not_between_them() -> None:
    liked = [
        TasteTitle(mix((1, HORROR), (0.1, NOISE))),
        TasteTitle(mix((1, HORROR), (-0.1, NOISE))),
        TasteTitle(mix((1, HORROR), (0.1, DOCS))),
        TasteTitle(mix((1, ROMCOM), (0.1, NOISE))),
        TasteTitle(mix((1, ROMCOM), (-0.1, NOISE))),
        TasteTitle(mix((1, ROMCOM), (0.1, DOCS))),
    ]
    pool = [
        title(1, mix((1, HORROR), (0.2, DOCS))),
        title(2, mix((1, ROMCOM), (0.2, DOCS))),
        title(3, mix((1, HORROR), (1, ROMCOM))),  # halfway between the two tastes
        title(4, mix((1, DOCS))),
    ]
    scores = score_pool(
        pool, query=PromptQuery(), liked=liked, disliked=[], weights=TASTE_ONLY, config=CONFIG
    )
    assert set(order(scores)[:2]) == {1, 2}
    assert order(scores)[2:] == [3, 4]

    # One averaged taste vector would rank the in-between title first: that's what this avoids.
    average = np.mean([np.asarray(t.embedding) for t in liked], axis=0)
    by_average = sorted(pool, key=lambda t: -float(np.asarray(t.embedding) @ average))
    assert by_average[0].key == ("movie", 3)


def test_favourite_weights_prefer_titles_near_strong_recent_favourites() -> None:
    liked = [TasteTitle(mix((1, HORROR)), weight=1.0), TasteTitle(mix((1, ROMCOM)), weight=0.3)]
    pool = [title(1, mix((1, ROMCOM))), title(2, mix((1, HORROR)))]
    config = ScoringConfig(taste_neighbours=1)
    scores = score_pool(
        pool, query=PromptQuery(), liked=liked, disliked=[], weights=TASTE_ONLY, config=config
    )
    assert order(scores) == [2, 1]


def test_anti_taste_pushes_down_titles_near_the_disliked_title_not_the_genre() -> None:
    liked = [
        TasteTitle(mix((1, HORROR), (0.2, NOISE))),
        TasteTitle(mix((1, HORROR), (-0.2, NOISE))),
        TasteTitle(mix((1, HORROR), (0.2, DOCS))),
    ]
    # One bad horror film, with its own distinct flavour.
    bad = axis(10)
    disliked = [TasteTitle(mix((1, HORROR), (1.5, bad)))]
    pool = [
        title(1, mix((1, HORROR), (1.5, bad))),  # close to the disliked film
        title(2, mix((1, HORROR), (0.3, DOCS))),  # other horror
        title(3, mix((1, ROMCOM))),  # not horror at all
    ]
    without = score_pool(
        pool, query=PromptQuery(), liked=liked, disliked=[], weights=TASTE_ONLY, config=CONFIG
    )
    with_anti = score_pool(
        pool,
        query=PromptQuery(),
        liked=liked,
        disliked=disliked,
        weights=TASTE_ONLY,
        config=CONFIG,
    )
    rank_without = {s.key[1]: i for i, s in enumerate(without)}
    rank_with = {s.key[1]: i for i, s in enumerate(with_anti)}
    assert rank_with[1] > rank_with[2]  # the near-copy of the disliked film drops below
    assert rank_with[2] < rank_with[3]  # other horror still beats non-horror
    assert rank_without[2] < rank_without[3]


def test_no_taste_titles_drops_the_taste_part() -> None:
    pool = [title(1, mix((1, HORROR))), title(2, mix((1, ROMCOM)))]
    scores = score_pool(
        pool,
        query=PromptQuery(),
        liked=[],
        disliked=[],
        weights=DEFAULT_WEIGHTS["taste_led"],
        config=CONFIG,
    )
    assert all(s.taste is None and s.prompt_match is None for s in scores)


# Prompt match


def test_mood_text_orders_by_closeness() -> None:
    pool = [
        title(1, mix((1, ROMCOM))),
        title(2, mix((1, HORROR), (0.5, ROMCOM))),
        title(3, mix((1, HORROR))),
    ]
    query = PromptQuery(mood=mix((1, HORROR)))
    scores = score_pool(
        pool, query=query, liked=[], disliked=[], weights=PROMPT_ONLY, config=CONFIG
    )
    assert order(scores) == [3, 2, 1]


def test_seed_similarity_uses_the_nearest_seed() -> None:
    pool = [title(1, mix((1, DOCS))), title(2, mix((1, ROMCOM))), title(3, mix((1, HORROR)))]
    query = PromptQuery(seeds=[mix((1, HORROR)), mix((1, ROMCOM))])
    scores = score_pool(
        pool, query=query, liked=[], disliked=[], weights=PROMPT_ONLY, config=CONFIG
    )
    assert order(scores)[-1] == 1


def test_soft_preferences_lift_a_close_title_but_do_not_rescue_an_off_mood_one() -> None:
    query = PromptQuery(
        mood=mix((1, HORROR)),
        keyword_ids=frozenset({9}),
        people=frozenset({"denis villeneuve"}),
    )
    pool = [
        title(1, mix((1, HORROR), (0.5, DOCS))),
        title(2, mix((1, HORROR), (0.5, DOCS)), keyword_ids=[9], people=["Denis Villeneuve"]),
        title(3, mix((1, ROMCOM)), keyword_ids=[9], people=["Denis Villeneuve"]),
        title(4, mix((1, HORROR))),
    ]
    scores = score_pool(
        pool, query=query, liked=[], disliked=[], weights=PROMPT_ONLY, config=CONFIG
    )
    ranks = order(scores)
    # Title 2 has the same mood match as title 1, plus every soft preference.
    assert ranks.index(2) < ranks.index(1)
    # Title 3 has every soft preference but the wrong mood: it stays last.
    assert ranks[-1] == 3


# Popularity


def test_popularity_penalty_follows_the_prompt_type() -> None:
    pool = [
        title(1, mix((1, HORROR)), rating=7.0, vote_count=1000, popularity=500.0),
        title(2, mix((1, HORROR)), rating=7.0, vote_count=1000, popularity=3.0),
    ]
    taste_led = score_pool(
        pool,
        query=PromptQuery(),
        liked=[],
        disliked=[],
        weights=DEFAULT_WEIGHTS["taste_led"],
        config=CONFIG,
    )
    topic = score_pool(
        pool,
        query=PromptQuery(),
        liked=[],
        disliked=[],
        weights=DEFAULT_WEIGHTS["topic"],
        config=CONFIG,
    )
    assert order(taste_led) == [2, 1]
    assert taste_led[0].total > taste_led[1].total
    # Topic prompts have no popularity penalty: the two titles tie.
    assert topic[0].total == pytest.approx(topic[1].total)


def test_scores_are_sorted_best_first_with_stable_ties() -> None:
    pool = [title(i, mix((1, HORROR))) for i in (5, 3, 4)]
    scores = score_pool(
        pool, query=PromptQuery(), liked=[], disliked=[], weights=TASTE_ONLY, config=CONFIG
    )
    assert order(scores) == [3, 4, 5]
    assert (
        score_pool([], query=PromptQuery(), liked=[], disliked=[], weights={}, config=CONFIG) == []
    )


# Diversity pass


def scored(pool: list[PoolTitle]):
    """Scores that keep the pool's order: earlier titles score higher."""
    return score_pool(
        [
            PoolTitle(
                key=t.key,
                embedding=t.embedding,
                rating=10.0 - i * 0.01,
                vote_count=1_000_000,
                collection_id=t.collection_id,
                directors=t.directors,
            )
            for i, t in enumerate(pool)
        ],
        query=PromptQuery(),
        liked=[],
        disliked=[],
        weights={"rating": 1.0},
        config=CONFIG,
    )


def distinct(i: int) -> list[float]:
    """Embeddings far from each other, so MMR doesn't reorder on similarity alone."""
    return mix((1, axis(100 + i)))


def test_diversity_caps_titles_per_collection() -> None:
    pool = [title(i, distinct(i), collection_id=7) for i in range(4)] + [title(9, distinct(9))]
    picked = pick_diverse(pool, scored(pool), limit=5, config=CONFIG)
    assert [k[1] for k in picked] == [0, 1, 9]


def test_diversity_caps_titles_per_director_across_co_directors() -> None:
    pool = [
        title(0, distinct(0), directors=["A"]),
        title(1, distinct(1), directors=["a", "B"]),  # names compare case-insensitively
        title(2, distinct(2), directors=["A"]),
        title(3, distinct(3), directors=["A"]),
        title(4, distinct(4), directors=["B"]),
    ]
    picked = pick_diverse(pool, scored(pool), limit=5, config=CONFIG)
    assert [k[1] for k in picked] == [0, 1, 2, 4]


def test_diversity_exempts_seed_collections_and_preferred_directors() -> None:
    pool = [
        title(i, distinct(i), collection_id=7, directors=["Denis Villeneuve"]) for i in range(5)
    ]
    picked = pick_diverse(
        pool,
        scored(pool),
        limit=5,
        config=CONFIG,
        exempt_collections=frozenset({7}),
        exempt_directors=frozenset({"denis villeneuve"}),
    )
    assert len(picked) == 5


def test_diversity_mmr_prefers_a_different_title_over_a_near_duplicate() -> None:
    pool = [
        title(0, mix((1, HORROR))),
        title(1, mix((1, HORROR), (0.05, NOISE))),  # nearly the same as title 0
        title(2, mix((1, ROMCOM))),
    ]
    # Close scores near the top of a larger pool, as in a real run.
    filler = [title(10 + i, distinct(i)) for i in range(5)]
    totals = {0: 1.0, 1: 0.98, 2: 0.95}
    scores = [Score(t.key, totals.get(t.key[1], 0.0), None, None, 0.0, 0.0) for t in pool + filler]
    picked = pick_diverse(pool + filler, scores, limit=2, config=CONFIG)
    assert [k[1] for k in picked] == [0, 2]
    # With λ = 1 the pass is score only.
    picked = pick_diverse(pool + filler, scores, limit=2, config=ScoringConfig(mmr_lambda=1.0))
    assert [k[1] for k in picked] == [0, 1]


def test_diversity_respects_the_limit_and_empty_input() -> None:
    pool = [title(i, distinct(i)) for i in range(10)]
    assert len(pick_diverse(pool, scored(pool), limit=3, config=CONFIG)) == 3
    assert pick_diverse([], [], limit=50, config=CONFIG) == []
    assert pick_diverse(pool, scored(pool), limit=0, config=CONFIG) == []
