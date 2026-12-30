"""Refresh schedule and low-pool rules (#54). Pure functions, no database."""

from datetime import UTC, datetime, timedelta

import pytest

from curio import schedules
from curio.services.jobs import is_low_pool

NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)


def test_the_next_refresh_is_one_interval_after_the_titles_were_saved() -> None:
    assert schedules.next_refresh_at("weekly", refreshed_at=NOW, exhausted_until=None) == (
        NOW + timedelta(days=7)
    )
    assert schedules.next_refresh_at("daily", refreshed_at=NOW, exhausted_until=None) == (
        NOW + timedelta(days=1)
    )


def test_an_exhausted_wait_pushes_the_next_refresh_out_but_never_pulls_it_in() -> None:
    later = NOW + timedelta(days=3)
    assert schedules.next_refresh_at("daily", refreshed_at=NOW, exhausted_until=later) == later
    assert schedules.next_refresh_at("weekly", refreshed_at=NOW, exhausted_until=later) == (
        NOW + timedelta(days=7)
    )


def test_off_has_no_next_refresh_and_a_never_generated_preset_is_due_now() -> None:
    assert schedules.next_refresh_at("off", refreshed_at=NOW, exhausted_until=None) is None
    assert schedules.next_refresh_at("weekly", refreshed_at=None, exhausted_until=None) is None
    later = NOW + timedelta(hours=5)
    assert schedules.next_refresh_at("weekly", refreshed_at=None, exhausted_until=later) == later


@pytest.mark.parametrize(
    ("schedule", "refreshed_ago", "exhausted_in", "due"),
    [
        ("weekly", timedelta(days=8), None, True),
        ("weekly", timedelta(days=6), None, False),
        ("daily", timedelta(days=2), None, True),
        ("off", timedelta(days=60), None, False),
        ("off", None, None, True),  # never generated
        ("weekly", None, timedelta(hours=1), False),  # waiting out a backoff
        ("weekly", timedelta(days=8), timedelta(hours=-1), True),  # the wait is over
    ],
)
def test_a_preset_put_in_a_slot_is_due_when_its_titles_are_older_than_its_schedule(
    schedule: schedules.RefreshSchedule,
    refreshed_ago: timedelta | None,
    exhausted_in: timedelta | None,
    due: bool,
) -> None:
    assert (
        schedules.refresh_due(
            schedule,
            refreshed_at=NOW - refreshed_ago if refreshed_ago is not None else None,
            exhausted_until=NOW + exhausted_in if exhausted_in is not None else None,
            now=NOW,
        )
        is due
    )


@pytest.mark.parametrize(
    ("remaining", "saved", "low"),
    [
        (24, 50, True),
        (25, 50, False),
        (4, 10, True),
        (5, 10, False),
        (0, 0, True),  # an empty preset is low
    ],
)
def test_a_preset_is_low_under_half_of_what_its_last_run_saved(
    remaining: int, saved: int, low: bool
) -> None:
    assert is_low_pool(remaining=remaining, saved=saved, ratio=0.5) is low
