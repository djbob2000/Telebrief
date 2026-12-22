"""Prose quality diagnostics for narrative digests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Mapping, Sequence

from src.publication.article_cleaner import unexpected_script_fragments
from src.publication.digest_narrative import DigestNarrativeDraft
from src.publication.digest_place_areas import non_places_presented_as_places
from src.publication.evidence import PublicationEvidence
from src.publication.profanity_terms import PROFANITY_AND_ABUSE_RE

DIGEST_DIAGNOSTICS_VERSION = "digest-diagnostics-v20-language-integrity"

_NAMED_CHAT_META = re.compile(r"\b(?:в|из)\s+(?:[а-яё-]+\s+){0,2}чат[аеу]\b", re.IGNORECASE)

_ATTRIBUTION_PATTERNS = [
    re.compile(
        r"\b(?:местн(?:ый|ая|ые)\s+)?(?:жител[ьи]|жительниц[аы]|горожан(?:ин|е)?|очевидц[ыа]|пользовател[ьи])\s+(?:сообща(?:ют|ет)|пиш(?:ут|ет)|дел(?:ятся|ится)|жалу(?:ются|ется)|отмеча(?:ют|ет)|уточня(?:ют|ет))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bпо\s+(?:сообщениям|словам|информации|данным)\s+(?:местн(?:ого|ых)\s+)?(?:жител(?:ей|я)|жительниц[ы]?|горожан(?:ина)?|очевидц(?:ев|а))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:в\s+соцсетях|в\s+местных\s+пабликах|в\s+сети|в\s+каналах)\s+(?:пишут|сообщают|появились)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bсообща(?:ют|ет)\s+(?:жител[ьи]|горожан(?:ин|е)?|очевидц[ыа])\b", re.IGNORECASE),
]

_QUESTION_META_PATTERNS = [
    re.compile(
        r"\b(жители|горожане|жителей|горожан)\s+(интересуются|спрашивают|выясняют|узнают)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bвопрос\s+(о|об|про|по\s+поводу)\b", re.IGNORECASE),
    re.compile(r"\bпоступают\s+вопросы\b", re.IGNORECASE),
]

_TECHNICAL_TOKEN_RE = re.compile(
    r"\b(?:story:\w+|frag:\w+|evidence:\w+|situation:\w+|block:\w+|AVAILABLE|UNAVAILABLE|STATUS_\w+|service_access)\b",
    re.IGNORECASE,
)
_TEMPORAL_CHAIN_RE = re.compile(
    r"(?:ранее\s+также|также\s+ранее|также\s+сообщается,\s+что\s+ранее)",
    re.IGNORECASE,
)
_REPETITIVE_BODY_ATTRIBUTION_RE = re.compile(
    r"(?:\bпо\s+(?:сообщениям|сообщению|словам|информации|данным)\s+"
    r"(?:жителей|жителя|жительницы|горожан|горожанина|очевидцев|очевидца)\b|"
    r"\bпо\s+(?:их|его|е[её])\s+словам\b|"
    r"\b(?:жители|житель|жительница|горожане|горожанин|очевидцы|очевидец)\s+"
    r"(?:также\s+)?(?:сообща(?:ют|ет)|пиш(?:ут|ет)|говор(?:ят|ит)|делятся)\b)",
    re.IGNORECASE,
)
_ATTRIBUTION_AGREEMENT_RE = re.compile(
    r"\b(?:жители|горожане|очевидцы)\s+(?:сообщает|пишет|говорит|жалуется|отмечает)\b|"
    r"\b(?:житель|жительница|горожанин|очевидец)\s+"
    r"(?:сообщают|пишут|говорят|жалуются|отмечают)\b",
    re.IGNORECASE,
)
_ATTRIBUTION_QUOTED_SPAN_RE = re.compile(
    r"«[^»]*»|“[^”]*”|„[^“]*“|‘[^’]*’|‹[^›]*›|\"[^\"]*\"|'[^']*'"
)
_PLURAL_RESIDENT_ATTRIBUTION_RE = re.compile(
    r"\b(?:жител(?:и|ей)|горожан(?:е|)|очевидц(?:ы|ев))\b|\bпо\s+их\s+словам\b",
    re.IGNORECASE,
)
_PRONOUN_ATTRIBUTION_RE = re.compile(r"\bпо\s+(их|его|е[её])\s+словам\b", re.IGNORECASE)
_CHAT_SLANG_OR_METADATA_RE = re.compile(
    r"(?:\b(?:чо\s+за\s+фигня|идите\s+нах|кинули\s+не\s+только\s+вас)\b|"
    r"\bсмайлик(?:ами|и)?\b|(?:публикуют\s+)?сообщения\s+с\s+эмодзи|"
    r"\bв\s+(?:городских\s+|местных\s+)?чатах\b|\bв\s+(?:городском\s+|местном\s+)?чате\b|"
    r"\bв\s+(?:(?:городском|местном|районном|локальном|телеграм[- ]?)\s+)?канале\b|"
    r"\bв\s+(?:телеграм[- ]каналах|telegram[- ]каналах|каналах|паблике|пабликах|соцсетях|социальных\s+сетях)\b|"
    r"\b(?:публикаци\w*|сообщени\w*|пост\w*)\s+(?:местного|городского|районного)\s+канала\b|"
    r"\bв\s+пабликах\b|\bучастники?\s+чата\b|\bперекличк[а-я]*\b)",
    re.IGNORECASE,
)
_POWER_REPORT_RE = re.compile(
    r"\b(?:свет\w*|электрич\w*|электроснабж\w*|энергоснабж\w*|обесточ\w*|напряжен\w*|трансформатор\w*)\b",
    re.IGNORECASE,
)
MAX_POWER_REPORT_ITEMS_PER_BLOCK = 3
_SOURCE_META_NARRATION_RE = re.compile(
    r"\b(?:в\s+(?:(?:отдельном|другом|следующем|одном|одной|другой|отдельной)\s+"
    r"(?:сообщени\w*|публикаци\w*|пост\w*)|(?:одном|одной)\s+из\s+"
    r"(?:сообщени\w*|публикаци\w*|пост\w*))|"
    r"(?:другие|прочие)\s+сообщени\w*\s+об?\b|"
    r"(?:ещ[её]\s+одно|другое|отдельное)\s+(?:сообщени\w*|публикаци\w*|пост\w*)|"
    r"(?:сообщени\w*|публикаци\w*|пост\w*)\s+(?:описыва\w*|уточня\w*|говор\w*|"
    r"сообща\w*|отмеча\w*)|"
    r"(?:также\s+)?сообща(?:лось|ется)\s+(?:об?\s+|что\b)|"
    r"сообща(?:лось|ется)\s+в\s+(?:городе|Бердянске)\b|"
    r"отдельно\s+(?:(?:жители|горожане)\s+)?(?:сообща\w*|писа\w*)|"
    r"в\s+сообщениях\s+(?:упомина\w*|говор\w*|сообща\w*|отмеча\w*)|"
    r"сообщения\s+[^.!?\n]{0,100}\bрасходятся|"
    r"опубликовано\s+объявление\s+о\b|"
    # Calque of the internal historical_source role label.
    r"историческ\w*\s+(?:сообщени\w*|публикаци\w*|пост\w*)|"
    # Commentary on a message instead of the city fact it reports.
    r"в\s+(?:этом|том\s+же)\s+сообщени\w*|"
    r"шутлив\w*\s+(?:замечани\w*|реплик\w*|сообщени\w*)|"
    # Disclaimers about the report instead of the reported fact (run 316).
    r"мнение\s+автора|"
    r"(?:место|местоположение|адрес)\w*\s+(?:\w+\s+)?не\s+(?:указан\w*|уточн\w*)|"
    r"(?:точный\s+)?охват\s+не\s+(?:установлен\w*|уточн\w*)|"
    r"не\s+уточняя\s+(?:срок\w*|продолжительност\w*|мест\w*)|"
    r"не\s+подтвержд[её]нн\w*\s+(?:общегородск\w*\s+)?картин\w*|"
    r"это\s+(?:его|её|ее)\s+оценк\w*|"
    r"в\s+сообщени\w*\s+нет|"
    # The exchange between residents instead of its content (run 470).
    r"(?:в\s+(?:\w+\s+)?ответе?|отвечая)\s+на\s+(?:вопрос\w*|уточнени\w*)|"
    r"на\s+уточнени[ея]|на\s+вопрос\w*[^.!?;\n]{0,80}\bответил\w*|"
    r"автор\w*\s+(?:ссыла\w*|сообщени\w*)|"
    r"участни(?:к|ц)\w*\s+(?:обсужден\w*|переписк\w*|бесед\w*)|"
    r"(?:один|одна|другой|другая)\s+(?:из\s+участни\w+|участни(?:к|ца))\s+"
    r"(?:пиш\w*|спрашив\w*|сообща\w*|говор\w*|отвеча\w*|уточня\w*))\b",
    re.IGNORECASE,
)
_CLASSIFIED_AD_RE = re.compile(
    r"(?:\b(?:куплю|продам|купить\s+стекло|цена\s+от|позвонить\s+по\s+номеру)\b)",
    re.IGNORECASE,
)
_PROFANITY_AND_ABUSE_RE = PROFANITY_AND_ABUSE_RE
_MALFORMED_CHAT_SYNTAX_RE = re.compile(
    r"(?:\(в\s+ответ\s+на\b|\(в\s+ответ\b|при\s+генератора\b)",
    re.IGNORECASE,
)
_GENERIC_HEADLINE_RE = re.compile(
    r"^(?:городские\s+события|события\s+в\s+городе|новости\s+города|городские\s+новости)$",
    re.IGNORECASE,
)
_BLOCKING_PROSE_CODES = frozenset(
    {
        "RAW_TECHNICAL_TOKEN",
        "CHAT_SLANG_OR_METADATA",
        "PROFANITY_OR_ABUSIVE_LANGUAGE",
        "MALFORMED_CHAT_SYNTAX",
        "NON_PLACE_NAME_AS_PLACE",
        "UNEXPECTED_SCRIPT_IN_TEXT",
    }
)


@dataclass(frozen=True)
class DigestQualityWarning:
    """A single diagnostic prose quality finding."""

    code: str
    message: str
    block_id: str | None = None
    item_index: int | None = None
    headline: str | None = None

    def as_dict(self) -> dict[str, Any]:
        res: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.block_id is not None:
            res["block_id"] = self.block_id
        if self.item_index is not None:
            res["item_index"] = self.item_index
        if self.headline is not None:
            res["headline"] = self.headline
        return res


@dataclass(frozen=True)
class DigestProseQualityAudit:
    """Audit record capturing prose diagnostics for a digest draft."""

    version: str = DIGEST_DIAGNOSTICS_VERSION
    warnings: tuple[DigestQualityWarning, ...] = ()
    compression_ratio: float = 1.0
    items_per_group: float = 1.0
    multi_story_item_count: int = 0
    single_story_item_count: int = 0
    dashboard_group_count: int = 0
    detail_item_count: int = 0

    @property
    def is_clean(self) -> bool:
        return len(self.warnings) == 0

    @property
    def is_publishable(self) -> bool:
        """Style warnings are advisory; only completed hard checks can block."""
        return not any(w.code in _BLOCKING_PROSE_CODES for w in self.warnings)

    def as_metadata(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "is_clean": self.is_clean,
            "warning_count": len(self.warnings),
            "warnings": [w.as_dict() for w in self.warnings],
            "compression_ratio": self.compression_ratio,
            "items_per_group": self.items_per_group,
            "multi_story_item_count": self.multi_story_item_count,
            "single_story_item_count": self.single_story_item_count,
            "dashboard_group_count": self.dashboard_group_count,
            "detail_item_count": self.detail_item_count,
        }


class DigestCheckStatus(StrEnum):
    PASS = "PASS"  # noqa: S105 - audit state, not a credential
    FAIL = "FAIL"  # noqa: S105 - audit state, not a credential
    NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True)
class DigestQualityCheck:
    """One explicit rendered-post audit result."""

    code: str
    status: DigestCheckStatus
    blocking: bool
    message: str
    text: str = ""
    evidence_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "status": self.status.value,
            "blocking": self.blocking,
            "message": self.message,
            "text": self.text,
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass(frozen=True)
class DigestQualityAudit:
    """Whole-post audit with explicit blocking and unevaluated results."""

    checks: tuple[DigestQualityCheck, ...]
    prose_audit: DigestProseQualityAudit
    version: str = DIGEST_DIAGNOSTICS_VERSION

    @property
    def blocking_failures(self) -> tuple[DigestQualityCheck, ...]:
        return tuple(
            check
            for check in self.checks
            if check.status == DigestCheckStatus.FAIL and check.blocking
        )

    @property
    def is_publishable(self) -> bool:
        return not self.blocking_failures

    @property
    def not_evaluated(self) -> tuple[DigestQualityCheck, ...]:
        return tuple(c for c in self.checks if c.status == DigestCheckStatus.NOT_EVALUATED)

    def as_metadata(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "is_publishable": self.is_publishable,
            "blocking_failure_count": len(self.blocking_failures),
            "not_evaluated_count": len(self.not_evaluated),
            "checks": [check.as_dict() for check in self.checks],
            "prose_observations": self.prose_audit.as_metadata(),
        }


def _has_attribution(text: str) -> bool:
    return any(p.search(text) for p in _ATTRIBUTION_PATTERNS)


def _repeated_body_attribution_count(text: str) -> int:
    repeated = 0
    for pronoun_match in _PRONOUN_ATTRIBUTION_RE.finditer(text):
        preceding = text[max(0, pronoun_match.start() - 240) : pronoun_match.start()]
        prior_attributions = list(_REPETITIVE_BODY_ATTRIBUTION_RE.finditer(preceding))
        if not prior_attributions:
            continue
        source_phrase = prior_attributions[-1].group(0)
        pronoun = pronoun_match.group(1).casefold()
        if pronoun == "их":
            repeated += int(bool(_PLURAL_RESIDENT_ATTRIBUTION_RE.search(source_phrase)))
        elif pronoun == "его":
            repeated += int(
                bool(re.search(r"\b(?:житель|горожанин|очевидец)\b", source_phrase, re.I))
            )
        else:
            repeated += int(
                bool(re.search(r"\b(?:жительница|горожанка|очевидка)\b", source_phrase, re.I))
            )
    return repeated


def _check_duplicated_attribution(headline: str, body: str) -> bool:
    return _has_attribution(headline) and _has_attribution(body)


def _check_question_as_meta_news(
    headline: str,
    body: str,
    cited_evidences: Sequence[PublicationEvidence],
) -> bool:
    has_question_context = any(
        getattr(evi, "kind", "") == "resident_question"
        or getattr(evi, "framing", "") == "question_context"
        or getattr(evi, "publication_use", "") == "CONTEXT"
        for evi in cited_evidences
    )
    if not has_question_context:
        return False

    return any(p.search(headline) for p in _QUESTION_META_PATTERNS)


def _check_redundant_headline_in_body(headline: str, body: str) -> bool:
    norm_head = " ".join(headline.casefold().split()).strip(" .:,!-–—")
    norm_body = " ".join(body.casefold().split()).strip()
    if not norm_head or not norm_body:
        return False
    if norm_body.startswith(norm_head):
        return True
    first_sentence = re.split(r"[.!?]", norm_body)[0].strip()
    if first_sentence and first_sentence == norm_head:
        return True
    return False


def fragmented_power_report_item_indexes(items: Sequence[Any]) -> tuple[int, ...]:
    """Find a scattered set of short isolated reports, not a paragraph quota.

    Several developed or synthesized passages can be necessary for faithful
    coverage. Count alone does not demonstrate fragmented reader prose.
    """
    power_indexes = tuple(
        index
        for index, item in enumerate(items)
        if _POWER_REPORT_RE.search(f"{item.headline} {item.body}")
    )
    generic_labels = {"электричество", "электричество в городе", "электроснабжение", "свет"}
    repeated_topic_indexes = tuple(
        index
        for index in power_indexes
        if " ".join(items[index].headline.casefold().split()).strip(" :.!–—-") in generic_labels
    )
    # Broad labels flag a reader-navigation defect, not equivalent facts.
    # Request recomposition of these items only; distinct developed subjects
    # remain valid even when they concern the same service.
    if len(repeated_topic_indexes) > 1:
        return repeated_topic_indexes
    if len(power_indexes) <= MAX_POWER_REPORT_ITEMS_PER_BLOCK:
        return ()
    isolated_count = sum(
        len(items[index].body.strip()) < 200
        and len(items[index].covered_fact_ids) <= 1
        and len(items[index].covered_story_ids) <= 1
        for index in power_indexes
    )
    return power_indexes if isolated_count >= 2 else ()


def fragmented_power_synthesis_item_indexes(
    items: Sequence[Any],
    presentation_plan: Any | None,
) -> tuple[int, ...]:
    """Find a reader-level power topic split beyond its existing three-item target."""
    composition = getattr(presentation_plan, "composition", None)
    records = tuple(getattr(composition, "fact_records", ()) or ())
    required_fact_ids = {
        str(fact.fact_id) for fact in (getattr(presentation_plan, "required_facts", ()) or ())
    }
    if not records or not required_fact_ids:
        return ()

    from src.publication.digest_composition import _core_service_domains

    fact_groups: dict[tuple[str, ...], set[str]] = {}
    for record in records:
        fact_id = str(record.fact_id)
        if fact_id not in required_fact_ids:
            continue
        domains = tuple(sorted(_core_service_domains(record)))
        if "power" in domains:
            fact_groups.setdefault(domains, set()).add(fact_id)

    indexes: set[int] = set()
    for fact_ids in fact_groups.values():
        if len(fact_ids) < 4:
            continue
        assigned = {
            index
            for index, item in enumerate(items)
            if fact_ids.intersection(str(fid) for fid in item.covered_fact_ids)
        }
        if len(assigned) > MAX_POWER_REPORT_ITEMS_PER_BLOCK:
            indexes.update(assigned)
    return tuple(sorted(indexes))


# Each service here has at most a few shutdown reports a day. Two short items on the
# same missing service read as a repeat; electricity has its own finding above.
_MISSING_SERVICES = {
    "heating": r"(?:отоплени\w*|тепла)",
    "water": r"(?:воды|водоснабжени\w*)",
    "gas": r"(?:газа|газоснабжени\w*)",
}
_ABSENCE_RES = {
    # «нет света и отопления» and «отопления нет»; a comma ends the list, so
    # «нет света, газ есть» does not mark gas.
    service: re.compile(
        rf"\b(?:нет|без)\s+(?:\w+\s+(?:и\s+)?){{0,3}}?{word}\b|\b{word}\s+(?:\w+\s+)?нет\b",
        re.IGNORECASE,
    )
    for service, word in _MISSING_SERVICES.items()
}
_SHORT_SERVICE_ITEM_CHARS = 250
_WHOLE_CITY_RE = re.compile(r"\b(?:по\s+всему|во\s+вс[её]м|весь)\s+город", re.IGNORECASE)


def repeated_outage_item_indexes(items: Sequence[Any]) -> tuple[int, ...]:
    """Find short items that repeat a service outage already reported city-wide.

    Reports about two named places stay separate: each is its own news.
    """
    found: set[int] = set()
    for pattern in _ABSENCE_RES.values():
        indexes = [i for i, it in enumerate(items) if pattern.search(f"{it.headline}. {it.body}")]
        short = [i for i in indexes if len(items[i].body) < _SHORT_SERVICE_ITEM_CHARS]
        if len(short) > 1 and any(
            _WHOLE_CITY_RE.search(f"{items[i].headline}. {items[i].body}") for i in indexes
        ):
            found.update(short)
    return tuple(sorted(found))


_SCHEDULE_DATES_RE = re.compile(
    r"\b(?:с\s+)?(\d{1,2})\s*(?:[-–—]|по|до)\s*(\d{1,2})\s+(?:январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)",
    re.IGNORECASE,
)
_SCHEDULE_HOURS_RE = re.compile(r"\bс\s+(\d{1,2}:\d{2})\s+до\s+(\d{1,2}:\d{2})")


def _repeated_schedule(body: str) -> str:
    """Return a schedule (dates and hours) that one item states in two sentences."""
    seen: set[tuple[str, ...]] = set()
    for sentence in re.split(r"(?<=[.!?;])\s+", body):
        dates, hours = _SCHEDULE_DATES_RE.search(sentence), _SCHEDULE_HOURS_RE.search(sentence)
        if not dates or not hours:
            continue
        key = (*dates.groups(), *(value.zfill(5) for value in hours.groups()))
        if key in seen:
            return f"{key[0]}–{key[1]}, {key[2]}–{key[3]}"
        seen.add(key)
    return ""


_VOLTAGE_DETAIL_RE = re.compile(
    r"(?<![\d:])(?P<first>\d{2,3})(?:\s*[-–—]\s*(?P<second>\d{2,3}))?"
    r"\s*(?:вольт(?:а|ов)?|в)(?![а-яёa-z])",
    re.IGNORECASE,
)


def _voltage_details(text: str) -> set[str]:
    return {
        match["first"] + ("-" + match["second"] if match["second"] else "")
        for match in _VOLTAGE_DETAIL_RE.finditer(text)
    }


def _repeated_measurement_warnings(
    draft: DigestNarrativeDraft,
    presentation_plan: Any | None,
) -> list[DigestQualityWarning]:
    # Only a unique approved fact establishes ownership. Equal measurements
    # from separate reports are legitimate; raw number counts prove nothing.
    owners: dict[str, set[str]] = {}
    for fact in getattr(presentation_plan, "required_facts", ()):
        for detail in _voltage_details(fact.text):
            owners.setdefault(detail, set()).add(fact.fact_id)
    warnings = []
    for detail, fact_ids in owners.items():
        if len(fact_ids) != 1:
            continue
        occurrences = [
            (block, index, item)
            for block in draft.blocks
            for index, item in enumerate(block.items)
            if detail in _voltage_details(f"{item.headline} {item.body}")
        ]
        mentions = sum(
            max(
                1,
                sum(
                    match["first"] + ("-" + match["second"] if match["second"] else "") == detail
                    for match in _VOLTAGE_DETAIL_RE.finditer(item.body)
                ),
            )
            for _, _, item in occurrences
        )
        if mentions < 2:
            continue
        for block, index, item in occurrences:
            warnings.append(
                DigestQualityWarning(
                    code="REPEATED_SUPPORTED_MEASUREMENT",
                    message=(
                        "A voltage measurement owned by one approved fact appears in multiple "
                        "items. Retain it once in its grounded item; do not remove other facts."
                    ),
                    block_id=block.block_id,
                    item_index=index,
                    headline=item.headline,
                )
            )
    return warnings


def _missing_message_time_warnings(
    draft: DigestNarrativeDraft, presentation_plan: Any | None
) -> list[DigestQualityWarning]:
    """Ask the editor for the time of a live safety report; one time per item is enough."""
    from src.publication.digest_message_time import sent_clock

    clocks = {
        str(fact.fact_id): clock
        for fact in getattr(presentation_plan, "required_facts", ())
        if (clock := sent_clock(fact.text))
    }
    warnings = []
    for block in draft.blocks if clocks else ():
        for index, item in enumerate(block.items):
            expected = {
                clocks[str(fact_id)] for fact_id in item.covered_fact_ids if str(fact_id) in clocks
            }
            visible = {
                f"{int(hour):02d}:{minute}"
                for hour, minute in re.findall(
                    r"\b(\d{1,2})[:.](\d{2})\b", f"{item.headline} {item.body}"
                )
            }
            if expected and not expected & visible:
                warnings.append(
                    DigestQualityWarning(
                        code="MESSAGE_TIME_MISSING",
                        message=(
                            f"Say when residents reported it: около {min(expected)}. Do not "
                            "mention the message itself; keep every other fact."
                        ),
                        block_id=block.block_id,
                        item_index=index,
                        headline=item.headline,
                    )
                )
    return warnings


_RELATIVE_DAY_RE = re.compile(r"\b(?:сегодня|вчера|завтра|сейчас)\b", re.IGNORECASE)


def _historical_relative_day(item: Any, evidence: Mapping[str, PublicationEvidence]) -> str:
    """Find a relative day copied from a pre-window report into item prose."""
    for support_id in item.cited_support_ids:
        source = evidence.get(support_id)
        if source is None or source.reporting_window_role != "historical_source":
            continue
        source_text = f"{source.text} {source.source_text or ''}".casefold()
        words = set(_RELATIVE_DAY_RE.findall(source_text))
        if not words:
            continue
        source_stems = {token[:5] for token in re.findall(r"\w{4,}", source_text)}
        for sentence in re.split(r"(?<=[.!?;])\s+", item.body):
            found = words.intersection(_RELATIVE_DAY_RE.findall(sentence.casefold()))
            shared = source_stems.intersection(
                token[:5] for token in re.findall(r"\w{4,}", sentence.casefold())
            )
            if found and len(shared) >= 2:
                return str(sorted(found)[0])
    return ""


def audit_digest_prose_quality(
    draft: DigestNarrativeDraft,
    evidence: Mapping[str, PublicationEvidence],
    presentation_plan: Any | None = None,
    *,
    edition_slug: str = "",
) -> DigestProseQualityAudit:
    """Run prose diagnostics on a narrative digest draft; _BLOCKING_PROSE_CODES block it."""
    warnings = _repeated_measurement_warnings(draft, presentation_plan)
    warnings.extend(_missing_message_time_warnings(draft, presentation_plan))

    detail_item_count = 0
    multi_story_item_count = 0
    single_story_item_count = 0
    covered_stories_detail = 0

    for block in draft.blocks:
        power_item_indexes = tuple(
            sorted(
                set(fragmented_power_report_item_indexes(block.items))
                | set(fragmented_power_synthesis_item_indexes(block.items, presentation_plan))
            )
        )
        if power_item_indexes:
            for item_index in power_item_indexes:
                warnings.append(
                    DigestQualityWarning(
                        code="FRAGMENTED_SERVICE_REPORTS",
                        message=(
                            "Power observations include isolated items or repeated broad service labels. "
                            "Review the overlapping subjects together: combine compatible reports, "
                            "or give genuinely distinct developments informative labels. "
                            "Preserve every distinct report, scope, uncertainty and detail; "
                            "a shared service does not establish fact equivalence."
                        ),
                        block_id=block.block_id,
                        item_index=item_index,
                        headline=block.items[item_index].headline,
                    )
                )
        for item_index in repeated_outage_item_indexes(block.items):
            if item_index in power_item_indexes:
                continue
            warnings.append(
                DigestQualityWarning(
                    code="FRAGMENTED_SERVICE_REPORTS",
                    message=(
                        "Several short items of this rubric report the same missing service "
                        "(heating, water or gas). Combine them into one item: state the shared "
                        "condition once, then keep each place, time, speaker and difference."
                    ),
                    block_id=block.block_id,
                    item_index=item_index,
                    headline=block.items[item_index].headline,
                )
            )
        for idx, item in enumerate(block.items):
            repeated_schedule = _repeated_schedule(item.body)
            if repeated_schedule:
                warnings.append(
                    DigestQualityWarning(
                        code="REPEATED_SCHEDULE",
                        message=(
                            f"The item states the same schedule ({repeated_schedule}) in two "
                            "sentences. State it once and join the facts that share it; keep "
                            "every distinct place, cause and source."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )
            unquoted_text = _ATTRIBUTION_QUOTED_SPAN_RE.sub(" ", f"{item.headline} {item.body}")
            if _ATTRIBUTION_AGREEMENT_RE.search(unquoted_text):
                warnings.append(
                    DigestQualityWarning(
                        code="ATTRIBUTION_AGREEMENT",
                        message=(
                            "Correct the subject-verb number in the attribution while preserving "
                            "the supported source role; for example, «жители сообщают» is plural."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )
            if _NAMED_CHAT_META.search(f"{item.headline} {item.body}"):
                warnings.append(
                    DigestQualityWarning(
                        code="SOURCE_PROCESS_DESCRIPTION",
                        message="State the supported news with natural attribution instead of describing its chat container.",
                        block_id=block.block_id,
                        item_index=idx,
                    )
                )
            detail_item_count += 1
            num_covered = len(item.covered_story_ids)
            covered_stories_detail += num_covered
            if num_covered > 1:
                multi_story_item_count += 1
            elif num_covered == 1:
                single_story_item_count += 1

            cited = [evidence[sid] for sid in item.cited_support_ids if sid in evidence]
            from src.publication.digest_reporting_context import ambiguous_passing_fare

            if ambiguous_passing_fare(
                item.body, [source.text for source in cited if source.publication_use == "PUBLISH"]
            ):
                warnings.append(
                    DigestQualityWarning(
                        code="AMBIGUOUS_PASSING_BUS_FARE",
                        message=(
                            "Clarify the paid leg for the passing-bus price in its sentence. "
                            "Keep the supplied same-leg comparison; final bus destinations "
                            "are not the purchased fare destination."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if len(item.body) > 650 and len(item.covered_fact_ids) >= 4:
                # A split must fit the same per-block power limit that the
                # fragmentation finding enforces; state the remaining room.
                power_indexes = [
                    other
                    for other, candidate in enumerate(block.items)
                    if _POWER_REPORT_RE.search(f"{candidate.headline} {candidate.body}")
                ]
                if idx in power_indexes:
                    room = MAX_POWER_REPORT_ITEMS_PER_BLOCK - (len(power_indexes) - 1)
                    split_advice = (
                        f"regroup it into at most {room} cohesive passages with distinct "
                        "subjects (for example outage durations versus intermittent supply); "
                        f"the block already has {len(power_indexes) - 1} other electricity item(s)"
                        if room >= 2
                        else "tighten it into one cohesive passage that groups places by shared "
                        "status or duration; do not split it, because the block already has "
                        f"{len(power_indexes) - 1} other electricity items"
                    )
                else:
                    split_advice = (
                        "regroup it into two or three cohesive passages by service or locality"
                    )
                warnings.append(
                    DigestQualityWarning(
                        code="OVERLONG_SYNTHESIS",
                        message=(
                            f"This {len(item.body)}-character item covers "
                            f"{len(item.covered_fact_ids)} required facts. If the evidence supports "
                            f"it, {split_advice}. Do not add single-report items or headings that "
                            "rephrase another item's subject. Keep every fact exactly once and "
                            "avoid a street-by-street list."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _check_duplicated_attribution(item.headline, item.body):
                warnings.append(
                    DigestQualityWarning(
                        code="DUPLICATED_ATTRIBUTION",
                        message="Headline and body both contain conversational attribution phrases.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _check_question_as_meta_news(item.headline, item.body, cited):
                warnings.append(
                    DigestQualityWarning(
                        code="QUESTION_AS_META_NEWS",
                        message="Headline frames a resident question as meta-news about resident inquiries.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _check_redundant_headline_in_body(item.headline, item.body):
                warnings.append(
                    DigestQualityWarning(
                        code="REDUNDANT_HEADLINE_IN_BODY",
                        message="Body begins by repeating the headline verbatim.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            item_full_text = f"{item.headline} {item.body}"
            source_meta_match = _SOURCE_META_NARRATION_RE.search(item_full_text)
            if source_meta_match:
                warnings.append(
                    DigestQualityWarning(
                        code="SOURCE_META_NARRATION",
                        message=(
                            f"Phrase «{source_meta_match.group(0)}» narrates how reports arrived. "
                            "State the supported city fact directly and keep only the attribution "
                            "needed to preserve its source or uncertainty. Do not infer that an "
                            "unnamed location is different from another place."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            relative_day = _historical_relative_day(item, evidence)
            if relative_day:
                warnings.append(
                    DigestQualityWarning(
                        code="HISTORICAL_RELATIVE_DAY",
                        message=(
                            f"«{relative_day}» is copied from a report observed before this "
                            "digest's window, so it does not mean the digest date. Keep the "
                            "report's own sequence without dating it to today, e.g. «накануне … "
                            "на следующий день», or omit the relative day."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _TECHNICAL_TOKEN_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="RAW_TECHNICAL_TOKEN",
                        message="Headline or body contains raw internal identifier/token.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _TEMPORAL_CHAIN_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="TEMPORAL_REPLAY_CHAIN",
                        message="Headline or body contains repetitive temporal replay chain (e.g. 'ранее также').",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            repeated_attribution_count = _repeated_body_attribution_count(item.body)
            if repeated_attribution_count > 0:
                restatement_label = (
                    "restatement" if repeated_attribution_count == 1 else "restatements"
                )
                warnings.append(
                    DigestQualityWarning(
                        code="REPETITIVE_BODY_ATTRIBUTION",
                        message=(
                            f"A pronoun repeats an attribution for the same source "
                            f"({repeated_attribution_count} redundant {restatement_label}). Keep "
                            "one frame when the source and certainty are unchanged; retain separate "
                            "attribution when the speaker, location scope, or certainty changes. "
                            "Never turn a resident report into an unqualified fact."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _CHAT_SLANG_OR_METADATA_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="CHAT_SLANG_OR_METADATA",
                        message="Headline or body contains conversational chat slang or emoji chatter.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _CLASSIFIED_AD_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="CLASSIFIED_AD_LEAK",
                        message="Headline or body contains classified advertisement phrases.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _PROFANITY_AND_ABUSE_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="PROFANITY_OR_ABUSIVE_LANGUAGE",
                        message="Headline or body contains profanity, abusive language, or severe chat toxicity.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            foreign_fragments = unexpected_script_fragments(item_full_text)
            if foreign_fragments:
                warnings.append(
                    DigestQualityWarning(
                        code="UNEXPECTED_SCRIPT_IN_TEXT",
                        message=(
                            "Headline or body contains characters from an alphabet other than "
                            f"Cyrillic or Latin ({', '.join(foreign_fragments)}). Replace the "
                            "fragment with Russian wording supported by the cited facts or "
                            "remove it; add no new facts."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            not_places = tuple(
                dict.fromkeys(
                    hint
                    for part in (item.headline, item.body)
                    for hint in non_places_presented_as_places(edition_slug, part or "")
                )
            )
            if not_places:
                warnings.append(
                    DigestQualityWarning(
                        code="NON_PLACE_NAME_AS_PLACE",
                        message=(
                            "This item presents a word as a place, but the city profile says it "
                            f"is not one ({'; '.join(not_places)}). Remove the word and keep the "
                            "report with the places that remain; add no new place."
                        ),
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            if _MALFORMED_CHAT_SYNTAX_RE.search(item_full_text):
                warnings.append(
                    DigestQualityWarning(
                        code="MALFORMED_CHAT_SYNTAX",
                        message="Headline or body contains malformed chat reply markers or broken grammar substitutions.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

            norm_hl = " ".join(item.headline.strip().casefold().split()).rstrip(" :.-")
            if _GENERIC_HEADLINE_RE.match(norm_hl):
                warnings.append(
                    DigestQualityWarning(
                        code="GENERIC_PLACEHOLDER_HEADLINE",
                        message=f"Headline '{item.headline}' is a generic placeholder and lacks specific topical value.",
                        block_id=block.block_id,
                        item_index=idx,
                        headline=item.headline,
                    )
                )

    # Check for repetitive generic headlines across blocks
    all_headlines = [
        item.headline.strip()
        for block in draft.blocks
        for item in block.items
        if item.headline and item.headline.strip()
    ]
    from collections import Counter

    hl_counts = Counter(" ".join(h.casefold().split()).rstrip(" :.-") for h in all_headlines)
    for norm_h, count in hl_counts.items():
        if count > 1:
            matching_hl = next(
                h for h in all_headlines if " ".join(h.casefold().split()).rstrip(" :.-") == norm_h
            )
            warnings.append(
                DigestQualityWarning(
                    code="REPETITIVE_GENERIC_HEADLINES",
                    message=f"Headline '{matching_hl}' is repeated {count} times across digest items.",
                    headline=matching_hl,
                )
            )

    # Check total text budget
    total_text_chars = sum(
        len(h) + len(b)
        for h, b in ((item.headline, item.body) for block in draft.blocks for item in block.items)
    )
    if total_text_chars > 3900:
        warnings.append(
            DigestQualityWarning(
                code="DIGEST_OVER_BUDGET",
                message=f"Total digest items character length ({total_text_chars}) exceeds Telegram single-post budget (max 3900 chars).",
            )
        )

    dashboard_group_count = 0
    covered_stories_dash = 0
    if presentation_plan is not None:
        sit_plan = getattr(presentation_plan, "city_situation", presentation_plan)
        if sit_plan and getattr(sit_plan, "groups", None):
            groups = getattr(sit_plan, "groups", ())
            dashboard_group_count = len(groups)
            covered_stories_dash = sum(len(getattr(g, "covered_story_ids", ())) for g in groups)

    total_stories = covered_stories_detail + covered_stories_dash
    total_units = detail_item_count + dashboard_group_count
    compression_ratio = round(total_stories / total_units, 2) if total_units > 0 else 1.0
    items_per_group = round(detail_item_count / len(draft.blocks), 2) if draft.blocks else 0.0

    return DigestProseQualityAudit(
        version=DIGEST_DIAGNOSTICS_VERSION,
        warnings=tuple(warnings),
        compression_ratio=compression_ratio,
        items_per_group=items_per_group,
        multi_story_item_count=multi_story_item_count,
        single_story_item_count=single_story_item_count,
        dashboard_group_count=dashboard_group_count,
        detail_item_count=detail_item_count,
    )


def audit_rendered_digest(
    artifact: Any,
    draft: DigestNarrativeDraft,
    evidence: Mapping[str, PublicationEvidence],
    presentation_plan: Any,
    coverage_trace: Any,
    *,
    narrative_validation: Any | None = None,
    edition_slug: str = "",
) -> DigestQualityAudit:
    """Audit the whole canonical post; only completed mandatory checks can block.

    Semantic entailment and directory dominance are deliberately explicit
    NOT_EVALUATED outcomes until a reliable checker exists. They are not
    converted to PASS, and they do not suppress legitimate single-source PUBLISH
    community reports.
    """
    from src.publication.renderers import RenderedDigestArtifact

    if not isinstance(artifact, RenderedDigestArtifact):
        raise TypeError("audit_rendered_digest requires RenderedDigestArtifact")

    checks: list[DigestQualityCheck] = []

    def add(
        code: str,
        status: DigestCheckStatus,
        message: str,
        *,
        blocking: bool = False,
        text: str = "",
        evidence_ids: Sequence[str] = (),
    ) -> None:
        checks.append(
            DigestQualityCheck(
                code=code,
                status=status,
                blocking=blocking,
                message=message,
                text=text[:240],
                evidence_ids=tuple(dict.fromkeys(str(value) for value in evidence_ids)),
            )
        )

    prose = audit_digest_prose_quality(
        draft, evidence, presentation_plan, edition_slug=edition_slug
    )
    full_text = artifact.visible_text
    length_ok = artifact.visible_character_count <= 4096 and artifact.utf16_character_count <= 4096
    add(
        "TELEGRAM_SINGLE_POST_LIMIT",
        DigestCheckStatus.PASS if length_ok else DigestCheckStatus.FAIL,
        "Canonical visible post must fit the 4096-character Telegram ceiling.",
        blocking=True,
        text=(
            f"{artifact.visible_character_count} visible characters / "
            f"{artifact.utf16_character_count} UTF-16 units (limit 4096)"
        ),
    )

    entity_ranges = [(entity.offset, entity.offset + entity.length) for entity in artifact.entities]
    entity_valid = all(
        entity.offset >= 0
        and entity.length > 0
        and entity.offset + entity.length <= artifact.utf16_character_count
        for entity in artifact.entities
    ) and all(left[1] <= right[0] for left, right in zip(entity_ranges, entity_ranges[1:]))
    add(
        "TELEGRAM_ENTITY_OFFSETS",
        DigestCheckStatus.PASS if entity_valid else DigestCheckStatus.FAIL,
        "Formatting entity offsets are valid UTF-16 ranges in the canonical visible text.",
        blocking=True,
    )

    story_coverage = float(getattr(coverage_trace, "story_coverage", 0.0))
    add(
        "SELECTED_STORY_COVERAGE",
        DigestCheckStatus.PASS if story_coverage >= 1.0 else DigestCheckStatus.FAIL,
        "Every Story admitted to the frozen presentation plan must be represented.",
        blocking=True,
        text=f"{story_coverage:.3f}",
    )
    fact_coverage = float(getattr(coverage_trace, "material_fact_coverage", 0.0))
    add(
        "MATERIAL_FACT_COVERAGE",
        DigestCheckStatus.PASS if fact_coverage >= 1.0 else DigestCheckStatus.FAIL,
        "Every admitted required material fact must be represented.",
        blocking=True,
        text=f"{fact_coverage:.3f}",
        evidence_ids=tuple(
            support_id
            for fact in getattr(coverage_trace, "facts", ())
            if not getattr(fact, "covered", False)
            for support_id in getattr(fact, "required_support_ids", ())
        ),
    )

    community_publish_ids = {
        str(key)
        for key, value in evidence.items()
        if str(getattr(value, "kind", "")).lower() == "community_report"
        and str(getattr(value, "publication_use", "")).upper() == "PUBLISH"
    }
    fact_trace_by_id = {
        str(getattr(fact, "fact_id", "")): fact for fact in getattr(coverage_trace, "facts", ())
    }
    single_source_uncovered: list[str] = []
    for required_fact in getattr(presentation_plan, "required_facts", ()):
        fact_id = str(getattr(required_fact, "fact_id", ""))
        matched = [
            evidence[support_id]
            for support_id in getattr(required_fact, "support_ids", ())
            if support_id in community_publish_ids and support_id in evidence
        ]
        source_ids = {int(getattr(item, "source_id", 0)) for item in matched}
        if matched and len(source_ids) == 1:
            fact_trace = fact_trace_by_id.get(fact_id)
            if fact_trace is None or not bool(getattr(fact_trace, "covered", False)):
                single_source_uncovered.extend(
                    str(getattr(item, "evidence_id", "")) for item in matched
                )
    add(
        "SINGLE_SOURCE_PUBLISH_COMMUNITY_REPORTS",
        DigestCheckStatus.FAIL if single_source_uncovered else DigestCheckStatus.PASS,
        "Useful single-source PUBLISH community reports remain eligible; lack of corroboration or official confirmation is not an exclusion condition.",
        blocking=True,
        evidence_ids=single_source_uncovered,
    )

    if narrative_validation is not None:
        validation_ok = bool(getattr(narrative_validation, "is_valid", False))
        violations = tuple(getattr(narrative_validation, "violations", ()) or ())
        add(
            "EVIDENCE_AND_COMPOSITION_VALIDATION",
            DigestCheckStatus.PASS if validation_ok else DigestCheckStatus.FAIL,
            "Implemented evidence, composition, relation, and geography hard checks.",
            blocking=True,
            text="; ".join(str(value) for value in violations[:5]),
            evidence_ids=tuple(
                str(value).split(":", 1)[-1]
                for value in violations
                if "support" in str(value).lower() or "fact" in str(value).lower()
            ),
        )
        for diagnostic in getattr(narrative_validation, "not_evaluated", ()) or ():
            add(
                "SEMANTIC_BINDING_NOT_EVALUATED",
                DigestCheckStatus.NOT_EVALUATED,
                "The implementation cannot reliably resolve this semantic binding; it remains visible for review.",
                text=str(diagnostic),
            )
    else:
        add(
            "EVIDENCE_AND_COMPOSITION_VALIDATION",
            DigestCheckStatus.NOT_EVALUATED,
            "Narrative validation result was not provided to the rendered-post audit.",
        )

    item_by_location: dict[tuple[str | None, int | None], Any] = {}
    for block in draft.blocks:
        for index, item in enumerate(block.items):
            item_by_location[(block.block_id, index)] = item
    for warning in prose.warnings:
        warning_item = item_by_location.get((warning.block_id, warning.item_index))
        snippet = ""
        evidence_ids: Sequence[str] = ()
        if warning_item is not None:
            snippet = " ".join(part for part in (warning_item.headline, warning_item.body) if part)
            evidence_ids = tuple(getattr(warning_item, "cited_support_ids", ()))
        is_blocking = warning.code in _BLOCKING_PROSE_CODES
        add(
            warning.code,
            DigestCheckStatus.FAIL,
            warning.message,
            blocking=is_blocking,
            text=snippet or warning.headline or "",
            evidence_ids=evidence_ids,
        )

    duplicate_opening = re.search(
        r"(?m)^(⚡️|⚡|💧|📶|🚌|💥|📌)\s+\1(?:\s|$)", artifact.visible_text
    )
    add(
        "DUPLICATE_LEADING_EMOJI",
        DigestCheckStatus.FAIL if duplicate_opening else DigestCheckStatus.PASS,
        "An item should not repeat the same emoji label at its start.",
        text=duplicate_opening.group(0) if duplicate_opening else "",
    )

    caveat_patterns = (
        re.compile(r"\bна момент подготовки\b", re.IGNORECASE),
        re.compile(r"\bданные?\s+расходятся\b", re.IGNORECASE),
        re.compile(r"\bситуация\s+оста[её]тся\s+сложной\b", re.IGNORECASE),
    )
    repeated_caveat = next(
        (pattern.pattern for pattern in caveat_patterns if len(pattern.findall(full_text)) > 1),
        None,
    )
    add(
        "REPEATED_GENERIC_CAVEAT",
        DigestCheckStatus.FAIL if repeated_caveat else DigestCheckStatus.PASS,
        "Generic uncertainty caveats should not be repeated across the complete post.",
        text=repeated_caveat or "",
    )

    repeated_supports: dict[str, int] = {}
    for block in draft.blocks:
        for item in block.items:
            for support_id in set(getattr(item, "cited_support_ids", ())):
                repeated_supports[support_id] = repeated_supports.get(support_id, 0) + 1
    repeated = tuple(sorted(sid for sid, count in repeated_supports.items() if count > 1))
    add(
        "REPEATED_FACTS_SEMANTIC_REVIEW",
        DigestCheckStatus.NOT_EVALUATED,
        "Shared source references do not establish repeated reader-facing claims; semantic deduplication is not implemented.",
        evidence_ids=repeated,
    )

    directory_signals = sum(
        bool(pattern.search(full_text))
        for pattern in (
            re.compile(r"https?://|www\.", re.IGNORECASE),
            re.compile(r"\+?\d[\d\s()/-]{7,}\d"),
            re.compile(r"\b(?:цена|стоимость|руб(?:лей|\.)?|грн|₽|₴)\b", re.IGNORECASE),
            re.compile(r"\b(?:звоните|запись|заказ|куплю|продам|телефон)\b", re.IGNORECASE),
        )
    )
    add(
        "DIRECTORY_PAYLOAD_DOMINANCE",
        DigestCheckStatus.NOT_EVALUATED if directory_signals >= 2 else DigestCheckStatus.PASS,
        "Automatic checks cannot reliably distinguish a useful local service detail from directory payload.",
        text="directory-like signals detected" if directory_signals >= 2 else "",
    )

    add(
        "SEMANTIC_ENTAILMENT",
        DigestCheckStatus.NOT_EVALUATED,
        "No general semantic entailment checker is available; implemented exact/high-risk hard checks remain authoritative.",
    )

    return DigestQualityAudit(checks=tuple(checks), prose_audit=prose)


@dataclass(frozen=True)
class DigestEditorialReadiness:
    """Advisory observations; absence of findings is not semantic certification."""

    observations: tuple[DigestQualityWarning, ...] = ()
    semantic_review_status: Literal["not_evaluated", "reviewed"] = "not_evaluated"

    def as_metadata(self) -> dict[str, Any]:
        return {
            "semantic_review_status": self.semantic_review_status,
            "observations": [
                {"code": w.code, "block_id": w.block_id, "item_index": w.item_index}
                for w in self.observations
            ],
        }


def assess_digest_editorial_readiness(draft: DigestNarrativeDraft) -> DigestEditorialReadiness:
    return DigestEditorialReadiness(audit_digest_prose_quality(draft, {}).warnings)
