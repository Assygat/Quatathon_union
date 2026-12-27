"""Рабочая база бота data/runtime.db (не в git): повторы сообщений и счётчик исходящих.

Номер телефона здесь не хранится: только его хеш с солью.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

from app.config import ROOT, settings
from app.hours import now

DB = ROOT / "data" / "runtime.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (message_id TEXT PRIMARY KEY, channel TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS outgoing (day TEXT PRIMARY KEY, count INTEGER NOT NULL);
"""


def _connect(db: Path | None = None) -> sqlite3.Connection:
    path = db or DB
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.executescript(SCHEMA)
    return con


def hash_user(phone: str) -> str:
    """Хеш номера гостя. По нему узнаём гостя, сам номер в базу не пишем."""
    return hashlib.sha256((settings().phone_hash_salt + phone).encode()).hexdigest()[:16]


def first_time(message_id: str, channel: str) -> bool:
    """True, если сообщение пришло впервые. Повтор того же id (WhatsApp и Twilio
    иногда шлют событие дважды) вернёт False. Проверка и запись одной командой,
    поэтому два одновременных повтора не пройдут оба."""
    with _connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO processed VALUES (?, ?, ?)",
                          (message_id, channel, now().isoformat(timespec="seconds")))
        return cur.rowcount == 1


def count_outgoing(at: datetime | None = None) -> int:
    """Прибавить одно исходящее сообщение к счётчику за сутки (по времени Актобе)."""
    day = (at or now()).date().isoformat()
    with _connect() as con:
        con.execute("INSERT INTO outgoing VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET count = count + 1", (day,))
        return con.execute("SELECT count FROM outgoing WHERE day = ?", (day,)).fetchone()[0]
