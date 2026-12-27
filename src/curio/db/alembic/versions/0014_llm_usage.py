"""LLM model choice and token usage (#23): `users.llm_model` and the `llm_usage` table.

- `users.llm_model` is the user's own model for their provider. NULL uses the server's default.
- `llm_usage` records the tokens each run spent, counted against `users.monthly_token_budget`.
  Its rows outlive their run, so deleting a preset doesn't refund its tokens.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("llm_model", sa.Text(), nullable=True))
    op.create_check_constraint(
        "users_llm_model_length_check", "users", "char_length(llm_model) BETWEEN 1 AND 200"
    )
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id", ondelete="SET NULL")),
        sa.Column("job_kind", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index("idx_llm_usage_user_created", "llm_usage", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("idx_llm_usage_user_created", table_name="llm_usage")
    op.drop_table("llm_usage")
    op.drop_constraint("users_llm_model_length_check", "users", type_="check")
    op.drop_column("users", "llm_model")
