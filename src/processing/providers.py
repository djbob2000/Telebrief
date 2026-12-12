"""Provider resolution for Event-First processing work."""

from __future__ import annotations

import logging
from typing import Any

from src.ai_providers import (
    TOKENHARBOR_BASE_URL,
    OpenAIProvider,
    ProviderCascade,
    create_provider,
)


def _get(config: Any, name: str, default: Any = "") -> Any:
    return getattr(config, name, default) or default


def _tokenharbor_processing_provider(
    config: Any, logger: logging.Logger, timeout: int
) -> tuple[OpenAIProvider, str] | None:
    """Build the TokenHarbor background transport, or None when not configured.

    Only the background moves: the writer keeps its own OpenRouter cascade.
    When TokenHarbor is already the whole provider, this override would only
    repeat the lane, so it is skipped.
    """
    model = str(_get(config, "tokenharbor_processing_model")).strip()
    api_key = str(_get(config, "tokenharbor_api_key")).strip()
    if not model or not api_key:
        return None
    provider_name = str(getattr(getattr(config, "settings", None), "ai_provider", "")).lower()
    if provider_name == "tokenharbor":
        return None
    return OpenAIProvider(
        api_key=api_key,
        base_url=str(_get(config, "tokenharbor_base_url", TOKENHARBOR_BASE_URL)),
        logger=logger,
        timeout=timeout,
    ), model


def _fallback_label(label: str) -> str:
    """Name a slot so ProviderCascade orders it after the primary slots."""
    lowered = label.lower()
    if "fallback" in lowered or "secondary" in lowered or "backup" in lowered:
        return label
    return f"{label}-fallback"


class _NoInjectedRuntime:
    """Runtime view that hides injected cascades from the fallback path."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime

    def __getattr__(self, name: str) -> Any:
        if name in ("processing_provider_cascade", "provider_cascade"):
            return None
        return getattr(self._runtime, name)


def resolve_processing_provider(
    runtime: Any,
    config: Any,
    logger: logging.Logger,
    *,
    request_timeout: int | None = None,
) -> Any:
    """Resolve a provider without letting the editorial cascade replace processing routing.

    A configured TokenHarbor background model is the primary slot and the
    existing OpenRouter processing routing is the fallback. The background can
    move to that gateway without touching the writer. Otherwise the existing
    behavior is unchanged: OpenRouter processing uses its dedicated model as a
    one-slot cascade override when configured, and other providers keep the
    runtime injection behavior.
    """
    timeout = request_timeout or 300
    harbor = _tokenharbor_processing_provider(config, logger, timeout)
    if harbor is None:
        return _resolve_openrouter_processing(runtime, config, logger, timeout)

    slots: list[tuple[str, Any, str | None]] = [("tokenharbor-processing", harbor[0], harbor[1])]
    if str(getattr(config, "openrouter_api_key", "") or "").strip():
        fallback = _resolve_openrouter_processing(
            _NoInjectedRuntime(runtime), config, logger, timeout
        )
        if isinstance(fallback, ProviderCascade):
            fallback_slots: list[tuple[str, Any, str | None]] = list(fallback.providers)
        else:
            fallback_model = _configured_openrouter_models(
                str(_get(config, "openrouter_model")),
                str(_get(config, "openrouter_model_2")),
                getattr(config, "openrouter_models", None),
            )[0]
            fallback_slots = [("openrouter-processing", fallback, fallback_model)]
        # ProviderCascade rotates every slot whose label does not name it a
        # fallback, so the OpenRouter lane must carry the word to stay behind
        # TokenHarbor instead of taking every other call.
        slots.extend(
            (_fallback_label(label), provider, model) for label, provider, model in fallback_slots
        )
    return ProviderCascade(slots, logger)


def _resolve_openrouter_processing(
    runtime: Any, config: Any, logger: logging.Logger, timeout: int
) -> Any:
    provider_name = str(config.settings.ai_provider).lower()
    processing_model = str(getattr(config, "openrouter_processing_model", "") or "").strip()
    if provider_name in ("openrouter", "orcarouter", "tokenharbor"):
        if processing_model:
            provider = create_provider(
                provider_name,
                logger,
                openai_api_key=config.openai_api_key,
                anthropic_api_key=config.anthropic_api_key,
                google_api_key=config.gemini_api_key,
                openrouter_api_key=config.openrouter_api_key,
                openrouter_base_url=getattr(config, "openrouter_base_url", ""),
                openrouter_model=processing_model,
                openrouter_model_2="",
                openrouter_models=[processing_model],
                api_timeout=timeout,
            )
            # A single OpenAIProvider accepts the caller's model parameter directly.
            # Keep the configured processing model in a cascade slot so it overrides
            # that input.
            return ProviderCascade([("openrouter-processing", provider, processing_model)], logger)

        processing_provider = getattr(runtime, "processing_provider_cascade", None)
        if processing_provider is not None:
            return processing_provider

        configured_models = getattr(config, "openrouter_models", None)
        configured_model_2 = getattr(config, "openrouter_model_2", "")
        provider = create_provider(
            provider_name,
            logger,
            openai_api_key=config.openai_api_key,
            anthropic_api_key=config.anthropic_api_key,
            google_api_key=config.gemini_api_key,
            openrouter_api_key=config.openrouter_api_key,
            openrouter_base_url=getattr(config, "openrouter_base_url", ""),
            openrouter_model=config.openrouter_model,
            openrouter_model_2=configured_model_2,
            openrouter_models=configured_models,
            api_timeout=timeout,
        )
        if isinstance(provider, ProviderCascade):
            return provider

        model_slots = _configured_openrouter_models(
            config.openrouter_model, configured_model_2, configured_models
        )
        return ProviderCascade([("openrouter-primary", provider, model_slots[0])], logger)

    injected_provider = getattr(runtime, "processing_provider_cascade", None) or getattr(
        runtime, "provider_cascade", None
    )
    if injected_provider is not None:
        return injected_provider

    return create_provider(
        provider_name,
        logger,
        openai_api_key=config.openai_api_key,
        anthropic_api_key=config.anthropic_api_key,
        google_api_key=config.gemini_api_key,
        openrouter_api_key=config.openrouter_api_key,
        openrouter_base_url=getattr(config, "openrouter_base_url", ""),
        openrouter_model=config.openrouter_model,
        openrouter_model_2=getattr(config, "openrouter_model_2", ""),
        openrouter_models=getattr(config, "openrouter_models", None),
        api_timeout=timeout,
    )


def _configured_openrouter_models(
    openrouter_model: str,
    openrouter_model_2: str,
    openrouter_models: list[str] | tuple[str, ...] | None,
) -> list[str]:
    """Mirror create_provider's model-slot normalization for a plain provider."""
    if openrouter_models is not None:
        models = [model.strip() for model in openrouter_models if model and model.strip()]
    else:
        models = []
        for part in (openrouter_model or "").split(","):
            model = part.strip()
            if model and model not in models:
                models.append(model)
        model_2 = (openrouter_model_2 or "").strip()
        if model_2 and model_2 not in models:
            models.append(model_2)
    return models or ["openrouter/free"]
