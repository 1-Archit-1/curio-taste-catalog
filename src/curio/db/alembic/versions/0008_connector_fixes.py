"""Connector fixes: import issue uniqueness and Simkl grant generation ID.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_import_issues_user_source_item",
        "import_issues",
        ["user_id", "source_id", "item_kind", "raw_title", "raw_year"],
        postgresql_nulls_not_distinct=True,
    )
    op.add_column(
        "simkl_connections",
        sa.Column(
            "grant_id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("simkl_connections", "grant_id")
    op.drop_constraint("uq_import_issues_user_source_item", "import_issues", type_="unique")
