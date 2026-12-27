"""Зона и стоимость доставки. Единственное место, где живут пороги.

Правила из базы (CLAUDE.md, раздел 3):
- бесплатно от 7 000 ₸ по городу и от 15 000 ₸ за городом;
- ниже порога: «от 600 ₸, точную цену назовёт оператор». К итогу эти 600 ₸
  не прибавляются, потому что точной цены мы не знаем;
- порог считается отдельно для каждого ресторана: каждый везёт свой заказ.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app import db
from app.text import compact, norm

CITY, SUBURB = "city", "suburb"

# Посёлок Заречный, но не улица Заречная: «в Заречном», «Заречный, 5»
_VILLAGE_ZARECHNY = re.compile(r"(?<!ул )(?<!улица )(?<!пер )(?<!переулок )(?<!пр )(?<!проспект )"
                               r"\bзаречн(ый|ом|ого|ому|ым)\b")
_SUBURB_WORDS = re.compile(r"\bпригород|\bза ?город|\bкала сыртында|\bзагородн")
_CITY_WORDS = re.compile(r"\bпо городу\b|\bв городе\b|\bв черте города\b|^город$|\bкала ишинде\b|\bкалада\b")


def guess_zone(text: str) -> str | None:
    """Подсказка, а не решение: зону всегда спрашиваем у гостя вместе с адресом.

    SUBURB, если названо место за городом (Нур-Сити в любом написании, Келешек,
    посёлок Заречный, «за городом», «пригород»); CITY, если гость прямо сказал
    «по городу»; None, если по тексту не понять. Улица Заречная остаётся None:
    это улица, а не посёлок."""
    t = norm(text).replace(".", " ")
    t = re.sub(r"\s+", " ", t)
    c = compact(text)
    if _SUBURB_WORDS.search(t) or "нурсити" in c or "келешек" in c or _VILLAGE_ZARECHNY.search(t):
        return SUBURB
    if _CITY_WORDS.search(t):
        return CITY
    return None


def stated_zone(text: str) -> str | None:
    """Зона, которую гость назвал прямо: «по городу», «за город», «пригород».
    Название места («Нурсити 12») сюда не входит: это только подсказка guess_zone."""
    t = re.sub(r"\s+", " ", norm(text).replace(".", " ")).strip()
    if _SUBURB_WORDS.search(t):
        return SUBURB
    if _CITY_WORDS.search(t):
        return CITY
    return None


def free_threshold(zone: str) -> int:
    rules = db.delivery_rules()
    if zone == CITY:
        return rules["free_from_city_kzt"]
    if zone == SUBURB:
        return rules["free_from_suburb_kzt"]
    raise ValueError(f"Неизвестная зона доставки: {zone}")


def is_free(subtotal: int, zone: str) -> bool:
    return subtotal >= free_threshold(zone)


@dataclass(frozen=True)
class Quote:
    """Доставка одного ресторана."""
    subtotal: int
    zone: str
    free: bool
    threshold: int
    missing: int          # сколько не хватает до бесплатной доставки (0, если бесплатно)
    fee_from: int | None  # «от 600 ₸», если не бесплатно; точную цену назовёт оператор

    def text(self) -> str:
        if self.free:
            return "доставка бесплатно"
        return f"доставка от {self.fee_from} ₸, точную цену назовёт оператор"


def quote(subtotal: int, zone: str) -> Quote:
    threshold = free_threshold(zone)
    free = subtotal >= threshold
    return Quote(
        subtotal=subtotal,
        zone=zone,
        free=free,
        threshold=threshold,
        missing=0 if free else threshold - subtotal,
        fee_from=None if free else db.delivery_rules()["courier_from_kzt"],
    )
