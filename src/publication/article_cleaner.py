"""Deterministic text cleanup utilities for editorial article publications."""

from __future__ import annotations

import re
import unicodedata

# Patterns matching meta-omission phrases where weaker LLMs explain what they omitted
_PARENTHETICAL_META_OMISSION_RE = re.compile(
    r"\s*\([^)]*(?:контактн[а-я]+\s+данн[а-я]+\s+опущен[а-я]*|"
    r"телефон[а-я]*\s+не\s+(?:указыва[а-я]+|привод[а-я]+|публику[а-я]+)|"
    r"контакт[а-я]*\s+скрыт[а-я]*|"
    r"дат[а-я]*\s+не\s+(?:указыва[а-я]+|уточня[а-я]+)|"
    r"номера\s+не\s+публику[а-я]+)[^)]*\)",
    re.IGNORECASE,
)

_CLAUSE_META_OMISSION_RE = re.compile(
    r"\s*,\s*(?:хотя|однако|но)\s+[^.!?]*(?:контактн[а-я]+\s+данн[а-я]+\s+опущен[а-я]*|"
    r"телефон[а-я]*\s+не\s+(?:указыва[а-я]+|привод[а-я]+|публику[а-я]+)|"
    r"контакт[а-я]*\s+скрыт[а-я]*|"
    r"дат[а-я]*\s+не\s+(?:указыва[а-я]+|уточня[а-я]+)|"
    r"номера\s+не\s+публику[а-я]+)",
    re.IGNORECASE,
)

_STANDALONE_META_OMISSION_RE = re.compile(
    r"\b(?:контактн[а-я]+\s+данн[а-я]+\s+опущен[а-я]*|"
    r"телефон[а-я]*\s+не\s+(?:указыва[а-я]+|привод[а-я]+|публику[а-я]+)|"
    r"контакт[а-я]*\s+скрыт[а-я]*|"
    r"дат[а-я]*\s+не\s+(?:указыва[а-я]+|уточня[а-я]+)|"
    r"номера\s+не\s+публику[а-я]+)\b",
    re.IGNORECASE,
)


def strip_leaked_meta_omissions(text: str) -> str:
    """Deterministically remove leaked meta-omission phrases from published prose."""
    if not text:
        return text

    cleaned = _PARENTHETICAL_META_OMISSION_RE.sub("", text)
    cleaned = _CLAUSE_META_OMISSION_RE.sub("", cleaned)
    # Fix any spacing before punctuation
    cleaned = re.sub(r"\s+([.,;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"[ ]{2,}", " ", cleaned)
    return cleaned.strip()


def _is_unexpected_script_letter(char: str) -> bool:
    """True for a letter outside the Latin and Cyrillic alphabets.

    Punctuation, digits, symbols and emoji are not letters and never match.
    """
    if not char.isalpha():
        return False
    name = unicodedata.name(char, "")
    return not name.startswith(("LATIN ", "CYRILLIC "))


def unexpected_script_fragments(text: str) -> tuple[str, ...]:
    """Return runs of letters from alphabets other than Latin and Cyrillic.

    A Russian-language publication can legitimately contain Latin brand names
    and Cyrillic text. Chinese characters (or another script) are a model slip,
    not published prose, and are reported here as exact fragments.
    """
    if not text:
        return ()
    fragments: list[str] = []
    current: list[str] = []
    for char in text + " ":
        if _is_unexpected_script_letter(char):
            current.append(char)
        elif current:
            fragments.append("".join(current))
            current = []
    return tuple(dict.fromkeys(fragments))
