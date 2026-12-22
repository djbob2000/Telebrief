"""Recognize a located report about the state of a city service.

Residents often report a service without any verb of change: «на Маркса батареи ледяные»,
«на Лисках 7-е сутки без света». A closed verb list drops such reports silently. The
check here wants three parts in one sentence: a service, its state and a place.
"""

from __future__ import annotations

import re
from typing import Any

_SERVICE_RE = re.compile(
    r"\b(?:свет(?:а|у|ом)?|электричеств\w*|электроэнерги\w*|электроснабжени\w*|світл[оаі]\w*"
    r"|електр\w*|вод(?:а|ы|у|е|ой)|водоснабжени\w*|водопостачанн\w*|газ(?:а|у|ом)?|отоплени\w*"
    r"|опаленн\w*|батаре[ияйе]\w*|котельн\w*|интернет\w*|связ[ьи]|связью|насос\w*)\b",
    re.IGNORECASE,
)
_STATE_RE = re.compile(
    r"\b(?:дали|дал[иа]?сь|дают|да[её]т(?:ся)?|дадут|давал[иа]?|дать|забрал\w*|забира\w*|обеща\w*"
    r"|пообеща\w*|был[аои]?|нет|нету|без|есть|немає|є|холодн\w*|ледян\w*|остыл\w*|т[её]пл\w*"
    r"|еле|слаб\w*|обесточ\w*|останови\w*|зупини\w*|потух\w*|тухн\w*|пош[её]л|пошл[аи]"
    r"|хватает|видели|постоянн\w*|\d{1,2}[- ]?(?:й|е|я|ые)?\s+(?:день|сутки|неделя|неделю))\b",
    re.IGNORECASE,
)
# «Весь город» and «в селе» also tell the reader where. A house number without a street
# does not, nor does the bare city name: an extraction adds «в Бердянске» to any remark.
_LOCATOR_RE = re.compile(
    r"\b(?:по\s+(?:всему\s+)?городу|вс[её]м\s+городе|весь\s+город|половин\w*\s+города"
    r"|част[иь]\w*\s+города|улиц\w*|вулиц\w*|район\w*|микрорайон\w*|сел[оеі]|селі|пос[её]лок\w*"
    r"|рынк\w*|школ\w*)\b",
    re.IGNORECASE,
)
# A wish, a guess or a question states nothing about the service.
_NOT_A_REPORT_RE = re.compile(
    r"\?|\b(?:когда\s+(?:будет|дадут)|спрашива\w*|запитую\w*|интересу\w*|просит|просят|ищет|ищут"
    r"|сда[её]тся|сдаются|сдам|сниму|предлага\w*|по\s+(?:мнению|предположению)|опаса\w*|опасени\w*"
    r"|предмет\s+высказывания|под\s+вопросом)\b",
    re.IGNORECASE,
)


def is_located_service_state(text: str, *, resolver: Any) -> bool:
    """True when one sentence names a service, its state and a place."""
    for sentence in re.split(r"(?<=[.!?;])\s+", text or ""):
        if (
            not _SERVICE_RE.search(sentence)
            or not _STATE_RE.search(sentence)
            or _NOT_A_REPORT_RE.search(sentence)
        ):
            continue
        if _LOCATOR_RE.search(sentence):
            return True
        if resolver is not None and any(
            entity.kind in {"place", "area"} for entity in resolver.resolve(sentence).entities
        ):
            return True
    return False
