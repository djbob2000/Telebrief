# ruff: noqa: S101
"""A street with several names gets one reader name.

Regression: the digest of 11 Dec 2026 printed «На улице Карла Маркса свет появился…
На улице Тверской (Центральной) в Бердянске свет дали», as if these were two
streets. Центральная, Карла Маркса and Тверская are one street; the city profile
declares it under ``street_name_unification``.
"""

from __future__ import annotations

import pytest

from src.domain.edition_terminology import (
    apply_street_name_unification,
    parse_street_name_unification,
    standardize_edition_terminology,
)
from src.publication.digest_narrative import (
    DigestEditorialItemDraft,
    DigestNarrativeBlockDraft,
    DigestNarrativeDraft,
    sanitize_digest_narrative_draft,
)


def _unify(text: str) -> str:
    return standardize_edition_terminology(text, "berdyansk")


def test_digest_item_of_11_december_names_one_street() -> None:
    text = (
        "На улице Карла Маркса свет появился, а позже житель сообщил, что он потух. "
        "На улице Тверской (Центральной) в Бердянске свет дали."
    )
    assert _unify(text) == (
        "На улице Центральной свет появился, а позже житель сообщил, что он потух. "
        "На улице Центральной в Бердянске свет дали."
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("улица Карла Маркса перекрыта", "улица Центральная перекрыта"),
        ("жители улицы Карла Маркса", "жители улицы Центральной"),
        ("перекрыли улицу Карла Маркса", "перекрыли улицу Центральную"),
        ("на Карла Маркса дали свет", "на Центральной дали свет"),
        ("по К.Маркса идут автобусы", "по Центральной идут автобусы"),
        ("на Тверскую не проехать", "на Центральную не проехать"),
        ("Тверская без света", "Центральная без света"),
    ],
)
def test_variant_takes_the_case_of_the_street_word_or_preposition(text: str, expected: str) -> None:
    assert _unify(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # Without «улица» or a preposition the case is unknown: keep the name.
        "Карла Маркса без света",
        # Other uses of the adjective are not this street.
        "в центральной части города, у Центральной площади, Центральный рынок",
        # A direct quote keeps the speaker's words.
        "Житель пишет: «на Карла Маркса опять темно»",
    ],
)
def test_text_that_is_not_a_safe_street_mention_is_unchanged(text: str) -> None:
    assert _unify(text) == text


def test_digest_sanitizer_unifies_the_street_in_headline_and_body() -> None:
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="infrastructure",
                items=(
                    DigestEditorialItemDraft(
                        headline="Свет на Карла Маркса",
                        body="На улице Тверской свет дали.",
                        covered_story_ids=("story:power",),
                        cited_support_ids=("support:resident-report",),
                    ),
                ),
            ),
        ),
    )

    item = sanitize_digest_narrative_draft(draft, edition_slug="berdyansk").blocks[0].items[0]

    assert item.headline == "Свет на Центральной"
    assert item.body == "На улице Центральной свет дали."


def test_malformed_profile_entries_are_ignored() -> None:
    streets = parse_street_name_unification(
        [
            "Центральн",
            {"stem": "центральн", "adjective_variants": ["Тверск"]},
            {"stem": "Центральн"},
            {"stem": "Центральн", "adjective_variants": ["тверск"]},
        ]
    )
    assert streets == ()
    assert apply_street_name_unification("на Тверской", streets) == "на Тверской"


def test_article_validator_restates_the_source_with_the_reader_name() -> None:
    """Prose «на Центральной» must be supported by a source «на Карла Маркса»."""
    import datetime as dt

    from src.publication.article_context import ArticleSupport
    from src.publication.article_validator import _official_area_source_texts

    support = ArticleSupport(
        support_id="s1",
        text="На Карла Маркса нет света.",
        source_text="На Карла Маркса нет света",
        support_kind="evidence",
        publication_use="PUBLISH",
        source_refs=("telegram:source:1:item:1:rev:1:frag:1",),
        fragment_ids=(1,),
        source_item_ids=(1,),
        observed_at=dt.datetime(2026, 12, 11, 12, 0, tzinfo=dt.timezone.utc),
        evidence_kind="community_report",
        source_roles=("community",),
        story_id="story:1",
    )
    assert _official_area_source_texts([support], "berdyansk") == ["На Центральной нет света"]
