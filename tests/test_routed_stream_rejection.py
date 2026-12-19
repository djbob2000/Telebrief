# ruff: noqa: S101
"""A rejected free-router member is closed at its first stream chunk, not read whole."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from src import ai_providers
from src.ai_providers import (
    OpenAIProvider,
    ProviderCascade,
    ProviderCascadeError,
    RoutedModelRejectedError,
    routed_model_rejection,
)
from src.processing.response_envelope import EXCLUDED_ROUTED_MODELS, complete_json_envelope

FREE = "openrouter/free"
NANO = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
GOOD = "nvidia/nemotron-3.5-super-vl:free"


class _Stream:
    """An async stream of chunks that records how far it was read and whether it was closed."""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.read = 0
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.read >= len(self._chunks):
            raise StopAsyncIteration
        chunk = self._chunks[self.read]
        self.read += 1
        return chunk

    async def close(self):
        self.closed = True


def _chunk(*, model=None, text="", finish=None, usage=None, chunk_id="gen-1"):
    return SimpleNamespace(
        id=chunk_id,
        created=1700000000,
        model=model,
        usage=usage,
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=finish)],
    )


_USAGE = SimpleNamespace(
    prompt_tokens=100,
    completion_tokens=20,
    total_tokens=120,
    prompt_tokens_details=None,
    completion_tokens_details=None,
    cost=0.0,
)


class _Completions:
    def __init__(self, streams):
        self._streams = list(streams)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return self._streams.pop(0)
        raise AssertionError("a non-streamed call was not expected")


def _provider(streams) -> tuple[OpenAIProvider, _Completions]:
    provider = OpenAIProvider(
        api_key="test-key",
        logger=logging.getLogger("test_routed_stream"),
        base_url="https://openrouter.ai/api/v1",
    )
    completions = _Completions(streams)
    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return provider, completions


@pytest.mark.asyncio
async def test_rejected_member_is_closed_at_its_first_chunk():
    stream = _Stream([_chunk(model=NANO, text="{"), _chunk(text='"results": []}', finish="stop")])
    provider, _ = _provider([stream])

    with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
        with pytest.raises(RoutedModelRejectedError) as raised:
            await provider.chat_completion(messages=[{"role": "user", "content": "hi"}], model=FREE)

    assert raised.value.routed_model == NANO
    assert stream.read == 1
    assert stream.closed is True


@pytest.mark.asyncio
async def test_accepted_member_is_assembled_into_one_answer():
    stream = _Stream(
        [
            _chunk(model=GOOD, text='{"results": '),
            _chunk(text="[]}"),
            _chunk(finish="stop", usage=_USAGE),
        ]
    )
    provider, completions = _provider([stream])

    with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
        text = await provider.chat_completion(
            messages=[{"role": "user", "content": "hi"}], model=FREE
        )

    assert text == '{"results": []}'
    assert completions.calls[0]["stream"] is True
    assert provider.last_metadata["routed_model"] == GOOD
    assert provider.last_metadata["finish_reason"] == "stop"
    assert provider.last_metadata["completion_tokens"] == 20
    assert stream.closed is True


@pytest.mark.asyncio
async def test_no_rejection_context_keeps_the_plain_call():
    provider, completions = _provider([])
    completions.create = _plain_create(
        SimpleNamespace(
            id="gen-2",
            model=GOOD,
            created=1,
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="ok", refusal=None),
                    finish_reason="stop",
                )
            ],
            usage=_USAGE,
        )
    )

    text = await provider.chat_completion(messages=[{"role": "user", "content": "hi"}], model=FREE)

    assert text == "ok"


def _plain_create(response):
    async def create(**kwargs):
        assert "stream" not in kwargs
        return response

    return create


@pytest.mark.asyncio
async def test_other_models_are_never_streamed_even_inside_the_context():
    response = SimpleNamespace(
        id="gen-3",
        model="deepseek/x",
        created=1,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="ok", refusal=None), finish_reason="stop"
            )
        ],
        usage=_USAGE,
    )
    provider, completions = _provider([])
    completions.create = _plain_create(response)

    with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
        text = await provider.chat_completion(
            messages=[{"role": "user", "content": "hi"}], model="deepseek/x"
        )

    assert text == "ok"


@pytest.mark.asyncio
async def test_envelope_reasks_each_rejected_member_and_takes_the_next_answer():
    streams = [
        _Stream([_chunk(model=NANO, text="{")]),
        _Stream([_chunk(model=NANO, text="{")]),
        _Stream([_chunk(model=GOOD, text='{"results": []}', finish="stop", usage=_USAGE)]),
    ]
    provider, completions = _provider(streams)

    async def request() -> str:
        with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
            return await provider.chat_completion(
                messages=[{"role": "user", "content": "hi"}], model=FREE
            )

    outcome = await complete_json_envelope(
        request,
        ai=provider,
        stage="event_triage",
        max_envelope_retries=2,
        retry_min_seconds=45,
    )

    assert outcome.degenerate is False
    assert outcome.raw == '{"results": []}'
    assert [a.kind for a in outcome.attempts] == ["excluded_model", "excluded_model", "usable"]
    assert len(completions.calls) == 3
    assert all(s.closed for s in streams)


@pytest.mark.asyncio
async def test_cascade_reports_the_rejected_member_for_the_envelope():
    stream = _Stream([_chunk(model=NANO, text="{")])
    provider, _ = _provider([stream])
    cascade = ProviderCascade([("processing", provider, None)], logging.getLogger("t"))

    with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
        with pytest.raises(ProviderCascadeError) as raised:
            await cascade.chat_completion(messages=[{"role": "user", "content": "hi"}], model=FREE)

    assert set(raised.value.failure_kinds) == {"excluded_model"}
    assert raised.value.slot_failures[-1].routed_model == NANO


class _SilentStream(_Stream):
    """A pick that accepts the request and then sends nothing."""

    async def __anext__(self):
        await asyncio.sleep(60)
        raise StopAsyncIteration


@pytest.mark.asyncio
async def test_silent_pick_is_given_up_and_reasked_outside_the_budget(monkeypatch):
    monkeypatch.setattr(ai_providers, "ROUTED_FIRST_CHUNK_TIMEOUT_SECONDS", 0.01)
    silent = [_SilentStream([]), _SilentStream([])]
    good = _Stream([_chunk(model=GOOD, text='{"results": []}', finish="stop", usage=_USAGE)])
    provider, _ = _provider([*silent, good])
    cascade = ProviderCascade([("openrouter-processing", provider, FREE)], logging.getLogger("t"))

    async def request() -> str:
        with routed_model_rejection(EXCLUDED_ROUTED_MODELS):
            return await cascade.chat_completion(
                messages=[{"role": "user", "content": "hi"}], model=FREE
            )

    outcome = await complete_json_envelope(
        request, ai=cascade, stage="event_triage", max_envelope_retries=0, retry_min_seconds=0
    )

    assert outcome.raw == '{"results": []}'
    assert [a.kind for a in outcome.attempts] == ["excluded_model", "excluded_model", "usable"]
    assert all(stream.closed for stream in silent)
