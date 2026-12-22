"""Repair findings for links and recaps the dossier does not support.

- ``UNSUPPORTED_OFFICIAL_ACCOUNT``: prose calls an official report «the official version» of an
  event that residents described, although no cited source connects the two.
- ``CLOSING_RECAP``: the last paragraph lists facts the article has already told.

Both are sent to the existing editor and never block publication.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.publication.article_context import ArticleEditorialContext
    from src.publication.article_models import StructuredArticleDraft

UNSUPPORTED_OFFICIAL_ACCOUNT = "UNSUPPORTED_OFFICIAL_ACCOUNT"
CLOSING_RECAP = "CLOSING_RECAP"

ARTICLE_LINK_WRITER_RULES = """
10. Separate reports stay separate:
- An official report about a strike and residents' accounts of sounds or blasts are two reports, even on the same night. Give each its own place and source. Never call one «официальная версия», an explanation or a confirmation of the other unless a cited source itself connects them.
- A report that names no place does not belong to the place in the neighboring sentence. «Включили в 20:00» without a location is a citywide or unlocated remark, not a detail of the district you mentioned before it.
- Do not state a condition and its restoration at the same hour as one story («в 20:00 свет был, около 20:00 его снова включили»): these are two residents in different homes; tell them apart or keep one.
- End on the last substantive paragraph. Do not write a final paragraph that lists again what the article has already told (buses, parcels, the shop).
"""

_QUOTE_SPAN_RE = re.compile(r"«[^»]*»|\"[^\"]*\"")
_OFFICIAL_ACCOUNT_RE = re.compile(
    r"\bофициальн\w+\s+(?:верси\w*|объяснени\w*|разгадк\w*)", re.IGNORECASE
)
_NEGATED_RE = re.compile(r"\b(?:нет|не|без|отсутству\w*)\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_CLAUSE_RE = re.compile(r"[,;:—–]\s+|(?<=[.!?…])\s+")
# «по словам одного из жителей» repeats in any article and recaps nothing.
_ATTRIBUTION_CLAUSE_RE = re.compile(
    r"^\W*(?:по\s+(?:словам|сообщени\w*|наблюдени\w*|свидетельств\w*|мнению)|как\s+\w+ют)\b",
    re.IGNORECASE,
)
_MIN_CLAUSE_STEMS = 3
_RECAP_SHARE = 0.6
_MIN_RECAP_CLAUSES = 2


@dataclass(frozen=True)
class LinkFinding:
    code: str
    unit_id: str
    message: str
    support_ids: tuple[str, ...]


def recapped_clauses(closing: str, earlier_paragraphs: list[str]) -> list[str]:
    """Return clauses of the closing paragraph that one earlier sentence already states."""
    from src.publication.article_claim_support import extract_content_stems

    earlier = [
        extract_content_stems(sentence)
        for paragraph in earlier_paragraphs
        for sentence in _SENTENCE_RE.split(paragraph)
        if sentence.strip()
    ]
    recapped = []
    for clause in _CLAUSE_RE.split(closing):
        stems = extract_content_stems(clause)
        if _ATTRIBUTION_CLAUSE_RE.match(clause):
            continue
        if len(stems) < _MIN_CLAUSE_STEMS:
            continue
        if any(len(stems & told) / len(stems) >= _RECAP_SHARE for told in earlier):
            recapped.append(clause.strip())
    return recapped


def composition_link_findings(
    draft: StructuredArticleDraft, context: ArticleEditorialContext
) -> tuple[LinkFinding, ...]:
    """Find an unsupported «official version» and a closing paragraph that only recaps."""
    findings: list[LinkFinding] = []
    paragraphs = [paragraph for section in draft.sections for paragraph in section.paragraphs]
    for index, paragraph in enumerate(paragraphs, start=1):
        support_ids = tuple(
            dict.fromkeys(
                sid
                for sid in (
                    *paragraph.cited_support_ids,
                    *(sid for claim in paragraph.claims for sid in claim.cited_support_ids),
                )
                if sid in context.support_by_id
            )
        )
        for sentence in _SENTENCE_RE.split(_QUOTE_SPAN_RE.sub(" ", str(paragraph.text))):
            if not _OFFICIAL_ACCOUNT_RE.search(sentence) or _NEGATED_RE.search(sentence):
                continue
            supports = [context.support_by_id[sid] for sid in support_ids]
            if any(
                _OFFICIAL_ACCOUNT_RE.search(f"{support.text} {support.source_text or ''}")
                for support in supports
            ):
                continue
            findings.append(
                LinkFinding(
                    code=UNSUPPORTED_OFFICIAL_ACCOUNT,
                    unit_id=f"P{index:03d}",
                    message=(
                        "Абзац называет официальное сообщение версией или объяснением события, "
                        "о котором говорили жители, но источники эту связь не устанавливают."
                    ),
                    support_ids=support_ids,
                )
            )
            break
    if len(paragraphs) >= 4:
        closing = paragraphs[-1]
        recapped = recapped_clauses(
            str(closing.text), [str(paragraph.text) for paragraph in paragraphs[:-1]]
        )
        if len(recapped) >= _MIN_RECAP_CLAUSES:
            findings.append(
                LinkFinding(
                    code=CLOSING_RECAP,
                    unit_id=f"P{len(paragraphs):03d}",
                    message=(
                        "Последний абзац заново перечисляет то, о чём статья уже рассказала. "
                        "Оставьте в нём только новое."
                    ),
                    support_ids=tuple(
                        sid for sid in closing.cited_support_ids if sid in context.support_by_id
                    ),
                )
            )
    return tuple(findings)
