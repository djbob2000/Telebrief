# ruff: noqa: S101
"""Diagnostics explaining why the sentence backstop left a blocking finding unresolved."""

from __future__ import annotations

from src.publication.article_editor import _backstop_skip_reasons, _trim_unsupported_sentences
from src.publication.article_models import (
    ArticleClaimAtom,
    ArticleParagraph,
    ArticleSection,
    StructuredArticleDraft,
)
from src.publication.article_validator import ArticleValidationIssue, ArticleValidationResult

UNIQUE_PROSE_MARKER = "Секретный абзац с фактом, которого не должно быть в логах."


def _draft(*paragraphs: str) -> StructuredArticleDraft:
    return StructuredArticleDraft(
        title="Заголовок",
        title_support_ids=("s1",),
        lead="Лид.",
        lead_support_ids=("s1",),
        sections=(
            ArticleSection(
                heading="Раздел",
                heading_support_ids=("s1",),
                paragraphs=tuple(
                    ArticleParagraph(
                        text=text,
                        cited_support_ids=("s1",),
                        claims=(ArticleClaimAtom(text=text, cited_support_ids=("s1",)),),
                    )
                    for text in paragraphs
                ),
            ),
        ),
    )


def _result(*issues: ArticleValidationIssue) -> ArticleValidationResult:
    return ArticleValidationResult(is_valid=False, word_count=0, section_count=1, issues=issues)


def _issue(
    code: str,
    unit_id: str,
    claim_text: str | None = None,
) -> ArticleValidationIssue:
    return ArticleValidationIssue(
        code=code,
        unit_id=unit_id,
        message="finding",
        claim_text=claim_text,
    )


def test_resolved_finding_is_not_reported_when_trimmed_units_are_given():
    draft = _draft("Свет дали утром. Вода в районе не работает.", "Газ есть везде.")
    result = _result(_issue("UNSUPPORTED_CRITICAL_TERM", "P001", "Вода в районе не работает."))
    outcome = _trim_unsupported_sentences(draft, result)
    assert outcome is not None
    _, trimmed = outcome
    assert _backstop_skip_reasons(draft, result, trimmed) == []


def test_single_sentence_paragraph_is_reported_as_would_empty():
    draft = _draft("Вода в районе не работает.")
    result = _result(_issue("UNSUPPORTED_CRITICAL_TERM", "P001", "Вода в районе не работает."))
    assert _trim_unsupported_sentences(draft, result) is None
    assert _backstop_skip_reasons(draft, result) == [
        "UNSUPPORTED_CRITICAL_TERM:P001=paragraph_would_empty"
    ]


def test_probe_without_sentence_match_is_reported():
    draft = _draft("Свет дали утром. Газ есть везде.")
    result = _result(_issue("UNSUPPORTED_CONCRETE_CLAIM", "P001", "Автобусы ходят по расписанию."))
    assert _trim_unsupported_sentences(draft, result) is None
    assert _backstop_skip_reasons(draft, result) == [
        "UNSUPPORTED_CONCRETE_CLAIM:P001=probe_no_sentence_match"
    ]


def test_finding_without_probe_is_reported_as_missing():
    draft = _draft("Свет дали утром. Газ есть везде.")
    result = _result(_issue("MISSING_CLAIM_SUPPORT", "P001"))
    assert _backstop_skip_reasons(draft, result) == ["MISSING_CLAIM_SUPPORT:P001=probe_missing"]


def test_non_trimmable_code_and_lead_unit_are_reported():
    draft = _draft("Свет дали утром. Газ есть везде.")
    result = _result(
        _issue("UNSUPPORTED_DIRECT_QUOTE_FORMAT", "P001", "Свет дали утром."),
        _issue("UNSUPPORTED_CRITICAL_TERM", "LEAD", "Лид."),
    )
    assert _backstop_skip_reasons(draft, result) == [
        "UNSUPPORTED_CRITICAL_TERM:LEAD=unit_not_paragraph",
        "UNSUPPORTED_DIRECT_QUOTE_FORMAT:P001=code_not_trimmable",
    ]


def test_non_blocking_findings_are_ignored():
    draft = _draft("Свет дали утром. Газ есть везде.")
    soft = ArticleValidationIssue(
        code="UNSUPPORTED_CRITICAL_TERM",
        unit_id="P001",
        message="finding",
        blocking=False,
    )
    assert _backstop_skip_reasons(draft, _result(soft)) == []


def test_diagnostics_never_carry_candidate_prose():
    draft = _draft(UNIQUE_PROSE_MARKER)
    result = _result(_issue("UNSUPPORTED_CRITICAL_TERM", "P001", UNIQUE_PROSE_MARKER))
    reasons = _backstop_skip_reasons(draft, result)
    assert reasons
    assert all(UNIQUE_PROSE_MARKER not in reason for reason in reasons)


def _critical_issue(
    unit_id: str, claim_text: str, concepts: tuple[str, ...]
) -> ArticleValidationIssue:
    return ArticleValidationIssue(
        code="UNSUPPORTED_CRITICAL_TERM",
        unit_id=unit_id,
        message="finding",
        claim_text=claim_text,
        critical_concepts=concepts,
    )


def test_unmatched_probe_falls_back_to_the_named_critical_concept():
    # The claim probe shares no stems with the prose, so the concept locates the sentence.
    draft = _draft("Свет дали утром. Вода в районе не работает.", "Газ есть везде.")
    result = _result(
        _critical_issue("P001", "Водоснабжение восстановили полностью.", ("concept:water",))
    )
    outcome = _trim_unsupported_sentences(draft, result)
    assert outcome is not None
    trimmed_draft, trimmed = outcome
    assert trimmed == {"P001": 1}
    assert trimmed_draft.sections[0].paragraphs[0].text == "Свет дали утром."
    assert _backstop_skip_reasons(draft, result, trimmed) == []


def test_concept_fallback_never_empties_a_single_sentence_paragraph():
    draft = _draft("Вода в районе не работает.")
    result = _result(
        _critical_issue("P001", "Водоснабжение восстановили полностью.", ("concept:water",))
    )
    assert _trim_unsupported_sentences(draft, result) is None
    assert _backstop_skip_reasons(draft, result) == [
        "UNSUPPORTED_CRITICAL_TERM:P001=paragraph_would_empty"
    ]


def test_concept_absent_from_every_sentence_is_still_reported():
    draft = _draft("Свет дали утром. Газ есть везде.")
    result = _result(
        _critical_issue("P001", "Водоснабжение восстановили полностью.", ("concept:water",))
    )
    assert _trim_unsupported_sentences(draft, result) is None
    assert _backstop_skip_reasons(draft, result) == [
        "UNSUPPORTED_CRITICAL_TERM:P001=probe_no_sentence_match"
    ]
