"""A stalled model slot must leave the digest enough time for a fallback slot."""

# ruff: noqa: S101
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

import pytest

from src.ai_providers import ProviderCascade
from src.publication import generation


class _Stalled:
    """Accepts the request and never answers, like run 503 on 2026-12-24."""

    request_timeout = 1800.0

    async def chat_completion(self, messages: Any, model: str, **_kwargs: Any) -> str:
        await asyncio.sleep(3600)
        return "late"


class _Healthy:
    async def chat_completion(self, messages: Any, model: str, **_kwargs: Any) -> str:
        return "ok"


@pytest.mark.asyncio
async def test_stalled_slot_gives_way_inside_the_callers_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ProviderCascade.reset_global_state()
    monkeypatch.setattr("src.ai_providers.notify_admins", lambda *_a, **_k: True)
    article_cascade = ProviderCascade(
        [("primary", _Stalled(), "m1"), ("openrouter-fallback", _Healthy(), "m2")],
        logging.getLogger("test"),
        slot_timeout_cap=1800.0,
    )
    digest_cascade = article_cascade.with_slot_timeout_cap(0.05)

    async with asyncio.timeout(2):
        result = await digest_cascade.chat_completion(
            messages=[{"role": "user", "content": "x"}], model="m1"
        )

    assert result == "ok"
    # The article writer keeps its own long limit.
    assert article_cascade.slot_timeout_cap == 1800.0
    ProviderCascade.reset_global_state()


def test_digest_uses_a_slot_limit_that_fits_its_deadline() -> None:
    assert generation.DIGEST_SLOT_TIMEOUT_SECONDS * 3 < 600
    source = inspect.getsource(generation.PublicationGenerationService)
    assert "with_slot_timeout_cap" in source
