"""Run 501: a chat member read as a street, a bomber forecast, and a silent missing cover."""

# ruff: noqa: S101, RUF001
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src import image_generator
from src.domain.edition_geography import resolve_edition_geography
from src.domain.edition_terminology import load_street_names
from src.domain.event_payload import EventPayload, EvidenceItemPayload
from src.image_generator import NewsImageGenerator
from src.processing.air_monitoring import is_country_wide_air_monitoring
from src.processing.edition_scope import EditionScopeConfig, FragmentMessageContext
from src.processing.street_reading import (
    is_participant_surname,
    payload_reads_surname_as_street,
    surnames_read_as_streets,
)
from src.publication import generation

REMARK = "Я без претензий, уточняю) там вон плотникова прорывается, не буду занимать линию"
GEO = resolve_edition_geography("berdyansk", "Бердянск")
SCOPE = EditionScopeConfig(
    name=GEO.edition_name, focus_places=GEO.target_locations, direct_impact_only=False, notes=()
)


def _payload(text: str) -> EventPayload:
    return EventPayload(
        headline=text,
        evidence_items=(
            EvidenceItemPayload(
                kind="community_report",
                text=text,
                source_fragment_ids=(1,),
                publication_use="PUBLISH",
            ),
        ),
    )


def _connections(authors: list[str], opened: list[int]) -> Any:
    class Cursor:
        async def fetchall(self) -> list[tuple[str]]:
            return [(name,) for name in authors]

    class Conn:
        async def execute(self, _sql: str, _params: Any) -> Cursor:
            return Cursor()

    @asynccontextmanager
    async def get_conn() -> Any:
        opened.append(1)
        yield Conn()

    return get_conn


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "source", "authors", "expected"),
    [
        ("На улице Плотникова прорывается труба", REMARK, ["Елена Плотникова"], True),
        # Nobody has that surname: an unlisted street keeps its report.
        ("На улице Плотникова прорывается труба", REMARK, ["Елена"], False),
        # The source itself shows a place.
        ("На улице Плотникова нет света", "на Плотникова нет света", ["Елена Плотникова"], False),
        ("На улице Плотникова нет света", "Плотникова 12 без света", ["Елена Плотникова"], False),
        # A street the city profile knows, even without any marker.
        ("На улице Дюмина нет света", "Опять Дюмина без света", ["Анна Дюмина"], False),
    ],
)
async def test_chat_member_is_not_a_street(
    text: str, source: str, authors: list[str], expected: bool
) -> None:
    result = await payload_reads_surname_as_street(
        _connections(authors, []),
        _payload(text),
        own_texts=[source],
        source_ids={1},
        edition_slug="berdyansk",
    )
    assert result is expected


@pytest.mark.asyncio
async def test_ordinary_story_opens_no_connection() -> None:
    opened: list[int] = []
    assert not await payload_reads_surname_as_street(
        _connections(["Анна Дюмина"], opened),
        _payload("На улице Дюмина нет света"),
        own_texts=["Опять Дюмина без света"],
        source_ids={1},
        edition_slug="berdyansk",
    )
    assert opened == []


def test_surname_helpers() -> None:
    streets = load_street_names("berdyansk")
    assert surnames_read_as_streets(
        "на улице Плотникова", own_texts=[REMARK], known_streets=streets
    ) == ("Плотникова",)
    assert is_participant_surname("Плотникова", ["Елена Плотникова"])
    # A single-word nickname is not a surname.
    assert not is_participant_surname("Плотникова", ["Плотникова"])


HEAD = "зафиксированы взлёты минимум 5 бортов ТУ-160 с Украинки"


def _air(text: str, *earlier: str) -> bool:
    return is_country_wide_air_monitoring(
        [FragmentMessageContext(text=text, earlier_message_texts=earlier)],
        scope=SCOPE,
        geo_context=GEO,
    )


def test_bomber_forecast_is_not_city_news() -> None:
    assert _air("в районе пусковых рубежей они будут скорее всего ближе к 03:30 - 04:30 +/-", HEAD)
    # Only the headline of the same message says what this paragraph is about.
    assert _air("количество бортов как и время пусков/подлёта будет уточняться", HEAD)


@pytest.mark.parametrize(
    "text",
    [
        "Два сбили на подлёте",
        "Ракета упала возле порта",
        "Над городом летают шахеды",
        "Ту-95 взлетели, в Бердянске объявили тревогу",
        "Говорят, Ту-160 пустили ракеты, у нас слышны взрывы",
    ],
)
def test_local_air_reports_are_kept(text: str) -> None:
    assert not _air(text)


def test_one_local_report_keeps_a_mixed_story() -> None:
    assert not is_country_wide_air_monitoring(
        [FragmentMessageContext(text=HEAD), FragmentMessageContext(text="Громко бахнуло на Горе")],
        scope=SCOPE,
        geo_context=GEO,
    )


@pytest.mark.asyncio
async def test_refused_image_reports_the_provider_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    class Client:
        def __init__(self, **_kw: Any) -> None: ...
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None: ...
        async def post(self, url: str, **_kw: Any) -> httpx.Response:
            body = {"error": {"message": "Insufficient credits. Add more", "code": 402}}
            return httpx.Response(402, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(image_generator.httpx, "AsyncClient", Client)
    monkeypatch.delenv("GEMINI_IMAGE_MODEL", raising=False)
    config: Any = SimpleNamespace(
        openrouter_api_key="test-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        openrouter_model="",
        openrouter_image_model="meta/muse-image",
        google_api_keys=[],
        settings=SimpleNamespace(ai_model="m"),
    )
    generator = NewsImageGenerator(config, logging.getLogger("test"))
    assert await generator.generate_image("a street", output_dir=tmp_path) is None
    assert generator.last_image_error == "OpenRouter: HTTP 402, Insufficient credits. Add more"

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        generation, "notify_admins", lambda text, *, dedupe_key: sent.append((text, dedupe_key))
    )
    generation._alert_missing_cover(501, "Бердянск в среду", generator.last_image_error)
    [(text, key)] = sent
    assert key == "article-cover:501"
    assert "Статья выходит без картинки" in text and "HTTP 402" in text
    assert "openrouter.ai/settings/credits" in text
