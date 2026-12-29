"""Рабочая база бота data/runtime.db (не в git).

Здесь: обработанные сообщения (отсев повторов), счётчик исходящих, состояние
диалогов, заказы для оператора, передачи оператору и неудачные запросы.
Номер телефона не хранится: только его хеш с солью.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime


from app.config import ROOT, settings
from app.hours import now

DB = ROOT / "data" / "runtime.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (message_id TEXT PRIMARY KEY, channel TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS outgoing (day TEXT PRIMARY KEY, count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS dialogs (user_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, created_at TEXT, total INTEGER, payload TEXT
);
CREATE TABLE IF NOT EXISTS receipts (token TEXT PRIMARY KEY, order_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, user_id TEXT, model TEXT,
    prompt_tokens INTEGER, output_tokens INTEGER, outcome TEXT
);
CREATE TABLE IF NOT EXISTS profiles (user_id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS handoffs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, at TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS not_found (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, query TEXT, reason TEXT);
"""


def _stamp() -> str:
    return now().isoformat(timespec="seconds")


# Таблицы каждого модуля создаём один раз на файл базы, а не при каждом подключении: схема стоит
# около миллисекунды, панель открывает десятки подключений за один опрос, на слабом сервере это секунды.
# Файл узнаём по пути и времени создания: удалили и создали заново — таблицы создаются снова.
_READY: dict[tuple, set[str]] = {}


def once(con: sqlite3.Connection, name: str, setup) -> None:
    """setup(con) — создание таблиц модуля name; выполняется один раз для этого файла базы."""
    st = os.stat(DB)
    done = _READY.setdefault((str(DB), st.st_ctime_ns, st.st_ino), set())
    if name not in done:
        setup(con)
        done.add(name)


@contextmanager
def _connect():
    """Соединение с рабочей базой: сохраняет изменения и всегда закрывается."""
    if not os.path.exists(DB):
        DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=10)
    try:
        once(con, "storage", lambda c: c.executescript(SCHEMA))
        with con:
            yield con
    finally:
        con.close()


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


# --- состояние диалога ----------------------------------------------------

def load_state(user_id: str) -> dict | None:
    with _connect() as con:
        row = con.execute("SELECT state FROM dialogs WHERE user_id = ?", (user_id,)).fetchone()
    return json.loads(row[0]) if row else None


def save_state(user_id: str, state: dict) -> None:
    with _connect() as con:
        con.execute(
            "INSERT INTO dialogs VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET state = excluded.state, "
            "updated_at = excluded.updated_at",
            (user_id, json.dumps(state, ensure_ascii=False), _stamp()),
        )


def delete_state(user_id: str) -> None:
    """«Начать заново»: диалог гостя стирается целиком."""
    with _connect() as con:
        con.execute("DELETE FROM dialogs WHERE user_id = ?", (user_id,))


# --- профиль гостя (только с согласия) -------------------------------------

def load_profile(user_id: str) -> dict | None:
    with _connect() as con:
        row = con.execute("SELECT data FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    return json.loads(row[0]) if row else None


def save_profile(user_id: str, data: dict) -> None:
    with _connect() as con:
        con.execute("INSERT INTO profiles VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET data = excluded.data, "
                    "updated_at = excluded.updated_at", (user_id, json.dumps(data, ensure_ascii=False), _stamp()))


def has_orders(user_id: str) -> bool:
    with _connect() as con:
        return con.execute("SELECT 1 FROM orders WHERE user_id = ? LIMIT 1", (user_id,)).fetchone() is not None


def forget_user(user_id: str) -> dict[str, int]:
    """«Забудь меня»: удалить всё о госте — профиль, диалог, заказы, чеки, обращения, учёт ИИ."""
    removed = {}
    with _connect() as con:
        con.execute("DELETE FROM receipts WHERE order_id IN (SELECT id FROM orders WHERE user_id = ?)", (user_id,))
        for table in ("profiles", "dialogs", "orders", "handoffs", "llm_calls"):
            removed[table] = con.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,)).rowcount
        removed["processed"] = con.execute("DELETE FROM processed WHERE message_id LIKE ?",
                                           (f"web:{user_id}:%",)).rowcount
    return removed


# --- заказы и оператор -----------------------------------------------------

def save_order(user_id: str, total: int, payload: dict) -> int:
    """Сохранить подтверждённый заказ для оператора. Возвращает номер заказа."""
    with _connect() as con:
        cur = con.execute("INSERT INTO orders (user_id, created_at, total, payload) VALUES (?, ?, ?, ?)",
                          (user_id, _stamp(), total, json.dumps(payload, ensure_ascii=False)))
        return cur.lastrowid


def user_orders(user_id: str, limit: int = 20) -> list[tuple[int, dict]]:
    """Заказы этого гостя, новые первыми: прошлый адрес и «повтори прошлый заказ». «Забудь меня» их удаляет."""
    with _connect() as con:
        rows = con.execute("SELECT id, payload FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                           (user_id, limit)).fetchall()
    return [(oid, json.loads(payload)) for oid, payload in rows]


def get_order(order_id: int) -> dict | None:
    with _connect() as con:
        row = con.execute("SELECT total, payload FROM orders WHERE id = ?", (order_id,)).fetchone()
    return {"total": row[0], **json.loads(row[1])} if row else None


def orders_for_panel(order_ids: list[int]) -> dict[int, tuple[dict, str | None]]:
    """Заказы и ссылки на чек для списка панели одним подключением, а не двумя на каждый заказ."""
    if not order_ids:
        return {}
    marks = ",".join("?" * len(order_ids))
    with _connect() as con:
        found = {oid: {"total": total, **json.loads(payload)} for oid, total, payload in con.execute(
            f"SELECT id, total, payload FROM orders WHERE id IN ({marks})", order_ids)}
        tokens = dict(con.execute(f"SELECT order_id, token FROM receipts WHERE order_id IN ({marks})", order_ids))
    return {oid: (order, tokens.get(oid)) for oid, order in found.items()}


def save_receipt(token: str, order_id: int) -> None:
    with _connect() as con:
        con.execute("INSERT INTO receipts VALUES (?, ?)", (token, order_id))


def receipt_order_id(token: str) -> int | None:
    with _connect() as con:
        row = con.execute("SELECT order_id FROM receipts WHERE token = ?", (token,)).fetchone()
    return row[0] if row else None


def receipt_token(order_id: int) -> str | None:
    with _connect() as con:
        row = con.execute("SELECT token FROM receipts WHERE order_id = ?", (order_id,)).fetchone()
    return row[0] if row else None


def save_handoff(user_id: str, reason: str) -> int:
    with _connect() as con:
        return con.execute("INSERT INTO handoffs (user_id, at, reason) VALUES (?, ?, ?)",
                           (user_id, _stamp(), reason)).lastrowid


def log_llm(user_id: str, model: str, prompt_tokens: int, output_tokens: int, outcome: str) -> None:
    """Каждый запрос к ИИ: по этим строкам считаем расход токенов на заказ для PDF."""
    with _connect() as con:
        con.execute("INSERT INTO llm_calls (at, user_id, model, prompt_tokens, output_tokens, outcome) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (_stamp(), user_id, model, prompt_tokens, output_tokens, outcome))


def llm_stats() -> dict:
    with _connect() as con:
        row = con.execute("SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(output_tokens), 0) "
                          "FROM llm_calls").fetchone()
    return {"calls": row[0], "prompt_tokens": row[1], "output_tokens": row[2]}


def not_found_top(limit: int = 10) -> list[tuple[str, int]]:
    """Что искали и не нашли: для панели. Ответы, остановленные guard, сюда не входят."""
    with _connect() as con:
        return con.execute("SELECT LOWER(query) q, COUNT(*) n FROM not_found WHERE reason NOT LIKE 'guard:%' "
                           "GROUP BY q ORDER BY n DESC, MAX(id) DESC LIMIT ?", (limit,)).fetchall()


def handoffs_recent(limit: int = 20) -> list[tuple[int, str, str]]:
    """«Позовите человека» и другие передачи оператору: для панели."""
    with _connect() as con:
        return con.execute("SELECT id, at, reason FROM handoffs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def log_not_found(query: str, reason: str) -> None:
    """Неудачный запрос («пицца с ананасами»): материал для отчёта ресторану."""
    with _connect() as con:
        con.execute("INSERT INTO not_found (at, query, reason) VALUES (?, ?, ?)", (_stamp(), query[:300], reason))
