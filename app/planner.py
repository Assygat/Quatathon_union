"""Подбор набора под бюджет и число людей в одном ресторане.

Порядок:
1. Компания от 4 человек: сначала блюда «на компанию» с полем serves
   (Хан-плов на 6-8, Бешбармак на 4), если они вписываются в долю бюджета.
2. Каждому гостю основное блюдо. Доля на основные — 80% бюджета, остальное
   на общие блюда. Повторяем блюдо, только если разных не хватает.
3. Общее: салат, закуска, хлеб — сколько поместится (по одному на 4 человека).
4. Напитки и соусы едой не считаются и в набор не входят (их предлагает upsell).
5. Сумма не выше бюджета. Если даже самое дешёвое основное каждому дороже
   бюджета, возвращаем самый дешёвый реальный вариант с over_budget=True.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import re

from app import diets, menu
from app.menu import Dish

MAIN_SHARE = 0.8
MAX_MAIN_KINDS = 6      # разных основных блюд в наборе на компанию
MAX_SHARED_KINDS = 2    # разных салатов (закусок, хлеба) в наборе


@dataclass
class Plan:
    restaurant: str
    people: int
    budget: int
    lines: list[tuple[Dish, int]] = field(default_factory=list)   # (блюдо, количество)
    over_budget: bool = False

    @property
    def total(self) -> int:
        return sum(d.price * q for d, q in self.lines)

    @property
    def per_person(self) -> int:
        return round(self.total / self.people)

    def cart(self) -> list[list]:
        return [[d.id, q] for d, q in self.lines]

    def dishes(self) -> list[Dish]:
        return [d for d, _ in self.lines]


def _add(lines: list[tuple[Dish, int]], dish: Dish) -> None:
    for i, (d, q) in enumerate(lines):
        if d.id == dish.id:
            lines[i] = (d, q + 1)
            return
    lines.append((dish, 1))


def _mains(restaurant: str, filters: dict, kids: bool) -> list[Dish]:
    courses = menu.MAIN | ({"детское"} if kids else set())
    cats = menu.CUISINES.get(filters.get("cuisine") or "", {}).get(restaurant)
    if not filters.get("cuisine"):   # «из Sarqyt что-нибудь»: кухню не назвали, берём кухни ресторана
        cats = set().union(*(c.get(restaurant) or set() for c in menu.CUISINES.values()))
    if cats and "Супы" in cats:   # сорпа, кеспе, рамен: в этих кухнях суп — полноценная еда
        courses = courses | {"суп"}
    if filters.get("diet"):          # при столе каша, омлет и суп — тоже еда: основного подходящего мало
        courses = courses | {"суп", "завтрак"}
    found = menu.search(restaurant=restaurant, courses=courses, real_main=True, **filters)
    good = [d for d in found if not d.ask_operator]
    return good or found


def is_menu_id(word: str) -> bool:
    """«MK063»: гость выбрал блюдо на сайте-меню, а не назвал его словами."""
    return bool(re.fullmatch(r"MK\d{3}", word))


def plan(restaurant: str, people: int, budget: int, *, cuisine: str | None = None, no_spicy: bool = False,
         allergens=(), avoid=(), vegetarian: bool = False, kids: bool = False, must=(),
         spicy_first: bool = False, diet=(), diet_strict: bool = False) -> Plan | None:
    """Набор для people человек не дороже budget. None, если в ресторане
    нет ни одного подходящего основного блюда. must: блюда, которые гость назвал сам,
    в виде (id, количество или None[, можно меньше]): их кладём первыми.
    spicy_first: гость прямо просил острое — острые блюда берём раньше остальных.
    diet: медицинские столы (diets.py): avoid не берём, likely раньше ask. Блюда, названные гостем,
    стол не убирает: о них движок предупреждает отдельно."""
    if people < 1 or budget < 0:
        raise ValueError("Нужно хотя бы 1 человек и неотрицательный бюджет")
    filters = dict(cuisine=cuisine, no_spicy=no_spicy, allergens=allergens, avoid=avoid, vegetarian=vegetarian,
                   diet=tuple(diet), diet_strict=diet_strict)
    mains = _mains(restaurant, filters, kids)
    if spicy_first:
        mains.sort(key=lambda d: not d.spicy)
    if not mains:
        return None
    result = Plan(restaurant, people, budget)
    cheapest = min(mains, key=lambda d: (d.price, d.id))

    # Денег не хватает даже на самое дешёвое каждому: честный ближайший вариант
    if cheapest.price * people > budget:
        result.lines = [(cheapest, people)]
        result.over_budget = True
        return result

    remaining, portions, used = budget, people, set()

    # 1. Блюда, которые гость назвал сам: кладём как есть, любого раздела; порции засчитываем только за еду
    for dish_id, qty, *flex in must:
        d = menu.get(dish_id)
        if d is None or d.restaurant != restaurant or d.id in used:
            continue
        confirmed = len(flex) > 1 and flex[1]   # гость сам подтвердил блюдо, хотя в нём указан его аллерген
        if not confirmed and d not in menu.search(restaurant=restaurant, **{**filters, "cuisine": None, "diet": ()}):
            continue
        n = qty or 1
        counts = d.course in menu.MAIN | menu.GROUP or d.course == "суп"
        cover = lambda n: min(portions, n * (d.serves if d.serves and d.serves > 1 else 1)) if counts else 0
        fits = lambda n: d.price * n <= remaining - cheapest.price * max(portions - cover(n), 0)
        while flex and flex[0] and n > 1 and not fits(n):
            n -= 1          # «каждому по бургеру» не влезает в бюджет: берём сколько влезает
        if not fits(n):
            continue
        covered = cover(n)
        for _ in range(n):
            _add(result.lines, d)
        used.add(d.id)
        remaining -= d.price * n
        portions -= covered

    # 1а. Блюда на компанию
    if people >= 4:
        fair_per_person = budget / people
        group = [d for d in menu.search(restaurant=restaurant, courses=menu.GROUP | menu.MAIN, **filters)
                 if d.serves and not d.ask_operator]
        for g in sorted(group, key=lambda d: (d.price / d.serves, d.id)):
            if (g.serves <= portions and g.price <= fair_per_person * g.serves
                    and remaining - g.price >= cheapest.price * (portions - g.serves)):
                _add(result.lines, g)
                used.add(g.id)
                remaining -= g.price
                portions -= g.serves

    # 2. Основное каждому. Видов не больше MAX_MAIN_KINDS: на 15 человек 6 блюд по 2-3 порции,
    # а не 15 разных строк — чек короче 1000 знаков и читается за секунду
    pool = max(remaining * MAIN_SHARE, cheapest.price * portions)
    spent, kinds = 0, []
    for slot in range(portions):
        left = portions - slot
        limit = min((pool - spent) / left, remaining - cheapest.price * (left - 1))
        fresh = [d for d in mains if d.id not in used and d.price <= limit]
        if len(kinds) >= MAX_MAIN_KINDS:
            count = {d.id: q for d, q in result.lines}
            fresh = sorted((d for d in kinds if d.price <= limit), key=lambda d: count.get(d.id, 0))[:1]
        pick_from = fresh or [d for d in mains if d.price <= limit] or [cheapest]
        # суп берём, только если основное блюдо не помещается в долю
        # при столе сначала likely, потом ask (diets.rank: меньше — лучше)
        # острое не просили — сначала неострые основные (острое просили — наоборот)
        dish = max(pick_from, key=lambda d: (tuple(-x for x in diets.rank(d.id, filters["diet"])),
                                             d.course != "суп" or bool(filters["diet"]),
                                             d.spicy if spicy_first else not d.spicy,
                                             d.price, -mains.index(d)))
        _add(result.lines, dish)
        used.add(dish.id)
        if dish.id not in {k.id for k in kinds}:
            kinds.append(dish)
        spent += dish.price
        remaining -= dish.price

    # 3. Общее: салат, закуска, хлеб
    per_course = 1 + (people - 1) // 4
    for course in menu.SHARED:
        options = [d for d in menu.search(restaurant=restaurant, courses={course}, **{**filters, "cuisine": None})
                   if not d.ask_operator and d.id not in used]
        sorts = options[:min(per_course, MAX_SHARED_KINDS)]      # не больше двух видов, остальное — порциями
        for k in range(per_course):
            if not sorts:
                break
            d = sorts[k % len(sorts)]
            if d.price <= remaining:
                _add(result.lines, d)
                used.add(d.id)
                remaining -= d.price
    return result


def best_plans(restaurants: list[str], people: int, budget: int, **kwargs) -> list[Plan]:
    """Наборы по нескольким ресторанам, лучший первым: сначала те, что
    в бюджете, затем порядок ресторанов (для кухни он задан в menu.CUISINES).
    Если все вне бюджета, первым идёт самый дешёвый."""
    plans = [p for r in restaurants if (p := plan(r, people, budget, **kwargs))]
    if plans and all(p.over_budget for p in plans):
        return sorted(plans, key=lambda p: p.total)
    order = {r: i for i, r in enumerate(restaurants)}
    return sorted(plans, key=lambda p: (p.over_budget, order[p.restaurant]))
