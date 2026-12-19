"""Envelope check and bounded re-ask for JSON answers of background stages.

A free router pool sometimes answers with no readable JSON: empty content, or a
repetition that runs into the token cap. An empty answer says nothing about the
Stories in the request, so the stage asks again on the same slot, a bounded number
of times, and reports what it got. A cut-off answer (``finish_reason=length``) is
not re-asked: the same prompt repeats the same loop, so the caller splits the batch
instead. The check uses the same lenient parser as the stages, so an answer the
stage would accept is never re-asked.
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
    RoutedModelRejectedError,
    TokenBudgetExhaustedError,
    envelope_facts_of_failure,
)
from src.utils import robust_extract_json

logger = logging.getLogger(__name__)

EnvelopeKind = Literal["usable", "empty", "unparsable", "degenerate_failure", "excluded_model"]

# Failure kinds of a cascade that mean "the answer had no readable text".
DEGENERATE_FAILURE_KINDS = frozenset({"token_budget", "empty_completion"})

# Free-pool models the router may pick whose answers are discarded, even when readable.
# Measured on 2026-12-13 (60 real Stories, two runs): this model gave 9 of 9 cut-off
# answers and 7 of 19 readable answers that disagreed with the reference decision.
# Name-based by decision; see ADR-0017.
EXCLUDED_ROUTED_MODELS = frozenset({"nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"})

# An answer from an excluded model says nothing about the request: the router picked
# that model at random. Such an answer does not spend the stage's re-ask budget and is
# never treated as a cut-off loop. This cap only stops an endless run of such picks;
# at the measured pick rate (about 18 % of Gate calls) ten in a row is very unlikely.
MAX_EXCLUDED_MODEL_REASKS = 10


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
    # A stream closed at a rejected member is an answer the stage discards, not an outage.
    if isinstance(exc, RoutedModelRejectedError):
        return True
    if isinstance(exc, ProviderCascadeError):
        kinds = set(exc.failure_kinds)
        return bool(kinds) and kinds <= DEGENERATE_FAILURE_KINDS | {"excluded_model"}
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
    # The provider stopped at the token cap (``finish_reason=length``), or the cascade
    # reported that cap as its failure. Such an answer is never re-asked.
    truncated: bool = False


@dataclass(frozen=True)
class EnvelopeOutcome:
    """Result of the check.

    ``degenerate`` means no usable answer was obtained. ``truncated`` marks a degenerate
    outcome whose last answer was cut off at the token cap, so the caller should split
    the batch rather than repeat it.
    """

    raw: str | None
    attempts: tuple[EnvelopeAttempt, ...]
    degenerate: bool
    truncated: bool = False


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
    and at least ``retry_min_seconds`` remain. An answer from an excluded model is
    re-asked outside that budget, up to MAX_EXCLUDED_MODEL_REASKS times, while time
    remains. Any other failure (quota, auth,
    timeout, server) propagates unchanged. A usable answer is returned at once, even
    when the stage later rejects its Stories: that is an answer, not a transport fault.
    """
    attempts: list[EnvelopeAttempt] = []
    attempt_number = 0
    # Re-asks after a degenerate answer, limited by ``max_envelope_retries``, and
    # re-asks after an excluded model's answer, limited by MAX_EXCLUDED_MODEL_REASKS.
    budgeted_reasks = 0
    excluded_reasks = 0
    while True:
        attempt_number += 1
        started = time.monotonic()
        cut_off_by_cap = False
        rejected_pick = False
        try:
            raw = await request()
        except Exception as exc:
            if not is_degenerate_provider_failure(exc):
                raise
            routed_model, completion_tokens, finish_reason = envelope_facts_of_failure(exc)
            kind: EnvelopeKind = "degenerate_failure"
            raw = None
            cut_off_by_cap = _failure_is_token_cap(exc)
            rejected_pick = _failure_is_rejected_pick(exc)
        else:
            kind = classify_json_envelope(raw)
            metadata = _last_metadata(ai)
            routed_model = metadata.get("routed_model")
            completion_tokens = metadata.get("completion_tokens")
            finish_reason = metadata.get("finish_reason")

        # A pick that stayed silent has no name, but it says as little about the request.
        excluded = rejected_pick or (
            isinstance(routed_model, str) and routed_model in EXCLUDED_ROUTED_MODELS
        )
        if excluded:
            # Readable, empty or cut off, an answer from an excluded model is not used.
            # Its cut-off is that model's own loop, so the batch is not split for it.
            kind = "excluded_model"
            raw = None
            cut_off_by_cap = False
            finish_reason_is_cap = False
        else:
            finish_reason_is_cap = finish_reason == "length"

        truncated = cut_off_by_cap or finish_reason_is_cap
        record = EnvelopeAttempt(
            attempt=attempt_number,
            kind=kind,
            routed_model=routed_model if isinstance(routed_model, str) else None,
            completion_tokens=completion_tokens if isinstance(completion_tokens, int) else None,
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            elapsed_seconds=time.monotonic() - started,
            truncated=truncated,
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
        if truncated:
            # Same prompt, same deterministic loop: a re-ask only spends the budget.
            return EnvelopeOutcome(
                raw=None, attempts=tuple(attempts), degenerate=True, truncated=True
            )
        if excluded:
            excluded_reasks += 1
            if excluded_reasks > MAX_EXCLUDED_MODEL_REASKS:
                break
        elif budgeted_reasks >= max_envelope_retries:
            break
        else:
            budgeted_reasks += 1
        if remaining_seconds is not None and remaining_seconds() < retry_min_seconds:
            break
    return EnvelopeOutcome(raw=None, attempts=tuple(attempts), degenerate=True)


def _failure_is_rejected_pick(exc: BaseException) -> bool:
    """Whether the call was closed because of the router's pick, named or silent."""
    if isinstance(exc, ProviderCascadeError):
        return "excluded_model" in set(exc.failure_kinds)
    return isinstance(exc, RoutedModelRejectedError)


def _failure_is_token_cap(exc: BaseException) -> bool:
    """Whether a failed call was cut off at the token cap, not merely empty."""
    if isinstance(exc, TokenBudgetExhaustedError):
        return True
    if isinstance(exc, ProviderCascadeError):
        return "token_budget" in set(exc.failure_kinds)
    return False
