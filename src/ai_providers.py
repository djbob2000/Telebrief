"""AI provider abstraction for multiple LLM backends."""

import asyncio
import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence
from urllib.parse import urlparse, urlunparse

import aiohttp
import httpx
from openai import APIConnectionError as OpenAIAPIConnectionError
from openai import AsyncOpenAI
from openai import BadRequestError as OpenAIBadRequestError
from openai import InternalServerError as OpenAIInternalServerError
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice

from src.admin_alerts import notify_admins
from src.llm_telemetry import get_llm_call_context
from src.llm_usage import (
    record_call_usage,
    record_llm_usage,
    usage_record_from_response,
)

GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GOOGLE_MAX_OUTPUT_TOKENS = 65_536
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# The free auto-router picks among OpenRouter's free models. Some of them spend
# the whole stage budget on hidden reasoning and return empty content, so calls
# to this pool always run without reasoning.
OPENROUTER_FREE_MODEL = "openrouter/free"
TOKENHARBOR_BASE_URL = "https://tokenharbor.ai/v1"

ENV_MODEL_VARS = (
    "OPENROUTER_MODEL",
    "ORCAROUTER_MODEL",
    "ORCAROUTER_PROCESSING_MODEL",
    "TOKENHARBOR_MODEL",
    "TOKENHARBOR_PROCESSING_MODEL",
    "OPENROUTER_MODEL_2",
    "OPENROUTER_PROCESSING_MODEL",
    "OPENROUTER_IMAGE_MODEL",
    "OPENAI_MODEL",
    "AI_MODEL",
    "GEMINI_MODEL",
    "GEMINI_IMAGE_MODEL",
    "EMBEDDING_MODEL",
)


def get_allowed_ai_models() -> set[str]:
    """Return the set of AI models explicitly permitted from environment variables."""
    allowed: set[str] = set()
    for env_var in ENV_MODEL_VARS:
        val = (os.environ.get(env_var) or "").strip()
        if val:
            for item in val.split(","):
                item_clean = item.strip()
                if item_clean:
                    allowed.add(item_clean)
    return allowed


def validate_model_allowed(model: str, *, force: bool = False) -> None:
    """Validate that the given model is in the allowlist configured via .env.

    Raises:
        ValueError: If the model is not in the allowlist.
    """
    if not model or not model.strip():
        return

    # When running automated unit tests under pytest, allow mock/test models unless force=True
    if "PYTEST_CURRENT_TEST" in os.environ and not force:
        return

    allowed = get_allowed_ai_models()
    if not allowed:
        return

    if model in allowed:
        return
    base_model = model.split(":")[0]
    allowed_bases = {m.split(":")[0] for m in allowed}
    if base_model in allowed_bases:
        return

    raise ValueError(
        f"Model {model!r} is not allowed. "
        f"Only models explicitly configured in .env are permitted: {sorted(allowed)}"
    )


class ProviderUnavailableError(RuntimeError):
    """The AI cascade returned no usable verdict for this attempt."""


def _redact_url(url: str) -> str:
    """Redact credentials from a URL for safe logging."""
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        redacted_netloc = f"***@{parsed.hostname}"
        if parsed.port:
            redacted_netloc += f":{parsed.port}"
        return urlunparse(parsed._replace(netloc=redacted_netloc))
    return url


@dataclass(frozen=True)
class ProviderSlotFailure:
    """Safe typed record of a single slot failure without raw error text.

    The optional fields describe a degenerate answer that reached the provider: the
    member the router picked and the token facts. They carry no answer text.
    """

    slot: str
    kind: str
    exception_type: str
    routed_model: str | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


class EnvelopeFailureFacts:
    """Facts of a provider answer that produced no readable text, kept on the exception."""

    routed_model: str | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


class TokenBudgetExhaustedError(EnvelopeFailureFacts, RuntimeError):
    """Raised when a provider exhausts its token budget without producing visible output."""


class EmptyCompletionError(EnvelopeFailureFacts, RuntimeError):
    """The model returned no content although it did not hit the token cap."""


class RoutedModelRejectedError(EnvelopeFailureFacts, RuntimeError):
    """A streamed call was closed at once because the router picked a rejected member.

    The first stream chunk names the member, so the rest of the answer is never read.
    A member that stays silent past ROUTED_FIRST_CHUNK_TIMEOUT_SECONDS is given up too;
    then ``routed_model`` is None.
    """


class ProviderCascadeError(RuntimeError):  # noqa: B042
    """Raised when every provider slot in a fallback cascade fails."""

    def __init__(  # noqa: B042
        self,
        message: str,
        *,
        failure_kinds: Sequence[str] = (),
        failure_labels: Sequence[str] = (),
        slot_failures: Sequence[ProviderSlotFailure] = (),
    ):
        super().__init__(message)
        self.failure_kinds = tuple(failure_kinds)
        self.failure_labels = tuple(failure_labels)
        if slot_failures:
            self.slot_failures = tuple(slot_failures)
        else:
            self.slot_failures = tuple(
                ProviderSlotFailure(
                    slot=label,
                    kind=kind,
                    exception_type="UnknownException",
                )
                for label, kind in zip(self.failure_labels, self.failure_kinds)
            )

    @property
    def context_only(self) -> bool:
        """Whether every attempted slot rejected the request for its size."""
        return bool(self.failure_kinds) and all(
            kind == "context_size" for kind in self.failure_kinds
        )

    @property
    def has_context_size(self) -> bool:
        """Whether at least one attempted slot rejected the request for its size."""
        return "context_size" in self.failure_kinds

    @property
    def has_token_budget(self) -> bool:
        """Whether at least one attempted slot failed due to token budget."""
        return "token_budget" in self.failure_kinds

    @property
    def is_pure_outage(self) -> bool:
        """Whether all failures were purely infrastructure/auth outages with no size signals."""
        return bool(self.failure_kinds) and set(self.failure_kinds) <= {
            "auth",
            "quota",
            "server",
            "timeout",
        }

    def dominant_kind(self) -> str:
        """Return the most specific failure kind across attempted slots."""
        if not self.failure_kinds:
            return "other"
        for priority in ("token_budget", "context_size", "quota", "auth", "server", "timeout"):
            if priority in self.failure_kinds:
                return priority
        return self.failure_kinds[0]

    def diagnostic_summary(self) -> str:
        """Safe compact summary formatted as slot:kind:exception_type without raw messages."""
        return ", ".join(f"{f.slot}:{f.kind}:{f.exception_type}" for f in self.slot_failures)


def is_token_budget_error(exc: BaseException) -> bool:
    """Public semantic check for token budget exhaustion without string parsing."""
    if isinstance(exc, TokenBudgetExhaustedError):
        return True
    if isinstance(exc, ProviderCascadeError) and "token_budget" in exc.failure_kinds:
        return True
    return False


def _classify_provider_failure(exc: BaseException) -> str:
    """Classify an SDK failure without retaining provider error text."""
    if isinstance(exc, ProviderCascadeError):
        # The cascade message names only slots and exception types; the slot kinds
        # carry the real cause.
        return exc.dominant_kind()
    if isinstance(exc, EmptyCompletionError):
        return "empty_completion"
    if isinstance(exc, RoutedModelRejectedError):
        return "excluded_model"
    text = str(exc).lower()
    # An empty account balance (HTTP 402) is checked first: its message also names
    # max_tokens, which would otherwise read as a per-request token budget.
    if any(
        token in text
        for token in ("error code: 402", "payment required", "more credits", "insufficient credits")
    ):
        return "quota"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "timeout" in text:
        return "timeout"
    if any(
        token in text
        for token in (
            "context_length",
            "context length",
            "context window",
            "maximum context",
            "input token limit",
            "too many tokens",
            "prompt too long",
            "request too large",
            "payload size",
        )
    ):
        return "context_size"
    if isinstance(exc, TokenBudgetExhaustedError) or any(
        token in text for token in ("token budget", "finish_reason=length", "max_tokens")
    ):
        return "token_budget"
    if any(
        token in text
        for token in ("quota", "rate limit", "rate_limit", "resource exhausted", "429")
    ):
        return "quota"
    if any(
        token in text
        for token in ("unauthorized", "authentication", "invalid api key", "401", "403")
    ):
        return "auth"
    if any(
        token in text
        for token in ("server error", "internal server", " 500", " 502", " 503", " 504")
    ):
        return "server"
    return "other"


def classify_provider_failure(exc: BaseException) -> str:
    """Return the stable retry category for a provider failure."""
    return _classify_provider_failure(exc)


def _resolve_openrouter_max_tokens(requested: int | None) -> int:
    """Resolve an OpenRouter output budget without allowing env to raise it."""
    effective = 65_536 if requested is None else int(requested)
    if effective <= 0:
        raise ValueError("max_tokens must be positive")

    raw_cap = os.environ.get("OPENROUTER_MAX_TOKENS")
    if not raw_cap:
        return effective

    try:
        cap = int(raw_cap)
    except ValueError as exc:
        raise ValueError("OPENROUTER_MAX_TOKENS must be a positive integer") from exc
    if cap <= 0:
        raise ValueError("OPENROUTER_MAX_TOKENS must be positive")
    return min(effective, cap)


def _is_openrouter_free_router(model: str) -> bool:
    """Return whether the model is OpenRouter's free auto-router pool.

    The pool mixes free models. Reasoning tokens count against max_tokens, and a
    free model that reasons without a bound can spend the whole budget on hidden
    reasoning, leaving no visible content. A lower effort level does not bound
    this, so calls to the pool never reason.
    """
    return model.strip().lower() == OPENROUTER_FREE_MODEL


# Members of the free router pool whose answers the caller discards. Set around a call
# by the caller that rejects them (the Gate), so the stream is closed on the first chunk.
_REJECTED_ROUTED_MODELS: ContextVar[frozenset[str]] = ContextVar(
    "rejected_routed_models", default=frozenset()
)


@contextmanager
def routed_model_rejection(models: frozenset[str]) -> Iterator[None]:
    """Close a free-router call at once when the router picks one of ``models``."""
    token = _REJECTED_ROUTED_MODELS.set(frozenset(models))
    try:
        yield
    finally:
        _REJECTED_ROUTED_MODELS.reset(token)


# How long to wait for the chunk that names the router's pick. Measured on 2026-12-19
# (95 calls): accepted members sent it within 5 s, the rejected one after 76 s (median).
ROUTED_FIRST_CHUNK_TIMEOUT_SECONDS = 20.0


async def _chunks_after_prompt_start(stream: Any) -> AsyncIterator[Any]:
    """Yield stream chunks, giving up on a member that does not start answering."""
    chunks = aiter(stream)
    try:
        async with asyncio.timeout(ROUTED_FIRST_CHUNK_TIMEOUT_SECONDS):
            first = await anext(chunks, None)
    except TimeoutError as exc:
        raise RoutedModelRejectedError(
            "The router's pick sent nothing in time; the stream was closed"
        ) from exc
    if first is None:
        return
    yield first
    async for chunk in chunks:
        yield chunk


async def _collect_routed_stream(stream: Any, rejected: frozenset[str]) -> Any:
    """Rebuild a completion from a stream, closing it at once for a rejected member.

    The router names the member it picked in the first chunk. A rejected member ends the
    call there, and so does a pick that stays silent; any other answer is assembled into
    the same shape a non-streamed call gives.
    """
    response_id: str | None = None
    created: int | None = None
    model: str | None = None
    usage: Any = None
    finish_reason: str | None = None
    parts: list[str] = []
    member_checked = False
    try:
        async for chunk in _chunks_after_prompt_start(stream):
            if response_id is None and isinstance(getattr(chunk, "id", None), str):
                response_id = chunk.id
            if created is None and isinstance(getattr(chunk, "created", None), int):
                created = chunk.created
            if not member_checked and isinstance(getattr(chunk, "model", None), str):
                member_checked = True
                model = chunk.model
                if model in rejected:
                    error = RoutedModelRejectedError(
                        "OpenRouter answered with a rejected router member; the stream was closed"
                    )
                    error.routed_model = model
                    raise error
            if getattr(chunk, "usage", None) is not None:
                usage = chunk.usage
            for choice in getattr(chunk, "choices", None) or []:
                content = getattr(choice.delta, "content", None)
                if isinstance(content, str) and content:
                    parts.append(content)
                if isinstance(choice.finish_reason, str):
                    finish_reason = choice.finish_reason
    finally:
        await stream.close()
    message = ChatCompletionMessage.model_construct(
        role="assistant", content="".join(parts) or None, refusal=None
    )
    # The fields come from a stream whose chunks may omit them, so the shape is not
    # validated here; the reader handles None exactly as it does for a plain answer.
    choice_fields: dict[str, Any] = {"index": 0, "finish_reason": finish_reason, "message": message}
    completion_fields: dict[str, Any] = {
        "id": response_id,
        "choices": [Choice.model_construct(**choice_fields)],
        "created": created,
        "model": model,
        "object": "chat.completion",
        "usage": usage,
    }
    return ChatCompletion.model_construct(**completion_fields)


def _openrouter_floor_quantizations(model: str) -> list[str]:
    """Precisions allowed for a ``:floor`` OpenRouter model, from OPENROUTER_FLOOR_QUANTIZATIONS.

    Only ``:floor`` models are filtered, so every other model keeps its normal routing.
    An empty or unset variable means no filter.
    """
    if not model.endswith(":floor"):
        return []
    raw = os.environ.get("OPENROUTER_FLOOR_QUANTIZATIONS") or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


def _request_has_openrouter_reasoning(create_kwargs: Dict[str, Any]) -> bool:
    """Return whether an OpenRouter request carries an explicit reasoning object."""
    extra_body = create_kwargs.get("extra_body")
    return (
        isinstance(extra_body, dict)
        and isinstance(extra_body.get("reasoning"), dict)
        and bool(extra_body["reasoning"])
    )


def extract_retry_after(exc: BaseException) -> float | None:
    """Extract retry-after in seconds from HTTP headers, response body, or error message."""
    resp = getattr(exc, "response", None)
    if resp is not None and hasattr(resp, "headers"):
        val = resp.headers.get("retry-after")
        if val:
            try:
                return float(val)
            except ValueError:
                pass
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message", ""))
            m = re.search(
                r"(?:retry[- ]after|try again in|retry in|wait)[\s:]+(\d+(?:\.\d+)?)",
                msg,
                re.IGNORECASE,
            )
            if m:
                try:
                    return float(m.group(1))
                except ValueError:
                    pass
    text = str(exc)
    m = re.search(
        r"(?:retry[- ]after|try again in|retry in|wait)[\s:]+(\d+(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return None


@dataclass
class ProviderAttemptCounts:
    """Call-local API attempt accounting, without request/response payloads.

    Transport means an explicit API request start, not a successful response or
    a TCP connection. OpenAI-compatible clients disable hidden SDK retries.
    """

    slot_attempt_count: int = 0
    transport_attempt_count: int = 0
    complete: bool = True
    started_at: float = field(default_factory=time.monotonic)

    def to_metadata(self) -> dict[str, Any]:
        return {
            "slot_attempt_count": self.slot_attempt_count,
            "transport_attempt_count": self.transport_attempt_count,
            "complete": self.complete,
            "elapsed_seconds": round(time.monotonic() - self.started_at, 3),
        }


_provider_attempt_counts: ContextVar[ProviderAttemptCounts | None] = ContextVar(
    "provider_attempt_counts", default=None
)


def _provider_attempts_instrumented(provider: Any) -> bool:
    if type(provider) is ProviderCascade:
        return all(_provider_attempts_instrumented(slot[1]) for slot in provider.providers)
    # Subclass overrides/custom providers cannot promise these exact callsites.
    return type(provider) in (
        OpenAIProvider,
        GoogleProvider,
        OllamaProvider,
        AnthropicProvider,
    )


@contextmanager
def capture_provider_attempts(provider: Any) -> Iterator[ProviderAttemptCounts]:
    """Capture exact known retry/slot request starts for one logical call.

    ContextVar isolation prevents concurrent calls from sharing mutable last
    metadata. Unknown paths report incomplete observed counts rather than an
    invented total. Cancellation retains the counts reached before it arrived.
    """
    counts = ProviderAttemptCounts(complete=_provider_attempts_instrumented(provider))
    token = _provider_attempt_counts.set(counts)
    try:
        yield counts
    finally:
        _provider_attempt_counts.reset(token)


def _record_provider_slot_attempt() -> None:
    counts = _provider_attempt_counts.get()
    if counts is not None:
        counts.slot_attempt_count += 1


def _record_provider_transport_attempt() -> None:
    counts = _provider_attempt_counts.get()
    if counts is not None:
        counts.transport_attempt_count += 1


class AIProvider(ABC):
    """Abstract base class for AI providers."""

    @abstractmethod
    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 65536,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        response_format: Dict[str, Any] | None = None,
    ) -> str:
        """
        Generate a chat completion.

        Args:
            messages: List of message dicts with 'role' and 'content'
            model: Model name
            temperature: Optional sampling temperature (None uses model/provider defaults)
            max_tokens: Maximum tokens in response
            thinking: Optional thinking-mode toggle for supported models.

            response_format: Optional structured-output format for compatible providers.

        Returns:
            Generated text content
        """


# A background slot (label with "processing") often stalls once and answers on the next
# call. Its timeouts and server errors reach the operators only after this many failures
# without a success in between.
BACKGROUND_ALERT_AFTER_FAILURES = 3


class ProviderCascade(AIProvider):
    """Try compatible providers in round-robin order with quota cooldown until one returns a non-empty response."""

    _global_slot_cooldowns: dict[str, float] = {}
    _global_slot_failure_streaks: dict[str, int] = {}
    _global_round_robin_index: int = 0

    @classmethod
    def reset_global_state(cls) -> None:
        """Reset global cooldowns and round-robin index (useful for tests)."""
        cls._global_slot_cooldowns.clear()
        cls._global_slot_failure_streaks.clear()
        cls._global_round_robin_index = 0

    def __init__(
        self,
        providers: Sequence[tuple[str, AIProvider] | tuple[str, AIProvider, str | None]],
        logger: logging.Logger,
        *,
        cooldown_seconds: float = 900.0,
        slot_timeout_cap: float | None = 240.0,
    ):
        self.providers = [
            (slot[0], slot[1], slot[2] if len(slot) == 3 else None) for slot in providers
        ]
        self.logger = logger
        self.cooldown_seconds = cooldown_seconds
        self.slot_timeout_cap = slot_timeout_cap
        self.last_metadata: dict[str, Any] = {}

    def with_slot_timeout_cap(self, seconds: float) -> "ProviderCascade":
        """Return a cascade over the same slots that gives up on a silent slot sooner.

        A caller whose own deadline is shorter than the configured cap needs this:
        otherwise one stalled slot spends the whole deadline and no fallback slot starts.
        Cooldowns and the round-robin index stay shared.
        """
        clone = ProviderCascade(
            self.providers,
            self.logger,
            cooldown_seconds=self.cooldown_seconds,
            slot_timeout_cap=seconds,
        )
        return clone

    def _clear_slot_failures(self, label: str) -> None:
        ProviderCascade._global_slot_cooldowns.pop(label, None)
        ProviderCascade._global_slot_failure_streaks.pop(label, None)

    def _alert_slot_failure(self, label: str, kind: str, exc_type: str, cooldown: float) -> None:
        streak = ProviderCascade._global_slot_failure_streaks.get(label, 0) + 1
        ProviderCascade._global_slot_failure_streaks[label] = streak
        transient = "processing" in label and kind in ("timeout", "server")
        if transient and streak < BACKGROUND_ALERT_AFTER_FAILURES:
            return
        text = f"AI-провайдер {label} дал сбой ({kind}, {exc_type})."
        if transient:
            text += f" Неудач подряд: {streak}."
        # A lone slot is retried despite its cooldown, so there is no pause to report.
        if len(self.providers) > 1:
            text += f" Слот на паузе {int(cooldown)} с."
        notify_admins(text, dedupe_key=f"provider-slot:{label}:{kind}")

    def next_slot_name(self, slot_name: str | None) -> str | None:
        """Return the next configured slot after ``slot_name`` for quality fallback."""
        if not slot_name:
            return None
        names = [slot[0] for slot in self.providers]
        try:
            index = names.index(slot_name)
        except ValueError:
            return None
        return names[index + 1] if index + 1 < len(names) else None

    async def chat_completion_for_slot(  # pylint: disable=too-many-positional-arguments
        self,
        slot_name: str,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 65536,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        response_format: Dict[str, Any] | None = None,
    ) -> str:
        """Run one quality-retry request on exactly one configured slot.

        Normal cascade calls still handle transport failures.  This narrow
        method is for article-quality recovery after a provider returned a
        technically successful but unusable draft; it must not silently jump
        to another model so the caller can explicitly retry the same slot
        before moving to the next one.
        """
        slot = next((item for item in self.providers if item[0] == slot_name), None)
        if slot is None:
            raise ValueError(f"unknown AI provider slot: {slot_name}")

        label, provider, model_override = slot
        selected_model = model_override or model
        self.logger.info(
            "Retrying AI provider slot %s for unusable article draft (model=%s)",
            label,
            selected_model,
        )
        slot_timeout = float(
            getattr(provider, "request_timeout", None)
            or getattr(self, "request_timeout", 300.0)
            or 300.0
        )
        async with asyncio.timeout(slot_timeout):
            _record_provider_slot_attempt()
            response = await provider.chat_completion(
                messages=messages,
                model=selected_model,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                thinking=thinking,
                response_format=response_format,
            )
        if not isinstance(response, str) or not response.strip():
            raise RuntimeError("provider returned an empty response")

        self._clear_slot_failures(label)
        provider_metadata = getattr(provider, "last_metadata", None)
        self.last_metadata = dict(provider_metadata) if isinstance(provider_metadata, dict) else {}
        self.last_metadata.update(
            {
                "provider_slot": label,
                "actual_model": selected_model,
            }
        )
        return response

    def _ordered_available_slots(
        self,
    ) -> tuple[
        list[tuple[str, AIProvider, str | None]],
        list[tuple[str, AIProvider, str | None]],
        list[str],
        list[str],
    ]:
        """Freeze one round-robin candidate order and its initial cooldown view."""
        if not self.providers:
            raise ProviderCascadeError("AI provider cascade has no configured slots")

        def is_fallback_slot(slot_name: str) -> bool:
            name_lower = slot_name.lower()
            if "secondary" in name_lower or "fallback" in name_lower or "backup" in name_lower:
                return True
            if name_lower == "openrouter" and any(
                "google" in slot[0].lower() for slot in self.providers
            ):
                return True
            return False

        primary_slots = [slot for slot in self.providers if not is_fallback_slot(slot[0])]
        fallback_slots = [slot for slot in self.providers if is_fallback_slot(slot[0])]
        if not primary_slots:
            primary_slots = list(self.providers)
            fallback_slots = []

        if len(primary_slots) > 1:
            start_idx = ProviderCascade._global_round_robin_index % len(primary_slots)
            ProviderCascade._global_round_robin_index += 1
            ordered_primary = primary_slots[start_idx:] + primary_slots[:start_idx]
        else:
            ordered_primary = primary_slots

        candidates = ordered_primary + fallback_slots
        now = time.monotonic()
        available_slots: list[tuple[str, AIProvider, str | None]] = []
        cooldown_skipped: list[str] = []
        cooldown_skipped_names: list[str] = []
        for slot in candidates:
            label = slot[0]
            cooldown_until = ProviderCascade._global_slot_cooldowns.get(label, 0.0)
            if cooldown_until > now:
                remaining = int(cooldown_until - now)
                cooldown_skipped.append(f"{label} ({remaining}s remaining)")
                cooldown_skipped_names.append(label)
            else:
                available_slots.append(slot)

        if cooldown_skipped:
            self.logger.debug(
                "Skipping AI provider slots in cooldown: %s", ", ".join(cooldown_skipped)
            )

        if not available_slots and candidates:
            self.logger.warning(
                "All AI provider slots are currently in cooldown (%s); attempting all slots as failover",
                ", ".join(cooldown_skipped),
            )
            available_slots = list(candidates)

        return candidates, available_slots, cooldown_skipped, cooldown_skipped_names

    async def _request_provider_slot(
        self,
        provider: AIProvider,
        *,
        messages: List[Dict[str, str]],
        selected_model: str,
        temperature: float | None,
        max_tokens: int,
        reasoning_effort: str | None,
        thinking: bool | None,
        response_format: Dict[str, Any] | None,
        timeout_seconds: float,
        require_nonempty: bool = True,
    ) -> str:
        """Make one bounded transport attempt through an already selected slot."""
        async with asyncio.timeout(timeout_seconds):
            _record_provider_slot_attempt()
            response = await provider.chat_completion(
                messages=messages,
                model=selected_model,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                thinking=thinking,
                response_format=response_format,
            )
        if require_nonempty and (not isinstance(response, str) or not response.strip()):
            raise RuntimeError("provider returned an empty response")
        return response

    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 65536,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        response_format: Dict[str, Any] | None = None,
    ) -> str:
        return await self._chat_completion(
            messages,
            model,
            temperature,
            max_tokens,
            reasoning_effort,
            thinking,
            response_format,
            response_acceptor=None,
            max_semantic_rejections=0,
        )

    async def chat_completion_with_acceptance(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 65536,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        response_format: Dict[str, Any] | None = None,
        *,
        response_acceptor: Callable[[str], Awaitable[bool]],
        max_semantic_rejections: int = 1,
    ) -> str:
        """Return the last nonempty writer response after bounded semantic recovery.

        The acceptor decides only whether a response is usable for further article
        assessment. It is deliberately called outside transport exception handling.
        """
        if not 0 <= max_semantic_rejections <= 1:
            raise ValueError("max_semantic_rejections must be 0 or 1")
        return await self._chat_completion(
            messages,
            model,
            temperature,
            max_tokens,
            reasoning_effort,
            thinking,
            response_format,
            response_acceptor=response_acceptor,
            max_semantic_rejections=max_semantic_rejections,
        )

    async def _chat_completion(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None,
        max_tokens: int,
        reasoning_effort: str | None,
        thinking: bool | None,
        response_format: Dict[str, Any] | None,
        *,
        response_acceptor: Callable[[str], Awaitable[bool]] | None,
        max_semantic_rejections: int,
    ) -> str:
        (
            candidates,
            available_slots,
            cooldown_skipped,
            cooldown_skipped_names,
        ) = self._ordered_available_slots()
        use_acceptance = response_acceptor is not None
        acceptance_metadata: dict[str, Any] | None = None
        started_slots: set[str] = set()
        last_nonempty_response: str | None = None
        writer_response_count = 0
        semantic_transition_count = 0

        if use_acceptance:
            cooldown_decisions = [
                {"slot": slot[0], "decision": "skipped_active_cooldown"}
                if slot[0] in cooldown_skipped_names
                else {"slot": slot[0], "decision": "available_at_call_start"}
                for slot in candidates
            ]
            if cooldown_skipped and not any(
                decision["decision"] == "available_at_call_start" for decision in cooldown_decisions
            ):
                cooldown_decisions = [
                    {"slot": slot[0], "decision": "cooldown_override_all_slots_cooled"}
                    for slot in candidates
                ]
            acceptance_metadata = {
                "writer_response_count": 0,
                "semantic_transition_count": 0,
                "semantic_recovery_reason": None,
                "semantic_recovery_exhausted": False,
                "frozen_provider_slot_order": [slot[0] for slot in candidates],
                "available_provider_slot_order": [slot[0] for slot in available_slots],
                "started_provider_slots": [],
                "started_slot_models": [],
                "transport_failures": [],
                "cooldown_decisions": cooldown_decisions,
            }
            self.last_metadata = dict(acceptance_metadata)

        def sync_acceptance_metadata() -> None:
            if acceptance_metadata is not None:
                acceptance_metadata["writer_response_count"] = writer_response_count
                acceptance_metadata["semantic_transition_count"] = semantic_transition_count
                self.last_metadata.update(acceptance_metadata)

        slot_failures: list[ProviderSlotFailure] = []
        failures: list[str] = []
        failure_kinds: list[str] = []
        failure_labels: list[str] = []
        for slot_index, (label, provider, model_override) in enumerate(available_slots):
            selected_model = model_override or model
            if use_acceptance:
                if acceptance_metadata is not None and label not in started_slots:
                    started_slots.add(label)
                    acceptance_metadata["started_provider_slots"].append(label)
                    acceptance_metadata["started_slot_models"].append(
                        {"slot": label, "selected_model": selected_model}
                    )
                    sync_acceptance_metadata()

            try:
                self.logger.info("Trying AI provider slot %s (model=%s)", label, selected_model)
                slot_timeout = float(
                    getattr(provider, "request_timeout", None)
                    or getattr(self, "request_timeout", 300.0)
                    or 300.0
                )
                has_more_slots = slot_index + 1 < len(available_slots)
                if (
                    has_more_slots
                    and self.slot_timeout_cap is not None
                    and slot_timeout > self.slot_timeout_cap
                ):
                    slot_timeout = self.slot_timeout_cap
                response = await self._request_provider_slot(
                    provider,
                    messages=messages,
                    selected_model=selected_model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                    thinking=thinking,
                    response_format=response_format,
                    timeout_seconds=slot_timeout,
                )
            except Exception as exc:  # provider transport errors may advance the frozen sequence
                provider_exc: Exception | None = exc
                exc_type = type(exc).__name__
                kind = _classify_provider_failure(exc)
                if acceptance_metadata is not None:
                    acceptance_metadata["transport_failures"].append(
                        {
                            "slot": label,
                            "kind": kind,
                            "exception_type": exc_type,
                            "attempt": "initial",
                        }
                    )
                    sync_acceptance_metadata()

                quota_retry_after: float | None = None
                if kind == "quota":
                    quota_retry_after = extract_retry_after(exc)
                    has_more_slots = slot_index + 1 < len(available_slots)
                    max_retry_wait = 5.0 if has_more_slots else 900.0
                    if quota_retry_after is not None and 0 < quota_retry_after <= max_retry_wait:
                        self.logger.info(
                            "AI provider slot %s received rate limit (quota); waiting %s seconds as specified by Retry-After before retrying...",
                            label,
                            round(quota_retry_after, 2),
                        )
                        await asyncio.sleep(quota_retry_after)
                        try:
                            retry_response = await self._request_provider_slot(
                                provider,
                                messages=messages,
                                selected_model=selected_model,
                                temperature=temperature,
                                max_tokens=max_tokens,
                                reasoning_effort=reasoning_effort,
                                thinking=thinking,
                                response_format=response_format,
                                timeout_seconds=slot_timeout,
                                require_nonempty=False,
                            )
                            if isinstance(retry_response, str) and retry_response.strip():
                                response = retry_response
                                provider_exc = None
                            elif acceptance_metadata is not None:
                                acceptance_metadata["transport_failures"].append(
                                    {
                                        "slot": label,
                                        "kind": "empty_response",
                                        "exception_type": "EmptyResponse",
                                        "attempt": "quota_retry",
                                    }
                                )
                                sync_acceptance_metadata()
                        except Exception as retry_exc:
                            provider_exc = retry_exc
                            exc_type = type(provider_exc).__name__
                            kind = _classify_provider_failure(provider_exc)
                            if acceptance_metadata is not None:
                                acceptance_metadata["transport_failures"].append(
                                    {
                                        "slot": label,
                                        "kind": kind,
                                        "exception_type": exc_type,
                                        "attempt": "quota_retry",
                                    }
                                )
                                sync_acceptance_metadata()

                if provider_exc is None:
                    pass
                else:
                    if kind in ("quota", "server", "auth", "timeout"):
                        if kind == "quota":
                            if quota_retry_after is not None and quota_retry_after > 0:
                                cooldown = quota_retry_after
                            else:
                                cooldown = self.cooldown_seconds
                        else:
                            cooldown = min(self.cooldown_seconds, 300.0)
                        ProviderCascade._global_slot_cooldowns[label] = time.monotonic() + cooldown
                        self.logger.warning(
                            "AI provider slot %s failed with %s (%s); placed in global cooldown for %ds%s",
                            label,
                            kind,
                            exc_type,
                            int(cooldown),
                            " (from Retry-After)"
                            if kind == "quota"
                            and quota_retry_after is not None
                            and quota_retry_after > 0
                            else "",
                        )
                        self._alert_slot_failure(label, kind, exc_type, cooldown)
                        if acceptance_metadata is not None:
                            acceptance_metadata["cooldown_decisions"].append(
                                {
                                    "slot": label,
                                    "decision": "cooldown_applied",
                                    "kind": kind,
                                    "seconds": round(cooldown, 3),
                                }
                            )
                            sync_acceptance_metadata()
                    slot_failures.append(
                        ProviderSlotFailure(
                            slot=label,
                            kind=kind,
                            exception_type=exc_type,
                            routed_model=getattr(provider_exc, "routed_model", None),
                            completion_tokens=getattr(provider_exc, "completion_tokens", None),
                            finish_reason=getattr(provider_exc, "finish_reason", None),
                        )
                    )
                    failures.append(f"{label} ({exc_type})")
                    failure_labels.append(label)
                    failure_kinds.append(kind)
                    if slot_index < len(available_slots) - 1:
                        self.logger.warning(
                            "AI provider slot %s failed (%s: %s); switching to next slot (%s)",
                            label,
                            exc_type,
                            provider_exc,
                            available_slots[slot_index + 1][0],
                        )
                    else:
                        self.logger.warning(
                            "AI provider slot %s failed (%s: %s); no slots remain",
                            label,
                            exc_type,
                            provider_exc,
                        )
                    continue

            # Only transport activity is covered by the exception handler above. The
            # acceptor may do assessment work and its exceptions must propagate as-is.
            if acceptance_metadata is not None and label in ProviderCascade._global_slot_cooldowns:
                acceptance_metadata["cooldown_decisions"].append(
                    {"slot": label, "decision": "cooldown_cleared_after_response"}
                )
                sync_acceptance_metadata()
            self._clear_slot_failures(label)
            self._record_successful_slot_metadata(label, provider, selected_model)
            last_nonempty_response = response
            if not use_acceptance:
                return response

            writer_response_count += 1
            sync_acceptance_metadata()
            if response_acceptor is None:
                return response
            accepted = await response_acceptor(response)
            if accepted:
                if acceptance_metadata is not None:
                    acceptance_metadata["semantic_recovery_reason"] = (
                        "recovery_response_accepted"
                        if semantic_transition_count
                        else "first_response_accepted"
                    )
                sync_acceptance_metadata()
                return response

            if acceptance_metadata is None:
                raise RuntimeError("provider acceptance metadata was not initialized")
            acceptance_metadata["cooldown_decisions"].append(
                {"slot": label, "decision": "no_cooldown_for_semantic_rejection"}
            )
            if writer_response_count >= 2:
                acceptance_metadata["semantic_recovery_reason"] = "semantic_rejection_limit_reached"
                acceptance_metadata["semantic_recovery_exhausted"] = True
                sync_acceptance_metadata()
                return response
            if semantic_transition_count >= max_semantic_rejections:
                acceptance_metadata["semantic_recovery_reason"] = "semantic_recovery_disabled"
                acceptance_metadata["semantic_recovery_exhausted"] = True
                sync_acceptance_metadata()
                return response
            if slot_index + 1 >= len(available_slots):
                acceptance_metadata["semantic_recovery_reason"] = "no_remaining_provider_slots"
                acceptance_metadata["semantic_recovery_exhausted"] = True
                sync_acceptance_metadata()
                return response

            semantic_transition_count += 1
            acceptance_metadata["semantic_recovery_reason"] = "writer_response_unusable"
            sync_acceptance_metadata()

        if last_nonempty_response is not None:
            if acceptance_metadata is not None:
                acceptance_metadata["semantic_recovery_reason"] = (
                    "recovery_slots_transport_failed"
                    if semantic_transition_count
                    else "no_recovery_response"
                )
                acceptance_metadata["semantic_recovery_exhausted"] = True
                sync_acceptance_metadata()
            return last_nonempty_response

        if not failures:
            raise ProviderCascadeError("AI provider cascade has no configured slots")
        raise ProviderCascadeError(
            "All AI provider slots failed: " + "; ".join(failures),
            failure_kinds=failure_kinds,
            failure_labels=failure_labels,
            slot_failures=slot_failures,
        )

    def _record_successful_slot_metadata(
        self, label: str, provider: AIProvider, selected_model: str
    ) -> None:
        provider_metadata = getattr(provider, "last_metadata", None)
        self.last_metadata = dict(provider_metadata) if isinstance(provider_metadata, dict) else {}
        self.last_metadata.update(
            {
                "provider_slot": label,
                "actual_model": selected_model,
            }
        )


def envelope_facts_of_failure(exc: BaseException) -> tuple[str | None, int | None, str | None]:
    """Return (routed_model, completion_tokens, finish_reason) of a failed call.

    A cascade keeps these facts on the failed slot record, not on itself, so the
    newest slot that carries them wins. Returns Nones when nothing is known.
    """
    if isinstance(exc, ProviderCascadeError):
        for failure in reversed(exc.slot_failures):
            if failure.routed_model is not None or failure.finish_reason is not None:
                return failure.routed_model, failure.completion_tokens, failure.finish_reason
        return None, None, None
    return (
        getattr(exc, "routed_model", None),
        getattr(exc, "completion_tokens", None),
        getattr(exc, "finish_reason", None),
    )


def _routed_model_of(response: Any) -> str | None:
    """Return the model the router actually answered with, or None when absent."""
    model = getattr(response, "model", None)
    return model if isinstance(model, str) and model else None


def _extract_chat_completion_text(response: Any, logger: logging.Logger, provider: str) -> str:
    """Extract visible text from an OpenAI-compatible chat response."""
    if not response.choices:
        raise RuntimeError(f"{provider} returned no choices in response")

    choice = response.choices[0]
    finish_reason = choice.finish_reason
    refusal = getattr(choice.message, "refusal", None)
    usage = response.usage

    logger.debug(
        "%s response: finish_reason=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s",
        provider,
        finish_reason,
        usage.prompt_tokens if usage else None,
        usage.completion_tokens if usage else None,
        usage.total_tokens if usage else None,
    )

    if refusal:
        logger.warning("%s model refusal: %s", provider, refusal)

    content = choice.message.content
    text = content.strip() if content else ""
    if not text:
        completion_tokens = usage.completion_tokens if usage else None
        if finish_reason == "length":
            budget_error = TokenBudgetExhaustedError(
                f"{provider} returned empty content with finish_reason=length — the model "
                f"exhausted its token budget (possibly in reasoning) without producing output. "
                f"Consider increasing max_tokens_per_summary in config.yaml. "
                f"(prompt_tokens={usage.prompt_tokens if usage else 'N/A'}, "
                f"completion_tokens={usage.completion_tokens if usage else 'N/A'})"
            )
            budget_error.routed_model = _routed_model_of(response)
            budget_error.completion_tokens = completion_tokens
            budget_error.finish_reason = finish_reason
            raise budget_error
        empty_error = EmptyCompletionError(
            f"{provider} returned empty content "
            f"(finish_reason={finish_reason}, "
            f"prompt_tokens={usage.prompt_tokens if usage else 'N/A'}, "
            f"completion_tokens={usage.completion_tokens if usage else 'N/A'})"
        )
        empty_error.routed_model = _routed_model_of(response)
        empty_error.completion_tokens = completion_tokens
        empty_error.finish_reason = finish_reason
        raise empty_error
    if finish_reason == "length":
        logger.warning(
            "%s response was truncated (finish_reason=length); returning partial content. "
            "Consider increasing max_tokens_per_summary in config.yaml.",
            provider,
        )
    return text


class OpenAIProvider(AIProvider):
    """OpenAI API provider."""

    def __init__(
        self,
        api_key: str,
        logger: logging.Logger,
        timeout: int = 300,
        base_url: str = "",
    ):
        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url or None,
            timeout=float(timeout),
            max_retries=0,
        )
        self.logger = logger
        self.base_url = base_url.lower()
        self.request_timeout = float(timeout)
        max_concurrency_str = os.environ.get("OPENROUTER_MAX_CONCURRENCY", "4")
        try:
            max_concurrency = max(1, int(max_concurrency_str))
        except (ValueError, TypeError):
            max_concurrency = 4
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._mandatory_reasoning_models: set[str] = set()
        self.last_metadata: dict[str, Any] = {}

    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 65536,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        response_format: Dict[str, Any] | None = None,
    ) -> str:
        validate_model_allowed(model)
        # Every gateway here speaks the OpenRouter protocol, so the router quirks
        # (max_tokens, reasoning, floor routing) apply to all of them.
        is_openrouter = (
            "openrouter" in self.base_url
            or "orcarouter" in self.base_url
            or "tokenharbor" in self.base_url
        )
        if is_openrouter and _is_openrouter_free_router(model):
            # Reasoning tokens count against max_tokens, and a free pool member
            # that thinks without a bound returns an empty stage answer.
            reasoning_effort = "none"
            thinking = False

        effective_max_tokens = (
            _resolve_openrouter_max_tokens(max_tokens) if is_openrouter else max_tokens
        )
        # Only the free router picks its member at random, so only its call is streamed.
        rejected_members = (
            _REJECTED_ROUTED_MODELS.get()
            if is_openrouter and _is_openrouter_free_router(model)
            else frozenset()
        )

        create_kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            ("max_tokens" if is_openrouter else "max_completion_tokens"): effective_max_tokens,
        }

        if temperature is not None:
            create_kwargs["temperature"] = temperature
        if is_openrouter:
            extra = create_kwargs.setdefault("extra_body", {})
            if thinking is False or reasoning_effort == "none":
                if model in self._mandatory_reasoning_models:
                    extra["reasoning"] = {"effort": "low"}
                else:
                    extra["reasoning"] = {"effort": "none"}
            else:
                env_effort = (os.environ.get("OPENROUTER_REASONING_EFFORT") or "").strip()
                raw_max_reasoning = (
                    os.environ.get("OPENROUTER_REASONING_MAX_TOKENS") or ""
                ).strip()
                reasoning: dict[str, Any]
                if reasoning_effort is not None:
                    reasoning = {"effort": reasoning_effort}
                elif env_effort:
                    reasoning = {"effort": env_effort}
                elif raw_max_reasoning.isdigit() and int(raw_max_reasoning) > 0:
                    reasoning = {"max_tokens": int(raw_max_reasoning)}
                else:
                    reasoning = {"effort": "low"}
                extra["reasoning"] = reasoning
                if (
                    "max_tokens" in reasoning
                    and isinstance(reasoning["max_tokens"], int)
                    and reasoning["max_tokens"] > 0
                ):
                    needed_tokens = reasoning["max_tokens"] + 4096
                    if effective_max_tokens < needed_tokens:
                        effective_max_tokens = needed_tokens
                        create_kwargs["max_tokens"] = effective_max_tokens
        else:
            if reasoning_effort is not None and reasoning_effort != "none":
                create_kwargs["reasoning_effort"] = reasoning_effort
        if thinking is not None:
            create_kwargs.setdefault("extra_body", {})["thinking"] = {
                "type": "enabled" if thinking else "disabled"
            }
        floor_quantizations = _openrouter_floor_quantizations(model) if is_openrouter else []
        if floor_quantizations:
            # ":floor" routes to the cheapest provider regardless of precision. The
            # allowlist keeps that price-first routing inside the chosen precisions.
            create_kwargs.setdefault("extra_body", {})["provider"] = {
                "quantizations": floor_quantizations
            }
        if response_format is not None and is_openrouter and model.startswith("anthropic/"):
            # OpenRouter rejects structured-output schemas for Anthropic models with a
            # generic 400 that bypasses the reasoning retry path. Callers parse JSON
            # from plain text, so the schema is dropped instead of failing the batch.
            self.logger.debug("Dropping response_format for OpenRouter model=%s", model)
            response_format = None
        if response_format is not None:
            create_kwargs["response_format"] = response_format

        if "orcarouter" in self.base_url:
            provider_label = "OrcaRouter"
        elif "tokenharbor" in self.base_url:
            provider_label = "TokenHarbor"
        elif is_openrouter:
            provider_label = "OpenRouter"
        else:
            provider_label = "OpenAI"
        prompt_chars = sum(len(m.get("content") or "") for m in messages)
        self.logger.info(
            "→ %s request: model=%s max_tokens=%s prompt_chars=%s",
            provider_label,
            model,
            effective_max_tokens,
            prompt_chars,
        )
        # Bound by the attempt loop below; declared so the accounting reads a defined name.
        response: Any = None
        _t0 = time.monotonic()
        try:
            async with self._semaphore:
                # The transport's read timeout is reset by any bytes received from the
                # server.  Some gateways keep a stalled generation alive with
                # periodic TLS/HTTP keep-alives, so inactivity alone is not a
                # sufficient bound for a publication job.  Bound the complete
                # provider operation, including compatibility retries, by the
                # configured API timeout.
                async with asyncio.timeout(self.request_timeout):
                    max_gateway_retries = 1
                    for gateway_attempt in range(max_gateway_retries + 1):
                        try:
                            _record_provider_transport_attempt()
                            if rejected_members:
                                stream = await self.client.chat.completions.create(
                                    **create_kwargs, stream=True
                                )
                                response = await _collect_routed_stream(stream, rejected_members)
                            else:
                                response = await self.client.chat.completions.create(
                                    **create_kwargs
                                )
                            break
                        except OpenAIBadRequestError as exc:
                            response = await self._handle_bad_request(
                                create_kwargs, exc, reasoning_effort
                            )
                            break
                        except (
                            json.JSONDecodeError,
                            httpx.DecodingError,
                            httpx.RemoteProtocolError,
                            OpenAIAPIConnectionError,
                            OpenAIInternalServerError,
                        ) as exc:
                            if gateway_attempt < max_gateway_retries:
                                self.logger.warning(
                                    "⚠️ %s upstream gateway glitch (%s: %s); retrying in 2.0s (attempt %d/%d)...",
                                    provider_label,
                                    type(exc).__name__,
                                    exc,
                                    gateway_attempt + 1,
                                    max_gateway_retries,
                                )
                                await asyncio.sleep(2.0)
                                continue
                            raise
        except TimeoutError:
            _elapsed = time.monotonic() - _t0
            self.logger.warning(
                "✗ %s request timed out after %.1fs: model=%s max_tokens=%s prompt_chars=%s timeout=%ss",
                provider_label,
                _elapsed,
                model,
                effective_max_tokens,
                prompt_chars,
                self.request_timeout,
            )
            raise
        except Exception as exc:
            _elapsed = time.monotonic() - _t0
            self.logger.warning(
                "✗ %s request failed after %.1fs: model=%s exc=%s: %s",
                provider_label,
                _elapsed,
                model,
                type(exc).__name__,
                exc,
            )
            raise
        _elapsed = time.monotonic() - _t0

        # Accounting, metadata and the call log come before the text check: an answer
        # without text (empty content, token cap) is still a completed request that
        # spent tokens, and its routed model is the only evidence of a degraded member.
        usage = response.usage
        finish_reason = response.choices[0].finish_reason if response.choices else None
        if not isinstance(finish_reason, str):
            finish_reason = None
        response_id = getattr(response, "id", None)
        if not isinstance(response_id, str):
            response_id = None
        details = getattr(usage, "completion_tokens_details", None) if usage else None
        reasoning_tokens = (
            details.get("reasoning_tokens")
            if isinstance(details, dict)
            else getattr(details, "reasoning_tokens", None)
        )
        if not isinstance(reasoning_tokens, (int, float)):
            reasoning_tokens = None
        routed_model = _routed_model_of(response)
        usage_record = usage_record_from_response(
            response,
            provider=provider_label,
            model=model,
            elapsed_seconds=_elapsed,
            finish_reason=finish_reason,
            routed_model=routed_model,
        )
        self.last_metadata = {
            "actual_provider": provider_label,
            # The configured slot the call went to. The member a router pool answered
            # with is routed_model; the two differ for openrouter/free.
            "actual_model": model,
            "routed_model": routed_model,
            "response_id": response_id,
            "finish_reason": finish_reason,
            "prompt_tokens": getattr(usage, "prompt_tokens", None) if usage else None,
            "completion_tokens": getattr(usage, "completion_tokens", None) if usage else None,
            "total_tokens": getattr(usage, "total_tokens", None) if usage else None,
            "reasoning_tokens": reasoning_tokens,
            "cached_tokens": usage_record.cached_tokens,
            "cost_usd": usage_record.cost_usd,
        }
        self.logger.info(
            "← %s response: elapsed=%.1fs finish_reason=%s prompt_tokens=%s completion_tokens=%s",
            provider_label,
            _elapsed,
            finish_reason or "?",
            usage.prompt_tokens if usage else None,
            usage.completion_tokens if usage else None,
        )
        call_context = get_llm_call_context()
        if call_context is not None:
            self.logger.info(
                "llm_call stage=%s prompt_hash=%s response_id=%s model=%s routed_model=%s "
                "max_tokens=%s reasoning_effort=%s story_count=%s prompt_tokens=%s "
                "completion_tokens=%s reasoning_tokens=%s finish_reason=%s",
                call_context.stage,
                call_context.prompt_hash or "-",
                getattr(response, "id", None) or "-",
                model,
                routed_model or "-",
                effective_max_tokens,
                reasoning_effort or "-",
                call_context.story_count if call_context.story_count is not None else "-",
                usage.prompt_tokens if usage else None,
                usage.completion_tokens if usage else None,
                reasoning_tokens,
                finish_reason or "?",
            )
        try:
            record_llm_usage(usage_record)
        except Exception:  # noqa: BLE001 - accounting must never fail a model call
            self.logger.warning("could not record LLM usage", exc_info=True)
        result = _extract_chat_completion_text(response, self.logger, provider_label)
        return result

    async def _handle_bad_request(
        self,
        create_kwargs: Dict[str, Any],
        original_exc: OpenAIBadRequestError,
        reasoning_effort: str | None,
    ):
        """Handle a BadRequestError by retrying with stripped parameters."""
        self.logger.warning(
            "OpenAI/OpenRouter BadRequestError: %s (provider=%s, model=%s, params=%s)",
            original_exc,
            "OpenRouter" if "openrouter" in str(self.base_url).lower() else "OpenAI",
            create_kwargs.get("model"),
            [k for k in create_kwargs if k != "messages"],
        )
        if "openrouter" in str(self.base_url).lower() and _request_has_openrouter_reasoning(
            create_kwargs
        ):
            reasoning_cfg = create_kwargs.get("extra_body", {}).get("reasoning", {})
            if "reasoning is mandatory" in str(original_exc).lower():
                model_name = str(create_kwargs.get("model", ""))
                self._mandatory_reasoning_models.add(model_name)
                self.logger.info(
                    "Model %s requires mandatory reasoning; retrying with effort='low'",
                    model_name,
                )
                create_kwargs["extra_body"]["reasoning"] = {"effort": "low"}
                try:
                    _record_provider_transport_attempt()
                    return await self.client.chat.completions.create(**create_kwargs)
                except OpenAIBadRequestError as exc:
                    self.logger.warning("retry with effort='low' failed: %s", exc)
            elif "max_tokens" in reasoning_cfg:
                self.logger.warning(
                    "OpenRouter reasoning.max_tokens rejected for %s (%s); retrying with effort='low'",
                    create_kwargs.get("model"),
                    original_exc,
                )
                create_kwargs["extra_body"]["reasoning"] = {"effort": "low"}
                try:
                    _record_provider_transport_attempt()
                    return await self.client.chat.completions.create(**create_kwargs)
                except OpenAIBadRequestError as exc:
                    self.logger.warning("retry with effort='low' failed: %s", exc)
            elif (
                "reasoning is mandatory" not in str(original_exc).lower()
                and reasoning_cfg.get("effort") != "none"
            ):
                raise original_exc
        if reasoning_effort is not None and "reasoning_effort" in create_kwargs:
            self.logger.debug(
                "reasoning_effort=%r rejected by model, retrying without it: %s",
                reasoning_effort,
                original_exc,
            )
            create_kwargs.pop("reasoning_effort")
            try:
                _record_provider_transport_attempt()
                return await self.client.chat.completions.create(**create_kwargs)
            except OpenAIBadRequestError as exc:
                self.logger.warning("retry without reasoning_effort failed: %s", exc)

        if "extra_body" in create_kwargs and "reasoning" in create_kwargs["extra_body"]:
            self.logger.warning(
                "OpenRouter reasoning policy rejected by model=%s; retrying without reasoning field",
                create_kwargs.get("model"),
            )
            create_kwargs["extra_body"].pop("reasoning")
            if not create_kwargs["extra_body"]:
                create_kwargs.pop("extra_body")
            try:
                _record_provider_transport_attempt()
                return await self.client.chat.completions.create(**create_kwargs)
            except OpenAIBadRequestError as exc:
                self.logger.warning("retry without extra_body.reasoning failed: %s", exc)

        if "response_format" in create_kwargs:
            create_kwargs.pop("response_format")
            try:
                _record_provider_transport_attempt()
                return await self.client.chat.completions.create(**create_kwargs)
            except OpenAIBadRequestError as exc:
                self.logger.warning("retry without response_format failed: %s", exc)

        if "max_completion_tokens" in create_kwargs:
            create_kwargs["max_tokens"] = create_kwargs.pop("max_completion_tokens")
            try:
                _record_provider_transport_attempt()
                return await self.client.chat.completions.create(**create_kwargs)
            except OpenAIBadRequestError as exc:
                self.logger.warning("retry with max_tokens failed: %s", exc)

        raise original_exc


class GoogleProvider(AIProvider):
    """Google Gemini provider through Google's OpenAI-compatible endpoint."""

    def __init__(
        self,
        api_key: str,
        logger: logging.Logger,
        timeout: int = 300,
        default_reasoning_effort: str = "high",
    ):
        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url=GOOGLE_BASE_URL,
            timeout=float(timeout),
            max_retries=0,
        )
        self.logger = logger
        self.default_reasoning_effort = default_reasoning_effort

    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,  # noqa: ARG002 — Gemini 3 uses model defaults
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,  # noqa: ARG002 — accepted, reasoning_effort used for Gemini
        response_format: Dict[str, Any] | None = None,
    ) -> str:
        """Generate text with Gemini-compatible Chat Completions parameters."""
        validate_model_allowed(model)
        output_tokens = min(max_tokens, GOOGLE_MAX_OUTPUT_TOKENS)

        if max_tokens > GOOGLE_MAX_OUTPUT_TOKENS:
            self.logger.debug(
                "Capping Google output budget from %s to Gemini limit %s",
                max_tokens,
                GOOGLE_MAX_OUTPUT_TOKENS,
            )

        # Strip provider namespace prefixes (e.g. "google/", "models/") so that
        # unified model identifiers like "google/gemini-3.7-flash" work seamlessly
        # with Google's native API endpoints without 404 errors.
        normalized_model = model
        if normalized_model.startswith("models/"):
            normalized_model = normalized_model.removeprefix("models/")
        if normalized_model.startswith("google/"):
            normalized_model = normalized_model.removeprefix("google/")

        effort = reasoning_effort if reasoning_effort is not None else self.default_reasoning_effort
        create_kwargs: Dict[str, Any] = {
            "model": normalized_model,
            "messages": messages,
            "max_completion_tokens": output_tokens,
            "reasoning_effort": effort,
        }
        if response_format is not None:
            create_kwargs["response_format"] = response_format

        prompt_chars = sum(len(m.get("content") or "") for m in messages)
        self.logger.info(
            "→ Google request: model=%s max_tokens=%s prompt_chars=%s",
            normalized_model,
            output_tokens,
            prompt_chars,
        )
        _t0 = time.monotonic()
        _record_provider_transport_attempt()
        response = await self.client.chat.completions.create(**create_kwargs)
        _elapsed = time.monotonic() - _t0
        record_call_usage(
            response,
            provider="Google Gemini",
            model=normalized_model,
            elapsed_seconds=_elapsed,
        )
        result = _extract_chat_completion_text(response, self.logger, "Google Gemini")
        usage = response.usage
        self.logger.info(
            "← Google response: elapsed=%.1fs finish_reason=%s prompt_tokens=%s completion_tokens=%s",
            _elapsed,
            response.choices[0].finish_reason if response.choices else "?",
            usage.prompt_tokens if usage else None,
            usage.completion_tokens if usage else None,
        )
        return result


class OllamaProvider(AIProvider):
    """Ollama local LLM provider."""

    def __init__(self, base_url: str, logger: logging.Logger, timeout: int = 300):
        self.base_url = base_url.rstrip("/")
        self.logger = logger
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,  # noqa: ARG002 — accepted, not used by Ollama
        thinking: bool | None = None,  # noqa: ARG002 — accepted, not used by Ollama
        response_format: (Dict[str, Any] | None) = None,  # noqa: ARG002 — accepted, not used by Ollama
    ) -> str:
        url = f"{self.base_url}/api/chat"
        options: Dict[str, Any] = {"num_predict": max_tokens}
        if temperature is not None:
            options["temperature"] = temperature
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": options,
        }

        self.logger.debug(
            "Ollama request: url=%s model=%s timeout=%s",
            _redact_url(url),
            model,
            self.timeout.total,
        )

        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            _record_provider_transport_attempt()
            async with session.post(url, json=payload) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Ollama API error {resp.status}: {body[:200]}")
                data = await resp.json(content_type=None)
                self.logger.debug(
                    "Ollama response: status=%s content_length=%s",
                    resp.status,
                    resp.content_length,
                )

        resp_model = data.get("model", model)
        eval_count = data.get("eval_count")
        prompt_eval_count = data.get("prompt_eval_count")
        done_reason = data.get("done_reason")
        self.logger.debug(
            "Ollama metadata: model=%s eval_count=%s prompt_eval_count=%s done_reason=%s",
            resp_model,
            eval_count,
            prompt_eval_count,
            done_reason,
        )

        content: str = data.get("message", {}).get("content", "")
        text = content.strip()
        if not text:
            if done_reason == "length":
                raise TokenBudgetExhaustedError(
                    f"Ollama returned empty content with done_reason=length — the model "
                    f"exhausted its token budget without producing output. "
                    f"Consider increasing max_tokens_per_summary in config.yaml. "
                    f"(model={resp_model}, eval_count={eval_count}, "
                    f"prompt_eval_count={prompt_eval_count})"
                )
            raise RuntimeError(
                f"Ollama returned empty content "
                f"(model={resp_model}, eval_count={eval_count}, "
                f"prompt_eval_count={prompt_eval_count})"
            )
        if done_reason == "length":
            self.logger.warning(
                "Ollama response was truncated (done_reason=length); returning partial content. "
                "Consider increasing max_tokens_per_summary in config.yaml."
            )
        return text


class AnthropicProvider(AIProvider):
    """Anthropic Claude API provider."""

    def __init__(self, api_key: str, logger: logging.Logger, timeout: int = 300):
        self._api_key = api_key
        self.logger = logger
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def chat_completion(  # pylint: disable=too-many-positional-arguments
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,  # noqa: ARG002 — accepted, not used by Anthropic
        thinking: bool | None = None,  # noqa: ARG002 — accepted, not used by Anthropic
        response_format: (Dict[str, Any] | None) = None,  # noqa: ARG002 — accepted, not used by Anthropic
    ) -> str:
        validate_model_allowed(model)
        # Extract system message and user messages

        system_text = ""
        api_messages = []
        for msg in messages:
            if msg["role"] == "system":
                system_text = msg["content"]
            else:
                api_messages.append(msg)

        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload: Dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": api_messages,
        }
        if system_text:
            payload["system"] = system_text
        if temperature is not None:
            payload["temperature"] = temperature

        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            _record_provider_transport_attempt()
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Anthropic API error {resp.status}: {body[:200]}")
                data = await resp.json(content_type=None)

        stop_reason = data.get("stop_reason")
        usage = data.get("usage") or {}
        record_call_usage(
            {
                "id": data.get("id"),
                "usage": {
                    "prompt_tokens": usage.get("input_tokens"),
                    "completion_tokens": usage.get("output_tokens"),
                },
            },
            provider="Anthropic",
            model=model,
            elapsed_seconds=None,
        )
        self.logger.debug(
            "Anthropic response: stop_reason=%s input_tokens=%s output_tokens=%s",
            stop_reason,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
        )

        content_blocks = data.get("content") or []
        texts = [block.get("text", "") for block in content_blocks if block.get("type") == "text"]
        text = "\n".join(texts).strip()
        if not text:
            if stop_reason == "max_tokens":
                raise TokenBudgetExhaustedError(
                    f"Anthropic returned empty content with stop_reason=max_tokens — the model "
                    f"exhausted its token budget without producing output. "
                    f"Consider increasing max_tokens_per_summary in config.yaml. "
                    f"(input_tokens={usage.get('input_tokens', 'N/A')}, "
                    f"output_tokens={usage.get('output_tokens', 'N/A')})"
                )
            raise RuntimeError(
                f"Anthropic returned empty content "
                f"(stop_reason={stop_reason}, "
                f"input_tokens={usage.get('input_tokens', 'N/A')}, "
                f"output_tokens={usage.get('output_tokens', 'N/A')})"
            )
        if stop_reason == "max_tokens":
            self.logger.warning(
                "Anthropic response was truncated (stop_reason=max_tokens); returning partial content. "
                "Consider increasing max_tokens_per_summary in config.yaml."
            )
        return text


def create_provider(  # noqa: C901
    provider_name: str,
    logger: logging.Logger,
    *,
    openai_api_key: str = "",
    openai_base_url: str = "",
    anthropic_api_key: str = "",
    google_api_key: str = "",
    google_api_keys: list[str] | tuple[str, ...] | None = None,
    openrouter_api_key: str = "",
    openrouter_base_url: str = OPENROUTER_BASE_URL,
    openrouter_model: str = "openrouter/free",
    openrouter_model_2: str = "",
    openrouter_models: Sequence[str] | None = None,
    ollama_base_url: str = "http://localhost:11434",
    api_timeout: int = 300,
    reasoning_effort: str | None = None,
    cascade_slot_timeout_cap: float | None = 240.0,
) -> AIProvider:
    """
    Factory function to create an AI provider.

    Args:
        provider_name: One of 'openai', 'ollama', 'anthropic', 'google'
        logger: Logger instance
        openai_api_key: OpenAI API key (required for 'openai' provider)
        anthropic_api_key: Anthropic API key (required for 'anthropic' provider)
        google_api_key: Gemini API key (required for 'google' provider)
        google_api_keys: Optional additional Gemini keys used as failover slots
        openrouter_api_key: Optional OpenRouter key used as the final failover slot
        openrouter_base_url: OpenRouter-compatible API base URL
        openrouter_model: Model used by the OpenRouter failover slot
        ollama_base_url: Ollama server URL (for 'ollama' provider)
        api_timeout: HTTP request timeout in seconds
        reasoning_effort: Optional reasoning effort hint for models supporting it
        cascade_slot_timeout_cap: Maximum timeout for each nonfinal provider-cascade slot

    Returns:
        AIProvider instance

    Raises:
        ValueError: If provider_name is unknown or required keys are missing
    """
    name = provider_name.lower()
    if name in ("orcarouter", "tokenharbor"):
        # OrcaRouter and TokenHarbor are OpenRouter-compatible gateways: the same
        # client, with their key, base URL and models mapped onto the OpenRouter
        # ones.
        name = "openrouter"

    if name == "openai":
        if not openai_api_key:
            raise ValueError("OPENAI_API_KEY is required for OpenAI provider")
        return OpenAIProvider(
            api_key=openai_api_key,
            logger=logger,
            timeout=api_timeout,
            base_url=openai_base_url,
        )

    if name == "ollama":
        ollama_timeout = max(api_timeout, 120)
        return OllamaProvider(base_url=ollama_base_url, logger=logger, timeout=ollama_timeout)

    if name == "anthropic":
        if not anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY is required for Anthropic provider")
        return AnthropicProvider(api_key=anthropic_api_key, logger=logger, timeout=api_timeout)

    if name == "google":
        keys: list[str] = []
        for key in [google_api_key, *(google_api_keys or [])]:
            if key and key not in keys:
                keys.append(key)
        if not google_api_key:
            raise ValueError("GEMINI_API_KEY is required as the primary Google provider key")

        google_timeout = api_timeout
        slots: list[tuple[str, AIProvider, str]] = [
            (
                f"google-{index}",
                GoogleProvider(
                    api_key=key,
                    logger=logger,
                    timeout=google_timeout,
                    default_reasoning_effort=reasoning_effort or "high",
                ),
                "",
            )
            for index, key in enumerate(keys, start=1)
        ]
        if openrouter_api_key:
            slots.append(
                (
                    "openrouter",
                    OpenAIProvider(
                        api_key=openrouter_api_key,
                        logger=logger,
                        timeout=api_timeout,
                        base_url=openrouter_base_url,
                    ),
                    openrouter_model,
                )
            )
        if len(slots) == 1:
            return slots[0][1]
        return ProviderCascade(slots, logger, slot_timeout_cap=cascade_slot_timeout_cap)

    if name == "openrouter":
        if not openrouter_api_key:
            raise ValueError("OPENROUTER_API_KEY is required for OpenRouter provider")

        models_list: list[str] = []
        if openrouter_models is not None:
            models_list = [m.strip() for m in openrouter_models if m and m.strip()]
        else:
            for part in (openrouter_model or "").split(","):
                part_clean = part.strip()
                if part_clean and part_clean not in models_list:
                    models_list.append(part_clean)
            if openrouter_model_2 and openrouter_model_2.strip() not in models_list:
                models_list.append(openrouter_model_2.strip())

        if not models_list:
            models_list = ["openrouter/free"]

        for m in models_list:
            validate_model_allowed(m)

        if len(models_list) > 1:
            slots = [
                (
                    "openrouter-primary",
                    OpenAIProvider(
                        api_key=openrouter_api_key,
                        logger=logger,
                        timeout=api_timeout,
                        base_url=openrouter_base_url,
                    ),
                    models_list[0],
                )
            ]
            for idx, m in enumerate(models_list[1:], start=2):
                slot_name = "openrouter-secondary" if idx == 2 else f"openrouter-fallback-{idx}"
                slots.append(
                    (
                        slot_name,
                        OpenAIProvider(
                            api_key=openrouter_api_key,
                            logger=logger,
                            timeout=api_timeout,
                            base_url=openrouter_base_url,
                        ),
                        m,
                    )
                )
            return ProviderCascade(slots, logger, slot_timeout_cap=cascade_slot_timeout_cap)

        return OpenAIProvider(
            api_key=openrouter_api_key,
            logger=logger,
            timeout=api_timeout,
            base_url=openrouter_base_url,
        )

    raise ValueError(
        f"Unknown AI provider: '{provider_name}'. "
        f"Supported providers: openai, ollama, anthropic, google, openrouter, "
        f"orcarouter, tokenharbor"
    )


def ensure_provider_cascade(
    provider: AIProvider,
    *,
    logger: logging.Logger,
    slot_name: str = "primary",
    slot_model: str | None = None,
) -> ProviderCascade:
    """Ensure the provider exhibits uniform ProviderCascade error semantics for editorial callers.

    A single configured OpenRouter model is a plain provider, so callers could
    pass their own default model and lose the configured one. ``slot_model``
    pins the configured model into the cascade slot; an existing cascade keeps
    its own per-slot models.
    """
    if isinstance(provider, ProviderCascade):
        return provider
    return ProviderCascade([(slot_name, provider, slot_model)], logger)


def apply_reasoning_settings(
    chat_kwargs: dict[str, Any], effort: str | None, *, headroom_tokens: int = 0
) -> dict[str, Any]:
    """Set a call's reasoning level; reasoning tokens count against max_tokens.

    ``none``/``None`` disables thinking. Any other level enables it and adds
    ``headroom_tokens`` so reasoning cannot crowd out the visible answer.
    """
    if effort in (None, "none"):
        chat_kwargs["reasoning_effort"] = "none"
        chat_kwargs["thinking"] = False
        return chat_kwargs
    chat_kwargs["reasoning_effort"] = effort
    chat_kwargs.pop("thinking", None)
    # Anthropic extended thinking accepts only the default temperature.
    chat_kwargs.pop("temperature", None)
    if headroom_tokens > 0:
        chat_kwargs["max_tokens"] = int(chat_kwargs.get("max_tokens") or 0) + headroom_tokens
    return chat_kwargs
