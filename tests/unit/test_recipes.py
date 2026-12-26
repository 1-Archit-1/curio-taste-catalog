"""Unit tests for the recipe schema and its rules (`curio.recipes`)."""

import pytest
from pydantic import ValidationError

from curio.recipes import (
    DEFAULT_POOL_SHARES,
    RECIPE_SCHEMA_VERSION,
    HardConstraints,
    Overrides,
    Recipe,
    blank_recipe,
    pool_shares,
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
