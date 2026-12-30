"""How often scheduled upkeep runs (#54): preset refresh schedules and Simkl syncs.

One code table for every interval, so there is a single place to read them. They are not
settings: promote one to a `Settings` field only if a self-hoster needs to change it. Pure (no
database or HTTP), so every layer may import it.
"""

from datetime import datetime, timedelta
from typing import Literal, get_args

# A preset's refresh schedule ("Refresh" in the preset editor). Only presets in a catalog slot
# refresh automatically.
RefreshSchedule = Literal["off", "daily", "weekly"]
REFRESH_SCHEDULES: tuple[RefreshSchedule, ...] = get_args(RefreshSchedule)
DEFAULT_REFRESH_SCHEDULE: RefreshSchedule = "weekly"
REFRESH_INTERVALS: dict[RefreshSchedule, timedelta | None] = {
    "off": None,
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}

# A user is active when a catalog request or a web app visit happened this recently. Scheduled
# work (preset refreshes and the daily Simkl sync) skips everyone else.
ACTIVE_WINDOW = timedelta(days=14)
# `users.last_active_at` is written at most this often per user.
ACTIVITY_WRITE_INTERVAL = timedelta(hours=1)

# Simkl allows syncs when the user is active, and at most one a day when nobody visits
# (https://api.simkl.org/guides/sync, "When to actually run sync"; ADR 0010).
# Activity (a catalog request or a web app visit) queues a sync when none was queued this recently.
SIMKL_ACTIVITY_SYNC_INTERVAL = timedelta(hours=6)
# The daily fallback for active users: a sync when none was queued this recently.
SIMKL_SCHEDULED_SYNC_INTERVAL = timedelta(hours=24)

# Due presets and Simkl connections claimed per worker loop iteration. Small, so a backlog of due
# work can't delay jobs.
SCHEDULED_CLAIMS_PER_ITERATION = 3


def next_refresh_at(
    schedule: RefreshSchedule,
    *,
    refreshed_at: datetime | None,
    exhausted_until: datetime | None,
) -> datetime | None:
    """When the scheduler should next refresh a preset: one schedule interval after its titles
    were saved, but not before an exhausted preset's wait ends. `None` for `off` (the scheduler
    skips those) and for a preset that was never generated and isn't waiting (due now)."""
    interval = REFRESH_INTERVALS[schedule]
    if interval is None:
        return None
    due = refreshed_at + interval if refreshed_at is not None else None
    if exhausted_until is not None and (due is None or exhausted_until > due):
        due = exhausted_until
    return due


def refresh_due(
    schedule: RefreshSchedule,
    *,
    refreshed_at: datetime | None,
    exhausted_until: datetime | None,
    now: datetime,
) -> bool:
    """Whether a preset's titles are older than its schedule, or it has never been generated,
    and it isn't waiting out an exhausted backoff. Used when a preset is put into a slot."""
    if exhausted_until is not None and exhausted_until > now:
        return False
    if refreshed_at is None:
        return True
    interval = REFRESH_INTERVALS[schedule]
    return interval is not None and refreshed_at + interval <= now
