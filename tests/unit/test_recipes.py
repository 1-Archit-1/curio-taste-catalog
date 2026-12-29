"""Unit tests for the recipe schema and its rules (`curio.recipes`)."""

from dataclasses import dataclass, field

import pytest
from pydantic import ValidationError

from curio.recipes import (
    DEFAULT_POOL_SHARES,
    DEFAULT_WEIGHTS,
    RECIPE_SCHEMA_VERSION,
    HardConstraints,
    Overrides,
    Recipe,
    blank_recipe,
    passes_hard_constraints,
    pool_shares,
    score_weights,
)

HORROR = {"id": 27, "name": "Horror"}


def test_blank_recipe_is_taste_led_with_no_constraints() -> None:
    recipe = blank_recipe()
    assert recipe.schema_version == RECIPE_SCHEMA_VERSION
    assert recipe.prompt_type == "taste_led"
    assert recipe.seeds == []
    assert recipe.hard == HardConstraints()
    assert recipe.soft.mood_text is None
    assert recipe.overrides == Overrides()


def test_recipe_round_trips_through_json() -> None:
    recipe = Recipe.model_validate(
        {
            "prompt_type": "like_title",
            "seeds": [
                {
                    "query": "Bodies Bodies Bodies",
                    "match": {
                        "media_type": "movie",
                        "tmdb_id": 13,
                        "name": "Bodies Bodies Bodies",
                        "year": 2022,
                    },
                    "alternatives": [
                        {"media_type": "movie", "tmdb_id": 14, "name": "Bodies", "year": 2004}
                    ],
                }
            ],
            "hard": {"excluded_genres": [HORROR], "year_from": 1990, "year_to": 1999},
            "soft": {"mood_text": "satirical whodunit"},
            "warnings": [{"kind": "keyword", "name": "gen z"}],
        }
    )
    assert Recipe.model_validate(recipe.model_dump(mode="json")) == recipe


@pytest.mark.parametrize(
    "hard",
    [
        {"year_from": 2000, "year_to": 1990},
        {"runtime_min": 120, "runtime_max": 90},
        {"required_genres": [HORROR], "excluded_genres": [HORROR]},
        {
            "required_keywords": [{"id": 1, "name": "x"}],
            "excluded_keywords": [{"id": 1, "name": "x"}],
        },
        {"original_language": "Korean"},
        {"original_language": "KO"},
        {"min_vote_count": -1},
        {"max_popularity": 0},
        {"required_genres": [{"id": 0, "name": "Nothing"}]},
    ],
)
def test_inconsistent_hard_constraints_are_rejected(hard: dict) -> None:
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "topic", "hard": hard})


def test_unknown_fields_and_versions_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "topic", "vibe": "cozy"})
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "topic", "schema_version": 2})
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "vibes"})


def test_mood_text_is_capped() -> None:
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "mood", "soft": {"mood_text": "x" * 201}})
    with pytest.raises(ValidationError):
        Recipe.model_validate({"prompt_type": "mood", "soft": {"mood_text": ""}})


def test_default_pool_shares_cover_every_prompt_type_and_sum_to_one() -> None:
    assert set(DEFAULT_POOL_SHARES) == {"like_title", "topic", "mood", "taste_led", "mixed"}
    for shares in DEFAULT_POOL_SHARES.values():
        assert sum(shares.values()) == pytest.approx(1.0)
        # Each default is itself a valid override.
        Overrides(pool_shares=shares)


def test_pool_shares_use_the_override_when_set() -> None:
    recipe = Recipe(prompt_type="topic")
    assert pool_shares(recipe) == DEFAULT_POOL_SHARES["topic"]
    override = {"recipe": 1.0}
    recipe = Recipe(prompt_type="topic", overrides=Overrides(pool_shares=override))
    assert pool_shares(recipe) == override


def test_default_weights_cover_every_prompt_type_and_are_valid_overrides() -> None:
    assert set(DEFAULT_WEIGHTS) == set(DEFAULT_POOL_SHARES)
    for weights in DEFAULT_WEIGHTS.values():
        assert set(weights) == {"prompt_match", "taste", "rating", "popularity"}
        Overrides(weights=weights)
    # Hidden-gems style taste-led rows penalize popularity; topic rows don't.
    assert DEFAULT_WEIGHTS["taste_led"]["popularity"] > DEFAULT_WEIGHTS["topic"]["popularity"] == 0


def test_score_weights_replace_only_the_overridden_weights() -> None:
    recipe = Recipe(prompt_type="mood", overrides=Overrides(weights={"taste": 0.9}))
    assert score_weights(recipe) == {**DEFAULT_WEIGHTS["mood"], "taste": 0.9}
    assert score_weights(Recipe(prompt_type="mood")) == DEFAULT_WEIGHTS["mood"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"pool_shares": {"recipe": 0.5, "taste_recs": 0.4}},
        {"pool_shares": {"recipe": 1.5, "taste_recs": -0.5}},
        {"pool_shares": {"cache": 1.0}},
        {"weights": {"taste": -1.0}},
        {"weights": {"novelty": 1.0}},
    ],
)
def test_invalid_overrides_are_rejected(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        Overrides.model_validate(overrides)


@dataclass
class _Title:
    genre_ids: list[int] = field(default_factory=lambda: [27])
    keyword_ids: list[int] = field(default_factory=lambda: [1, 2])
    year: int | None = 2005
    original_language: str | None = "en"
    runtime: int | None = 95
    vote_count: int | None = 300
    popularity: float | None = 10.0


def _hard(**fields) -> HardConstraints:
    return HardConstraints.model_validate(fields)


@pytest.mark.parametrize(
    ("hard", "title", "passes"),
    [
        ({}, {}, True),
        ({"required_genres": [HORROR, {"id": 53, "name": "Thriller"}]}, {}, False),  # needs every
        ({"required_keywords": [{"id": 2, "name": "b"}, {"id": 9, "name": "z"}]}, {}, True),
        ({"required_keywords": [{"id": 9, "name": "z"}]}, {}, False),  # needs at least one
        ({"excluded_genres": [HORROR]}, {}, False),
        ({"excluded_keywords": [{"id": 1, "name": "a"}]}, {}, False),
        ({"year_from": 2000, "year_to": 2009}, {}, True),
        ({"year_to": 1999}, {}, False),
        ({"year_from": 2000}, {"year": None}, False),  # unknown facts can't pass a bound
        ({"original_language": "ko"}, {}, False),
        ({"runtime_max": 90}, {}, False),
        ({"runtime_min": 60}, {"runtime": None}, False),
        ({"min_vote_count": 500}, {}, False),
        ({"min_vote_count": 50}, {"vote_count": None}, False),
        ({"max_popularity": 5.0}, {}, False),
        ({"max_popularity": 5.0}, {"popularity": None}, True),  # TMDB omits it for obscure titles
    ],
)
def test_passes_hard_constraints(hard, title, passes) -> None:
    assert passes_hard_constraints(_hard(**hard), _Title(**title)) is passes
