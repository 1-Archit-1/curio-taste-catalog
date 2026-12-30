"""Background worker process: polls the Postgres job queue and executes jobs."""

import asyncio
import contextlib
import logging
import os
import socket
import time
from uuid import UUID, uuid4

import psycopg
from sqlalchemy.exc import OperationalError as SQLAlchemyOperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from curio.db.engine import create_engine, create_session_factory
from curio.services import health as health_service
from curio.services import jobs as jobs_service
from curio.services import media as media_service
from curio.services import sources as sources_service
from curio.services import upkeep as upkeep_service
from curio.settings import Settings

log = logging.getLogger(__name__)

# Public RSS sources polled per loop iteration. Small, so a backlog of due feeds can't delay jobs.
RSS_POLLS_PER_ITERATION = 3

# The only job kind the compile slot claims.
COMPILE_SLOT_KIND = "compile"

_DATABASE_ERRORS = (
    psycopg.OperationalError,
    SQLAlchemyOperationalError,
    SQLAlchemyTimeoutError,
)


def _build_worker_id() -> str:
    """Return a worker identifier unique across hosts, PIDs, and restarts."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"


async def _wait(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def run(settings: Settings, stop: asyncio.Event) -> None:
    """Poll and process queued jobs until `stop` is set.

    The process runs two slots side by side: the main slot takes any job kind, polls RSS
    sources and queues scheduled work (#54), and the compile slot takes only `compile` jobs,
    so a prompt compile doesn't wait behind a long import or sync (#48). Both slots share the
    engine and the TMDB rate limiter.
    """
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    rate_limiter = media_service.build_rate_limiter(settings)
    worker_id = _build_worker_id()
    poll_timeout = min(settings.worker_heartbeat_seconds, 1.0)

    async def process_due_jobs(slot_worker_id: str, job_kinds: tuple[str, ...] | None) -> None:
        """Run due jobs one after another until none is left or `stop` is set."""
        while not stop.is_set():
            try:
                processed = await jobs_service.process_one_job(
                    session_factory,
                    settings=settings,
                    rate_limiter=rate_limiter,
                    worker_id=slot_worker_id,
                    job_kinds=job_kinds,
                )
            except _DATABASE_ERRORS:
                raise
            except Exception:
                # One bad job must not kill the process. A job left `running` is
                # reclaimed once its lease expires.
                log.exception("worker: unexpected error while processing a job")
                return
            if not processed:
                return

    async def refill_low_pools(session: AsyncSession, user_id: UUID) -> None:
        await jobs_service.refill_low_pools(session, user_id=user_id, ratio=settings.low_pool_ratio)

    async def main_slot() -> None:
        last_heartbeat = 0.0
        while not stop.is_set():
            try:
                now = time.monotonic()
                if now - last_heartbeat >= settings.worker_heartbeat_seconds:
                    async with session_factory() as session:
                        ok = await health_service.database_ok(session)
                    log.info("heartbeat database=%s", "ok" if ok else "error")
                    last_heartbeat = now

                await process_due_jobs(worker_id, None)
                if not stop.is_set():
                    try:
                        await sources_service.poll_due_rss_sources(
                            session_factory,
                            settings=settings,
                            max_sources=RSS_POLLS_PER_ITERATION,
                            on_history_changed=refill_low_pools,
                        )
                    except _DATABASE_ERRORS:
                        raise
                    except Exception:
                        log.exception("worker: unexpected error while polling RSS sources")
                if not stop.is_set():
                    try:
                        await upkeep_service.queue_due_work(session_factory)
                    except _DATABASE_ERRORS:
                        raise
                    except Exception:
                        log.exception("worker: unexpected error while queueing scheduled work")
            except _DATABASE_ERRORS as exc:
                log.warning("worker database error: %s", exc)
            await _wait(stop, poll_timeout)

    async def compile_slot() -> None:
        while not stop.is_set():
            try:
                await process_due_jobs(f"{worker_id}:compile", (COMPILE_SLOT_KIND,))
            except _DATABASE_ERRORS as exc:
                log.warning("worker compile slot database error: %s", exc)
            await _wait(stop, poll_timeout)

    try:
        log.info("worker started worker_id=%s", worker_id)
        async with asyncio.TaskGroup() as slots:
            slots.create_task(main_slot())
            slots.create_task(compile_slot())
    finally:
        await engine.dispose()
    log.info("worker stopped")
