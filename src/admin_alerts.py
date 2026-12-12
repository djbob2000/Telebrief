"""Best-effort Telegram alerts to the operators about runtime errors.

Failures that the pipeline absorbs (a provider slot goes into cooldown and the
cascade moves on) would otherwise only reach the logs. This module sends one
short message to every `admin_user_ids` recipient instead. It never raises into
the caller: an alert is observability, not part of the publication contract.

Each process keeps its own in-memory dedupe window, so one failing slot yields
at most one message per key per window.
"""

from __future__ import annotations

import asyncio
import logging
import time

logger = logging.getLogger(__name__)

DEFAULT_DEDUPE_SECONDS = 3600.0

_last_sent_at: dict[str, float] = {}
_pending: set[asyncio.Task[None]] = set()


def notify_admins(
    text: str, *, dedupe_key: str, dedupe_seconds: float = DEFAULT_DEDUPE_SECONDS
) -> bool:
    """Schedule an alert to the operators; return False when it was suppressed.

    Safe to call from synchronous or asynchronous code. Without a running event
    loop the alert is only logged.
    """
    now = time.monotonic()
    last = _last_sent_at.get(dedupe_key)
    if last is not None and now - last < dedupe_seconds:
        return False
    _last_sent_at[dedupe_key] = now
    logger.warning("Admin alert [%s]: %s", dedupe_key, text)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return True
    task = loop.create_task(_send_to_admins(text))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return True


async def _send_to_admins(text: str) -> None:
    try:
        from telegram import Bot

        from src.config_loader import load_config

        config = load_config()
        recipients = list(dict.fromkeys(config.settings.admin_user_ids))
        if not config.telegram_bot_token or not recipients:
            return
        async with Bot(token=config.telegram_bot_token) as bot:
            for chat_id in recipients:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=f"🚨 {text}",
                        disable_web_page_preview=True,
                    )
                except Exception:
                    logger.warning("Could not send admin alert to %s", chat_id, exc_info=True)
    except Exception:
        logger.warning("Admin alert delivery failed", exc_info=True)


def reset_admin_alerts() -> None:
    """Clear dedupe state (tests and long-lived processes)."""
    _last_sent_at.clear()
