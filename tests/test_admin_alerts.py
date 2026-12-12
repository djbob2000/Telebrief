# ruff: noqa: S101
from __future__ import annotations

import asyncio

import pytest

from src import admin_alerts


@pytest.fixture(autouse=True)
def _fresh_dedupe() -> None:
    admin_alerts.reset_admin_alerts()


def test_notify_outside_event_loop_only_logs_and_dedupes() -> None:
    assert admin_alerts.notify_admins("boom", dedupe_key="k") is True
    assert admin_alerts.notify_admins("boom again", dedupe_key="k") is False


def test_same_key_is_sent_once_per_window(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def fake_send(text: str) -> None:
        sent.append(text)

    monkeypatch.setattr(admin_alerts, "_send_to_admins", fake_send)

    async def run() -> None:
        assert admin_alerts.notify_admins("slot down", dedupe_key="provider-slot:a:server")
        assert not admin_alerts.notify_admins("slot down", dedupe_key="provider-slot:a:server")
        assert admin_alerts.notify_admins("other slot", dedupe_key="provider-slot:b:server")
        await asyncio.gather(*list(admin_alerts._pending))

    asyncio.run(run())
    assert sent == ["slot down", "other slot"]
