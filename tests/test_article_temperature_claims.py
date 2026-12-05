# ruff: noqa: S101
"""A temperature in prose needs a source that names that temperature, not a bare number."""

from __future__ import annotations

from src.publication.article_claims import find_unsupported_claims

# Real case: the writer turned «26» from a joke caption into «−26 градусов».
JOKE_CAPTION = "2006 год Бердянск - 26 прогреваю Урал ☺️"


def test_minus_degrees_invented_from_bare_number_is_blocked() -> None:
    claims = find_unsupported_claims("На этом фоне — мороз около −26 градусов.", [JOKE_CAPTION])
    assert [c.raw for c in claims] == ["−26 градусов"]


def test_minus_word_form_invented_from_bare_number_is_blocked() -> None:
    claims = find_unsupported_claims("Вечером было минус 26 градусов.", [JOKE_CAPTION])
    assert [c.raw for c in claims] == ["минус 26 градусов"]


def test_temperature_named_in_source_is_supported() -> None:
    support = ["Вечером 4 декабря житель сообщил о морозе −26 градусов."]
    assert find_unsupported_claims("Мороз около −26 градусов.", support) == ()


def test_temperature_with_degree_sign_is_supported() -> None:
    assert find_unsupported_claims("Было −26°C.", ["На улице −26°C"]) == ()


def test_temperature_in_another_draft_support_is_supported() -> None:
    assert (
        find_unsupported_claims(
            "Мороз около −26 градусов.",
            [JOKE_CAPTION],
            all_known_draft_supports=["Температура на улице −26 градусов."],
        )
        == ()
    )


def test_plain_number_with_hyphen_still_uses_number_rule() -> None:
    # "Бердянск - 26" is not a temperature, so the ordinary number rule applies.
    assert find_unsupported_claims("Прогреваю Урал в 26 лет.", [JOKE_CAPTION]) == ()
