"""Job queue hardening: active lb_import constraint, index cleanup, drop users.jobs_paused_reason.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "uq_jobs_active_lb_import",
        "jobs",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text(
            "job_kind = 'lb_import' AND status IN ('queued', 'running', 'paused')"
        ),
    )
    op.drop_index("idx_runs_user_started", table_name="runs")
    op.drop_index("idx_run_events_user_id", table_name="run_events")
    op.drop_column("users", "jobs_paused_reason")


def downgrade() -> None:
    op.add_column("users", sa.Column("jobs_paused_reason", sa.Text(), nullable=True))
    op.create_index("idx_run_events_user_id", "run_events", ["user_id"], unique=False)
    op.create_index(
        "idx_runs_user_started",
        "runs",
        ["user_id", sa.literal_column("started_at DESC")],
        unique=False,
    )
    op.drop_index("uq_jobs_active_lb_import", table_name="jobs")
