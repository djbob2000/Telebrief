# ruff: noqa: S101
"""City reference photographs guide the look of generated covers."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src import image_generator
from src.image_generator import (
    IMAGE_TEXT_LANGUAGE_RULE,
    STYLE_REFERENCE_PREAMBLE,
    CityReferencePhoto,
    NewsImageGenerator,
    load_city_reference_photos,
    reference_category_for_scene,
    select_city_reference_photos,
)

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


@pytest.mark.parametrize(
    ("scene", "category"),
    [
        (
            "A portable generator beside a nine-storey concrete-panel apartment block.",
            "panel_blocks",
        ),
        ("A gas stove in an ordinary kitchen, a phone in hand.", None),
        ("A single-storey private house behind a painted fence.", "private_sector"),
        ("A five-storey brick apartment building with shops below.", "lowrise_blocks"),
        ("A sandy beach with gentle waves.", "seafront"),
        ("Grass dunes on the spit with the sea beyond.", "kosa"),
        ("Rooftops seen from the hillside above the port.", "hill_view"),
        ("A shaded alley in the city park; cars are parked beyond.", "park"),
        ("Road barriers and a detour sign on a city street.", "central_street"),
    ],
)
def test_scene_maps_to_reference_category(scene: str, category: str | None) -> None:
    assert reference_category_for_scene(scene) == category


def test_selection_is_stable_and_stays_in_category(tmp_path: Path) -> None:
    photos = [CityReferencePhoto(tmp_path / f"p{i}.jpg", "panel_blocks") for i in range(5)]
    photos.append(CityReferencePhoto(tmp_path / "beach.jpg", "seafront"))
    scene = "A courtyard of a nine-storey panel block."

    picked = select_city_reference_photos(scene, photos)

    assert len(picked) == 2
    assert {photo.category for photo in picked} == {"panel_blocks"}
    assert picked == select_city_reference_photos(scene, photos)
    assert select_city_reference_photos("An apartment kitchen interior.", photos) == []
    assert select_city_reference_photos("A park alley.", photos) == []


def test_one_fallback_prompt_gets_different_photos_for_different_titles(tmp_path: Path) -> None:
    photos = [CityReferencePhoto(tmp_path / f"s{i}.jpg", "central_street") for i in range(8)]
    scene = "A sidewalk beside an ordinary building facade."
    titles = [f"Бердянск: выпуск {day} декабря" for day in range(1, 11)]

    picks = {
        tuple(p.path.name for p in select_city_reference_photos(scene, photos, variation=title))
        for title in titles
    }

    assert len(picks) > 1
    assert select_city_reference_photos(
        scene, photos, variation=titles[0]
    ) == select_city_reference_photos(scene, photos, variation=titles[0])


def test_berdyansk_library_manifest_is_complete() -> None:
    photos = load_city_reference_photos("berdyansk")

    assert len(photos) >= 40
    assert all(photo.path.is_file() for photo in photos)
    categories = {photo.category for photo in photos}
    known = {category for category, _ in image_generator._REFERENCE_CATEGORY_PATTERNS}
    assert categories <= known | {"central_street"}
    assert load_city_reference_photos("../berdyansk") == ()
    assert load_city_reference_photos("no-such-edition") == ()


class FakeClient:
    calls: list[tuple[str, dict[str, Any]]] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def post(self, url: str, json: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        self.calls.append((url, json))
        body = {
            "choices": [
                {
                    "message": {
                        "images": [
                            {
                                "image_url": {
                                    "url": "data:image/jpeg;base64,"
                                    + base64.b64encode(JPEG).decode()
                                }
                            }
                        ]
                    }
                }
            ]
        }
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))


def _generator() -> NewsImageGenerator:
    config = SimpleNamespace(
        openrouter_api_key="test-key",
        openrouter_base_url="https://openrouter.ai/api/v1",
        openrouter_model="",
        openrouter_image_model="google/gemini-3.1-flash-lite-image",
        google_api_keys=[],
        settings=SimpleNamespace(ai_model="m"),
    )
    return NewsImageGenerator(config, logging.getLogger("test"))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_style_references_go_before_the_scene(monkeypatch, tmp_path) -> None:
    FakeClient.calls = []
    monkeypatch.setattr(image_generator.httpx, "AsyncClient", FakeClient)

    await _generator().generate_image(
        "a street", output_dir=tmp_path, style_reference_images=[b"a", b"b"]
    )

    content = FakeClient.calls[0][1]["messages"][0]["content"]
    assert [part["type"] for part in content] == ["image_url", "image_url", "text"]
    assert content[2]["text"] == f"{STYLE_REFERENCE_PREAMBLE} a street {IMAGE_TEXT_LANGUAGE_RULE}"


@pytest.mark.asyncio
async def test_edit_mode_ignores_style_references(monkeypatch, tmp_path) -> None:
    FakeClient.calls = []
    monkeypatch.setattr(image_generator.httpx, "AsyncClient", FakeClient)

    await _generator().generate_image(
        "clean the photo",
        output_dir=tmp_path,
        reference_image_bytes=b"photo",
        style_reference_images=[b"a", b"b"],
    )

    content = FakeClient.calls[0][1]["messages"][0]["content"]
    assert [part["type"] for part in content] == ["image_url", "text"]
    assert content[1]["text"] == "clean the photo"
