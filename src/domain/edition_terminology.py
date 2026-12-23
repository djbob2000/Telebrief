"""Edition terminology: profile-declared canonical spellings (article-fidelity W6.4).

A city profile may declare ``stable_context.geography.terminology`` as a list of
``{variant, canonical}`` stems. The variant is a word stem that residents misspell or
use colloquially (for example a mistyped technical term); the canonical stem is the
spelling reader text uses. Matching is on the word start, so the ending (case and
inflection) is preserved. Direct quotations are never rewritten.

The module holds no city-specific data: all entries come from the profile.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_SLUG_RE = re.compile(r"[A-Za-z0-9_-]+")
_TERM_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
# Same direct-quote delimiters as the area slang standardizer.
_QUOTED_SPAN_RE = re.compile(r"(«[^«»]*»|\"[^\"]*\"|“[^”]*”|„[^“”]*[“”])")
# A word of a quoted name: capitalised or starting with a digit («7Телеком»).
_NAME_WORD_RE = re.compile(r"^(?:[A-ZА-ЯЁЇІЄҐ][\w'’-]*|\d[\w-]*)$")


# A street word before a name sets the case of a feminine adjective name.
_STREET_WORD_RE = r"(?P<street>[Уу]лиц(?P<case>ей|а|ы|е|у))\s+"
_STREET_PREPOSITION_RE = r"(?P<prep>(?<!\w)(?:[Нн]а|[Вв]|[Пп]о|[Сс]о?|[Уу]|[Дд]о|[Оо]т|[Вв]озле|[Оо]коло|[Вв]доль|[Зз]а))\s+"
_ADJECTIVE_ENDINGS = ("ая", "ой", "ую")


@dataclass(frozen=True)
class StreetNameUnification:
    """One street with several names in use; reader text keeps one of them.

    ``stem`` is the reader name as a feminine adjective stem («Центральн»).
    ``adjective_variants`` are other adjective stems of the same street
    («Тверск»): they keep their ending. ``indeclinable_variants`` («Карла Маркса»)
    take the case from the word «улица» or a preposition before them, and stay
    unchanged when neither is present.
    """

    stem: str
    adjective_patterns: tuple[re.Pattern[str], ...]
    indeclinable_patterns: tuple[re.Pattern[str], ...]
    duplicate_pattern: re.Pattern[str]


@dataclass(frozen=True)
class ObjectName:
    """The proper name of an object, such as a water main, that reads like a place."""

    name: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class EditionTerm:
    variant: str
    canonical: str
    pattern: re.Pattern[str]


def _compile_term(variant: str, canonical: str) -> EditionTerm:
    return EditionTerm(
        variant=variant,
        canonical=canonical,
        pattern=re.compile(r"(?<!\w)" + re.escape(variant) + r"([^\W\d_]*)", re.IGNORECASE),
    )


def parse_edition_terminology(items: Any) -> tuple[EditionTerm, ...]:
    """Parse profile entries; malformed entries are ignored rather than applied."""
    if not isinstance(items, list):
        return ()
    terms: list[EditionTerm] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        variant = str(item.get("variant") or "").strip()
        canonical = str(item.get("canonical") or "").strip()
        if (
            not _TERM_RE.fullmatch(variant)
            or not _TERM_RE.fullmatch(canonical)
            or variant == canonical
            or variant.casefold() in seen
        ):
            continue
        seen.add(variant.casefold())
        terms.append(_compile_term(variant, canonical))
    # Longer variants first so that a longer stem is never shadowed by a shorter one.
    return tuple(sorted(terms, key=lambda term: len(term.variant), reverse=True))


def _name_pattern(name: str) -> str:
    return r"\s*".join(re.escape(part) for part in name.split())


def parse_street_name_unification(items: Any) -> tuple[StreetNameUnification, ...]:
    """Parse profile entries; malformed entries are ignored rather than applied."""
    if not isinstance(items, list):
        return ()
    streets: list[StreetNameUnification] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        stem = str(item.get("stem") or "").strip()
        if not _TERM_RE.fullmatch(stem) or not stem[:1].isupper():
            continue
        adjectives = [
            str(value).strip()
            for value in item.get("adjective_variants") or ()
            if _TERM_RE.fullmatch(str(value).strip()) and str(value).strip()[:1].isupper()
        ]
        indeclinables = [
            str(value).strip()
            for value in item.get("indeclinable_variants") or ()
            if str(value).strip()[:1].isupper()
        ]
        if not adjectives and not indeclinables:
            continue
        endings = "|".join(_ADJECTIVE_ENDINGS)
        streets.append(
            StreetNameUnification(
                stem=stem,
                adjective_patterns=tuple(
                    re.compile(r"(?<!\w)" + re.escape(variant) + rf"({endings})(?!\w)")
                    for variant in adjectives
                ),
                indeclinable_patterns=tuple(
                    re.compile(
                        rf"(?:{_STREET_WORD_RE}|{_STREET_PREPOSITION_RE})"
                        + _name_pattern(variant)
                        + r"(?![\w.])"
                    )
                    for variant in sorted(indeclinables, key=len, reverse=True)
                ),
                # «улице Центральной (Центральной)» after a variant was rewritten.
                duplicate_pattern=re.compile(
                    rf"(?<!\w)({re.escape(stem)}(?:{endings}))\s*\(\s*(?:улиц\w*\s+)?"
                    rf"{re.escape(stem)}(?:{endings})\s*\)"
                ),
            )
        )
    return tuple(streets)


def _unify_street(street: StreetNameUnification, text: str) -> str:
    for pattern in street.adjective_patterns:
        text = pattern.sub(lambda match: street.stem + match.group(1), text)

    def indeclinable(match: re.Match[str]) -> str:
        case = match.group("case")
        ending = {"а": "ая", "у": "ую"}.get(case or "", "ой")
        prefix = match.group("street") or match.group("prep")
        return f"{prefix} {street.stem}{ending}"

    for pattern in street.indeclinable_patterns:
        text = pattern.sub(indeclinable, text)
    return street.duplicate_pattern.sub(lambda match: match.group(1), text)


def apply_street_name_unification(text: str, streets: tuple[StreetNameUnification, ...]) -> str:
    """Give each multi-name street one reader name outside direct quotes."""
    if not text or not streets:
        return text
    parts = _QUOTED_SPAN_RE.split(text)
    for index, part in enumerate(parts):
        if index % 2:
            continue
        for street in streets:
            part = _unify_street(street, part)
        parts[index] = part
    return "".join(parts)


def parse_object_names(items: Any) -> tuple[ObjectName, ...]:
    """Parse ``{object, name, variants}`` entries; malformed entries are ignored."""
    if not isinstance(items, list):
        return ()
    names: list[ObjectName] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("object") or "").strip()
        name = str(item.get("name") or "").strip()
        if not _TERM_RE.fullmatch(kind) or not name[:1].isupper():
            continue
        spellings = (name, *(str(value).strip() for value in item.get("variants") or ()))
        alternatives = "|".join(_name_pattern(value) for value in spellings if value)
        names.append(
            ObjectName(
                name=name,
                pattern=re.compile(
                    rf"(?<!\w)(?P<object>(?i:{re.escape(kind)})[^\W\d_]*)\s+"
                    r"(?:(?:на|по|в|к)\s+)?(?:(?:улиц[^\W\d_]*|ул\.)\s*)?"
                    rf"[«\"“„]?(?:{alternatives})(?!\w)[»\"”]?"
                ),
            )
        )
    return tuple(names)


def apply_object_names(text: str, names: tuple[ObjectName, ...]) -> str:
    """Write «водовода на Самотёк» as «водовода «Самотёк»» outside direct quotes."""
    for entry in names:
        quoted = [match.span() for match in _QUOTED_SPAN_RE.finditer(text)]

        def restore(
            match: re.Match[str],
            entry: ObjectName = entry,
            quoted: list[tuple[int, int]] = quoted,
        ) -> str:
            if any(start < match.start() < end for start, end in quoted):
                return match.group()
            return f"{match['object']} «{entry.name}»"

        text = entry.pattern.sub(restore, text)
    return text


def _load_geography(edition_slug: str) -> dict[str, Any]:
    slug = (edition_slug or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        return {}
    path = Path("data/city_profiles") / f"{slug}.yaml"
    try:
        with open(path, encoding="utf-8") as handle:
            profile = yaml.safe_load(handle) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(profile, dict):
        return {}
    stable = profile.get("stable_context")
    geography = stable.get("geography") if isinstance(stable, dict) else None
    return geography if isinstance(geography, dict) else {}


@lru_cache(maxsize=16)
def load_street_name_unification(edition_slug: str) -> tuple[StreetNameUnification, ...]:
    """Load the checked-in profile's multi-name streets for one edition slug."""
    return parse_street_name_unification(
        _load_geography(edition_slug).get("street_name_unification")
    )


@lru_cache(maxsize=16)
def load_edition_terminology(edition_slug: str) -> tuple[EditionTerm, ...]:
    """Load the checked-in profile's terminology for one edition slug."""
    return parse_edition_terminology(_load_geography(edition_slug).get("terminology"))


@lru_cache(maxsize=16)
def load_object_names(edition_slug: str) -> tuple[ObjectName, ...]:
    """Load the checked-in profile's named objects for one edition slug."""
    return parse_object_names(_load_geography(edition_slug).get("object_names"))


@lru_cache(maxsize=16)
def load_street_names(edition_slug: str) -> tuple[str, ...]:
    """Load every name and alias of the profile's street gazetteer."""
    gazetteer = _load_geography(edition_slug).get("street_gazetteer")
    entries = gazetteer.get("entries") if isinstance(gazetteer, dict) else None
    names: list[str] = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        names.append(str(entry.get("canonical_name") or ""))
        for alias in entry.get("aliases") or ():
            names.append(str(alias.get("text") or "") if isinstance(alias, dict) else str(alias))
    return tuple(dict.fromkeys(name for name in names if name))


def standardize_object_names(text: str, edition_slug: str) -> str:
    """Keep the name of a declared object from reading as a street or district."""
    return apply_object_names(text, load_object_names(edition_slug)) if text else text


def _replace_term(term: EditionTerm, text: str) -> str:
    def substitute(match: re.Match[str]) -> str:
        canonical = term.canonical
        if match.group(0)[:1].isupper():
            canonical = canonical[:1].upper() + canonical[1:]
        return canonical + match.group(1)

    return term.pattern.sub(substitute, text)


def _is_quoted_name(span: str) -> bool:
    """Whether a quoted span is a short proper name («Онэт», «Мир Телеком»), not speech."""
    words = span[1:-1].split()
    return 1 <= len(words) <= 3 and all(_NAME_WORD_RE.match(word) for word in words)


def apply_edition_terminology(text: str, terms: tuple[EditionTerm, ...]) -> str:
    """Replace declared variants outside direct quotes, keeping case and endings.

    A quoted short proper name, such as a provider or shop name in typographic
    quotes, is typography rather than direct speech, so it is rewritten too.
    """
    if not text or not terms:
        return text
    parts = _QUOTED_SPAN_RE.split(text)
    for index, part in enumerate(parts):
        if index % 2 and not _is_quoted_name(part):
            continue
        for term in terms:
            part = _replace_term(term, part)
        parts[index] = part
    return "".join(parts)


def standardize_edition_terminology(text: str, edition_slug: str) -> str:
    """Apply the edition's declared canonical spellings to reader-facing text.

    A street with several names in use (an old and a new name) also gets one
    reader name, so that one item never reads as two different streets. A named
    object, such as a water main, keeps its name in quotes and loses a street word.
    """
    text = standardize_object_names(text, edition_slug)
    text = apply_edition_terminology(text, load_edition_terminology(edition_slug))
    return apply_street_name_unification(text, load_street_name_unification(edition_slug))


def canonical_term_fields(edition_slug: str, text: str) -> list[str]:
    """Return ``variant -> canonical`` advisories for variants present in writer material."""
    if not text:
        return []
    return [
        f"{term.variant} -> {term.canonical}"
        for term in load_edition_terminology(edition_slug)
        if term.pattern.search(text)
    ]


@lru_cache(maxsize=1)
def _profile_terms() -> tuple[EditionTerm, ...]:
    """Terminology of every checked-in city profile."""
    terms: list[EditionTerm] = []
    for path in sorted(Path("data/city_profiles").glob("*.yaml")):
        terms.extend(load_edition_terminology(path.stem))
    return tuple(terms)


def terminology_variant_spellings(text: str) -> tuple[str, ...]:
    """Spell a canonical term back as each declared variant, keeping its ending.

    Reader text uses the canonical spelling while sources keep the variant, so a
    claim check that compares a quoted name («Онет») with its sources also tries
    the variant spelling («Онэт»). This is a spelling fold like ё/е, not a new
    source of support. Returns an empty tuple when no canonical stem occurs.
    """
    if not text:
        return ()
    spellings: list[str] = []
    for term in _profile_terms():
        reverse = _compile_term(term.canonical, term.variant)
        if reverse.pattern.search(text):
            spellings.append(_replace_term(reverse, text))
    return tuple(dict.fromkeys(spellings))
