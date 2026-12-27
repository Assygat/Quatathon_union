"""Часы работы, окно доставки и ближайшее реальное время получения заказа.

Правила (CLAUDE.md, раздел 3, данные из базы):
- время Актобе, UTC+5;
- закрытие в 01:00 или 02:00 относится к предыдущему дню: смена 09:00-02:00
  начинается сегодня и заканчивается завтра в 02:00;
- доставка только 10:00-24:00, даже если ресторан открыт дольше;
- самовывоз в часы работы ресторана;
- от подтверждения до получения минимум 60 минут, и все эти 60 минут
  кухня должна работать (заказ готовят в часы работы).

Все расчёты идут в минутах и интервалах «с - по», поэтому полночь не ломает логику.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import ceil

from app import db

TZ = timezone(timedelta(hours=5), "Актобе")
STEP_MIN = 5  # предлагаемое время округляем вверх до 5 минут
DELIVERY, PICKUP = "delivery", "pickup"


def now() -> datetime:
    return datetime.now(TZ)


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)  # "24:00" → 1440


@dataclass(frozen=True)
class Branch:
    restaurant: str
    address: str
    opens: int   # минуты от начала дня
    closes: int  # минуты от начала дня открытия; больше 1440, если закрывается после полуночи

    @classmethod
    def from_row(cls, row: dict) -> "Branch":
        opens, closes = _minutes(row["opens"]), _minutes(row["closes"])
        if closes <= opens:  # 01:00 после 09:00 значит «завтра в 01:00»
            closes += 1440
        return cls(row["restaurant"], row["address"], opens, closes)

    def hours_text(self) -> str:
        fmt = lambda m: f"{m // 60 % 24:02d}:{m % 60:02d}" if m != 1440 else "24:00"
        return f"{fmt(self.opens)}-{fmt(self.closes)}"


@dataclass(frozen=True)
class Slot:
    time: datetime
    branch: Branch


@dataclass(frozen=True)
class TimeCheck:
    ok: bool
    reason: str          # "ok", "too_soon", "closed", "no_delivery"
    slot: Slot | None    # подходящее время: запрошенное (если ok) или ближайшее реальное


def all_branches() -> list[Branch]:
    return [Branch.from_row(r) for r in db.branches()]


def branches_of(restaurant: str) -> list[Branch]:
    found = [b for b in all_branches() if b.restaurant == restaurant]
    if not found:
        raise ValueError(f"Нет ресторана «{restaurant}» в базе")
    return found


def _local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Нужно время с часовым поясом")
    return dt.astimezone(TZ)


def _day_start(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _sessions(branch: Branch, around: datetime, days: range = range(-1, 3)) -> list[tuple[datetime, datetime]]:
    """Смены работы филиала вокруг даты: [открытие, закрытие)."""
    base = _day_start(around)
    return [(base + timedelta(days=d, minutes=branch.opens), base + timedelta(days=d, minutes=branch.closes))
            for d in days]


def _delivery_windows(around: datetime, days: range = range(-1, 3)) -> list[tuple[datetime, datetime]]:
    rules = db.delivery_rules()
    o, c = _minutes(rules["opens"]), _minutes(rules["closes"])
    base = _day_start(around)
    return [(base + timedelta(days=d, minutes=o), base + timedelta(days=d, minutes=c)) for d in days]


def is_open(branch: Branch, at: datetime) -> bool:
    at = _local(at)
    return any(start <= at < end for start, end in _sessions(branch, at))


def open_now(at: datetime) -> dict[str, list[Branch]]:
    """Какие рестораны открыты в момент at (ресторан → открытые филиалы)."""
    result: dict[str, list[Branch]] = {}
    for b in all_branches():
        if is_open(b, at):
            result.setdefault(b.restaurant, []).append(b)
    return result


def delivery_open(at: datetime) -> bool:
    at = _local(at)
    return any(start <= at <= end for start, end in _delivery_windows(at))


def _arrival_windows(branch: Branch, method: str, around: datetime) -> list[tuple[datetime, datetime]]:
    """Когда заказ может быть у гостя: [самое раннее, самое позднее], оба края включительно."""
    cook = timedelta(minutes=db.delivery_rules()["min_minutes"])
    windows = [(start + cook, end) for start, end in _sessions(branch, around)]
    if method == DELIVERY:
        windows = [(max(a, d0), min(b, d1)) for a, b in windows for d0, d1 in _delivery_windows(around)]
    elif method != PICKUP:
        raise ValueError(f"Неизвестный способ получения: {method}")
    return sorted((a, b) for a, b in windows if a <= b)


def _ceil_step(dt: datetime) -> datetime:
    dt = dt.replace(second=0, microsecond=0) + (timedelta(minutes=1) if dt.second or dt.microsecond else timedelta())
    return dt + timedelta(minutes=(ceil(dt.minute / STEP_MIN) * STEP_MIN - dt.minute))


def earliest_slot(restaurant: str, method: str, at: datetime, not_before: datetime | None = None) -> Slot | None:
    """Ближайшее реальное время получения: не раньше чем через 60 минут от at
    и не раньше not_before. Для ресторана с несколькими филиалами берётся
    филиал, который успеет раньше."""
    at = _local(at)
    t0 = at + timedelta(minutes=db.delivery_rules()["min_minutes"])
    if not_before is not None:
        t0 = max(t0, _local(not_before))
    t0 = _ceil_step(t0)
    best: Slot | None = None
    for b in branches_of(restaurant):
        for lo, hi in _arrival_windows(b, method, t0):
            t = max(lo, t0)
            if t <= hi:
                if best is None or t < best.time:
                    best = Slot(t, b)
                break
    return best


def check_time(restaurant: str, method: str, requested: datetime, at: datetime) -> TimeCheck:
    """Можно ли получить заказ к requested, если подтверждаем в at.
    Если нельзя, предлагает ближайшее реальное время."""
    at, requested = _local(at), _local(requested)
    min_wait = timedelta(minutes=db.delivery_rules()["min_minutes"])
    if requested < at + min_wait:
        return TimeCheck(False, "too_soon", earliest_slot(restaurant, method, at))
    for b in branches_of(restaurant):
        if any(lo <= requested <= hi for lo, hi in _arrival_windows(b, method, requested)):
            return TimeCheck(True, "ok", Slot(requested, b))
    reason = "closed"
    if method == DELIVERY and any(lo <= requested <= hi for b in branches_of(restaurant)
                                  for lo, hi in _arrival_windows(b, PICKUP, requested)):
        reason = "no_delivery"  # ресторан работает, но доставка в это время не ездит
    return TimeCheck(False, reason, earliest_slot(restaurant, method, at, not_before=requested))
