"""Recognize a resident's service remark that names no place at all.

A report with no location tells a digest reader nothing: the speaker may live
anywhere. That covers an outage complaint, a private account («договор есть, газ
подключён»), undated works and a bare duration that no longer says which service it
is about. The check is deliberately closed. Every word of the reported fact must
belong to a small status vocabulary, so a street, a provider, a cause or any other
unknown word keeps the report. Evidence stays internal; only the digest skips it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_DURATION = re.compile(
    r"\b\d{1,3}\s*(?:-?[а-яё]{0,3}\s*)?(?:дн[яе][йм]?|день|сут\w*|час\w*|недел\w*|месяц\w*)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)

# Attribution, the speaker's own home, the service, its absence, and time.
_STATUS_WORD = re.compile(
    r"(?:по|сообщени[юя]м?|словам|жител[ьяюейм]+|жительниц[аыеу]|местн\w+|автор\w*"
    r"|сообща\w+|сообщил\w*|пиш\w+|написал\w*|отмеч\w+|заявл\w+|заяв\w+|утвержда\w+"
    r"|рассказ\w+|жалу\w+|говор\w+|что|о|об|также|тоже"
    r"|у|я|мы|меня|нас|него|не[её]|них|его|е[её]|их|мой|мо[её]м|мое[йм]|наш\w*|дома|доме"
    r"|квартир\w+|тут|здесь|в|на|с|и|а|но|или|же|вот|просто|сид\w+|сижу|холодно"
    r"|свет[ауе]?|светом|электричеств\w+|электроснабжени\w+|вод[аыуе]|водой|водоснабжени\w+"
    r"|газ[ауе]?|газом|газоснабжени\w+|отоплени\w+|тепл[оау]|теплом|батаре\w+"
    r"|интернет\w*|связ[ьи]|связью|мобильн\w+|сотов\w+"
    r"|нет|нету|ни|без|не|отсутств\w+|работа\w+|пропал\w*|отключ\w+|да[юл]\w*"
    r"|грани|отказа|скоро|почти|совсем|вообще|полностью|никак\w*|нормальн\w+|постоянно"
    r"|уже|вс[её]|ещ[её]|снова|опять|пока|сейчас|сегодня|вчера|давно|до|сих|пор"
    r"|сутки|суток|день|дня|дней|неделю|недели|недель|месяц\w*|час\w*|ночь\w*|утра|вечера"
    r"|перв\w+|втор\w+|трет\w+|четв[её]рт\w+|пят\w+|шест\w+|седьм\w+|восьм\w+|девят\w+|десят\w+"
    r"|холодн\w+|вед[уё]тся|работы|работ|будет|будут|был[оаи]?|числ[оаеу]|числам|до|этого|того|ранее"
    r"|есть|человек\w*|договор\w*|подключ[её]н\w*|оплачива\w+|плат[ия]т\w*"
    r"|один|одн\w+|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять)",
    re.IGNORECASE,
)
_ABSENT_SERVICE = re.compile(
    r"\b(?:нет|нету|ни|без|отсутств\w+|не\s+работа\w+|не\s+да[юл]\w*|не\s+будет|пропал\w*|отключ\w+"
    r"|на\s+грани)\b",
    re.IGNORECASE,
)
_SERVICE = re.compile(
    r"\b(?:свет[ауе]?|светом|электричеств\w+|электроснабжени\w+|вод[аыуе]|водой|водоснабжени\w+"
    r"|газ[ауе]?|газом|газоснабжени\w+|отоплени\w+|тепл[оау]|теплом|батаре\w+"
    r"|интернет\w*|связ[ьи]|связью)\b",
    re.IGNORECASE,
)
_PRIVATE_ACCOUNT = re.compile(r"\b(?:договор\w*|оплачива\w+|плат[ия]т\w*)\b", re.IGNORECASE)
_CLOCK_OR_DAY = re.compile(r"(?<![\w-])\d{1,2}(?::\d{2})?(?![\w-])")
_LOCATOR_WORD = re.compile(
    r"\b(?:город\w*|район\w*|р-н\w*|улиц\w*|ул\.|переул\w*|проспект\w*|дом\s*№?\s*\d"
    r"|домах|домов|подъезд\w*|квартал\w*|массив\w*|микрорайон\w*|част\w+\s+сектор\w*|частник\w*"
    r"|девятиэтаж\w*|пятиэтаж\w*|многоэтаж\w*|сел[оае]\b|сёл\w*|посёл\w*|поселк\w*|центр\w*"
    r"|рын\w+|магазин\w*|школ\w*|больниц\w*|напротив|возле|около|рядом)\b",
    re.IGNORECASE,
)
# «на лиепайской», «по петровского»: a lowercase street named by its adjective or surname.
_LOWERCASE_STREET = re.compile(
    r"\b(?:на|по)\s+[а-яё]{4,}(?:ого|ской|цкой|вой|ная|ной|ева|ова|ина)\b", re.IGNORECASE
)
_LATIN_OR_ADDRESS_TOKEN = re.compile(r"\b(?:[A-Za-z]\w*|\d+[А-Яа-яЁё]\b|\d+-[а-яё]+)", re.UNICODE)
_SENTENCE_NAME_BEFORE_ABSENCE = re.compile(
    r"(?:^|[.!?]\s+|\n)(?P<name>[А-ЯЁ][а-яё]{3,})(?:\s+[а-яё]+){0,2}\s+(?:нет|без|ни)\b"
)
_MID_SENTENCE_NAME = re.compile(r"(?<=[а-яё,]\s)[А-ЯЁ][а-яё]{2,}")


def _is_status_only(text: str) -> bool:
    words = _WORD.findall(_CLOCK_OR_DAY.sub(" ", _DURATION.sub(" ", text)))
    return bool(words) and all(_STATUS_WORD.fullmatch(word) for word in words)


def _names_a_place(text: str, resolver: Any) -> bool:
    if any(entity.kind in {"place", "area"} for entity in resolver.resolve(text).entities):
        return True
    if (
        _LOCATOR_WORD.search(text)
        or _LOWERCASE_STREET.search(text)
        or _LATIN_OR_ADDRESS_TOKEN.search(_DURATION.sub(" ", text))
        or _MID_SENTENCE_NAME.search(text)
    ):
        return True
    return any(
        not _STATUS_WORD.fullmatch(match["name"])
        for match in _SENTENCE_NAME_BEFORE_ABSENCE.finditer(text)
    )


def _says_nothing_without_a_place(fact: str) -> bool:
    if not _is_status_only(fact):
        return False
    return bool(
        not _SERVICE.search(fact) or _ABSENT_SERVICE.search(fact) or _PRIVATE_ACCOUNT.search(fact)
    )


def _without_unsourced_city(fact: str, source_texts: Sequence[str], city_name: str) -> str:
    """Drop the edition city when only the extraction added it: it locates nobody."""
    if not city_name:
        return fact
    city = re.compile(
        rf"\b(?:(?:в|г\.|город\w*)\s+)*{re.escape(city_name)}\w{{0,2}}\b", re.IGNORECASE
    )
    if any(city.search(text) for text in source_texts):
        return fact
    return city.sub(" ", fact)


def is_unlocated_service_remark(
    reported_facts: Sequence[str],
    source_texts: Sequence[str],
    *,
    resolver: Any,
    city_name: str = "",
) -> bool:
    """True when each fact only states a service status and no text names a place.

    ``source_texts`` are the speaker's own messages. A place that only the message
    they replied to names is not citable, so the reader would never see it.
    """
    facts = [_without_unsourced_city(fact, source_texts, city_name) for fact in reported_facts]
    return (
        bool(facts)
        and all(_says_nothing_without_a_place(fact) for fact in facts)
        and not any(_names_a_place(text, resolver) for text in (*facts, *source_texts))
    )


_PHONE = re.compile(r"(?<![\w:.,])\+?\d[\d\s()-]{1,16}\d(?![\w:])")
_CONTACT_WORD = re.compile(r"\b(?:телефон\w*|номер\w*|контакт\w*)\b", re.IGNORECASE)
_MAX_PHONE_LIST_LABEL_WORDS = 12


def is_phone_list_notice(reported_facts: Sequence[str], source_texts: Sequence[str]) -> bool:
    """True when the source is a bare phone list and the fact only says that it exists.

    The digest never prints the numbers, so «опубликованы телефоны полиции» would
    advertise a post instead of informing the reader.
    """

    def is_phone_list(text: str) -> bool:
        labels = [word for word in _WORD.findall(_PHONE.sub(" ", text)) if not word.isdigit()]
        return len(_PHONE.findall(text)) >= 2 and len(labels) <= _MAX_PHONE_LIST_LABEL_WORDS

    return (
        bool(reported_facts)
        and bool(source_texts)
        and all(_CONTACT_WORD.search(fact) and not _PHONE.search(fact) for fact in reported_facts)
        and all(is_phone_list(text) for text in source_texts)
    )


_REPORTED_QUESTION = re.compile(
    r"^\W*(?:жител\w+|жительниц\w+|участни\w+|горожан\w+|автор)(?:\s+[А-ЯЁ][а-яё]+)?\s+"
    r"(?:спрашива\w+|спросил\w*|интересу\w+|зада[юеё]\w*\s+вопрос\w*)\b",
    re.IGNORECASE,
)
_ANSWER_OR_REPORT = re.compile(
    r"\b(?:сообща\w+|сообщил\w*|отвеча\w+|ответ\w*|отмеча\w+|отметил\w*|добавля\w+"
    r"|добавил\w*|утвержда\w+|рассказ\w+|поясн\w+|ссыла\w+)\b",
    re.IGNORECASE,
)


def is_question_only_report(reported_facts: Sequence[str]) -> bool:
    """True when every fact only retells a question that nobody answers.

    «Житель спрашивает, кто будет лечить людей» is context, not city news. A fact that
    also carries an answer or the speaker's own report stays.
    """
    return bool(reported_facts) and all(
        _REPORTED_QUESTION.search(fact) and not _ANSWER_OR_REPORT.search(fact)
        for fact in reported_facts
    )


_HOUSING_SEARCH = re.compile(
    r"\b(?:сниму|снимет|снимут|снимем|ищу|ищет|ищут|ищем|арендую|арендует|куплю|нужн[аоы]?"
    r"|нужен|хочет\s+снять|хотят\s+снять)\s+(?:[\w-]+\s+){0,3}"
    r"(?:дом|домик|жиль[её]|квартир[ауы]|комнат[ауы]|полдома)\b",
    re.IGNORECASE,
)
_PUBLIC_HOUSING_NEED = re.compile(
    r"\b(?:пострада\w*|погорел\w*|пожар\w*|обстрел\w*|разруш\w*|поврежд\w*|администраци\w*"
    r"|волонт[её]р\w*|щен\w*|кот[а-яё]*|собак\w*)\b",
    re.IGNORECASE,
)


def is_private_housing_search(
    reported_facts: Sequence[str], source_texts: Sequence[str] = ()
) -> bool:
    """True when every fact only says that one household looks for a home.

    The digest prints no contacts, so «семья ищет дом с газовым отоплением» gives a
    reader nothing to act on. A search caused by a public event stays.
    """
    texts = [*reported_facts, *source_texts]
    return (
        bool(reported_facts)
        and all(_HOUSING_SEARCH.search(fact) for fact in reported_facts)
        and not any(_PUBLIC_HOUSING_NEED.search(text) for text in texts)
    )


_OWN_HOME_INTACT = re.compile(
    r"\b(?:его|е[её]|их|мой|наш|у\s+(?:него|не[её]|них|меня|нас))\s+(?:дом|квартира|окна)\b"
    r"[^.!?;]{0,60}\b(?:цел|цела|целы|уцелел[аи]?|не\s+пострадал[аи]?)\b",
    re.IGNORECASE,
)


def is_unlocated_intact_home(
    reported_facts: Sequence[str], source_texts: Sequence[str], *, resolver: Any
) -> bool:
    """True when one resident only says that their own home is intact, at no known place.

    «Его дом возле завода цел» names no plant, so a reader cannot tell what survived.
    A street, a district or a plant the city profile knows keeps the report.
    """
    return (
        bool(reported_facts)
        and all(_OWN_HOME_INTACT.search(fact) for fact in reported_facts)
        and not any(
            entity.kind in {"place", "area"}
            for text in (*reported_facts, *source_texts)
            for entity in resolver.resolve(text).entities
        )
    )
