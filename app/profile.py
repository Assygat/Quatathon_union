"""Профиль гостя: аллергии, диета и вкусы, которые бот помнит между заказами.

Правила (CLAUDE.md, 7.1 и 7.7):
- Запоминаем только с согласия. Без согласия ограничения действуют на текущий заказ.
- До первого заказа «запомнить?» не спрашиваем: сначала помогаем с едой. Новому гостю
  бот предложит запомнить в сообщении о подтверждении заказа.
- Если гость сам пишет «запомни: …», это и есть согласие.
- Профиль применяется к каждому новому подбору, и бот каждый раз напоминает, что учёл.
- «Что ты обо мне помнишь» — пересказ профиля. «Забудь меня» — всё удаляется.
- Хранится только то, что нужно для подбора. Имени, телефона и адреса в профиле нет.
"""

from __future__ import annotations

from app import diets
from app.templates import t

EMPTY = {"allergens": [], "avoid": [], "vegetarian": False, "no_spicy": False, "diet_table": None}
# медицинские столы, при которых острое не предлагаем (по справочнику diets.json)
SPICY_TABLES = tuple(n for n in range(1, 11) if "острое" in diets.excluded(n))


def clean(data: dict | None) -> dict:
    """Профиль только из известных полей, без мусора."""
    data = data or {}
    table = data.get("diet_table")
    return {
        "allergens": [a for a in data.get("allergens") or [] if isinstance(a, str)],
        "avoid": [a for a in data.get("avoid") or [] if isinstance(a, str)],
        "vegetarian": bool(data.get("vegetarian")),
        "no_spicy": bool(data.get("no_spicy")),
        "diet_table": table if isinstance(table, int) else None,
    }


def is_empty(data: dict | None) -> bool:
    return clean(data) == EMPTY


def merge(old: dict | None, new: dict | None) -> dict:
    a, b = clean(old), clean(new)
    return {
        "allergens": a["allergens"] + [x for x in b["allergens"] if x not in a["allergens"]],
        "avoid": a["avoid"] + [x for x in b["avoid"] if x not in a["avoid"] and x not in b["allergens"]],
        "vegetarian": a["vegetarian"] or b["vegetarian"],
        "no_spicy": a["no_spicy"] or b["no_spicy"],
        "diet_table": b["diet_table"] or a["diet_table"],
    }


def covers(saved: dict | None, current: dict | None) -> bool:
    """Всё из текущего заказа уже есть в сохранённом профиле: спрашивать незачем."""
    return merge(saved, current) == clean(saved)


def describe(data: dict | None, lang: str) -> str:
    """«аллергия: орехи; убрать: лук; без острого; стол №5» — для пересказа гостю."""
    d = clean(data)
    parts = []
    if d["allergens"]:
        parts.append(t(lang, "p_allergy", items=", ".join(d["allergens"])))
    if d["avoid"]:
        parts.append(t(lang, "p_avoid", items=", ".join(d["avoid"])))
    if d["no_spicy"] or d["diet_table"] in SPICY_TABLES:
        parts.append(t(lang, "p_no_spicy"))
    if d["vegetarian"]:
        parts.append(t(lang, "p_veg"))
    if d["diet_table"]:
        parts.append(t(lang, "p_table", n=d["diet_table"]))
    return "; ".join(parts)
