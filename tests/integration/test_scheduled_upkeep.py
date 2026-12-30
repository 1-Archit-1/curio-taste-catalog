"""Scheduled upkeep (#54): refresh schedules, active users, and Simkl syncs on activity and daily.

Everything here commits (`audit_session_factory`), because the scheduler claims rows on its own
sessions. Assertions only look at the test's own users, so rows other tests leave don't matter.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from curio.clients.ratelimit import RateLimiter
from curio.db.models.catalogs import CatalogPreset
from curio.db.models.jobs import Job
from curio.db.models.users import User
from curio.repositories import catalogs as catalogs_repo
from curio.repositories import simkl as simkl_repo
from curio.services import catalogs as catalogs_service
from curio.services import jobs as jobs_service
from curio.services import simkl_sync, upkeep
from curio.services import sources as sources_service
from curio.settings import Settings
from tests.integration.lb_support import login, save_committed_tmdb_key, worker_settings
from tests.integration.simkl_support import activities, seed_connection

SessionFactory = async_sessionmaker[AsyncSession]
DRAIN = 100  # claims per kind: enough to drain whatever else is due in the shared database


@pytest.fixture
def settings(migrated_database_url: str, keypair: Any) -> Settings:
    return worker_settings(migrated_database_url, keypair)


async def _user(
    sf: SessionFactory,
    make_committed_user: Callable[[str], Awaitable[Any]],
    keypair: Any,
    *,
    active_ago: timedelta | None = timedelta(minutes=5),
) -> Any:
    provisioned = await make_committed_user(f"upkeep_{uuid4().hex[:8]}")
    await save_committed_tmdb_key(sf, user_id=provisioned.user.id, keypair=keypair)
    if active_ago is not None:
        await _set_user(sf, provisioned.user.id, last_active_at=datetime.now(UTC) - active_ago)
    return provisioned


async def _set_user(sf: SessionFactory, user_id: UUID, **values: Any) -> None:
    async with sf() as s:
        await s.execute(update(User).where(User.id == user_id).values(**values))
        await s.commit()


async def _set_preset(sf: SessionFactory, preset_id: UUID, **values: Any) -> None:
    async with sf() as s:
        await s.execute(update(CatalogPreset).where(CatalogPreset.id == preset_id).values(**values))
        await s.commit()


async def _preset(
    sf: SessionFactory,
    user_id: UUID,
    *,
    slot_id: str | None,
    refresh_schedule: str = "weekly",
    refreshed_ago: timedelta | None = timedelta(hours=1),
) -> UUID:
    """A blank-prompt movie preset whose titles were saved `refreshed_ago` (never, for `None`).
    It is put in the slot before its refresh state is set, so slotting doesn't regenerate it."""
    async with sf() as s:
        preset = await catalogs_service.create_preset(
            s,
            user_id=user_id,
            name=f"Preset {uuid4().hex[:6]}",
            media_type="movie",
            refresh_schedule=refresh_schedule,
        )
        await catalogs_repo.set_titles_refreshed(
            s,
            user_id=user_id,
            preset_id=preset.id,
            refreshed_at=datetime.now(UTC),
            next_refresh_at=None,
        )
        if slot_id is not None:
            await catalogs_service.assign_slot(
                s, user_id=user_id, slot_id=slot_id, preset_id=preset.id
            )
        await s.commit()
    refreshed_at = datetime.now(UTC) - refreshed_ago if refreshed_ago is not None else None
    interval = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}.get(refresh_schedule)
    await _set_preset(
        sf,
        preset.id,
        titles_refreshed_at=refreshed_at,
        next_refresh_at=refreshed_at + interval if refreshed_at and interval else None,
    )
    return preset.id


async def _preset_row(sf: SessionFactory, preset_id: UUID) -> CatalogPreset:
    async with sf() as s:
        preset = await s.scalar(select(CatalogPreset).where(CatalogPreset.id == preset_id))
    assert preset is not None
    return preset


async def _jobs(sf: SessionFactory, user_id: UUID, job_kind: str) -> list[Job]:
    async with sf() as s:
        rows = await s.scalars(
            select(Job)
            .where(Job.user_id == user_id, Job.job_kind == job_kind)
            .order_by(Job.created_at)
        )
        return list(rows)


async def _finish_jobs(sf: SessionFactory, user_id: UUID, *, created_ago: timedelta) -> None:
    """Mark the user's jobs finished, as if they were queued `created_ago`."""
    async with sf() as s:
        await s.execute(
            update(Job)
            .where(Job.user_id == user_id)
            .values(status="succeeded", created_at=datetime.now(UTC) - created_ago)
        )
        await s.commit()


def _near(value: datetime | None, expected: datetime) -> bool:
    return value is not None and abs(value - expected) < timedelta(minutes=1)


# --- Preset refreshes ------------------------------------------------------------------------


async def test_due_presets_in_a_slot_are_refreshed_on_their_schedule(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    due = await _preset(sf, user_id, slot_id="curio_movie_1", refreshed_ago=timedelta(days=8))
    fresh = await _preset(sf, user_id, slot_id="curio_movie_2", refreshed_ago=timedelta(days=2))
    off = await _preset(
        sf, user_id, slot_id="curio_movie_3", refresh_schedule="off", refreshed_ago=None
    )
    unslotted = await _preset(sf, user_id, slot_id=None, refreshed_ago=timedelta(days=8))
    untouched = {p: (await _preset_row(sf, p)).next_refresh_at for p in (fresh, off, unslotted)}

    await upkeep.queue_due_work(sf, max_claims=DRAIN)

    jobs = await _jobs(sf, user_id, "regenerate")
    assert [(j.preset_id, j.trigger) for j in jobs] == [(due, "scheduled")]
    # Claiming pushes the next refresh one interval out, so a refresh that can't run waits.
    assert _near((await _preset_row(sf, due)).next_refresh_at, datetime.now(UTC) + timedelta(7))
    for preset_id, next_refresh_at in untouched.items():
        assert (await _preset_row(sf, preset_id)).next_refresh_at == next_refresh_at

    await _finish_jobs(sf, user_id, created_ago=timedelta(minutes=1))
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert len(await _jobs(sf, user_id, "regenerate")) == 1


async def test_a_daily_preset_waits_for_its_exhausted_backoff_then_refreshes(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    preset_id = await _preset(
        sf,
        user_id,
        slot_id="curio_movie_1",
        refresh_schedule="daily",
        refreshed_ago=timedelta(days=2),
    )
    # The last run found nothing new: its next refresh is when the wait ends, not after a day.
    until = datetime.now(UTC) + timedelta(hours=10)
    await _set_preset(
        sf, preset_id, exhausted_streak=2, exhausted_until=until, next_refresh_at=until
    )
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert await _jobs(sf, user_id, "regenerate") == []

    # The wait is over: the scheduler wakes it with no other event.
    past = datetime.now(UTC) - timedelta(minutes=1)
    await _set_preset(sf, preset_id, exhausted_until=past, next_refresh_at=past)
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert [j.trigger for j in await _jobs(sf, user_id, "regenerate")] == ["scheduled"]


async def test_inactive_users_get_no_scheduled_work(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair, active_ago=timedelta(days=15))).user.id
    await _preset(sf, user_id, slot_id="curio_movie_1", refreshed_ago=timedelta(days=30))
    await seed_connection(sf, keypair, user_id)

    await upkeep.queue_due_work(sf, max_claims=DRAIN)

    assert await _jobs(sf, user_id, "regenerate") == []
    assert await _jobs(sf, user_id, "simkl_sync") == []


async def test_putting_a_preset_in_a_slot_regenerates_it_only_when_its_titles_are_stale(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    stale = await _preset(sf, user_id, slot_id=None, refreshed_ago=timedelta(days=8))
    fresh = await _preset(sf, user_id, slot_id=None, refreshed_ago=timedelta(days=1))
    never = await _preset(sf, user_id, slot_id=None, refreshed_ago=None)
    waiting = await _preset(sf, user_id, slot_id=None, refreshed_ago=None)
    await _set_preset(
        sf, waiting, exhausted_streak=1, exhausted_until=datetime.now(UTC) + timedelta(hours=5)
    )

    for slot_id, preset_id in (
        ("curio_movie_1", stale),
        ("curio_movie_2", fresh),
        ("curio_movie_3", never),
    ):
        async with sf() as s:
            await catalogs_service.assign_slot(
                s, user_id=user_id, slot_id=slot_id, preset_id=preset_id
            )
            await s.commit()
    async with sf() as s:
        await catalogs_service.assign_slot(
            s, user_id=user_id, slot_id="curio_movie_1", preset_id=waiting
        )
        await s.commit()

    jobs = await _jobs(sf, user_id, "regenerate")
    assert sorted((str(j.preset_id), j.trigger) for j in jobs) == sorted(
        [(str(stale), "scheduled"), (str(never), "scheduled")]
    )


async def test_changing_the_schedule_moves_the_next_refresh(
    audit_session_factory, make_committed_user, keypair, committed_client
) -> None:
    sf = audit_session_factory
    user = await _user(sf, make_committed_user, keypair)
    preset_id = await _preset(
        sf, user.user.id, slot_id="curio_movie_1", refreshed_ago=timedelta(days=2)
    )
    refreshed_at = (await _preset_row(sf, preset_id)).titles_refreshed_at
    assert refreshed_at is not None
    await login(committed_client, user.login_token)

    resp = await committed_client.patch(
        f"/api/presets/{preset_id}", json={"refresh_schedule": "daily"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["refresh_schedule"] == "daily"
    assert resp.json()["titles_refreshed_at"] is not None
    assert (await _preset_row(sf, preset_id)).next_refresh_at == refreshed_at + timedelta(days=1)

    resp = await committed_client.patch(
        f"/api/presets/{preset_id}", json={"refresh_schedule": "off"}
    )
    assert resp.json()["refresh_schedule"] == "off"
    assert (await _preset_row(sf, preset_id)).next_refresh_at is None

    resp = await committed_client.patch(
        f"/api/presets/{preset_id}", json={"refresh_schedule": "hourly"}
    )
    assert resp.status_code == 422
    resp = await committed_client.patch(
        f"/api/presets/{preset_id}", json={"refresh_schedule": None}
    )
    assert resp.status_code == 422

    created = await committed_client.post(
        "/api/presets", json={"name": "Daily Picks", "media_type": "movie"}
    )
    assert created.json()["refresh_schedule"] == "weekly"


# --- Activity and Simkl ----------------------------------------------------------------------


async def test_activity_is_written_hourly_and_queues_a_simkl_sync_every_6_hours(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair, active_ago=None)).user.id
    await seed_connection(sf, keypair, user_id)

    async def record() -> datetime | None:
        async with sf() as s:
            await upkeep.record_activity(s, user_id=user_id)
            await s.commit()
            user = await s.scalar(select(User).where(User.id == user_id))
        assert user is not None
        return user.last_active_at

    first = await record()
    assert _near(first, datetime.now(UTC))
    assert [j.trigger for j in await _jobs(sf, user_id, "simkl_sync")] == ["activity"]

    # Within the hour nothing is written, so nothing is queued either.
    await _finish_jobs(sf, user_id, created_ago=timedelta(hours=7))
    assert await record() == first
    assert len(await _jobs(sf, user_id, "simkl_sync")) == 1

    # An hour later the visit is written; the last sync was queued 7 hours ago, so another one.
    await _set_user(sf, user_id, last_active_at=datetime.now(UTC) - timedelta(hours=2))
    await record()
    assert [j.trigger for j in await _jobs(sf, user_id, "simkl_sync")] == ["activity", "activity"]

    # A sync queued an hour ago, whatever its trigger, holds the next one back.
    await _finish_jobs(sf, user_id, created_ago=timedelta(hours=1))
    await _set_user(sf, user_id, last_active_at=datetime.now(UTC) - timedelta(hours=2))
    await record()
    assert len(await _jobs(sf, user_id, "simkl_sync")) == 2


async def test_a_reconnect_needed_connection_gets_no_automatic_sync(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair, active_ago=None)).user.id
    await seed_connection(sf, keypair, user_id)
    async with sf() as s:
        await simkl_repo.record_sync_failure(
            s, user_id=user_id, error="Reconnect", needs_reconnect=True
        )
        await s.commit()
        await upkeep.record_activity(s, user_id=user_id)
        await s.commit()
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert await _jobs(sf, user_id, "simkl_sync") == []


async def test_active_users_get_a_daily_simkl_sync(
    audit_session_factory, make_committed_user, keypair
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    await seed_connection(sf, keypair, user_id)

    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert [j.trigger for j in await _jobs(sf, user_id, "simkl_sync")] == ["scheduled"]

    # An activity sync two hours ago pushes the daily one back.
    await _finish_jobs(sf, user_id, created_ago=timedelta(hours=2))
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert len(await _jobs(sf, user_id, "simkl_sync")) == 1

    await _finish_jobs(sf, user_id, created_ago=timedelta(hours=25))
    await upkeep.queue_due_work(sf, max_claims=DRAIN)
    assert [j.trigger for j in await _jobs(sf, user_id, "simkl_sync")] == [
        "scheduled",
        "scheduled",
    ]


async def test_catalog_requests_and_web_app_visits_count_as_activity(
    audit_session_factory, make_committed_user, keypair, committed_client
) -> None:
    sf = audit_session_factory
    addon_user = await _user(sf, make_committed_user, keypair, active_ago=None)
    web_user = await _user(sf, make_committed_user, keypair, active_ago=None)

    resp = await committed_client.get(
        f"/{addon_user.user.addon_token}/catalog/movie/curio_movie_1.json"
    )
    assert resp.status_code == 200
    await login(committed_client, web_user.login_token)
    assert (await committed_client.get("/api/presets")).status_code == 200

    async with sf() as s:
        users = {
            u.id: u.last_active_at
            for u in await s.scalars(
                select(User).where(User.id.in_([addon_user.user.id, web_user.user.id]))
            )
        }
    assert all(_near(at, datetime.now(UTC)) for at in users.values()), users


# --- Clearing the wait -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("handler", "module", "attr", "simkl_snapshot", "clears"),
    [
        (jobs_service._run_lb_import, sources_service, "run_lb_import_job", None, True),
        # No snapshot: the first sync after connecting (or Full resync) pulls the whole library.
        (jobs_service._run_simkl_sync, simkl_sync, "run_sync_job", None, True),
        (jobs_service._run_simkl_sync, simkl_sync, "run_sync_job", activities(), False),
    ],
)
async def test_an_import_or_a_full_simkl_sync_clears_the_wait(
    audit_session_factory,
    make_committed_user,
    keypair,
    settings,
    monkeypatch: pytest.MonkeyPatch,
    handler,
    module,
    attr,
    simkl_snapshot,
    clears,
) -> None:
    sf = audit_session_factory
    user_id = (await _user(sf, make_committed_user, keypair)).user.id
    preset_id = await _preset(sf, user_id, slot_id=None, refreshed_ago=timedelta(days=1))
    until = datetime.now(UTC) + timedelta(days=10)
    await _set_preset(
        sf, preset_id, exhausted_streak=3, exhausted_until=until, next_refresh_at=until
    )
    if handler is jobs_service._run_simkl_sync:
        await seed_connection(sf, keypair, user_id, snapshot=simkl_snapshot)

    async def fake_handler(session: AsyncSession, **_: Any):
        return ("done", "Done.", None)

    monkeypatch.setattr(module, attr, fake_handler)
    async with sf() as s:
        ctx = jobs_service.JobContext(
            session=s,
            session_factory=sf,
            settings=settings,
            rate_limiter=RateLimiter(1000),
            job=Job(user_id=user_id, job_kind="lb_import"),
            run=None,  # type: ignore[arg-type]
            emit_step=None,  # type: ignore[arg-type]
        )
        assert await handler(ctx) == ("done", "Done.", None)
        await s.commit()

    preset = await _preset_row(sf, preset_id)
    if clears:
        assert (preset.exhausted_streak, preset.exhausted_until) == (0, None)
        assert preset.titles_refreshed_at is not None
        assert preset.next_refresh_at == preset.titles_refreshed_at + timedelta(days=7)
    else:
        assert (preset.exhausted_streak, preset.exhausted_until) == (3, until)
