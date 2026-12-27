"""Часы работы, доставка 10:00-24:00, минимум 60 минут, закрытие после полуночи."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import hours  # noqa: E402
from app.hours import DELIVERY, PICKUP, TZ  # noqa: E402

BASE = datetime(2026, 12, 28, tzinfo=TZ)  # понедельник, 00:00


def at(h, m=0, day=0, s=0):
    return BASE + timedelta(days=day, hours=h, minutes=m, seconds=s)


def open_names(dt):
    return set(hours.open_now(dt))


# --- кто открыт ---------------------------------------------------------

def test_open_at_0030_after_midnight():
    # смены 07:00-01:00, 09:00-02:00, 11:00-01:00 вчерашнего дня ещё идут
    assert open_names(at(0, 30)) == {"NAN Cakes&Bakes", "AFSONA", "Afsona Family", "Sarqyt", "Traveler's Coffee"}


def test_nobody_open_at_0300():
    assert open_names(at(3)) == set()


def test_open_at_0930():
    assert open_names(at(9, 30)) == {"NAN Cakes&Bakes", "AFSONA", "Afsona Family", "Traveler's Coffee"}


@pytest.mark.parametrize("h, m, expected", [(0, 59, True), (1, 0, False)])
def test_close_at_0100(h, m, expected):
    # Sarqyt и NAN закрываются в 01:00
    names = open_names(at(h, m))
    assert ("Sarqyt" in names) is expected
    assert ("NAN Cakes&Bakes" in names) is expected


@pytest.mark.parametrize("h, m, expected", [(1, 59, True), (2, 0, False)])
def test_close_at_0200(h, m, expected):
    names = open_names(at(h, m))
    assert ("AFSONA" in names) is expected
    assert ("Afsona Family" in names) is expected


def test_closing_at_midnight():
    assert "Taksim Fast Food" in open_names(at(23, 59))
    assert "Taksim Fast Food" not in open_names(at(0, 0, day=1))


# --- два филиала Traveler's Coffee ----------------------------------------

def test_travelers_two_branches():
    branches = hours.branches_of("Traveler's Coffee")
    assert sorted(b.hours_text() for b in branches) == ["07:00-01:00", "08:00-02:00"]


def test_travelers_only_52a_open_at_0130():
    open_branches = hours.open_now(at(1, 30))["Traveler's Coffee"]
    assert [b.hours_text() for b in open_branches] == ["08:00-02:00"]
    assert "52а" in open_branches[0].address


def test_travelers_only_67_open_at_0730():
    open_branches = hours.open_now(at(7, 30))["Traveler's Coffee"]
    assert [b.hours_text() for b in open_branches] == ["07:00-01:00"]
    assert "67" in open_branches[0].address


def test_travelers_pickup_picks_faster_branch():
    slot = hours.earliest_slot("Traveler's Coffee", PICKUP, at(7))
    assert slot.time == at(8) and "67" in slot.branch.address        # 67 открылся в 07:00
    slot = hours.earliest_slot("Traveler's Coffee", PICKUP, at(0, 30))
    assert slot.time == at(1, 30) and "52а" in slot.branch.address    # 67 закрылся в 01:00


# --- доставка только 10:00-24:00 -----------------------------------------

@pytest.mark.parametrize("dt, expected", [
    (at(9, 59), False), (at(10), True), (at(23, 59), True), (at(0, 0, day=1), True), (at(0, 30, day=1), False),
])
def test_delivery_window(dt, expected):
    assert hours.delivery_open(dt) is expected


def test_no_delivery_at_night_even_if_open():
    # AFSONA работает до 02:00, но доставка уже не ездит
    check = hours.check_time("AFSONA", DELIVERY, requested=at(1, 30), at=at(0, 15))
    assert not check.ok and check.reason == "no_delivery"
    assert check.slot.time == at(10)  # сегодня в 10:00, кухня открыта с 09:00


def test_pickup_at_night_is_fine():
    assert hours.check_time("AFSONA", PICKUP, requested=at(1, 30), at=at(0, 15)).ok


def test_delivery_from_restaurant_opening_late():
    # Sarqyt открывается в 11:00, значит заказ будет не раньше 12:00
    assert hours.earliest_slot("Sarqyt", DELIVERY, at(8)).time == at(12)


def test_night_order_is_preorder_for_next_day():
    assert hours.earliest_slot("Taksim Fast Food", DELIVERY, at(23, 30)).time == at(11, day=1)
    assert hours.earliest_slot("Taksim Fast Food", DELIVERY, at(3)).time == at(11)


def test_last_delivery_before_midnight():
    assert hours.earliest_slot("Taksim Fast Food", DELIVERY, at(22, 55)).time == at(23, 55)


# --- минимум 60 минут ----------------------------------------------------

def test_case_1850_for_1900():
    check = hours.check_time("Wok Point", DELIVERY, requested=at(19), at=at(18, 50))
    assert not check.ok and check.reason == "too_soon"
    assert check.slot.time == at(19, 50)


def test_bring_in_10_minutes():
    check = hours.check_time("Wok Point", DELIVERY, requested=at(12, 10), at=at(12))
    assert not check.ok and check.slot.time == at(13)


def test_exactly_60_minutes_is_ok():
    check = hours.check_time("Wok Point", DELIVERY, requested=at(13), at=at(12))
    assert check.ok and check.slot.time == at(13)


def test_59_minutes_is_too_soon():
    assert hours.check_time("Wok Point", DELIVERY, requested=at(12, 59), at=at(12)).reason == "too_soon"


def test_suggested_time_rounded_up_to_5_minutes():
    assert hours.earliest_slot("Wok Point", DELIVERY, at(18, 52, s=30)).time == at(19, 55)


def test_requested_when_closed_suggests_next_real_time():
    check = hours.check_time("Sarqyt", PICKUP, requested=at(9), at=at(7))
    assert not check.ok and check.reason == "closed" and check.slot.time == at(12)


# --- ошибки ввода --------------------------------------------------------

def test_unknown_restaurant():
    with pytest.raises(ValueError):
        hours.branches_of("Пиццерия Ромашка")


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        hours.is_open(hours.branches_of("Sarqyt")[0], datetime(2026, 12, 28, 12))
