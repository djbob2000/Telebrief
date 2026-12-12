# ruff: noqa: S101
"""OpenRouter's free auto-router must run without reasoning.

The pool mixes free models, and one that reasons without a bound returns empty
content once reasoning tokens use up the stage budget. A named free model keeps
the caller's reasoning level.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from src.ai_providers import OPENROUTER_FREE_MODEL, OpenAIProvider

OPENROUTER_URL = "https://openrouter.ai/api/v1"


class _RecordingCompletions:
    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    async def create(self, **kwargs):
        self.kwargs.append(kwargs)
        message = SimpleNamespace(content='{"results": []}')
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=None,
        )


def _provider() -> tuple[OpenAIProvider, _RecordingCompletions]:
    provider = OpenAIProvider(
        api_key="test-key",
        logger=logging.getLogger("test_free_router_reasoning"),
        base_url=OPENROUTER_URL,
    )
    completions = _RecordingCompletions()
    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return provider, completions


@pytest.mark.asyncio
async def test_free_router_disables_requested_reasoning():
    provider, completions = _provider()

    await provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        model=OPENROUTER_FREE_MODEL,
        reasoning_effort="low",
    )

    kwargs = completions.kwargs[0]
    assert kwargs["extra_body"]["reasoning"] == {"effort": "none"}
    assert "reasoning_effort" not in kwargs


@pytest.mark.asyncio
async def test_free_router_disables_thinking():
    provider, completions = _provider()

    await provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        model=OPENROUTER_FREE_MODEL,
        thinking=True,
    )

    kwargs = completions.kwargs[0]
    assert kwargs["extra_body"]["reasoning"] == {"effort": "none"}
    assert kwargs["extra_body"]["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_free_router_match_ignores_case_and_space():
    provider, completions = _provider()

    await provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        model=" OpenRouter/Free ",
        reasoning_effort="low",
    )

    assert completions.kwargs[0]["extra_body"]["reasoning"] == {"effort": "none"}


@pytest.mark.asyncio
async def test_named_free_model_keeps_requested_reasoning():
    provider, completions = _provider()

    await provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        model="recursive/flint-v1.1:free",
        reasoning_effort="low",
    )

    assert completions.kwargs[0]["extra_body"]["reasoning"] == {"effort": "low"}


@pytest.mark.asyncio
async def test_paid_model_keeps_requested_reasoning():
    provider, completions = _provider()

    await provider.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        model="deepseek/deepseek-v4.1-flash-1017:floor",
        reasoning_effort="low",
    )

    assert completions.kwargs[0]["extra_body"]["reasoning"] == {"effort": "low"}
