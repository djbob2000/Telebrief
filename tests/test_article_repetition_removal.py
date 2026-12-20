"""A paragraph that only repeats another may be removed, never one carrying unique facts."""

# ruff: noqa: S101
from unittest.mock import MagicMock

from src.publication.article_editor import ArticleEditor
from src.publication.article_models import (
    ArticleParagraph,
    ArticleSection,
    StructuredArticleDraft,
)


def _draft(second_ids: tuple[str, ...]) -> StructuredArticleDraft:
    return StructuredArticleDraft(
        title="Заголовок",
        title_support_ids=("s1",),
        lead="Лид.",
        lead_support_ids=("s1",),
        sections=(
            ArticleSection(
                heading="Свет",
                paragraphs=(
                    ArticleParagraph(
                        text="На Горе света нет десятые сутки.", cited_support_ids=("s1", "s2")
                    ),
                    ArticleParagraph(
                        text="Десятые сутки на Горе без света.", cited_support_ids=second_ids
                    ),
                ),
            ),
        ),
    )


def _apply(draft: StructuredArticleDraft, repetition: frozenset[str]):
    outcomes: dict[str, dict[str, str]] = {}
    editor = ArticleEditor(provider=MagicMock(), model="anthropic/claude-haiku-5.5")
    result = editor.apply_patches(
        draft, {"P002": "[DELETE]"}, patch_outcomes=outcomes, repetition_unit_ids=repetition
    )
    return result, outcomes["P002"]


def test_repeated_paragraph_is_removed_when_its_facts_stay() -> None:
    result, outcome = _apply(_draft(("s2",)), frozenset({"P002"}))
    assert outcome["status"] == "applied"
    assert [p.text for p in result.sections[0].paragraphs] == ["На Горе света нет десятые сутки."]


def test_paragraph_with_unique_support_is_kept() -> None:
    result, outcome = _apply(_draft(("s2", "s3")), frozenset({"P002"}))
    assert outcome["reason"] == "whole_paragraph_deletion_not_allowed"
    assert len(result.sections[0].paragraphs) == 2


def test_deletion_needs_a_repetition_finding() -> None:
    result, outcome = _apply(_draft(("s2",)), frozenset())
    assert outcome["reason"] == "whole_paragraph_deletion_not_allowed"
    assert len(result.sections[0].paragraphs) == 2


def _patch_with_context(monkeypatch, draft: StructuredArticleDraft, text: str):
    import src.publication.article_editor as editor_module

    monkeypatch.setattr(editor_module, "_reground_support_ids", lambda *a, **k: ("s1",))
    monkeypatch.setattr(editor_module, "_quotable_source_texts", lambda *a, **k: ())
    outcomes: dict[str, dict[str, str]] = {}
    editor = ArticleEditor(provider=MagicMock(), model="anthropic/claude-haiku-5.5")
    result = editor.apply_patches(
        draft, {"P001": text}, context=MagicMock(edition_slug="berdyansk"), patch_outcomes=outcomes
    )
    return result.sections[0].paragraphs[0], outcomes["P001"]


def test_sentence_kept_word_for_word_keeps_its_original_claim_atom(monkeypatch) -> None:
    # Run 482: an untouched framing sentence gained new citations and became a new blocker.
    from src.publication.article_models import ArticleClaimAtom

    framing = ArticleClaimAtom(text="Разброс по городу огромный.", cited_support_ids=())
    draft = StructuredArticleDraft(
        title="Заголовок",
        title_support_ids=("s1",),
        lead="Лид.",
        lead_support_ids=("s1",),
        sections=(
            ArticleSection(
                heading="Свет",
                paragraphs=(
                    ArticleParagraph(
                        text="Разброс по городу огромный. На Косе света нет «давно».",
                        cited_support_ids=("s1",),
                        claims=(
                            framing,
                            ArticleClaimAtom(
                                text="На Косе света нет «давно».", cited_support_ids=("s1",)
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    paragraph, outcome = _patch_with_context(
        monkeypatch, draft, "Разброс по городу огромный. На Косе света нет давно."
    )
    assert outcome["status"] == "applied"
    assert paragraph.claims[0] == framing
    assert paragraph.claims[1] == ArticleClaimAtom(
        text="На Косе света нет давно.", cited_support_ids=("s1",)
    )


def test_editor_patch_gets_the_closed_chat_kitchen_rewrite(monkeypatch) -> None:
    # Run 482: the editor wrote «перекличка», a new CHAT_KITCHEN_LEAK blocker.
    paragraph, outcome = _patch_with_context(
        monkeypatch,
        _draft(("s2",)),
        "Кто-то заметил, что перекличка похорошела после отключения связи.",
    )
    assert outcome["status"] == "applied"
    assert "перекличк" not in paragraph.text
    assert "сводка жителей похорошела" in paragraph.text
