"""Отзывы: ссылки на 2ГИС и Google Maps для каждого филиала (CLAUDE.md 7.8). Все ссылки — в этом файле.

Тексты отзывов и оценки к себе не копируем и не парсим: условия сервисов это запрещают.
Бот не пересказывает отзывы и не называет рейтинг — только даёт кнопки, где гость сам всё увидит.

Как проверить (команда, руками): запустить
    .venv/Scripts/python -m app.reviews
открыть каждую ссылку и убедиться, что это тот ресторан и тот филиал. Если поиск находит не то,
поправить строку запроса в QUERY ниже (например, добавить «Keruen City» или улицу).
"""

from __future__ import annotations

import re
from urllib.parse import quote, quote_plus

from app import hours

GOOGLE = "https://www.google.com/maps/search/?api=1&query={q}"
TWOGIS = "https://2gis.kz/aktobe/search/{q}"

# Строка поиска для Google: «название, адрес, Актобе». Пусто — собрать из адреса базы.
QUERY: dict[tuple[str, str], str] = {}


def _street(address: str) -> str:
    """«пр. Абилкайыр-хана, 67, 1 этаж» → «пр. Абилкайыр-хана, 67»: этаж поиску только мешает."""
    return re.sub(r",\s*\d+\s*этаж\s*$", "", address).strip()


def branch_links(restaurant: str) -> list[dict]:
    """[{address, google, twogis}] — по одному на филиал (у Traveler's Coffee их два)."""
    out = []
    for b in hours.branches_of(restaurant):
        query = QUERY.get((restaurant, b.address)) or f"{restaurant}, {_street(b.address)}, Актобе"
        out.append({"address": _street(b.address),
                    "google": GOOGLE.format(q=quote_plus(query, safe=",")),
                    "twogis": TWOGIS.format(q=quote(restaurant))})
    return out


def _short(address: str) -> str:
    return address.rsplit(",", 1)[-1].strip()      # «пр. Абилкайыр-хана, 52а» → «52а»


def buttons(restaurant: str, label_2gis: str = "Открыть в 2ГИС", label_google: str = "Открыть в Google Maps",
            short: bool = False) -> list[dict]:
    """Кнопки-ссылки для чата и /menu: одна на 2ГИС (поиск по названию) и по одной на Google Maps для каждого филиала.

    short: на /menu адрес уже написан в карточке, поэтому у филиала подпись короткая: «Google Maps · 52а»."""
    branches = branch_links(restaurant)
    if not branches:
        return []
    several = len(branches) > 1
    out = [{"kind": "open", "label": label_2gis, "url": branches[0]["twogis"]}]
    out += [{"kind": "open", "label": label_google + (f" · {_short(b['address']) if short else b['address']}" if several else ""), "url": b["google"]}
            for b in branches]
    return out


if __name__ == "__main__":       # список для ручной проверки командой
    from app import db
    for name in db.restaurant_names():
        for link in branch_links(name):
            print(f"{name} — {link['address']}\n  2ГИС:   {link['twogis']}\n  Google: {link['google']}")
