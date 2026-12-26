"""Rename the `candidates` source role to `pick_list` (GLOSSARY.md).

"Candidates" also meant a row's stored titles and the TMDB options for an unmatched export title.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-26

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rename(old: str, new: str) -> None:
    op.drop_constraint("user_sources_role_check", "user_sources", type_="check")
    op.execute(f"UPDATE user_sources SET role = '{new}' WHERE role = '{old}'")
    op.create_check_constraint(
        "user_sources_role_check", "user_sources", f"role IN ('self', 'taste', '{new}')"
    )
    # Unfinished ZIP imports carry the role they will subscribe with.
    op.execute(
        f"UPDATE jobs SET payload = jsonb_set(payload, '{{role}}', '\"{new}\"') "
        f"WHERE job_kind = 'lb_import' AND payload->>'role' = '{old}'"
    )


def upgrade() -> None:
    _rename("candidates", "pick_list")


def downgrade() -> None:
    _rename("pick_list", "candidates")
