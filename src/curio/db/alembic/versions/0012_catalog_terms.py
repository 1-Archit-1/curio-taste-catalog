"""Name the catalog tables after GLOSSARY.md: catalog presets, catalog slots, preset titles.

Only names change (`ALTER ... RENAME` updates the catalog and copies no data). Foreign keys,
indexes and the constraints that mention renamed columns follow automatically. Their names do not,
so they are renamed here to match the models.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (old table, new table, [(old constraint, new constraint), ...])
_TABLES = [
    (
        "presets",
        "catalog_presets",
        [
            ("presets_pkey", "catalog_presets_pkey"),
            ("presets_user_id_fkey", "catalog_presets_user_id_fkey"),
            ("presets_media_type_check", "catalog_presets_media_type_check"),
            ("presets_min_rating_check", "catalog_presets_min_rating_check"),
        ],
    ),
    (
        "slots",
        "catalog_slots",
        [
            ("slots_pkey", "catalog_slots_pkey"),
            ("slots_user_id_fkey", "catalog_slots_user_id_fkey"),
            ("slots_slot_id_check", "catalog_slots_slot_id_check"),
            ("slots_media_type_check", "catalog_slots_media_type_check"),
            ("fk_slots_user_preset", "fk_catalog_slots_user_preset"),
        ],
    ),
    (
        "catalog_candidates",
        "preset_titles",
        [
            ("catalog_candidates_pkey", "preset_titles_pkey"),
            ("fk_catalog_candidates_user_preset", "fk_preset_titles_user_preset"),
            ("fk_catalog_candidates_media_item", "fk_preset_titles_media_item"),
        ],
    ),
]
_INDEX = ("idx_catalog_candidates_preset_pos", "idx_preset_titles_preset_rank")
_COLUMN = ("preset_titles", "position", "rank")  # on the renamed table


def upgrade() -> None:
    for old, new, constraints in _TABLES:
        op.rename_table(old, new)
        for old_name, new_name in constraints:
            op.execute(f'ALTER TABLE "{new}" RENAME CONSTRAINT "{old_name}" TO "{new_name}"')
    table, old_col, new_col = _COLUMN
    op.alter_column(table, old_col, new_column_name=new_col)
    op.execute(f'ALTER INDEX "{_INDEX[0]}" RENAME TO "{_INDEX[1]}"')


def downgrade() -> None:
    op.execute(f'ALTER INDEX "{_INDEX[1]}" RENAME TO "{_INDEX[0]}"')
    table, old_col, new_col = _COLUMN
    op.alter_column(table, new_col, new_column_name=old_col)
    for old, new, constraints in reversed(_TABLES):
        for old_name, new_name in constraints:
            op.execute(f'ALTER TABLE "{new}" RENAME CONSTRAINT "{new_name}" TO "{old_name}"')
        op.rename_table(new, old)
