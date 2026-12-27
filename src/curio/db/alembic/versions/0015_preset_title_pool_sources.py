"""Pool sources on preset titles (#7): which pool sources found each title.

`preset_titles.pool_sources` lists the sources (ADR 0008 §3) that found a title: `recipe`,
`taste_recs`, `pick_list` and `inspiration`. Rows written before the baseline get `{}`.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_POOL_SOURCES_CHECK = "pool_sources <@ ARRAY['recipe', 'taste_recs', 'pick_list', 'inspiration']"


def upgrade() -> None:
    op.add_column(
        "preset_titles",
        sa.Column(
            "pool_sources",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "preset_titles_pool_sources_check", "preset_titles", _POOL_SOURCES_CHECK
    )


def downgrade() -> None:
    op.drop_constraint("preset_titles_pool_sources_check", "preset_titles", type_="check")
    op.drop_column("preset_titles", "pool_sources")
