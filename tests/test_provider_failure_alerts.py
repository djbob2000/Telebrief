# ruff: noqa: S101
"""A failing AI provider slot tells the operators on Telegram, once per window."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from src import admin_alerts
from src.ai_providers import ProviderCascade


class _Failing:
    async def chat_completion(self, messages: Any, model: str, **_kwargs: Any) -> str:
        raise RuntimeError("Error code: 503 - upstream unavailable")


class _Healthy:
    async def chat_completion(self, messages: Any, model: str, **_kwargs: Any) -> str:
        return "ok"


def test_failed_slot_raises_admin_alert_and_cascade_still_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ProviderCascade.reset_global_state()
    alerts: list[tuple[str, str]] = []

    def capture(text: str, *, dedupe_key: str, **_kw: Any) -> bool:
        alerts.append((text, dedupe_key))
        return True

    monkeypatch.setattr("src.ai_providers.notify_admins", capture)
    cascade = ProviderCascade(
        [
            ("tokenharbor-processing", _Failing(), "m1"),
            ("openrouter-processing-fallback", _Healthy(), "m2"),
        ],
        logging.getLogger("test"),
    )
    result = asyncio.run(
        cascade.chat_completion(messages=[{"role": "user", "content": "x"}], model="m1")
    )
    assert "ok" in str(result)
    assert len(alerts) == 1
    text, key = alerts[0]
    assert "tokenharbor-processing" in text
    assert key == "provider-slot:tokenharbor-processing:server"
    ProviderCascade.reset_global_state()


def test_alert_dedupe_is_per_slot_and_kind() -> None:
    admin_alerts.reset_admin_alerts()
    assert admin_alerts.notify_admins("a", dedupe_key="provider-slot:x:server") is True
    assert admin_alerts.notify_admins("b", dedupe_key="provider-slot:x:server") is False
    assert admin_alerts.notify_admins("c", dedupe_key="provider-slot:x:quota") is True
