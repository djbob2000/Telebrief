"""A bare surname in a chat remark is not a street.

«Там вон плотникова прорывается, не буду занимать линию» is about a chat member who keeps
calling the dispatcher. Gate read it as a burst pipe «на улице Плотникова». A name is refused
as a street only when all of this holds: the source shows no sign of a place next to it (a
street word, a preposition or a house number), the city profile knows no such street, and a
member of the same chat has that surname.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any

from src.domain.edition_terminology import load_street_names
from src.domain.event_payload import EventPayload

_STREET_IN_PROSE_RE = re.compile(
    r"\b(?:улиц(?:а|ы|е|у|ей)|вулиц(?:я|і|ю|ею)|ул\.|вул\.)\s*[«\"]?"
    r"(?P<name>[А-ЯЁІЇЄҐ][а-яёіїєґ'’-]{3,})",
)
_STREET_WORD = (
    r"(?:улиц\w*|вулиц\w*|ул|вул|пер|переул\w*|пров\w*|просп\w*|пр|бульвар\w*|угол|углу"
    r"|перекр[её]ст\w*|район\w*)"
)
_PLACE_PREPOSITION = r"(?:на|по|с|со|от|до|из|возле|около|за|через|з|від|біля|в|и|й|і|та)"
_WORD_RE = re.compile(r"[а-яёіїєґ'’-]+", re.IGNORECASE)


def _stem(name: str) -> str:
    folded = name.casefold().replace("ё", "е").replace("’", "'")
    return folded[: max(4, len(folded) - 2)]


def _source_presents_place(text: str, stem: str) -> bool:
    """Return True when the text shows the name as a place, not as a bare word."""
    folded = text.casefold().replace("ё", "е").replace("’", "'")
    name = rf"{re.escape(stem)}[а-яіїєґ'-]*"
    return bool(
        re.search(
            rf"\b{_STREET_WORD}\b[.\s«\"]*(?:[а-яіїєґ.-]+\s+)?{name}"
            rf"|\b{_PLACE_PREPOSITION}\s+[«\"]?(?:[а-яіїєґ]+[.\s]\s*)?{name}"
            rf"|\b{name}[»\"]?[\s,]*(?:д\.?\s*)?\d"
            rf"|\b{name}[»\"]?\s+{_STREET_WORD}\b"
            rf"|[,/]\s*{name}|\b{name}\s*[,/]"
            rf"|^\W*{name}",
            folded,
            re.MULTILINE,
        )
    )


def surnames_read_as_streets(
    text: str,
    *,
    own_texts: Sequence[str],
    known_streets: Iterable[str],
) -> tuple[str, ...]:
    """Return names that the text calls a street and the source uses as a bare word.

    These are candidates only: residents also write «Дюмина без света» about a real street.
    """
    known = {
        _stem(word)
        for street in known_streets
        for word in _WORD_RE.findall(street)
        if len(word) > 3
    }
    hits: list[str] = []
    for match in _STREET_IN_PROSE_RE.finditer(text):
        name = match.group("name")
        stem = _stem(name)
        if any(stem.startswith(item) or item.startswith(stem) for item in known):
            continue
        mentions = [
            source
            for source in own_texts
            if re.search(rf"\b{re.escape(stem)}", source.casefold().replace("ё", "е"))
        ]
        if mentions and not any(_source_presents_place(source, stem) for source in mentions):
            hits.append(name)
    return tuple(dict.fromkeys(hits))


def is_participant_surname(name: str, author_names: Iterable[str]) -> bool:
    """Return True when a chat member has this surname next to a first name."""
    stem = _stem(name)
    for author in author_names:
        words = [word.casefold().replace("ё", "е") for word in _WORD_RE.findall(author)]
        if len(words) > 1 and any(
            word.startswith(stem) and len(word) <= len(name) + 1 for word in words
        ):
            return True
    return False


async def payload_reads_surname_as_street(
    get_conn: Callable[[], AbstractAsyncContextManager[Any]],
    payload: EventPayload,
    *,
    own_texts: Sequence[str],
    source_ids: Iterable[int],
    edition_slug: str,
) -> bool:
    """Return True when published text turns a chat member's surname into a street.

    A connection is opened only for a candidate name, so an ordinary Story costs no query.
    """
    text = "\n".join(
        (
            payload.headline,
            payload.digest_summary,
            *(item.text for item in payload.evidence_items if item.publication_use == "PUBLISH"),
        )
    )
    names = surnames_read_as_streets(
        text, own_texts=own_texts, known_streets=load_street_names(edition_slug)
    )
    if not names:
        return False
    async with get_conn() as conn:
        for name in names:
            cursor = await conn.execute(
                """
                SELECT DISTINCT author_name
                FROM source_items
                WHERE source_id = ANY(%s)
                  AND COALESCE(published_at, first_collected_at) > now() - interval '30 days'
                  AND author_name ILIKE %s
                LIMIT 50
                """,
                (list(source_ids), f"%{_stem(name)}%"),
            )
            if is_participant_surname(name, [str(row[0]) for row in await cursor.fetchall()]):
                return True
    return False
