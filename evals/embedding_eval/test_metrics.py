"""Pure tests for `metrics` and `texts` on synthetic data."""

import numpy as np
import pytest

from evals.embedding_eval.metrics import (
    hit_rate_at_k,
    ndcg_at_k,
    overlap_at_k,
    recall_at_k,
    top_k,
)
from evals.embedding_eval.texts import VARIANTS, variant_text

# Unit vectors at 0, 10, 80 and 90 degrees: from row 0 the order is 1, 2, 3.
ANGLES = np.radians([0, 10, 80, 90])
DOCS = np.stack([np.cos(ANGLES), np.sin(ANGLES)], axis=1).astype(np.float32)


def test_top_k_orders_by_cosine():
    found = top_k(DOCS, DOCS[:1], 3, np.ones(4, dtype=bool))
    assert found.tolist() == [[0, 1, 2]]


def test_top_k_excludes_self_and_respects_mask():
    mask = np.array([True, True, False, True])
    found = top_k(DOCS, DOCS[:1], 3, mask, exclude_idx=[0])
    assert found.tolist() == [[1, 3]]


def test_top_k_handles_several_queries_and_no_exclusion_marker():
    found = top_k(DOCS, DOCS[[0, 3]], 2, np.ones(4, dtype=bool), exclude_idx=[-1, 3])
    assert found.tolist() == [[0, 1], [2, 1]]


def test_hit_rate_and_recall():
    neighbours = [5, 1, 9, 2, 7]
    assert hit_rate_at_k(neighbours, {1, 2, 3}, 5) == pytest.approx(2 / 5)
    assert hit_rate_at_k(neighbours, {1, 2, 3}, 2) == pytest.approx(1 / 2)
    assert recall_at_k(neighbours, {1, 2, 3}, 5) == pytest.approx(2 / 3)
    # Many relevant items: a full top-k of relevant ones is recall 1.
    assert recall_at_k([1, 2], set(range(1, 20)), 2) == 1.0
    assert recall_at_k([1, 2], set(), 2) == 0.0


def test_ndcg_perfect_and_worst():
    assert ndcg_at_k([2, 2, 1, 0], 4) == pytest.approx(1.0)
    assert ndcg_at_k([0, 0, 0], 3) == 0.0


def test_ndcg_uses_ideal_from_the_judged_pool():
    ranked = [1, 0]
    # A 2-grade title exists in the pool but was not retrieved, so the ideal is higher.
    assert ndcg_at_k(ranked, 2, [2, 1, 0]) < 1.0
    assert ndcg_at_k(ranked, 2, [1, 0]) == pytest.approx(1.0)
    expected = (1 / 1.0) / (2 / 1.0 + 1 / np.log2(3))
    assert ndcg_at_k(ranked, 2, [2, 1, 0]) == pytest.approx(expected)


def test_overlap_at_k():
    assert overlap_at_k([1, 2, 3, 4], [4, 3, 9, 8], 4) == pytest.approx(0.5)
    assert overlap_at_k([1, 2, 3, 4], [4, 3, 2, 1], 2) == 0.0


TITLE = {
    "key": "movie:1",
    "name": "Heat",
    "year": 1995,
    "genres": ["Crime", "Thriller"],
    "keywords": ["heist", "los angeles"],
    "directors": ["Michael Mann"],
    "description": "A crew of thieves meets a detective.",
}
PROFILES = {"movie:1": "Tense and elegiac."}


def test_variant_texts():
    assert variant_text(TITLE, "a_soup", PROFILES) == (
        "Genres: Crime, Thriller\nKeywords: heist, los angeles\nDirector: Michael Mann"
    )
    assert variant_text(TITLE, "c_profile", PROFILES) == "Tense and elegiac."
    assert variant_text(TITLE, "d_profile_genres", PROFILES) == (
        "Tense and elegiac.\nGenres: Crime, Thriller"
    )


def test_variant_text_omits_empty_parts():
    bare = {**TITLE, "genres": [], "keywords": [], "year": None}
    assert variant_text(bare, "a_soup", PROFILES) == "Director: Michael Mann"
    assert variant_text(bare, "d_profile_genres", PROFILES) == "Tense and elegiac."
    assert variant_text(bare, "b_soup_overview", PROFILES) == (
        "Heat\nDirector: Michael Mann\nA crew of thieves meets a detective."
    )


def test_e_soup_overview_is_soup_then_overview_without_name_or_year():
    assert variant_text(TITLE, "e_soup_overview", PROFILES) == (
        "Genres: Crime, Thriller\nKeywords: heist, los angeles\nDirector: Michael Mann\n"
        "A crew of thieves meets a detective."
    )
    bare = {**TITLE, "description": ""}
    assert variant_text(bare, "e_soup_overview", PROFILES) == variant_text(bare, "a_soup", PROFILES)


def test_b_soup_overview_matches_production_text():
    from types import SimpleNamespace

    from curio.services.media import embedding_text

    item = SimpleNamespace(
        name="Heat",
        year=1995,
        genres=["Crime", "Thriller"],
        keywords=["heist", "los angeles"],
        directors=["Michael Mann"],
        description="A crew of thieves meets a detective.",
    )
    assert variant_text(TITLE, "b_soup_overview", PROFILES) == embedding_text(item)
    assert variant_text(TITLE, "b_soup_overview", PROFILES).startswith("Heat (1995)\nGenres: ")


def test_unknown_variant_raises():
    assert len(VARIANTS) == 6
    with pytest.raises(ValueError):
        variant_text(TITLE, "e_nope", PROFILES)


def test_f_profile_soup_is_profile_then_soup_lines():
    soup = variant_text(TITLE, "a_soup", PROFILES)
    assert variant_text(TITLE, "f_profile_soup", PROFILES) == PROFILES[TITLE["key"]] + "\n" + soup
