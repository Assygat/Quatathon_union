"""Корзина с сайта-меню: «Заказ из меню, Wok Point: Сомян ×1, Краб-крем ролл ×2».

Страница /menu собирает корзину одного ресторана. Текст для чата или WhatsApp строит сервер
(cart_text), а бот разбирает его кодом (parse), без ИИ: ищет названия только в меню этого
ресторана. Цены в тексте нет: цену бот берёт из базы, поэтому подправленный текст
не изменит сумму. Чего нет в меню ресторана, бот честно называет.

Названия иногда повторяются внутри ресторана (пахлава 100 и 500 гр): тогда к названию
добавляем порцию в скобках, а при разборе выбираем блюдо по ней.
"""

from __future__ import annotations

import re
from functools import lru_cache

from app import db, menu
from app.text import norm

PREFIXES = ("заказ из меню", "мазирден тапсырыс")   # «Мәзірден тапсырыс» после norm
MAX_QTY = 20
MAX_LINES = 30
QTY = re.compile(r"\s*[×xх*]\s*(\d{1,3})")
NEXT = re.compile(r",(?!\d)")


def _same(d: menu.Dish) -> tuple:
    """Одно и то же блюдо, записанное дважды («1литр» и «1 литр», одна цена)."""
    return d.price, re.sub(r"\s", "", (d.portion or "").lower())


def _dupes(restaurant: str) -> set[str]:
    seen: dict[str, set] = {}
    for d in menu.all_dishes():
        if d.restaurant == restaurant:
            seen.setdefault(norm(d.name), set()).add(_same(d))
    return {n for n, kinds in seen.items() if len(kinds) > 1}


def label(d: menu.Dish) -> str:
    """Название для текста корзины; порция в скобках, если название в ресторане повторяется."""
    if d.portion and norm(d.name) in _dupes(d.restaurant):
        return f"{d.name} ({d.portion})"
    return d.name


def cart_text(lines: list[tuple[menu.Dish, int]], lang: str = "ru") -> str:
    rest = lines[0][0].restaurant
    head = "Мәзірден тапсырыс" if lang == "kk" else "Заказ из меню"
    return f"{head}, {rest}: " + ", ".join(f"{label(d)} ×{q}" for d, q in lines)


@lru_cache(maxsize=16)
def _variants(restaurant: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(название после norm, id блюд) для одного ресторана, длинные первыми."""
    found: dict[str, list[menu.Dish]] = {}
    for d in menu.all_dishes():
        if d.restaurant != restaurant:
            continue
        found.setdefault(norm(d.name), []).append(d)
        if d.portion:
            found.setdefault(norm(f"{d.name} ({d.portion})"), []).append(d)
    out = []
    for name, dishes in found.items():
        if len({_same(d) for d in dishes}) == 1:
            dishes = dishes[:1]          # два одинаковых блюда (одна цена и порция): берём первое
        out.append((name, tuple(d.id for d in dishes)))
    return tuple(sorted(out, key=lambda v: -len(v[0])))


AFTER_QTY = re.compile(r"\s*(?:[×xх*]\s*(\d{1,2})|(\d{1,2})\s*(?:шт\w*|штук\w*|порц\w*|дана)?)(?![\d,])")
BEFORE_QTY = re.compile(r"(\d{1,2})\s*(?:шт\w*|штук\w*|порц\w*|дана)?\s*$")


def find_in(restaurant: str, text: str) -> list[tuple[tuple[str, ...], int]]:
    """Названия блюд одного ресторана в свободном тексте: «сомян 2 шт и краб-крем ролл» →
    [((id,), 2), ((id,), 1)]. Для чата общего стола: ищем только в меню этого стола."""
    t = norm(text)
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, tuple[str, ...], int]] = []
    for name, ids in _variants(restaurant):
        for m in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", t):
            s, e = m.span()
            if any(s < b and a < e for a, b in taken):
                continue
            after = AFTER_QTY.match(t, e)
            before = BEFORE_QTY.search(t[max(0, s - 12):s])
            qty = int(next(g for g in after.groups() if g)) if after else int(before.group(1)) if before else 1
            taken.append((s, e))
            found.append((s, ids, min(max(qty, 1), MAX_QTY)))
    return [(ids, q) for _, ids, q in sorted(found)]


def parse(text: str) -> dict | None:
    """{"restaurant", "lang", "lines": [(ids, qty)], "unknown": [текст]} или None, если это не корзина."""
    t = norm(text)
    head = next((p for p in PREFIXES if t.startswith(p)), None)
    if head is None or ":" not in t:
        return None
    where, body = t[len(head):].split(":", 1)
    where = where.strip(" ,.")
    restaurant = next((r for r in db.restaurant_names() if norm(r) == where), None)
    if restaurant is None:
        restaurant = next((r for r in db.restaurant_names() if norm(r) in where), None)
    if restaurant is None:
        return None
    lines: list[tuple[tuple[str, ...], int]] = []
    unknown: list[str] = []
    pos, body = 0, body.strip()
    while pos < len(body) and len(lines) + len(unknown) < MAX_LINES:
        while pos < len(body) and body[pos] in " ,.":
            pos += 1
        if pos >= len(body):
            break
        for name, ids in _variants(restaurant):
            end = pos + len(name)
            if body.startswith(name, pos) and (end == len(body) or body[end] in " ,.×xх*"):
                m = QTY.match(body, end)
                qty = min(max(int(m.group(1)), 1), MAX_QTY) if m else 1
                lines.append((ids, qty))
                pos = m.end() if m else end
                break
        else:
            m = NEXT.search(body, pos)          # «Фанта 0,25»: запятая внутри числа не делит
            nxt = m.start() if m else -1
            piece = body[pos:] if nxt < 0 else body[pos:nxt]
            piece = QTY.sub("", piece).strip()
            if piece:
                unknown.append(piece)
            pos = len(body) if nxt < 0 else nxt + 1
    return {"restaurant": restaurant, "lang": "kk" if head != PREFIXES[0] else "ru",
            "lines": lines, "unknown": unknown}
