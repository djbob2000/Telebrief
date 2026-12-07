# ruff: noqa: S101
"""Digest writer material names the profile district of a place, and only that."""

from __future__ import annotations

from src.publication.digest_place_areas import (
    _resolver_for_slug,
    non_place_fields,
    non_places_presented_as_places,
    place_area_hints,
)


def test_russian_street_name_gets_its_profile_district():
    hints = place_area_hints("berdyansk", "вау свет дали по Маяковского")
    assert len(hints) == 1
    assert hints[0].startswith("Маяковського:")
    assert "Колонія-Макорти" in hints[0]


def test_street_is_hinted_again_when_the_text_repeats_it():
    hints = place_area_hints("berdyansk", "на Маяковского света нет")
    assert [hint.split(":")[0] for hint in hints] == ["Маяковського"]


def test_text_without_a_profile_place_has_no_hint():
    assert place_area_hints("berdyansk", "свет есть у всех") == ()


def test_unknown_or_unsafe_edition_slug_has_no_hint():
    assert place_area_hints("no-such-city", "по Маяковского") == ()
    assert place_area_hints("../berdyansk", "по Маяковского") == ()
    assert place_area_hints("", "по Маяковского") == ()


def test_rostovskaya_houses_resolve_to_akz():
    for text in (
        "Сегодня должны включить часть АКЗ, где ростовские дома",
        "Вчера на ростовской должен был быть свет",
        "У ростовских домов свет дали",
    ):
        assert "Ростовська: АКЗ" in place_area_hints("berdyansk", text), text


def test_rostov_region_is_not_the_akz_street():
    assert place_area_hints("berdyansk", "Через Мариуполь / Ростовскую обл. Воронеж") == ()
    assert place_area_hints("berdyansk", "Еду в Ростовскую область") == ()


def test_ygm_is_the_yuzhgidromash_area():
    resolver = _resolver_for_slug("berdyansk")
    assert resolver is not None
    for text in ("Кто знает когда на Югм будет свет?", "На Южгидромаше свет два дня"):
        names = [e.canonical_name for e in resolver.resolve(text).entities if e.kind == "area"]
        assert names == ["Южгидромаш"], text


def test_tekla_is_not_a_street():
    source = "Ну на ртс дали вчера по улице текла, а на правде будет скоро"
    assert non_place_fields("berdyansk", source)["not_place_names"][0].startswith("Текла:")
    prose = "По другому сообщению, на РТС вчера дали по улице Текла."
    assert non_places_presented_as_places("berdyansk", prose)
    assert non_places_presented_as_places("berdyansk", "Вода текла из крана всю ночь.") == ()
    assert non_places_presented_as_places("berdyansk", "На РТС вчера потекла вода.") == ()
