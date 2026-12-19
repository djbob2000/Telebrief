# ruff: noqa: S101
"""Single-story re-send policy for invalid Gate stories."""

from __future__ import annotations

import datetime as dt

import pytest
from authority_fakes import (
    KEY,
    STORY_ID,
    Retries,
    Triage,
    build_service,
    keep_batch,
    now,
    retry_state,
    scope_patch,
    target,
)

from src.processing import event_authority
from src.processing.event_authority import singleton_recoverable_story_ids
from src.processing.event_triage import StoryGateBatchResult


def _batch_result() -> StoryGateBatchResult:
    return StoryGateBatchResult(
        results=(),
        deferred_story_ids=(1, 2, 3),
        missing_story_ids=(1,),
        invalid_story_ids=(2, 3),
        invalid_reasons={2: "drop_without_valid_brief", 3: "unsupported_publish_extraction"},
    )


def test_singleton_recovery_on_re_sends_missing_and_invalid_stories():
    # Story 3 is re-sent too: its request now says which check refused the answer.
    assert singleton_recoverable_story_ids(_batch_result()) == {1, 2, 3}


def test_singleton_recovery_off_re_sends_only_missing_stories():
    assert singleton_recoverable_story_ids(_batch_result(), invalid_recovery_enabled=False) == {1}


@pytest.mark.asyncio
async def test_refused_story_is_re_sent_with_the_reason_of_the_refusal():
    requests: list[str | None] = []

    class RecordingTriage(Triage):
        async def triage_stories_batch(self, _conn, states, **kwargs):
            requests.append(kwargs.get("refused_reason"))
            return await super().triage_stories_batch(_conn, states, **kwargs)

    refused = StoryGateBatchResult(
        results=(),
        deferred_story_ids=(STORY_ID,),
        batch_error_kind="invalid_response",
        invalid_story_ids=(STORY_ID,),
        invalid_reasons={STORY_ID: "unsupported_publish_extraction"},
    )
    retries = Retries()
    service, _ = build_service(
        singleton_enabled=True,
        responses=[],
        retries=retries,
        triage=RecordingTriage([refused, keep_batch()]),
    )
    with scope_patch():
        result = await service.process_batch([target()], mode="background")

    assert requests == [None, "unsupported_publish_extraction"]
    assert result.stats.singleton_recovered == 1
    assert retries.failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("attempts", "alerts"), [(0, 0), (5, 1)])
async def test_alert_is_sent_only_when_a_story_runs_out_of_attempts(monkeypatch, attempts, alerts):
    sent: list[str] = []
    monkeypatch.setattr(event_authority, "notify_admins", lambda text, **_: sent.append(text))
    states = (
        {
            KEY: retry_state(
                attempt_count=attempts,
                exhausted_at=None,
                next_retry_at=now() - dt.timedelta(minutes=1),
            )
        }
        if attempts
        else {}
    )
    unreadable = StoryGateBatchResult(
        results=(), deferred_story_ids=(STORY_ID,), batch_error_kind="degenerate_envelope"
    )
    service, _ = build_service(
        singleton_enabled=True, responses=[unreadable], retries=Retries(states)
    )
    with scope_patch():
        await service.process_batch([target()], mode="background")

    assert len(sent) == alerts
