"""Preset recipes (ADR 0008, #23): rename `criteria` to `prompt`, store recipes, link a pick list.

- `catalog_presets.criteria` becomes `prompt`, capped at 300 characters. Blank prompts become NULL,
  and longer ones are cut to 300 so the check can be added.
- `recipe` (JSON), `recipe_status`, `recipe_error` and `recipe_edited` hold the compiled recipe.
  Presets with a blank prompt get the ready `taste_led` recipe, which needs no LLM. Presets with a
  prompt stay uncompiled (no recipe, no status) until the user compiles them.
- `pick_list_source_id` links one of the user's Pick list subscriptions. Unsubscribing clears it.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-27

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROMPT_MAX_LENGTH = 300

# `curio.recipes.blank_recipe()` at schema version 1, frozen here so this revision never changes.
_BLANK_RECIPE_V1 = {
    "schema_version": 1,
    "prompt_type": "taste_led",
    "seeds": [],
    "hard": {
        "required_genres": [],
        "excluded_genres": [],
        "required_keywords": [],
        "excluded_keywords": [],
        "year_from": None,
        "year_to": None,
        "original_language": None,
        "runtime_min": None,
        "runtime_max": None,
        "min_vote_count": None,
        "max_popularity": None,
    },
    "soft": {"keywords": [], "genres": [], "people": [], "mood_text": None},
    "overrides": {"pool_shares": None, "weights": None},
    "warnings": [],
}


def upgrade() -> None:
    op.alter_column("catalog_presets", "criteria", new_column_name="prompt")
    op.execute(
        "UPDATE catalog_presets SET prompt = NULLIF(btrim(prompt), '') WHERE prompt IS NOT NULL"
    )
    op.execute(
        f"UPDATE catalog_presets SET prompt = rtrim(left(prompt, {PROMPT_MAX_LENGTH})) "
        f"WHERE char_length(prompt) > {PROMPT_MAX_LENGTH}"
    )
    op.create_check_constraint(
        "catalog_presets_prompt_length_check",
        "catalog_presets",
        f"char_length(prompt) BETWEEN 1 AND {PROMPT_MAX_LENGTH}",
    )

    op.add_column("catalog_presets", sa.Column("recipe", postgresql.JSONB(), nullable=True))
    op.add_column("catalog_presets", sa.Column("recipe_status", sa.Text(), nullable=True))
    op.add_column("catalog_presets", sa.Column("recipe_error", sa.Text(), nullable=True))
    op.add_column(
        "catalog_presets",
        sa.Column("recipe_edited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_check_constraint(
        "catalog_presets_recipe_status_check",
        "catalog_presets",
        "recipe_status IN ('compiling', 'ready', 'failed')",
    )
    op.create_check_constraint(
        "catalog_presets_ready_recipe_check",
        "catalog_presets",
        "recipe_status IS DISTINCT FROM 'ready' OR recipe IS NOT NULL",
    )
    op.get_bind().execute(
        sa.text(
            "UPDATE catalog_presets SET recipe = CAST(:recipe AS jsonb), recipe_status = 'ready' "
            "WHERE prompt IS NULL"
        ),
        {"recipe": json.dumps(_BLANK_RECIPE_V1)},
    )

    op.add_column("catalog_presets", sa.Column("pick_list_source_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_catalog_presets_pick_list_source",
        "catalog_presets",
        "user_sources",
        ["user_id", "pick_list_source_id"],
        ["user_id", "source_id"],
        ondelete="SET NULL (pick_list_source_id)",
    )


def downgrade() -> None:
    op.drop_constraint("fk_catalog_presets_pick_list_source", "catalog_presets", type_="foreignkey")
    op.drop_column("catalog_presets", "pick_list_source_id")
    op.drop_constraint("catalog_presets_ready_recipe_check", "catalog_presets", type_="check")
    op.drop_constraint("catalog_presets_recipe_status_check", "catalog_presets", type_="check")
    op.drop_column("catalog_presets", "recipe_edited")
    op.drop_column("catalog_presets", "recipe_error")
    op.drop_column("catalog_presets", "recipe_status")
    op.drop_column("catalog_presets", "recipe")
    op.drop_constraint("catalog_presets_prompt_length_check", "catalog_presets", type_="check")
    op.alter_column("catalog_presets", "prompt", new_column_name="criteria")
