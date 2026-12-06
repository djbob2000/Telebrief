from __future__ import annotations

# ruff: noqa: S101
import pytest

from src.publication.digest_narrative import (
    DigestEditorialItemDraft,
    DigestNarrativeBlockDraft,
    DigestNarrativeDraft,
    _fix_duplicated_attribution,
    sanitize_digest_narrative_draft,
)


@pytest.mark.parametrize(
    "quote_marks",
    (("«", "»"), ('"', '"'), ("“", "”"), ("„", "“"), ("‘", "’"), ("'", "'")),
    ids=(
        "guillemets",
        "straight-double",
        "curly-double",
        "low-high-double",
        "curly-single",
        "straight-single",
    ),
)
def test_duplicate_cleanup_preserves_attributed_words_inside_quotes(
    quote_marks: tuple[str, str],
) -> None:
    opening, closing = quote_marks
    quoted_headline = f"{opening}По словам жителей, на Горе нет света{closing}"

    clean_headline, clean_body = _fix_duplicated_attribution(
        quoted_headline,
        "Жители сообщают, что на Горе нет света.",
    )

    assert clean_headline == quoted_headline
    assert clean_body == "На Горе нет света."
    assert "По словам жителей" in clean_headline
    assert "Жители сообщают" not in clean_body


@pytest.mark.parametrize(
    "quote_marks",
    (("«", "»"), ('"', '"'), ("“", "”"), ("„", "“"), ("‘", "’"), ("'", "'")),
    ids=(
        "guillemets",
        "straight-double",
        "curly-double",
        "low-high-double",
        "curly-single",
        "straight-single",
    ),
)
def test_full_narrative_sanitizer_preserves_attributed_quote_contents(
    quote_marks: tuple[str, str],
) -> None:
    opening, closing = quote_marks
    headline = f"{opening}По словам жителей, на Горе нет света{closing}"
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        headline=headline,
                        body="Жители сообщают, что на Горе нет света.",
                        covered_story_ids=("story:power",),
                        cited_support_ids=("support:resident-report",),
                    ),
                ),
            ),
        ),
    )

    sanitized = sanitize_digest_narrative_draft(draft)
    item = sanitized.blocks[0].items[0]

    assert item.headline == headline
    assert item.body == "На Горе нет света."
    assert "По словам жителей" in item.headline


def test_duplicate_cleanup_preserves_qualified_headline_source() -> None:
    headline = "В районе РТС, по словам жителя с улицы Шевченко, неделю нет света"

    clean_headline, clean_body = _fix_duplicated_attribution(
        headline,
        "Житель сообщает, что в районе РТС уже неделю нет света.",
    )

    assert clean_headline == headline
    assert clean_body == "В районе РТС уже неделю нет света."
    assert "по словам жителя с улицы Шевченко" in clean_headline
    assert "Житель сообщает" not in clean_body


def test_duplicate_cleanup_preserves_qualified_attribution_at_headline_start() -> None:
    headline = "По словам жителя с улицы Шевченко, в РТС нет света"

    clean_headline, clean_body = _fix_duplicated_attribution(
        headline,
        "Житель сообщает, что в РТС нет света.",
    )

    assert clean_headline == headline
    assert clean_body == "В РТС нет света."
    assert "По словам жителя с улицы Шевченко" in clean_headline


def test_duplicate_cleanup_preserves_quote_wrapped_qualified_attribution() -> None:
    headline = "«По словам жителя с улицы Шевченко, в РТС нет света»"

    clean_headline, clean_body = _fix_duplicated_attribution(
        headline,
        "Житель сообщает, что в РТС нет света.",
    )

    assert clean_headline == headline
    assert clean_body == "В РТС нет света."
    assert "По словам жителя с улицы Шевченко" in clean_headline


def test_duplicate_cleanup_preserves_qualified_body_attribution_prefix() -> None:
    headline = "«По словам жителя, в РТС нет света»"
    body = "По словам жителя с улицы Шевченко, в РТС уже неделю нет света."

    clean_headline, clean_body = _fix_duplicated_attribution(headline, body)

    assert clean_headline == headline
    assert clean_body == body
    assert "с улицы Шевченко" in clean_body


def test_duplicate_cleanup_preserves_unbounded_headline_attribution_with_place() -> None:
    headline = "По словам жителя Горы, на Горе нет света"

    clean_headline, clean_body = _fix_duplicated_attribution(
        headline,
        "Житель сообщает, что на Горе нет света.",
    )

    assert clean_headline == headline
    assert clean_body == "На Горе нет света."


def test_duplicate_cleanup_preserves_unbounded_body_attribution_with_place() -> None:
    headline = "«По словам жителя, на Горе нет света»"
    body = "По словам жителя Горы, на Горе нет света."

    clean_headline, clean_body = _fix_duplicated_attribution(headline, body)

    assert clean_headline == headline
    assert clean_body == body


def test_duplicate_cleanup_still_removes_simple_infix_attribution() -> None:
    clean_headline, clean_body = _fix_duplicated_attribution(
        "В районе РТС, по словам жителя, неделю нет света",
        "Житель сообщает, что электроснабжение в районе РТС отсутствует уже неделю.",
    )

    assert clean_headline == "В районе РТС неделю нет света"
    assert (
        clean_body == "Житель сообщает, что электроснабжение в районе РТС отсутствует уже неделю."
    )
    assert "по словам жителя" not in clean_headline
    assert "Житель сообщает" in clean_body


def test_chat_normalization_retains_exact_quote_and_repairs_surrounding_prose() -> None:
    from src.publication.digest_narrative import _fix_chat_leaks

    quote = "«В бердянском чате сообщили, что ранее также света не было»"
    text = f"{quote}. В сообщении в бердянском чате сообщили, что заполняют отопление."
    assert _fix_chat_leaks(text) == f"{quote}. Сообщается, что заполняют отопление."


@pytest.mark.parametrize(
    ("body", "expected"),
    (
        (
            "В местном чате со ссылкой на предыдущее сообщение сообщают, "
            "что на Северной свет появился в 10:35.",
            "В городе со ссылкой на предыдущее сообщение сообщают, "
            "что на Северной свет появился в 10:35.",
        ),
        (
            "В чате рассказали об отключении света на Северной.",
            "В городе рассказали об отключении света на Северной.",
        ),
        (
            "По сообщению в местном чате, свет появился на Северной в 10:35.",
            "Сообщается, что свет появился на Северной в 10:35.",
        ),
        (
            "В Бердянске, по сообщению в местном чате, заполняют систему отопления.",
            "В Бердянске, по местному сообщению, заполняют систему отопления.",
        ),
        (
            "По сообщению в бердянском чате, в городе заполняют систему отопления.",
            "Сообщается, что в городе заполняют систему отопления.",
        ),
    ),
    ids=(
        "preserve-preposition",
        "preserve-predicate",
        "complete-attribution-prefix",
        "infix-attribution",
        "named-city-chat",
    ),
)
def test_chat_cleanup_preserves_complete_reporting_sentence(body: str, expected: str) -> None:
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        body=body,
                        covered_story_ids=("story:power",),
                        cited_support_ids=("support:resident-report",),
                    ),
                ),
            ),
        ),
    )

    cleaned = sanitize_digest_narrative_draft(draft)
    item = cleaned.blocks[0].items[0]

    assert item.body == expected
    assert item.covered_story_ids == ("story:power",)
    assert item.cited_support_ids == ("support:resident-report",)
    assert sanitize_digest_narrative_draft(cleaned) == cleaned


def test_distinct_singular_sources_keep_separate_attribution_without_warning() -> None:
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    body = (
        "Один житель сообщает, что света нет со 2 августа. "
        "На Кирова, по сообщению жителя, электричества нет 64 дня. "
        "Жительница также говорит, что у её сына света нет неделями; место не указано."
    )
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(DigestEditorialItemDraft(body=body),),
            ),
        ),
    )
    audit = audit_digest_prose_quality(draft, {})
    assert "REPETITIVE_BODY_ATTRIBUTION" not in {warning.code for warning in audit.warnings}
    assert audit.is_publishable


def test_pronoun_restatement_counts_as_repeated_attribution() -> None:
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        body="Жители сообщают, что на улице А нет света. По их словам, отключение длится сутки."
                    ),
                ),
            ),
        ),
    )

    audit = audit_digest_prose_quality(draft, {})
    warning = next(w for w in audit.warnings if w.code == "REPETITIVE_BODY_ATTRIBUTION")

    assert "A pronoun repeats an attribution for the same source" in warning.message
    assert "1 redundant restatement" in warning.message
    assert audit.is_publishable


def test_same_attribution_wording_for_different_places_is_not_flagged() -> None:
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        body=(
                            "На Лисках, по сообщению жителя, света нет. "
                            "В селе Осипенко, по сообщению жителя, электричество есть."
                        )
                    ),
                ),
            ),
        ),
    )

    audit = audit_digest_prose_quality(draft, {})

    assert "REPETITIVE_BODY_ATTRIBUTION" not in {warning.code for warning in audit.warnings}
    assert audit.is_publishable


def test_repetition_repair_finding_names_exact_item_and_preserves_source_scope() -> None:
    from types import SimpleNamespace

    from src.publication.digest_quality_diagnostics import DigestQualityWarning
    from src.publication.generation import _digest_repair_request

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(DigestEditorialItemDraft(item_id="item:power-1", body="report"),),
            ),
        ),
    )
    warning = DigestQualityWarning(
        code="REPETITIVE_BODY_ATTRIBUTION",
        message=(
            "Body contains 3 attribution phrases. Use one natural attribution for observations "
            "with the same source and certainty; retain separate attribution when the speaker, "
            "source, or certainty changes."
        ),
        block_id="utilities",
        item_index=0,
    )
    checkpoint = (
        draft,
        SimpleNamespace(violations=()),
        None,
        None,
        SimpleNamespace(checks=(), prose_audit=SimpleNamespace(warnings=(warning,))),
    )

    findings, targets, _ = _digest_repair_request(checkpoint)

    assert targets == ("item:power-1",)
    assert any("item_id=item:power-1" in finding for finding in findings)
    assert any("certainty changes" in finding for finding in findings)


def test_source_meta_warning_identifies_phrase_and_unknown_place_constraint() -> None:
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(body="В другом сообщении пишут, что пропала связь."),
                ),
            ),
        ),
    )

    audit = audit_digest_prose_quality(draft, {})
    warning = next(w for w in audit.warnings if w.code == "SOURCE_META_NARRATION")

    assert "«В другом сообщении»" in warning.message
    assert "Do not infer that an unnamed location is different" in warning.message


def test_overlong_warning_gives_size_and_safe_regrouping_instruction() -> None:
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        body="x" * 701,
                        covered_fact_ids=("f1", "f2", "f3", "f4"),
                    ),
                ),
            ),
        ),
    )

    audit = audit_digest_prose_quality(draft, {})
    warning = next(w for w in audit.warnings if w.code == "OVERLONG_SYNTHESIS")

    assert "701-character item covers 4 required facts" in warning.message
    assert "two or three cohesive passages" in warning.message
    assert "every fact exactly once" in warning.message


def test_hard_blocker_item_stays_targeted_when_style_warning_is_elsewhere() -> None:
    """Run 311: a structural warning on a power item hid the gas-extent blocker."""
    from types import SimpleNamespace

    from src.publication.digest_quality_diagnostics import DigestQualityWarning
    from src.publication.generation import _digest_repair_request

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="block:infrastructure:composition",
                items=(
                    DigestEditorialItemDraft(
                        item_id="item:power",
                        body="power roster",
                        covered_fact_ids=("infrastructure_electricity_aaa",),
                    ),
                    DigestEditorialItemDraft(
                        item_id="item:gas",
                        body="gas and water",
                        covered_fact_ids=("evidence-item:story:1:0:bbb", "infrastructure_gas_ccc"),
                    ),
                ),
            ),
        ),
    )
    warning = DigestQualityWarning(
        code="OVERLONG_SYNTHESIS",
        message="Overlong item",
        block_id="block:infrastructure:composition",
        item_index=0,
    )
    checkpoint = (
        draft,
        SimpleNamespace(
            violations=(
                "DIGEST_FACT_BINDING_MISMATCH:service_extent:infrastructure_gas_ccc: "
                "The source does not state this citywide extent for the named service.",
            )
        ),
        None,
        None,
        SimpleNamespace(checks=(), prose_audit=SimpleNamespace(warnings=(warning,))),
    )

    _, targets, recompose_blocks = _digest_repair_request(checkpoint)

    assert targets == ("item:gas", "item:power")
    assert recompose_blocks == ("block:infrastructure:composition",)


def test_fact_id_prefix_does_not_target_unrelated_item() -> None:
    from types import SimpleNamespace

    from src.publication.generation import _digest_repair_request

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="b",
                items=(
                    DigestEditorialItemDraft(
                        item_id="item:a", body="a", covered_fact_ids=("infrastructure_gas_c",)
                    ),
                    DigestEditorialItemDraft(
                        item_id="item:b", body="b", covered_fact_ids=("infrastructure_gas_cc",)
                    ),
                ),
            ),
        ),
    )
    checkpoint = (
        draft,
        SimpleNamespace(
            violations=("DIGEST_FACT_BINDING_MISMATCH:service_extent:infrastructure_gas_cc: x",)
        ),
        None,
        None,
        SimpleNamespace(checks=(), prose_audit=SimpleNamespace(warnings=())),
    )

    _, targets, _ = _digest_repair_request(checkpoint)

    assert targets == ("item:b",)


@pytest.mark.parametrize(
    ("other_power_items", "expected"),
    [(1, "at most 2 cohesive passages"), (2, "do not split it")],
)
def test_overlong_power_split_advice_respects_block_power_limit(
    other_power_items: int, expected: str
) -> None:
    """Run 311: «split into two or three» guaranteed a fragmentation finding."""
    from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

    roster = DigestEditorialItemDraft(
        item_id="item:roster",
        headline="Длительные отключения",
        body="По сообщениям жителей, света нет. " * 25,
        covered_fact_ids=("f1", "f2", "f3", "f4"),
    )
    others = tuple(
        DigestEditorialItemDraft(
            item_id=f"item:other-{index}",
            headline=f"Перебои {index}",
            body="Свет давали на три часа, затем он пропал.",
            covered_fact_ids=(f"g{index}",),
        )
        for index in range(other_power_items)
    )
    draft = DigestNarrativeDraft(
        blocks=(DigestNarrativeBlockDraft(block_id="utilities", items=(roster, *others)),)
    )

    audit = audit_digest_prose_quality(draft, {})

    overlong = [w for w in audit.warnings if w.code == "OVERLONG_SYNTHESIS"]
    assert len(overlong) == 1
    assert expected in overlong[0].message
    assert audit.is_publishable


def test_items_sharing_a_duplicated_fact_are_all_targeted() -> None:
    """Run 315: a duplicated fact stayed in an untargeted item through both edits."""
    from types import SimpleNamespace

    from src.publication.digest_quality_diagnostics import DigestQualityWarning
    from src.publication.generation import _digest_repair_request

    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="block:infrastructure:composition",
                items=(
                    DigestEditorialItemDraft(
                        item_id="item:switch-on", body="a", covered_fact_ids=("f:osipenko", "f:a")
                    ),
                    DigestEditorialItemDraft(
                        item_id="item:roster", body="b", covered_fact_ids=("f:osipenko", "f:b")
                    ),
                    DigestEditorialItemDraft(
                        item_id="item:water", body="c", covered_fact_ids=("f:water",)
                    ),
                ),
            ),
        ),
    )
    warning = DigestQualityWarning(
        code="OVERLONG_SYNTHESIS",
        message="Overlong item",
        block_id="block:infrastructure:composition",
        item_index=1,
    )
    checkpoint = (
        draft,
        SimpleNamespace(
            violations=("COMPOSITION_FACT_PARTITION_MISMATCH:block:infrastructure:composition",)
        ),
        None,
        None,
        SimpleNamespace(checks=(), prose_audit=SimpleNamespace(warnings=(warning,))),
    )

    _, targets, _ = _digest_repair_request(checkpoint)

    assert set(targets) == {"item:switch-on", "item:roster"}


def test_named_chat_visit_clause_is_removed_and_fact_kept() -> None:
    """A reader must not see the chat name as the source; the reported fact stays."""
    from src.publication.digest_narrative import _fix_chat_leaks
    from src.publication.digest_quality_diagnostics import _CHAT_SLANG_OR_METADATA_RE

    text = (
        "Житель Бердянска услышал взрыв и зашёл в чат «Перекличка», "
        "чтобы разобраться, что к чему; другой житель подтвердил это сообщение."
    )

    repaired = _fix_chat_leaks(text)

    assert repaired == "Житель Бердянска услышал взрыв; другой житель подтвердил это сообщение."
    assert _CHAT_SLANG_OR_METADATA_RE.search(repaired) is None


def test_chat_visit_repair_is_idempotent_and_leaves_shop_visits_alone() -> None:
    from src.publication.digest_narrative import _fix_chat_leaks

    once = _fix_chat_leaks("Житель услышал взрыв и зашёл в чат «Перекличка», чтобы понять.")
    assert _fix_chat_leaks(once) == once
    shop = "Мастер пошёл в магазин «Пушка», и вода появилась."
    assert _fix_chat_leaks(shop) == shop
