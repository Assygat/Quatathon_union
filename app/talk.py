"""Разговор менеджера с гостем из панели (CLAUDE.md 7.10).

- Переписку храним только с момента, когда заказ передан оператору, и только 24 часа:
  старые записи удаляются при каждом обращении к модулю. Номер телефона сюда не пишем,
  гость везде — хеш (как во всей базе). Последние 4 цифры номера панель берёт из памяти
  WhatsApp-канала, пока сервер не перезапускался (channels/meta.py), в базе их нет.
- Менеджер написал первым — разговор у него: бот молчит, сообщения гостя только
  записываются, пока менеджер не нажмёт «Вернуть боту» (или не пройдёт 24 часа).
- Отправка сообщений гостю — через уведомления заказа (orders._send): WhatsApp сразу,
  пока открыто окно 24 часа, веб-чат забирает их сам.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import timedelta

from app import hours, storage


log = logging.getLogger("quatathon.talk")

KEEP = timedelta(hours=24)
MAX_TEXT = 2000
WHO = ("g", "b", "o")          # гость, бот, менеджер (оператор)

SCHEMA = """
CREATE TABLE IF NOT EXISTS talk_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, order_id INTEGER, at TEXT NOT NULL,
    who TEXT NOT NULL, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS talk_log_user ON talk_log (user_id, id);
CREATE TABLE IF NOT EXISTS talk_owner (
    user_id TEXT PRIMARY KEY, order_id INTEGER, since TEXT NOT NULL
);
"""


def _stamp(dt=None) -> str:
    return (dt or hours.now()).isoformat(timespec="seconds")


@contextmanager
def _db():
    with storage._connect() as con:
        storage.once(con, "talk", lambda c: c.executescript(SCHEMA))
        cutoff = _stamp(hours.now() - KEEP)
        con.execute("DELETE FROM talk_log WHERE at < ?", (cutoff,))       # старше 24 часов не храним
        con.execute("DELETE FROM talk_owner WHERE since < ?", (cutoff,))
        yield con


def active_order(user_id: str) -> int | None:
    """Последний заказ гостя, переданный оператору за 24 часа: с него и пишется переписка."""
    with _db() as con:
        try:
            row = con.execute("SELECT order_id FROM order_flow WHERE user_id = ? AND created_at >= ? "
                              "ORDER BY order_id DESC LIMIT 1", (user_id, _stamp(hours.now() - KEEP))).fetchone()
        except Exception:          # таблицы заказов ещё нет: заказов не было
            return None
    return row[0] if row else None


def add(user_id: str, who: str, text: str, order_id: int | None = None) -> None:
    """Записать реплику, если у гостя есть заказ у оператора (иначе ничего не храним)."""
    text = (text or "").strip()
    if not user_id or who not in WHO or not text:
        return
    order_id = order_id or active_order(user_id)
    if not order_id:
        return
    with _db() as con:
        con.execute("INSERT INTO talk_log (user_id, order_id, at, who, text) VALUES (?,?,?,?,?)",
                    (user_id, order_id, _stamp(), who, text[:MAX_TEXT]))


def history(user_id: str, since: str | None = None, limit: int = 200) -> list[dict]:
    """Переписка с гостем начиная с передачи заказа (since — время заказа)."""
    with _db() as con:
        rows = con.execute("SELECT who, text, at FROM talk_log WHERE user_id = ? AND at >= ? ORDER BY id DESC LIMIT ?",
                           (user_id, since or "", limit)).fetchall()
    return [{"who": w, "text": t, "at": a} for w, t, a in reversed(rows)]


def taken(user_id: str) -> bool:
    """Разговор у менеджера: бот молчит."""
    if not user_id:
        return False
    with _db() as con:
        return con.execute("SELECT 1 FROM talk_owner WHERE user_id = ?", (user_id,)).fetchone() is not None


def take(user_id: str, order_id: int) -> bool:
    """Менеджер написал: разговор переходит к нему. True — только что перешёл."""
    with _db() as con:
        cur = con.execute("INSERT OR IGNORE INTO talk_owner (user_id, order_id, since) VALUES (?,?,?)",
                          (user_id, order_id, _stamp()))
        fresh = cur.rowcount == 1
    if fresh:
        log.info("Разговор по заказу №%04d перешёл к менеджеру", order_id)
    return fresh


def release(user_id: str) -> bool:
    """«Вернуть боту». True — разговор был у менеджера."""
    with _db() as con:
        return con.execute("DELETE FROM talk_owner WHERE user_id = ?", (user_id,)).rowcount == 1


def forget(user_id: str) -> None:
    """«Забудь меня»: переписку удаляем сразу."""
    with _db() as con:
        con.execute("DELETE FROM talk_log WHERE user_id = ?", (user_id,))
        con.execute("DELETE FROM talk_owner WHERE user_id = ?", (user_id,))
