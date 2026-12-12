# ruff: noqa: S101
"""The model that answered is recorded, even for an answer without text."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from src.ai_providers import (
    EmptyCompletionError,
    OpenAIProvider,
    ProviderCascadeError,
    ProviderSlotFailure,
    TokenBudgetExhaustedError,
    classify_provider_failure,
    envelope_facts_of_failure,
)
from src.llm_usage import (
    LLMUsageRecorder,
    close_llm_usage_recorder,
    install_llm_usage_recorder,
    usage_record_from_response,
)

REQUESTED = "deepseek/deepseek-v4.1-flash-1017:floor"
ROUTED = "nvidia/nemotron-3.5-super-vl:free"


def _response(*, content: str, finish_reason: str = "stop", model: str = ROUTED):
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        prompt_tokens_details=None,
        completion_tokens_details=None,
        cost=0.001,
    )
    message = SimpleNamespace(content=content, refusal=None)
    return SimpleNamespace(
        id="gen-1",
        model=model,
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
        usage=usage,
    )


class _Completions:
    def __init__(self, response) -> None:
        self.response = response

    async def create(self, **kwargs):
        return self.response


def _provider(response) -> OpenAIProvider:
    provider = OpenAIProvider(
        api_key="test-key",
        logger=logging.getLogger("test_routed_model"),
        base_url="https://openrouter.ai/api/v1",
    )
    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(response)))
    return provider


@pytest.mark.asyncio
async def test_routed_model_is_recorded_and_the_slot_stays_the_requested_name():
    batches: list = []

    async def writer(records):
        batches.append(list(records))

    recorder = LLMUsageRecorder(writer, flush_delay=3600)
    install_llm_usage_recorder(recorder)
    try:
        provider = _provider(_response(content='{"results": []}'))
        await provider.chat_completion(
            messages=[{"role": "user", "content": "hi"}], model=REQUESTED
        )
    finally:
        await close_llm_usage_recorder(recorder)

    assert provider.last_metadata["actual_model"] == REQUESTED
    assert provider.last_metadata["routed_model"] == ROUTED
    [[record]] = batches
    assert record.model == REQUESTED
    assert record.routed_model == ROUTED


@pytest.mark.asyncio
async def test_empty_answer_at_the_token_cap_is_recorded_and_carries_its_model():
    batches: list = []

    async def writer(records):
        batches.append(list(records))

    recorder = LLMUsageRecorder(writer, flush_delay=3600)
    install_llm_usage_recorder(recorder)
    try:
        provider = _provider(_response(content="", finish_reason="length"))
        with pytest.raises(TokenBudgetExhaustedError) as caught:
            await provider.chat_completion(
                messages=[{"role": "user", "content": "hi"}], model=REQUESTED
            )
    finally:
        await close_llm_usage_recorder(recorder)

    assert caught.value.routed_model == ROUTED
    assert caught.value.finish_reason == "length"
    [[record]] = batches  # the spent tokens are accounted although no text came back
    assert record.routed_model == ROUTED
    assert record.finish_reason == "length"


@pytest.mark.asyncio
async def test_empty_answer_without_the_cap_is_an_empty_completion():
    provider = _provider(_response(content="", finish_reason="stop"))
    with pytest.raises(EmptyCompletionError) as caught:
        await provider.chat_completion(
            messages=[{"role": "user", "content": "hi"}], model=REQUESTED
        )
    assert caught.value.routed_model == ROUTED
    assert classify_provider_failure(caught.value) == "empty_completion"


def test_usage_record_takes_the_routed_model_it_is_given():
    # The caller decides what the router's answer means; the record stores that value.
    given = usage_record_from_response(
        _response(content="x"),
        provider="p",
        model="m",
        elapsed_seconds=None,
        finish_reason=None,
        routed_model=ROUTED,
    )
    assert given.routed_model == ROUTED
    absent = usage_record_from_response(
        _response(content="x"),
        provider="p",
        model="m",
        elapsed_seconds=None,
        finish_reason=None,
    )
    assert absent.routed_model is None


def test_cascade_failure_reports_the_facts_of_its_newest_degenerate_slot():
    cascade = ProviderCascadeError(
        "All AI provider slots failed",
        failure_kinds=["empty_completion"],
        failure_labels=["slot-a"],
        slot_failures=[
            ProviderSlotFailure(
                slot="slot-a",
                kind="empty_completion",
                exception_type="EmptyCompletionError",
                routed_model=ROUTED,
                completion_tokens=12000,
                finish_reason="stop",
            )
        ],
    )
    assert envelope_facts_of_failure(cascade) == (ROUTED, 12000, "stop")
    assert envelope_facts_of_failure(RuntimeError("plain")) == (None, None, None)
