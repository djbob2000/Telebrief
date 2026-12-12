"""Envelope check and bounded re-ask for JSON answers of background stages.

A free router pool sometimes answers with no readable JSON: empty content, or a
repetition that runs into the token cap. That says nothing about the Stories in the
request, so the stage asks again on the same slot, a bounded number of times, and
reports what it got. The check uses the same lenient parser as the stages, so an
answer the stage would accept is never re-asked.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.ai_providers import (
    EmptyCompletionError,
    ProviderCascadeError,
    TokenBudgetExhaustedError,
    envelope_facts_of_failure,
)
from src.utils import robust_extract_json

logger = logging.getLogger(__name__)

EnvelopeKind = Literal["usable", "empty", "unparsable", "degenerate_failure"]

# Failure kinds of a cascade that mean "the answer had no readable text".
DEGENERATE_FAILURE_KINDS = frozenset({"token_budget", "empty_completion"})


def classify_json_envelope(raw: str | None) -> Literal["usable", "empty", "unparsable"]:
    """Return whether a JSON answer can be read at all.

    ``empty`` covers a blank answer; ``unparsable`` covers an answer the lenient
    parser rejects, including one cut off at the token cap. The content of the
    answer is the stage's business, not this check's.
    """
    if raw is None or not raw.strip():
        return "empty"
    try:
        robust_extract_json(raw)
    except ValueError:
        return "unparsable"
    return "usable"


def is_degenerate_provider_failure(exc: BaseException) -> bool:
    """Whether a failed call produced no answer text, as opposed to an account or outage failure."""
    if isinstance(exc, (TokenBudgetExhaustedError, EmptyCompletionError)):
        return True
    if isinstance(exc, ProviderCascadeError):
        kinds = set(exc.failure_kinds)
        return bool(kinds) and kinds <= DEGENERATE_FAILURE_KINDS
    return False


@dataclass(frozen=True)
class EnvelopeAttempt:
    """One provider call of an envelope check, without any answer text."""

    attempt: int
    kind: EnvelopeKind
    routed_model: str | None
    completion_tokens: int | None
    finish_reason: str | None
    elapsed_seconds: float


@dataclass(frozen=True)
class EnvelopeOutcome:
    """Result of the check. ``degenerate`` means the budget ran out without a usable answer."""

    raw: str | None
    attempts: tuple[EnvelopeAttempt, ...]
    degenerate: bool


def _last_metadata(ai: Any) -> Mapping[str, Any]:
    metadata = getattr(ai, "last_metadata", None)
    return metadata if isinstance(metadata, dict) else {}


async def complete_json_envelope(
    request: Callable[[], Awaitable[str]],
    *,
    ai: Any,
    stage: str,
    max_envelope_retries: int,
    retry_min_seconds: float,
    remaining_seconds: Callable[[], float] | None = None,
    log_fields: Mapping[str, Any] | None = None,
    on_attempt: Callable[[EnvelopeAttempt], None] | None = None,
) -> EnvelopeOutcome:
    """Ask until the envelope is usable, the re-ask budget is spent, or time runs out.

    ``request`` performs one provider call with the stage's own parameters; this
    helper never changes them. The first call is always made. A re-ask follows only
    an empty, unparsable or degenerate answer, and only while the budget is not spent
    and at least ``retry_min_seconds`` remain. Any other failure (quota, auth,
    timeout, server) propagates unchanged. A usable answer is returned at once, even
    when the stage later rejects its Stories: that is an answer, not a transport fault.
    """
    attempts: list[EnvelopeAttempt] = []
    attempt_number = 0
    while True:
        attempt_number += 1
        started = time.monotonic()
        try:
            raw = await request()
        except Exception as exc:
            if not is_degenerate_provider_failure(exc):
                raise
            routed_model, completion_tokens, finish_reason = envelope_facts_of_failure(exc)
            kind: EnvelopeKind = "degenerate_failure"
            raw = None
        else:
            kind = classify_json_envelope(raw)
            metadata = _last_metadata(ai)
            routed_model = metadata.get("routed_model")
            completion_tokens = metadata.get("completion_tokens")
            finish_reason = metadata.get("finish_reason")

        record = EnvelopeAttempt(
            attempt=attempt_number,
            kind=kind,
            routed_model=routed_model if isinstance(routed_model, str) else None,
            completion_tokens=completion_tokens if isinstance(completion_tokens, int) else None,
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            elapsed_seconds=time.monotonic() - started,
        )
        attempts.append(record)
        if on_attempt is not None:
            on_attempt(record)
        if kind == "usable":
            return EnvelopeOutcome(raw=raw, attempts=tuple(attempts), degenerate=False)

        logger.warning(
            "event_first_envelope_degenerate stage=%s attempt=%d envelope_kind=%s "
            "routed_model=%s completion_tokens=%s finish_reason=%s elapsed=%.1fs fields=%s",
            stage,
            attempt_number,
            kind,
            record.routed_model or "-",
            record.completion_tokens,
            record.finish_reason or "-",
            record.elapsed_seconds,
            dict(log_fields or {}),
        )
        re_asks_used = attempt_number - 1
        if re_asks_used >= max_envelope_retries:
            break
        if remaining_seconds is not None and remaining_seconds() < retry_min_seconds:
            break
    return EnvelopeOutcome(raw=None, attempts=tuple(attempts), degenerate=True)
