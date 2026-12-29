"""Что происходит с заказом после подтверждения (CLAUDE.md 7.8).

    new ─► accepted ─► paid ─► cooking ─► delivering ─► completed
     │        │  └─(наличные)──►┘   └──► ready ──────►┘
     └────────┴──────┴─► rejected (с причиной, только до готовки)
     └─► cancelled: гость отменил сам, пока заказ новый (CLAUDE.md 7.9)

- Отмена после принятия (accepted, paid): гость только просит, в заказе ставится cancel_req.
  Менеджер решает: «Отклонить» (гостю «отменён по вашей просьбе») или «Оставить в силе».

- Заказ попадает сюда сразу после «да» гостя (engine.handle_reply), статус «new».
- Менеджер в панели (app/panel.py) двигает статус только на один шаг вперёд.
  Перепрыгнуть нельзя: смена статуса — один UPDATE с условием «текущий статус такой-то»,
  поэтому два менеджера или двойной клик не сделают двух переходов.
- «Оплачен» ставит только страница имитации оплаты /pay/<код>, и только один раз.
  Наличные: шаг оплаты пропускается (accepted → cooking).
- Цена доставки ниже порога: её вводит менеджер при принятии. Это единственная сумма
  не из меню; уведомление гостю с ней проходит guard с суммами из записи заказа.
- При каждой смене статуса гостю уходит уведомление в 1-2 строки. Канал, который умеет
  отправлять сам (WhatsApp, пока открыто окно 24 часа), регистрирует отправителя в SENDERS.
  Иначе уведомление ждёт: веб-чат забирает его сам (опрос), WhatsApp — со следующим ответом.
- После «Выполнен» бот просит оценку 1-5 и комментарий; они видны в панели.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from app import guard, storage, talk
from app.config import settings
from app.hours import DELIVERY, now
from app.templates import money, t

log = logging.getLogger("quatathon.orders")

NEW, ACCEPTED, PAID, COOKING, DELIVERING, READY, COMPLETED, REJECTED, CANCELLED = (
    "new", "accepted", "paid", "cooking", "delivering", "ready", "completed", "rejected", "cancelled")
STATUSES = (NEW, ACCEPTED, PAID, COOKING, DELIVERING, READY, COMPLETED, REJECTED, CANCELLED)
CLOSED = (REJECTED, CANCELLED)       # в выручку и популярные блюда не идут
LABELS = {NEW: "Новый", ACCEPTED: "Принят", PAID: "Оплачен", COOKING: "Готовится", DELIVERING: "В пути",
          READY: "Готов к выдаче", COMPLETED: "Выполнен", REJECTED: "Отклонён",
          CANCELLED: "Отменён"}
# кнопка панели: что делает следующий шаг
ACTIONS = {ACCEPTED: "Принять", COOKING: "Начать готовить", DELIVERING: "Передать курьеру",
           READY: "Готов к выдаче", COMPLETED: "Выполнен", REJECTED: "Отклонить"}
MAX_FEE = 20_000            # цена доставки, которую может ввести менеджер (защита от опечатки)
MAX_REASON = 200
PREORDER_AFTER = timedelta(hours=2)   # к времени позже, чем через 2 часа после заказа, — предзаказ

SCHEMA = """
CREATE TABLE IF NOT EXISTS order_flow (
    order_id INTEGER PRIMARY KEY, user_id TEXT, channel TEXT, restaurant TEXT, method TEXT, payment TEXT,
    ready_at TEXT, created_at TEXT, status TEXT NOT NULL, fee INTEGER, reason TEXT, pay_token TEXT UNIQUE,
    paid_at TEXT, updated_at TEXT, history TEXT, rating INTEGER, comment TEXT, rated_at TEXT, cancel_req TEXT
);
CREATE INDEX IF NOT EXISTS order_flow_rest ON order_flow (restaurant, status);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, order_id INTEGER, at TEXT, text TEXT,
    options TEXT, delivered INTEGER NOT NULL DEFAULT 0, image TEXT
);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications (user_id, delivered);
"""

# канал → отправить(user_id, текст, кнопки, image=путь к картинке) -> отправлено ли. Регистрирует сам канал.
SENDERS: dict[str, Callable[..., bool]] = {}


class OrderError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass
class Notice:
    id: int
    order_id: int
    text: str
    options: list[tuple[str, str]]
    image: str | None = None      # путь к картинке чека (/receipt/….png)


def _stamp() -> str:
    return now().isoformat(timespec="seconds")


@contextmanager
def _db():
    """Соединение с рабочей базой (data/runtime.db) и таблицами этого модуля."""
    with storage._connect() as con:
        storage.once(con, "orders", _schema)
        yield con


def _schema(con) -> None:
    con.executescript(SCHEMA)
    if "cancel_req" not in {r[1] for r in con.execute("PRAGMA table_info(order_flow)")}:
        con.execute("ALTER TABLE order_flow ADD COLUMN cancel_req TEXT")   # база до 28.12
    if "image" not in {r[1] for r in con.execute("PRAGMA table_info(notifications)")}:
        con.execute("ALTER TABLE notifications ADD COLUMN image TEXT")     # чек картинкой из панели


# --- переходы ----------------------------------------------------------------

def allowed(row: dict) -> list[str]:
    """Куда можно перейти из текущего статуса. «paid» здесь нет: его ставит только оплата."""
    s = row["status"]
    if s == NEW:
        return [ACCEPTED, REJECTED]
    if s == ACCEPTED:
        return ([COOKING] if row["payment"] != "card" else []) + [REJECTED]
    if s == PAID:
        return [COOKING, REJECTED]
    if s == COOKING:
        return [DELIVERING if row["method"] == DELIVERY else READY]
    if s in (DELIVERING, READY):
        return [COMPLETED]
    return []


def _row(con, order_id: int) -> dict | None:
    cur = con.execute("SELECT * FROM order_flow WHERE order_id = ?", (order_id,))
    r = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], r)) if r else None


def start(order_id: int, user_id: str, channel: str) -> None:
    """Подтверждённый заказ появляется в панели со статусом «Новый»."""
    order = storage.get_order(order_id)
    if not order:
        return
    with _db() as con:
        con.execute("INSERT OR IGNORE INTO order_flow (order_id, user_id, channel, restaurant, method, payment, "
                    "ready_at, created_at, status, fee, updated_at, history) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (order_id, user_id, channel, order.get("restaurant"), order.get("method"), order.get("payment"),
                     order.get("time"), _stamp(), NEW, None, _stamp(), json.dumps([[NEW, _stamp()]])))
    log.info("Заказ №%04d в панели: %s", order_id, order.get("restaurant"))


def _needs_fee(order: dict) -> bool:
    return order.get("method") == DELIVERY and not order.get("delivery_free")


def advance(order_id: int, to: str, *, fee: int | None = None, reason: str = "",
            restaurant: str | None = None) -> dict:
    """Шаг вперёд из панели. restaurant — ресторан, выбранный в панели: чужой заказ не тронуть."""
    if to not in STATUSES or to == PAID:
        raise OrderError("bad_status", "Такого шага нет.", 400)
    order = storage.get_order(order_id)
    with _db() as con:
        row = _row(con, order_id)
        if not row or not order or (restaurant and row["restaurant"] != restaurant):
            raise OrderError("not_found", "Заказ не найден.", 404)
        if to not in allowed(row):
            raise OrderError("wrong_step", f"Сейчас заказ «{LABELS[row['status']]}»: этот шаг недоступен.")
        sets, args = ["status = ?", "updated_at = ?"], [to, _stamp()]
        if to == ACCEPTED:
            if _needs_fee(order):
                if fee is None or not 0 < int(fee) <= MAX_FEE:
                    raise OrderError("fee_required", f"Укажите цену доставки: от 1 до {MAX_FEE:,} ₸.".replace(",", " "), 400)
                sets.append("fee = ?")
                args.append(int(fee))
            if row["payment"] == "card":
                sets.append("pay_token = ?")
                args.append(secrets.token_urlsafe(16))
        declined = bool(row.get("cancel_req")) and to != REJECTED
        if declined:          # менеджер пошёл дальше: просьбу гостя об отмене он отклонил
            sets.append("cancel_req = NULL")
        if to == REJECTED:
            reason = re.sub(r"\s+", " ", reason or "").strip()[:MAX_REASON]
            if not reason:
                raise OrderError("reason_required", "Напишите причину отказа: её увидит гость.", 400)
            sets.append("reason = ?")
            args.append(reason)
        history = json.loads(row["history"] or "[]") + [[to, _stamp()]]
        sets.append("history = ?")
        args.append(json.dumps(history))
        # условие на текущий статус: второй такой же запрос (двойной клик, второй менеджер) ничего не изменит
        cur = con.execute(f"UPDATE order_flow SET {', '.join(sets)} WHERE order_id = ? AND status = ?",
                          (*args, order_id, row["status"]))
        if cur.rowcount != 1:
            raise OrderError("wrong_step", "Статус уже изменили. Обновите страницу.")
        row = _row(con, order_id)
    if declined:
        _send(row, order, t(order.get("lang") or "ru", "st_cancel_declined", number=f"{order_id:04d}"), [])
    _notify(row, order)
    return row


def cancel(order_id: int, user_id: str) -> bool:
    """Гость отменяет сам: только свой заказ и только пока менеджер его не принял."""
    with _db() as con:
        row = _row(con, order_id)
        if not row or row["user_id"] != user_id:
            return False
        history = json.loads(row["history"] or "[]") + [[CANCELLED, _stamp()]]
        cur = con.execute("UPDATE order_flow SET status = ?, updated_at = ?, history = ? "
                          "WHERE order_id = ? AND status = ?", (CANCELLED, _stamp(), json.dumps(history), order_id, NEW))
        return cur.rowcount == 1


def request_cancel(order_id: int, user_id: str) -> bool:
    """Принятый заказ гость отменить не может, только попросить. True — просьба новая."""
    with _db() as con:
        cur = con.execute("UPDATE order_flow SET cancel_req = ?, updated_at = ? WHERE order_id = ? AND user_id = ? "
                          "AND status IN (?, ?) AND cancel_req IS NULL",
                          (_stamp(), _stamp(), order_id, user_id, ACCEPTED, PAID))
        return cur.rowcount == 1


def keep(order_id: int, restaurant: str | None = None) -> dict:
    """Менеджер оставляет заказ в силе: просьба об отмене снята, гостю одна строка."""
    order = storage.get_order(order_id)
    with _db() as con:
        row = _row(con, order_id)
        if not row or not order or (restaurant and row["restaurant"] != restaurant):
            raise OrderError("not_found", "Заказ не найден.", 404)
        cur = con.execute("UPDATE order_flow SET cancel_req = NULL, updated_at = ? WHERE order_id = ? "
                          "AND cancel_req IS NOT NULL", (_stamp(), order_id))
        if cur.rowcount != 1:
            raise OrderError("no_request", "Просьбы об отмене уже нет. Обновите страницу.")
        row = _row(con, order_id)
    _send(row, order, t(order.get("lang") or "ru", "st_cancel_declined", number=f"{order_id:04d}"), [])
    return row


def pay(token: str) -> dict:
    """Имитация оплаты: только принятый заказ с оплатой картой и только один раз."""
    with _db() as con:
        row = con.execute("SELECT order_id FROM order_flow WHERE pay_token = ?", (token,)).fetchone()
        if not row:
            raise OrderError("not_found", "Ссылка на оплату не найдена.", 404)
        row = _row(con, row[0])
        if row["status"] == REJECTED:
            raise OrderError("rejected", "Заказ отклонён, оплата не нужна.")
        if row["status"] != ACCEPTED:
            raise OrderError("already_paid", "Этот заказ уже оплачен.")
        history = json.loads(row["history"] or "[]") + [[PAID, _stamp()]]
        cur = con.execute("UPDATE order_flow SET status = ?, paid_at = ?, updated_at = ?, history = ? "
                          "WHERE order_id = ? AND status = ?",
                          (PAID, _stamp(), _stamp(), json.dumps(history), row["order_id"], ACCEPTED))
        if cur.rowcount != 1:
            raise OrderError("already_paid", "Этот заказ уже оплачен.")
        row = _row(con, row["order_id"])
    _notify(row, storage.get_order(row["order_id"]))
    return row


def by_token(token: str) -> dict | None:
    """Для страницы оплаты: заказ по коду ссылки."""
    with _db() as con:
        r = con.execute("SELECT order_id FROM order_flow WHERE pay_token = ?", (token,)).fetchone()
        row = _row(con, r[0]) if r else None
    return row


def get(order_id: int) -> dict | None:
    with _db() as con:
        return _row(con, order_id)


def to_pay(row: dict, order: dict) -> int:
    """К оплате: блюда из базы плюс доставка, которую указал менеджер."""
    return int(order["total"]) + int(row.get("fee") or 0)


def pay_link(row: dict) -> str:
    base = settings().public_base_url or ""
    return f"{base}/pay/{row['pay_token']}" if row.get("pay_token") else ""


# --- оценка ------------------------------------------------------------------

RATING = re.compile(r"^\s*(?:оценка|оценку|бага|баға|ставлю|қойамын)?\s*([1-5])\s*(?:из\s*5|/\s*5|зв[её]зд\w*|жұлдыз\w*)?"
                    r"(?:\s*[,.:;!—–-]\s*|\s+|$)(.*)$", re.S | re.I)


def awaiting_rating(order_id: int | None) -> bool:
    if not order_id:
        return False
    row = get(order_id)
    return bool(row and row["status"] == COMPLETED and row["rating"] is None)


def parse_rating(text: str) -> tuple[int, str] | None:
    m = RATING.match(text or "")
    if not m:
        return None
    comment = re.sub(r"\s+", " ", m.group(2) or "").strip()[:300]
    return int(m.group(1)), comment


def rate(order_id: int, stars: int, comment: str = "") -> bool:
    """Оценку ставят один раз и только выполненному заказу."""
    if not 1 <= stars <= 5:
        return False
    with _db() as con:
        cur = con.execute("UPDATE order_flow SET rating = ?, comment = ?, rated_at = ? "
                          "WHERE order_id = ? AND status = ? AND rating IS NULL",
                          (stars, comment[:300], _stamp(), order_id, COMPLETED))
        return cur.rowcount == 1


# --- уведомления гостю -------------------------------------------------------

def _texts(row: dict, order: dict) -> tuple[str, list[tuple[str, str]]]:
    lang = order.get("lang") or "ru"
    number = f"{row['order_id']:04d}"
    s = row["status"]
    if s == ACCEPTED:
        if order.get("method") != DELIVERY:
            fee_part = ""
        elif row.get("fee"):
            fee_part = t(lang, "st_fee", fee=money(row["fee"]))
        else:
            fee_part = t(lang, "st_fee_free")
        key = "st_accepted_card" if row["payment"] == "card" else "st_accepted_cash"
        return t(lang, key, number=number, fee_part=fee_part, sum=money(to_pay(row, order)), link=pay_link(row)), []
    if s == PAID:
        return t(lang, "st_paid", number=number), []
    if s == COOKING:
        return t(lang, "st_cooking", number=number, time=order.get("time_text") or ""), []
    if s == DELIVERING:
        return t(lang, "st_delivering", number=number), []
    if s == READY:
        return t(lang, "st_ready", number=number, restaurant=row["restaurant"], branch=order.get("branch") or ""), []
    if s == COMPLETED:
        return t(lang, "st_completed", number=number), [(str(n), str(n)) for n in range(5, 0, -1)]
    if s == REJECTED and row.get("cancel_req"):
        return t(lang, "st_cancelled", number=number), []
    if s == REJECTED:
        return t(lang, "st_rejected", number=number, reason=row.get("reason") or ""), []
    return "", []


def _notify(row: dict, order: dict | None) -> None:
    if not order or not row.get("user_id"):
        return
    with guard.watch() as computed:
        text, options = _texts(row, order)
    if not text:
        return
    problems = guard.check(text, computed)
    if problems:      # сумма или ресторан не сошлись с записью заказа: без сумм, только номер и статус
        log.error("guard остановил уведомление по заказу №%04d: %s", row["order_id"], "; ".join(problems))
        text = t(order.get("lang") or "ru", "st_generic", number=f"{row['order_id']:04d}", status=LABELS[row["status"]])
    _send(row, order, text, options)


def _send(row: dict, order: dict | None, text: str, options: list[tuple[str, str]], image: str | None = None,
          who: str = "b", note: str | None = None) -> bool:
    """Уведомление гостю: сразу в канал, если он умеет, иначе ждёт следующего ответа или опроса веб-чата.
    who и note — для переписки в панели: кто написал (бот или менеджер) и что показать менеджеру."""
    if not order or not row.get("user_id") or not text:
        return False
    talk.add(row["user_id"], who, note or text, row["order_id"])
    with _db() as con:
        nid = con.execute("INSERT INTO notifications (user_id, order_id, at, text, options, image) VALUES (?,?,?,?,?,?)",
                          (row["user_id"], row["order_id"], _stamp(), text, json.dumps(options), image)).lastrowid
    sender = SENDERS.get(row.get("channel") or "")
    sent = False
    if sender:
        try:
            sent = bool(sender(row["user_id"], text, options, image=image))
        except Exception:
            log.exception("Уведомление по заказу №%04d не отправилось", row["order_id"])
    if sent:
        with _db() as con:
            con.execute("UPDATE notifications SET delivered = 1 WHERE id = ?", (nid,))
    return sent


def send_receipt(order_id: int, restaurant: str | None = None) -> bool:
    """Кнопка панели «Отправить чек»: картинка чека гостю. True — ушла сразу, False — ждёт гостя (веб-чат, окно 24 часа)."""
    order = storage.get_order(order_id)
    token = storage.receipt_token(order_id)
    row = get(order_id)
    if not row or not order or (restaurant and row["restaurant"] != restaurant):
        raise OrderError("not_found", "Заказ не найден.", 404)
    if not token:
        raise OrderError("no_receipt", "У этого заказа нет чека.", 404)
    if not row.get("user_id"):
        raise OrderError("no_guest", "Гость попросил забыть его: отправить некуда.")
    text = t(order.get("lang") or "ru", "st_receipt", number=f"{order_id:04d}")
    return _send(row, order, text, [], image=f"/receipt/{token}.png", who="o", note="Отправил чек картинкой")


def take_pending(user_id: str) -> list[Notice]:
    """Неотправленные уведомления гостя: отдаём один раз и помечаем отправленными."""
    with _db() as con:
        rows = con.execute("SELECT id, order_id, text, options, image FROM notifications WHERE user_id = ? AND delivered = 0 "
                           "ORDER BY id", (user_id,)).fetchall()
        if rows:
            con.execute(f"UPDATE notifications SET delivered = 1 WHERE id IN ({','.join('?' * len(rows))})",
                        [r[0] for r in rows])
    return [Notice(r[0], r[1], r[2], [tuple(o) for o in json.loads(r[3] or "[]")], r[4]) for r in rows]


def forget(user_id: str) -> None:
    """«Забудь меня»: уведомления удаляем, в заказах для отчёта убираем связь с гостем."""
    with _db() as con:
        con.execute("DELETE FROM notifications WHERE user_id = ?", (user_id,))
        con.execute("UPDATE order_flow SET user_id = NULL WHERE user_id = ?", (user_id,))
    talk.forget(user_id)


# --- для панели --------------------------------------------------------------

def is_preorder(row: dict) -> bool:
    try:
        return datetime.fromisoformat(row["ready_at"]) - datetime.fromisoformat(row["created_at"]) > PREORDER_AFTER
    except (TypeError, ValueError):
        return False


def rows(restaurant: str | None = None, since: datetime | None = None) -> list[dict]:
    """Заказы для панели: только выбранного ресторана (если выбран)."""
    q, args = "SELECT * FROM order_flow WHERE 1 = 1", []
    if restaurant:
        q += " AND restaurant = ?"
        args.append(restaurant)
    if since:
        q += " AND created_at >= ?"
        args.append(since.isoformat(timespec="seconds"))
    q += " ORDER BY order_id DESC LIMIT 300"
    with _db() as con:
        cur = con.execute(q, args)
        names = [c[0] for c in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
