"""Поиск блюд по базе с фильтрами.

Цены и названия из таблицы menu, отбор по тегам из таблицы tags.
Теги построены по словам описания и кухней не подтверждены, поэтому:
- при аллергии исключаем блюда, где аллерген назван (mentions) или обычно
  бывает в соусе (likely_hidden), а об остальных ничего не гарантируем;
- блюда с ask_operator (описание неточное или его нет) ставим в конец.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from app import db, diets
from app.text import norm

# Кухня гостя → рестораны (в порядке, в каком их советовать) и разделы меню,
# из которых брать основные блюда (None = все разделы ресторана).
CUISINES: dict[str, dict[str, set[str] | None]] = {
    "asian": {"Wok Point": {"Воккер", "Роллы", "Супы", "Чикен", "Комбо"},
              "Afsona Family": {"Японская кухня"}, "NAN Cakes&Bakes": {"Азия", "Паста и Азия"}},
    "kazakh": {"Sarqyt": {"Горячие блюда", "Блюда на мангале", "Блюда из печи", "Супы", "Салаты",
                          "Холодные закуски", "Горячие закуски", "Выпечка"}},
    "uzbek": {"AFSONA": None, "Afsona Family": {"Горячие блюда", "Мангал", "Тесто", "Супы"}},
    "turkish": {"Taksim Fast Food": None, "Sarqyt": {"Турецкая кухня"}, "NAN Cakes&Bakes": None},
    "fastfood": {"Taksim Fast Food": None, "Friday": None, "Wok Point": {"Ролл/Бургер", "Пицца", "Кебабы"}},
    "european": {"Traveler's Coffee": None, "NAN Cakes&Bakes": None},
    "halal": {"Friday": None},   # халал прямо назван только Friday
}
CUISINE_LABEL = {"asian": "азиатская", "kazakh": "казахская", "uzbek": "узбекская и восточная",
                 "turkish": "турецкая", "fastfood": "фастфуд", "european": "европейская", "halal": "халал"}

MAIN = {"основное"}
GROUP = {"на компанию", "комбо"}
SHARED = ("салат", "закуска", "хлеб")
NOT_FOOD = {"напиток", "соус"}
MIN_MAIN_WEIGHT = 200  # онигири на 107-130 г не считаем едой на человека
MEAT = "мясо, вид не указан"


@dataclass(frozen=True)
class Dish:
    id: str
    restaurant: str
    category: str
    name: str
    price: int
    portion: str
    weight_g: int | None
    description: str
    course: str
    proteins: tuple[str, ...]
    mentions: tuple[str, ...]
    likely_hidden: tuple[str, ...]
    spice: str
    serves: int | None       # нижняя граница: «6-8» → 6, «4+» → 4
    ask_operator: bool

    @property
    def spicy(self) -> bool:
        return self.spice == "острое"

    @property
    def spice_warning(self) -> str | None:
        """Предупреждение для гостя, который просит без острого."""
        if self.spice == "пикантное":
            return "вкус назван пикантным"
        if self.spice == "неострое, подают с острым перцем":
            return "подают с острым перцем, можно попросить без него"
        return None


def _serves(value: str | None) -> int | None:
    m = re.match(r"\d+", value or "")
    return int(m.group()) if m else None


@lru_cache(maxsize=1)
def all_dishes() -> tuple[Dish, ...]:
    con = db.connect()
    try:
        rows = con.execute(
            "SELECT m.id, m.restaurant, m.category, m.name, m.price_kzt, m.portion, m.weight_g, "
            "coalesce(nullif(m.description, ''), m.composition) AS description, "
            "t.course, t.proteins, t.mentions, t.likely_hidden, t.spice, t.serves, t.ask_operator "
            "FROM menu m JOIN tags t USING (id) ORDER BY m.id").fetchall()
    finally:
        con.close()
    return tuple(Dish(r["id"], r["restaurant"], r["category"], r["name"], r["price_kzt"], r["portion"] or "",
                      r["weight_g"], r["description"] or "", r["course"], tuple(json.loads(r["proteins"])),
                      tuple(json.loads(r["mentions"])), tuple(json.loads(r["likely_hidden"])), r["spice"],
                      _serves(r["serves"]), bool(r["ask_operator"])) for r in rows)


@lru_cache(maxsize=1)
def _by_id() -> dict[str, Dish]:
    return {d.id: d for d in all_dishes()}


def get(dish_id: str) -> Dish | None:
    return _by_id().get(dish_id)


def restaurants_for(cuisine: str | None) -> list[str]:
    if cuisine is None:
        return list(db.restaurant_names())
    return list(CUISINES.get(cuisine, {}))


def has_kids_menu(restaurant: str) -> bool:
    return any(d.restaurant == restaurant and d.course == "детское" for d in all_dishes())


def blocked_by(dish: Dish, allergens=(), avoid=()) -> list[str]:
    """Почему блюдо нельзя: аллерген назван в описании или обычно есть в соусе,
    нежелательный продукт («без лука») назван в описании."""
    reasons = [a for a in allergens if a in dish.mentions or _hidden(dish, a)
               or (a in ("рыба", "морепродукты") and a in dish.proteins)]
    reasons += [a for a in avoid if a in dish.mentions]
    return reasons


# Как назвать аллерген словами из описания: «грецким орехом» → «грецкий орех». Первое совпадение выигрывает.
NAMED_AS = {
    "орехи": ((r"грецк\w* орех", "грецкий орех"), (r"кедров\w* орех", "кедровый орех"), (r"миндал", "миндаль"),
              (r"фисташ", "фисташки"), (r"кешью", "кешью"), (r"фундук", "фундук"), (r"нутелл|nutella", "нутелла"),
              (r"орех", "орехи")),
    "арахис": ((r"арахис", "арахис"),),
    "кунжут": ((r"кунжут", "кунжут"), (r"хумус", "хумус")),
    "молочное": ((r"сыр", "сыр"), (r"сливк", "сливки"), (r"сметан", "сметана"), (r"йогурт", "йогурт"),
                 (r"творо", "творог"), (r"моцарел", "моцарелла"), (r"молок|молочн", "молоко")),
    "яйца": ((r"яйц|яиц|яичн", "яйцо"), (r"майонез", "майонез"), (r"омлет", "омлет")),
    "рыба": ((r"лосос", "лосось"), (r"с[её]мг", "сёмга"), (r"тун[еца]", "тунец"), (r"форел", "форель"), (r"рыб", "рыба")),
    "морепродукты": ((r"кревет", "креветки"), (r"краб", "краб"), (r"мид[ий]", "мидии")),
    "соя": ((r"соев", "соевый соус"), (r"терияки", "соус терияки")),
    "лук": ((r"\bлук", "лук"),), "чеснок": ((r"чеснок|чесноч", "чеснок"),), "грибы": ((r"гриб|шампин", "грибы"),),
}


def allergen_hits(dish: Dish, allergens) -> list[tuple[str, str, str]]:
    """Что в блюде совпало с аллергией гостя: (аллерген, «named» или «maybe», как написано).
    named — указано в описании (mentions, или рыба/морепродукты в составе белка);
    maybe — может содержать: обычно бывает в соусе, но в описании не названо (likely_hidden)."""
    text = (dish.description or "").lower()
    out = []
    for a in allergens:
        if a in dish.mentions or (a in ("рыба", "морепродукты") and a in dish.proteins):
            what = next((word for rx, word in NAMED_AS.get(a, ()) if re.search(rx, text)), a)
            out.append((a, "named", what))
        elif _hidden(dish, a):
            out.append((a, "maybe", a))
    return out


def _hidden(dish: Dish, a: str) -> bool:
    """Может содержать: обычно бывает в соусе (likely_hidden). Крабовый крем и крабовые палочки делают
    из рыбы (сурими), поэтому при аллергии на рыбу они тоже «может содержать»."""
    return a in dish.likely_hidden or (a == "рыба" and bool(re.search(r"краб", f"{dish.name} {dish.description}".lower())))


def is_vegetarian_candidate(dish: Dish) -> bool:
    """Мяса, рыбы и морепродуктов в описании нет. Это не гарантия: бульон
    и соусы могут быть мясными, поэтому бот предупреждает гостя."""
    return not dish.proteins and "рыба" not in dish.mentions and "морепродукты" not in dish.mentions


def _matches_words(dish: Dish, words) -> bool:
    text = norm(f"{dish.name} {dish.description}")
    return all(w in text for w in words)


def search(*, restaurant: str | None = None, cuisine: str | None = None, courses=None,
           max_price: int | None = None, no_spicy: bool = False, protein: str | None = None,
           allergens=(), avoid=(), vegetarian: bool = False, words=(), name_words=(),
           real_main: bool = False, diet=(), diet_strict: bool = False) -> list[Dish]:
    """Блюда под условия. Порядок: сначала с точным описанием, без «пикантного»
    (если просили без острого), при медицинском столе сначала likely, потом ask; потом по цене.
    diet: номера столов, блюда avoid не берём; diet_strict: только likely (номер стола неизвестен)."""
    allowed_rest = {restaurant} if restaurant else None
    cuisine_map = CUISINES.get(cuisine) if cuisine else None
    if cuisine_map is not None:
        allowed_rest = set(cuisine_map) if allowed_rest is None else allowed_rest & set(cuisine_map)
    found = []
    for d in all_dishes():
        if allowed_rest is not None and d.restaurant not in allowed_rest:
            continue
        if courses is not None and d.course not in courses:
            continue
        if cuisine_map is not None and d.course in MAIN | GROUP:
            cats = cuisine_map.get(d.restaurant)
            if cats is not None and d.category not in cats:
                continue
        if max_price is not None and d.price > max_price:
            continue
        if no_spicy and d.spicy:
            continue
        if protein and protein not in d.proteins:
            continue
        if blocked_by(d, allergens, avoid):
            continue
        if vegetarian and not is_vegetarian_candidate(d):
            continue
        if words and not _matches_words(d, words):
            continue
        if name_words and not all(w in norm(d.name) for w in name_words):
            continue
        if real_main and d.weight_g is not None and d.weight_g < MIN_MAIN_WEIGHT:
            continue
        if diet and diets.blocked(d.id, diet, diet_strict):
            continue
        found.append(d)
    return sorted(found, key=lambda d: (d.ask_operator, diets.rank(d.id, diet), no_spicy and d.spice_warning is not None,
                                        d.price, d.id))
