"""Unit tests for the baseline's pure rules: discover filters, pool quotas, disliked weights and
the exhausted backoff."""

from datetime import UTC, datetime, timedelta

import pytest

from curio.recipes import HardConstraints, TmdbEntity
from curio.repositories.catalogs import HistoryTitle
from curio.services.baseline import (
    discover_filters,
    disliked_weight,
    exhaustion_after_run,
    source_quotas,
)
from curio.settings import Settings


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


def _depletion_settings(**overrides: float) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://unused", **overrides)


def test_a_run_with_enough_new_titles_is_not_exhausted() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert exhaustion_after_run(3, 1, now=now, settings=_depletion_settings()) == (0, None)


def test_unproductive_runs_back_off_doubling_up_to_the_cap() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    settings = _depletion_settings(exhausted_backoff_hours=24, exhausted_backoff_max_hours=100)
    waits = []
    streak = 0
    for _ in range(4):
        streak, until = exhaustion_after_run(streak, 0, now=now, settings=settings)
        assert until is not None
        waits.append(until - now)
    assert streak == 4
    assert waits == [timedelta(hours=h) for h in (24, 48, 96, 100)]
    # A very long streak still stops at the cap.
    assert exhaustion_after_run(500, 0, now=now, settings=settings) == (
        501,
        now + timedelta(hours=100),
    )
