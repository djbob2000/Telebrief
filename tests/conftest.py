"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _silence_admin_alert_delivery(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Provider failures in tests must never send real Telegram alerts.

    Tests that exercise the alert path patch ``_send_to_admins`` themselves.
    """
    from src import admin_alerts

    async def _quiet(text: str) -> None:
        return None

    monkeypatch.setattr(admin_alerts, "_send_to_admins", _quiet)
    admin_alerts.reset_admin_alerts()
    yield
    admin_alerts.reset_admin_alerts()
