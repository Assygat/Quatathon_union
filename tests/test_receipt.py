"""Чек: итог и доставка совпадают с корзиной, пороги берутся из delivery.py."""

import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import delivery  # noqa: E402
from app.cart import Cart  # noqa: E402
from app.delivery import CITY, SUBURB  # noqa: E402
from app.hours import DELIVERY, PICKUP  # noqa: E402
from receipt import receipt  # noqa: E402


def order_for(cart, method=DELIVERY, zone=CITY):
    return cart.to_receipt_order(number="0001", method=method, zone=zone, time="сегодня к 19:00",
                                 address="ул. Тестовая, 1 (вымышленный)", payment="Картой (имитация)", people=2)


def case_cart():
    cart = Cart()
    for item_id in ("MK068", "MK063", "MK100"):  # Сомян, Жареный рис с курицей, Картофель фри
        cart.add(item_id)
    return cart


def test_receipt_total_equals_cart_total():
    cart = case_cart()
    groups, total = receipt.totals(order_for(cart))
    assert total == cart.total == 7170
    assert [g["sum"] for g in groups] == [g.subtotal for g in cart.summary(DELIVERY, CITY).groups]


@pytest.mark.parametrize("item_id, qty, zone", [
    ("MK754", 4, CITY),      # 7 000: бесплатно
    ("MK763", 1, CITY),      # 6 990: не бесплатно
    ("MK754", 4, SUBURB),    # 7 000 за городом: не бесплатно
])
def test_receipt_free_delivery_matches_cart(item_id, qty, zone):
    cart = Cart()
    cart.add(item_id, qty)
    groups, _ = receipt.totals(order_for(cart, zone=zone))
    assert groups[0]["free"] == cart.summary(DELIVERY, zone).groups[0].delivery.free


def test_receipt_free_delivery_per_restaurant():
    cart = case_cart()
    cart.remove("MK100")       # Wok Point 5 980
    cart.add("MK754", 4)       # Traveler's Coffee 7 000
    groups, total = receipt.totals(order_for(cart))
    assert total == 12980
    assert [(g["name"], g["free"]) for g in groups] == [("Wok Point", False), ("Traveler's Coffee", True)]


def test_receipt_uses_thresholds_from_delivery(monkeypatch):
    # если порог в delivery.py изменится, чек сразу это увидит: второго места с порогами нет
    assert not hasattr(receipt, "FREE_FROM")
    monkeypatch.setattr(delivery, "free_threshold", lambda zone: 10_000)
    cart = case_cart()
    groups, _ = receipt.totals(order_for(cart))
    assert groups[0]["free"] is False


def test_pickup_never_free_delivery_line():
    groups, _ = receipt.totals(order_for(case_cart(), method=PICKUP, zone=None))
    assert groups[0]["free"] is False


def test_render_png(tmp_path):
    path = receipt.render(order_for(case_cart()), tmp_path / "r.png")
    with Image.open(path) as img:
        assert img.width == 1080 and img.height > 800
