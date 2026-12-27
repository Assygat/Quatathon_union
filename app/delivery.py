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

CITY, SUBURB = "city", "suburb"


def _norm(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"[\s\-]+", " ", text).strip()


def zone_for_address(address: str) -> str:
    """Пригород, если в адресе названо место из списка в базе (Нур-Сити, Келешек,
    Заречный, «пригород»), иначе город. Сравнение без учёта регистра, дефисов и ё."""
    a = _norm(address)
    for place in db.delivery_rules()["suburb"]:
        p = _norm(place)
        stem = p[:-2] if len(p) > 6 else p  # без окончания: «Заречный» ловит «в Заречном»
        if stem in a:
            return SUBURB
    return CITY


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
