"""Unit tests for the baseline's pure rules: discover filters, pool quotas, disliked weights."""

import pytest

from curio.recipes import HardConstraints, TmdbEntity
from curio.repositories.catalogs import HistoryTitle
from curio.services.baseline import discover_filters, disliked_weight, source_quotas


def test_no_hard_constraints_means_no_discover_query() -> None:
    assert discover_filters(HardConstraints(), "movie") == {}


def test_discover_filters_match_the_hard_constraint_rules() -> None:
    hard = HardConstraints(
        required_genres=[TmdbEntity(id=27, name="Horror"), TmdbEntity(id=53, name="Thriller")],
        excluded_genres=[TmdbEntity(id=35, name="Comedy")],
        required_keywords=[TmdbEntity(id=1, name="a"), TmdbEntity(id=2, name="b")],
        year_from=1990,
        year_to=1999,
        original_language="ko",
        runtime_max=100,
    )
    assert discover_filters(hard, "movie") == {
        "with_genres": "27,53",  # every genre
        "without_genres": "35",
        "with_keywords": "1|2",  # any keyword
        "primary_release_date.gte": "1990-01-01",
        "primary_release_date.lte": "1999-12-31",
        "with_original_language": "ko",
        "with_runtime.lte": 100,
        "sort_by": "popularity.desc",
    }
    assert "first_air_date.gte" in discover_filters(hard, "series")


def test_a_popularity_ceiling_sorts_by_rating_among_titles_with_votes() -> None:
    filters = discover_filters(HardConstraints(max_popularity=15.0), "movie")
    assert filters == {"sort_by": "vote_average.desc", "vote_count.gte": 20}
    filters = discover_filters(HardConstraints(max_popularity=15.0, min_vote_count=50), "movie")
    assert filters["vote_count.gte"] == 50


def test_quotas_give_missing_sources_shares_to_the_others() -> None:
    shares = {"recipe": 0.5, "taste_recs": 0.3, "pick_list": 0.1, "inspiration": 0.1}
    assert source_quotas(shares, {"recipe", "taste_recs"}, 200) == {
        "recipe": 125,
        "taste_recs": 75,
    }
    assert source_quotas(shares, set(), 200) == {}


@pytest.mark.parametrize(
    ("reason", "rating", "weight"),
    [
        ("not_for_me", None, 1.0),
        ("dropped_series", 7.0, 1.0),
        ("low_rating", 5.0, 0.5),
        ("low_rating", 0.0, 1.0),
        ("low_rating", 2.5, 0.75),
    ],
)
def test_disliked_weight(reason, rating, weight) -> None:
    title = HistoryTitle(tmdb_id=1, rating=rating, watched_at=None, reason=reason)
    assert disliked_weight(title) == pytest.approx(weight)
