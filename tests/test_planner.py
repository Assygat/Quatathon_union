"""Подбор набора: бюджет, люди, общие блюда, большие компании, нехватка денег."""

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db, menu, planner  # noqa: E402

RESTAURANTS = list(db.restaurant_names())


def test_case_asian_for_two_within_7000():
    p = planner.plan("Wok Point", 2, 7000, cuisine="asian")
    assert p.restaurant == "Wok Point" and p.total <= 7000 and not p.over_budget
    mains = [d for d, q in p.lines for _ in range(q) if d.course == "основное"]
    assert len(mains) == 2


def test_without_spicy_no_kimchi_no_tokpokki():
    p = planner.plan("Wok Point", 2, 7000, cuisine="asian", no_spicy=True)
    names = {d.name for d in p.dishes()}
    assert not {"Кимчи бейс", "Токпокки WP"} & names
    assert not any(d.spicy for d in p.dishes())


def test_drinks_and_sauces_are_not_food():
    for r in RESTAURANTS:
        p = planner.plan(r, 3, 20000)
        if p:
            assert not any(d.course in menu.NOT_FOOD for d in p.dishes())


def test_shared_after_mains():
    p = planner.plan("Taksim Fast Food", 2, 9000)
    courses = [d.course for d in p.dishes()]
    assert courses.count("основное") >= 1 and ("салат" in courses or "гарнир" not in courses)
    assert p.total <= 9000


def test_no_repeats_when_enough_variety():
    p = planner.plan("AFSONA", 4, 16000)
    assert all(q == 1 for d, q in p.lines)


def test_feed_three_for_500_returns_cheapest_real_option():
    p = planner.plan("Taksim Fast Food", 3, 500)
    assert p.over_budget
    assert [(d.name, q) for d, q in p.lines] == [("Сэндвич-донер курица", 3)]
    assert p.total == 4770


def test_best_plans_cheapest_first_when_all_over_budget():
    plans = planner.best_plans(RESTAURANTS, 3, 500)
    assert all(p.over_budget for p in plans)
    assert plans[0].total == min(p.total for p in plans) <= 4770


def test_big_company_uses_serves():
    p = planner.plan("AFSONA", 12, 60000)
    assert not p.over_budget and p.total <= 60000
    assert any(d.serves for d in p.dishes())   # блюдо на компанию вместо 12 порций по отдельности


def test_office_lunch_12_people_40000():
    plans = planner.best_plans(RESTAURANTS, 12, 40000)
    p = plans[0]
    assert not p.over_budget and p.total <= 40000
    portions = sum(q * (d.serves or 1) for d, q in p.lines if d.course in menu.MAIN | menu.GROUP)
    assert portions >= 12


def test_nut_allergy_respected():
    p = planner.plan("AFSONA", 2, 10000, allergens=["орехи"])
    assert not any(menu.blocked_by(d, ["орехи"]) for d in p.dishes())


def test_vegetarian():
    p = planner.plan("Taksim Fast Food", 2, 8000, vegetarian=True)
    assert p and all(not d.proteins for d in p.dishes())


def test_no_mains_returns_none():
    assert planner.plan("Friday", 2, 10000, vegetarian=True) is None


@pytest.mark.parametrize("seed", range(200))
def test_random_requests(seed):
    """200 случайных запросов: блюда есть в базе, ресторан один, сумма верна
    и не выше бюджета, если набор не помечен как превышающий."""
    rnd = random.Random(seed)
    restaurant = rnd.choice(RESTAURANTS)
    people = rnd.randint(1, 15)
    budget = rnd.choice([rnd.randint(300, 3000), rnd.randint(3000, 20000), rnd.randint(20000, 90000)])
    kwargs = dict(no_spicy=rnd.random() < 0.4, allergens=rnd.choice([[], [], ["орехи"], ["молочное"], ["рыба"]]))
    p = planner.plan(restaurant, people, budget, **kwargs)
    if p is None:
        return
    total = 0
    for dish, qty in p.lines:
        row = db.get_item(dish.id)
        assert row is not None, dish.id
        assert (row["name"], row["price_kzt"], row["restaurant"]) == (dish.name, dish.price, restaurant)
        assert qty >= 1
        total += row["price_kzt"] * qty
        if kwargs["no_spicy"]:
            assert not dish.spicy
        assert not menu.blocked_by(dish, kwargs["allergens"])
    assert total == p.total
    if p.over_budget:
        cheapest = min(d.price for d in planner._mains(restaurant, dict(cuisine=None, **kwargs, avoid=(), vegetarian=False), False))
        assert cheapest * people > budget      # превышение только когда иначе никак
    else:
        assert total <= budget
        portions = sum(q * (d.serves or 1) for d, q in p.lines if d.course in menu.MAIN | menu.GROUP | {"суп"})  # сорпа, рамен — еда
        assert portions >= people              # основное каждому


def test_kazakh_for_six_within_budget_uses_soups_as_meals():
    p = planner.plan("Sarqyt", 6, 30000, cuisine="kazakh")
    assert not p.over_budget and p.total <= 30000
    assert all(d.category != "Турецкая кухня" for d in p.dishes())   # просили казахскую
    assert any(d.course == "основное" for d in p.dishes())             # суп только когда основное не влезает


def test_soup_is_fallback_not_first_choice():
    p = planner.plan("Wok Point", 2, 7000, cuisine="asian")
    assert all(d.course != "суп" for d in p.dishes())


# --- 29.12, мелочи: острое не просили — сначала неострые основные, по одному на человека ----------

@pytest.mark.parametrize("restaurant", ["Wok Point", "Taksim Fast Food", "AFSONA", "Sarqyt"])
def test_not_asked_spicy_means_non_spicy_mains_first(restaurant):
    p = planner.plan(restaurant, 2, 7000)
    mains = [(d, q) for d, q in p.lines if d.course in menu.MAIN | {"суп"}]
    assert sum(q for _, q in mains) == 2                       # по одному основному на человека
    spicy_left = [d for d in planner._mains(restaurant, dict(cuisine=None, no_spicy=False, allergens=(), avoid=(),
                  vegetarian=False, diet=(), diet_strict=False), False) if not d.spicy and d.price <= 2800]
    if spicy_left:                                             # неострое по карману есть — острого в наборе нет
        assert not any(d.spicy for d, _ in mains)


def test_asked_spicy_still_puts_spicy_first():
    p = planner.plan("Wok Point", 2, 7000, spicy_first=True)
    assert any(d.spicy for d in p.dishes())
