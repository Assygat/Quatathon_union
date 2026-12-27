"""Пороги бесплатной доставки и зона."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import delivery  # noqa: E402
from app.delivery import CITY, SUBURB  # noqa: E402


@pytest.mark.parametrize("subtotal, zone, free, missing", [
    (6999, CITY, False, 1),
    (7000, CITY, True, 0),
    (14999, SUBURB, False, 1),
    (15000, SUBURB, True, 0),
    (7000, SUBURB, False, 8000),
    (0, CITY, False, 7000),
])
def test_thresholds(subtotal, zone, free, missing):
    q = delivery.quote(subtotal, zone)
    assert (q.free, q.missing) == (free, missing)
    assert delivery.is_free(subtotal, zone) is free


def test_fee_below_threshold_is_only_from_600():
    q = delivery.quote(5980, CITY)
    assert q.fee_from == 600
    assert q.text() == "доставка от 600 ₸, точную цену назовёт оператор"


def test_free_text():
    q = delivery.quote(7170, CITY)
    assert q.fee_from is None and q.text() == "доставка бесплатно"


def test_thresholds_come_from_database():
    assert delivery.free_threshold(CITY) == 7000
    assert delivery.free_threshold(SUBURB) == 15000


@pytest.mark.parametrize("address, zone", [
    ("Нур-Сити, дом 5", SUBURB),
    ("мкр нур сити 12", SUBURB),
    ("в Заречном, ул. Тестовая 3", SUBURB),
    ("Келешек, 14", SUBURB),
    ("пригород, дача", SUBURB),
    ("ул. Тестовая, 1", CITY),
    ("пр. Абилкайыр-хана, 10", CITY),
])
def test_zone_for_address(address, zone):
    assert delivery.zone_for_address(address) == zone


def test_unknown_zone():
    with pytest.raises(ValueError):
        delivery.quote(5000, "moon")
