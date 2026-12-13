# ruff: noqa: S101
"""A degenerate Gate batch waits like an account failure would not: no provider failure, no exhaustion."""

from __future__ import annotations

import datetime as dt

import pytest
from authority_fakes import (
    KEY,
    STORY_ID,
    Retries,
    build_service,
    now,
    retry_state,
    scope_patch,
    target,
)

from src.jobs.event_authority import authority_block_reason
from src.processing.event_triage import StoryGateBatchResult


@pytest.fixture(autouse=True)
def _edition_scope():
    with scope_patch():
        yield


def degenerate_batch() -> StoryGateBatchResult:
    return StoryGateBatchResult(
        results=(),
        deferred_story_ids=(STORY_ID,),
        batch_error_kind="degenerate_envelope",
        invalid_story_ids=(),
        degenerate_routed_model="model/bad",
    )


@pytest.mark.asyncio
async def test_degenerate_batch_waits_without_a_provider_failure():
    retries = Retries()
    service, triage = build_service(
        singleton_enabled=True, responses=[degenerate_batch()], retries=retries
    )

    result = await service.process_batch([target()], mode="background")

    assert triage.story_counts == [1]  # no singleton re-send for an unreadable answer
    assert result.stats.degenerate_envelopes == 1
    assert result.stats.provider_failures == 0
    assert result.stats.invalid_unresolved == 0
    assert result.stats.newly_exhausted == 0
    assert authority_block_reason(result.stats, remaining_gap=1) != "provider_failure"
    [failure] = retries.failures
    assert failure["error_kind"] == "degenerate_envelope"
    assert failure["exhausted"] is False
    assert failure["next_retry_at"] is not None


@pytest.mark.asyncio
async def test_degenerate_story_is_exhausted_only_at_the_separate_limit():
    retries = Retries(
        {
            KEY: retry_state(
                attempt_count=5,  # the next cycle is the sixth degenerate one
                exhausted_at=None,
                next_retry_at=now() - dt.timedelta(minutes=1),
            )
        }
    )
    service, _ = build_service(
        singleton_enabled=True, responses=[degenerate_batch()], retries=retries
    )

    result = await service.process_batch([target()], mode="background")

    [failure] = retries.failures
    assert failure["exhausted"] is True
    assert result.stats.newly_exhausted == 1


def truncated_batch() -> StoryGateBatchResult:
    return StoryGateBatchResult(
        results=(),
        deferred_story_ids=(STORY_ID,),
        batch_error_kind="degenerate_envelope",
        invalid_story_ids=(STORY_ID,),
        invalid_reasons={STORY_ID: "truncated_envelope"},
        degenerate_routed_model="model/bad",
    )


@pytest.mark.asyncio
async def test_cut_off_batch_is_re_sent_alone_before_it_defers():
    retries = Retries()
    service, triage = build_service(
        singleton_enabled=True,
        responses=[truncated_batch(), truncated_batch()],
        retries=retries,
    )

    result = await service.process_batch([target()], mode="background")

    # The batch call, then one single-story call that gets the lower output cap.
    assert triage.story_counts == [1, 1]
    assert triage.max_output_tokens[1] is not None  # the single call carries a cap
    assert result.stats.singleton_calls == 1
    # Still cut off when alone: the Story is isolated as a durable degenerate failure.
    assert result.stats.unresolved == 1
    [failure] = retries.failures
    assert failure["error_kind"] == "degenerate_envelope"
