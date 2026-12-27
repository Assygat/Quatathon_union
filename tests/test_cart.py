"""Корзина: цены из базы, итог без доставки, доставка по каждому ресторану."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.cart import Cart, UnknownItem  # noqa: E402
from app.delivery import CITY, SUBURB  # noqa: E402
from app.hours import DELIVERY, PICKUP  # noqa: E402

SOMYAN, RICE, FRIES = "MK068", "MK063", "MK100"   # Wok Point: 3 190, 2 790, 1 190
RAF = "MK754"                                      # Traveler's Coffee: Раф классический 1 750
COMBO3 = "MK763"                                   # Traveler's Coffee: Комбо №3, 6 990
SHURPA, MOJITO = "MK280", "MK373"                  # AFSONA: 3 990, 2 750


def test_case_dialog_sums():
    cart = Cart()
    cart.add(SOMYAN)
    cart.add(RICE)
    assert cart.total == 5980
    q = cart.summary(DELIVERY, CITY).groups[0].delivery
    assert not q.free and q.missing == 1020     # до бесплатной не хватает 1 020 ₸
    cart.add(FRIES)
    assert cart.total == 7170
    assert cart.summary(DELIVERY, CITY).groups[0].delivery.free


def test_names_and_prices_from_database():
    item = Cart().add(SOMYAN)
    assert (item.restaurant, item.name, item.price) == ("Wok Point", "Сомян", 3190)


def test_exactly_7000_real_dishes_free():
    cart = Cart()
    cart.add(RAF, 4)
    assert cart.total == 7000 and cart.summary(DELIVERY, CITY).groups[0].delivery.free


def test_6990_real_dishes_not_free():
    cart = Cart()
    cart.add(COMBO3)
    g = cart.summary(DELIVERY, CITY).groups[0]
    assert cart.total == 6990 and not g.delivery.free and g.delivery.missing == 10


def test_14990_suburb_not_free_but_city_free():
    cart = Cart()
    cart.add(SHURPA)
    cart.add(MOJITO, 4)
    assert cart.total == 14990
    assert cart.summary(DELIVERY, SUBURB).groups[0].delivery.missing == 10
    assert cart.summary(DELIVERY, CITY).groups[0].delivery.free


def test_delivery_counted_per_restaurant():
    cart = Cart()
    cart.add(SOMYAN)
    cart.add(RICE)       # Wok Point 5 980
    cart.add(RAF, 4)     # Traveler's Coffee 7 000
    s = cart.summary(DELIVERY, CITY)
    assert s.total == 12980                      # вместе больше 7 000...
    by = {g.restaurant: g for g in s.groups}
    assert not by["Wok Point"].delivery.free     # ...но Wok Point везёт свои 5 980 отдельно
    assert by["Wok Point"].delivery.missing == 1020
    assert by["Traveler's Coffee"].delivery.free
    assert s.delivery_unknown


def test_total_never_includes_delivery_fee():
    cart = Cart()
    cart.add(SOMYAN)
    assert cart.summary(DELIVERY, CITY).total == 3190


def test_pickup_has_no_delivery():
    cart = Cart()
    cart.add(SOMYAN)
    s = cart.summary(PICKUP)
    assert s.groups[0].delivery is None and not s.delivery_unknown


def test_delivery_needs_zone():
    cart = Cart()
    cart.add(SOMYAN)
    with pytest.raises(ValueError):
        cart.summary(DELIVERY)


def test_quantities():
    cart = Cart()
    cart.add(SOMYAN)
    cart.add(SOMYAN, 2)
    assert cart.items[SOMYAN].qty == 3 and cart.total == 9570
    cart.set_qty(SOMYAN, 1)
    assert cart.total == 3190
    cart.set_qty(SOMYAN, 0)
    assert cart.is_empty()


def test_unknown_item_rejected():
    with pytest.raises(UnknownItem):
        Cart().add("MK999")


@pytest.mark.parametrize("qty", [0, -1, 1.5])
def test_bad_quantity_rejected(qty):
    with pytest.raises(ValueError):
        Cart().add(SOMYAN, qty)
