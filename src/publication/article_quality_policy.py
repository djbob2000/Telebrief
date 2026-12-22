"""Canonical policy for reader-quality findings in Event-First articles.

Evidence Boundary findings are intentionally absent from this registry; they
remain governed by ``article_validator``.  A reader-quality code that is not
registered here is a configuration error and must never be treated as safe.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, Mapping

ArticleQualitySeverity = Literal["repair", "warning", "blocking"]
ArticleQualityRepairScope = Literal[
    "unit",
    "support_units",
    "story_unit",
    "whole_draft",
    "none",
]
ArticleQualityPublicationEffect = Literal[
    "repair_recommended",
    "block_publication",
    "readiness_incomplete",
    "diagnostic_only",
]


class ArticleQualityPolicyError(ValueError):
    """Raised when a reader-quality finding has no valid shared policy."""


@dataclass(frozen=True)
class ArticleQualityFindingPolicy:
    """Reader-facing response assigned to one deterministic quality code."""

    finding_class: str
    severity: ArticleQualitySeverity
    repair_scope: ArticleQualityRepairScope
    publication_effect: ArticleQualityPublicationEffect
    description: str


_POLICIES: dict[str, ArticleQualityFindingPolicy] = {
    "CONTRADICTORY_SERVICE_STATE": ArticleQualityFindingPolicy(
        "service_consistency",
        "blocking",
        "unit",
        "block_publication",
        "Opposing service states need an explicit localized contrast.",
    ),
    "THEME_MISMATCHED_SECTION": ArticleQualityFindingPolicy(
        "theme_placement",
        "repair",
        "support_units",
        "repair_recommended",
        "A paragraph cites support whose known theme does not fit the section.",
    ),
    "UNCLASSIFIED_STORY_IN_CONNECTIVITY_SECTION": ArticleQualityFindingPolicy(
        "theme_placement",
        "repair",
        "support_units",
        "repair_recommended",
        "A paragraph in the connectivity section has no known thematic link.",
    ),
    "DUPLICATE_ARTICLE_HEADING": ArticleQualityFindingPolicy(
        "article_structure",
        "repair",
        "unit",
        "repair_recommended",
        "A heading repeats the title or another section heading.",
    ),
    "UNDEVELOPED_LEAD_PROMISE": ArticleQualityFindingPolicy(
        "lead_alignment",
        "repair",
        "unit",
        "repair_recommended",
        "The lead promises a key storyline that the article does not develop.",
    ),
    "ARTICLE_INVENTORY_RHYTHM": ArticleQualityFindingPolicy(
        "paragraph_rhythm",
        "repair",
        "unit",
        "repair_recommended",
        "A run of one-sentence paragraphs from separate Stories prompts review but does not prove an inventory.",
    ),
    "REVIEW_RELATIVE_TIME_WORD": ArticleQualityFindingPolicy(
        "temporal_reference",
        "repair",
        "unit",
        "repair_recommended",
        "In a period review a relative day or interval is not dated to its source.",
    ),
    "QUOTE_ROLL_PARAGRAPH": ArticleQualityFindingPolicy(
        "quote_count_heuristic",
        "repair",
        "unit",
        "repair_recommended",
        "A paragraph contains more than two quote spans; review whether speech should be synthesized.",
    ),
    "CONSECUTIVE_DIRECT_SPEECH_ROLL": ArticleQualityFindingPolicy(
        "direct_speech_structure",
        "blocking",
        "unit",
        "block_publication",
        "Consecutive direct-speech spans are joined only by list punctuation.",
    ),
    "ARTICLE_PLACE_AREA_MISMATCH": ArticleQualityFindingPolicy(
        "geography_consistency",
        "blocking",
        "unit",
        "block_publication",
        "A paragraph assigns a place or street to the wrong area.",
    ),
    "UNEXPECTED_SCRIPT_IN_TEXT": ArticleQualityFindingPolicy(
        "language_integrity",
        "blocking",
        "unit",
        "block_publication",
        "A unit contains a word or characters from an alphabet other than Cyrillic or Latin.",
    ),
    "WEEKDAY_DATE_MISMATCH": ArticleQualityFindingPolicy(
        "temporal_reference",
        "repair",
        "unit",
        "repair_recommended",
        "The weekday contradicts its date, and no cited support establishes the date.",
    ),
    "LOCAL_PLACE_GOVERNMENT": ArticleQualityFindingPolicy(
        "geography_precision",
        "repair",
        "unit",
        "repair_recommended",
        "A known local place name uses the wrong preposition or declined form.",
    ),
    "HEADING_AREA_MISMATCH": ArticleQualityFindingPolicy(
        "geography_consistency",
        "blocking",
        "unit",
        "block_publication",
        "A section heading names areas that the profile shows do not contain its places.",
    ),
    "HEADING_AREA_SCOPE": ArticleQualityFindingPolicy(
        "geography_consistency",
        "repair",
        "unit",
        "repair_recommended",
        "Prose names an area that the section heading leaves out, outside a contrast with a heading area.",
    ),
    "NON_PLACE_NAME_AS_PLACE": ArticleQualityFindingPolicy(
        "geography_consistency",
        "blocking",
        "unit",
        "block_publication",
        "A word the profile lists as not a place (an address, nickname, masked swear word or unconfirmed street) is presented as a place.",
    ),
    "ARTICLE_AREA_BEFORE_STREET_ORDER": ArticleQualityFindingPolicy(
        "geography_precision",
        "repair",
        "unit",
        "repair_recommended",
        "A paragraph introduces a street before its area.",
    ),
    "PRIVATE_SECTOR_AREA_UNSPECIFIED": ArticleQualityFindingPolicy(
        "geography_precision",
        "repair",
        "unit",
        "repair_recommended",
        "Clarify that the source did not name a district; do not infer one.",
    ),
    "UNQUOTED_COMMERCIAL_PROVIDER_NAME": ArticleQualityFindingPolicy(
        "name_typography",
        "repair",
        "unit",
        "repair_recommended",
        "A supported provider name needs typographic quotation marks.",
    ),
    "UNQUOTED_ORGANIZATION_NAME": ArticleQualityFindingPolicy(
        "name_typography",
        "repair",
        "unit",
        "repair_recommended",
        "A cited utility organization name needs its source form in typographic quotes.",
    ),
    "COLLOQUIAL_AUTHOR_PROSE": ArticleQualityFindingPolicy(
        "author_register",
        "repair",
        "unit",
        "repair_recommended",
        "Colloquial wording in author prose can be reviewed while direct speech remains exact.",
    ),
    "INCOMPLETE_QUANTITY_PHRASE": ArticleQualityFindingPolicy(
        "sentence_completeness",
        "repair",
        "unit",
        "repair_recommended",
        "A trailing quantity heuristic suggests checking for an omitted unit or counted noun.",
    ),
    "OVERLOADED_ROSTER_PARAGRAPH": ArticleQualityFindingPolicy(
        "structural_service_roster",
        "blocking",
        "unit",
        "block_publication",
        "A multi-place service sentence lists source-backed states without a narrative relation.",
    ),
    "MULTI_SENTENCE_ADDRESS_STATUS_ROSTER": ArticleQualityFindingPolicy(
        "structural_service_roster",
        "blocking",
        "support_units",
        "block_publication",
        "Several same-service place states appear in separate sentences without narrative relation.",
    ),
    "DIRECTORY_TIMETABLE_SECTION": ArticleQualityFindingPolicy(
        "structural_directory_dominance",
        "blocking",
        "support_units",
        "block_publication",
        "Source-backed routine listings dominate the section rather than supporting a city-life narrative.",
    ),
    "CROSS_SECTION_REPETITION": ArticleQualityFindingPolicy(
        "repetition",
        "repair",
        "unit",
        "repair_recommended",
        "A supported fact repeats in another section without a new detail.",
    ),
    "REPEATED_CENTRAL_THESIS": ArticleQualityFindingPolicy(
        "repetition",
        "repair",
        "support_units",
        "repair_recommended",
        "The article repeats its central point without new development.",
    ),
    "MISSING_DEVELOP_STORY": ArticleQualityFindingPolicy(
        "coverage_readiness",
        "repair",
        "story_unit",
        "readiness_incomplete",
        "A key planned storyline is missing from the article.",
    ),
    "MISSING_DETAIL_SUPPORT": ArticleQualityFindingPolicy(
        "detail_retention",
        "repair",
        "unit",
        "repair_recommended",
        "A planned concrete detail is absent from an otherwise represented story.",
    ),
    # article-fidelity W1
    "RELATIVE_TIME_COPIED": ArticleQualityFindingPolicy(
        "temporal_reference",
        "repair",
        "unit",
        "repair_recommended",
        "A paragraph copies the chat's elapsed time («N минут назад», «только что»); date it or state the time of day.",
    ),
    "REDUNDANT_PARAGRAPH": ArticleQualityFindingPolicy(
        "repetition",
        "repair",
        "unit",
        "repair_recommended",
        "A paragraph restates the previous paragraph with the same supports; merge the passages.",
    ),
    "UNSUPPORTED_OFFICIAL_ACCOUNT": ArticleQualityFindingPolicy(
        "relation_support",
        "repair",
        "unit",
        "repair_recommended",
        "Prose calls an official report the version of an event no cited source connects to it.",
    ),
    "CLOSING_RECAP": ArticleQualityFindingPolicy(
        "repetition",
        "repair",
        "unit",
        "repair_recommended",
        "The last paragraph lists facts the article has already told.",
    ),
    # article-fidelity W2
    "ORDINAL_DURATION_INFLATED": ArticleQualityFindingPolicy(
        "duration_precision",
        "repair",
        "unit",
        "repair_recommended",
        "Prose states a cardinal week or month count where the source gives only the ordinal form.",
    ),
    "HEDGE_DROPPED": ArticleQualityFindingPolicy(
        "epistemic_fidelity",
        "repair",
        "unit",
        "repair_recommended",
        "A hedge or hearsay marker in the source is missing from prose that relies on that source alone.",
    ),
    # article-fidelity W5/W6
    "UNFRAMED_CONFLICTING_ACCOUNTS": ArticleQualityFindingPolicy(
        "source_attribution",
        "repair",
        "unit",
        "repair_recommended",
        "One paragraph states two opposite accounts of one service in one place without a framing.",
    ),
    # article-fidelity W3/W4
    "PLURAL_SOURCE_INFLATION": ArticleQualityFindingPolicy(
        "speaker_count",
        "repair",
        "unit",
        "repair_recommended",
        "A plural subject (residents, locals) rests on the messages of one speaker.",
    ),
    "UNSUPPORTED_SPEAKER_GENDER": ArticleQualityFindingPolicy(
        "speaker_gender",
        "repair",
        "unit",
        "repair_recommended",
        "A female-gender noun is used for a speaker whose own text does not show female gender.",
    ),
    "QUOTE_STARTS_AFTER_MASK": ArticleQualityFindingPolicy(
        "quote_fragment",
        "repair",
        "unit",
        "repair_recommended",
        "A direct quote begins right after a masked word in the source and is a sentence fragment.",
    ),
    "PROFANITY_IN_ARTICLE": ArticleQualityFindingPolicy(
        "profanity",
        "repair",
        "unit",
        "repair_recommended",
        "Profanity or a masked swear word appears in the article text.",
    ),
}

ARTICLE_QUALITY_FINDING_POLICIES: Mapping[str, ArticleQualityFindingPolicy] = MappingProxyType(
    _POLICIES
)


def article_quality_policy(code: str) -> ArticleQualityFindingPolicy:
    """Return the policy for ``code`` or raise instead of silently allowing it."""
    try:
        return ARTICLE_QUALITY_FINDING_POLICIES[code]
    except KeyError as exc:
        raise ArticleQualityPolicyError(
            f"Reader-quality finding code has no policy: {code!r}"
        ) from exc


def validate_article_quality_severity(code: str, severity: str | None) -> str:
    """Validate a supplied severity and return the canonical severity."""
    policy = article_quality_policy(code)
    if severity is not None and severity != policy.severity:
        raise ArticleQualityPolicyError(
            f"Reader-quality finding {code!r} has severity {severity!r}; "
            f"policy requires {policy.severity!r}"
        )
    return policy.severity


def article_quality_policy_metadata(code: str) -> dict[str, str]:
    """Return non-prose policy attributes for preview and publication metadata."""
    policy = article_quality_policy(code)
    return {
        "finding_class": policy.finding_class,
        "severity": policy.severity,
        "repair_scope": policy.repair_scope,
        "publication_effect": policy.publication_effect,
    }


ARTICLE_WHOLE_DRAFT_FINDING_CODES = frozenset(
    code
    for code, policy in ARTICLE_QUALITY_FINDING_POLICIES.items()
    if policy.repair_scope in {"support_units", "whole_draft"}
)
