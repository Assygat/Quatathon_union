"""Одна допродажа из того же ресторана.

1. Доставка ещё платная и до порога не хватает немного (до 2 500 ₸): самая
   дешёвая позиция, которая закрывает разницу. Так в кейсе появляется
   картофель фри: 5 980 + 1 190 = 7 170 ₸, доставка бесплатная.
2. Иначе пара к основному блюду из напитков того же ресторана:
   плов — чай или айран, донер — айран или кола. Горячий чай есть только
   в Traveler's Coffee, поэтому в AFSONA к плову будет айран, а не чай из другого места.
3. Если с допродажей сумма выше бюджета, offer.over_budget = True: бот
   предупреждает и добавляет только с согласия. После отказа не предлагаем.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from app import delivery, menu
from app.hours import DELIVERY
from app.menu import Dish
from app.text import norm

MAX_GAP_FOR_THRESHOLD = 2500
EXTRA_COURSES = {"гарнир", "закуска", "напиток", "десерт", "выпечка", "хлеб"}

# (слова в названиях основных блюд) → (напитки по порядку предпочтения)
PAIRS = [
    (("плов", "лагман", "манты", "бешбармак", "шашлык", "казан", "куырдак", "сорпа", "нарын", "самса"),
     ("чай", "айран", "компот", "морс")),
    (("донер", "дурум", "кебаб", "пиде", "чопшиш", "кофте", "адана"), ("айран", "кока-кола", "кола")),
    (("бургер", "пицц", "фри", "наггетс", "чикен", "шницель"), ("кока-кола", "кола", "фанта", "спрайт")),
    (("рамен", "рис", "лапш", "ролл", "сомян", "фунчоз", "воккер", "вок"), ("фьюз", "чай", "кока-кола")),
]


@dataclass(frozen=True)
class Offer:
    dish: Dish
    reason: str            # "free_delivery" или "pairing"
    new_total: int
    over_budget: bool
    over_by: int           # на сколько выше бюджета (0, если не выше)


def _main_restaurant(cart: list[list]) -> str | None:
    sums: Counter = Counter()
    for dish_id, qty in cart:
        d = menu.get(dish_id)
        if d:
            sums[d.restaurant] += d.price * qty
    return sums.most_common(1)[0][0] if sums else None


def suggest(cart: list[list], budget: int | None, *, method: str | None = None, zone: str | None = None,
            declined: bool = False, no_spicy: bool = False, allergens=(), avoid=(),
            vegetarian: bool = False, diet=(), diet_strict: bool = False) -> Offer | None:
    if declined or not cart:
        return None
    restaurant = _main_restaurant(cart)
    if restaurant is None:
        return None
    in_cart = {i for i, _ in cart}
    dishes = [menu.get(i) for i, _ in cart]
    total = sum(menu.get(i).price * q for i, q in cart)
    subtotal = sum(menu.get(i).price * q for i, q in cart if menu.get(i).restaurant == restaurant)
    extras = [d for d in menu.search(restaurant=restaurant, courses=EXTRA_COURSES, no_spicy=no_spicy,
                                     allergens=allergens, avoid=avoid, vegetarian=vegetarian, diet=diet,
                                     diet_strict=diet_strict)
              if d.id not in in_cart and not d.ask_operator]
    if not extras:
        return None

    pick, reason = None, "pairing"
    if method == DELIVERY and zone:
        q = delivery.quote(subtotal, zone)
        if not q.free and q.missing <= MAX_GAP_FOR_THRESHOLD:
            closing = [d for d in extras if d.price >= q.missing and d.course != "напиток"]
            if closing:
                pick, reason = min(closing, key=lambda d: (d.price, d.id)), "free_delivery"

    if pick is None:
        names = " ".join(norm(d.name) for d in dishes if d)
        drinks = [d for d in extras if d.course == "напиток"]
        for main_words, drink_words in PAIRS:
            if any(w in names for w in main_words):
                for w in drink_words:
                    matching = [d for d in drinks if w in norm(d.name)]
                    if matching:
                        pick = min(matching, key=lambda d: (d.price, d.id))
                        break
            if pick:
                break
        if pick is None and drinks:
            pick = min(drinks, key=lambda d: (d.price, d.id))
    if pick is None:
        return None

    new_total = total + pick.price
    over_by = max(0, new_total - budget) if budget is not None else 0
    return Offer(pick, reason, new_total, over_by > 0, over_by)
