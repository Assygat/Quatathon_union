"""Допродажа: одна позиция из того же ресторана, предупреждение о бюджете, отказ."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import menu, upsell  # noqa: E402
from app.delivery import CITY  # noqa: E402
from app.hours import DELIVERY, PICKUP  # noqa: E402

CASE_CART = [["MK068", 1], ["MK063", 1]]   # Сомян + Жареный рис с курицей = 5 980 ₸


def test_case_fries_close_free_delivery_gap_and_warn_budget():
    offer = upsell.suggest(CASE_CART, 7000, method=DELIVERY, zone=CITY)
    assert offer.dish.name == "Картофель фри" and offer.dish.restaurant == "Wok Point"
    assert offer.reason == "free_delivery"
    assert offer.new_total == 7170 and offer.over_budget and offer.over_by == 170


def test_within_budget_no_warning():
    offer = upsell.suggest(CASE_CART, 10000, method=DELIVERY, zone=CITY)
    assert offer.new_total == 7170 and not offer.over_budget


def test_after_decline_nothing():
    assert upsell.suggest(CASE_CART, 7000, method=DELIVERY, zone=CITY, declined=True) is None


def test_pickup_offers_drink_pairing_from_same_restaurant():
    offer = upsell.suggest(CASE_CART, 10000, method=PICKUP)
    assert offer.reason == "pairing" and offer.dish.course == "напиток" and offer.dish.restaurant == "Wok Point"


def test_doner_gets_ayran():
    offer = upsell.suggest([["MK013", 1]], 10000, method=PICKUP)   # Донер из говядины, Taksim
    assert offer.dish.name == "Айран" and offer.dish.restaurant == "Taksim Fast Food"


def test_plov_in_afsona_gets_drink_from_afsona_not_tea_elsewhere():
    plov = next(d for d in menu.search(restaurant="AFSONA", name_words=["плов"]))
    offer = upsell.suggest([[plov.id, 1]], 20000, method=PICKUP)
    assert offer.dish.restaurant == "AFSONA" and offer.dish.course == "напиток"


def test_never_offers_item_already_in_cart():
    offer = upsell.suggest(CASE_CART + [["MK100", 1]], 10000, method=DELIVERY, zone=CITY)
    assert offer.dish.id not in {"MK068", "MK063", "MK100"}


def test_respects_allergy():
    offer = upsell.suggest(CASE_CART, 10000, method=PICKUP, allergens=["молочное"])
    assert not menu.blocked_by(offer.dish, ["молочное"])
