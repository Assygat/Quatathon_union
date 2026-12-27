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


@pytest.mark.parametrize("text, zone", [
    # за городом в любом написании
    ("Нур-Сити, дом 5", SUBURB),
    ("Нурсити 12", SUBURB),
    ("Нұр-Сити", SUBURB),
    ("мкр нур сити 12", SUBURB),
    ("за городом", SUBURB),
    ("загород", SUBURB),
    ("в Заречном, ул. Тестовая 3", SUBURB),
    ("посёлок Заречный, 7", SUBURB),
    ("Келешек, 14", SUBURB),
    ("пригород, дача", SUBURB),
    ("қала сыртында", SUBURB),
    # прямо сказано «по городу»
    ("по городу", CITY),
    ("ул. Тестовая 1, по городу", CITY),
    # улица Заречная — это не посёлок Заречный
    ("ул. Заречная, 5", None),
    ("улица Заречная 5", None),
    # по адресу не понять: бот обязательно спросит
    ("ул. Тестовая, 1", None),
    ("пр. Абилкайыр-хана, 10", None),
])
def test_guess_zone_is_only_a_hint(text, zone):
    assert delivery.guess_zone(text) == zone


def test_unknown_zone():
    with pytest.raises(ValueError):
        delivery.quote(5000, "moon")
