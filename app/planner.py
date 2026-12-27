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

from app import menu
from app.menu import Dish

MAIN_SHARE = 0.8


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
    if cats and "Супы" in cats:   # сорпа, кеспе, рамен: в этих кухнях суп — полноценная еда
        courses = courses | {"суп"}
    found = menu.search(restaurant=restaurant, courses=courses, real_main=True, **filters)
    good = [d for d in found if not d.ask_operator]
    return good or found


def is_menu_id(word: str) -> bool:
    """«MK063»: гость выбрал блюдо на сайте-меню, а не назвал его словами."""
    return bool(re.fullmatch(r"MK\d{3}", word))


def plan(restaurant: str, people: int, budget: int, *, cuisine: str | None = None, no_spicy: bool = False,
         allergens=(), avoid=(), vegetarian: bool = False, kids: bool = False, must=()) -> Plan | None:
    """Набор для people человек не дороже budget. None, если в ресторане
    нет ни одного подходящего основного блюда. must: начала названий блюд,
    которые гость назвал сам («плов»): одно такое блюдо кладём первым."""
    if people < 1 or budget < 0:
        raise ValueError("Нужно хотя бы 1 человек и неотрицательный бюджет")
    filters = dict(cuisine=cuisine, no_spicy=no_spicy, allergens=allergens, avoid=avoid, vegetarian=vegetarian)
    mains = _mains(restaurant, filters, kids)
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

    # 1. Блюда на компанию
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

    # 1а. Блюдо, которое гость назвал сам
    for stem in must:
        if is_menu_id(stem):
            # блюдо с сайта кладём как есть, любого раздела; порцию засчитываем только за еду
            d = menu.get(stem)
            counts = d is not None and (d.course in menu.MAIN | menu.GROUP or d.course == "суп")
            reserve = cheapest.price * max(portions - (1 if counts else 0), 0)
            if (d is not None and d.restaurant == restaurant and d.id not in used
                    and d.price <= remaining - reserve
                    and d in menu.search(restaurant=restaurant, **{**filters, "cuisine": None})):
                _add(result.lines, d)
                used.add(d.id)
                remaining -= d.price
                if counts:
                    portions -= d.serves if d.serves and d.serves <= portions else 1
            continue
        if portions <= 0:
            break
        named = [d for d in menu.search(restaurant=restaurant, courses=menu.MAIN | menu.GROUP | {"суп"},
                                        name_words=[stem], **{**filters, "cuisine": None})
                 if d.id not in used and d.price <= remaining - cheapest.price * (portions - 1)]
        named = [d for d in named if not d.ask_operator] or named
        if named:
            dish = min(named, key=lambda d: (d.price, d.id))
            _add(result.lines, dish)
            used.add(dish.id)
            remaining -= dish.price
            portions -= dish.serves if dish.serves and dish.serves <= portions else 1

    # 2. Основное каждому
    pool = max(remaining * MAIN_SHARE, cheapest.price * portions)
    spent = 0
    for slot in range(portions):
        left = portions - slot
        limit = min((pool - spent) / left, remaining - cheapest.price * (left - 1))
        fresh = [d for d in mains if d.id not in used and d.price <= limit]
        pick_from = fresh or [d for d in mains if d.price <= limit] or [cheapest]
        # суп берём, только если основное блюдо не помещается в долю
        dish = max(pick_from, key=lambda d: (d.course != "суп", d.price, -mains.index(d)))
        _add(result.lines, dish)
        used.add(dish.id)
        spent += dish.price
        remaining -= dish.price

    # 3. Общее: салат, закуска, хлеб
    per_course = 1 + (people - 1) // 4
    for course in menu.SHARED:
        options = [d for d in menu.search(restaurant=restaurant, courses={course}, **{**filters, "cuisine": None})
                   if not d.ask_operator and d.id not in used]
        for d in options[:per_course]:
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
