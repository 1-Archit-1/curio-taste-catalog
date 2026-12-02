"""Per-user source precedence for multi-source watch-history merging.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_source_priorities",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "scope IN ('movie', 'series')",
            name="user_source_priorities_scope_check",
        ),
        sa.CheckConstraint(
            "priority >= 0",
            name="user_source_priorities_priority_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "source_id"],
            ["user_sources.user_id", "user_sources.source_id"],
            ondelete="CASCADE",
            name="fk_user_source_priorities_user_source",
        ),
        sa.PrimaryKeyConstraint("user_id", "scope", "source_id"),
    )
    op.create_index(
        "idx_user_source_priorities_user_scope",
        "user_source_priorities",
        ["user_id", "scope", "priority"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_user_source_priorities_user_scope", table_name="user_source_priorities")
    op.drop_table("user_source_priorities")
