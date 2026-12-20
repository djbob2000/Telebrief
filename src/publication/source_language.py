"""Known words that a model carried over from a source instead of translating them.

Many sources are in Ukrainian, and the prose is in Russian. A writer sometimes only
respells a source word («водогону» → «водогона», «залякування» → «залякивания»), and reads
the plumbing term «переврезка» as the familiar «перевязка». The list is closed. A check of
every word against a Russian dictionary was tried on 60 published articles: it found no
other such word and flagged correct ones («бердянцы», «микропластик»).
"""

from __future__ import annotations

import re

_QUOTED_RE = re.compile(r"(«[^«»]*»|\"[^\"]*\"|“[^”]*”|„[^“”]*[“”])")

_PIPE = r"(?:водовод|водопровод|трубопровод|труб|сет[ьие]|магистрал)"
# (pattern, replacement stem). The ending is kept, so both words must decline alike.
_REPAIRS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bводогон(?=(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b)", re.I), "водопровод"),
    (re.compile(r"\bзаляк(?:ив|ув)ани(?=(?:е|я|ю|ем|и)\b)", re.I), "запугивани"),
    # «Переврезка» (a new tie-in of a pipe) read as the familiar «перевязка».
    (re.compile(rf"\bперевязк(?=[аиеуо]й?\s+{_PIPE})", re.I), "переврезк"),
    (re.compile(r"\bперефрезк(?=(?:[аиеу]|ой)\b)", re.I), "переврезк"),
)


def repair_source_language_words(text: str) -> str:
    """Replace known untranslated or misread words outside direct quotes."""
    parts = _QUOTED_RE.split(text)
    for index in range(0, len(parts), 2):
        for pattern, stem in _REPAIRS:
            parts[index] = pattern.sub(
                lambda m, stem=stem: stem.capitalize() if m.group()[0].isupper() else stem,
                parts[index],
            )
    return "".join(parts)
