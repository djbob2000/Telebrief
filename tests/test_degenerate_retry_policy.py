# ruff: noqa: S101
"""Retry policy for a degenerate envelope: a short wait and a separate, higher limit."""

from __future__ import annotations

import datetime as dt

from src.processing.retry_policy import decide_retry

NOW = dt.datetime(2026, 12, 12, tzinfo=dt.UTC)


def _decide(kind: str, attempt_count: int, **overrides):
    values = {
        "max_attempts": 2,
        "base_backoff_seconds": 300,
        "max_backoff_seconds": 3600,
        "degenerate_max_attempts": 6,
        "now": NOW,
    }
    values.update(overrides)
    return decide_retry(kind, attempt_count=attempt_count, **values)


def test_degenerate_envelope_waits_the_base_pause_without_growth() -> None:
    decision = _decide("degenerate_envelope", attempt_count=3)
    assert decision.retry is True
    assert decision.exhausted is False
    assert decision.delay_seconds == 300
    assert decision.next_retry_at == NOW + dt.timedelta(seconds=300)


def test_degenerate_envelope_ignores_the_ordinary_attempt_limit() -> None:
    # Two ordinary attempts would exhaust any other failure; a degenerate one does not.
    decision = _decide("degenerate_envelope", attempt_count=2)
    assert decision.exhausted is False


def test_degenerate_envelope_is_exhausted_at_its_own_limit() -> None:
    decision = _decide("degenerate_envelope", attempt_count=6)
    assert decision.retry is False
    assert decision.exhausted is True
    assert decision.next_retry_at is None


def test_account_failures_keep_their_exponential_pause_and_never_exhaust() -> None:
    decision = _decide("quota", attempt_count=3, max_attempts=2)
    assert decision.exhausted is False
    assert decision.delay_seconds == 1200  # 300 * 2 ** (3 - 1)
