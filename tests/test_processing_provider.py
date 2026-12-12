# ruff: noqa: S101
"""Routing behavior for Event-First processing providers."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import patch

from src.ai_providers import ProviderCascade
from src.processing.event_authority import EventAuthorityService
from src.processing.providers import resolve_processing_provider


class RecordingProvider:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.models: list[str] = []

    async def chat_completion(self, *, model: str, **kwargs: object) -> str:
        self.models.append(model)
        if self.fail:
            raise RuntimeError("provider unavailable")
        return f"response from {model}"


def _config(provider: str = "openrouter", *, processing_model: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(ai_provider=provider, ai_model="editorial/request-model"),
        openai_api_key="openai-key",
        anthropic_api_key="anthropic-key",
        gemini_api_key="google-key",
        openrouter_api_key="router-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        openrouter_model="editorial/primary",
        openrouter_model_2="editorial/backup",
        openrouter_models=["editorial/primary", "editorial/backup"],
        openrouter_processing_model=processing_model,
        tokenharbor_api_key="",
        tokenharbor_base_url="https://tokenharbor.ai/v1",
        tokenharbor_model="",
        tokenharbor_processing_model="",
    )


def test_processing_override_is_the_model_sent_even_with_editorial_runtime_cascade() -> None:
    editorial_provider = RecordingProvider()
    processing_transport = RecordingProvider()
    runtime = SimpleNamespace(provider_cascade=editorial_provider)
    config = _config(processing_model="processing/dedicated")
    ProviderCascade.reset_global_state()

    with patch("src.ai_providers.OpenAIProvider", return_value=processing_transport):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))
        response = asyncio.run(
            provider.chat_completion(
                messages=[{"role": "user", "content": "test"}],
                model=config.settings.ai_model,
            )
        )

    assert response == "response from processing/dedicated"
    assert processing_transport.models == ["processing/dedicated"]
    assert editorial_provider.models == []


def test_openrouter_without_processing_override_keeps_configured_fallback_slots() -> None:
    editorial_provider = RecordingProvider()
    primary = RecordingProvider(fail=True)
    fallback = RecordingProvider()
    runtime = SimpleNamespace(provider_cascade=editorial_provider)
    config = _config()
    ProviderCascade.reset_global_state()

    with patch("src.ai_providers.OpenAIProvider", side_effect=[primary, fallback]):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))
        response = asyncio.run(
            provider.chat_completion(
                messages=[{"role": "user", "content": "test"}],
                model=config.settings.ai_model,
            )
        )

    assert response == "response from editorial/backup"
    assert primary.models == ["editorial/primary"]
    assert fallback.models == ["editorial/backup"]
    assert editorial_provider.models == []


def test_non_openrouter_processing_keeps_an_injected_provider() -> None:
    injected_provider = RecordingProvider()
    runtime = SimpleNamespace(provider_cascade=injected_provider)
    config = _config("google", processing_model="processing/dedicated")

    provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))

    assert provider is injected_provider


def test_openrouter_single_model_uses_configured_model_when_request_model_is_raw() -> None:
    transport = RecordingProvider()
    runtime = SimpleNamespace()
    config = _config()
    config.settings.ai_model = "configured/only,configured/second"
    config.openrouter_model = "configured/only"
    config.openrouter_model_2 = ""
    config.openrouter_models = ["configured/only"]
    ProviderCascade.reset_global_state()

    with patch("src.ai_providers.OpenAIProvider", return_value=transport):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))
        response = asyncio.run(
            provider.chat_completion(
                messages=[{"role": "user", "content": "test"}],
                model=config.settings.ai_model,
            )
        )

    assert response == "response from configured/only"
    assert transport.models == ["configured/only"]


def test_explicit_processing_provider_injection_has_its_own_scope() -> None:
    editorial_provider = RecordingProvider()
    processing_provider = RecordingProvider()
    runtime = SimpleNamespace(
        provider_cascade=editorial_provider,
        processing_provider_cascade=processing_provider,
    )
    config = _config()

    provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))

    assert provider is processing_provider


def test_non_openrouter_without_injection_builds_the_configured_provider() -> None:
    runtime = SimpleNamespace()
    config = _config("google")
    constructed_provider = RecordingProvider()
    logger = logging.getLogger("test")

    with patch(
        "src.processing.providers.create_provider", return_value=constructed_provider
    ) as create:
        provider = resolve_processing_provider(runtime, config, logger)

    assert provider is constructed_provider
    create.assert_called_once_with(
        "google",
        logger,
        openai_api_key="openai-key",
        anthropic_api_key="anthropic-key",
        google_api_key="google-key",
        openrouter_api_key="router-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        openrouter_model="editorial/primary",
        openrouter_model_2="editorial/backup",
        openrouter_models=["editorial/primary", "editorial/backup"],
        api_timeout=300,
    )


def test_event_authority_from_runtime_uses_the_shared_processing_resolver() -> None:
    processing_provider = RecordingProvider()
    runtime = SimpleNamespace(uow=object())
    config = _config("google")
    config.settings.event_pipeline = SimpleNamespace(
        triage_max_output_tokens=100,
        triage_reasoning_effort="low",
        conversation_timeline_enabled=False,
        envelope_retries=2,
        envelope_retry_min_seconds=45,
        degenerate_max_attempts=6,
    )
    cluster_repository = object()

    with (
        patch(
            "src.processing.event_authority.resolve_processing_provider",
            return_value=processing_provider,
        ) as resolver,
        patch(
            "src.processing.event_authority.EventClusterRepository",
            return_value=cluster_repository,
        ),
        patch("src.processing.event_authority.EventAuthorityRepository"),
        patch("src.processing.event_authority.EventProcessingRetryRepository"),
        patch("src.processing.event_authority.EventProcessingClaimRepository"),
    ):
        service = EventAuthorityService.from_runtime(runtime, config)

    resolver.assert_called_once_with(
        runtime, config, logging.getLogger("src.processing.event_authority")
    )
    assert service.triage_service.ai is processing_provider


def test_processing_provider_uses_the_configured_gateway_base_url() -> None:
    # A gateway other than OpenRouter keeps its own base URL: without it the
    # processing stages would send its key to openrouter.ai and fail auth.
    runtime = SimpleNamespace()
    config = _config(processing_model="processing/dedicated")
    config.openrouter_base_url = "https://tokenharbor.ai/v1"
    constructed_provider = RecordingProvider()
    logger = logging.getLogger("test")

    with patch(
        "src.processing.providers.create_provider", return_value=constructed_provider
    ) as create:
        resolve_processing_provider(runtime, config, logger)

    assert create.call_args.kwargs["openrouter_base_url"] == "https://tokenharbor.ai/v1"


def test_processing_provider_without_a_configured_base_url_keeps_the_client_default() -> None:
    runtime = SimpleNamespace()
    config = _config()
    del config.openrouter_base_url
    constructed_provider = RecordingProvider()

    with patch(
        "src.processing.providers.create_provider", return_value=constructed_provider
    ) as create:
        resolve_processing_provider(runtime, config, logging.getLogger("test"))

    assert create.call_args.kwargs["openrouter_base_url"] == ""


def test_tokenharbor_takes_the_background_while_the_writer_stays_on_openrouter() -> None:
    # The writer keeps its paid OpenRouter cascade; only the background moves.
    runtime = SimpleNamespace()
    config = _config("openrouter", processing_model="processing/dedicated")
    config.tokenharbor_api_key = "thk-key"
    config.tokenharbor_processing_model = "deepseek-v4.1-flash:free"
    writer_fallback = RecordingProvider()
    background = RecordingProvider()
    ProviderCascade.reset_global_state()

    with (
        patch("src.processing.providers.OpenAIProvider", return_value=background) as harbor,
        patch(
            "src.processing.providers.create_provider", return_value=writer_fallback
        ) as editorial,
    ):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))
        response = asyncio.run(
            provider.chat_completion(
                messages=[{"role": "user", "content": "test"}],
                model=config.settings.ai_model,
            )
        )

    assert response == "response from deepseek-v4.1-flash:free"
    assert [slot[0] for slot in provider.providers] == [
        "tokenharbor-processing",
        "openrouter-processing-fallback",
    ]
    assert [slot[2] for slot in provider.providers] == [
        "deepseek-v4.1-flash:free",
        "processing/dedicated",
    ]
    assert harbor.call_args.kwargs["api_key"] == "thk-key"
    assert harbor.call_args.kwargs["base_url"] == "https://tokenharbor.ai/v1"
    assert background.models == ["deepseek-v4.1-flash:free"]
    assert writer_fallback.models == []
    # The writer's own request model is untouched: the background override takes
    # the slot model, so the editorial cascade is never asked for a completion.
    assert config.settings.ai_model == "editorial/request-model"
    assert editorial.call_args.kwargs["openrouter_model"] == "processing/dedicated"


def test_tokenharbor_background_without_its_key_keeps_the_openrouter_lane() -> None:
    runtime = SimpleNamespace()
    config = _config("openrouter", processing_model="processing/dedicated")
    config.tokenharbor_processing_model = "deepseek-v4.1-flash:free"
    transport = RecordingProvider()
    ProviderCascade.reset_global_state()

    with patch("src.ai_providers.OpenAIProvider", return_value=transport):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))
        response = asyncio.run(
            provider.chat_completion(
                messages=[{"role": "user", "content": "test"}],
                model=config.settings.ai_model,
            )
        )

    assert response == "response from processing/dedicated"
    assert [slot[0] for slot in provider.providers] == ["openrouter-processing"]


def test_tokenharbor_as_the_whole_provider_does_not_repeat_the_background_slot() -> None:
    runtime = SimpleNamespace()
    config = _config("tokenharbor", processing_model="deepseek-v4.1-flash:free")
    config.tokenharbor_api_key = "thk-key"
    config.tokenharbor_processing_model = "deepseek-v4.1-flash:free"
    transport = RecordingProvider()
    ProviderCascade.reset_global_state()

    with patch("src.ai_providers.OpenAIProvider", return_value=transport):
        provider = resolve_processing_provider(runtime, config, logging.getLogger("test"))

    assert [slot[0] for slot in provider.providers] == ["openrouter-processing"]
