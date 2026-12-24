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
            ("openrouter-primary", _Failing(), "m1"),
            ("openrouter-fallback", _Healthy(), "m2"),
        ],
        logging.getLogger("test"),
    )
    result = asyncio.run(
        cascade.chat_completion(messages=[{"role": "user", "content": "x"}], model="m1")
    )
    assert "ok" in str(result)
    assert len(alerts) == 1
    text, key = alerts[0]
    assert "openrouter-primary" in text
    assert "Слот на паузе" in text
    assert key == "provider-slot:openrouter-primary:server"
    ProviderCascade.reset_global_state()


def test_alert_dedupe_is_per_slot_and_kind() -> None:
    admin_alerts.reset_admin_alerts()
    assert admin_alerts.notify_admins("a", dedupe_key="provider-slot:x:server") is True
    assert admin_alerts.notify_admins("b", dedupe_key="provider-slot:x:server") is False
    assert admin_alerts.notify_admins("c", dedupe_key="provider-slot:x:quota") is True


def _run_failures(label: str, outcomes: list[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Call a one-slot cascade once per outcome and return the alert texts."""
    ProviderCascade.reset_global_state()
    alerts: list[str] = []
    monkeypatch.setattr("src.ai_providers.notify_admins", lambda text, **_kw: alerts.append(text))

    class _Scripted:
        async def chat_completion(self, messages: Any, model: str, **_kwargs: Any) -> str:
            outcome = outcomes.pop(0)
            if outcome == "ok":
                return "ok"
            raise TimeoutError() if outcome == "timeout" else RuntimeError("Error code: 402")

    cascade = ProviderCascade([(label, _Scripted(), "m")], logging.getLogger("test"))

    async def run() -> None:
        while outcomes:
            try:
                await cascade.chat_completion(
                    messages=[{"role": "user", "content": "x"}], model="m"
                )
            except RuntimeError:
                pass

    asyncio.run(run())
    ProviderCascade.reset_global_state()
    return alerts


def test_background_slot_alerts_only_after_three_failures_in_a_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    label = "openrouter-processing"
    recovered = ["timeout", "timeout", "ok", "timeout", "timeout"]
    assert _run_failures(label, recovered, monkeypatch) == []

    alerts = _run_failures(label, ["timeout"] * 3, monkeypatch)
    assert len(alerts) == 1
    assert "Неудач подряд: 3" in alerts[0]
    assert "паузе" not in alerts[0]


def test_payment_error_and_publication_slot_alert_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert len(_run_failures("openrouter-processing", ["payment"], monkeypatch)) == 1
    assert len(_run_failures("openrouter-primary", ["timeout"], monkeypatch)) == 1
