"""Domain definitions for service families and rubric mapping taxonomy.

Single public taxonomy for service detection across processing and publication.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

SERVICE_FAMILY_STEMS: dict[str, frozenset[str]] = {
    "power": frozenset(
        {
            "свет",
            "электр",
            "энерг",
            "лэп",
            "питани",
            "обесточ",
            "подстанци",
            "трансформатор",
            "рэс",
            "горсвет",
            # Residents report a power cut by its workarounds: a generator or
            # a voltage stabilizer only exists to power something.
            "генератор",
            "стабилизатор",
            # Chat words for the line itself: «фаза отгорела», «с этой фазой».
            "фаза",
            "фазы",
            "фазе",
            "фазу",
            "фазой",
            # Ukrainian (sources from Ukrainian-language channels).
            "світл",
            "електр",
            "знеструм",
            "power",
            "electric",
            "electricity",
            "blackout",
            "power_supply",
        }
    ),
    "water": frozenset(
        {
            "вода",
            "воды",
            "воде",
            "воду",
            "водой",
            "водопровод",
            "водоснабж",
            "водоканал",
            "води",
            "воді",
            "водопостач",
            "водовод",
            "водозабор",
            "обезвож",
            "скважин",
            "water",
            "aqueduct",
            "water_supply",
        }
    ),
    "gas": frozenset(
        {
            "газ",
            "газа",
            "газу",
            "газом",
            "газов",
            "газоснабж",
            "газопровод",
            "gas",
            "gas_supply",
        }
    ),
    "heating": frozenset(
        {
            "отоплен",
            "тепл",
            "котельн",
            "теплоснабж",
            # Ukrainian.
            "опален",
            "теплопостач",
            "heat",
            "heating",
        }
    ),
    "lift": frozenset({"лифт", "подъемник", "lift", "elevator"}),
    "telecom": frozenset(
        {
            "интернет",
            "иннет",
            "инет",
            "інтернет",
            "связ",
            "провайдер",
            "сеть",
            "wi-fi",
            "wifi",
            "оптик",
            "7телеком",
            "миранд",
            "онэт",
            "миртелеком",
            "мобайл",
            "сим-карт",
            "симкарт",
            "сотов",
            "telecom",
            "internet",
            "cellular",
            "mobile",
            "internet_connectivity",
        }
    ),
    "banking": frozenset(
        {
            "банк",
            "банки",
            "банкомат",
            "банкоматы",
            "терминал",
            "платеж",
            "наличн",
            "сбер",
            "псб",
            "сбол",
            "bank",
            "atm",
            "banking",
            "payment",
        }
    ),
    "transport": frozenset(
        {
            "транспорт",
            "автобус",
            "маршрут",
            "поезд",
            "трамвай",
            "троллейбус",
            "рейс",
            "проезд",
            # «ни одного не проехало», «не ездят».
            "проех",
            "проезж",
            "ездят",
            "ездит",
            "ездил",
            # Ukrainian: «проїзд неможливий», «перекрили рух».
            "проїзд",
            "рух",
            "transport",
            "bus",
            "train",
            "public_transport",
        }
    ),
    "urban_transport": frozenset(
        {
            "городской_транспорт",
            "городской_автобус",
            "маршрутка",
            "трамвай",
            "троллейбус",
        }
    ),
    "health": frozenset(
        {
            "больниц",
            "поликлиник",
            "аптек",
            "врач",
            "медицин",
            "стоматолог",
            "эндокринолог",
            "невролог",
            "педиатр",
            "хирург",
            "госпитал",
            "скорая",
            "медучрежден",
            "анализ",
            "лаборатор",
            "health",
            "hospital",
            "clinic",
            "pharmacy",
            "doctor",
        }
    ),
    "economy": frozenset(
        {
            "магазин",
            "рынок",
            "торгов",
            "супермаркет",
            "товар",
            "цена",
            "цены",
            "стоимост",
            "ozon",
            "озон",
            "wildberries",
            "вайлдберриз",
            "предприяти",
            "бизнес",
            "книжн",
            "зоомагазин",
            "retail",
            "market",
            "shop",
            "supermarket",
        }
    ),
    "social": frozenset(
        {
            "пенси",
            "пенсион",
            "соцвыплат",
            "пособи",
            "гуманитарн",
            "гумпомощ",
            "льгот",
            "соцзащит",
            "ецп",
            "соцпомощ",
        }
    ),
    "civic_services": frozenset(
        {
            "паспорт",
            "мфц",
            "госуслуг",
            "нотариус",
            "вытрезвител",
            "администраци",
            "загс",
            "документ",
        }
    ),
    "education_culture": frozenset(
        {
            "школ",
            "детсад",
            "училищ",
            "вуз",
            "музей",
            "библиотек",
            "театр",
            "культур",
            "образован",
        }
    ),
    "safety": frozenset(
        {
            "взрыв",
            "обстрел",
            "пво",
            "дрон",
            "бпла",
            "прилет",
            "пожар",
            "возгоран",
            "разрушен",
            "разрух",
            "сирен",
            # Ukrainian.
            "вибух",
            "обстріл",
            "приліт",
            "пожеж",
            "ппо",
        }
    ),
    # «почта» by its forms: the stem «почт» would match «почти».
    "logistics": frozenset(
        {
            "доставк",
            "почта",
            "почты",
            "почте",
            "почту",
            "почтой",
            "почтов",
            "курьер",
            "parcel",
            "postal",
            "delivery",
        }
    ),
    "municipal": frozenset(
        {"жэк", "мусор", "вывоз", "коммунал", "комунал", "municipal", "waste", "garbage"}
    ),
}


def semantic_tokens(text: str) -> list[str]:
    """Extract normalized alphanumeric tokens from text."""
    clean = re.sub(r"[^\w\s-]", " ", text.casefold().replace("ё", "е"))
    return [token for token in clean.split() if token]


def matches_any_stem(tokens: list[str], stems: frozenset[str]) -> bool:
    """Return True if any token matches any stem (exact or prefix, avoiding substring false positives)."""
    for token in tokens:
        for stem in stems:
            if token == stem:
                return True
            if len(stem) >= 4 and token.startswith(stem):
                return True
    return False


# "Горят" said of windows, apartment blocks, lamps or a district normally means
# that the electric light is on there ("девятиэтажки все горят"). Such wording
# is a fire only with an explicit fire signal or a burnable object.
_BURNING_VERBS: frozenset[str] = frozenset(
    {"горит", "горят", "горел", "горела", "горело", "горели", "горить", "горять", "горіли"}
)
_BURNING_VERB_PREFIXES: tuple[str, ...] = ("горящ",)
_LIT_SUBJECT_STEMS: frozenset[str] = frozenset(
    {
        "окна",
        "окно",
        "вікн",
        "фонар",
        "ліхтар",
        "лампочк",
        "люстр",
        "гирлянд",
        "многоэтажк",
        "девятиэтажк",
        "пятиэтажк",
        "этажк",
        "высотк",
        "новостройк",
        "багатоповерхів",
        "будинк",
        "район",
        "квартал",
        "микрорайон",
        "мікрорайон",
    }
)
_LIT_SUBJECT_WORDS: frozenset[str] = frozenset({"дома", "домах", "домов", "лампы", "окон"})
_BURNABLE_OBJECT_STEMS: frozenset[str] = frozenset(
    {
        "трав",
        "камыш",
        "очерет",
        "сухост",
        "мусор",
        "смітт",
        "свалк",
        "машин",
        "автомоб",
        "автобус",
        "вагон",
        "гараж",
        "сара",
        "склад",
        "завод",
        "магазин",
        "крыш",
        "кровл",
        "покрышк",
        "покришк",
        "квартир",
        "посадк",
        "лесополос",
        "подстанци",
        "трансформатор",
    }
)
_BURNABLE_OBJECT_WORDS: frozenset[str] = frozenset(
    {
        "лес",
        "леса",
        "лесу",
        "поле",
        "поля",
        "баня",
        "бани",
        "авто",
        "шины",
        "дача",
        "дачи",
        "рынок",
        "цех",
    }
)
# A single house that "горит" is a fire report; lit windows are plural.
_SINGLE_BUILDING_WORDS: frozenset[str] = frozenset({"дом", "здание", "хата", "будинок"})
_INCIDENT_STEMS: frozenset[str] = SERVICE_FAMILY_STEMS["safety"] | frozenset(
    {"шахед", "ракет", "вибух", "приліт", "обстріл", "детонац", "сдетонир"}
)
_LIT_PROXIMITY_TOKENS = 4
_EXPLICIT_FIRE_RE = re.compile(
    r"пожар|пожеж|возгоран|загорянн|задымл|(?<!\w)дым|(?<!\w)(?:дим|диму|димом)(?!\w)|"
    r"(?<!\w)(?:огонь|огня|огнем|огне|огню|вогонь|вогню|вогнем)(?!\w)|"
    r"(?<!\w)плам[яеи]|(?<!\w)полум['ʼ’]?(?:я|ям)(?!\w)|"
    r"(?<!\w)(?:тушат|тушит|тушили|тушил|тушила|тушить|тушени\w*|потуш\w*)(?!\w)|"
    r"(?<!\w)(?:сгор|выгор|обгор)\w*|(?<!\w)згор(?:ів|іла|іло|іли|ає|ають)(?!\w)|"
    r"поджог|подожг|підпал|"
    r"(?<!\w)(?:мчс|дснс)(?!\w)"
)


def has_explicit_fire_signal(text: str) -> bool:
    """Return whether text names a fire itself, not merely something that "горит"."""
    return bool(_EXPLICIT_FIRE_RE.search(text.casefold().replace("ё", "е")))


def _is_burning_verb(token: str) -> bool:
    return token in _BURNING_VERBS or token.startswith(_BURNING_VERB_PREFIXES)


def mentions_burning_verb(text: str) -> bool:
    """Return whether text says that something "горит"/"горят"."""
    return any(_is_burning_verb(token) for token in semantic_tokens(text))


def names_burnable_object(text: str) -> bool:
    """Return whether text names an object that burns rather than lights up."""
    tokens = semantic_tokens(text)
    return any(token in _BURNABLE_OBJECT_WORDS for token in tokens) or matches_any_stem(
        tokens, _BURNABLE_OBJECT_STEMS
    )


def has_fire_or_incident_signal(text: str, *, include_single_building: bool = True) -> bool:
    """Return whether text supports reading "горит" as a fire.

    An explicit fire word, a strike or explosion, or a burnable object keeps the
    fire reading. A single house ("горит дом") counts only inside the burning
    sentence itself, because an address in a reply parent names no fire.
    """
    if has_explicit_fire_signal(text) or names_burnable_object(text):
        return True
    tokens = semantic_tokens(text)
    if matches_any_stem(tokens, _INCIDENT_STEMS):
        return True
    return include_single_building and any(token in _SINGLE_BUILDING_WORDS for token in tokens)


def reports_lit_buildings(text: str) -> bool:
    """Return whether text says that windows, buildings or a district are lit up.

    The light verb must stand within a few words of a lighting subject. An
    explicit fire signal or a burnable object (grass, car, shed) keeps the
    ordinary fire reading.
    """
    if has_explicit_fire_signal(text) or names_burnable_object(text):
        return False
    tokens = semantic_tokens(text)
    verb_positions = [index for index, token in enumerate(tokens) if _is_burning_verb(token)]
    if not verb_positions:
        return False
    subject_positions = [
        index
        for index, token in enumerate(tokens)
        if any(
            part in _LIT_SUBJECT_WORDS or matches_any_stem([part], _LIT_SUBJECT_STEMS)
            for part in (token, *token.split("-"))
        )
    ]
    return any(
        abs(verb - subject) <= _LIT_PROXIMITY_TOKENS
        for verb in verb_positions
        for subject in subject_positions
    )


# Residents often describe a blast by its sound or its effect and never say
# "взрыв". Only plural and verb forms of "бах" count, because "Бах" and "Баха"
# are also place names. A door or window must be blown out by an impersonal
# force: "вынесли двери" is usually a renovation or a burglary.
_BLAST_OPENING = r"(?:двер\w*|окн\w*|окон|стекл\w*|ст[её]кол)"
_BLAST_FORCE = r"(?:вынесло|выбило|вылетел[иао]?)"
_BLAST_REACTION_PATTERN = (
    r"бах(?:ов|и|ам|ами|ах|нул\w*|нет|нут|ает|ают|ал[оаи]?)|"
    r"бах[\s-]+бах|ба-?бах\w*|"
    rf"{_BLAST_FORCE}\W+(?:\w+\W+){{0,3}}?{_BLAST_OPENING}|"
    rf"{_BLAST_OPENING}\W+(?:\w+\W+){{0,3}}?{_BLAST_FORCE}"
)
# Alternation body for matching a safety incident inside \b(?:...)\b.
SAFETY_INCIDENT_PATTERN = (
    r"взрыв\w*|обстрел\w*|пво\b|бпла\b|дрон\w*|прил[её]т\w*|атак\w*|"
    r"бомб\w*|авиабомб\w*|фаб\b|каб\b|ракети?\w*|мин[аы]\b|"
    r"пожар\w*|возгоран\w*|пострадавш\w*|ранен\w*|погиб\w*|контузи\w*|"
    r"разрушен\w*|разрух\w*|детонаци\w*|попадани\w*|"
    rf"{_BLAST_REACTION_PATTERN}"
)

# Services a resident can report as being on or off. Other detected families
# (economy, social, health and so on) are topics, so they do not compete with
# these when a chat remark leaves its service unnamed.
SUPPLY_FAMILIES: frozenset[str] = frozenset(
    {
        "power",
        "water",
        "gas",
        "heating",
        "telecom",
        "lift",
        "transport",
        "urban_transport",
        "banking",
    }
)


# A capitalized name next to a street marker is a place, not a service:
# «на улице Транспортной», «пер. Водопроводный», «Газовый переулок». The name must
# be capitalized, so «на улице автобусы не ходят» keeps its transport word. A name
# before the marker must be an adjective («Транспортный проезд»), so «Водопровод
# улицы Ленина прорвало» keeps its water word. «проезд» is a street type only after
# the name: «Проезд Бердянск — Мариуполь» is a fare.
_PROPER_NAME = r"[A-ZА-ЯЁІЇЄҐ][\w'’-]*"
_ADJECTIVE_NAME = (
    r"[A-ZА-ЯЁІЇЄҐ][\w'’-]*(?:ый|ий|ой|ая|яя|ое|ее|ого|его|ому|ему|ым|им|ом|ем|ую|юю|ей)"
)
_STREET_NAME_RE = re.compile(
    r"(?i:\b(?:улиц\w*|ул|переул(?:ок|ка|ке|ком|ки)|пер|проспект\w*|просп|"
    r"бульвар\w*|б-р|шоссе|площад[ьи]|пл|спуск\w*|тупик\w*|мкр)\.?)\s+"
    + _PROPER_NAME
    + r"|\b"
    + _ADJECTIVE_NAME
    + r"\s+(?i:(?:улиц\w*|переул\w*|проспект\w*|бульвар\w*|шоссе|площад\w*|"
    r"спуск\w*|тупик\w*|проезд\w*))\b"
)


def mask_street_names(text: str) -> str:
    """Replace a named street with a neutral word, so its name names no service."""
    return _STREET_NAME_RE.sub(" улица ", text)


def detect_service_families(text: str) -> frozenset[str]:
    """Detect core service families mentioned in text.

    A street name is not a service mention: «на улице Транспортной нет света»
    reports power only.
    """
    text = mask_street_names(text)
    tokens = semantic_tokens(text)
    detected: set[str] = set()
    for family, stems in SERVICE_FAMILY_STEMS.items():
        if matches_any_stem(tokens, stems):
            detected.add(family)
    # A numeric voltage measurement identifies electricity even when a
    # resident omits "свет". Bare emotional "напряжение" does not.
    if re.search(r"\bнапряжени[а-яё]*\s+(?:в\s+)?\d{2,3}(?:[.,]\d+)?\b", text, re.IGNORECASE):
        detected.add("power")
    # «На Жуковского пришла 218»: a mains voltage reading without the word itself.
    if _VOLTAGE_READING_RE.search(text):
        detected.add("power")
    if _RADIATOR_TEMPERATURE_RE.search(text):
        detected.add("heating")
    # Lit-up windows or apartment blocks report electric light, not a fire.
    if reports_lit_buildings(text):
        detected.add("power")
    # Resolve a dependent pronoun only when the parent explicitly says it is
    # being used to write, a narrow connectivity cue rather than generic use.
    if re.search(r"\bчерез\s+него\s+пишу\b", text, re.IGNORECASE):
        detected.add("telecom")
    # A provider named in a city profile («Юпитер у всех не работает»).
    if matches_any_stem(tokens, profile_telecom_provider_names()):
        detected.add("telecom")
    # «Центр потух», «всё погасло» report the light going out, unless the
    # remark names the service that went out («Юпитер погас»).
    if not detected & SUPPLY_FAMILIES and (
        _LIGHTS_OUT_RE.search(text) or _LIGHT_FLICKER_RE.search(text)
    ):
        detected.add("power")
    return frozenset(detected)


# A mains reading from 150 to 259 volts: after «пришла/держит/показывает» with no word
# after the number («пришла 218»), or with the unit («190 в», «220 вольт»). A counted
# noun or a preposition after it is something else: «пришли 200 человек», «150 в месяц».
_VOLTAGE_READING_RE = re.compile(
    r"\b(?:пришл[аио]?|прийшл[аио]?|держит|показыва\w*)\s+"
    r"(?:1[5-9]\d|2[0-5]\d)(?![\w.,]?\d)(?!\s*[^\W\d_])"
    r"|\b(?:1[5-9]\d|2[0-5]\d)\s*(?:вольт\w*|в(?!\w)(?!\s*[^\W\d_]))",
    re.IGNORECASE,
)

# Heating radiators are «батареи» only next to how warm they are: «батареи холодные»,
# «еле тёплые батареи». «Батарейки», «солнечная батарея» and «аккумуляторная батарея»
# are power storage, and a car «радиатор» is not heating.
_RADIATOR_TEMPERATURE_RE = re.compile(
    r"\b(?:батаре[ия]\w*|радиатор\w*)\b(?:\s+\S+){0,2}?\s+"
    r"(?:холодн\w*|т[её]пл\w*|горяч\w*|ледян\w*|чуть\s+т[её]пл\w*|не\s+гре\w*|гре\w*)"
    r"|\b(?:холодн\w*|т[её]пл\w*|горяч\w*|ледян\w*)\s+(?:\S+\s+){0,1}?"
    r"(?:батаре[ия]\w*|радиатор\w*)\b",
    re.IGNORECASE,
)

# «Мигнул и всё. Нет.»: the light blinks. Counted only when no service is named.
_LIGHT_FLICKER_RE = re.compile(
    r"(?<!\w)(?:мигнул\w*|мигает|мигало|моргнул\w*|моргает|моргало)(?!\w)", re.IGNORECASE
)

# «погасить» (pay off a debt) is not a light going out, so only the past forms match.
_LIGHTS_OUT_RE = re.compile(r"(?<!\w)(?:потух\w*|погас(?:л[аио])?)(?!\w)", re.IGNORECASE)


@lru_cache(maxsize=1)
def profile_telecom_provider_names() -> frozenset[str]:
    """One-word internet and telecom provider names from every city profile.

    Read from ``operational_context.connectivity``: each list there holds
    entries with a ``name`` and ``aliases``. A multi-word alias is skipped,
    since its separate words («Group», «Интернет») are not provider names.
    The module holds no city data; a missing or malformed profile adds nothing.
    """
    names: set[str] = set()
    for path in sorted(Path("data/city_profiles").glob("*.yaml")):
        try:
            with open(path, encoding="utf-8") as handle:
                profile = yaml.safe_load(handle) or {}
        except (OSError, yaml.YAMLError):
            continue
        context = profile.get("operational_context") if isinstance(profile, dict) else None
        connectivity = context.get("connectivity") if isinstance(context, dict) else None
        if not isinstance(connectivity, dict):
            continue
        for entries in connectivity.values():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                aliases = entry.get("aliases")
                candidates = [entry.get("name"), *(aliases if isinstance(aliases, list) else [])]
                for candidate in candidates:
                    tokens = semantic_tokens(str(candidate or ""))
                    if len(tokens) == 1 and len(tokens[0]) >= 3:
                        names.add(tokens[0])
    return frozenset(names)


def map_family_to_rubric(family: str) -> str | None:
    """Map a detected service family to its canonical digest rubric ID."""
    if family == "telecom":
        return "communications"
    if family in ("transport", "urban_transport"):
        return "mobility"
    if family in ("power", "water", "gas", "heating", "lift", "municipal"):
        return "infrastructure"
    if family == "health":
        return "health"
    if family == "economy":
        return "economy"
    if family == "social":
        return "society"
    if family in ("civic_services", "banking"):
        return "civic_services"
    if family == "education_culture":
        return "education_culture"
    if family == "safety":
        return "safety"
    return None
