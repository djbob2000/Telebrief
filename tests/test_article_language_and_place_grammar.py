"""Article language integrity, local place government and unconfirmed streets."""

# ruff: noqa: S101
import datetime as dt
from pathlib import Path

import yaml

from src.city_context import CityContextResolver
from src.domain.edition_geography import (
    edition_place_government_violations,
    normalize_edition_place_government,
    normalize_edition_toponyms,
    resolve_edition_geography,
)
from src.publication.article_cleaner import unexpected_script_fragments
from src.publication.article_context import ArticleEditorialContext, ArticleSupport
from src.publication.article_coverage import build_article_coverage_plan
from src.publication.article_finalization import prepare_article_draft
from src.publication.article_models import (
    ArticleClaimAtom,
    ArticleParagraph,
    ArticleSection,
    StructuredArticleDraft,
)
from src.publication.article_quality import diagnose_article_quality
from src.publication.article_quality_policy import article_quality_policy
from src.publication.article_validator import _official_area_source_texts
from src.publication.digest_narrative import (
    DigestEditorialItemDraft,
    DigestNarrativeBlockDraft,
    DigestNarrativeDraft,
    sanitize_digest_narrative_draft,
)
from src.publication.digest_quality_diagnostics import audit_digest_prose_quality

PROFILE = Path(__file__).resolve().parents[1] / "data/city_profiles/berdyansk.yaml"
OBSERVED = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.timezone.utc)


def test_unexpected_script_fragments_find_chinese_leaks() -> None:
    assert unexpected_script_fragments("Утром供电 в городе шёл неровно.") == ("供电",)
    assert unexpected_script_fragments(
        "На этом фоне в городе继续 работает поликлиника на Красной."
    ) == ("继续",)


def test_unexpected_script_fragments_keep_russian_latin_and_symbols() -> None:
    text = "Житель написал: «OK», Київ, Їжак, Єдність, Ґанок, Café — 100 ₽, № 5, ⚡ ЖКХ. …"
    assert unexpected_script_fragments(text) == ()
    assert unexpected_script_fragments("") == ()


def test_place_government_normalizes_reported_errors_outside_quotes() -> None:
    assert (
        normalize_edition_place_government("На морозовской стороне в Стекловолокне — свои абсурды")
        == "На морозовской стороне на Стекловолокно — свои абсурды"
    )
    assert (
        normalize_edition_place_government("В Пролетарском отключения носили локальный характер")
        == "На Пролетарском отключения носили локальный характер"
    )
    assert (
        normalize_edition_place_government("В Пролетарском проспекте света нет")
        == "На Пролетарском проспекте света нет"
    )
    assert (
        normalize_edition_place_government("в Скловолокне света нет")
        == "на Стекловолокно света нет"
    )


def test_place_government_keeps_correct_forms_and_direct_quotes() -> None:
    for text in (
        "на Стекловолокно света нет",
        "на возвышении по Пролетарскому электричество было",
        "В Пролетарском районе тихо",
        "в стекловолокне торчит провод",
    ):
        assert normalize_edition_place_government(text) == text
    assert (
        normalize_edition_place_government(
            "Житель написал: «в Стекловолокне света нет», а в Пролетарском светло."
        )
        == "Житель написал: «в Стекловолокне света нет», а на Пролетарском светло."
    )


def test_place_government_violations_report_only_wrong_forms() -> None:
    text = (
        "На морозовской стороне в Стекловолокне света нет. В Пролетарском — локальные отключения."
    )
    assert set(edition_place_government_violations(text)) == {"в Стекловолокне", "В Пролетарском"}
    assert edition_place_government_violations("на Стекловолокно, на Пролетарском") == ()
    assert edition_place_government_violations("«в Стекловолокне»") == ()


def test_normalize_edition_toponyms_uses_place_government_rules() -> None:
    assert (
        normalize_edition_toponyms("В Пролетарском отключения. В Стекловолокне света нет.")
        == "На Пролетарском отключения. На Стекловолокно света нет."
    )


def test_toponym_prompt_rules_name_the_correct_forms() -> None:
    section = resolve_edition_geography("berdyansk", "Бердянск").to_prompt_section()
    assert "на Стекловолокно" in section
    assert "на Пролетарском" in section
    assert "Миндальная" in section


def _support(sid: str, text: str) -> ArticleSupport:
    return ArticleSupport(
        support_id=sid,
        text=text,
        source_text=text,
        support_kind="evidence",
        publication_use="PUBLISH",
        source_refs=("telegram:source:1:item:1:rev:1:frag:1",),
        fragment_ids=(1,),
        source_item_ids=(1,),
        observed_at=OBSERVED,
        evidence_kind="community_report",
        source_roles=("community",),
        story_id="story:1",
    )


def test_article_preparation_normalizes_place_government_in_text_and_claim() -> None:
    support = _support("s1", "В Стекловолокне света нет.")
    context = ArticleEditorialContext(
        headline_candidates=(),
        support_index=(support,),
        support_by_id={support.support_id: support},
        recurring_topics=(),
        edition_slug="berdyansk",
    )
    claim_text = "На морозовской стороне в Стекловолокне — свои абсурды."
    draft = StructuredArticleDraft(
        title="Свет",
        title_support_ids=("s1",),
        lead="На Стекловолокно света нет.",
        lead_support_ids=("s1",),
        sections=(
            ArticleSection(
                heading="Свет",
                paragraphs=(
                    ArticleParagraph(
                        text=claim_text,
                        cited_support_ids=("s1",),
                        claims=(ArticleClaimAtom(claim_text, ("s1",)),),
                    ),
                ),
            ),
        ),
    )
    prepared = prepare_article_draft(
        draft, context=context, material_projection=None, place_resolver=None
    )
    paragraph = prepared.sections[0].paragraphs[0]
    assert "на Стекловолокно" in paragraph.text
    assert "в Стекловолокне" not in paragraph.text
    assert paragraph.claims[0].text == "На морозовской стороне на Стекловолокно — свои абсурды."


def test_validator_restates_place_government_for_matching() -> None:
    official = _official_area_source_texts(
        [_support("s1", "в Стекловолокне света нет")], "berdyansk"
    )
    assert official == ["на Стекловолокно света нет"]


def _quality_findings(text: str, support_text: str | None = None) -> dict[str, object]:
    support = _support("s1", support_text or text)
    context = ArticleEditorialContext(
        headline_candidates=(),
        support_index=(support,),
        support_by_id={support.support_id: support},
        recurring_topics=(),
        edition_slug="berdyansk",
    )
    draft = StructuredArticleDraft(
        title="Свет",
        title_support_ids=("s1",),
        lead="",
        lead_support_ids=(),
        sections=(
            ArticleSection(
                heading="Свет",
                paragraphs=(ArticleParagraph(text=text, cited_support_ids=("s1",)),),
            ),
        ),
    )
    report = diagnose_article_quality(draft, build_article_coverage_plan((), context), context)
    return {finding.code: finding for finding in report.findings}


def test_chinese_fragment_is_a_blocking_article_finding() -> None:
    findings = _quality_findings(
        "Утром供电 в городе шёл неровно.",
        "Утром свет в городе шёл неровно.",
    )
    finding = findings["UNEXPECTED_SCRIPT_IN_TEXT"]
    assert finding.unit_id == "P001"
    assert finding.severity == "blocking"
    assert (
        article_quality_policy("UNEXPECTED_SCRIPT_IN_TEXT").publication_effect
        == "block_publication"
    )
    assert "供电" in finding.message
    assert "UNEXPECTED_SCRIPT_IN_TEXT" not in _quality_findings("Утром свет шёл неровно.")


def test_wrong_place_government_is_a_repair_finding() -> None:
    findings = _quality_findings(
        "На морозовской стороне в Стекловолокне — свои абсурды.",
        "На морозовской стороне в Стекловолокне — свои абсурды.",
    )
    finding = findings["LOCAL_PLACE_GOVERNMENT"]
    assert finding.severity == "repair"
    assert (
        article_quality_policy("LOCAL_PLACE_GOVERNMENT").publication_effect == "repair_recommended"
    )
    assert "LOCAL_PLACE_GOVERNMENT" not in _quality_findings(
        "На морозовской стороне на Стекловолокно — свои абсурды."
    )


def test_mindalnaya_is_a_profile_non_place_and_blocks_as_a_place() -> None:
    profile = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    names = [item["name"] for item in profile["stable_context"]["geography"]["non_place_names"]]
    assert "Миндальная" in names

    resolver = CityContextResolver.from_yaml(PROFILE)
    support = _support("s1", "По сообщению жителя, остаются улица Миндальная и улица Димитрова.")
    context = ArticleEditorialContext(
        headline_candidates=(),
        support_index=(support,),
        support_by_id={support.support_id: support},
        recurring_topics=(),
        edition_slug="berdyansk",
    )
    draft = StructuredArticleDraft(
        title="Свет",
        title_support_ids=("s1",),
        lead="",
        lead_support_ids=(),
        sections=(
            ArticleSection(
                heading="Свет",
                paragraphs=(
                    ArticleParagraph(
                        text="Без света остаются улица Миндальная и улица Димитрова.",
                        cited_support_ids=("s1",),
                    ),
                ),
            ),
        ),
    )
    report = diagnose_article_quality(
        draft,
        build_article_coverage_plan((), context),
        context,
        place_resolver=resolver,
    )
    finding = next(f for f in report.findings if f.code == "NON_PLACE_NAME_AS_PLACE")
    assert finding.severity == "blocking"
    assert "Миндальная" in finding.message


def test_chinese_fragment_blocks_a_digest_item() -> None:
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        body="Утром供电 в городе шёл неровно, сообщают жители."
                    ),
                ),
            ),
        ),
    )
    audit = audit_digest_prose_quality(draft, {})
    warning = next(w for w in audit.warnings if w.code == "UNEXPECTED_SCRIPT_IN_TEXT")
    assert "供电" in warning.message
    assert not audit.is_publishable


def test_digest_sanitizer_normalizes_place_government_outside_quotes() -> None:
    draft = DigestNarrativeDraft(
        blocks=(
            DigestNarrativeBlockDraft(
                block_id="utilities",
                items=(
                    DigestEditorialItemDraft(
                        headline="В Пролетарском отключения",
                        body=(
                            "На морозовской стороне в Стекловолокне — свои абсурды. "
                            "Житель написал: «в Стекловолокне света нет»."
                        ),
                    ),
                ),
            ),
        ),
    )
    cleaned = sanitize_digest_narrative_draft(draft, edition_slug="berdyansk")
    item = cleaned.blocks[0].items[0]
    assert item.headline == "На Пролетарском отключения"
    assert item.body == (
        "На морозовской стороне на Стекловолокно — свои абсурды. "
        "Житель написал: «в Стекловолокне света нет»."
    )
