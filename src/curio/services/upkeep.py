"""Scheduled upkeep (#54): active users, Simkl syncs and preset refreshes on a schedule.

* **Activity.** A catalog request or a web app visit sets `users.last_active_at`, at most once an
  hour (`record_activity`). Scheduled work skips users inactive for `ACTIVE_WINDOW`.
* **Simkl** may sync only around user activity, and at most once a day when nobody visits (ADR
  0010). Activity queues a sync (trigger `activity`) when none was queued in the last 6 hours, and
  the worker queues one (trigger `scheduled`) for active users with none in the last 24 hours.
  Both read the `jobs` table, so every sync, whatever started it, counts.
* **Preset refreshes.** The worker regenerates presets in a catalog slot whose `next_refresh_at`
  has passed (trigger `scheduled`). Intervals are in `curio.schedules`.
"""

import contextlib
import logging
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio import schedules
from curio.db.models.simkl import SimklConnection
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import simkl as simkl_repo
from curio.repositories import users as users_repo
from curio.services import jobs as jobs_service

log = logging.getLogger(__name__)


async def record_activity(session: AsyncSession, *, user_id: UUID) -> None:
    """Note that the user is active. Written at most once an hour; each write also queues a Simkl
    sync if none was queued in the last `SIMKL_ACTIVITY_SYNC_INTERVAL`.

    Runs in a savepoint and never raises, so it can't fail the request that called it.
    """
    now = datetime.now(UTC)
    try:
        async with session.begin_nested():
            written = await users_repo.touch_last_active(
                session, user_id=user_id, stale_before=now - schedules.ACTIVITY_WRITE_INTERVAL
            )
            if not written:
                return
            connection = await simkl_repo.get_connection_due_sync(
                session,
                user_id=user_id,
                queued_after=now - schedules.SIMKL_ACTIVITY_SYNC_INTERVAL,
            )
            if connection is not None:
                await _queue_simkl_sync(session, connection, trigger="activity")
    except Exception:
        log.warning("could not record activity for user %s", user_id, exc_info=True)


async def _queue_simkl_sync(
    session: AsyncSession, connection: SimklConnection, *, trigger: str
) -> None:
    with contextlib.suppress(
        jobs_service.DuplicateJobError,
        jobs_service.KeyPausedError,
        jobs_service.MissingRequiredKeysError,
    ):
        await jobs_service.enqueue_job(
            session,
            user_id=connection.user_id,
            job_kind="simkl_sync",
            trigger=trigger,
            payload={"grant_id": str(connection.grant_id)},
        )


async def queue_due_work(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    max_claims: int = schedules.SCHEDULED_CLAIMS_PER_ITERATION,
) -> int:
    """Queue up to `max_claims` due preset refreshes and up to `max_claims` daily Simkl syncs.
    Returns how many were claimed. Each claim is its own short transaction, so concurrent workers
    take different rows."""
    claimed = 0
    for _ in range(max_claims):
        if not await _queue_due_refresh(session_factory):
            break
        claimed += 1
    for _ in range(max_claims):
        if not await _queue_due_simkl_sync(session_factory):
            break
        claimed += 1
    return claimed


async def _queue_due_refresh(session_factory: async_sessionmaker[AsyncSession]) -> bool:
    """Claim one preset due a scheduled refresh, push its `next_refresh_at` one interval out (so
    a refresh that can't run waits instead of being retried every loop), and queue it. A run that
    saves titles sets `next_refresh_at` again."""
    now = datetime.now(UTC)
    async with session_factory() as session:
        preset = await catalogs_repo.claim_due_preset(
            session, active_since=now - schedules.ACTIVE_WINDOW
        )
        if preset is None:
            return False
        interval = schedules.REFRESH_INTERVALS[
            cast(schedules.RefreshSchedule, preset.refresh_schedule)
        ]
        assert interval is not None  # `off` presets are never claimed
        await catalogs_repo.set_next_refresh_at(
            session, user_id=preset.user_id, preset_id=preset.id, next_refresh_at=now + interval
        )
        await jobs_service.regenerate_if_possible(
            session, user_id=preset.user_id, preset_id=preset.id, trigger="scheduled"
        )
        await session.commit()
    return True


async def _queue_due_simkl_sync(session_factory: async_sessionmaker[AsyncSession]) -> bool:
    """Claim one active user's Simkl connection with no sync in the last day and queue one."""
    now = datetime.now(UTC)
    async with session_factory() as session:
        connection = await simkl_repo.claim_connection_due_sync(
            session,
            queued_after=now - schedules.SIMKL_SCHEDULED_SYNC_INTERVAL,
            active_since=now - schedules.ACTIVE_WINDOW,
        )
        if connection is None:
            return False
        await _queue_simkl_sync(session, connection, trigger="scheduled")
        await session.commit()
    return True
