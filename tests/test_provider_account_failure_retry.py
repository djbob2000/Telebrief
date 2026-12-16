# ruff: noqa: S101
"""An empty provider balance must delay Stories, never exhaust them."""

from __future__ import annotations

import datetime as dt

import pytest

from src.ai_providers import ProviderCascadeError, classify_provider_failure
from src.processing.retry_policy import decide_retry

NOW = dt.datetime(2026, 12, 2, 12, 0, tzinfo=dt.timezone.utc)

# Shape of the OpenRouter 402 seen in production on 28 Nov – 2 Dec 2026.
OPENROUTER_402 = (
    "Error code: 402 - This request requires more credits, or fewer max_tokens. "
    "You requested up to 12288 tokens, but can only afford 1241."
)


def test_openrouter_402_is_quota_not_token_budget() -> None:
    assert classify_provider_failure(RuntimeError(OPENROUTER_402)) == "quota"


def test_cascade_error_uses_slot_kinds() -> None:
    exc = ProviderCascadeError(
        "All AI provider slots failed: openrouter-processing (APIStatusError)",
        failure_kinds=("quota",),
        failure_labels=("openrouter-processing",),
    )
    assert classify_provider_failure(exc) == "quota"


def test_plain_token_budget_still_classified() -> None:
    assert classify_provider_failure(RuntimeError("finish_reason=length")) == "token_budget"


@pytest.mark.parametrize("kind", ["quota", "auth"])
def test_account_failure_never_exhausts(kind: str) -> None:
    for attempt in (1, 2, 5, 50, 500):
        decision = decide_retry(
            kind,
            attempt_count=attempt,
            max_attempts=2,
            base_backoff_seconds=300,
            max_backoff_seconds=3_600,
            now=NOW,
        )
        assert decision.retry and not decision.exhausted
        assert decision.next_retry_at is not None
        assert 0 < decision.delay_seconds <= 3_600


def test_story_level_failure_still_exhausts() -> None:
    decision = decide_retry(
        "invalid_response",
        attempt_count=2,
        max_attempts=2,
        base_backoff_seconds=300,
        max_backoff_seconds=3_600,
        now=NOW,
    )
    assert decision.exhausted and not decision.retry
