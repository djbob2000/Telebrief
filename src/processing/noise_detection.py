"""Deterministic detectors for commercial ads, private classifieds, directory payload, and chatter noise.

Shared single source of truth for raw text pattern recognition used by both
the fragmenter (for pre-embedding filtering) and Gate V2 (for post-triage hard exclusion).
"""

from __future__ import annotations

import re

MIN_CANDIDATE_ALNUM_CHARS = 6

_SHORT_REACTION_PATTERN = re.compile(
    r"^(?:ок|окей|да|нет|ага|угу|понял(?:а)?|понятно|ясно|хорошо|ладно|норм|супер|класс|лол|привет|хз)[!.?]*$",
    re.IGNORECASE,
)

_UNCERTAINTY_PATTERN = re.compile(
    r"^(?:не знаю|хз|без понятия|кто (?:его )?знает|никто не знает|хз[,.]?\s*сам в шоке)[!.?]*$",
    re.IGNORECASE,
)

# Common URL pattern
URL_PATTERN = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
WHITESPACE_PATTERN = re.compile(r"\s+")
NON_ALPHANUM_PATTERN = re.compile(r"[^\w\s]", re.UNICODE)

# Patterns for commercial classified ads (multi-cue required)
CLASSIFIED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(продам|куплю|сдам|сдаю|сниму|аренда|продается|продаётся)\b", re.IGNORECASE),
    re.compile(
        r"(?:\b(цена|стоимость|руб|рублей|р\.|грн|usd|\$|₽)\b.*\b\d+\b|\b\d+\b.*\b(руб|рублей|р\.|грн|usd|\$|₽)\b)",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d+\s*([₽р]|руб|грн)(?:/(?:литр|л|кг|шт|час|м2|сотку))?\b", re.IGNORECASE),
    re.compile(r"\b(звонить|обращаться|писать в лс|л\.с\.|самовывоз|доставка)\b", re.IGNORECASE),
    re.compile(
        r"(?:[+±]?7\s?9\d{2}|\+380|\b89\d{2})\s?\d{3}|\bтел(?:ефон)?[.:\s]*[+±]?\d{7,12}\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(маникюр|педикюр|наращивание|ресниц|брови|эпиляция|стрижка)\b", re.IGNORECASE),
    re.compile(
        r"\b(грузоперевозки|грузовые перевозки|вывоз мусора|вывоз строймусора|строймусор|грузчики|переезды|ремонт квартир|установка окон|бурение скважин|чистка груб|замена водопровода|замена счетчиков|прокладка труб|врезка в трубу|услуги сантехника|услуги электрика|чистка канализации)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(попутчик[иа-я]*|возьму попутчик[а-я]*|ищу попутчик[а-я]*|поездка до\s+[а-яё]+|поездки в\s+[а-яё]+|пассажирские перевозки|регулярные рейсы|комфортные микроавтобусы|ежедневные выезды)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(в наличии|под заказ|розлив|оптом и в розницу|скидк[аи]|распродаж[аи]|акци[яи])\b",
        re.IGNORECASE,
    ),
)

# Specific pattern for retail price/commodity offers (e.g., "3 ₽/литр", "вода на розлив — 3 руб")
_COMMODITY_SALE_PATTERN = re.compile(
    r"(?:на розлив|прода(?:жа|ем|ется)|в наличии|цена)\s*[-—–:]?\s*\d+\s*(?:[₽р]|руб|грн)(?:/(?:литр|л|кг|бут))?",
    re.IGNORECASE,
)
_PER_UNIT_PRICE_PATTERN = re.compile(
    r"\b\d+\s*(?:[₽р]|руб|грн)/(?:литр|л|кг|бут|шт)\b",
    re.IGNORECASE,
)
_DEDICATED_COMMERCIAL_SERVICE_PATTERN = re.compile(
    r"(?:🔴\s*вывоз мусора|вывоз (?:строй)?мусора.*(?:грузовые перевозки|грузоперевозки|хлам|строймусор)|"
    r"пассажирские перевозки.*(?:рейсы|микроавтобус|автобус|ежедневно)|"
    r"(?:рейс[ыа]|поездк[иа]|пассажирские\s+перевозки|едем\s*:).{0,60}(?:450\$|\$\s*\d+|\bруб\b|места\s+есть|бронирован)|"
    r"(?:Киев|Польш|Грузи|Батуми|Тбилиси|Ереван).{0,50}(?:пассажирские|перевозк|бронир|выезд)|"
    r"(?:рейс[ыа]|поездк[иа]|перевозк[иа]|пассажирские|маршрут|трансфер|выезд|автобус\w*).{0,60}(?:ростов|москв|крым|краснодар|таганрог|симферополь|донецк|мариуполь)|"
    r"(?:ростов|москв|крым|краснодар|таганрог|симферополь|донецк|мариуполь).{0,60}(?:рейс[ыа]|поездк[иа]|перевозк[иа]|пассажирские|маршрут|трансфер|выезд|автобус\w*)|"
    r"(?:busking|busking\.pro|забор\s+пассажиров\s+по\s+городским\s+остановкам|запись\s+вед[её]тся\s+через\s+(?:ресурс|сайт))|"
    r"(?:разблокировк|актуализаци|верификаци|восстановлени[ея]\s+доступа).{0,40}(?:карт|счетов|пенси|пф|приват|сбер|личных\s+кабинетов|онлайн-банкинг|а-банк|сенс|sense|райффайзен|укргазбанк)|"
    r"(?:услуги\s+по\s+восстановлению\s+доступа|помощь\s+с\s+(?:онлайн-)?банкинг|доступ[ае]\s+к\s+личным\s+кабинетам)|"
    r"(?:оформление|помощь).{0,30}(?:ецп|эцп|пенсий|карт).{0,40}(?:@|\+7|тел)|"
    r"(?:столовая\s+«?чили»|скидк\w+\s+на\s+одежд|магазин\s+(?:женской\s+)?одежды|продажа\s+торгового\s+помещения)|"
    r"возьму попутчиков.*(?:выезд|тел|машин[еы]))",
    re.IGNORECASE,
)

# Patterns for private classifieds: lost & found, private bulletin board items
_LOST_AND_FOUND_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(потеряли|потерял|потеряла|утерян[оыа]?|найден[оыа]?|нашли)\b.*\b(ключ|ключи|документ|документы|паспорт|права|кошелек|кошелёк|карту|карточка|телефон|номер)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(нашедшего|нашедших|кто нашел|кто нашёл)\s+(?:прошу|просьба|напишите|вернуть|позвонить)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bпрошу написать в личку\b", re.IGNORECASE),
)

# Patterns for directory payload: store product/service adverts without civic news
_DIRECTORY_PAYLOAD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:магазин|склад|павильон|бутик|отдел|база)\s+[«\"]?\w+[»\"]?.*(?:хорошие цены|низкие цены|большой выбор|в наличии и под заказ|ждём вас|скидки)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:в наличии и под заказ|под заказ и в наличии|хорошие цены|по доступным ценам)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|\n)\s*(?:\*\*[^*]+\*\*|[🏛🏢🏪🏨🌟]\s*\S+).*(?:[🏛📍]?\s*(?:г\.\s*[\w-]+|ул\.|пр\.|адрес).*?[🕗🕒]?\s*(?:режим|график)\s+работы\s*:\s*(?:пн[.\s-]*сб|пн[.\s-]*пт|ежедневно|без выходных|\w+\s*[-—–]\s*выходной|с?\s*\d{1,2}[:.]\d{2})|[🕗🕒]?\s*(?:режим|график)\s+работы\s*:\s*(?:пн[.\s-]*сб|пн[.\s-]*пт|ежедневно|без выходных|\w+\s*[-—–]\s*выходной|с?\s*\d{1,2}[:.]\d{2}).*?[🏛📍]?\s*(?:г\.\s*[\w-]+|ул\.|пр\.|адрес))",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:медицинский центр|клиника|диагностический центр)\s+[«\"]?\w+[»\"]?.*(?:забота о вашем здоровье|ждём вас|прием врачей|узи|экг)",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"(?:список\s+доступных\s+(?:специалистов|услуг)|узи серде|кукушка|плазмалифтинг|лечебный\s+массаж)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:набор\s+детей|набор\s+в\s+(?:секцию|группу|спортшкол|дюсш|кружок)|вед[её]тся\s+набор|"
        r"тренировк[иа]\s+для\s+(?:мальчиков|девочек)|бесплатные\s+тренировки|спортшкол\w+\s+им(?:\.|\s+)назарова)",
        re.IGNORECASE,
    ),
)

# Patterns for short chatter, greetings, reaction noise
NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:доброе утро|добрый день|добрый вечер|спокойной ночи|всем привет|привет всем)[!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:спасибо|благодарю|пожалуйста|не за что|плюсую|согласен|согласна)[!.]*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:подскажите пожалуйста|подскажите|кто знает|есть у кого)[?.]*$",
        re.IGNORECASE,
    ),
)


def is_question_only(text: str) -> bool:
    """Detect if fragment is a standalone question without any factual assertion or answer."""
    t = text.strip()
    if not t.endswith("?"):
        lower = t.lower()
        if lower.startswith(("подскажите", "кто знает", "где можно", "есть у кого")):
            return True
        return False

    # Check if there is text after the final question mark
    after_last_q = t[t.rfind("?") + 1 :].strip()
    if after_last_q and any(c.isalnum() for c in after_last_q):
        return False

    parts = [p.strip() for p in t.split("?") if p.strip()]
    if not parts:
        return True

    for part in parts:
        if ("." in part or "!" in part) and len(part) > 50:
            sub = [s.strip() for s in part.replace("!", ".").split(".") if len(s.strip()) > 20]
            if len(sub) > 1:
                return False

    return True


def detect_classified_cues(text: str) -> list[str]:
    """Return all matched classified ad pattern identifiers."""
    cues: list[str] = []
    for idx, pattern in enumerate(CLASSIFIED_PATTERNS):
        if pattern.search(text):
            cues.append(f"cue_{idx}")
    return cues


def is_commercial_classified(text: str) -> bool:
    """Detect commercial sales offer, promotional listing, or paid service ad."""
    trimmed = text.strip()
    if not trimmed:
        return False
    # Direct commodity price match (e.g. "Питьевая вода на розлив — 3 ₽/литр")
    if _COMMODITY_SALE_PATTERN.search(trimmed) or _PER_UNIT_PRICE_PATTERN.search(trimmed):
        return True
    if _DEDICATED_COMMERCIAL_SERVICE_PATTERN.search(trimmed):
        return True
    cues = detect_classified_cues(trimmed)
    return len(cues) >= 2


def is_private_classified(text: str) -> bool:
    """Detect private bulletin board notices: lost & found items, personal searches."""
    trimmed = text.strip()
    if not trimmed:
        return False
    for pattern in _LOST_AND_FOUND_PATTERNS:
        if pattern.search(trimmed):
            return True
    return False


# Message-level rental/sale classifieds (article-fidelity W7.4). A whole message counts as an
# ad only with an offer verb at its start AND one strong contact or price signal. A civic
# report that merely contains a phone or a price does not start with an offer verb.
_MESSAGE_OFFER_VERB_START_PATTERN = re.compile(
    r"^[\W_]*(?:сда[её]тся|сдам|прода[её]тся|продам|куплю|аренда|"
    r"здається|здам|продається|оренда)\b",
    re.IGNORECASE,
)
_MESSAGE_PRICE_PATTERN = re.compile(
    r"\d[\d\s.,]*\s*(?:руб|рублей|р\.|₽|грн|гривен|\$|usd|долл|евро|€)"
    r"|(?:\$|usd|₽|€)\s*\d",
    re.IGNORECASE,
)
_MESSAGE_PHONE_PATTERN = re.compile(
    r"(?<!\w)\+\d[\d\s()-]{8,14}\d|(?<!\d)8[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)"
)
_MESSAGE_REALTOR_PATTERN = re.compile(r"\bри[еэ]лтор", re.IGNORECASE)
_MESSAGE_JOIN_OR_BOOKING_LINK_PATTERN = re.compile(
    r"(?:t\.me/\+|t\.me/joinchat|telegram\.me/\+|max\.ru/join|https?://\S*book\S*)",
    re.IGNORECASE,
)


def has_message_offer_signal(text: str) -> bool:
    """True when a whole message is a rental or sale offer: offer verb at the start plus a
    strong signal (price with currency, phone number, «риелтор», or a join/booking link)."""
    trimmed = text.strip()
    if not trimmed or _MESSAGE_OFFER_VERB_START_PATTERN.search(trimmed) is None:
        return False
    return bool(
        _MESSAGE_PRICE_PATTERN.search(trimmed)
        or _MESSAGE_PHONE_PATTERN.search(trimmed)
        or _MESSAGE_REALTOR_PATTERN.search(trimmed)
        or _MESSAGE_JOIN_OR_BOOKING_LINK_PATTERN.search(trimmed)
    )


def classify_message_classified(text: str) -> str | None:
    """Drop reason for a whole message that is a rental or sale classified, else None.

    The strong signal in ``has_message_offer_signal`` decides whether the message is an ad;
    the existing detectors pick the reason. A message that is not an ad returns None, so
    civic messages keep their per-fragment classification.
    """
    if not has_message_offer_signal(text):
        return None
    if is_commercial_classified(text) or detect_classified_cues(text):
        return "commercial_classified"
    if is_private_classified(text):
        return "private_classified"
    return "commercial_classified"


_PIN_LABEL_PATTERN = re.compile(r"^\s*[📍📌🗺]\ufe0f?\s*(?P<label>[^\n]{1,60})$")
_PIN_LINE_PATTERN = re.compile(r"^[📍📌🗺]\ufe0f?\s*\S")
_EVENT_OR_STATE_WORD = re.compile(
    r"\b(?:не|нет|есть|был\w*|будет|дали|да[её]т|включ\w*|отключ\w*|работа\w*|"
    r"свет\w*|вод\w*|газ\w*|связ\w*|интернет\w*|прил[её]т\w*|взрыв\w*|пожар\w*|"
    r"дтп|авари\w*|очеред\w*|стрельб\w*|тревог\w*|сирен\w*)\b",
    re.IGNORECASE,
)


def is_bare_location_label(text: str) -> bool:
    """A pin followed only by a place name ("📍 БРД, район жд"): an ad's address tag.

    It carries no event, state or practical detail, so it is not a report.
    """
    match = _PIN_LABEL_PATTERN.match(text.strip())
    if match is None:
        return False
    label = match.group("label")
    return len(label.split()) <= 6 and _EVENT_OR_STATE_WORD.search(label) is None


def is_pinned_address_line(text: str) -> bool:
    """A pinned place or street range ("📍 от улицы А до улицы Б;") with no event of its own."""
    line = text.strip()
    return (
        "\n" not in line
        and _PIN_LINE_PATTERN.match(line) is not None
        and _EVENT_OR_STATE_WORD.search(line) is None
    )


def is_directory_payload(text: str) -> bool:
    """Detect store/shop promotional directory listings with in-stock/ordering copy."""
    trimmed = text.strip()
    if not trimmed:
        return False
    if is_bare_location_label(trimmed):
        return True
    for pattern in _DIRECTORY_PAYLOAD_PATTERNS:
        if pattern.search(trimmed):
            return True
    return False


def is_obvious_noise(text: str) -> tuple[bool, str | None]:
    """Check text against deterministic noise, short chatter, and emptiness rules."""
    trimmed = text.strip()
    if not trimmed:
        return True, "empty"

    if _SHORT_REACTION_PATTERN.search(trimmed):
        return True, "obvious_noise"

    if _UNCERTAINTY_PATTERN.search(trimmed):
        return True, "obvious_noise"

    for p in NOISE_PATTERNS:
        if p.search(trimmed):
            return True, "obvious_noise"

    alnum_chars = sum(1 for c in trimmed if c.isalnum())
    if alnum_chars < MIN_CANDIDATE_ALNUM_CHARS:
        return True, "too_short"

    return False, None


def classify_text_noise_or_exclusion(
    text: str, *, check_length: bool = False
) -> tuple[bool, str | None]:
    """Unified classifier for fragment filtering and Gate postcondition checking."""
    is_noise, noise_reason = is_obvious_noise(text)
    if is_noise:
        if check_length or noise_reason == "obvious_noise":
            return True, "obvious_noise"

    if is_commercial_classified(text):
        return True, "commercial_classified"

    if is_private_classified(text):
        return True, "private_classified"

    if is_directory_payload(text):
        return True, "directory_payload"

    return False, None
