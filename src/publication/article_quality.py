"""Deterministic reader-quality diagnostics for Event-First article drafts.

The checks in this module are intentionally narrow.  They identify prose units
that a bounded copy-editing pass can repair while leaving Evidence Boundary
validation in ``article_validator`` as the authority for factual safety.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import unicodedata
from dataclasses import dataclass, replace
from time import perf_counter
from typing import Any, Literal, Sequence

from src.domain.edition_geography import edition_place_government_violations
from src.publication.article_calendar import ArticleCalendar, weekday_date_mismatches
from src.publication.article_claims import stem_word
from src.publication.article_cleaner import unexpected_script_fragments
from src.publication.article_composition_checks import find_unframed_conflicting_accounts
from src.publication.article_composition_links import composition_link_findings
from src.publication.article_context import (
    ArticleEditorialContext,
    ArticleSupport,
    article_support_theme_hints,
)
from src.publication.article_coverage import ArticleCoveragePlan
from src.publication.article_coverage_diagnostics import diagnose_article_coverage
from src.publication.article_evidence_checks import (
    diagnose_evidence_faithfulness,
    evidence_units_for_draft,
)
from src.publication.article_geography import (
    article_place_label,
    resolve_article_place_area_map,
)
from src.publication.article_material import ArticleMaterialProjection
from src.publication.article_models import StructuredArticleDraft, _split_sentences_safe
from src.publication.article_quality_policy import (
    article_quality_policy,
    article_quality_policy_metadata,
    validate_article_quality_severity,
)
from src.publication.article_quote_masks import quote_mask_quality_findings
from src.publication.article_speaker import speaker_quality_findings
from src.publication.article_temporal_checks import temporal_quality_findings

QualitySeverity = Literal["repair", "warning", "blocking"]
ARTICLE_READER_QUALITY_VERSION = "article-reader-quality-v16-links-and-recap"
logger = logging.getLogger(__name__)

_QUOTE_RE = re.compile(r"[«“„\"]([^»”\"]+)[»”\"]")
_DIRECT_QUOTE_SPAN_RE = re.compile(r"(?P<opening>«|“|„|\")(?P<text>[^«»“”„\"]+)(?P<closing>»|”|\")")
_DIRECT_QUOTE_PAIRS = {"«": "»", "“": "”", "„": "“", '"': '"'}
_QUOTE_LIST_GAP_RE = re.compile(r"\s*[,;]\s*(?:(?:и|или)\s*)?", re.IGNORECASE)
_QUOTED_NAME_CUE_RE = re.compile(
    r"\b(?:магазин\w*|супермаркет\w*|маркетплейс\w*|торгов\w*\s+центр\w*|"
    r"трц|тц|бренд\w*|торгов\w*\s+мар\w*|сеть\w*|кафе|ресторан\w*|"
    r"бар\w*|аптек\w*|гостиниц\w*|отел\w*|санатор\w*|клиник\w*|"
    r"компани\w*|фирм\w*|сервис\w*|провайдер\w*|оператор\w*|"
    r"служб\w*|пункт\w*\s+(?:выдач\w*|при[её]м\w*)|рын\w*|улиц\w*|ул\.?|"
    r"проспект\w*|просп\.?|переул\w*|пер\.?|район\w*|микрорайон\w*|"
    r"пос[её]лок\w*|село|город\w*|площад\w*|парк\w*|набережн\w*|"
    r"перекр[её]ст\w*|остановк\w*|вокзал\w*|мост\w*)\s*$",
    re.IGNORECASE,
)
_QUOTED_ORGANIZATION_CUE_RE = re.compile(
    r"\b(?:магазин\w*|супермаркет\w*|маркетплейс\w*|торгов\w*\s+центр\w*|"
    r"трц|тц|бренд\w*|сеть\w*|кафе|ресторан\w*|бар\w*|аптек\w*|"
    r"гостиниц\w*|отел\w*|санатор\w*|клиник\w*|компани\w*|фирм\w*|"
    r"сервис\w*|провайдер\w*|оператор\w*|служб\w*|"
    r"пункт\w*\s+(?:выдач\w*|при[её]м\w*))\s*$",
    re.IGNORECASE,
)
_UNQUOTED_ORGANIZATION_CUE_RE = re.compile(
    r"\b(?:магазин\w*|супермаркет\w*|маркетплейс\w*|торгов\w*\s+центр\w*|"
    r"трц|тц|бренд\w*|сеть\w*|кафе|ресторан\w*|бар\w*|аптек\w*|"
    r"гостиниц\w*|отел\w*|санатор\w*|клиник\w*|компани\w*|фирм\w*|"
    r"сервис\w*|провайдер\w*|оператор\w*|служб\w*|"
    r"пункт\w*\s+(?:выдач\w*|при[её]м\w*))\s+"
    r"(?P<name>(?-i:[A-ZА-ЯІЇЄҐ])[\w-]*(?:\s+(?-i:[A-ZА-ЯІЇЄҐ])[\w-]*){0,5})",
    re.IGNORECASE,
)
_COLLOQUIAL_AUTHOR_PROSE_RE = re.compile(
    r"\b(?:фигн[яеиюей]|хрен[яеиюь]|херн[яеиюей]|хренов[а-я]*|нафиг|пофиг)\b",
    re.IGNORECASE,
)
_QUOTED_RENAMED_NAME_CUE_RE = re.compile(
    r"\b(?:переходит|перейд[её]т|переш[её]л|переходить)\s+(?:в|на)\s*$|"
    r"\b(?:переименован\w*|переимену\w*|сменил\s+назван\w*|"
    r"сменит\s+назван\w*|меняет\s+назван\w*)\s+"
    r"(?:в|на|под\s+(?:назван\w*|имен\w*))\s*$",
    re.IGNORECASE,
)
_QUOTED_PLACE_CUE_RE = re.compile(
    r"\b(?:в|на|у|возле|около|рядом\s+с|район\w*|микрорайон\w*|"
    r"улиц\w*|набережн\w*|остановк\w*|площад\w*|кос\w*)\s*$",
    re.IGNORECASE,
)
_QUOTED_PROVIDER_SERVICE_CUE_RE = re.compile(
    r"\b(?:provider\w*|operator\w*|network\w*|internet\w*|"
    r"mobile\s+(?:internet\w*|network\w*|communicat\w*)|"
    r"fiber\w*|fibre\w*|connectivity|"
    r"провайдер\w*|оператор\w*|сет\w*|интернет\w*|"
    r"мобильн\w*\s+(?:интернет\w*|связ\w*|сет\w*)|"
    r"оптоволокн\w*|волоконн\w*|связ\w*|тариф\w*)\s*$",
    re.IGNORECASE,
)
_QUOTED_PROVIDER_USAGE_PREPOSITION_RE = re.compile(r"\b(?:на|у|от|через)\s*$", re.IGNORECASE)
_QUOTED_PROVIDER_SERVICE_AFTER_RE = re.compile(
    r"^\s*(?:интернет\w*|оптоволокн\w*|волоконн\w*|связ\w*|сет\w*|"
    r"тариф\w*|подключ\w*|работ\w*|доступ\w*)\b",
    re.IGNORECASE,
)
_QUOTED_LOCATION_PREPOSITION_RE = re.compile(
    r"\b(?:в|во|на|у|около|возле|за|перед|из|с|о|об)\s*$", re.IGNORECASE
)
_PRIVATE_SECTOR_RE = re.compile(r"\b(?:частн\w*|приватн\w*)\s+сектор\w*\b", re.IGNORECASE)
# The article-level note that clarifies an unspecified district. It is placed once,
# at the first visible private-sector mention in reading order (article-fidelity W6.3).
UNSPECIFIED_DISTRICT_NOTE_RE = re.compile(
    r"\bрайон\s+(?:в\s+сообщении\s+не\s+указан|не\s+уточняется)\b", re.IGNORECASE
)
_PRIVATE_SECTOR_LOCATION_UNCLEAR_RE = re.compile(
    r"(?:район|часть\s+города|место|участок).{0,35}\bне\s+(?:указан\w*|уточн[её]н\w*|назван\w*|известен|яс(?:н\w*|ен|на|но|ны)|определ[её]н\w*|обозначен\w*)\b|"
    r"(?:район|часть\s+города|место|участок).{0,35}\bне\s+уточня\w*\b|"
    r"(?:район|часть\s+города|место|участок).{0,35}\bне(?:извест\w*|яс(?:н\w*|ен|на|но|ны)|указан\w*|уточн[её]н\w*|назван\w*|определ[её]н\w*|обозначен\w*)\b|"
    r"\bне\s+(?:указан\w*|уточн[её]н\w*|назван\w*|известен|яс(?:н\w*|ен|на|но|ны)|определ[её]н\w*|обозначен\w*)\s+(?:район|часть\s+города|место|участок)\b|"
    r"\bне(?:извест\w*|яс(?:н\w*|ен|на|но|ны)|указан\w*|уточн[её]н\w*|назван\w*|определ[её]н\w*|обозначен\w*)\s+(?:район|часть\s+города|место|участок)\b|"
    r"\bисточник\w*.{0,30}\bне\s+(?:указал\w*|уточнил\w*|назвал\w*)\s+(?:район|место|участок)\b",
    re.IGNORECASE,
)
_CONNECTIVITY_CONTEXT_RE = re.compile(
    r"(?:интернет\w*|оптоволокн\w*|связ\w*|провайдер\w*|wi[ -]?fi)", re.IGNORECASE
)
_EXPLICIT_SEPARATE_REPORT_RE = re.compile(
    r"\b(?:отдельн\w*\s+(?:сообщени\w*|сигнал\w*|наблюдени\w*)|"
    r"в\s+отдельн\w*\s+(?:сообщени\w*|сигнал\w*|наблюдени\w*))\b",
    re.IGNORECASE,
)
_AREA_UMBRELLA_TERM_RE = re.compile(r"\bчаст\w*\b", re.IGNORECASE)
_AREA_EXPLICIT_CONTRAST_RE = re.compile(
    r"\b(?:а|но|однако|зато|тогда\s+как|в\s+то\s+же\s+время|между\s+тем|при\s+этом)\b",
    re.IGNORECASE,
)
_AREA_OVERVIEW_MARKER_RE = re.compile(
    r"\b(?:ситуаци\w*|обстановк\w*|картин\w*|положен\w*)\b", re.IGNORECASE
)
_TRAILING_INCOMPLETE_QUANTITY_RE = re.compile(
    r"\b(?:не\s+менее|не\s+более|более|менее|около|примерно|порядка)\s+"
    r"(?:\d+(?:[.,]\d+)?|ноля|одного|одной|одно|двух|две|тр[её]х|четыр[её]х|"
    r"пяти|шести|семи|восьми|девяти|десяти|одиннадцати|двенадцати|нескольких)"
    r"\s*[.!?…]?\s*$",
    re.IGNORECASE,
)
_STREET_RE = re.compile(
    r"(?:улиц[аеы]|ул\.?|проспект[ае]?|просп\.?|переулк[ае]?|пер\.?|район[ае]?)\s+([а-яёa-z0-9-]+)",
    re.IGNORECASE,
)
_UNSPECIFIED_LOCATION_WORD_RE = re.compile(
    r"^(?:не|неизвест\w*|неяс(?:н\w*|ен|на|но|ны)|неуказан\w*|"
    r"неуточн[её]н\w*|неназван\w*|неопредел[её]н\w*|необозначен\w*)$",
    re.IGNORECASE,
)
_LOCATION_ID_RE = re.compile(
    r"\b(?P<kind>дом\w*|д\.?|здан\w*|подъезд\w*|квартир\w*|насос\w*|линия|линии|ветка)"
    r"\s*(?:№\s*)?(?P<value>\d+[а-яёa-z]?)\b",
    re.IGNORECASE,
)
_TEMPORAL_MARKERS = {
    "morning": re.compile(r"\bутром\b", re.IGNORECASE),
    "daytime": re.compile(r"\bдн[её]м\b", re.IGNORECASE),
    "evening": re.compile(r"\b(?:вечером|к\s+вечеру)\b", re.IGNORECASE),
    "night": re.compile(r"\bночью\b", re.IGNORECASE),
    "previous_day": re.compile(r"\b(?:вчера|позавчера|накануне)\b", re.IGNORECASE),
    "current_day": re.compile(r"\bсегодня\b", re.IGNORECASE),
    "earlier": re.compile(r"\b(?:ранее|прежде|до\s+этого|сначала)\b", re.IGNORECASE),
    "now": re.compile(r"\b(?:сейчас|теперь|на\s+данный\s+момент)\b", re.IGNORECASE),
    "later": re.compile(r"\b(?:позже|затем|потом)\b", re.IGNORECASE),
}
_TEMPORAL_VARIATION_PAIRS = {
    frozenset(("morning", "evening")),
    frozenset(("morning", "night")),
    frozenset(("daytime", "evening")),
    frozenset(("daytime", "night")),
    frozenset(("evening", "night")),
    frozenset(("previous_day", "current_day")),
    frozenset(("previous_day", "now")),
    frozenset(("earlier", "now")),
    frozenset(("earlier", "later")),
}
_ARTICLE_DIRECTORY_TERMS_RE = re.compile(
    r"\b(?:магазин\w*|кафе|ресторан\w*|салон\w*|бутик\w*|мастерск\w*|"
    r"офис\w*|пункт\s+при[её]ма|при[её]м\w*\s+металлолом\w*|"
    r"пункт\w*\s+выдач\w*|постамат\w*|торгов\w*\s+центр\w*)\b",
    re.IGNORECASE,
)
_ARTICLE_TIME_RANGE_RE = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:до|[-–—])\s*\d{1,2}(?::\d{2})?\b",
    re.IGNORECASE,
)
_ARTICLE_ROUTINE_SCHEDULE_RE = re.compile(
    r"\b(?:режим|график)\w*\s+работ\w*|\b(?:ежедневно|каждый\s+день|"
    r"без\s+выходных|пн\.?\s*[-–—]\s*(?:пт|сб)\.?)\b",
    re.IGNORECASE,
)
_ARTICLE_SCHEDULE_CHANGE_RE = re.compile(
    r"\b(?:измен\w*|сократ\w*|перенес\w*|отмен\w*|приостанов\w*|"
    r"восстанов\w*|закрыт\w*|не\s+буд\w*\s+работ\w*|временно)\b",
    re.IGNORECASE,
)

_ARTICLE_SECTION_THEME_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "connectivity",
        re.compile(r"(?:связ\w*|интернет\w*|мобильн\w*|wi[\s-]?fi|провайдер\w*)", re.IGNORECASE),
    ),
    (
        "utilities",
        re.compile(r"(?:коммунальн\w*|электр\w*|энерг\w*|свет\w*|вод\w*|газ\w*)", re.IGNORECASE),
    ),
    # Heating is its own theme so that a power report does not satisfy a heating section
    # (article-fidelity W5.1). A heating family also carries the utilities theme.
    (
        "heating",
        re.compile(
            r"(?:котельн\w*|теплосет\w*|теплоснабж\w*|теплоцентрал\w*|отоплен\w*)", re.IGNORECASE
        ),
    ),
    (
        "transport",
        re.compile(r"(?:транспорт\w*|автобус\w*|маршрут\w*|рейс\w*|дорог\w*)", re.IGNORECASE),
    ),
    (
        "education",
        re.compile(r"(?:образован\w*|школ\w*|учеб\w*|спорт\w*|детск\w*\s+секц\w*)", re.IGNORECASE),
    ),
    (
        "healthcare",
        re.compile(r"(?:медицин\w*|здоров\w*|клиник\w*|врач\w*|поликлиник\w*)", re.IGNORECASE),
    ),
    (
        "safety",
        re.compile(r"(?:безопасност\w*|обстрел\w*|стрельб\w*|беспилот\w*|дрон\w*)", re.IGNORECASE),
    ),
)

_ARTICLE_STORY_THEME_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "connectivity",
        re.compile(
            r"(?:\b(?:мобильн\w*|сотов\w*)\s+связ(?:ь|и|ью|ей|ями|ям|ях)\b|"
            r"\bсвяз(?:ь|и|ью|ей|ями|ям|ях)\s+(?:нет|есть|отсутств\w*|нестабиль\w*|"
            r"плох\w*|хорош\w*|не\s+работ\w*|работа\w*|пропал\w*|появил\w*|"
            r"восстанов\w*|ловит)\b|"
            r"\b(?:нет|отсутств\w*|пропал\w*|появил\w*|восстанов\w*|улучш\w*|"
            r"ухудш\w*)\s+(?:мобильн\w*\s+|сотов\w*\s+)?связ(?:ь|и|ью|ей|ями|ям|ях)\b|"
            r"\b(?:интернет\w*|wi[\s-]?fi|вай-?фай|провайдер\w*|роутер\w*)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "utilities",
        re.compile(
            r"(?:коммунальн\w*|электр\w*|энерг\w*|свет\w*|вод\w*|газ\w*|насос\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "heating",
        re.compile(
            r"(?:котельн\w*|теплосет\w*|теплоснабж\w*|теплоцентрал\w*|отоплен\w*)", re.IGNORECASE
        ),
    ),
    (
        "transport",
        re.compile(r"(?:транспорт\w*|автобус\w*|маршрут\w*|рейс\w*|останов\w*)", re.IGNORECASE),
    ),
    (
        "education",
        re.compile(
            r"(?:школ\w*|образован\w*|учеб\w*|спортшкол\w*|секци\w*|круж\w*|набор\w*\s+дет\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "healthcare",
        re.compile(r"(?:клиник\w*|врач\w*|медицин\w*|поликлиник\w*|медцентр\w*)", re.IGNORECASE),
    ),
    (
        "commerce",
        re.compile(
            r"(?:пункт\w*\s+выдач\w*|постамат\w*|заказ\w*|посылк\w*|магазин\w*|продаж\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "household_service",
        re.compile(
            r"(?:изготов\w*\s+ключ\w*|заточк\w*|мастерск\w*|ремонт\w*\s+обув\w*)", re.IGNORECASE
        ),
    ),
    (
        "community_observation",
        re.compile(
            r"(?:собак\w*|кош\w*|животн\w*|потерял\w*\s+питомц\w*|заметил\w*\s+во\s+дворе)",
            re.IGNORECASE,
        ),
    ),
    (
        "safety",
        re.compile(
            r"(?:безопасност\w*|обстрел\w*|стрельб\w*|беспилот\w*|дрон\w*|трассер\w*)",
            re.IGNORECASE,
        ),
    ),
)

_ARTICLE_THEME_BY_SERVICE_FAMILY: dict[str, str] = {
    "power": "utilities",
    "water": "utilities",
    "gas": "utilities",
    "heating": "utilities",
    "lift": "utilities",
    "municipal": "utilities",
    "telecom": "connectivity",
    "transport": "transport",
    "urban_transport": "transport",
    "education": "education",
    "education_culture": "education",
    "sports": "education",
    "health": "healthcare",
    "economy": "commerce",
}
_SUPPORTED_THEME_BRIDGE_RE = re.compile(
    r"\b(?:из-за(?:\s+этого)?|поскольку|так\s+как|поэтому|вследствие|"
    r"в\s+результате(?:\s+чего)?|после(?:\s+этого)?)\b",
    re.IGNORECASE,
)


def _article_themes(
    text: str,
    patterns: Sequence[tuple[str, re.Pattern[str]]],
) -> set[str]:
    return {theme for theme, pattern in patterns if pattern.search(text)}


def _article_themes_for_service_family(family: str) -> tuple[str, ...]:
    if family == "heating":
        return ("heating", "utilities")
    theme = _ARTICLE_THEME_BY_SERVICE_FAMILY.get(family)
    return (theme,) if theme else ()


def _projected_support_themes(
    support_id: str,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> set[str]:
    support = context.support_by_id.get(support_id)
    if support is None:
        return set()
    projected_text = (
        material_projection.text_by_support_id.get(support_id, "")
        if material_projection is not None
        else support.text
    ).strip()
    if not projected_text:
        return set()

    projected_support = replace(support, text=projected_text, source_text="")
    themes = _article_themes(projected_text, _ARTICLE_STORY_THEME_PATTERNS)
    themes.update(
        theme
        for family in article_support_theme_hints(projected_support)
        for theme in _article_themes_for_service_family(family)
    )
    if support.evidence_kind == "commercial_offer":
        themes.add("commerce")
    return themes


def _supported_theme_bridge_support_ids(
    paragraph: object,
    paragraph_support_ids: Sequence[str],
    themes_by_support_id: dict[str, set[str]],
    heading_themes: set[str],
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> set[str]:
    """Return supports covered by a relation stated across themes in one source."""
    if not heading_themes:
        return set()

    claims = tuple(getattr(paragraph, "claims", ()))
    candidate_units: list[tuple[str, tuple[str, ...]]] = []
    if claims:
        candidate_units.extend(
            (
                str(claim.text),
                tuple(sid for sid in claim.cited_support_ids if sid in paragraph_support_ids),
            )
            for claim in claims
        )
    else:
        candidate_units.append(
            (str(getattr(paragraph, "text", "") or ""), tuple(paragraph_support_ids))
        )

    supported_ids: set[str] = set()
    for prose, cited_ids in candidate_units:
        themes = {
            theme
            for support_id in cited_ids
            for theme in themes_by_support_id.get(support_id, set())
        }
        if len(themes) < 2 or not themes.intersection(heading_themes):
            continue
        prose_bridges = set(_SUPPORTED_THEME_BRIDGE_RE.findall(prose.casefold()))
        if not prose_bridges:
            continue
        for source_support_id in cited_ids:
            source_themes = themes_by_support_id.get(source_support_id, set())
            if len(source_themes) < 2 or not source_themes.intersection(heading_themes):
                continue
            source_text = (
                material_projection.text_by_support_id.get(source_support_id, "")
                if material_projection is not None
                else context.support_by_id[source_support_id].text
            ).casefold()
            if any(bridge in source_text for bridge in prose_bridges):
                supported_ids.update(
                    support_id
                    for support_id in cited_ids
                    if themes_by_support_id.get(support_id, set()).issubset(source_themes)
                )
                break
    return supported_ids


@dataclass(frozen=True)
class ArticleReaderQualityFinding:
    code: str
    unit_id: str
    message: str
    support_ids: tuple[str, ...] = ()
    severity: QualitySeverity | None = None

    def __post_init__(self) -> None:
        severity = validate_article_quality_severity(self.code, self.severity)
        object.__setattr__(self, "severity", severity)

    def to_metadata(self) -> dict[str, object]:
        policy = article_quality_policy_metadata(self.code)
        return {
            "code": self.code,
            "unit_id": self.unit_id,
            "message": self.message,
            "support_ids": list(self.support_ids),
            "severity": self.severity,
            **policy,
        }


@dataclass(frozen=True)
class ArticleReaderQualityReport:
    findings: tuple[ArticleReaderQualityFinding, ...] = ()

    @property
    def repair_findings(self) -> tuple[ArticleReaderQualityFinding, ...]:
        return tuple(
            finding
            for finding in self.findings
            if article_quality_policy(finding.code).publication_effect
            in {"repair_recommended", "block_publication", "readiness_incomplete"}
        )

    @property
    def blocking_findings(self) -> tuple[ArticleReaderQualityFinding, ...]:
        return tuple(
            finding
            for finding in self.findings
            if article_quality_policy(finding.code).publication_effect == "block_publication"
        )

    @property
    def needs_edit(self) -> bool:
        return bool(self.repair_findings)

    def to_metadata(self) -> dict[str, object]:
        by_severity = {
            severity: sum(1 for finding in self.findings if finding.severity == severity)
            for severity in ("repair", "warning", "blocking")
        }
        by_code: dict[str, int] = {}
        for finding in self.findings:
            by_code[finding.code] = by_code.get(finding.code, 0) + 1
        return {
            "version": ARTICLE_READER_QUALITY_VERSION,
            "finding_count": len(self.findings),
            "needs_edit": self.needs_edit,
            "counts_by_severity": by_severity,
            "counts_by_code": by_code,
            "findings": [finding.to_metadata() for finding in self.findings],
        }


def _support_story_id(support: ArticleSupport) -> str:
    if support.story_id:
        return support.story_id
    match = re.match(r"(story:[^:]+)", support.support_id)
    return match.group(1) if match else ""


def _projected_support_is_citable(
    support_id: str,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> bool:
    support = context.support_by_id.get(support_id)
    if (
        support is None
        or support.publication_use != "PUBLISH"
        or support.evidence_kind == "resident_question"
    ):
        return False
    if material_projection is None:
        return True

    suppressed_story_ids = set(getattr(material_projection, "suppressed_story_ids", ()))
    if _support_story_id(support) in suppressed_story_ids:
        return False
    if (
        getattr(material_projection, "actions_by_support_id", {}).get(support_id)
        == "SUPPRESS_PROMOTION_ONLY"
    ):
        return False
    return bool(getattr(material_projection, "text_by_support_id", {}).get(support_id, "").strip())


def _support_ids_for_unit(unit: object) -> tuple[str, ...]:
    ids = getattr(unit, "cited_support_ids", ())
    return tuple(dict.fromkeys(str(sid) for sid in ids if sid))


def _paragraph_is_directory_timetable_material(
    paragraph: object,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> bool:
    text = str(getattr(paragraph, "text", "") or "")
    support_ids = _citable_support_ids(
        _support_ids_for_unit(paragraph), context, material_projection
    )
    if not text or not support_ids:
        return False

    projected_support_texts = [
        (
            material_projection.text_by_support_id.get(support_id, "")
            if material_projection is not None
            else context.support_by_id[support_id].text
        )
        for support_id in support_ids
    ]
    projected_material = " ".join(value for value in projected_support_texts if value)
    if not projected_material:
        return False

    # Routine business hours and service directories have little city-life
    # value after the access details are stripped. A changed schedule or a
    # concrete public-service disruption is news and must remain admissible.
    if _ARTICLE_SCHEDULE_CHANGE_RE.search(text) or _ARTICLE_SCHEDULE_CHANGE_RE.search(
        projected_material
    ):
        return False
    directory_text = f"{text} {projected_material}"
    if not _ARTICLE_DIRECTORY_TERMS_RE.search(directory_text):
        return False
    if not (
        _ARTICLE_TIME_RANGE_RE.search(text)
        or _ARTICLE_ROUTINE_SCHEDULE_RE.search(text)
        or _ARTICLE_TIME_RANGE_RE.search(projected_material)
        or _ARTICLE_ROUTINE_SCHEDULE_RE.search(projected_material)
    ):
        return False
    return True


def _paragraph_service_observations(
    paragraph: object,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
    place_resolver: Any | None = None,
) -> list[tuple[str, str, str, ArticleSupport]]:
    observations: list[tuple[str, str, str, ArticleSupport]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for support_id in _citable_support_ids(
        _support_ids_for_unit(paragraph), context, material_projection
    ):
        support = context.support_by_id[support_id]
        source_text = " ".join((support.text, support.source_text)).strip()
        service, place = _service_and_place(source_text, place_resolver)
        state = _state_polarity(source_text)
        if not service or not state:
            continue
        source_places = {place} if place else _extract_place_keys(source_text, place_resolver)
        for source_place in source_places:
            key = (service, source_place, state, support.support_id)
            if key not in seen:
                seen.add(key)
                observations.append((service, source_place, state, support))
    return observations


def _citable_support_ids(
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            support_id
            for support_id in support_ids
            if _projected_support_is_citable(support_id, context, material_projection)
        )
    )


def _claim_story_ids(
    support_ids: Sequence[str], context: ArticleEditorialContext
) -> tuple[str, ...]:
    stories: list[str] = []
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if support is None:
            continue
        story_id = _support_story_id(support)
        if story_id and story_id not in stories:
            stories.append(story_id)
    return tuple(stories)


def _unit_claims(
    unit: object, text: str, support_ids: Sequence[str]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    claims = getattr(unit, "claims", ())
    if claims:
        return tuple(
            (str(claim.text), tuple(str(sid) for sid in claim.cited_support_ids if sid))
            for claim in claims
            if getattr(claim, "text", "").strip()
        )
    return ((text, tuple(support_ids)),) if text.strip() else ()


def _extract_place_keys(text: str, place_resolver: Any | None = None) -> set[str]:
    if place_resolver is not None:
        try:
            resolved = place_resolver.resolve(text).entities
        except Exception:
            resolved = ()
        accepted_types = {
            "street",
            "lane",
            "boulevard",
            "prospect",
            "highway",
            "district",
            "neighborhood",
            "settlement",
            "village",
            "city",
        }
        resolved_places = {
            unicodedata.normalize("NFKC", entity.canonical_name).casefold().replace("ё", "е")
            for entity in resolved
            if entity.kind == "place"
            and entity.object_type in accepted_types
            and entity.canonical_name
        }
        if resolved_places:
            return resolved_places

    matched_places: set[str] = set()
    for match in _STREET_RE.finditer(text):
        place = match.group(1).casefold().replace("ё", "е")
        place = re.sub(r"(?:ого|ому|ой|ая|ое|ые|ым|ем|ом|и|ы|а|у|е)$", "", place)
        if place:
            matched_places.add(place)
    return matched_places


def _resolved_entities(text: str, place_resolver: Any | None) -> tuple[Any, ...]:
    if place_resolver is None or not text.strip():
        return ()
    try:
        entities = tuple(place_resolver.resolve(text).entities)
    except Exception:
        return ()
    commercial_lookup = getattr(place_resolver, "commercial_name_mentions", None)
    if callable(commercial_lookup):
        try:
            entities += tuple(commercial_lookup(text))
        except Exception:
            logger.debug("Commercial landmark lookup failed", exc_info=True)
    return entities


class _DiagnosisPlaceResolver:
    """Memoize exact resolver inputs for one article-quality diagnosis only."""

    def __init__(self, resolver: Any) -> None:
        self._resolver = resolver
        self._resolved: dict[str, Any] = {}

    def resolve(self, text: str) -> Any:
        if text not in self._resolved:
            self._resolved[text] = self._resolver.resolve(text)
        return self._resolved[text]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolver, name)


def _entity_text_spans(text: str, entity: Any) -> tuple[tuple[int, int], ...]:
    """Find profile-resolved mentions in reader prose, allowing inflectional endings."""
    terms = tuple(
        dict.fromkeys(
            value.strip()
            for value in (
                getattr(entity, "matched_text", ""),
                getattr(entity, "canonical_name", ""),
            )
            if isinstance(value, str) and value.strip()
        )
    )
    spans: set[tuple[int, int]] = set()
    for term in terms:
        tokens = re.split(r"\s+", term)
        body_tokens = [re.escape(token) for token in tokens]
        terminal = tokens[-1] if tokens else ""
        if terminal.endswith("а") and "-" not in terminal:
            body_tokens[-1] = re.escape(terminal[:-1]) + r"(?:а|ы|и|е|у|ой|ою|ам|ами|ах)"
        elif terminal.endswith("я") and "-" not in terminal:
            body_tokens[-1] = re.escape(terminal[:-1]) + r"(?:я|и|е|ю|ей|ям|ями|ях)"
        body = r"\s*".join(body_tokens)
        if body and terminal[-1:].isalnum() and not terminal.endswith(("а", "я")):
            body += r"\w*"
        pattern = re.compile(r"(?<!\w)" + body + r"(?!\w)", re.IGNORECASE)
        spans.update((match.start(), match.end()) for match in pattern.finditer(text))
    return tuple(sorted(spans))


def _span_is_quoted_name(text: str, span: tuple[int, int]) -> bool:
    start, end = span
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    return any(
        before.endswith(opening) and after.startswith(closing)
        for opening, closing in (("«", "»"), ("“", "”"), ('"', '"'), ("„", "“"))
    )


def _quote_prefix_for_content_span(text: str, span: tuple[int, int], width: int = 48) -> str:
    for quote_match in _QUOTE_RE.finditer(text):
        if quote_match.span(1) == span:
            return text[max(0, quote_match.start() - width) : quote_match.start()]
    return text[max(0, span[0] - width) : span[0]]


def _span_is_inside_quote_content(text: str, span: tuple[int, int]) -> bool:
    start, end = span
    return any(
        quote_start <= start and end <= quote_end
        for quote_start, quote_end in (match.span(1) for match in _QUOTE_RE.finditer(text))
    )


def _entity_position(text: str, entity: Any) -> int | None:
    spans = _entity_text_spans(text, entity)
    return min((start for start, _end in spans), default=None)


def _safe_sentence_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Return source offsets for sentences produced by the article-safe splitter."""
    spans: list[tuple[int, int]] = []
    search_from = 0
    for sentence in _split_sentences_safe(text):
        start = text.find(sentence, search_from)
        if start < 0:
            continue
        end = start + len(sentence)
        spans.append((start, end))
        search_from = end
    return tuple(spans)


def _entity_has_specific_area(entity: Any, place_resolver: Any) -> bool:
    if getattr(entity, "confidence", "") != "high":
        return False
    if getattr(entity, "kind", "") == "area":
        return bool(place_resolver.geographic_area_group_keys(entity))
    if getattr(entity, "kind", "") != "place" or getattr(entity, "object_type", "") == "city":
        return False
    return bool(place_resolver.geographic_area_group_keys(entity))


def _bare_plus7_brand_spans(text: str, entity_id: str) -> tuple[tuple[int, int], ...]:
    """Recognize the edition-profile's +7 provider shorthand only in internet copy."""
    if entity_id != "plus7telecom" or not _CONNECTIVITY_CONTEXT_RE.search(text):
        return ()
    return tuple(
        (match.start(), match.end())
        for match in re.finditer(r"(?<![\w+])\+7(?![\w\d])", text, re.IGNORECASE)
    )


def _supported_provider_mentions(
    text: str,
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
    place_resolver: Any | None,
) -> tuple[tuple[str, tuple[int, int]], ...]:
    """Find provider-name spans grounded in this paragraph's cited supports."""
    if place_resolver is None:
        return ()
    providers_by_id: dict[str, Any] = {}
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if support is None:
            continue
        source_text = " ".join((support.text, support.source_text)).strip()
        for entity in _resolved_entities(source_text, place_resolver):
            if entity.kind == "provider":
                providers_by_id.setdefault(entity.entity_id, entity)

    prose_providers = {
        entity.entity_id: entity
        for entity in _resolved_entities(text, place_resolver)
        if entity.kind == "provider"
    }
    mentions: set[tuple[str, tuple[int, int]]] = set()
    for entity_id, source_entity in providers_by_id.items():
        entity = prose_providers.get(entity_id, source_entity)
        spans = set(_entity_text_spans(text, entity))
        spans.update(_bare_plus7_brand_spans(text, entity_id))
        mentions.update((entity_id, span) for span in spans)
    return tuple(sorted(mentions))


def _supported_commercial_landmark_mentions(
    text: str,
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
    place_resolver: Any | None,
) -> tuple[tuple[str, tuple[int, int]], ...]:
    """Find profile commercial-name spans grounded in eligible cited supports."""
    if place_resolver is None:
        return ()
    commercial_lookup = getattr(place_resolver, "commercial_name_mentions", None)
    if not callable(commercial_lookup):
        return ()

    supported_entities: dict[str, Any] = {}
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if (
            support is None
            or support.publication_use != "PUBLISH"
            or support.evidence_kind == "resident_question"
        ):
            continue
        source_text = " ".join((support.text, support.source_text)).strip()
        if not source_text:
            continue
        try:
            for entity in commercial_lookup(source_text):
                entity_id = getattr(entity, "entity_id", "")
                if entity_id and getattr(entity, "object_type", "") == "landmark":
                    supported_entities.setdefault(entity_id, entity)
        except Exception:
            logger.debug("Commercial support lookup failed", exc_info=True)
            continue

    if not supported_entities:
        return ()
    try:
        prose_entities = tuple(commercial_lookup(text))
    except Exception:
        return ()

    prose_entities_by_id = {
        entity.entity_id: entity
        for entity in prose_entities
        if getattr(entity, "object_type", "") == "landmark"
    }
    mentions: set[tuple[str, tuple[int, int]]] = set()
    for entity_id, source_entity in supported_entities.items():
        entity = prose_entities_by_id.get(entity_id, source_entity)
        mentions.update((entity_id, span) for span in _entity_text_spans(text, entity))
    return tuple(sorted(mentions))


# Closed roots of municipal utility company names. A root matches a declined or
# plural prose form of the cited name ("Теплосетях" for "Теплосеть"), while a
# lowercase common noun never matches because the prose word must be capitalized.
_UTILITY_ORGANIZATION_ROOTS: tuple[str, ...] = (
    "теплосет",
    "водоканал",
    "энергосбыт",
    "электросет",
    "газораспредел",
    "облэнерго",
)
_UTILITY_ORGANIZATION_TOKEN_RE = re.compile(r"(?<![\w-])[А-ЯЁІЇЄҐA-Z][А-Яа-яЁёІіЇїЄєҐґA-Za-z-]*")


# Acronyms of power grid companies (РЭС, БГРЭС). They match only as whole
# capitalized tokens, optionally with a Russian case ending, so they never match
# inside longer words.
_UTILITY_ORGANIZATION_ACRONYMS: tuple[str, ...] = ("бгрэс", "рэс")
_UTILITY_ACRONYM_ENDINGS: tuple[str, ...] = ("", "а", "у", "е", "ы", "ом")


def _utility_organization_root(word: str) -> str | None:
    folded = unicodedata.normalize("NFKC", word).casefold().replace("ё", "е")
    for acronym in _UTILITY_ORGANIZATION_ACRONYMS:
        if folded.startswith(acronym) and folded[len(acronym) :] in _UTILITY_ACRONYM_ENDINGS:
            return acronym
    return next((root for root in _UTILITY_ORGANIZATION_ROOTS if root in folded), None)


def utility_organization_name_spans(
    text: str,
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
) -> tuple[tuple[str, str, tuple[int, int], bool], ...]:
    """Return unquoted prose mentions of utility organizations named in cited supports.

    Each item is ``(root, prose_word, span, exact)``. ``exact`` means the prose word
    is spelled exactly as a cited source word, so it may be wrapped in typographic
    quotes without changing its form. A declined or plural form is returned with
    ``exact=False``; it is repaired by the editor, never by inflecting the name here.
    Direct speech is never a name mention.
    """
    source_words: dict[str, set[str]] = {}
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if (
            support is None
            or support.publication_use != "PUBLISH"
            or support.evidence_kind == "resident_question"
        ):
            continue
        for source_text in (support.text or "", support.source_text or ""):
            for match in _UTILITY_ORGANIZATION_TOKEN_RE.finditer(source_text):
                root_name = _utility_organization_root(match.group(0))
                if root_name is not None:
                    source_words.setdefault(root_name, set()).add(match.group(0))
    if not source_words:
        return ()
    mentions: list[tuple[str, str, tuple[int, int], bool]] = []
    for match in _UTILITY_ORGANIZATION_TOKEN_RE.finditer(text):
        word = match.group(0)
        root_name = _utility_organization_root(word)
        if root_name is None or root_name not in source_words:
            continue
        span = match.span()
        if _span_is_quoted_name(text, span) or _span_is_inside_quote_content(text, span):
            continue
        mentions.append((root_name, word, span, word in source_words[root_name]))
    return tuple(mentions)


def supported_organization_name_mentions(
    text: str,
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
    place_resolver: Any | None,
) -> tuple[tuple[str, tuple[int, int]], ...]:
    """Return exact prose spans for organization names grounded in cited supports.

    Profile provider/commercial matches need the same entity in an eligible
    cited support. Explicit organization syntax can also ground an unfamiliar
    name from a single eligible support when the source contains that exact
    name; a bare capitalized word is never enough.
    """
    eligible_texts: list[str] = []
    eligible_support_ids: list[str] = []
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if (
            support is None
            or support.publication_use != "PUBLISH"
            or support.evidence_kind == "resident_question"
        ):
            continue
        source_text = " ".join((support.text, support.source_text)).strip()
        if source_text:
            eligible_texts.append(source_text)
            eligible_support_ids.append(support_id)

    mentions = set(
        _supported_provider_mentions(
            text,
            eligible_support_ids,
            context,
            place_resolver,
        )
    )
    mentions.update(
        _supported_commercial_landmark_mentions(
            text,
            support_ids,
            context,
            place_resolver,
        )
    )

    for quote_match in _QUOTE_RE.finditer(text):
        prefix = text[max(0, quote_match.start() - 72) : quote_match.start()]
        if not _QUOTED_ORGANIZATION_CUE_RE.search(prefix):
            continue
        name = quote_match.group(1)
        if _source_contains_quoted_name(name, eligible_texts):
            normalized = re.sub(
                r"\s+",
                " ",
                unicodedata.normalize("NFKC", name).casefold().replace("ё", "е").strip(),
            )
            mentions.add((f"organization:{normalized}", quote_match.span(1)))

    # Unquoted syntax needs an explicit business-class cue, title case in the
    # prose, and exact source support. Ambiguous standalone capitalized words
    # therefore remain untouched.
    for match in _UNQUOTED_ORGANIZATION_CUE_RE.finditer(text):
        name = match.group("name").strip()
        if name and _source_contains_quoted_name(name, eligible_texts):
            normalized = re.sub(
                r"\s+",
                " ",
                unicodedata.normalize("NFKC", name).casefold().replace("ё", "е").strip(),
            )
            mentions.add((f"organization:{normalized}", match.span("name")))

    for root_name, _word, span, exact in utility_organization_name_spans(
        text, support_ids, context
    ):
        if exact:
            mentions.add((f"organization:{root_name}", span))

    return tuple(sorted(mentions, key=lambda item: (item[1][0], item[1][1], item[0])))


def _profile_entity_is_a_proper_name(entity: Any) -> bool:
    """Return whether the edition profile resolved a high-confidence named entity."""
    kind = getattr(entity, "kind", "")
    if kind == "provider":
        return getattr(entity, "confidence", "") == "high"
    if kind == "area":
        return getattr(entity, "confidence", "") == "high"
    return (
        kind == "place"
        and getattr(entity, "confidence", "") == "high"
        and bool(getattr(entity, "object_type", ""))
        and getattr(entity, "object_type", "") != "city"
    )


def _source_contains_quoted_name(quoted_text: str, source_texts: Sequence[str]) -> bool:
    """Require the exact short name to occur in cited source text for syntax matches."""
    normalized_name = re.sub(
        r"\s+",
        " ",
        unicodedata.normalize("NFKC", quoted_text).casefold().replace("ё", "е").strip(),
    )
    if not normalized_name or len(normalized_name) > 80 or len(normalized_name.split()) > 6:
        return False
    name_pattern = re.compile(r"(?<!\w)" + re.escape(normalized_name) + r"(?!\w)")
    return any(
        name_pattern.search(
            re.sub(
                r"\s+",
                " ",
                unicodedata.normalize("NFKC", source_text).casefold().replace("ё", "е"),
            )
        )
        for source_text in source_texts
        if source_text
    )


def _provider_quote_has_adjacent_service_syntax(text: str, quote_match: re.Match[str]) -> bool:
    """Recognize a cited provider name in explicit nearby service syntax only."""
    prefix = text[max(0, quote_match.start() - 56) : quote_match.start()]
    suffix = text[quote_match.end() : min(len(text), quote_match.end() + 72)]
    if _QUOTED_PROVIDER_SERVICE_CUE_RE.search(prefix):
        return True
    if _QUOTED_PROVIDER_SERVICE_AFTER_RE.search(suffix):
        return True
    # Local usage such as «на „Фениксе“» or «от „Миранды“» names the
    # provider in a service construction. The exact profile match and cited
    # support are still required by the caller.
    return bool(_QUOTED_PROVIDER_USAGE_PREPOSITION_RE.search(prefix))


_NAME_LIST_GAP_RE = re.compile(r"\s*(?:[,;]\s*(?:(?:и|или)\s*)?|(?:и|или)\s+)", re.IGNORECASE)
_NAME_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ0-9]+")


def _name_word_stems(text: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return tuple(stem_word(word) for word in _NAME_WORD_RE.findall(normalized))


def _source_contains_quoted_name_forms(quoted_text: str, source_texts: Sequence[str]) -> bool:
    """Match a short quoted name in any inflection of a cited source phrase.

    Writers decline place names («Зирочки Дом» for source «Зирочка Дом»). Each word
    must share a stem with the aligned source word, so only the grammatical form may
    differ; a different word never matches.
    """
    wanted = _name_word_stems(quoted_text)
    if not wanted or len(wanted) > 6 or len(quoted_text) > 80:
        return False
    # Place and business names are title-cased; lowercase quoted speech is never a name.
    if not all(word[:1].isupper() for word in _NAME_WORD_RE.findall(quoted_text)):
        return False
    for source_text in source_texts:
        if not source_text:
            continue
        source = _name_word_stems(source_text)
        for start in range(len(source) - len(wanted) + 1):
            if source[start : start + len(wanted)] == wanted:
                return True
    return False


def _supported_place_list_name_spans(
    text: str,
    cited_texts: Sequence[str],
) -> set[tuple[int, int]]:
    """Quoted place names listed after a place preposition, grounded in cited sources.

    AGENTS §0.6: supported place names in typographic quotes are not direct speech.
    A run is at least two quotes that each match a cited name in any inflection,
    joined only by list punctuation and introduced by a place preposition
    («возле», «на», «в»…). A lone quote or an unmatched quote stays countable speech.
    """
    spans: set[tuple[int, int]] = set()
    run: list[re.Match[str]] = []

    def close_run() -> None:
        if len(run) >= 2:
            spans.update(match.span(1) for match in run)

    for quote_match in _QUOTE_RE.finditer(text):
        is_name = _source_contains_quoted_name_forms(quote_match.group(1), cited_texts)
        if (
            run
            and is_name
            and _NAME_LIST_GAP_RE.fullmatch(text[run[-1].end() : quote_match.start()])
        ):
            run.append(quote_match)
            continue
        close_run()
        run = []
        prefix = text[max(0, quote_match.start() - 48) : quote_match.start()]
        if is_name and _QUOTED_PLACE_CUE_RE.search(prefix):
            run = [quote_match]
    close_run()
    return spans


def _supported_non_speech_name_quote_spans(
    text: str,
    support_ids: Sequence[str],
    context: ArticleEditorialContext,
    place_resolver: Any | None,
) -> tuple[tuple[int, int], ...]:
    """Find quoted names grounded as entities, while leaving supported speech countable.

    A quote is excluded only when the same high-confidence profile entity is cited and
    resolved in prose with an adjacent name/location cue, or the cited source contains
    the exact short name and prose gives it clear business/organization syntax (including
    a contiguous named-place list or an explicit rename target). Source support or entity
    resolution alone never reclassifies quoted wording as a name.
    """
    cited_texts: list[str] = []
    cited_entities: dict[tuple[str, str], Any] = {}
    for support_id in support_ids:
        support = context.support_by_id.get(support_id)
        if support is None:
            continue
        source_text = " ".join((support.text, support.source_text)).strip()
        if not source_text:
            continue
        cited_texts.append(source_text)
        for entity in _resolved_entities(source_text, place_resolver):
            if _profile_entity_is_a_proper_name(entity):
                cited_entities.setdefault((entity.kind, entity.entity_id), entity)

    prose_entities = {
        (entity.kind, entity.entity_id): entity
        for entity in _resolved_entities(text, place_resolver)
        if _profile_entity_is_a_proper_name(entity)
    }
    supported_profile_ids = cited_entities.keys() & prose_entities.keys()
    profile_name_spans: set[tuple[int, int]] = set()
    for entity_id in supported_profile_ids:
        entity = prose_entities[entity_id]
        for span in _entity_text_spans(text, entity):
            if not _span_is_quoted_name(text, span):
                continue
            prefix = _quote_prefix_for_content_span(text, span)
            name_cue_match = _QUOTED_NAME_CUE_RE.search(prefix)
            place_cue_match = _QUOTED_PLACE_CUE_RE.search(prefix)
            has_name_cue = name_cue_match is not None and name_cue_match.end() == len(prefix)
            has_place_cue = getattr(entity, "kind", "") in {"place", "area"} and (
                place_cue_match is not None and place_cue_match.end() == len(prefix)
            )
            if has_name_cue or has_place_cue:
                profile_name_spans.add(span)

    for organization_id, span in supported_organization_name_mentions(
        text,
        support_ids,
        context,
        place_resolver,
    ):
        if not _span_is_quoted_name(text, span):
            continue
        prefix = _quote_prefix_for_content_span(text, span)
        has_name_cue = bool(_QUOTED_ORGANIZATION_CUE_RE.search(prefix))
        has_landmark_location_cue = organization_id.startswith("landmark:") and bool(
            _QUOTED_PLACE_CUE_RE.search(prefix)
        )
        if has_name_cue or has_landmark_location_cue:
            profile_name_spans.add(span)

    # Provider names also appear naturally as «на Фениксе», «от Миранды» or
    # «оптоволокно „Миранда“». These are names only when the high-confidence
    # cited profile match above is exact and nearby syntax identifies a
    # provider/service use; quoted speech remains countable by default.
    provider_ids = {entity_id for kind, entity_id in cited_entities if kind == "provider"}
    for quote_match in _QUOTE_RE.finditer(text):
        span = quote_match.span(1)
        if any(
            span in _entity_text_spans(text, cited_entities[("provider", entity_id)])
            for entity_id in provider_ids
        ) and _provider_quote_has_adjacent_service_syntax(text, quote_match):
            profile_name_spans.add(span)

    syntax_name_spans: set[tuple[int, int]] = set()
    previous_syntax_name_quote_end: int | None = None
    for quote_match in _QUOTE_RE.finditer(text):
        span = quote_match.span(1)
        if span in profile_name_spans:
            # Profile resolution alone can also match a place mentioned in speech;
            # only explicit name syntax may start an unprofiled adjacent-name list.
            previous_syntax_name_quote_end = None
            continue
        prefix = text[max(0, quote_match.start() - 48) : quote_match.start()]
        cue_match = _QUOTED_NAME_CUE_RE.search(prefix)
        has_immediate_name_cue = cue_match is not None and cue_match.end() == len(prefix)
        rename_cue_match = _QUOTED_RENAMED_NAME_CUE_RE.search(prefix)
        has_immediate_rename_cue = rename_cue_match is not None and rename_cue_match.end() == len(
            prefix
        )
        is_adjacent_name_list_item = previous_syntax_name_quote_end is not None and bool(
            re.fullmatch(
                r"\s*(?:,\s*(?:и\s+|или\s+)?|и\s+|или\s+|/\s*)",
                text[previous_syntax_name_quote_end : quote_match.start()],
                re.IGNORECASE,
            )
        )
        is_supported_named_list_item = (
            has_immediate_name_cue or has_immediate_rename_cue or is_adjacent_name_list_item
        ) and _source_contains_quoted_name(quote_match.group(1), cited_texts)
        if is_supported_named_list_item:
            syntax_name_spans.add(span)
            previous_syntax_name_quote_end = quote_match.end()
        else:
            previous_syntax_name_quote_end = None

    place_list_spans = _supported_place_list_name_spans(text, cited_texts)
    return tuple(sorted(profile_name_spans | syntax_name_spans | place_list_spans))


def _direct_quote_count(
    text: str,
    supported_name_spans: Sequence[tuple[int, int]] = (),
) -> int:
    """Count quoted speech, excluding only grounded typographic names."""
    name_spans = set(supported_name_spans)
    return sum(1 for match in _QUOTE_RE.finditer(text) if match.span(1) not in name_spans)


@dataclass(frozen=True)
class _DirectSpeechSpan:
    full_span: tuple[int, int]
    content_span: tuple[int, int]
    quote_type: tuple[str, str]
    content: str


def _direct_speech_spans(
    text: str,
    supported_name_spans: Sequence[tuple[int, int]] = (),
) -> tuple[_DirectSpeechSpan, ...]:
    """Return well-paired direct-speech quotes, excluding supported names."""
    name_spans = set(supported_name_spans)
    spans: list[_DirectSpeechSpan] = []
    for match in _DIRECT_QUOTE_SPAN_RE.finditer(text):
        opening = match.group("opening")
        closing = match.group("closing")
        content_span = match.span("text")
        if _DIRECT_QUOTE_PAIRS.get(opening) != closing or content_span in name_spans:
            continue
        spans.append(
            _DirectSpeechSpan(
                full_span=match.span(),
                content_span=content_span,
                quote_type=(opening, closing),
                content=match.group("text"),
            )
        )
    return tuple(spans)


def _colloquial_author_spans(
    text: str,
    supported_name_spans: Sequence[tuple[int, int]] = (),
) -> tuple[tuple[int, int], ...]:
    """Find colloquial author wording while preserving names and direct quotes."""
    speech_spans = tuple(
        span.content_span for span in _direct_speech_spans(text, supported_name_spans)
    )
    name_spans = tuple(supported_name_spans)
    return tuple(
        match.span()
        for match in _COLLOQUIAL_AUTHOR_PROSE_RE.finditer(text)
        if not any(start <= match.start() and match.end() <= end for start, end in speech_spans)
        and not any(start <= match.start() and match.end() <= end for start, end in name_spans)
    )


def _has_consecutive_direct_speech_roll(
    text: str,
    supported_name_spans: Sequence[tuple[int, int]] = (),
) -> bool:
    """Detect adjacent speech spans joined only by list punctuation.

    A quote-count threshold is a separate, weaker heuristic.  This finding
    requires well-formed quote pairs and no intervening prose between at least
    two speech spans. Supported organization and place names are omitted before
    examining the spans.
    """
    spans = _direct_speech_spans(text, supported_name_spans)
    if len(spans) < 2:
        return False

    valid_quote_types = set(_DIRECT_QUOTE_PAIRS.items())
    run_length = 1
    for previous, current in zip(spans, spans[1:]):
        if (
            previous.quote_type not in valid_quote_types
            or current.quote_type not in valid_quote_types
        ):
            run_length = 1
            continue
        gap = text[previous.full_span[1] : current.full_span[0]]
        if _QUOTE_LIST_GAP_RE.fullmatch(gap):
            # Mixed valid typography is still direct speech.
            run_length += 1
            if run_length >= 2:
                return True
        else:
            run_length = 1
    return False


def _has_specific_source_area(texts: Sequence[str], place_resolver: Any | None) -> bool:
    return any(
        _entity_has_specific_area(entity, place_resolver)
        for text in texts
        for entity in _resolved_entities(text, place_resolver)
    ) or any(_has_explicit_source_location(text) for text in texts)


def _has_explicit_source_location(text: str) -> bool:
    """Recognize a named street/district without requiring a city profile."""
    generic_city_terms = {"город", "города", "городу", "городе", "городом", "city", "town"}
    has_named_street_or_district = any(
        match.group(1).casefold() not in generic_city_terms
        and not _UNSPECIFIED_LOCATION_WORD_RE.fullmatch(match.group(1))
        for match in _STREET_RE.finditer(text)
    )
    return has_named_street_or_district


def _has_unresolved_private_sector_location(text: str) -> bool:
    return bool(_PRIVATE_SECTOR_RE.search(text)) and not bool(
        _PRIVATE_SECTOR_LOCATION_UNCLEAR_RE.search(text)
    )


def _private_sector_note_precedes(draft: StructuredArticleDraft, paragraph: object) -> bool:
    """Return whether the article already clarified the district before this paragraph.

    The lead counts as the first unit in reading order. Only one note is placed per
    article (article-fidelity W6.3), so later unspecified mentions are not flagged again.
    """
    if UNSPECIFIED_DISTRICT_NOTE_RE.search(draft.lead):
        return True
    for section in draft.sections:
        for candidate in section.paragraphs:
            if candidate is paragraph:
                return False
            if UNSPECIFIED_DISTRICT_NOTE_RE.search(candidate.text):
                return True
    return False


def _effective_intervals_are_disjoint(first: ArticleSupport, second: ArticleSupport) -> bool:
    if not (
        first.effective_from
        and first.effective_until
        and second.effective_from
        and second.effective_until
    ):
        return False

    def normalize(value: dt.datetime) -> dt.datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.timezone.utc)
        return value.astimezone(dt.timezone.utc)

    first_start = normalize(first.effective_from)
    first_end = normalize(first.effective_until)
    second_start = normalize(second.effective_from)
    second_end = normalize(second.effective_until)
    if first_start >= first_end or second_start >= second_end:
        return False
    return first_end < second_start or second_end < first_start


def _has_shared_common_condition(
    text: str,
    observations: Sequence[tuple[str, str, str, ArticleSupport]],
    place_resolver: Any | None = None,
) -> bool:
    """Allow compact prose for one supported service state across many places.

    This is deliberately stricter than a narrative relation: every cited
    observation must agree on service and polarity, every observed place must
    appear in one sentence, and that sentence must state the condition once.
    """
    if not observations or ";" in text or len(_split_sentences_safe(text)) != 1:
        return False

    service_states = {(service, state) for service, _place, state, _support in observations}
    if len(service_states) != 1:
        return False
    service, state = next(iter(service_states))
    places = {place for _service, place, _state, _support in observations if place}
    mentioned_places = _extract_place_keys(text, place_resolver)
    if len(places) < 4 or places != mentioned_places:
        return False

    # If the source analysis has explicit effective intervals, require one
    # common overlap before describing the reports as a shared condition.
    # Missing intervals remain usable; disjoint known intervals do not.
    timed_intervals = [
        (support.effective_from, support.effective_until)
        for _service, _place, _state, support in observations
        if support.effective_from is not None and support.effective_until is not None
    ]
    if timed_intervals:
        latest_start = max(start for start, _end in timed_intervals)
        earliest_end = min(end for _start, end in timed_intervals)
        if latest_start >= earliest_end:
            return False

    lowered = text.casefold()
    # These negative words describe absence of a problem/report, or explicitly
    # deny an outage; they cannot establish a negative service state.
    if re.search(
        r"\b(?:нет\s+(?:проблем\w*|перебо\w*|подтвержден\w*|сведен\w*)|"
        r"не\s+(?:отключен\w*|пропал\w*|отсутств\w*|ограничен\w*))\b",
        lowered,
    ):
        return False
    # A common-state sentence must name the service and must not introduce an
    # unsupported contrast between places or time periods.
    service_markers = {
        "water": ("вод", "водоканал", "водовод", "насос"),
        "power": ("свет", "электр", "энерг", "напряж"),
        "connectivity": ("интернет", "связ", "провайдер", "роутер"),
        "heating_or_gas": ("газ", "отоплен"),
    }.get(service, ())
    if not service_markers or not any(marker in lowered for marker in service_markers):
        return False
    if re.search(
        r"\b(?:но|однако|тогда\s+как|в\s+то\s+время\s+как|при\s+этом|между\s+тем|"
        r"одни\b.{0,100}\bдругие)\b",
        lowered,
    ):
        return False
    if _state_polarity(text) != state:
        return False

    state_markers = (
        r"\bнет\b|\bотсутств\w*|\bограничен\w*|\bотключ\w*|\bпропал\w*|"
        r"\bне\s+(?:работ\w*|восстанов\w*|пода\w*|появил\w*|включил\w*)|"
        r"\bбез\s+(?:свет\w*|вод\w*|газ\w*|отоплен\w*|интернет\w*|связ\w*)"
        if state == "negative"
        else r"\bвосстанов\w*|\bпоявил\w*|\bподача\s+есть\b|\bработа\w*|"
        r"\bдоступн\w*|\bвключил\w*"
    )
    # Repeating «нет/работает/восстановили» after each address is still a
    # roster, even if commas replace semicolons.
    return len(re.findall(state_markers, lowered)) == 1


def _has_narrative_relation(
    text: str,
    observations: Sequence[tuple[str, str, str, ArticleSupport]],
    place_resolver: Any | None = None,
) -> bool:
    """Return true only when prose structure and its cited sources agree.

    A connector word is never sufficient by itself. Contrasts need the same
    service reported in different states at the named places. Progressions
    need the same service/place, different supported states, a progression
    phrase, and non-overlapping explicit effective intervals.
    """
    if _has_shared_common_condition(text, observations, place_resolver):
        return True

    lowered = text.casefold()
    contrast_marker = bool(
        re.search(
            r"(?:тогда\s+как|в\s+то\s+время\s+как|при\s+этом|в\s+отличие\s+от|"
            r"однако|между\s+тем|но|а)\s+(?:на|в|у)\b|"
            r"одни\b.{0,180}\bдругие\b",
            lowered,
        )
    )
    progression_cue = bool(
        re.search(
            r"\b(?:за\s+(?:(?:несколько|пару|\d+)\s+)?(?:час\w*|дн\w*)|"
            r"в\s+течение\s+(?:дня|нескольких\s+час\w*)|"
            r"через\s+несколько\s+час\w*)\b",
            lowered,
        )
        and re.search(r"\b(?:измен\w*|смен\w*|перемен\w*)\b", lowered)
    )
    if not contrast_marker and not progression_cue:
        return False

    mentioned_places = _extract_place_keys(text, place_resolver)
    if not mentioned_places:
        return False

    covered_support_ids: set[str] = set()
    for index, (first_service, first_place, first_state, first_support) in enumerate(observations):
        if first_place not in mentioned_places:
            continue
        for second_service, second_place, second_state, second_support in observations[index + 1 :]:
            if (
                first_support.support_id == second_support.support_id
                or first_service != second_service
                or first_state == second_state
            ):
                continue
            places_are_contrasted = (
                contrast_marker
                and first_place != second_place
                and second_place in mentioned_places
                and _cross_place_intervals_overlap_when_known(first_support, second_support)
                and _observations_share_verified_area(
                    first_place, first_support, second_place, second_support, place_resolver
                )
            )
            effective_progression = (
                progression_cue
                and first_place == second_place
                and _effective_intervals_are_disjoint(first_support, second_support)
            )
            if places_are_contrasted or effective_progression:
                covered_support_ids.update((first_support.support_id, second_support.support_id))

    relevant_support_ids = {observation[3].support_id for observation in observations}
    return bool(relevant_support_ids) and relevant_support_ids <= covered_support_ids


def _observations_share_verified_area(
    first_place: str,
    first_support: ArticleSupport,
    second_place: str,
    second_support: ArticleSupport,
    place_resolver: Any | None,
) -> bool:
    """Allow a local contrast only when both supported places share a profile area."""
    if place_resolver is None:
        return False
    first_areas = resolve_article_place_area_map(
        " ".join((first_support.text, first_support.source_text)), place_resolver
    ).get(first_place, frozenset())
    second_areas = resolve_article_place_area_map(
        " ".join((second_support.text, second_support.source_text)), place_resolver
    ).get(second_place, frozenset())
    return bool(first_areas & second_areas)


def _temporal_markers(text: str) -> set[str]:
    return {name for name, pattern in _TEMPORAL_MARKERS.items() if pattern.search(text)}


def _has_temporal_progression(first: str, second: str) -> bool:
    return any(
        frozenset((first_marker, second_marker)) in _TEMPORAL_VARIATION_PAIRS
        for first_marker in _temporal_markers(first)
        for second_marker in _temporal_markers(second)
    )


def _normalized_heading(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(re.sub(r"[^\w\s]", " ", normalized).split())


def _material_tokens(text: str) -> set[str]:
    ignored = {
        "это",
        "для",
        "что",
        "как",
        "или",
        "при",
        "после",
        "перед",
        "около",
        "сообщают",
        "сообщили",
        "жители",
        "житель",
        "городе",
        "города",
        "улице",
        "улица",
    }
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return {
        token
        for token in re.findall(r"[\w-]+", normalized)
        if len(token) >= 3 and token not in ignored
    }


_ATTRIBUTION_STEMS = frozenset(
    {"жител", "горож", "сообщ", "расск", "слова", "говор", "отмеч", "одна", "один", "друго"}
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")


def _sentence_stems(sentence: str) -> frozenset[str]:
    return frozenset(
        token[:5] for token in _material_tokens(sentence) if token[:5] not in _ATTRIBUTION_STEMS
    )


def _units_retell_same_sentence(first_text: str, later_text: str) -> bool:
    """True when a sentence of ``later_text`` restates one of ``first_text``.

    Stems ignore inflection and attribution wording; a different place, service,
    state, time progression or consequence keeps the sentence new.
    """
    first_sentences = [
        (sentence, _sentence_stems(sentence))
        for sentence in _SENTENCE_SPLIT_RE.split(first_text)
        if sentence.strip()
    ]
    for later_sentence in _SENTENCE_SPLIT_RE.split(later_text):
        later_stems = _sentence_stems(later_sentence)
        if len(later_stems) < 3:
            continue
        for first_sentence, first_stems in first_sentences:
            if len(first_stems) < 3:
                continue
            overlap = len(first_stems & later_stems) / min(len(first_stems), len(later_stems))
            if overlap >= 0.75 and not _sentences_differ_in_subject(first_sentence, later_sentence):
                return True
    return False


def _sentences_differ_in_subject(first: str, second: str) -> bool:
    first_service, first_place = _service_and_place(first)
    second_service, second_place = _service_and_place(second)
    first_state, second_state = _state_polarity(first), _state_polarity(second)
    return (
        bool(first_service and second_service and first_service != second_service)
        or bool(first_place and second_place and first_place != second_place)
        or bool(first_state and second_state and first_state != second_state)
        or bool(re.findall(r"\d+", first) != re.findall(r"\d+", second))
    )


def _claim_is_materially_new(first_text: str, second_text: str) -> bool:
    first_service, first_place = _service_and_place(first_text)
    second_service, second_place = _service_and_place(second_text)
    first_state, second_state = _state_polarity(first_text), _state_polarity(second_text)
    if first_service and second_service and first_service != second_service:
        return True
    if first_place and second_place and first_place != second_place:
        return True
    if first_state and second_state and first_state != second_state:
        return True
    if _has_temporal_progression(first_text, second_text):
        return True

    consequence_pattern = re.compile(
        r"(?:из-за\s+этого|поэтому|в\s+результате|в\s+итоге|чтобы|для\s+того\s+чтобы|"
        r"пришлось|что\s+позволило)\s+([^.!?]{3,140})",
        re.IGNORECASE,
    )
    first_consequence = consequence_pattern.search(first_text)
    second_consequence = consequence_pattern.search(second_text)
    if bool(first_consequence) != bool(second_consequence):
        return True
    if first_consequence and second_consequence:
        first_result = _material_tokens(first_consequence.group(1))
        second_result = _material_tokens(second_consequence.group(1))
        if first_result and second_result and first_result != second_result:
            return True

    first_tokens, second_tokens = _material_tokens(first_text), _material_tokens(second_text)
    if not first_tokens or not second_tokens:
        return False
    similarity = len(first_tokens & second_tokens) / len(first_tokens | second_tokens)
    return similarity < 0.68


def _supports_show_distinct_effective_times(
    first_ids: Sequence[str],
    second_ids: Sequence[str],
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> bool:
    first_supports = [
        context.support_by_id[sid]
        for sid in _citable_support_ids(first_ids, context, material_projection)
        if sid in context.support_by_id
    ]
    second_supports = [
        context.support_by_id[sid]
        for sid in _citable_support_ids(second_ids, context, material_projection)
        if sid in context.support_by_id
    ]
    first_timed = [s for s in first_supports if s.effective_from and s.effective_until]
    second_timed = [s for s in second_supports if s.effective_from and s.effective_until]
    return bool(first_timed and second_timed) and not any(
        _time_overlap(first, second) for first in first_timed for second in second_timed
    )


def _support_unit_index(draft: StructuredArticleDraft) -> dict[str, tuple[str, ...]]:
    by_support: dict[str, list[str]] = {}
    for sid in draft.title_support_ids:
        by_support.setdefault(sid, []).append("TITLE")
    for claim in draft.title_claims:
        for sid in claim.cited_support_ids:
            by_support.setdefault(sid, []).append("TITLE")
    for sid in draft.lead_support_ids:
        by_support.setdefault(sid, []).append("LEAD")
    for claim in draft.lead_claims:
        for sid in claim.cited_support_ids:
            by_support.setdefault(sid, []).append("LEAD")
    p_idx = 1
    for sec in draft.sections:
        for para in sec.paragraphs:
            unit_id = f"P{p_idx:03d}"
            for sid in _support_ids_for_unit(para):
                by_support.setdefault(sid, []).append(unit_id)
            for claim in para.claims:
                for sid in claim.cited_support_ids:
                    by_support.setdefault(sid, []).append(unit_id)
            p_idx += 1
    return {sid: tuple(ids) for sid, ids in by_support.items()}


def _time_overlap(first: ArticleSupport, second: ArticleSupport) -> bool:
    """Require explicit effective intervals; observed_at cannot create overlap."""
    if first.effective_from is None or first.effective_until is None:
        return False
    if second.effective_from is None or second.effective_until is None:
        return False

    def normalize(value: dt.datetime) -> dt.datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.timezone.utc)
        return value.astimezone(dt.timezone.utc)

    first_start, first_end = normalize(first.effective_from), normalize(first.effective_until)
    second_start, second_end = normalize(second.effective_from), normalize(second.effective_until)
    return max(first_start, second_start) <= min(first_end, second_end)


def _cross_place_intervals_overlap_when_known(
    first: ArticleSupport,
    second: ArticleSupport,
) -> bool:
    """Reject a simultaneous local contrast when both explicit intervals are disjoint."""
    first_has_interval = first.effective_from is not None and first.effective_until is not None
    second_has_interval = second.effective_from is not None and second.effective_until is not None
    return not (first_has_interval and second_has_interval) or _time_overlap(first, second)


# Word-start match: a bare "вод" substring also hits «проводами», «заводы», «по поводу».
_WATER_SERVICE_RE = re.compile(
    r"\bвод(?:а|ы|у|е|ой|ою|ичк\w*|опровод\w*|оснаб\w*|оканал\w*|овод\w*|ян\w*)?\b"
)


def _service_and_place(
    text: str,
    place_resolver: Any | None = None,
) -> tuple[str, str]:
    lowered = text.casefold()
    if _WATER_SERVICE_RE.search(lowered) or "насос" in lowered:
        service = "water"
    elif any(token in lowered for token in ("свет", "электр", "энерг", "напряж")):
        service = "power"
    elif any(token in lowered for token in ("интернет", "связ", "провайдер", "роутер")):
        service = "connectivity"
    elif any(token in lowered for token in ("газ", "отоплен")):
        service = "heating_or_gas"
    else:
        service = ""

    place_match = _STREET_RE.search(text)
    if not place_match:
        return service, ""
    if place_resolver is not None:
        resolver_inputs = [text]
        matched_name = place_match.group(1)
        stem = re.sub(
            r"(?:ого|ому|ой|ая|ое|ые|ым|ем|ом|и|ы|а|у|е)$",
            "",
            matched_name.casefold().replace("ё", "е"),
        )
        if stem != matched_name.casefold().replace("ё", "е"):
            for suffix in ("а", "я", "ая", "яя", "ый", "ий", "ой", "ська", "ская"):
                candidate_name = stem + suffix
                resolver_inputs.append(
                    text[: place_match.start(1)] + candidate_name + text[place_match.end(1) :]
                )
        try:
            resolved_places = {
                entity.canonical_name.casefold().replace("ё", "е")
                for resolver_input in resolver_inputs
                for entity in place_resolver.resolve(resolver_input).entities
                if entity.kind == "place"
                and entity.object_type in {"street", "lane", "boulevard", "prospect", "highway"}
                and entity.canonical_name
            }
        except Exception:
            resolved_places = set()
        if len(resolved_places) == 1:
            return service, next(iter(resolved_places))
        if len(resolved_places) > 1:
            # A sentence with multiple local places cannot establish that the
            # opposite reports concern the same service point.
            return service, ""

    place = place_match.group(1).casefold().replace("ё", "е")
    # A light stem makes «Садовой» and «Садовая» the same canonical street
    # without pretending to be a world geocoder.
    place = re.sub(r"(?:ого|ому|ой|ая|ое|ые|ым|ем|ом|и|ы|а|у|е)$", "", place)
    return service, place


def _state_polarity(text: str) -> str:
    lowered = text.casefold()
    # Remove negated positive verbs before looking for positive markers. This
    # keeps «не работает» and «не восстановили» in the negative bucket.
    positive_scan = re.sub(
        r"\bне\s+(?:работа\w*|восстанов\w*|появил\w*|включил\w*)",
        "",
        lowered,
    )
    positive = any(
        marker in positive_scan
        for marker in ("восстанов", "появил", "подача есть", "работает", "доступн", "включил")
    )
    negative = bool(re.search(r"\bнет(?:\W|$)", lowered)) or any(
        marker in lowered
        for marker in (
            "отсутств",
            "ограничен",
            "отключ",
            "пропал",
            "не работа",
            "не восстанов",
            "не пода",
        )
    )
    if positive and not negative:
        return "positive"
    if negative and not positive:
        return "negative"
    return ""


def _paragraph_story_ids(paragraph: object, context: ArticleEditorialContext) -> tuple[str, ...]:
    stories: list[str] = []
    for sid in _support_ids_for_unit(paragraph):
        support = context.support_by_id.get(sid)
        if support is None:
            continue
        story_id = _support_story_id(support)
        if story_id and story_id not in stories:
            stories.append(story_id)
    return tuple(stories)


def _patch_target_for_missing_story(
    draft: StructuredArticleDraft,
    plan: ArticleCoveragePlan,
    story_id: str,
) -> str:
    section = plan.section_for_story(story_id)
    if section is not None:
        for index, draft_section in enumerate(draft.sections, start=1):
            if draft_section.heading.casefold() == section.title.casefold():
                if draft_section.paragraphs:
                    prior = sum(len(s.paragraphs) for s in draft.sections[: index - 1])
                    return f"P{prior + 1:03d}"
    # Do not aim a missing-story repair at an unrelated paragraph or the lead.
    # Without an existing paragraph in the planned section there is no safe
    # targeted edit unit; finalization will keep this as a readiness diagnostic.
    return "ARTICLE"


def _diagnose_contradictions(
    draft: StructuredArticleDraft,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None = None,
    place_resolver: Any | None = None,
) -> list[ArticleReaderQualityFinding]:
    # Compare what the draft actually claims.  Conflicting raw reports are
    # publishable when the prose describes their local variation; source text
    # alone must never turn a correctly framed contrast into a rejection.
    claim_records: list[tuple[str, tuple[str, ...], str]] = []
    if draft.lead_claims:
        claim_records.extend(
            (claim.text, claim.cited_support_ids, "LEAD") for claim in draft.lead_claims
        )
    elif draft.lead:
        claim_records.append((draft.lead, draft.lead_support_ids, "LEAD"))
    p_idx = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            unit_id = f"P{p_idx:03d}"
            if paragraph.claims:
                claim_records.extend(
                    (claim.text, claim.cited_support_ids, unit_id) for claim in paragraph.claims
                )
            elif paragraph.text:
                claim_records.append((paragraph.text, paragraph.cited_support_ids, unit_id))
            p_idx += 1

    support_by_id = context.support_by_id
    unit_texts: dict[str, list[str]] = {}
    if draft.lead:
        unit_texts["LEAD"] = [draft.lead]
    p_idx = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            unit_texts.setdefault(f"P{p_idx:03d}", []).append(paragraph.text)
            p_idx += 1

    def has_explicit_temporal_difference(first: str, second: str) -> bool:
        first_markers = {
            marker for marker, pattern in _TEMPORAL_MARKERS.items() if pattern.search(first)
        }
        second_markers = {
            marker for marker, pattern in _TEMPORAL_MARKERS.items() if pattern.search(second)
        }
        return any(
            frozenset((first_marker, second_marker)) in _TEMPORAL_VARIATION_PAIRS
            for first_marker in first_markers
            for second_marker in second_markers
        )

    def explicitly_framed_variation(
        first_text: str,
        second_text: str,
        *unit_ids: str,
    ) -> bool:
        texts: list[str] = []
        for unit_id in unit_ids:
            texts.extend(unit_texts.get(unit_id, ()))
        text = " ".join(texts).casefold()
        explicit = re.search(
            r"(?:сведения\s+расходят|сообщени\w*\s+расходят|картина\s+неоднород|"
            r"одни\s+[^.]{0,100}\s+други|по\s+одним\s+сообщени|по\s+другим\s+сообщени|"
            r"разные\s+сообщени|сначала\s+[^.]{0,100}\s+(?:позже|затем))",
            text,
        )
        if explicit:
            return True
        if has_explicit_temporal_difference(first_text, second_text):
            return True
        # Connectors such as «тогда как» are useful evidence of a localized
        # contrast only when both claim atoms live in the same prose unit;
        # never let a transition elsewhere in a section excuse an unrelated
        # pair of opposite assertions.
        return len(set(unit_ids)) == 1 and bool(re.search(r"тогда\s+как|в\s+то\s+же\s+время", text))

    def distinguishes_finer_location(text: str) -> bool:
        # Street-level equality is insufficient when the prose names a house,
        # building, entrance, pump, line, or another supply point.  Those
        # reports can be a valid localized contrast even with overlapping
        # effective intervals.
        return bool(
            re.search(
                r"\b(?:друг(?:ом|их)|одн(?:ом|их)|соседн(?:ем|их)|разн(?:ых|ом))\s+"
                r"(?:дом\w*|здан\w*|подъезд\w*|квартир\w*|насос\w*|линий|лини\w*)|"
                r"\b(?:дом\w*\s*№?\s*\d+|насос\w*|линия\w*|подъезд\w*)\b",
                text.casefold(),
            )
        )

    def grounded_location_ids(text: str) -> set[tuple[str, str]]:
        locations: set[tuple[str, str]] = set()
        for match in _LOCATION_ID_RE.finditer(text):
            raw_kind = match.group("kind").casefold().rstrip(".")
            if raw_kind.startswith(("дом", "д", "здан")):
                kind = "building"
            elif raw_kind.startswith("подъезд"):
                kind = "entrance"
            elif raw_kind.startswith("квартир"):
                kind = "apartment"
            elif raw_kind.startswith("насос"):
                kind = "pump"
            elif raw_kind.startswith("лини"):
                kind = "line"
            else:
                kind = "branch"
            locations.add((kind, match.group("value").casefold().replace("ё", "е")))
        return locations

    def has_grounded_location_difference(
        first_text: str,
        second_text: str,
        first_supports: Sequence[ArticleSupport],
        second_supports: Sequence[ArticleSupport],
    ) -> bool:
        if not (
            distinguishes_finer_location(first_text) or distinguishes_finer_location(second_text)
        ):
            return False

        def source_location_ids(supports: Sequence[ArticleSupport]) -> set[tuple[str, str]]:
            return grounded_location_ids(
                " ".join(f"{support.text} {support.source_text}" for support in supports)
            )

        first_grounded = grounded_location_ids(first_text) & source_location_ids(first_supports)
        second_grounded = grounded_location_ids(second_text) & source_location_ids(second_supports)
        return any(
            first_kind == second_kind and first_value != second_value
            for first_kind, first_value in first_grounded
            for second_kind, second_value in second_grounded
        )

    findings: list[ArticleReaderQualityFinding] = []
    seen_contradictions: set[tuple[frozenset[str], str, str]] = set()
    for index, (first_text, first_ids, first_unit) in enumerate(claim_records):
        first_service, first_place = _service_and_place(first_text, place_resolver)
        first_state = _state_polarity(first_text)
        if not first_service or not first_place or not first_state:
            continue
        first_supports = [
            support_by_id[sid]
            for sid in first_ids
            if sid in support_by_id
            and support_by_id[sid].publication_use == "PUBLISH"
            and support_by_id[sid].evidence_kind != "resident_question"
            and _projected_support_is_citable(sid, context, material_projection)
        ]
        for second_text, second_ids, second_unit in claim_records[index + 1 :]:
            second_service, second_place = _service_and_place(second_text, place_resolver)
            second_state = _state_polarity(second_text)
            if (
                first_service != second_service
                or first_place != second_place
                or first_state == second_state
                or not second_state
            ):
                continue
            if explicitly_framed_variation(first_text, second_text, first_unit, second_unit):
                continue
            second_supports = [
                support_by_id[sid]
                for sid in second_ids
                if sid in support_by_id
                and support_by_id[sid].publication_use == "PUBLISH"
                and support_by_id[sid].evidence_kind != "resident_question"
                and _projected_support_is_citable(sid, context, material_projection)
            ]
            if not any(
                _time_overlap(first_support, second_support)
                for first_support in first_supports
                for second_support in second_supports
            ):
                continue
            if has_grounded_location_difference(
                first_text, second_text, first_supports, second_supports
            ):
                continue
            support_ids = tuple(dict.fromkeys((*first_ids, *second_ids)))
            contradiction_key = (frozenset(support_ids), first_service, first_place)
            if contradiction_key in seen_contradictions:
                continue
            seen_contradictions.add(contradiction_key)
            findings.append(
                ArticleReaderQualityFinding(
                    code="CONTRADICTORY_SERVICE_STATE",
                    unit_id=first_unit
                    if first_unit.startswith(("P", "L", "T", "H"))
                    else second_unit,
                    message=(
                        "В тексте рядом оказались противоположные состояния одной услуги "
                        "в одном месте и в перекрывающийся период; передайте локальный контраст явно."
                    ),
                    support_ids=support_ids,
                    severity="blocking",
                )
            )
    return findings


def _diagnose_unframed_conflicting_accounts(
    draft: StructuredArticleDraft,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
    place_resolver: Any | None,
) -> tuple[ArticleReaderQualityFinding, ...]:
    """Repair-level: two opposite structured accounts stated together without a framing."""
    if place_resolver is None:
        return ()
    paragraphs: list[tuple[str, str, tuple[str, ...]]] = []
    paragraph_index = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            support_ids = _citable_support_ids(
                (
                    *_support_ids_for_unit(paragraph),
                    *(sid for claim in paragraph.claims for sid in claim.cited_support_ids),
                ),
                context,
                material_projection,
            )
            paragraphs.append((f"P{paragraph_index:03d}", paragraph.text, support_ids))
            paragraph_index += 1

    def hint_for(support_id: str) -> Any:
        support = context.support_by_id.get(support_id)
        return support.service_subject_hint if support is not None else None

    def source_items_for(support_id: str) -> frozenset[object]:
        # One speaker identity per support: the speaker key when known, else its messages.
        support = context.support_by_id.get(support_id)
        if support is None:
            return frozenset()
        if support.speaker_key:
            return frozenset({f"speaker:{support.speaker_key}"})
        return frozenset(f"item:{item_id}" for item_id in support.source_item_ids)

    def location_ids(text: str) -> frozenset[str]:
        return frozenset(
            entity.entity_id
            for entity in _resolved_entities(text, place_resolver)
            if entity.kind in ("area", "place") and entity.confidence == "high"
        )

    return tuple(
        ArticleReaderQualityFinding(
            code=finding.code,
            unit_id=finding.unit_id,
            message=finding.message,
            support_ids=finding.support_ids,
            severity="repair",
        )
        for finding in find_unframed_conflicting_accounts(
            paragraphs,
            hint_for=hint_for,
            source_items_for=source_items_for,
            location_ids=location_ids,
        )
    )


def _diagnose_theme_mismatched_sections(
    draft: StructuredArticleDraft,
    coverage_plan: ArticleCoveragePlan,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None,
) -> tuple[ArticleReaderQualityFinding, ...]:
    del coverage_plan  # Theme compatibility is resolved from paragraph citations, not Story totals.
    findings: list[ArticleReaderQualityFinding] = []
    paragraph_index = 1
    for section in draft.sections:
        heading_themes = _article_themes(section.heading, _ARTICLE_SECTION_THEME_PATTERNS)
        for paragraph in section.paragraphs:
            support_ids = _citable_support_ids(
                (
                    *_support_ids_for_unit(paragraph),
                    *(
                        support_id
                        for claim in paragraph.claims
                        for support_id in claim.cited_support_ids
                    ),
                ),
                context,
                material_projection,
            )
            if not support_ids:
                paragraph_index += 1
                continue

            themes_by_support_id: dict[str, set[str]] = {}
            for support_id in support_ids:
                themes = _projected_support_themes(
                    support_id,
                    context,
                    material_projection,
                )
                themes_by_support_id[support_id] = themes

            bridged_support_ids = _supported_theme_bridge_support_ids(
                paragraph,
                support_ids,
                themes_by_support_id,
                heading_themes,
                context,
                material_projection,
            )
            mismatched_support_ids = tuple(
                support_id
                for support_id in support_ids
                if heading_themes
                and themes_by_support_id[support_id]
                and not themes_by_support_id[support_id].intersection(heading_themes)
                and support_id not in bridged_support_ids
            )
            if mismatched_support_ids:
                findings.append(
                    ArticleReaderQualityFinding(
                        code="THEME_MISMATCHED_SECTION",
                        unit_id=f"P{paragraph_index:03d}",
                        message=(
                            "Абзац опирается на материал с известной темой, не совпадающей с "
                            "заголовком раздела; перенесите его или уточните композицию, сохранив "
                            "подтверждённые факты."
                        ),
                        support_ids=mismatched_support_ids,
                        severity="repair",
                    )
                )

            unclassified_support_ids = tuple(
                support_id for support_id in support_ids if not themes_by_support_id[support_id]
            )
            if unclassified_support_ids and heading_themes == {"connectivity"}:
                findings.append(
                    ArticleReaderQualityFinding(
                        code="UNCLASSIFIED_STORY_IN_CONNECTIVITY_SECTION",
                        unit_id=f"P{paragraph_index:03d}",
                        message=(
                            "В абзаце главы о связи нет известной тематической подсказки. "
                            "Оставьте неопределённую тему нейтрально размещённой; не исключайте "
                            "подтверждённое сообщение только из-за неясной классификации."
                        ),
                        support_ids=unclassified_support_ids,
                        severity="repair",
                    )
                )
            paragraph_index += 1
    return tuple(findings)


_STREET_MARKER_BEFORE_RE = re.compile(
    r"(?:ул\.|улиц\w*|проспект\w*|просп\.|пр-т|переул\w*|пер\.|бульвар\w*|б-р|"
    r"шоссе|площад\w*|пл\.)\s*$",
    re.IGNORECASE,
)


def _span_names_an_area(
    text: str,
    start: int,
    end: int,
    area_mention_spans: Sequence[tuple[int, int, Any]],
) -> bool:
    """The span is also an area name («микрорайон 8 Марта») with no street marker."""
    if _STREET_MARKER_BEFORE_RE.search(text[max(0, start - 16) : start]):
        return False
    return any(
        mention_start < end and start < mention_end
        for mention_start, mention_end, _ in area_mention_spans
    )


# Reader prose that names an area and a place as separate locations does not
# assign the place to that area. Each relation below is closed and adjacent:
# nothing but the conjunction, the second mention's own preposition and a
# street-type noun stands between the two mentions. A resolved area span may
# already include its preposition («на Горе»), so the preposition is optional.
_LOCATIVE_PREPOSITION = r"(?:(?:в|во|на|у|возле|около|под|за|рядом\s+с)\s+)?"
_LOCATION_TYPE_NOUN = (
    r"(?:(?:улиц|переул|проспект|бульвар|площад|микрорайон|район|пос[её]лк|квартал)\w*\s+)?"
)
# «в Лисках и на улице Пушкина», «на Горе, а также на улице Пушкина»
_COORDINATED_LOCATIVE_GAP_RE = re.compile(
    r"\s*,?\s*(?:и|или|либо|а\s+также|а\s+ещ[её])\s+" + _LOCATIVE_PREPOSITION + _LOCATION_TYPE_NOUN,
    re.IGNORECASE,
)
# «на Горе, в Колонии, на улице Пушкина»: one element of a comma list.
_LISTED_LOCATIVE_GAP_RE = re.compile(
    r"\s*,\s*" + _LOCATIVE_PREPOSITION + _LOCATION_TYPE_NOUN,
    re.IGNORECASE,
)
# «На Горе света нет, а на улице Пушкина дали»: the contrast opens the
# place's own clause. «а именно» and «а точнее» introduce an apposition.
_CONTRASTED_LOCATIVE_GAP_RE = re.compile(
    r",\s*(?:а(?!\s+(?:именно|точнее|конкретно)\b)|но|однако|зато|тогда\s+как|"
    r"в\s+то\s+же\s+время|между\s+тем|при\s+этом)\s+"
    + _LOCATIVE_PREPOSITION
    + _LOCATION_TYPE_NOUN
    + r"$",
    re.IGNORECASE,
)

# «от микрорайона 8 Марта до улицы Центральной»: two ends of a stretch.
_RANGE_START_BEFORE_RE = re.compile(r"\bот\s+" + _LOCATION_TYPE_NOUN + r"$", re.IGNORECASE)
_RANGE_GAP_RE = re.compile(r"\s*,?\s+(?:и\s+)?до\s+" + _LOCATION_TYPE_NOUN, re.IGNORECASE)
# «сдают квартиру на улице Горького, а семья ищет дом на АКЗ»: the contrast opens
# a clause with its own subject. Words that point back at the place («а это АКЗ»)
# or at the rest of its area («а остальной АКЗ») still assign it to that area.
_OWN_CLAUSE_CONTRAST_RE = re.compile(
    r",\s*(?:а|но|однако|зато|тогда\s+как|в\s+то\s+же\s+время|между\s+тем|при\s+этом)\s+"
    r"(?!(?:именно|точнее|конкретно|это|эт\w+|он[аои]?|там|тут|здесь|сам\w*|значит)\b)"
    r"(?!.*\b(?:остальн\w*|вс[её]|весь|вся|всю|всем|всей|всего|друг\w*|сосед\w*)\b)",
    re.IGNORECASE | re.DOTALL,
)


def _locations_reported_separately(
    text: str,
    *,
    place_span: tuple[int, int],
    area_mention: tuple[int, int, Any],
    sentence_start: int,
    area_mention_spans: Sequence[tuple[int, int, Any]],
    location_spans: Sequence[tuple[int, int]],
    place_resolver: Any,
) -> bool:
    """Whether the prose names the area and the place as separate locations."""
    area_start, area_end, area = area_mention
    place_start, place_end = place_span
    area_precedes = area_end <= place_start
    gap_start, gap_end = (area_end, place_start) if area_precedes else (place_end, area_start)
    if gap_start > gap_end:
        return False
    gap = text[gap_start:gap_end]
    if _COORDINATED_LOCATIVE_GAP_RE.fullmatch(gap):
        return True
    first_start = min(area_start, place_start)
    if _RANGE_GAP_RE.fullmatch(gap) and _RANGE_START_BEFORE_RE.search(
        text[sentence_start:first_start]
    ):
        return True
    gap_names_location = any(start < gap_end and gap_start < end for start, end in location_spans)
    if not gap_names_location and ":" not in gap and _CONTRASTED_LOCATIVE_GAP_RE.search(gap):
        return True
    if (
        not area_precedes
        and not gap_names_location
        and ":" not in gap
        and _OWN_CLAUSE_CONTRAST_RE.search(gap)
    ):
        return True
    if not area_precedes or not _LISTED_LOCATIVE_GAP_RE.fullmatch(gap):
        return False
    # A comma alone may introduce an apposition («На Горе, на улице ...»), so a
    # comma list counts only after two different areas have opened it.
    earlier_areas = [
        mention
        for mention in area_mention_spans
        if sentence_start <= mention[0] and mention[1] <= area_start
    ]
    if not earlier_areas:
        return False
    _previous_start, previous_end, previous_area = max(earlier_areas, key=lambda m: m[0])
    previous_gap = text[previous_end:area_start]
    if not (
        _LISTED_LOCATIVE_GAP_RE.fullmatch(previous_gap)
        or _COORDINATED_LOCATIVE_GAP_RE.fullmatch(previous_gap)
    ):
        return False
    # Two names in different views (municipal vs colloquial) may be one area
    # restated, i.e. an apposition; only a shared view proves two areas.
    previous_keys = place_resolver.geographic_area_group_keys(previous_area)
    area_keys = place_resolver.geographic_area_group_keys(area)
    shared_views = {key.split(":", 1)[0] for key in previous_keys} & {
        key.split(":", 1)[0] for key in area_keys
    }
    return bool(shared_views) and not (previous_keys & area_keys)


def _entity_display_name(entity: Any) -> str:
    """The profile alias the prose used («улице пушкина»), else the canonical name."""
    for value in (getattr(entity, "matched_text", ""), getattr(entity, "canonical_name", "")):
        if isinstance(value, str) and value.strip():
            return re.sub(r"^(?:в|во|на|у)\s+", "", value.strip(), flags=re.IGNORECASE)
    return ""


def _place_area_mismatch_entities(
    text: str,
    paragraph_entities: Sequence[Any],
    area_mention_spans: Sequence[tuple[int, int, Any]],
    place_resolver: Any,
    mismatched_pairs: list[tuple[Any, Any]] | None = None,
) -> list[Any]:
    """Return places/areas a paragraph assigns to a different area of the city.

    When ``mismatched_pairs`` is given, each finding's (place, area) pair is
    appended to it so the editor can be told which mention to fix.

    An area mention inside the place's own name («улице Морозова» vs the
    colloquial area «Морозова») is not a second location, and identifiers from
    different views (municipal vs colloquial) cannot by themselves prove two
    different physical areas.
    """
    mismatched_place_entities: list[Any] = []
    if area_mention_spans:
        sentence_spans = _safe_sentence_spans(text)
        location_spans = tuple(
            span
            for entity in paragraph_entities
            if getattr(entity, "kind", "") in {"place", "area"}
            for span in _entity_text_spans(text, entity)
        )
        for entity in paragraph_entities:
            if (
                entity.kind != "place"
                or entity.confidence != "high"
                or not place_resolver.geographic_area_group_keys(entity)
            ):
                continue
            place_area_keys = place_resolver.geographic_area_group_keys(entity)
            for place_start, place_end in _entity_text_spans(text, entity):
                if _span_names_an_area(text, place_start, place_end, area_mention_spans):
                    continue
                sentence_span = next(
                    (
                        (sentence_start, sentence_end)
                        for sentence_start, sentence_end in sentence_spans
                        if sentence_start <= place_start and place_end <= sentence_end
                    ),
                    None,
                )
                if sentence_span is None:
                    continue
                sentence_start, sentence_end = sentence_span
                sentence_areas = [
                    mention
                    for mention in area_mention_spans
                    if sentence_start <= mention[0]
                    and mention[1] <= sentence_end
                    # An area alias inside the place's own name is not a second place.
                    and (mention[1] <= place_start or mention[0] >= place_end)
                ]
                if not sentence_areas:
                    continue

                preceding_areas = [
                    mention for mention in sentence_areas if mention[1] <= place_start
                ]
                if preceding_areas:
                    nearest_area_start, area_end, nearest_area = max(
                        preceding_areas, key=lambda mention: mention[0]
                    )
                else:
                    nearest_area_start, area_end, nearest_area = min(
                        sentence_areas,
                        key=lambda mention: abs(mention[0] - place_start),
                    )
                separation_start = min(nearest_area_start, place_start)
                separation_end = max(area_end, place_end)
                if _EXPLICIT_SEPARATE_REPORT_RE.search(text[separation_start:separation_end]):
                    continue
                if _locations_reported_separately(
                    text,
                    place_span=(place_start, place_end),
                    area_mention=(nearest_area_start, area_end, nearest_area),
                    sentence_start=sentence_start,
                    area_mention_spans=sentence_areas,
                    location_spans=location_spans,
                    place_resolver=place_resolver,
                ):
                    continue
                nearest_area_keys = place_resolver.geographic_area_group_keys(nearest_area)
                # Municipal and colloquial identifiers are different views of
                # the city; disjoint keys across views prove no wrong area.
                shared_views = {key.split(":", 1)[0] for key in place_area_keys} & {
                    key.split(":", 1)[0] for key in nearest_area_keys
                }
                if _is_city_part_umbrella(place_resolver, nearest_area):
                    # A whole part of town («нижняя часть города») covers every
                    # district in it: only a different city part is a mismatch.
                    mismatched = _place_outside_area(entity, nearest_area, place_resolver)
                else:
                    mismatched = bool(shared_views) and not (place_area_keys & nearest_area_keys)
                if mismatched:
                    mismatched_place_entities.append(entity)
                    if mismatched_pairs is not None:
                        mismatched_pairs.append((entity, nearest_area))
                    break
        # A broad area label such as a profile-resolved "part of
        # the city" can become an unsupported umbrella for more
        # specific areas later in the same sentence. Keep this
        # relation narrow: two standalone area reports may be
        # contrasted in one sentence without being treated as an
        # assignment to a shared district.
        for umbrella_start, umbrella_end, umbrella_area in area_mention_spans:
            if not _AREA_UMBRELLA_TERM_RE.search(getattr(umbrella_area, "matched_text", "")):
                continue
            umbrella_sentence = next(
                (
                    (sentence_start, sentence_end)
                    for sentence_start, sentence_end in sentence_spans
                    if sentence_start <= umbrella_start and umbrella_end <= sentence_end
                ),
                None,
            )
            if umbrella_sentence is None:
                continue
            if not re.fullmatch(
                r"\s*(?:в|во|на|у)\s+",
                text[umbrella_sentence[0] : umbrella_start],
                re.IGNORECASE,
            ):
                continue
            umbrella_keys = place_resolver.geographic_area_group_keys(umbrella_area)
            for area_start, area_end, specific_area in area_mention_spans:
                if area_start <= umbrella_end:
                    continue
                if not (umbrella_sentence[0] <= area_start and area_end <= umbrella_sentence[1]):
                    continue
                if umbrella_keys & place_resolver.geographic_area_group_keys(specific_area):
                    continue
                umbrella_relation = text[umbrella_end:area_start]
                separator = re.search(r"[:—]", umbrella_relation)
                if separator is None:
                    continue
                introductory_prefix = umbrella_relation[: separator.start()].strip()
                if (
                    introductory_prefix
                    and introductory_prefix.casefold()
                    not in {"город", "города", "городу", "городе", "городом"}
                    and not _AREA_OVERVIEW_MARKER_RE.search(introductory_prefix)
                ):
                    continue
                if _AREA_EXPLICIT_CONTRAST_RE.search(umbrella_relation):
                    continue
                mismatched_place_entities.append(specific_area)
                if mismatched_pairs is not None:
                    mismatched_pairs.append((specific_area, umbrella_area))
                break
            if mismatched_place_entities:
                break
    return mismatched_place_entities


# A heading that announces "other areas" or the whole city is an umbrella,
# not a claim that every place in the section belongs to the named areas.
_HEADING_AREA_UMBRELLA_RE = re.compile(
    r"\b(?:друг\w*|остальн\w*|прочи\w*|разн\w+\s+(?:район\w*|част\w*)|"
    r"весь\s+город|всего\s+города|по\s+(?:всему\s+)?городу|окраин\w*|"
    r"и\s+не\s+только)\b",
    re.IGNORECASE,
)
# Idioms that contain an area alias without naming a place.
_HEADING_AREA_IDIOM_RE = re.compile(
    r"\bцентр\w*\s+(?:внимани\w*|событий|обсуждени\w*|спор\w*|скандал\w*)",
    re.IGNORECASE,
)


def _area_keys_in_view(resolver: Any, entity: Any, view: str) -> set[str]:
    return {
        key for key in resolver.geographic_area_group_keys(entity) if key.startswith(f"{view}:")
    }


def _is_city_part_umbrella(resolver: Any, area: Any) -> bool:
    check = getattr(resolver, "is_city_part_umbrella", None)
    return callable(check) and bool(check(area))


def _place_outside_area(place: Any, area: Any, resolver: Any) -> bool:
    """The profile proves that a place lies outside one named area.

    City parts (upland vs lower town) are compared first. A whole-city-part
    area is compared only by city part; a specific area is also compared by
    municipal committee. Missing profile knowledge never proves anything.
    """
    place_parts = resolver.city_part_ids(place)
    area_parts = resolver.city_part_ids(area)
    if place_parts and area_parts and not (place_parts & area_parts):
        return True
    if resolver.is_city_part_umbrella(area):
        return False
    place_municipal = _area_keys_in_view(resolver, place, "municipal")
    area_municipal = _area_keys_in_view(resolver, area, "municipal")
    return bool(place_municipal and area_municipal and not (place_municipal & area_municipal))


def _heading_area_entities(heading: str, resolver: Any) -> list[Any]:
    """High-confidence areas a heading names as proper nouns."""
    text = _HEADING_AREA_IDIOM_RE.sub(lambda match: " " * len(match.group(0)), heading)
    areas: list[Any] = []
    for entity in _resolved_entities(text, resolver):
        if entity.kind != "area" or entity.confidence != "high":
            continue
        if not (resolver.geographic_area_group_keys(entity) or resolver.city_part_ids(entity)):
            continue
        spans = _entity_text_spans(text, entity)
        # A lowercase single word ("горе", "коса") is a common noun, while a
        # multiword area phrase ("нагорной части города") names a part of town.
        if any(
            text[start:end][:1].isupper() or " " in text[start:end].strip() for start, end in spans
        ):
            areas.append(entity)
    return areas


def _heading_area_mismatch_places(
    section: Any,
    resolver: Any,
    *,
    kind: Literal["place", "area"] = "place",
) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """Return section paragraphs whose places the profile puts outside the heading areas.

    ``kind="place"`` checks streets and other places (HEADING_AREA_MISMATCH): a
    place is left alone when its own sentence names an area that covers it, so an
    explicit contrast ("на Горе, на улице ...") under a narrower heading is not a
    finding. ``kind="area"`` checks areas named in the prose (HEADING_AREA_SCOPE):
    an area is left alone when its own sentence also names an area of the heading,
    because that is a localized contrast («на Горе света нет, тогда как в Центре …»).
    """
    required = ("city_part_ids", "is_city_part_umbrella", "geographic_area_group_keys")
    if not all(callable(getattr(resolver, name, None)) for name in required):
        return (), ()
    heading = section.heading or ""
    if not heading.strip() or _HEADING_AREA_UMBRELLA_RE.search(heading):
        return (), ()
    heading_areas = _heading_area_entities(heading, resolver)
    if not heading_areas:
        return (), ()

    flagged_paragraphs: list[int] = []
    labels: dict[str, str] = {}
    for paragraph_index, paragraph in enumerate(section.paragraphs):
        text = paragraph.text or ""
        entities = _resolved_entities(text, resolver)
        paragraph_areas = [
            entity for entity in entities if entity.kind == "area" and entity.confidence == "high"
        ]
        sentence_spans = _safe_sentence_spans(text)
        paragraph_flagged = False
        for entity in entities:
            if entity.kind != kind:
                continue
            if kind == "area" and entity.confidence != "high":
                continue
            if (
                kind == "place"
                and entity.confidence != "high"
                and not resolver.city_part_ids(entity)
            ):
                continue
            if not all(_place_outside_area(entity, area, resolver) for area in heading_areas):
                continue
            spans = _entity_text_spans(text, entity)
            if not spans:
                continue
            labelled = False
            for start, end in spans:
                sentence = next(
                    (
                        (sentence_start, sentence_end)
                        for sentence_start, sentence_end in sentence_spans
                        if sentence_start <= start and end <= sentence_end
                    ),
                    None,
                )
                if sentence is None:
                    labelled = True
                    break
                for area in paragraph_areas:
                    if area is entity:
                        continue
                    if kind == "place":
                        # The place's own sentence names an area that covers it.
                        if _place_outside_area(entity, area, resolver):
                            continue
                    elif all(_place_outside_area(area, head, resolver) for head in heading_areas):
                        # The area's sentence must name an area of the heading (a contrast).
                        continue
                    if any(
                        sentence[0] <= area_start and area_end <= sentence[1]
                        for area_start, area_end in _entity_text_spans(text, area)
                    ):
                        labelled = True
                        break
                if labelled:
                    break
            if labelled:
                continue
            paragraph_flagged = True
            parts = ", ".join(
                name
                for name in (
                    resolver.city_part_name(part) for part in sorted(resolver.city_part_ids(entity))
                )
                if name
            )
            areas = ", ".join(
                sorted(
                    area.area_name
                    for area in entity.municipal_areas
                    if area.confidence == "high" and area.area_name
                )
            )
            where = "; ".join(value for value in (areas, parts) if value)
            label = article_place_label(entity)
            labels.setdefault(str(entity.entity_id), f"{label} ({where})" if where else label)
        if paragraph_flagged:
            flagged_paragraphs.append(paragraph_index)
    return tuple(flagged_paragraphs), tuple(labels.values())


def non_place_names_as_places(text: str, resolver: Any) -> tuple[str, ...]:
    """Return profile non-place names (a nickname or masked swear word) presented as places.

    Only the capitalized proper-noun form counts, never direct-quote content.
    Mid-sentence it reads as a name of a place or person in author prose; at
    the start of a sentence it counts only when listed with a profile place.
    """
    lookup = getattr(resolver, "non_place_name_spans", None)
    if not callable(lookup) or not text.strip():
        return ()
    spans = lookup(text)
    if not spans:
        return ()
    found: list[str] = []
    sentence_spans = _safe_sentence_spans(text)
    for start, end, name in spans:
        if _span_is_inside_quote_content(text, (start, end)):
            continue
        sentence = next(
            ((a, b) for a, b in sentence_spans if a <= start and end <= b),
            (0, len(text)),
        )
        prefix = text[sentence[0] : start]
        if re.search(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ0-9]", prefix):
            found.append(name)
            continue
        following = text[end : min(sentence[1], end + 40)]
        if re.match(r"\s*(?:,|и\b|та\b)", following, re.IGNORECASE) and any(
            entity.kind in {"place", "area"} and entity.confidence == "high"
            for entity in _resolved_entities(following, resolver)
        ):
            found.append(name)
    return tuple(dict.fromkeys(found))


_REVIEW_RELATIVE_TIME_RE = re.compile(
    r"\b(?:позавчера|вчера|сегодня|накануне|завтра|час назад|минут назад|годину тому|"
    r"\d+\s+(?:минут[ауы]?|час[аов]*|дней|дня|день|дни)\s+назад)\b",
    re.IGNORECASE,
)
_QUOTED_TEXT_RE = re.compile(r"«[^»]*»")


def _review_relative_time_words(text: str) -> tuple[str, ...]:
    """Relative day or interval words outside quotations; a review must date or drop them."""
    unquoted = _QUOTED_TEXT_RE.sub(" ", text)
    return tuple(match.group(0).lower() for match in _REVIEW_RELATIVE_TIME_RE.finditer(unquoted))


def diagnose_article_quality(
    draft: StructuredArticleDraft,
    coverage_plan: ArticleCoveragePlan,
    context: ArticleEditorialContext,
    material_projection: ArticleMaterialProjection | None = None,
    place_resolver: Any | None = None,
) -> ArticleReaderQualityReport:
    diagnostics_started = perf_counter()
    if place_resolver is not None:
        place_resolver = _DiagnosisPlaceResolver(place_resolver)
    phase_started = diagnostics_started
    phase_times: dict[str, float] = {}

    def finish_phase(name: str) -> None:
        nonlocal phase_started
        now = perf_counter()
        phase_times[name] = now - phase_started
        phase_started = now

    findings: list[ArticleReaderQualityFinding] = []

    heading_units: list[tuple[str, str, tuple[str, ...]]] = [
        (
            "TITLE",
            draft.title,
            _citable_support_ids(
                (
                    *draft.title_support_ids,
                    *(sid for claim in draft.title_claims for sid in claim.cited_support_ids),
                ),
                context,
                material_projection,
            ),
        )
    ]
    for section_index, section in enumerate(draft.sections, start=1):
        heading_units.append(
            (
                f"H{section_index:03d}",
                section.heading,
                _citable_support_ids(
                    (
                        *section.heading_support_ids,
                        *(
                            sid
                            for claim in section.heading_claims
                            for sid in claim.cited_support_ids
                        ),
                    ),
                    context,
                    material_projection,
                ),
            )
        )
    duplicate_headings: dict[str, list[str]] = {}
    for index, (first_id, first_text, first_support_ids) in enumerate(heading_units):
        normalized = _normalized_heading(first_text)
        if not normalized:
            continue
        for later_id, later_text, later_support_ids in heading_units[index + 1 :]:
            if normalized != _normalized_heading(later_text):
                continue
            target_id = later_id if later_id.startswith("H") else first_id
            if target_id.startswith("H"):
                duplicate_headings.setdefault(target_id, []).extend(
                    (*first_support_ids, *later_support_ids)
                )
    for target_id, support_ids in duplicate_headings.items():
        findings.append(
            ArticleReaderQualityFinding(
                code="DUPLICATE_ARTICLE_HEADING",
                unit_id=target_id,
                message="Заголовок повторяет название статьи или другой главы; уточните его тему.",
                support_ids=tuple(dict.fromkeys(support_ids)),
                severity="repair",
            )
        )
    finish_phase("headings")

    # A lead may introduce a DEVELOP storyline, but it should not be the only
    # place where that supported storyline appears.  The coverage diagnostics
    # validate claim-to-Story links here; prose style alone cannot trigger it.
    lead_only = diagnose_article_coverage(
        StructuredArticleDraft(
            title="",
            title_support_ids=(),
            lead=draft.lead,
            lead_support_ids=draft.lead_support_ids,
            lead_claims=draft.lead_claims,
            sections=(),
        ),
        coverage_plan,
        context=context,
        excluded_story_ids=(
            tuple(getattr(material_projection, "suppressed_story_ids", ()))
            if material_projection is not None
            else ()
        ),
    )
    body_only = diagnose_article_coverage(
        StructuredArticleDraft(
            title="",
            title_support_ids=(),
            lead="",
            lead_support_ids=(),
            sections=draft.sections,
        ),
        coverage_plan,
        context=context,
        excluded_story_ids=(
            tuple(getattr(material_projection, "suppressed_story_ids", ()))
            if material_projection is not None
            else ()
        ),
    )
    suppressed_story_ids = set(
        getattr(material_projection, "suppressed_story_ids", ()) if material_projection else ()
    )
    lead_citable_story_ids = set(
        _claim_story_ids(
            _citable_support_ids(
                tuple(sid for claim in draft.lead_claims for sid in claim.cited_support_ids),
                context,
                material_projection,
            ),
            context,
        )
    )
    body_claim_support_ids = tuple(
        sid
        for section in draft.sections
        for paragraph in section.paragraphs
        for claim in _unit_claims(paragraph, paragraph.text, _support_ids_for_unit(paragraph))
        for sid in claim[1]
    )
    body_citable_story_ids = set(
        _claim_story_ids(
            _citable_support_ids(body_claim_support_ids, context, material_projection), context
        )
    )
    body_story_ids = set(body_only.covered_story_ids) & body_citable_story_ids
    for story in coverage_plan.stories:
        if (
            story.prominence != "DEVELOP"
            or story.story_id in suppressed_story_ids
            or story.story_id not in lead_only.covered_story_ids
            or story.story_id not in lead_citable_story_ids
            or story.story_id in body_story_ids
        ):
            continue
        story_support_ids = set(story.support_ids) | set(story.detail_support_ids)
        lead_support_ids = tuple(
            dict.fromkeys(
                sid
                for claim in draft.lead_claims
                for sid in claim.cited_support_ids
                if sid in story_support_ids
                and _projected_support_is_citable(sid, context, material_projection)
            )
        )
        if not lead_support_ids:
            continue
        findings.append(
            ArticleReaderQualityFinding(
                code="UNDEVELOPED_LEAD_PROMISE",
                unit_id="LEAD",
                message=(
                    f"Вводная часть обещает раскрыть ключевой сюжет «{story.topic}», "
                    "но основной текст к нему не возвращается."
                ),
                support_ids=lead_support_ids,
                severity="repair",
            )
        )
    finish_phase("lead_body_coverage")

    # A run is actionable only when it looks like one paragraph per unrelated
    # Story.  A single short paragraph is a valid compact mention.
    p_idx = 1
    for section in draft.sections:
        paragraphs = section.paragraphs
        run_start = 0
        while run_start < len(paragraphs):
            run_end = run_start
            story_ids: list[str] = []
            while run_end < len(paragraphs):
                paragraph = paragraphs[run_end]
                if len(_split_sentences_safe(paragraph.text)) != 1:
                    break
                stories = _paragraph_story_ids(paragraph, context)
                if len(stories) != 1 or stories[0] in story_ids:
                    break
                story_ids.append(stories[0])
                run_end += 1
            if run_end - run_start >= 3:
                for offset in range(run_start, run_end):
                    paragraph = paragraphs[offset]
                    findings.append(
                        ArticleReaderQualityFinding(
                            code="ARTICLE_INVENTORY_RHYTHM",
                            unit_id=f"P{p_idx + offset:03d}",
                            message=(
                                "Несколько однофактных абзацев подряд читаются как перечень; "
                                "свяжите соседние сюжеты плавным переходом и сохраните детали."
                            ),
                            support_ids=_support_ids_for_unit(paragraph),
                            severity="repair",
                        )
                    )
            run_start = max(run_end, run_start + 1)
        p_idx += len(paragraphs)

    # Title and lead are authored prose too; leave any genuine direct speech
    # unchanged while offering a local register repair for narration.
    for unit_id, text, raw_support_ids in (
        ("TITLE", draft.title, draft.title_support_ids),
        ("LEAD", draft.lead, draft.lead_support_ids),
    ):
        if not text:
            continue
        unit_support_ids = _citable_support_ids(
            (
                *raw_support_ids,
                *(
                    sid
                    for claim in (draft.title_claims if unit_id == "TITLE" else draft.lead_claims)
                    for sid in claim.cited_support_ids
                ),
            ),
            context,
            material_projection,
        )
        supported_name_quote_spans = _supported_non_speech_name_quote_spans(
            text,
            unit_support_ids,
            context,
            place_resolver,
        )
        if _colloquial_author_spans(text, supported_name_quote_spans):
            findings.append(
                ArticleReaderQualityFinding(
                    code="COLLOQUIAL_AUTHOR_PROSE",
                    unit_id=unit_id,
                    message=(
                        "В авторской прозе есть разговорная лексика; сохраните слова "
                        "в прямой речи, а авторскую фразу при необходимости изложите "
                        "нейтрально и точно."
                    ),
                    support_ids=raw_support_ids,
                )
            )

    # Quote rolls are local paragraph repairs; the existing fact validator
    # remains responsible for whether each quote is source-supported.
    p_idx = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            paragraph_support_ids = _citable_support_ids(
                (
                    *_support_ids_for_unit(paragraph),
                    *(sid for claim in paragraph.claims for sid in claim.cited_support_ids),
                ),
                context,
                material_projection,
            )
            supported_name_quote_spans = _supported_non_speech_name_quote_spans(
                paragraph.text,
                paragraph_support_ids,
                context,
                place_resolver,
            )
            if _colloquial_author_spans(paragraph.text, supported_name_quote_spans):
                findings.append(
                    ArticleReaderQualityFinding(
                        code="COLLOQUIAL_AUTHOR_PROSE",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "В авторской прозе есть разговорная лексика; сохраните слова "
                            "в прямой речи, а авторскую фразу при необходимости изложите "
                            "нейтрально и точно."
                        ),
                        support_ids=_support_ids_for_unit(paragraph),
                    )
                )
            if (
                _direct_quote_count(
                    paragraph.text,
                    supported_name_quote_spans,
                )
                > 2
            ):
                findings.append(
                    ArticleReaderQualityFinding(
                        code="QUOTE_ROLL_PARAGRAPH",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "В одном абзаце больше двух цитируемых фрагментов; проверьте, "
                            "не превратился ли текст в перечень прямой речи."
                        ),
                        support_ids=_support_ids_for_unit(paragraph),
                        severity="repair",
                    )
                )
            relative_time_words = (
                _review_relative_time_words(paragraph.text)
                if getattr(context, "period_review_kind", "")
                else ()
            )
            if relative_time_words:
                findings.append(
                    ArticleReaderQualityFinding(
                        code="REVIEW_RELATIVE_TIME_WORD",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            f"В обзоре относительное время («{relative_time_words[0]}») "
                            "считается от дня сообщения; укажите дату или уберите слово."
                        ),
                        support_ids=_support_ids_for_unit(paragraph),
                        severity="repair",
                    )
                )
            if _has_consecutive_direct_speech_roll(
                paragraph.text,
                supported_name_quote_spans,
            ):
                findings.append(
                    ArticleReaderQualityFinding(
                        code="CONSECUTIVE_DIRECT_SPEECH_ROLL",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "Несколько прямых реплик следуют подряд и разделены только "
                            "перечислительной пунктуацией; синтезируйте их косвенной речью."
                        ),
                        support_ids=_support_ids_for_unit(paragraph),
                    )
                )
            p_idx += 1
    finish_phase("paragraph_rhythm_and_quotes")

    # Profile-grounded editorial checks. These are quality diagnostics only:
    # they neither require corroboration nor invalidate legitimate community
    # reports. They catch false place association, hidden missing geography,
    # and inconsistent typography before the targeted editor runs.
    p_idx = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            paragraph_support_ids = _citable_support_ids(
                (
                    *_support_ids_for_unit(paragraph),
                    *(sid for claim in paragraph.claims for sid in claim.cited_support_ids),
                ),
                context,
                material_projection,
            )
            if place_resolver is not None:
                paragraph_entities = _resolved_entities(paragraph.text, place_resolver)

                area_entities = [
                    entity
                    for entity in paragraph_entities
                    if entity.kind == "area" and entity.confidence == "high"
                ]
                area_mention_spans = [
                    (start, end, entity)
                    for entity in area_entities
                    for start, end in _entity_text_spans(paragraph.text, entity)
                    if place_resolver.geographic_area_group_keys(entity)
                ]
                area_mentions = [(start, entity) for start, _end, entity in area_mention_spans]
                mismatched_pairs: list[tuple[Any, Any]] = []
                mismatched_place_entities = _place_area_mismatch_entities(
                    paragraph.text,
                    paragraph_entities,
                    area_mention_spans,
                    place_resolver,
                    mismatched_pairs,
                )
                if mismatched_place_entities:
                    # Only the resolved place and area names: they tell the editor
                    # which mention to fix without copying the paragraph's prose.
                    named_pairs = "; ".join(
                        dict.fromkeys(
                            f"«{_entity_display_name(place)}» стоит при районе "
                            f"«{_entity_display_name(area)}»"
                            for place, area in mismatched_pairs
                            if _entity_display_name(place) and _entity_display_name(area)
                        )
                    )
                    findings.append(
                        ArticleReaderQualityFinding(
                            code="ARTICLE_PLACE_AREA_MISMATCH",
                            unit_id=f"P{p_idx:03d}",
                            message=(
                                "В абзаце район напрямую связан с ориентиром или улицей, которые "
                                "по профилю относятся к другой части города"
                                + (f" ({named_pairs})" if named_pairs else "")
                                + ". Назовите районы у каждого наблюдения отдельно и не "
                                "переносите географию между ними."
                            ),
                            support_ids=paragraph_support_ids,
                            severity="blocking",
                        )
                    )

                street_entities = [
                    entity
                    for entity in paragraph_entities
                    if entity.kind == "place"
                    and entity.confidence == "high"
                    and entity.object_type == "street"
                    and place_resolver.geographic_area_group_keys(entity)
                ]
                area_order_problem = False
                for street in street_entities:
                    street_position = _entity_position(paragraph.text, street)
                    if street_position is None:
                        continue
                    street_area_keys = place_resolver.geographic_area_group_keys(street)
                    later_same_area = any(
                        area_position > street_position
                        and street_area_keys & place_resolver.geographic_area_group_keys(area)
                        for area_position, area in area_mentions
                    )
                    earlier_same_area = any(
                        area_position < street_position
                        and street_area_keys & place_resolver.geographic_area_group_keys(area)
                        for area_position, area in area_mentions
                    )
                    if later_same_area and not earlier_same_area:
                        area_order_problem = True
                        break
                if area_order_problem:
                    findings.append(
                        ArticleReaderQualityFinding(
                            code="ARTICLE_AREA_BEFORE_STREET_ORDER",
                            unit_id=f"P{p_idx:03d}",
                            message=(
                                "В одном абзаце улица одного района названа раньше самого района. "
                                "Сначала обозначьте общую часть города, затем изложите различия "
                                "между улицами и их временную последовательность."
                            ),
                            support_ids=paragraph_support_ids,
                            severity="repair",
                        )
                    )

                private_sector_supports = [
                    context.support_by_id[sid]
                    for sid in paragraph_support_ids
                    if sid in context.support_by_id
                    and _PRIVATE_SECTOR_RE.search(
                        " ".join(
                            (
                                context.support_by_id[sid].text,
                                context.support_by_id[sid].source_text,
                            )
                        )
                    )
                ]
                private_sector_source_texts = [
                    " ".join((support.text, support.source_text))
                    for support in private_sector_supports
                ]
                if (
                    _has_unresolved_private_sector_location(paragraph.text)
                    and private_sector_supports
                    and not _has_specific_source_area(private_sector_source_texts, place_resolver)
                    and not _private_sector_note_precedes(draft, paragraph)
                ):
                    findings.append(
                        ArticleReaderQualityFinding(
                            code="PRIVATE_SECTOR_AREA_UNSPECIFIED",
                            unit_id=f"P{p_idx:03d}",
                            message=(
                                "Источник сообщает о частном секторе, но не называет район. "
                                "Сохраните срок и сам факт как сообщение, прямо уточнив, что "
                                "район не указан; не переносите адрес из соседнего сюжета."
                            ),
                            support_ids=tuple(
                                support.support_id for support in private_sector_supports
                            ),
                            severity="repair",
                        )
                    )

            unquoted_provider_mentions = [
                (entity_id, span)
                for entity_id, span in _supported_provider_mentions(
                    paragraph.text,
                    paragraph_support_ids,
                    context,
                    place_resolver,
                )
                if not _span_is_quoted_name(paragraph.text, span)
                and not _span_is_inside_quote_content(paragraph.text, span)
            ]
            if unquoted_provider_mentions:
                findings.append(
                    ArticleReaderQualityFinding(
                        code="UNQUOTED_COMMERCIAL_PROVIDER_NAME",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "Название провайдера подтверждено источником, но оформлено как обычное "
                            "слово. Выделите название русскими кавычками «…»; это название, "
                            "а не прямая речь. Не расширяйте сокращение без опоры в источнике."
                        ),
                        support_ids=paragraph_support_ids,
                        severity="repair",
                    )
                )
            if utility_organization_name_spans(
                paragraph.text,
                paragraph_support_ids,
                context,
            ):
                findings.append(
                    ArticleReaderQualityFinding(
                        code="UNQUOTED_ORGANIZATION_NAME",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "Название организации подтверждено источником, но оформлено без "
                            "кавычек или в склонённой форме. Выделите его русскими кавычками «…» "
                            "в той форме, в какой оно названо в источнике, например «Теплосеть»; "
                            "не склоняйте название и согласуйте с ним предлог и глагол."
                        ),
                        support_ids=paragraph_support_ids,
                        severity="repair",
                    )
                )
            if _TRAILING_INCOMPLETE_QUANTITY_RE.search(paragraph.text):
                findings.append(
                    ArticleReaderQualityFinding(
                        code="INCOMPLETE_QUANTITY_PHRASE",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "Абзац заканчивается количественным оборотом без единицы счёта или "
                            "измерения. Восстановите существительное только по источнику; если "
                            "непонятно, что именно считают, удалите неполный оборот, сохранив "
                            "остальной подтверждённый факт."
                        ),
                        support_ids=paragraph_support_ids,
                        severity="repair",
                    )
                )
            p_idx += 1

    # Language and local place government are checked on every unit, even when
    # the profile resolver is unavailable. A foreign-script word makes prose
    # unreadable; a known wrong preposition is a local repair.
    language_units: list[tuple[str, str, tuple[str, ...]]] = [
        (
            "TITLE",
            draft.title,
            (
                *draft.title_support_ids,
                *(sid for claim in draft.title_claims for sid in claim.cited_support_ids),
            ),
        ),
        (
            "LEAD",
            draft.lead,
            (
                *draft.lead_support_ids,
                *(sid for claim in draft.lead_claims for sid in claim.cited_support_ids),
            ),
        ),
    ]
    paragraph_number = 0
    for section_index, section in enumerate(draft.sections, start=1):
        language_units.append(
            (
                f"H{section_index:03d}",
                section.heading,
                (
                    *section.heading_support_ids,
                    *(sid for claim in section.heading_claims for sid in claim.cited_support_ids),
                ),
            )
        )
        for paragraph in section.paragraphs:
            paragraph_number += 1
            language_units.append(
                (
                    f"P{paragraph_number:03d}",
                    paragraph.text,
                    _support_ids_for_unit(paragraph),
                )
            )
    calendar = ArticleCalendar.from_context(context)
    for unit_id, unit_text, unit_support_ids in language_units:
        citable_ids = _citable_support_ids(unit_support_ids, context, material_projection)
        foreign_fragments = unexpected_script_fragments(unit_text or "")
        if foreign_fragments:
            listed = ", ".join(f"«{fragment}»" for fragment in foreign_fragments)
            findings.append(
                ArticleReaderQualityFinding(
                    code="UNEXPECTED_SCRIPT_IN_TEXT",
                    unit_id=unit_id,
                    message=(
                        f"В тексте есть фрагмент другого алфавита (не кириллица и не латиница): "
                        f"{listed}. Замените его русской формулировкой по подтверждённому "
                        "источнику или удалите предложение, если факт без него не передать; "
                        "не добавляйте новых фактов и не оставляйте иноязычные символы."
                    ),
                    support_ids=citable_ids,
                    severity="blocking",
                )
            )
        weekday_issues = (
            weekday_date_mismatches(unit_text or "", calendar) if calendar is not None else ()
        )
        if weekday_issues:
            findings.append(
                ArticleReaderQualityFinding(
                    code="WEEKDAY_DATE_MISMATCH",
                    unit_id=unit_id,
                    message=f"День недели не совпадает с датой: {', '.join(weekday_issues)}.",
                    support_ids=citable_ids,
                    severity="repair",
                )
            )
        place_issues = edition_place_government_violations(unit_text or "", context.edition_slug)
        if place_issues:
            listed = ", ".join(f"«{issue}»" for issue in place_issues)
            findings.append(
                ArticleReaderQualityFinding(
                    code="LOCAL_PLACE_GOVERNMENT",
                    unit_id=unit_id,
                    message=(
                        f"В тексте неверный предлог или форма местного названия: {listed}. "
                        "Исправьте по местным правилам: «на Стекловолокно» (название не "
                        "склоняется), «на Пролетарском» и «на Пролетарском проспекте» "
                        "(это проспект, а не район). Не меняйте остальные факты."
                    ),
                    support_ids=citable_ids,
                    severity="repair",
                )
            )

    if place_resolver is not None:
        paragraph_offset = 0
        for section_index, section in enumerate(draft.sections, start=1):
            # A street under a heading area it does not belong to is an asserted wrong area
            # (blocking). An area named in the prose but missing from the heading is a heading
            # repair (article-fidelity W5.2): the prose names the area itself.
            heading_checks: tuple[tuple[Literal["place", "area"], str, QualitySeverity], ...] = (
                ("place", "HEADING_AREA_MISMATCH", "blocking"),
                ("area", "HEADING_AREA_SCOPE", "repair"),
            )
            for check_kind, heading_code, heading_severity in heading_checks:
                flagged, place_labels = _heading_area_mismatch_places(
                    section, place_resolver, kind=check_kind
                )
                if not flagged:
                    continue
                section_support_ids = [
                    *section.heading_support_ids,
                    *(sid for claim in section.heading_claims for sid in claim.cited_support_ids),
                ]
                for paragraph_index in flagged:
                    paragraph = section.paragraphs[paragraph_index]
                    section_support_ids.extend(_support_ids_for_unit(paragraph))
                    section_support_ids.extend(
                        sid for claim in paragraph.claims for sid in claim.cited_support_ids
                    )
                flagged_units = ", ".join(
                    f"P{paragraph_offset + index + 1:03d}" for index in flagged
                )
                findings.append(
                    ArticleReaderQualityFinding(
                        code=heading_code,
                        unit_id=f"H{section_index:03d}",
                        message=(
                            "Заголовок главы называет районы, к которым по профилю города не "
                            f"относятся места из абзацев {flagged_units}: "
                            f"{'; '.join(place_labels)}. Назовите в заголовке только части "
                            "города, к которым относятся все места главы, или дайте "
                            "заголовок без района."
                        ),
                        support_ids=_citable_support_ids(
                            tuple(section_support_ids), context, material_projection
                        ),
                        severity=heading_severity,
                    )
                )
            paragraph_offset += len(section.paragraphs)

        unit_texts: list[tuple[str, str, tuple[str, ...]]] = [
            ("TITLE", draft.title, tuple(draft.title_support_ids)),
            ("LEAD", draft.lead, tuple(draft.lead_support_ids)),
        ]
        paragraph_number = 0
        for section_index, section in enumerate(draft.sections, start=1):
            unit_texts.append(
                (f"H{section_index:03d}", section.heading, tuple(section.heading_support_ids))
            )
            for paragraph in section.paragraphs:
                paragraph_number += 1
                unit_texts.append(
                    (
                        f"P{paragraph_number:03d}",
                        paragraph.text,
                        _support_ids_for_unit(paragraph),
                    )
                )
        for unit_id, unit_text, unit_support_ids in unit_texts:
            offending_non_places = non_place_names_as_places(unit_text or "", place_resolver)
            if offending_non_places:
                notes: list[str] = []
                note_lookup = getattr(place_resolver, "non_place_name_note", None)
                if callable(note_lookup):
                    notes = [
                        f"«{name}»: {note_lookup(name)}"
                        for name in offending_non_places
                        if note_lookup(name)
                    ]
                findings.append(
                    ArticleReaderQualityFinding(
                        code="NON_PLACE_NAME_AS_PLACE",
                        unit_id=unit_id,
                        message=(
                            "Имя, которое по профилю города не является подтверждённым местом "
                            "(улицей, районом или ориентиром), подано как место. "
                            "Уберите его и оставьте сообщение при подтверждённом месте."
                            + (f" {'; '.join(notes)}" if notes else "")
                        ),
                        support_ids=_citable_support_ids(
                            unit_support_ids, context, material_projection
                        ),
                        severity="blocking",
                    )
                )
    finish_phase("place_and_name_precision")

    # A packed roster is a sentence/claim-level shape, not a paragraph-wide
    # length or address quota.  A paragraph may weave several small place-based
    # reports together without making any one sentence a roster.
    p_idx = 1
    for section in draft.sections:
        for paragraph in section.paragraphs:
            if paragraph.claims:
                sentence_supports = (
                    (
                        sentence,
                        _citable_support_ids(
                            claim.cited_support_ids
                            if claim.cited_support_ids
                            else _support_ids_for_unit(paragraph),
                            context,
                            material_projection,
                        ),
                    )
                    for claim in paragraph.claims
                    for sentence in _split_sentences_safe(claim.text)
                )
            else:
                paragraph_support_ids = _citable_support_ids(
                    _support_ids_for_unit(paragraph),
                    context,
                    material_projection,
                )
                sentence_supports = (
                    (sentence, paragraph_support_ids)
                    for sentence in _split_sentences_safe(paragraph.text)
                )

            overloaded_support_ids: list[str] = []
            for sentence, sentence_support_ids in sentence_supports:
                if not sentence_support_ids:
                    continue
                source_observations: list[tuple[str, str, str, ArticleSupport]] = []
                seen_observations: set[tuple[str, str, str, str]] = set()
                for support_id in sentence_support_ids:
                    support = context.support_by_id[support_id]
                    source_text = " ".join((support.text, support.source_text)).strip()
                    service, place = _service_and_place(source_text, place_resolver)
                    state = _state_polarity(source_text)
                    if not service or not state:
                        continue
                    source_places = (
                        {place} if place else _extract_place_keys(source_text, place_resolver)
                    )
                    for source_place in source_places:
                        observation_key = (
                            service,
                            source_place,
                            state,
                            support.support_id,
                        )
                        if observation_key not in seen_observations:
                            seen_observations.add(observation_key)
                            source_observations.append((service, source_place, state, support))

                sentence_places = _extract_place_keys(sentence, place_resolver)
                # Only observations about the sentence's own places form its roster.
                # When one service state is supported for every place the sentence
                # names («нет света 14 дней на улицах A, B, C, D»), it is a common
                # condition, not a list of separate states.
                source_observations = [
                    observation
                    for observation in source_observations
                    if observation[1] in sentence_places
                ]
                places_by_state: dict[tuple[str, str], set[str]] = {}
                for service_key, place_key, state_key, _support in source_observations:
                    places_by_state.setdefault((service_key, state_key), set()).add(place_key)
                single_shared_report = any(
                    places >= sentence_places for places in places_by_state.values()
                )
                if (
                    len(sentence_places) >= 4
                    and len(source_observations) >= 4
                    and not single_shared_report
                    and not _has_narrative_relation(sentence, source_observations, place_resolver)
                ):
                    overloaded_support_ids.extend(sentence_support_ids)

            if overloaded_support_ids:
                findings.append(
                    ArticleReaderQualityFinding(
                        code="OVERLOADED_ROSTER_PARAGRAPH",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "В одном абзаце собран перечень разных адресов и состояний без "
                            "связующего сравнения; сгруппируйте наблюдения и сохраните важные различия."
                        ),
                        support_ids=tuple(dict.fromkeys(overloaded_support_ids)),
                        severity="blocking",
                    )
                )

            paragraph_observations = _paragraph_service_observations(
                paragraph, context, material_projection, place_resolver
            )
            claim_sentences = (
                [
                    (sentence, claim.cited_support_ids or _support_ids_for_unit(paragraph))
                    for claim in paragraph.claims
                    for sentence in _split_sentences_safe(claim.text)
                ]
                if paragraph.claims
                else [
                    (sentence, _support_ids_for_unit(paragraph))
                    for sentence in _split_sentences_safe(paragraph.text)
                ]
            )
            address_status_records: list[tuple[str, str, str, tuple[str, ...]]] = []
            for sentence, sentence_support_ids in claim_sentences:
                service, place = _service_and_place(sentence, place_resolver)
                state = _state_polarity(sentence)
                if not service or not place or not state:
                    continue
                grounded = any(
                    observed_service == service
                    and observed_place == place
                    and observed_state == state
                    and support.support_id in sentence_support_ids
                    for observed_service, observed_place, observed_state, support in paragraph_observations
                )
                if grounded:
                    address_status_records.append(
                        (service, place, state, tuple(sentence_support_ids))
                    )

            roster_services = {service for service, _place, _state, _ids in address_status_records}
            roster_places = {place for _service, place, _state, _ids in address_status_records}
            if (
                len(claim_sentences) >= 3
                and len(address_status_records) >= 3
                and len(roster_places) >= 3
                and len(roster_services) == 1
                and not _has_narrative_relation(
                    paragraph.text, paragraph_observations, place_resolver
                )
            ):
                # The roster is a property of this paragraph, so the finding names it:
                # the editor then targets exactly this unit, not every paragraph that
                # happens to cite one of the same supports.
                findings.append(
                    ArticleReaderQualityFinding(
                        code="MULTI_SENTENCE_ADDRESS_STATUS_ROSTER",
                        unit_id=f"P{p_idx:03d}",
                        message=(
                            "Адреса и состояния услуги разнесены по однотипным предложениям без "
                            "подтверждённого сравнения или развития; соберите сообщения в связный локальный контраст."
                        ),
                        support_ids=tuple(
                            dict.fromkeys(
                                support_id
                                for _service, _place, _state, ids in address_status_records
                                for support_id in ids
                            )
                        ),
                        severity="blocking",
                    )
                )
            p_idx += 1

    directory_findings: list[str] = []
    for section in draft.sections:
        paragraph_results = [
            (
                paragraph,
                _paragraph_is_directory_timetable_material(paragraph, context, material_projection),
            )
            for paragraph in section.paragraphs
        ]
        directory_paragraphs = [
            paragraph for paragraph, is_directory in paragraph_results if is_directory
        ]
        if not directory_paragraphs:
            continue
        directory_count = len(directory_paragraphs)
        total_count = len(section.paragraphs)
        dense_single_paragraph = any(
            len(_ARTICLE_TIME_RANGE_RE.findall(paragraph.text)) >= 3
            or len(_STREET_RE.findall(paragraph.text)) >= 3
            for paragraph in directory_paragraphs
        )
        if dense_single_paragraph or (
            directory_count >= 2 and directory_count / max(total_count, 1) >= 0.6
        ):
            directory_findings.extend(
                support_id
                for paragraph in directory_paragraphs
                for support_id in _support_ids_for_unit(paragraph)
            )
    if directory_findings:
        findings.append(
            ArticleReaderQualityFinding(
                code="DIRECTORY_TIMETABLE_SECTION",
                unit_id="ARTICLE",
                message=(
                    "Раздел в основном перечисляет адреса и обычные часы работы; оставьте только "
                    "изменение, полезное жителям, и уберите каталог."
                ),
                support_ids=tuple(dict.fromkeys(directory_findings)),
                severity="blocking",
            )
        )

    theme_section_findings = _diagnose_theme_mismatched_sections(
        draft,
        coverage_plan,
        context,
        material_projection,
    )
    findings.extend(theme_section_findings)
    findings.extend(
        _diagnose_unframed_conflicting_accounts(
            draft,
            context,
            material_projection,
            place_resolver,
        )
    )
    finish_phase("address_directory_and_theme")

    # Compare supported claims across the lead and distinct chapters.  Shared
    # Story/support linkage is required, and a different state, effective
    # interval, explicit time progression, or consequence is reader value.
    quality_units: list[dict[str, Any]] = []
    if draft.lead:
        quality_units.append(
            {
                "unit_id": "LEAD",
                "section_index": -1,
                "text": draft.lead,
                "support_ids": tuple(draft.lead_support_ids),
                "claims": _unit_claims(draft, draft.lead, draft.lead_support_ids),
            }
        )
    p_idx = 1
    for section_index, section in enumerate(draft.sections):
        for paragraph in section.paragraphs:
            unit_support_ids = _support_ids_for_unit(paragraph)
            quality_units.append(
                {
                    "unit_id": f"P{p_idx:03d}",
                    "section_index": section_index,
                    "text": paragraph.text,
                    "support_ids": unit_support_ids,
                    "claims": _unit_claims(paragraph, paragraph.text, unit_support_ids),
                }
            )
            p_idx += 1
    repetition_findings: dict[str, tuple[list[str], set[str]]] = {}
    for index, first_unit in enumerate(quality_units):
        for later_unit in quality_units[index + 1 :]:
            # Same-chapter repeats count too: two adjacent paragraphs retelling
            # one report read worse than a repeat across chapters.
            duplicate_support_ids: set[str] = set()
            repeated_story_ids: set[str] = set()
            for first_text, first_ids in first_unit["claims"]:
                first_citable_ids = _citable_support_ids(first_ids, context, material_projection)
                first_stories = set(_claim_story_ids(first_citable_ids, context))
                for later_text, later_ids in later_unit["claims"]:
                    later_citable_ids = _citable_support_ids(
                        later_ids, context, material_projection
                    )
                    later_stories = set(_claim_story_ids(later_citable_ids, context))
                    shared_stories = first_stories & later_stories
                    shared_supports = set(first_citable_ids) & set(later_citable_ids)
                    if not shared_stories and not shared_supports:
                        continue
                    if _claim_is_materially_new(first_text, later_text):
                        continue
                    if _supports_show_distinct_effective_times(
                        first_citable_ids,
                        later_citable_ids,
                        context,
                        material_projection,
                    ):
                        continue
                    duplicate_support_ids.update((*first_citable_ids, *later_citable_ids))
                    repeated_story_ids.update(shared_stories)
            if not duplicate_support_ids and _units_retell_same_sentence(
                first_unit["text"], later_unit["text"]
            ):
                # The writer may retell one report from a different Story's
                # supports; the near-identical wording is the repetition.
                duplicate_support_ids.update(later_unit["support_ids"])
            if not duplicate_support_ids:
                continue
            existing = repetition_findings.get(later_unit["unit_id"])
            if existing is None:
                repetition_findings[later_unit["unit_id"]] = (
                    list(duplicate_support_ids),
                    repeated_story_ids,
                )
            else:
                existing[0].extend(duplicate_support_ids)
                existing[1].update(repeated_story_ids)
    for unit_id, (repeated_support_ids, _repeated_story_ids) in repetition_findings.items():
        findings.append(
            ArticleReaderQualityFinding(
                code="CROSS_SECTION_REPETITION",
                unit_id=unit_id,
                message=(
                    "Этот поддержанный факт уже прозвучал в другой части статьи без нового "
                    "состояния, времени или последствия."
                ),
                support_ids=tuple(dict.fromkeys(repeated_support_ids)),
                severity="repair",
            )
        )
    finish_phase("cross_section_repetition")

    lead_unit = next((unit for unit in quality_units if unit["unit_id"] == "LEAD"), None)
    body_units = [unit for unit in quality_units if unit["unit_id"].startswith("P")]
    if lead_unit is not None and len(body_units) >= 2:
        middle_units, closing_unit = body_units[:-1], body_units[-1]
        repeated_thesis_supports: list[str] = []
        for lead_text, lead_ids in lead_unit["claims"]:
            lead_citable_ids = _citable_support_ids(lead_ids, context, material_projection)
            lead_story_ids = set(_claim_story_ids(lead_citable_ids, context))
            for story_id in lead_story_ids:
                lead_story = coverage_plan.by_story_id.get(story_id)
                if (
                    lead_story is None
                    or lead_story.prominence != "DEVELOP"
                    or story_id in suppressed_story_ids
                ):
                    continue

                def matching_claims(
                    unit: dict[str, Any],
                    target_story_id: str = story_id,
                ) -> list[tuple[str, tuple[str, ...]]]:
                    return [
                        (text, _citable_support_ids(ids, context, material_projection))
                        for text, ids in unit["claims"]
                        if target_story_id
                        in _claim_story_ids(
                            _citable_support_ids(ids, context, material_projection), context
                        )
                    ]

                closing_matches = matching_claims(closing_unit)
                middle_matches = [
                    (unit, claim) for unit in middle_units for claim in matching_claims(unit)
                ]
                for closing_text, closing_ids in closing_matches:
                    if _claim_is_materially_new(
                        lead_text, closing_text
                    ) or _supports_show_distinct_effective_times(
                        lead_citable_ids, closing_ids, context, material_projection
                    ):
                        continue
                    for _middle_unit, (middle_text, middle_ids) in middle_matches:
                        if (
                            not _claim_is_materially_new(lead_text, middle_text)
                            and not _claim_is_materially_new(middle_text, closing_text)
                            and not _supports_show_distinct_effective_times(
                                lead_citable_ids, middle_ids, context, material_projection
                            )
                            and not _supports_show_distinct_effective_times(
                                middle_ids, closing_ids, context, material_projection
                            )
                        ):
                            repeated_thesis_supports.extend(
                                (*lead_citable_ids, *middle_ids, *closing_ids)
                            )
                            break
                    if repeated_thesis_supports:
                        break
                if repeated_thesis_supports:
                    break

        if repeated_thesis_supports:
            findings.append(
                ArticleReaderQualityFinding(
                    code="REPEATED_CENTRAL_THESIS",
                    unit_id="ARTICLE",
                    message=(
                        "Центральная мысль о ключевом сюжете повторена во вступлении, основной части "
                        "и концовке без нового состояния, периода или последствия."
                    ),
                    support_ids=tuple(dict.fromkeys(repeated_thesis_supports)),
                    severity="repair",
                )
            )
    finish_phase("central_thesis")

    coverage = diagnose_article_coverage(
        draft,
        coverage_plan,
        context=context,
        excluded_story_ids=(
            tuple(getattr(material_projection, "suppressed_story_ids", ()))
            if material_projection is not None
            else ()
        ),
    )
    suppressed_ids = set(
        getattr(material_projection, "suppressed_story_ids", ()) if material_projection else ()
    )
    for story in coverage_plan.stories:
        if story.prominence != "DEVELOP" or story.story_id in suppressed_ids:
            continue
        if story.story_id not in coverage.uncovered_story_ids:
            continue
        missing_story_support_ids = tuple(
            sid
            for sid in (*story.support_ids, *story.detail_support_ids)
            if sid in context.support_by_id
            and _support_story_id(context.support_by_id[sid]) == story.story_id
            and _projected_support_is_citable(sid, context, material_projection)
        )
        if not missing_story_support_ids:
            continue
        findings.append(
            ArticleReaderQualityFinding(
                code="MISSING_DEVELOP_STORY",
                unit_id=_patch_target_for_missing_story(draft, coverage_plan, story.story_id),
                message=(
                    f"Ключевой сюжет «{story.topic}» не раскрыт; добавьте его в этот фрагмент "
                    "по указанным подтверждениям."
                ),
                support_ids=tuple(dict.fromkeys(missing_story_support_ids)),
                severity="repair",
            )
        )

    # Details are useful repair hints, but their omission alone is not a
    # publication blocker. Only emit this for an otherwise covered story so a
    # missing DEVELOP finding remains the single actionable signal for a whole
    # omitted storyline.
    uncovered_details = set(coverage.uncovered_detail_support_ids)
    unit_index = _support_unit_index(draft)
    for story in coverage_plan.stories:
        if story.story_id in suppressed_ids or story.story_id in coverage.uncovered_story_ids:
            continue
        for support_id in story.detail_support_ids:
            if support_id not in uncovered_details or not _projected_support_is_citable(
                support_id, context, material_projection
            ):
                continue
            target = next(
                (
                    unit_id
                    for cited_id, unit_ids in unit_index.items()
                    if cited_id == support_id
                    for unit_id in unit_ids
                    if unit_id.startswith(("P", "L", "T", "H"))
                ),
                None,
            )
            findings.append(
                ArticleReaderQualityFinding(
                    code="MISSING_DETAIL_SUPPORT",
                    unit_id=target
                    or _patch_target_for_missing_story(draft, coverage_plan, story.story_id),
                    message=(
                        f"В сюжете «{story.topic}» не использована запланированная конкретная деталь; "
                        "сохраните её, если она помогает читателю понять повседневные последствия."
                    ),
                    support_ids=(support_id,),
                    severity="repair",
                )
            )

    finish_phase("coverage_and_details")
    findings.extend(_diagnose_contradictions(draft, context, material_projection, place_resolver))
    finish_phase("contradictions")
    for temporal in temporal_quality_findings(draft, context):
        findings.append(
            ArticleReaderQualityFinding(
                code=temporal.code,
                unit_id=temporal.unit_id,
                message=temporal.message,
                support_ids=temporal.support_ids,
                severity="repair",
            )
        )
    findings.extend(
        ArticleReaderQualityFinding(
            code=item.code,
            unit_id=item.unit_id,
            message=item.message,
            support_ids=item.support_ids,
            severity="repair",
        )
        for item in composition_link_findings(draft, context)
    )
    # article-fidelity W7.1/W7.3: non-blocking source-faithfulness repairs.
    findings.extend(
        ArticleReaderQualityFinding(
            code=item.code,
            unit_id=item.unit_id,
            message=item.message,
            support_ids=item.support_ids,
            severity="repair",
        )
        for item in diagnose_evidence_faithfulness(
            evidence_units_for_draft(draft), context.support_by_id
        )
    )
    # article-fidelity W3/W4: speaker count, speaker gender, masked quotes and profanity.
    findings.extend(speaker_quality_findings(draft, context, material_projection))
    findings.extend(quote_mask_quality_findings(draft, context, material_projection))
    logger.info(
        "Article quality diagnostic timings: headings=%.2fs lead_body=%.2fs "
        "paragraph_shape=%.2fs place_name_precision=%.2fs address_directory_theme=%.2fs "
        "repetition=%.2fs central_thesis=%.2fs coverage_details=%.2fs contradictions=%.2fs "
        "paragraphs=%d planned_stories=%d total=%.2fs",
        phase_times.get("headings", 0.0),
        phase_times.get("lead_body_coverage", 0.0),
        phase_times.get("paragraph_rhythm_and_quotes", 0.0),
        phase_times.get("place_and_name_precision", 0.0),
        phase_times.get("address_directory_and_theme", 0.0),
        phase_times.get("cross_section_repetition", 0.0),
        phase_times.get("central_thesis", 0.0),
        phase_times.get("coverage_and_details", 0.0),
        phase_times.get("contradictions", 0.0),
        sum(len(section.paragraphs) for section in draft.sections),
        len(coverage_plan.stories),
        perf_counter() - diagnostics_started,
    )
    # Stable order makes metadata and editor retries reproducible.
    return ArticleReaderQualityReport(findings=tuple(findings))
