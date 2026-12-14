# ruff: noqa: S101
"""Envelope check and bounded re-ask of background JSON answers, without any network."""

from __future__ import annotations

import pytest

from src.ai_providers import (
    EmptyCompletionError,
    ProviderCascadeError,
    TokenBudgetExhaustedError,
)
from src.processing.response_envelope import (
    EXCLUDED_ROUTED_MODELS,
    MAX_EXCLUDED_MODEL_REASKS,
    EnvelopeAttempt,
    classify_json_envelope,
    complete_json_envelope,
    is_degenerate_provider_failure,
)


class ScriptedAI:
    """Answers each call with the next scripted (value, routed_model) pair."""

    def __init__(self, script: list[tuple[object, str | None]]) -> None:
        self.script = list(script)
        self.calls = 0
        self.last_metadata: dict[str, object] = {}

    async def ask(self) -> str:
        self.calls += 1
        value, routed = self.script.pop(0)
        self.last_metadata = {
            "routed_model": routed,
            "completion_tokens": 9,
            "finish_reason": "stop",
        }
        if isinstance(value, BaseException):
            raise value
        assert isinstance(value, str)
        return value


GOOD = '{"results": []}'


def test_blank_answers_are_empty() -> None:
    assert classify_json_envelope("") == "empty"
    assert classify_json_envelope("   \n") == "empty"
    assert classify_json_envelope(None) == "empty"


def test_unreadable_answers_are_unparsable() -> None:
    assert classify_json_envelope("not json at all") == "unparsable"
    assert classify_json_envelope("{") == "unparsable"


def test_answer_cut_off_at_the_token_cap_is_unparsable() -> None:
    cut = '{"results": [{"story_id": 10, "scope": "LOC'
    assert classify_json_envelope(cut) == "unparsable"


@pytest.mark.parametrize(
    "raw",
    [GOOD, "[]", '```json\n{"results": []}\n```', "null"],
)
def test_readable_answers_are_usable(raw: str) -> None:
    # "null" parses; the stage rejects its shape, which is a semantic matter.
    assert classify_json_envelope(raw) == "usable"


@pytest.mark.parametrize(
    "exc",
    [
        TokenBudgetExhaustedError("cut off"),
        EmptyCompletionError("no content"),
        ProviderCascadeError("all slots", failure_kinds=("token_budget",)),
        ProviderCascadeError("all slots", failure_kinds=("empty_completion", "token_budget")),
    ],
)
def test_empty_or_capped_answers_are_degenerate(exc: BaseException) -> None:
    assert is_degenerate_provider_failure(exc)


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("quota exceeded"),
        ProviderCascadeError("all slots", failure_kinds=("quota",)),
        ProviderCascadeError("mixed", failure_kinds=("token_budget", "timeout")),
        ProviderCascadeError("nothing", failure_kinds=()),
    ],
)
def test_account_and_transport_failures_are_not_degenerate(exc: BaseException) -> None:
    assert not is_degenerate_provider_failure(exc)


@pytest.mark.asyncio
async def test_usable_answer_is_returned_without_a_reask() -> None:
    ai = ScriptedAI([(GOOD, "model/a")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 1
    assert outcome.degenerate is False
    assert outcome.raw == GOOD
    assert outcome.attempts[0].kind == "usable"
    assert outcome.attempts[0].routed_model == "model/a"


@pytest.mark.asyncio
async def test_empty_then_usable_costs_exactly_one_reask() -> None:
    ai = ScriptedAI([("", "model/bad"), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 2
    assert outcome.degenerate is False
    assert [a.kind for a in outcome.attempts] == ["empty", "usable"]
    assert outcome.attempts[0].routed_model == "model/bad"
    assert outcome.attempts[1].routed_model == "model/good"


@pytest.mark.asyncio
async def test_spent_budget_returns_degenerate_with_every_attempt() -> None:
    ai = ScriptedAI([("", "model/bad")] * 3)
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 3
    assert outcome.degenerate is True
    assert outcome.raw is None
    assert len(outcome.attempts) == 3


@pytest.mark.asyncio
async def test_zero_budget_makes_a_single_call() -> None:
    ai = ScriptedAI([("", "model/bad"), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=0, retry_min_seconds=45
    )
    assert ai.calls == 1
    assert outcome.degenerate is True


@pytest.mark.asyncio
async def test_short_remaining_time_stops_the_reask() -> None:
    ai = ScriptedAI([("", "model/bad"), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask,
        ai=ai,
        stage="t",
        max_envelope_retries=2,
        retry_min_seconds=45,
        remaining_seconds=lambda: 10.0,
    )
    assert ai.calls == 1
    assert outcome.degenerate is True


@pytest.mark.asyncio
async def test_first_call_is_made_even_without_time_left() -> None:
    ai = ScriptedAI([(GOOD, "model/a")])
    outcome = await complete_json_envelope(
        ai.ask,
        ai=ai,
        stage="t",
        max_envelope_retries=2,
        retry_min_seconds=45,
        remaining_seconds=lambda: 0.0,
    )
    assert ai.calls == 1
    assert outcome.degenerate is False


@pytest.mark.asyncio
async def test_degenerate_exception_is_reasked_and_keeps_its_model_facts() -> None:
    failure = EmptyCompletionError("no content")
    failure.routed_model = "model/bad"
    failure.completion_tokens = 12000
    failure.finish_reason = "stop"
    ai = ScriptedAI([(failure, None), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 2
    assert outcome.attempts[0].kind == "degenerate_failure"
    assert outcome.attempts[0].routed_model == "model/bad"
    assert outcome.attempts[0].completion_tokens == 12000
    assert outcome.degenerate is False


@pytest.mark.asyncio
async def test_account_failure_propagates_without_a_reask() -> None:
    ai = ScriptedAI([(RuntimeError("quota exceeded"), None), (GOOD, "model/good")])
    with pytest.raises(RuntimeError, match="quota"):
        await complete_json_envelope(
            ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
        )
    assert ai.calls == 1


@pytest.mark.asyncio
async def test_on_attempt_sees_every_call_in_order() -> None:
    seen: list[EnvelopeAttempt] = []
    ai = ScriptedAI([("", "model/bad"), ("", "model/bad"), (GOOD, "model/good")])
    await complete_json_envelope(
        ai.ask,
        ai=ai,
        stage="t",
        max_envelope_retries=2,
        retry_min_seconds=45,
        on_attempt=seen.append,
    )
    assert [a.attempt for a in seen] == [1, 2, 3]
    assert [a.kind for a in seen] == ["empty", "empty", "usable"]


class CutOffAI:
    """Every call returns a truncated answer and reports the token cap as its finish reason."""

    def __init__(self) -> None:
        self.calls = 0
        self.last_metadata: dict[str, object] = {
            "routed_model": "model/bad",
            "finish_reason": "length",
            "completion_tokens": 12288,
        }

    async def ask(self) -> str:
        self.calls += 1
        return '{"results": [{"story_id": 1'


@pytest.mark.asyncio
async def test_cut_off_answer_is_not_reasked_even_with_budget_left() -> None:
    ai = CutOffAI()
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 1
    assert outcome.degenerate is True
    assert outcome.truncated is True
    assert outcome.attempts[0].truncated is True


@pytest.mark.asyncio
async def test_empty_answer_is_still_reasked_and_is_not_truncated() -> None:
    ai = ScriptedAI([("", "model/bad"), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 2
    assert outcome.truncated is False
    assert all(not attempt.truncated for attempt in outcome.attempts)


NANO = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"


@pytest.mark.asyncio
async def test_readable_answer_from_an_excluded_model_is_discarded() -> None:
    assert NANO in EXCLUDED_ROUTED_MODELS
    ai = ScriptedAI([(GOOD, NANO), (GOOD, "model/good")])
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 2
    assert outcome.attempts[0].kind == "excluded_model"
    assert outcome.attempts[0].routed_model == NANO
    assert outcome.degenerate is False
    assert outcome.raw == GOOD


@pytest.mark.asyncio
async def test_excluded_answers_do_not_spend_the_reask_budget() -> None:
    script: list[tuple[object, str | None]] = [
        (GOOD, NANO),
        ("", "model/bad"),
        (GOOD, NANO),
        (GOOD, NANO),
        ("", "model/bad"),
        (GOOD, "model/good"),
    ]
    ai = ScriptedAI(script)
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == 6
    assert outcome.degenerate is False
    assert outcome.raw == GOOD


@pytest.mark.asyncio
async def test_cut_off_answer_from_an_excluded_model_is_reasked_not_split() -> None:
    ai = CutOffAI()
    ai.last_metadata["routed_model"] = NANO
    calls_before_good = 3

    async def ask() -> str:
        if ai.calls == calls_before_good:
            ai.calls += 1
            ai.last_metadata = {"routed_model": "model/good", "finish_reason": "stop"}
            return GOOD
        return await ai.ask()

    outcome = await complete_json_envelope(
        ask, ai=ai, stage="t", max_envelope_retries=0, retry_min_seconds=45
    )
    assert ai.calls == calls_before_good + 1
    assert outcome.degenerate is False
    assert not any(attempt.truncated for attempt in outcome.attempts)


@pytest.mark.asyncio
async def test_excluded_model_on_every_call_ends_degenerate_without_truncation() -> None:
    ai = ScriptedAI([(GOOD, NANO)] * (MAX_EXCLUDED_MODEL_REASKS + 1))
    outcome = await complete_json_envelope(
        ai.ask, ai=ai, stage="t", max_envelope_retries=2, retry_min_seconds=45
    )
    assert ai.calls == MAX_EXCLUDED_MODEL_REASKS + 1
    assert outcome.degenerate is True
    assert outcome.truncated is False
    assert all(attempt.kind == "excluded_model" for attempt in outcome.attempts)
