# ruff: noqa: S101
"""TokenHarbor: an OpenRouter-compatible gateway behind its own credentials.

The gateway keeps its key, base URL and model names, and the loader hands them to
the OpenRouter fields so one client serves both routers.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

import src.ai_providers as ai_providers
from src.ai_providers import ProviderCascade
from src.config.loader import load_config
from src.config.parsers.publication import _resolve_ai_settings
from src.processing.providers import resolve_processing_provider

TH_BASE = "https://tokenharbor.ai/v1"
TH_MODEL = "deepseek-v4.1-flash:free"


@pytest.fixture
def tokenharbor_env(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "tokenharbor")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "thk_test")
    monkeypatch.setenv("TOKENHARBOR_BASE_URL", TH_BASE)
    monkeypatch.setenv("TOKENHARBOR_MODEL", TH_MODEL)


def test_tokenharbor_is_a_supported_provider(monkeypatch):
    # The default model is the point here, so a developer's .env must not leak in.
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("TOKENHARBOR_MODEL", raising=False)
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    with pytest.raises(ValueError):
        _resolve_ai_settings({"ai_provider": "tokenharbor-typo"})
    provider, model = _resolve_ai_settings({"ai_provider": "tokenharbor"})
    assert provider == "tokenharbor"
    assert model == TH_MODEL


def test_tokenharbor_model_comes_from_its_own_variable(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "tokenharbor")
    monkeypatch.setenv("TOKENHARBOR_MODEL", "deepseek-v4-flash:free")
    provider, model = _resolve_ai_settings({"ai_provider": "tokenharbor"})
    assert provider == "tokenharbor"
    assert model == "deepseek-v4-flash:free"


def test_tokenharbor_credentials_take_the_openrouter_fields(tokenharbor_env):
    config = load_config("config.yaml")

    assert config.settings.ai_provider == "tokenharbor"
    assert config.settings.ai_model == TH_MODEL
    assert config.openrouter_api_key == "thk_test"
    assert config.openrouter_base_url == TH_BASE
    assert config.openrouter_models == [TH_MODEL]
    assert config.openrouter_processing_model == TH_MODEL


def test_tokenharbor_processing_model_is_separate(tokenharbor_env, monkeypatch):
    monkeypatch.setenv("TOKENHARBOR_PROCESSING_MODEL", "mimo-v2.6-flash:free")
    config = load_config("config.yaml")

    assert config.openrouter_model == TH_MODEL
    assert config.openrouter_processing_model == "mimo-v2.6-flash:free"


def test_tokenharbor_needs_its_own_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "tokenharbor")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "")
    monkeypatch.setenv("TOKENHARBOR_MODEL", TH_MODEL)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    with pytest.raises(ValueError, match="TOKENHARBOR_API_KEY"):
        load_config("config.yaml")


def test_provider_factory_uses_the_tokenharbor_gateway():
    provider = ai_providers.create_provider(
        "tokenharbor",
        logger=__import__("logging").getLogger("test"),
        openrouter_api_key="thk_test",
        openrouter_base_url=TH_BASE,
        openrouter_model=TH_MODEL,
    )
    slots = getattr(provider, "providers", None)
    if slots is None:
        slots = [("tokenharbor", provider, TH_MODEL)]
    assert [slot[2] for slot in slots] == [TH_MODEL]
    assert all(TH_BASE in str(slot[1].client.base_url) for slot in slots)


def test_tokenharbor_processing_keeps_the_writer_on_openrouter(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-paid")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "thk_test")
    monkeypatch.setenv("TOKENHARBOR_PROCESSING_MODEL", TH_MODEL)
    config = load_config("config.yaml")

    assert config.settings.ai_provider == "openrouter"
    assert config.settings.ai_model == "openai/gpt-6-luna"
    assert config.openrouter_model == "openai/gpt-6-luna"
    assert config.openrouter_base_url == "https://openrouter.ai/api/v1"
    assert config.tokenharbor_processing_model == TH_MODEL


def test_tokenharbor_processing_becomes_the_background_slot_alone(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-paid")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("OPENROUTER_PROCESSING_MODEL", "openrouter/free")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "thk_test")
    monkeypatch.setenv("TOKENHARBOR_PROCESSING_MODEL", TH_MODEL)
    config = load_config("config.yaml")
    ProviderCascade.reset_global_state()

    provider = resolve_processing_provider(SimpleNamespace(), config, logging.getLogger("test"))

    assert [slot[0] for slot in provider.providers] == [
        "tokenharbor-processing",
        "openrouter-processing-fallback",
    ]
    assert [slot[2] for slot in provider.providers] == [TH_MODEL, "openrouter/free"]
    assert config.settings.ai_model == "openai/gpt-6-luna"


def test_tokenharbor_stays_first_on_every_background_call(monkeypatch):
    """The OpenRouter lane is a fallback, not a round-robin peer of TokenHarbor."""
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-paid")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("OPENROUTER_PROCESSING_MODEL", "openrouter/free")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "thk_test")
    monkeypatch.setenv("TOKENHARBOR_PROCESSING_MODEL", TH_MODEL)
    config = load_config("config.yaml")
    ProviderCascade.reset_global_state()

    provider = resolve_processing_provider(SimpleNamespace(), config, logging.getLogger("test"))
    orders = [[slot[0] for slot in provider._ordered_available_slots()[0]] for _ in range(4)]

    assert orders == [["tokenharbor-processing", "openrouter-processing-fallback"]] * 4


def test_key_and_gateway_model_alone_do_not_start_the_background_slot(monkeypatch):
    """An empty TOKENHARBOR_PROCESSING_MODEL means no TokenHarbor slot.

    The gateway model variable must not be reused as the background model, so a
    leftover key and model cannot switch the free gateway back on.
    """
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-paid")
    monkeypatch.setenv("OPENROUTER_MODEL", "openai/gpt-6-luna")
    monkeypatch.setenv("OPENROUTER_PROCESSING_MODEL", "openrouter/free")
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "thk_test")
    monkeypatch.setenv("TOKENHARBOR_MODEL", TH_MODEL)
    monkeypatch.delenv("TOKENHARBOR_PROCESSING_MODEL", raising=False)
    config = load_config("config.yaml")
    ProviderCascade.reset_global_state()

    provider = resolve_processing_provider(SimpleNamespace(), config, logging.getLogger("test"))

    assert config.tokenharbor_processing_model == ""
    assert [slot[0] for slot in provider.providers] == ["openrouter-processing"]
    assert [slot[2] for slot in provider.providers] == ["openrouter/free"]
