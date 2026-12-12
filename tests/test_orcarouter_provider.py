# ruff: noqa: S101
"""OrcaRouter: an OpenRouter-compatible gateway behind its own credentials.

The gateway keeps its key, base URL and model names, and the loader hands them to
the OpenRouter fields so one client serves both routers.
"""

from __future__ import annotations

import pytest

import src.ai_providers as ai_providers
from src.config.loader import load_config
from src.config.parsers.publication import _resolve_ai_settings

ORCA_BASE = "https://api.orcarouter.ai/v1"
ORCA_MODEL = "deepseek/deepseek-v4.1-flash-free"


@pytest.fixture
def orca_env(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "orcarouter")
    monkeypatch.setenv("ORCAROUTER_API_KEY", "sk-orca-test")
    monkeypatch.setenv("ORCAROUTER_BASE_URL", ORCA_BASE)
    monkeypatch.setenv("ORCAROUTER_MODEL", ORCA_MODEL)


def test_orcarouter_is_a_supported_provider(monkeypatch):
    # The default model is the point here, so a developer's .env must not leak in.
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("ORCAROUTER_MODEL", raising=False)
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    with pytest.raises(ValueError):
        _resolve_ai_settings({"ai_provider": "orcarouter-typo"})
    provider, model = _resolve_ai_settings({"ai_provider": "orcarouter"})
    assert provider == "orcarouter"
    assert model == ORCA_MODEL


def test_orcarouter_model_comes_from_its_own_variable(monkeypatch):
    monkeypatch.setenv("ORCAROUTER_MODEL", "deepseek/deepseek-v4.1-flash")
    provider, model = _resolve_ai_settings({"ai_provider": "orcarouter"})
    assert provider == "orcarouter"
    assert model == "deepseek/deepseek-v4.1-flash"


def test_orcarouter_credentials_take_the_openrouter_fields(orca_env):
    config = load_config("config.yaml")

    assert config.settings.ai_provider == "orcarouter"
    assert config.settings.ai_model == ORCA_MODEL
    assert config.openrouter_api_key == "sk-orca-test"
    assert config.openrouter_base_url == ORCA_BASE
    assert config.openrouter_models == [ORCA_MODEL]
    assert config.openrouter_processing_model == ORCA_MODEL


def test_orcarouter_needs_its_own_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "orcarouter")
    monkeypatch.setenv("ORCAROUTER_API_KEY", "")
    monkeypatch.setenv("ORCAROUTER_MODEL", ORCA_MODEL)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    with pytest.raises(ValueError, match="ORCAROUTER_API_KEY"):
        load_config("config.yaml")


def test_provider_factory_uses_the_orcarouter_gateway():
    provider = ai_providers.create_provider(
        "orcarouter",
        logger=__import__("logging").getLogger("test"),
        openrouter_api_key="sk-orca-test",
        openrouter_base_url=ORCA_BASE,
        openrouter_model=ORCA_MODEL,
    )
    slots = getattr(provider, "providers", None)
    if slots is None:
        slots = [("orcarouter", provider, ORCA_MODEL)]
    assert [slot[2] for slot in slots] == [ORCA_MODEL]
    assert all(ORCA_BASE in str(slot[1].client.base_url) for slot in slots)


def test_openrouter_protocol_applies_to_the_orcarouter_base_url():
    provider = ai_providers.OpenAIProvider(
        api_key="sk-orca-test",
        logger=__import__("logging").getLogger("test"),
        base_url=ORCA_BASE,
    )
    assert "orcarouter" in provider.base_url
    assert "openrouter" not in provider.base_url
