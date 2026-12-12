# ruff: noqa: S101
"""The editorial writer keeps the configured model when the caller passes another.

Production run: ai_provider=openrouter, OPENROUTER_MODEL=openrouter/free. The
digest writer passed settings.openai_model (gpt-5-nano, not in the allowlist) and
the single plain provider sent it. The configured model must be pinned in the slot.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from src import ai_providers
from src.ai_providers import OpenAIProvider, ensure_provider_cascade

BASE = "https://openrouter.ai/api/v1"


class _Recording:
    def __init__(self) -> None:
        self.models: list[str] = []

    async def create(self, **kwargs):
        self.models.append(kwargs["model"])
        message = SimpleNamespace(content="ok")
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None
        )


def _plain_openrouter(recorder: _Recording) -> OpenAIProvider:
    provider = OpenAIProvider(
        api_key="sk-test", logger=logging.getLogger("test_slot_pin"), base_url=BASE
    )
    provider.client = SimpleNamespace(chat=SimpleNamespace(completions=recorder))
    return provider


@pytest.mark.asyncio
async def test_pinned_slot_sends_configured_model_not_the_callers_default():
    recorder = _Recording()
    cascade = ensure_provider_cascade(
        _plain_openrouter(recorder),
        logger=logging.getLogger("test_slot_pin"),
        slot_name="openrouter",
        slot_model="openrouter/free",
    )
    await cascade.chat_completion(messages=[{"role": "user", "content": "hi"}], model="gpt-5-nano")
    assert recorder.models == ["openrouter/free"]


@pytest.mark.asyncio
async def test_unpinned_plain_provider_sends_the_callers_default(monkeypatch):
    # The failing shape: nothing pins the model, so the default reaches the allowlist.
    # pytest skips the allowlist by default; re-enable it for this check.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    recorder = _Recording()
    cascade = ensure_provider_cascade(
        _plain_openrouter(recorder),
        logger=logging.getLogger("test_slot_pin"),
        slot_name="openrouter",
    )
    with pytest.raises(ai_providers.ProviderCascadeError):
        await cascade.chat_completion(
            messages=[{"role": "user", "content": "hi"}], model="gpt-5-nano"
        )
