"""Background job enqueueing and worker execution orchestration.

A job is one unit of background work. Its `job_kind` selects a `JobSpec` from `JOB_REGISTRY`,
which names the pipeline recorded on the run, the API keys the job needs, and the handler that
does the work. Each attempt of a job gets its own run. A worker holds a lease on the job while it
runs it (see `process_one_job`).
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio import schedules
from curio.clients.embeddings import EmbeddingError
from curio.clients.letterboxd import LetterboxdError
from curio.clients.llm import LlmAuthError, LlmError, LlmUnavailableError
from curio.clients.providers import LLM_PROVIDERS, KeyType
from curio.clients.ratelimit import RateLimiter
from curio.clients.simkl import SimklAuthError, SimklError
from curio.clients.tmdb import TmdbAuthError, TmdbError
from curio.db.models.jobs import Job, Run, RunEvent
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import jobs as jobs_repo
from curio.repositories import keys as keys_repo
from curio.repositories import simkl as simkl_repo
from curio.repositories import sources as sources_repo
from curio.repositories import users as users_repo
from curio.services import baseline, recipe_compile, simkl_sync
from curio.services import keys as keys_service
from curio.services import sources as sources_service
from curio.services.keys import KeyNotFoundError
from curio.settings import Settings

log = logging.getLogger(__name__)

ACTIVE_JOB_CONSTRAINT = "uq_jobs_active_preset_kind"
ACTIVE_SIMKL_SYNC_CONSTRAINT = "uq_jobs_active_simkl_sync"
ACTIVE_LB_IMPORT_CONSTRAINT = "uq_jobs_active_lb_import"
LEASE_LOST_MESSAGE = "Worker stopped responding."
RETRY_BACKOFF_SECONDS = 10

_KEY_LABELS = {
    KeyType.TMDB: "TMDB",
    KeyType.GEMINI: "Gemini",
    KeyType.OPENAI: "OpenAI",
    KeyType.ANTHROPIC: "Anthropic",
    KeyType.OPENROUTER: "OpenRouter",
    KeyType.SIMKL: "Simkl",
}


class DuplicateJobError(Exception):
    """Raised when an active job already exists for the same preset and kind."""


class PresetNotFoundError(LookupError):
    """Raised when the target preset does not exist for the user."""


class UnknownJobKindError(ValueError):
    """Raised when enqueueing a job kind that has no registered handler."""


class MissingRequiredKeysError(ValueError):
    """Raised when a job cannot be enqueued because required API keys are not configured."""

    def __init__(self, missing_keys: list[str]) -> None:
        self.missing_keys = missing_keys
        super().__init__(f"missing required API keys: {', '.join(missing_keys)}")


class KeyPausedError(Exception):
    """Raised when a job cannot be enqueued because a required API key is paused."""

    def __init__(self, key_type: KeyType, reason: str) -> None:
        self.key_type = key_type
        self.reason = reason
        label = _KEY_LABELS.get(key_type, key_type.value)
        if key_type is KeyType.SIMKL:
            # Simkl is a connection, not a key: there is nothing to replace in Settings.
            super().__init__(f"Simkl connection paused: {reason}. Reconnect Simkl to resume.")
            return
        super().__init__(
            f"{label} key paused: {reason}. Replace your {label} key in Settings to resume."
        )


class RecipeNotReadyError(Exception):
    """Raised when regenerating a preset whose prompt hasn't been read into a recipe yet."""


class PermanentJobError(Exception):
    """Raised by a handler for a failure that retrying cannot fix. The job fails at once.

    The message is shown to the user, so write it for them.
    """


class LeaseLostError(Exception):
    """Raised when a worker loses its lease mid-execution."""


# Run errors, `jobs.last_error` and run event messages are shown in the browser. Only these
# exception types have messages written for users; extend the tuple to expose another type.
# Every other exception is stored as a generic message and logged in full.
USER_FACING_ERRORS: tuple[type[Exception], ...] = (
    TmdbError,
    KeyNotFoundError,
    KeyPausedError,
    PermanentJobError,
    SimklError,
    EmbeddingError,
    LlmError,
    recipe_compile.PromptChangedError,
    baseline.RecipeChangedError,
)


def safe_error_message(exc: BaseException) -> str:
    """Return the text of `exc` that may be stored and shown to the user."""
    if isinstance(exc, USER_FACING_ERRORS):
        return str(exc) or type(exc).__name__
    return f"Unexpected error ({type(exc).__name__}). See worker logs."


def key_type_for_exception(exc: BaseException) -> KeyType | None:
    """Return the API key whose failure `exc` reports, or `None` if it is not a key failure."""
    if isinstance(exc, KeyNotFoundError):
        return exc.key_type
    if isinstance(exc, TmdbAuthError):
        return KeyType.TMDB
    if isinstance(exc, SimklAuthError):
        return KeyType.SIMKL
    if isinstance(exc, LlmAuthError):
        return exc.key_type
    return None


EmitStep = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]


@dataclass(frozen=True)
class JobContext:
    """Everything a job handler receives."""

    session: AsyncSession
    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    rate_limiter: RateLimiter
    job: Job
    run: Run
    emit_step: EmitStep


StepEvent = tuple[str, str, dict[str, Any] | None]
JobHandler = Callable[[JobContext], Awaitable[StepEvent | None]]


@dataclass(frozen=True)
class JobSpec:
    pipeline: str
    required_keys: tuple[KeyType, ...]
    handler: JobHandler
    success_message: str
    on_failure: Callable[[AsyncSession, Job, BaseException], Awaitable[None]] | None = None
    on_terminal_failure: Callable[[AsyncSession, Job], Awaitable[None]] | None = None
    # Also needs the key of the user's LLM provider, resolved when the job is enqueued and
    # stored in `jobs.required_keys` so a later provider change can't redirect the job.
    needs_llm_key: bool = False


async def _run_baseline_pipeline(ctx: JobContext) -> StepEvent | None:
    # Resolved at call time so tests can replace `baseline.run_baseline_pipeline`.
    try:
        return await baseline.run_baseline_pipeline(
            ctx.session,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
            rate_limiter=ctx.rate_limiter,
            job=ctx.job,
            emit_step=ctx.emit_step,
        )
    except baseline.BaselineError as exc:
        raise PermanentJobError(str(exc)) from exc


async def _run_lb_import(ctx: JobContext) -> StepEvent | None:
    """Import an uploaded Letterboxd export. The stored upload is removed when the job ends."""
    try:
        result = await sources_service.run_lb_import_job(
            ctx.session,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
            rate_limiter=ctx.rate_limiter,
            job=ctx.job,
            emit_step=ctx.emit_step,
        )
    except (LetterboxdError, sources_service.ImportJobInputError) as exc:
        raise PermanentJobError(str(exc)) from exc
    # A new export can change the history a lot, so an exhausted preset may find titles again.
    await clear_exhaustion(ctx.session, user_id=ctx.job.user_id)
    await refill_low_pools(ctx.session, user_id=ctx.job.user_id, ratio=ctx.settings.low_pool_ratio)
    return result


async def _run_simkl_sync(ctx: JobContext) -> StepEvent | None:
    """Pull the user's Simkl library. A rejected grant pauses the job (`SimklAuthError`)."""
    connection = await simkl_repo.get_connection(ctx.session, user_id=ctx.job.user_id)
    # No snapshot: the first sync after connecting, or a full resync, pulls the whole library.
    full_sync = connection is not None and connection.activities_snapshot is None
    try:
        result = await simkl_sync.run_sync_job(
            ctx.session,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
            job=ctx.job,
            emit_step=ctx.emit_step,
        )
    except SimklError as exc:
        if exc.permanent:
            raise PermanentJobError(str(exc)) from exc
        raise
    if result is not None:  # `None`: nothing was synced (no connection, or a newer grant)
        if full_sync:
            # A whole library is a big history change, so an exhausted preset may find titles.
            await clear_exhaustion(ctx.session, user_id=ctx.job.user_id)
        await refill_low_pools(
            ctx.session, user_id=ctx.job.user_id, ratio=ctx.settings.low_pool_ratio
        )
    return result


async def _run_simkl_revoke(ctx: JobContext) -> StepEvent | None:
    """Revoke a disconnected grant at Simkl and delete its sealed token."""
    try:
        return await simkl_sync.run_revoke_job(
            ctx.session,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
            job=ctx.job,
            emit_step=ctx.emit_step,
        )
    except SimklError as exc:
        if exc.permanent:
            raise PermanentJobError(str(exc)) from exc
        raise


async def _run_compile(ctx: JobContext) -> StepEvent | None:
    """Compile the preset's prompt into a recipe (#23). An LLM key failure pauses the job."""
    try:
        result = await recipe_compile.run_compile_job(
            ctx.session,
            session_factory=ctx.session_factory,
            settings=ctx.settings,
            rate_limiter=ctx.rate_limiter,
            job=ctx.job,
            run=ctx.run,
            emit_step=ctx.emit_step,
        )
    except recipe_compile.CompileError as exc:
        raise PermanentJobError(str(exc)) from exc
    except LlmError as exc:
        # A rejected key pauses and a busy provider retries; anything else (unknown model,
        # unreadable answer) won't be fixed by retrying.
        if isinstance(exc, LlmAuthError | LlmUnavailableError):
            raise
        raise PermanentJobError(str(exc)) from exc
    # The new recipe commits with `finish_job`, and so does the regenerate that follows it.
    assert ctx.job.preset_id is not None
    await regenerate_after_recipe_change(
        ctx.session, user_id=ctx.job.user_id, preset_id=ctx.job.preset_id
    )
    return result


# Registry of job kinds. To add one (for example `compile`):
#   1. Write `async def handler(ctx: JobContext) -> StepEvent | None`. Use `ctx.session` for
#      database work and leave per-user writes uncommitted so `_execute_job` commits them
#      atomically with `finish_job`, use `ctx.emit_step(step, message, payload)` for intermediate
#      progress (or return `(step, message, payload)` for the final step so it commits with
#      `finish_job`), and read `ctx.job.payload` for job input. Raise to fail the attempt: TMDB
#      auth errors, Simkl auth errors, and `KeyNotFoundError` pause the job on that key;
#      `TmdbRateLimitError` and any other transient exception retry up to `max_attempts`. Only the
#      exception types in `USER_FACING_ERRORS` have their message shown to the user.
#   2. Add `"<kind>": JobSpec(pipeline=..., required_keys=(KeyType...,), handler=handler,
#      success_message=...)` below. `required_keys` is checked when the job is enqueued and
#      decides which key failures pause it.
#   3. Allow the kind in the `jobs_job_kind_check` constraint with a migration.
#   4. Enqueue it with `enqueue_job(session, user_id=..., job_kind="<kind>", ...)`.
JOB_REGISTRY: dict[str, JobSpec] = {
    "regenerate": JobSpec(
        pipeline="baseline",
        required_keys=(KeyType.TMDB,),
        handler=_run_baseline_pipeline,
        success_message="Catalog refreshed.",
    ),
    "compile": JobSpec(
        pipeline="compile",
        required_keys=(KeyType.TMDB,),
        needs_llm_key=True,
        handler=_run_compile,
        success_message="Prompt compiled.",
        on_terminal_failure=recipe_compile.mark_compile_failed,
    ),
    "lb_import": JobSpec(
        pipeline="lb_import",
        required_keys=(KeyType.TMDB,),
        handler=_run_lb_import,
        success_message="Letterboxd export imported.",
        on_terminal_failure=sources_service.discard_upload_for_job,
    ),
    "simkl_sync": JobSpec(
        pipeline="simkl_sync",
        required_keys=(KeyType.SIMKL,),
        handler=_run_simkl_sync,
        success_message="Simkl synced.",
        on_failure=simkl_sync.record_job_failure,
    ),
    "simkl_revoke": JobSpec(
        pipeline="simkl_revoke",
        required_keys=(),
        handler=_run_simkl_revoke,
        success_message="Simkl access revoked.",
        on_terminal_failure=simkl_sync.discard_revocation_for_job,
    ),
}


def _violated_constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


async def enqueue_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_kind: str,
    preset_id: UUID | None = None,
    trigger: str = "manual",
    payload: dict[str, Any] | None = None,
    run_at: datetime | None = None,
) -> Job:
    """Validate the job's preset and required keys, then enqueue it."""
    spec = JOB_REGISTRY.get(job_kind)
    if spec is None:
        raise UnknownJobKindError(f"unknown job kind '{job_kind}'")
    if preset_id is not None:
        preset = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
        if preset is None:
            raise PresetNotFoundError(f"preset {preset_id} not found")
    required_keys = [key.value for key in spec.required_keys]
    if spec.needs_llm_key:
        user = await users_repo.get_user_by_id(session, user_id=user_id)
        if user is None or user.llm_provider not in LLM_PROVIDERS:
            raise MissingRequiredKeysError(["llm"])
        required_keys.append(user.llm_provider)
    # key type -> why it is paused (None when it is usable); absent when the user has none.
    available: dict[str, str | None] = {
        row.key_type: row.paused_reason
        for row in await keys_repo.list_api_key_metadata(session, user_id=user_id)
    }
    if KeyType.SIMKL.value in required_keys:
        connection = await simkl_repo.get_connection(session, user_id=user_id)
        if connection is not None:
            available[KeyType.SIMKL.value] = (
                (connection.last_error or "Simkl needs to be reconnected")
                if connection.needs_reconnect
                else None
            )
    missing = [key for key in required_keys if key not in available]
    if missing:
        raise MissingRequiredKeysError(missing)
    for key in required_keys:
        reason = available[key]
        if reason:
            raise KeyPausedError(KeyType(key), reason)
    try:
        return await jobs_repo.enqueue_job(
            session,
            user_id=user_id,
            preset_id=preset_id,
            job_kind=job_kind,
            trigger=trigger,
            required_keys=required_keys,
            payload=payload,
            run_at=run_at,
        )
    except IntegrityError as exc:
        violated = _violated_constraint(exc)
        if violated == ACTIVE_JOB_CONSTRAINT:
            raise DuplicateJobError("an active job already exists for this preset") from exc
        if violated == ACTIVE_SIMKL_SYNC_CONSTRAINT:
            raise DuplicateJobError("a Simkl sync is already in progress") from exc
        if violated == ACTIVE_LB_IMPORT_CONSTRAINT:
            raise DuplicateJobError("an import is already in progress") from exc
        raise


async def enqueue_regenerate_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    trigger: str = "manual",
) -> Job:
    """Enqueue a `regenerate` job for a preset. A preset with no recipe can't generate."""
    preset = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
    if preset is None:
        raise PresetNotFoundError(f"preset {preset_id} not found")
    if preset.recipe is None:
        raise RecipeNotReadyError(baseline.NO_RECIPE_MESSAGE)
    return await enqueue_job(
        session,
        user_id=user_id,
        job_kind="regenerate",
        preset_id=preset_id,
        trigger=trigger,
    )


async def regenerate_after_recipe_change(
    session: AsyncSession, *, user_id: UUID, preset_id: UUID
) -> Job | None:
    """Queue a `preset_edit` regenerate after the preset's recipe changed (compile, hand edit, or
    a cleared prompt). Skipped, not an error, when one is already active: a queued one reads the
    new recipe when it starts, and a running one sees the change before it saves and retries with
    the new recipe (`baseline.RecipeChangedError`). Also skipped when the TMDB key is missing or
    paused."""
    return await regenerate_if_possible(
        session, user_id=user_id, preset_id=preset_id, trigger="preset_edit"
    )


async def regenerate_if_possible(
    session: AsyncSession, *, user_id: UUID, preset_id: UUID, trigger: str
) -> Job | None:
    """Queue an automatic regenerate. Skipped, not an error, when one is already active, the
    preset has no recipe, or the TMDB key is missing or paused."""
    try:
        return await enqueue_regenerate_job(
            session, user_id=user_id, preset_id=preset_id, trigger=trigger
        )
    except (DuplicateJobError, MissingRequiredKeysError, KeyPausedError, RecipeNotReadyError):
        return None


async def clear_exhaustion(session: AsyncSession, *, user_id: UUID) -> None:
    """Clear the exhausted wait of the user's presets after a big history change (a finished
    `lb_import`, or a full Simkl sync), as a recipe change does. Their next scheduled refresh
    goes back to one interval after their titles were saved."""
    for preset in await catalogs_repo.list_presets(session, user_id=user_id):
        if preset.exhausted_streak == 0 and preset.exhausted_until is None:
            continue
        await catalogs_repo.set_exhaustion(
            session, user_id=user_id, preset_id=preset.id, streak=0, until=None
        )
        await catalogs_repo.set_next_refresh_at(
            session,
            user_id=user_id,
            preset_id=preset.id,
            next_refresh_at=schedules.next_refresh_at(
                cast(schedules.RefreshSchedule, preset.refresh_schedule),
                refreshed_at=preset.titles_refreshed_at,
                exhausted_until=None,
            ),
        )


def is_low_pool(*, remaining: int, saved: int, ratio: float) -> bool:
    """Whether a preset runs low: fewer remaining titles than `ratio` of the titles its last run
    saved. An empty preset is always low."""
    return saved == 0 or remaining < ratio * saved


async def refill_low_pools(session: AsyncSession, *, user_id: UUID, ratio: float) -> list[Job]:
    """Queue a `low_pool` regenerate for each of the user's presets in a catalog slot that runs
    low (`is_low_pool`). Call it after the user's watch history or vetoes change (a sync, an
    import, an RSS poll or a veto); the jobs commit with the caller's session.

    Skipped, not an error, for an exhausted preset until its `exhausted_until`, a preset with no
    recipe, one with an active regenerate, and when the TMDB key is missing or paused.
    """
    slotted = await catalogs_repo.list_slotted_preset_ids(session, user_id=user_id)
    if not slotted:
        return []
    preset_ids = sorted(slotted, key=str)
    remaining = await catalogs_repo.count_remaining_titles(
        session, user_id=user_id, preset_ids=preset_ids
    )
    saved = await catalogs_repo.count_preset_titles(session, user_id=user_id, preset_ids=preset_ids)
    now = datetime.now(UTC)
    queued: list[Job] = []
    for preset in await catalogs_repo.list_presets(session, user_id=user_id):
        if preset.id not in slotted or not is_low_pool(
            remaining=remaining.get(preset.id, 0), saved=saved.get(preset.id, 0), ratio=ratio
        ):
            continue
        if preset.exhausted_until is not None and preset.exhausted_until > now:
            continue
        try:
            job = await enqueue_regenerate_job(
                session, user_id=user_id, preset_id=preset.id, trigger="low_pool"
            )
        except (DuplicateJobError, MissingRequiredKeysError, KeyPausedError, RecipeNotReadyError):
            continue
        queued.append(job)
    return queued


async def enqueue_compile_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    cooldown_seconds: int,
    trigger: str = "manual",
) -> Job:
    """Make sure a `compile` job will read the preset's current prompt.

    An active compile is reused: it reads the prompt when it starts, and one that is already
    running retries if the prompt changes under it. A new compile starts no sooner than
    `cooldown_seconds` after the previous one was queued, so quick edits share one LLM call.
    """
    active = await jobs_repo.get_active_preset_job(
        session, user_id=user_id, preset_id=preset_id, job_kind="compile"
    )
    if active is not None:
        return active
    previous = await jobs_repo.get_latest_preset_job(
        session, user_id=user_id, preset_id=preset_id, job_kind="compile"
    )
    run_at = None
    if previous is not None:
        ready_at = previous.created_at + timedelta(seconds=cooldown_seconds)
        run_at = ready_at if ready_at > datetime.now(UTC) else None
    try:
        return await enqueue_job(
            session,
            user_id=user_id,
            job_kind="compile",
            preset_id=preset_id,
            trigger=trigger,
            run_at=run_at,
        )
    except DuplicateJobError:
        # Another request enqueued one at the same moment.
        active = await jobs_repo.get_active_preset_job(
            session, user_id=user_id, preset_id=preset_id, job_kind="compile"
        )
        if active is None:
            raise
        return active


async def cancel_compile(session: AsyncSession, *, user_id: UUID, preset_id: UUID) -> None:
    """Cancel the preset's active compile, if any, and tell its SSE listeners."""
    for job_id in await jobs_repo.cancel_active_preset_jobs(
        session, user_id=user_id, preset_id=preset_id, job_kind="compile"
    ):
        await jobs_repo.notify_job_event(session, job_id=job_id, event_id=None, status="cancelled")


async def enqueue_lb_import_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    filename: str,
    data: bytes,
    role: str,
) -> Job:
    """Store an uploaded export ZIP and enqueue the `lb_import` job that imports it.

    Raises `DuplicateJobError` if an import is already queued or running for the user, and the
    same key errors as `enqueue_job`. Nothing is stored in either case.
    """
    if await jobs_repo.has_active_job(session, user_id=user_id, job_kind="lb_import"):
        raise DuplicateJobError("an import is already in progress")
    async with session.begin_nested():
        upload = await sources_repo.create_upload(
            session, user_id=user_id, filename=filename, data=data
        )
        return await enqueue_job(
            session,
            user_id=user_id,
            job_kind="lb_import",
            payload={"upload_id": str(upload.id), "role": role},
        )


async def get_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_id: UUID,
) -> Job | None:
    return await jobs_repo.get_job(session, user_id=user_id, job_id=job_id)


async def get_running_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_kind: str,
) -> Job | None:
    return await jobs_repo.get_running_job(session, user_id=user_id, job_kind=job_kind)


async def get_job_status(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_id: UUID,
) -> tuple[Job, Run | None, list[RunEvent]] | None:
    job = await jobs_repo.get_job(session, user_id=user_id, job_id=job_id)
    if job is None:
        return None
    run = await jobs_repo.get_run_for_job(session, user_id=user_id, job_id=job_id)
    events = (
        await jobs_repo.list_run_events_for_run(session, user_id=user_id, run_id=run.id)
        if run is not None
        else []
    )
    return job, run, events


async def get_latest_preset_job_status(
    session: AsyncSession,
    *,
    user_id: UUID,
    preset_id: UUID,
    job_kind: str | None = None,
) -> tuple[Job | None, Run | None, list[RunEvent]]:
    preset = await catalogs_repo.get_preset(session, user_id=user_id, preset_id=preset_id)
    if preset is None:
        raise PresetNotFoundError(f"preset {preset_id} not found")
    job = await jobs_repo.get_latest_preset_job(
        session, user_id=user_id, preset_id=preset_id, job_kind=job_kind
    )
    if job is None:
        return None, None, []
    run = await jobs_repo.get_run_for_job(session, user_id=user_id, job_id=job.id)
    events = (
        await jobs_repo.list_run_events_for_run(session, user_id=user_id, run_id=run.id)
        if run is not None
        else []
    )
    return job, run, events


async def list_run_events_for_job(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_id: UUID,
    after_id: int = 0,
) -> list[RunEvent]:
    return await jobs_repo.list_run_events_for_job(
        session,
        user_id=user_id,
        job_id=job_id,
        after_id=after_id,
    )


async def _keep_lease_alive(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: UUID,
    worker_id: str,
    lease_seconds: int,
    on_lease_lost: Callable[[], None] | None = None,
) -> None:
    """Renew the job's lease every third of its length, on short-lived sessions.

    Stops once the worker no longer owns the job and calls `on_lease_lost` so the running handler
    can abort early. Runs until cancelled by `process_one_job`.
    """
    interval = lease_seconds / 3
    while True:
        await asyncio.sleep(interval)
        try:
            async with session_factory() as session:
                owned = await jobs_repo.extend_job_lease(
                    session,
                    job_id=job_id,
                    worker_id=worker_id,
                    lease_seconds=lease_seconds,
                )
                await session.commit()
        except Exception:
            # A transient DB error: try again next tick. The lease has two more intervals.
            log.warning("job %s: could not extend lease", job_id, exc_info=True)
            continue
        if not owned:
            log.warning("job %s: lease lost, worker %s no longer owns it", job_id, worker_id)
            if on_lease_lost is not None:
                on_lease_lost()
            return


async def _finalize_claim(
    session: AsyncSession,
    *,
    job: Job,
    reclaimed: bool,
    spec: JobSpec | None,
    worker_id: str,
) -> bool:
    """Handle what a fresh claim can reveal before running. Returns `True` if the job is done.

    A reclaimed job's previous run is marked failed. A reclaimed job that has used all its
    attempts, or a job with an unregistered kind, fails permanently instead of running.
    """
    last_event_id: int | None = None
    if reclaimed:
        log.warning("job %s: reclaimed after lease expiry (attempt %d)", job.id, job.attempts)
        for stale in await jobs_repo.fail_running_runs(
            session, job_id=job.id, error=LEASE_LOST_MESSAGE
        ):
            event = await jobs_repo.append_run_event(
                session,
                run_id=stale.id,
                user_id=job.user_id,
                step="failed",
                message=f"Failed: {LEASE_LOST_MESSAGE}",
            )
            last_event_id = event.id
    final_error: str | None = None
    if reclaimed and job.attempts > job.max_attempts:
        final_error = LEASE_LOST_MESSAGE
    elif spec is None:
        final_error = f"Unknown job kind '{job.job_kind}'."
    if final_error is None:
        if last_event_id is not None:
            await jobs_repo.notify_job_event(
                session, job_id=job.id, event_id=last_event_id, status="running"
            )
        return False
    log.error("job %s failed without running: %s", job.id, final_error)
    owned = await jobs_repo.finish_job(
        session,
        job_id=job.id,
        worker_id=worker_id,
        status="failed",
        last_error=final_error,
    )
    if owned:
        if spec is not None and spec.on_terminal_failure is not None:
            await spec.on_terminal_failure(session, job)
        await jobs_repo.notify_job_event(
            session, job_id=job.id, event_id=last_event_id, status="failed"
        )
    return True


async def process_one_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    rate_limiter: RateLimiter,
    worker_id: str,
    job_kinds: Sequence[str] | None = None,
) -> bool:
    """Claim and execute a single job. Returns `False` if nothing was runnable.

    The claim sets a lease that a background task renews while the job runs. If the worker dies,
    the lease expires and another worker reclaims the job. Every later write to the job is
    fenced on `claimed_by`, so a worker that lost its job cannot overwrite the new owner's state.
    `job_kinds`, when given, limits the claim to those kinds.
    """
    async with session_factory() as claim_session:
        claimed = await jobs_repo.claim_next_job(
            claim_session,
            worker_id=worker_id,
            lease_seconds=settings.job_lease_seconds,
            job_kinds=job_kinds,
        )
        if claimed is None:
            return False
        job = claimed.job
        spec = JOB_REGISTRY.get(job.job_kind)
        done = await _finalize_claim(
            claim_session,
            job=job,
            reclaimed=claimed.reclaimed,
            spec=spec,
            worker_id=worker_id,
        )
        # Commit the claim immediately so other workers see `status = 'running'`.
        await claim_session.commit()
    if done or spec is None:
        return True
    lease_lost = asyncio.Event()
    exec_task = asyncio.create_task(
        _execute_job(
            session_factory,
            spec=spec,
            job=job,
            settings=settings,
            rate_limiter=rate_limiter,
            worker_id=worker_id,
        )
    )

    def on_lease_lost() -> None:
        lease_lost.set()
        exec_task.cancel()

    heartbeat = asyncio.create_task(
        _keep_lease_alive(
            session_factory,
            job_id=job.id,
            worker_id=worker_id,
            lease_seconds=settings.job_lease_seconds,
            on_lease_lost=on_lease_lost,
        )
    )
    try:
        await exec_task
    except asyncio.CancelledError:
        if not lease_lost.is_set():
            exec_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await exec_task
            raise
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
    return True


async def _execute_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    spec: JobSpec,
    job: Job,
    settings: Settings,
    rate_limiter: RateLimiter,
    worker_id: str,
) -> None:
    job_id = job.id
    user_id = job.user_id
    started = time.monotonic()
    run_id: UUID | None = None
    async with session_factory() as session:
        try:
            run = await jobs_repo.create_run(
                session,
                user_id=user_id,
                job_id=job_id,
                preset_id=job.preset_id,
                attempt=job.attempts,
                pipeline=spec.pipeline,
                trigger=job.trigger,
            )
            this_run_id = run.id
            run_id = this_run_id
            await session.commit()

            async def emit_step(
                step: str,
                message: str,
                payload: dict[str, Any] | None = None,
            ) -> None:
                """Persist a step event and NOTIFY SSE listeners immediately."""
                async with session_factory() as step_session:
                    if not await jobs_repo.is_job_owned(
                        step_session, job_id=job_id, worker_id=worker_id
                    ):
                        raise LeaseLostError(f"job {job_id} lease lost by {worker_id}")
                    event = await jobs_repo.append_run_event(
                        step_session,
                        run_id=this_run_id,
                        user_id=user_id,
                        step=step,
                        message=message,
                        payload=payload,
                    )
                    await jobs_repo.notify_job_event(
                        step_session,
                        job_id=job_id,
                        event_id=event.id,
                        status="running",
                    )
                    # Commit per step so API processes listening on NOTIFY see the row right away.
                    await step_session.commit()

            final_step = await spec.handler(
                JobContext(
                    session=session,
                    session_factory=session_factory,
                    settings=settings,
                    rate_limiter=rate_limiter,
                    job=job,
                    run=run,
                    emit_step=emit_step,
                )
            )
            owned = await jobs_repo.finish_job(
                session,
                job_id=job_id,
                worker_id=worker_id,
                status="succeeded",
            )
            if not owned:
                await session.rollback()
                log.warning("job %s: finished but no longer owned by %s", job_id, worker_id)
                return
            await jobs_repo.finish_run(
                session,
                run_id=this_run_id,
                status="succeeded",
                latency_ms=int((time.monotonic() - started) * 1000),
            )
            if final_step is not None:
                await jobs_repo.append_run_event(
                    session,
                    run_id=this_run_id,
                    user_id=user_id,
                    step=final_step[0],
                    message=final_step[1],
                    payload=final_step[2],
                )
            event = await jobs_repo.append_run_event(
                session,
                run_id=this_run_id,
                user_id=user_id,
                step="completed",
                message=spec.success_message,
            )
            await jobs_repo.notify_job_event(
                session,
                job_id=job_id,
                event_id=event.id,
                status="succeeded",
            )
            await session.commit()
        except asyncio.CancelledError:
            await session.rollback()
            raise
        except LeaseLostError:
            await session.rollback()
            log.warning("job %s: lease lost during execution by %s", job_id, worker_id)
            return
        except Exception as exc:
            await session.rollback()
            await _record_failure(
                session_factory,
                exc,
                spec=spec,
                job=job,
                run_id=run_id,
                worker_id=worker_id,
                latency_ms=int((time.monotonic() - started) * 1000),
            )


async def _record_failure(
    session_factory: async_sessionmaker[AsyncSession],
    exc: Exception,
    *,
    spec: JobSpec,
    job: Job,
    run_id: UUID | None,
    worker_id: str,
    latency_ms: int,
) -> None:
    """Pause the job on a key failure, otherwise retry it or fail it for good.

    Every job, key-pause, cleanup, and run write is fenced: if the worker no longer owns the job,
    the transaction is rolled back and only a warning is logged. `run_id` is `None` when the run
    could not be created.
    """
    job_id = job.id
    message = safe_error_message(exc)
    key_type = key_type_for_exception(exc)
    async with session_factory() as session:
        if key_type is not None:
            owned = await jobs_repo.pause_job(
                session,
                job_id=job_id,
                worker_id=worker_id,
                key_type=key_type.value,
                reason=message,
            )
            if not owned:
                await session.rollback()
                log.warning("job %s: lost to another worker; not recording paused", job_id)
                return
            log.warning("job %s paused on %s key: %s", job_id, key_type.value, message)
            await keys_service.pause_key_and_jobs(
                session,
                user_id=job.user_id,
                key_type=key_type,
                reason=message,
            )
            if spec.on_failure is not None:
                await spec.on_failure(session, job, exc)
            run_status, step, event_message, job_status = (
                "paused",
                "paused",
                f"Paused: {message}",
                "paused",
            )
        else:
            will_retry = job.attempts < job.max_attempts and not isinstance(exc, PermanentJobError)
            job_status = "queued" if will_retry else "failed"
            run_status, step, event_message = "failed", "failed", f"Failed: {message}"
            owned = await jobs_repo.finish_job(
                session,
                job_id=job_id,
                worker_id=worker_id,
                status=job_status,
                last_error=message,
                run_at=(
                    datetime.now(UTC) + timedelta(seconds=RETRY_BACKOFF_SECONDS * job.attempts)
                    if will_retry
                    else None
                ),
            )
            if not owned:
                await session.rollback()
                log.warning("job %s: lost to another worker; not recording %s", job_id, run_status)
                return
            log.exception(
                "job %s failed (attempt %d/%d)",
                job_id,
                job.attempts,
                job.max_attempts,
                exc_info=exc,
            )
            if spec.on_failure is not None:
                await spec.on_failure(session, job, exc)
            if job_status == "failed" and spec.on_terminal_failure is not None:
                await spec.on_terminal_failure(session, job)
        if run_id is not None:
            await jobs_repo.finish_run(
                session,
                run_id=run_id,
                status=run_status,
                latency_ms=latency_ms,
                error=message,
            )
            event = await jobs_repo.append_run_event(
                session,
                run_id=run_id,
                user_id=job.user_id,
                step=step,
                message=event_message,
            )
            await jobs_repo.notify_job_event(
                session,
                job_id=job_id,
                event_id=event.id,
                status=job_status,
            )
        await session.commit()
