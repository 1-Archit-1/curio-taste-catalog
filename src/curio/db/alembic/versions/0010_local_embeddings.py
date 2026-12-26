"""Local embedding model: record each vector's model and drop the Gemini vectors (ADR 0011).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("media_items", sa.Column("embedding_model", sa.Text(), nullable=True))
    # gemini-embedding-001 vectors can't be compared with the local model's; they are
    # re-embedded lazily.
    op.execute("UPDATE media_items SET embedding = NULL WHERE embedding IS NOT NULL")


def downgrade() -> None:
    # The cleared Gemini vectors can't be restored. Local vectors are dropped too, so the
    # older code doesn't mistake them for Gemini ones.
    op.execute("UPDATE media_items SET embedding = NULL WHERE embedding IS NOT NULL")
    op.drop_column("media_items", "embedding_model")
