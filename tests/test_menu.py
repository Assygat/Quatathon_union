"""Поиск по меню: фильтры по ресторану, кухне, типу, цене, остроте, белку, ограничениям."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db, menu  # noqa: E402


def ids(dishes):
    return {d.id for d in dishes}


def test_all_dishes_loaded_with_tags():
    dishes = menu.all_dishes()
    assert len(dishes) == 763
    assert menu.get("MK068").name == "Сомян" and menu.get("MK068").price == 3190


def test_prices_match_database():
    for d in menu.all_dishes()[::50]:
        assert db.get_item(d.id)["price_kzt"] == d.price


def test_restaurant_and_course():
    found = menu.search(restaurant="Wok Point", courses={"закуска"})
    assert {d.name for d in found} == {"Лепешка", "Картофель фри"}


def test_asian_cuisine_excludes_pizza_and_burgers_at_wok_point():
    found = menu.search(cuisine="asian", restaurant="Wok Point", courses=menu.MAIN)
    names = {d.name for d in found}
    assert {"Сомян", "Жареный рис с курицей"} <= names
    assert not {"Пицца «Маргарита»", "Чизбургер", "Кебаб из курицы"} & names


def test_cuisine_maps_to_restaurants():
    assert menu.restaurants_for("kazakh") == ["Sarqyt"]
    assert menu.restaurants_for("asian")[0] == "Wok Point"
    assert {d.restaurant for d in menu.search(cuisine="uzbek")} <= {"AFSONA", "Afsona Family"}


def test_max_price():
    assert all(d.price <= 1000 for d in menu.search(max_price=1000))


def test_no_spicy_removes_kimchi_and_tokpokki():
    names = {d.name for d in menu.search(restaurant="Wok Point", no_spicy=True)}
    assert "Кимчи бейс" not in names and "Токпокки WP" not in names
    assert "Голливуд" not in names   # острота исправлена в тегах: спайс соус


def test_no_spicy_puts_pikant_last():
    found = menu.search(restaurant="Wok Point", courses={"основное"}, no_spicy=True)
    warned = [i for i, d in enumerate(found) if d.spice_warning]
    plain = [i for i, d in enumerate(found) if not d.spice_warning and not d.ask_operator]
    assert warned and max(plain) < min(warned)   # «Хани бата чикен» (пикантное) после обычных


def test_protein():
    assert all("курица" in d.proteins for d in menu.search(protein="курица"))


def test_nut_allergy_excludes_mentions_and_likely_hidden():
    found = ids(menu.search(allergens=["орехи"]))
    assert not any("орехи" in d.mentions for d in menu.all_dishes() if d.id in found)
    hidden = [d for d in menu.all_dishes() if "орехи" in d.likely_hidden]
    assert hidden, "в базе есть блюда с орехами в соусе (песто, мухаммара)"
    assert not ids(hidden) & found


def test_fish_allergy_excludes_tom_yam_chicken_with_salmon():
    assert "MK057" not in ids(menu.search(allergens=["рыба"]))   # «Том-ям чикен» с лососем


def test_without_onion():
    assert not any("лук" in d.mentions for d in menu.search(avoid=["лук"]))


def test_vegetarian_excludes_meat_fish_and_lentil_soup_on_chicken_broth():
    found = menu.search(vegetarian=True)
    assert all(not d.proteins for d in found)
    assert "MK438" not in ids(found)   # чечевичный суп на курином бульоне


def test_ask_operator_goes_last():
    found = menu.search(restaurant="Taksim Fast Food", courses={"основное"})
    flags = [d.ask_operator for d in found]
    assert flags == sorted(flags) and flags[-1]   # «Донер из курицы» с чужим описанием в конце


def test_real_main_skips_small_onigiri():
    found = ids(menu.search(restaurant="Wok Point", courses=menu.MAIN, real_main=True))
    assert "MK084" not in found and "MK063" in found


def test_name_words():
    pizzas = menu.search(name_words=["пицц"])
    assert pizzas and all("пицц" in d.name.lower() for d in pizzas)
    assert not menu.search(restaurant="Sarqyt", name_words=["пицц"])
