"""Сторож перед отправкой: каждое блюдо, цена, сумма и ресторан в ответе сверяются с базой.

Почему он нужен, если всё считает код: ответ собирается из многих кусков
(шаблоны, набор, допродажа, поиск блюда, а позже формулировки ИИ). Сторож —
последняя проверка, что гость не увидит ни одной выдуманной цены, блюда или
ресторана. Не совпало — бот отвечает по безопасному шаблону и зовёт оператора.

Что проверяется:
1. Строки набора «- Блюдо - 2 790 ₸» и «- Блюдо: 3 × 1 590 ₸ = 4 770 ₸»: блюдо есть
   в базе, цена совпадает с базой (в ресторане из ответа), умножение верное.
2. «Итого: X ₸» равно сумме строк набора в том же ответе.
3. Рестораны в шаблонных фразах («Советую …», «Ещё вариант: …», «Самовывоз из …»)
   есть в базе; блюдо и цена в допродаже совпадают с базой.
4. Любая сумма «N ₸» в ответе посчитана кодом в этом ответе (templates.money)
   или записана в самих шаблонах. Число из ниоткуда — ошибка.
5. Чек (CLAUDE.md 5.1): ресторан под заголовком «*Ваш набор*» есть в базе; каждая позиция
   «Блюдо  ×2» со строкой суммы под ней — блюдо этого ресторана, сумма = цена из базы × количество;
   строка с одной суммой без блюда над ней — ошибка; «*Итого*» равно сумме позиций.
"""

from __future__ import annotations

import re
from collections import defaultdict
from contextlib import contextmanager
from functools import lru_cache

from app import db, menu, templates

AMOUNT = re.compile(r"(\d{1,3}(?: \d{3})*) ₸")
LINE_QTY = re.compile(r"^- (?P<name>.+): (?P<q>\d+) × (?P<price>\d[\d ]*) ₸ = (?P<sum>\d[\d ]*) ₸\s*$", re.M)
LINE_ONE = re.compile(r"^(?:\d{1,2} )?- (?P<name>.+) - (?P<price>\d[\d ]*) ₸\s*$", re.M)   # «1 - Плов, AFSONA - 3 390 ₸»
TOTAL = re.compile(r"Итого: (\d[\d ]*) ₸|Барлығы: (\d[\d ]*) ₸")
HEADER = re.compile(r"^(?P<restaurant>[^\n:-][^\n:]*):$", re.M)
CARD_HEAD = re.compile(r"^\*(?P<title>[^*\n]+)\*\n(?P<restaurant>[^\n]+)$", re.M)    # «*Ваш набор*\nWok Point»
CARD_ITEM = re.compile(r"^(?P<name>[^\n]+?)  ×(?P<q>\d+)\n(?P<sum>\d[\d ]*) ₸$", re.M)  # «Воккер  ×2\n6 380 ₸»
BARE_SUM = re.compile(r"^\d[\d ]* ₸$", re.M)
SKIP_KEYS = {"spice_warning"}   # начинается с {name}: совпала бы с любой строкой «Время: …»


def _num(s: str) -> int:
    return int(s.replace(" ", ""))


@lru_cache(maxsize=1)
def _prices() -> dict[str, set[tuple[str, int]]]:
    """Название блюда → {(ресторан, цена)}. Названия повторяются, поэтому множество."""
    index: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for d in menu.all_dishes():
        index[d.name].add((d.restaurant, d.price))
    return index


@lru_cache(maxsize=1)
def _template_amounts() -> frozenset[int]:
    """Суммы, записанные прямо в шаблонах (пример «до 7 000 ₸» в приветствии)."""
    found = set()
    for texts in templates.TEXTS.values():
        for text in texts.values():
            found |= {_num(a) for a in AMOUNT.findall(text)}
    return frozenset(found)


def _pattern(template: str) -> re.Pattern | None:
    parts = re.split(r"(\{\w+\})", template)
    if not any(p in ("{restaurant}", "{name}") for p in parts):
        return None
    out, used = [], set()
    for part in parts:
        m = re.fullmatch(r"\{(\w+)\}", part)
        if not m:
            out.append(re.escape(part))
        elif m.group(1) in ("restaurant", "name") and m.group(1) not in used:
            used.add(m.group(1))
            out.append(rf"(?P<{m.group(1)}>[^\n:]+?)" if m.group(1) == "restaurant" else r"(?P<name>[^\n]+?)")
        elif m.group(1) == "price" and "price" not in used:
            used.add("price")
            out.append(r"(?P<price>\d[\d ]*) ₸")
        else:
            out.append(r"[^\n]*?")
    anchor = "^" if template.startswith("{") else ""
    return re.compile("(?m)" + anchor + "".join(out))


@lru_cache(maxsize=1)
def _phrases() -> tuple[re.Pattern, ...]:
    """Шаблонные фразы, в которых код подставляет ресторан или блюдо (русские и казахские)."""
    found = {}
    for texts in templates.TEXTS.values():
        for key, text in texts.items():
            if key in SKIP_KEYS:
                continue
            pattern = _pattern(text)
            if pattern:
                found[pattern.pattern] = pattern
    return tuple(found.values())


# --- сбор сумм, посчитанных кодом ------------------------------------------

@contextmanager
def watch():
    """Пока идёт ответ, запоминаем каждую сумму, которую код отформатировал через money()."""
    seen: list[int] = []
    token = templates.AMOUNTS.set(seen)
    try:
        yield seen
    finally:
        templates.AMOUNTS.reset(token)


# --- сама проверка ---------------------------------------------------------

def check(text: str, computed: list[int] | set[int] | None = None) -> list[str]:
    """Пустой список — всё сверено. Иначе описание каждого несовпадения."""
    problems: list[str] = []
    names = set(db.restaurant_names())
    prices = _prices()
    mentioned: set[str] = set()

    for pattern in _phrases():
        for m in pattern.finditer(text):
            groups = m.groupdict()
            r = groups.get("restaurant")
            if r is not None:
                if r.strip() not in names:
                    problems.append(f"ресторана нет в базе: «{r.strip()}»")
                else:
                    mentioned.add(r.strip())
            name = groups.get("name")
            if name is not None:
                if name not in prices:
                    problems.append(f"блюда нет в базе: «{name}»")
                elif groups.get("price") and _num(groups["price"]) not in {p for _, p in prices[name]}:
                    problems.append(f"цена «{name}» не совпадает с базой: {groups['price']} ₸")
    for m in HEADER.finditer(text):
        if m.group("restaurant") in names:
            mentioned.add(m.group("restaurant"))
    heads: list[tuple[int, str]] = []
    for m in CARD_HEAD.finditer(text):
        if re.match(r"(Итого|Барлығы):", m["title"]):
            continue
        if m["restaurant"] not in names:
            problems.append(f"ресторана нет в базе: «{m['restaurant']}»")
        else:
            mentioned.add(m["restaurant"])
            heads.append((m.start(), m["restaurant"]))

    def lookup(name: str) -> bool:
        """«- Плов, AFSONA - 3 390 ₸» — вариант из поиска, а не строка набора: в «Итого» не входит."""
        return any(name.endswith(", " + r) for r in names)

    def known(name: str, price: int) -> str | None:
        restaurant = None
        for r in names:                      # строка поиска: «- Пицца, Wok Point - 2 690 ₸»
            if name.endswith(", " + r):
                name, restaurant = name[: -len(r) - 2], r
                break
        if name not in prices:
            return f"блюда нет в базе: «{name}»"
        options = prices[name]
        scope = {restaurant} if restaurant else (mentioned or names)
        if not any(r in scope and p == price for r, p in options):
            return f"цена «{name}» {price} ₸ не совпадает с базой"
        return None

    events = []                          # (позиция, «строка» или «итог», сумма)
    line_sums: list[int] = []
    item_sums: set[int] = set()           # позиции строк-сумм, которые стоят под блюдом
    for m in CARD_ITEM.finditer(text):
        q, total = int(m["q"]), _num(m["sum"])
        item_sums.add(m.start("sum"))
        r = next((r for pos, r in reversed(heads) if pos < m.start()), None)
        if m["name"] not in prices:
            problems.append(f"блюда нет в базе: «{m['name']}»")
        elif q < 1 or not any((r is None or rr == r) and p * q == total for rr, p in prices[m["name"]]):
            problems.append(f"сумма «{m['name']}» ×{q} = {total} ₸ не совпадает с ценой в базе")
        if r is None:
            problems.append(f"позиция «{m['name']}» вне чека с рестораном")
        events.append((m.start(), "line", total))
    for m in BARE_SUM.finditer(text):
        if m.start() not in item_sums:
            problems.append(f"сумма без блюда: «{m.group(0)}»")
    for m in LINE_QTY.finditer(text):
        price, q, total = _num(m["price"]), int(m["q"]), _num(m["sum"])
        if price * q != total:
            problems.append(f"неверное умножение: {q} × {price} ≠ {total}")
        if problem := known(m["name"], price):
            problems.append(problem)
        events.append((m.start(), "line", total))
    for m in LINE_ONE.finditer(text):
        price = _num(m["price"])
        if problem := known(m["name"], price):
            problems.append(problem)
        if lookup(m["name"]):
            line_sums.append(price)
        else:
            events.append((m.start(), "line", price))
    for line in text.splitlines():
        if re.match(r"(?:\d{1,2} )?- ", line) and "₸" in line and not (LINE_QTY.match(line) or LINE_ONE.match(line)):
            problems.append(f"непонятная строка с ценой: «{line}»")

    # Каждое «Итого» равно сумме строк набора над ним (в одном ответе бывает новый набор и сразу итог заказа)
    events += [(m.start(), "total", _num(m.group(1) or m.group(2))) for m in TOTAL.finditer(text)]
    running = 0
    for _, kind, value in sorted(events):
        if kind == "line":
            running += value
            line_sums.append(value)
        else:
            if running and value != running:
                problems.append(f"итог {value} ₸ не равен сумме строк {running} ₸")
            running = 0

    allowed = set(computed or ()) | _template_amounts() | set(line_sums)
    for a in AMOUNT.findall(text):
        if _num(a) not in allowed:
            problems.append(f"сумма {a} ₸ не посчитана кодом")
    return problems
