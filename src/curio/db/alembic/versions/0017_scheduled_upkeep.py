"""Scheduled upkeep (#54): preset refresh schedules and active users.

`catalog_presets.refresh_schedule` (`off` / `daily` / `weekly`, default `weekly`) is how often a
preset in a catalog slot refreshes on its own. `titles_refreshed_at` is when a run last saved the
preset's titles, and `next_refresh_at` is when the scheduler refreshes it next (one interval
later, but not before `exhausted_until`). `users.last_active_at` is the user's last catalog
request or web app visit; scheduled work skips users inactive for 14 days.

Backfill: `titles_refreshed_at` from each preset's last successful `regenerate` run,
`next_refresh_at` from it and the weekly default, and `last_active_at` from `served_titles`.

Revision ID: 0017
Revises: 0016
Create Date: 2027-01-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "catalog_presets",
        sa.Column(
            "refresh_schedule", sa.Text(), server_default=sa.text("'weekly'"), nullable=False
        ),
    )
    op.create_check_constraint(
        "catalog_presets_refresh_schedule_check",
        "catalog_presets",
        "refresh_schedule IN ('off', 'daily', 'weekly')",
    )
    op.add_column(
        "catalog_presets",
        sa.Column("titles_refreshed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "catalog_presets",
        sa.Column("next_refresh_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE catalog_presets AS p
        SET titles_refreshed_at = last_run.finished_at
        FROM (
            SELECT r.user_id, r.preset_id, max(r.finished_at) AS finished_at
            FROM runs AS r
            JOIN jobs AS j ON j.id = r.job_id
            WHERE j.job_kind = 'regenerate' AND r.status = 'succeeded'
              AND r.preset_id IS NOT NULL
            GROUP BY r.user_id, r.preset_id
        ) AS last_run
        WHERE p.user_id = last_run.user_id AND p.id = last_run.preset_id
        """
    )
    op.execute(
        """
        UPDATE catalog_presets
        SET next_refresh_at = CASE
            WHEN titles_refreshed_at IS NULL THEN exhausted_until
            ELSE GREATEST(titles_refreshed_at + interval '7 days', exhausted_until)
        END
        """
    )
    op.execute(
        """
        UPDATE users AS u
        SET last_active_at = served.last_served_at
        FROM (
            SELECT user_id, max(last_served_at) AS last_served_at
            FROM served_titles
            GROUP BY user_id
        ) AS served
        WHERE u.id = served.user_id
        """
    )


def downgrade() -> None:
    op.drop_column("users", "last_active_at")
    op.drop_column("catalog_presets", "next_refresh_at")
    op.drop_column("catalog_presets", "titles_refreshed_at")
    op.drop_constraint("catalog_presets_refresh_schedule_check", "catalog_presets", type_="check")
    op.drop_column("catalog_presets", "refresh_schedule")
