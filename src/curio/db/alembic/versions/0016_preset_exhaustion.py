"""Exhausted presets (#7, ADR 0008 §7): automatic refills back off when they stop finding titles.

`catalog_presets.exhausted_streak` counts the runs in a row that added fewer new titles than
`EXHAUSTED_MIN_NEW_TITLES`; 0 means the preset isn't exhausted. `exhausted_until` is when
automatic (`low_pool`) refills may run again. It doubles with each such run, up to a cap. A
productive run or a new recipe resets both.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "catalog_presets",
        sa.Column("exhausted_streak", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "catalog_presets",
        sa.Column("exhausted_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "catalog_presets_exhausted_streak_check", "catalog_presets", "exhausted_streak >= 0"
    )


def downgrade() -> None:
    op.drop_constraint("catalog_presets_exhausted_streak_check", "catalog_presets", type_="check")
    op.drop_column("catalog_presets", "exhausted_until")
    op.drop_column("catalog_presets", "exhausted_streak")
