"""Deterministic retry and quarantine policy for Event-First stages."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

# Failures of the provider account, not of one request.
ACCOUNT_LEVEL_ERROR_KINDS = frozenset({"quota", "auth"})
# A model answer with no readable JSON: the Story was never judged.
DEGENERATE_ENVELOPE_KINDS = frozenset({"degenerate_envelope"})


@dataclass(frozen=True)
class RetryDecision:
    """Disposition after one failed stage call."""

    retry: bool
    exhausted: bool
    delay_seconds: int
    next_retry_at: dt.datetime | None


def decide_retry(
    error_kind: str,
    *,
    attempt_count: int,
    max_attempts: int,
    base_backoff_seconds: int,
    max_backoff_seconds: int,
    degenerate_max_attempts: int = 6,
    now: dt.datetime | None = None,
) -> RetryDecision:
    """Return whether the next periodic cycle may retry this assignment.

    An account-level failure (empty balance, rate limit, rejected key) says nothing
    about the Story, so it never exhausts the assignment: the Story keeps waiting
    with a capped backoff until the account works again. A degenerate answer says
    nothing about the Story either, so it waits too; the separate, higher limit
    exists only for a Story that makes every model degenerate in turn.
    """
    if error_kind in DEGENERATE_ENVELOPE_KINDS:
        current = now or dt.datetime.now(dt.timezone.utc)
        if attempt_count >= degenerate_max_attempts:
            return RetryDecision(retry=False, exhausted=True, delay_seconds=0, next_retry_at=None)
        delay = min(max(0, base_backoff_seconds), max_backoff_seconds)
        return RetryDecision(
            retry=True,
            exhausted=False,
            delay_seconds=delay,
            next_retry_at=current + dt.timedelta(seconds=delay),
        )

    if error_kind in ACCOUNT_LEVEL_ERROR_KINDS:
        delay = min(
            max(0, base_backoff_seconds) * (2 ** min(max(0, attempt_count - 1), 16)),
            max_backoff_seconds,
        )
        current = now or dt.datetime.now(dt.timezone.utc)
        return RetryDecision(
            retry=True,
            exhausted=False,
            delay_seconds=delay,
            next_retry_at=current + dt.timedelta(seconds=delay),
        )

    if attempt_count >= max_attempts:
        return RetryDecision(retry=False, exhausted=True, delay_seconds=0, next_retry_at=None)

    if error_kind in {"server", "timeout"}:
        delay = min(
            max(0, base_backoff_seconds) * (2 ** max(0, attempt_count - 1)),
            max_backoff_seconds,
        )
    else:
        delay = min(max(0, base_backoff_seconds), max_backoff_seconds)

    current = now or dt.datetime.now(dt.timezone.utc)
    return RetryDecision(
        retry=True,
        exhausted=False,
        delay_seconds=delay,
        next_retry_at=current + dt.timedelta(seconds=delay),
    )
