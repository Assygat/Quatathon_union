"""Панель менеджера /panel (CLAUDE.md 7.8): заказы после подтверждения, статусы, аналитика.

- Вход по паролю из .env: PANEL_PASSWORD видит всю сеть, PANEL_PASSWORD_TAKSIM, _AFSONA и т. д. —
  только свой ресторан. Пустой пароль — этот вход выключен; все пустые — панели нет (404 на всё).
- После входа браузер получает cookie «срок.случайное.ресторан.подпись»: подпись HMAC-SHA256 с ключом
  из пароля этого входа. Пароль в браузере не хранится; сменили пароль — все его входы недействительны.
- Ресторан входа сервер проверяет в каждом запросе: чужой заказ — 404, другой ресторан в запросе — 404.
- Попытки входа ограничены: 5 неверных за 15 минут с одного адреса и 50 на всех.
- Изменения только POST с заголовком X-Panel и cookie SameSite=Strict: чужой сайт не нажмёт кнопку за менеджера.
- Панель общая на 8 ресторанов (один номер WhatsApp, общая доставка), менеджер выбирает свой:
  сервер отдаёт заказы только этого ресторана и не меняет чужие.
- Аналитика только из базы: заказы, оценки, «искали и не нашли», вызовы оператора.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections import Counter, deque
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app import db, orders, receipts, storage, talk
from app.channels import meta
from app.channels.web import _client_ip, _static
from app.config import PANEL_SCOPES, settings
from app.delivery import CITY
from app.hours import DELIVERY
from app.templates import t

log = logging.getLogger("quatathon.panel")
router = APIRouter()

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "mk_panel"
SESSION_HOURS = 12
WINDOW = 15 * 60
PER_IP_FAILS, ALL_FAILS = 5, 50


# --- вход --------------------------------------------------------------------

class _Fails:
    """Неверные попытки входа за последние 15 минут: по адресу и всего."""

    def __init__(self):
        self.by_ip: dict[str, deque[float]] = {}
        self.all: deque[float] = deque()
        self.lock = threading.Lock()

    def _trim(self, q: deque[float], now: float) -> None:
        while q and now - q[0] > WINDOW:
            q.popleft()

    def blocked(self, ip: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            q = self.by_ip.get(ip, deque())
            self._trim(q, now)
            self._trim(self.all, now)
            return len(q) >= PER_IP_FAILS or len(self.all) >= ALL_FAILS

    def add(self, ip: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self.lock:
            self.by_ip.setdefault(ip, deque()).append(now)
            self.all.append(now)

    def clear(self, ip: str | None = None) -> None:
        with self.lock:
            if ip is None:
                self.by_ip.clear()
                self.all.clear()
            else:
                self.by_ip.pop(ip, None)


fails = _Fails()


RESTAURANT_OF = dict(PANEL_SCOPES)       # ключ входа → ресторан (ALL → None, вся сеть)


def _passwords() -> dict[str, str]:
    """Включённые входы: ключ → пароль. Пустые пароли сюда не попадают."""
    return dict(settings().panel_passwords)


def _sign(body: str, password: str) -> str:
    return hmac.new(("panel:" + password).encode(), body.encode(), hashlib.sha256).hexdigest()


def make_session(password: str, now: float | None = None, scope: str = "ALL") -> str:
    exp = int((time.time() if now is None else now) + SESSION_HOURS * 3600)
    body = f"{exp}.{secrets.token_urlsafe(12)}.{scope}"
    return f"{body}.{_sign(body, password)}"


def _parts(value: str) -> tuple[str, str, str, str] | None:
    parts = value.split(".")
    return tuple(parts) if len(parts) == 4 else None


def valid_session(value: str, password: str, now: float | None = None) -> bool:
    parts = _parts(value)
    if not parts or not password:
        return False
    exp, nonce, scope, sig = parts
    try:
        alive = int(exp) > (time.time() if now is None else now)
    except ValueError:
        return False
    return alive and hmac.compare_digest(sig, _sign(f"{exp}.{nonce}.{scope}", password))


def session_scope(value: str, now: float | None = None) -> str | None:
    """Ключ входа из cookie, если подпись верна паролем этого входа сейчас. Иначе None."""
    parts = _parts(value)
    if not parts or parts[2] not in RESTAURANT_OF:
        return None
    return parts[2] if valid_session(value, _passwords().get(parts[2], ""), now) else None


def _enabled() -> dict[str, str]:
    passwords = _passwords()
    if not passwords:
        raise HTTPException(404, "Панель выключена: задайте PANEL_PASSWORD или PANEL_PASSWORD_<РЕСТОРАН> в .env")
    return passwords


def _auth(request: Request) -> str | None:
    """Проверить вход. Возвращает ресторан этого входа или None, если вход на всю сеть."""
    _enabled()
    scope = session_scope(request.cookies.get(COOKIE, ""))
    if scope is None:
        raise HTTPException(401, "Войдите в панель")
    return RESTAURANT_OF[scope]


def _scoped(request: Request, name: str | None) -> str | None:
    """Ресторан запроса. Вход ресторана видит только себя: другой ресторан в запросе — 404, как чужой заказ."""
    own = _auth(request)
    if own is None:
        return _restaurant(name)
    if name and name != own:
        raise HTTPException(404, "Заказ не найден")
    return own


def _csrf(x_panel: str | None) -> None:
    if x_panel != "1":
        raise HTTPException(403, "Запрос не из панели")


def _restaurant(name: str | None) -> str | None:
    if not name:
        return None
    if name not in db.restaurant_names():
        raise HTTPException(400, "Нет такого ресторана")
    return name


# --- страница ----------------------------------------------------------------

@router.get("/panel", include_in_schema=False)
def panel_page() -> FileResponse:
    _enabled()
    response = _static("panel.html", "text/html; charset=utf-8")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/panel/static/panel.css", include_in_schema=False)
def panel_css() -> FileResponse:
    return _static("panel.css", "text/css; charset=utf-8")


@router.get("/panel/static/panel.js", include_in_schema=False)
def panel_js() -> FileResponse:
    return _static("panel.js", "text/javascript; charset=utf-8")


class LoginIn(BaseModel):
    password: str = Field(default="", max_length=200)
    scope: str = Field(default="ALL", max_length=20)      # ALL — вся сеть, TAKSIM, AFSONA... — один ресторан


@router.get("/api/panel/scopes")
def scopes():
    """Что можно выбрать на входе: «Вся сеть» и рестораны, у которых задан пароль. Пароли не отдаём."""
    enabled = _enabled()
    return _json({"scopes": [{"key": key, "name": name or "Вся сеть"} for key, name in PANEL_SCOPES if key in enabled]})


@router.post("/api/panel/login")
def login(body: LoginIn, request: Request, x_panel: str | None = Header(default=None)):
    passwords = _enabled()
    _csrf(x_panel)
    ip = _client_ip(request)
    if fails.blocked(ip):
        log.warning("Панель: слишком много попыток входа")
        return JSONResponse({"error": "Слишком много попыток. Подождите 15 минут."}, status_code=429)
    password = passwords.get(body.scope, "")
    # выключенный вход и неверный пароль отвечают одинаково и считаются попыткой: перебором не узнать
    if not password or not hmac.compare_digest(body.password.encode(), password.encode()):
        fails.add(ip)
        return JSONResponse({"error": "Неверный пароль."}, status_code=401)
    fails.clear(ip)
    name = RESTAURANT_OF[body.scope]
    log.info("Панель: вход (%s)", name or "вся сеть")
    response = JSONResponse({"ok": True, "restaurant": name})
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, make_session(password, scope=body.scope), max_age=SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=https, path="/")
    return response


@router.post("/api/panel/logout")
def logout(x_panel: str | None = Header(default=None)):
    _csrf(x_panel)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/")
    return response


def _json(data) -> JSONResponse:
    response = JSONResponse(data)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/api/panel/me")
def me(request: Request):
    own = _auth(request)
    return _json({"restaurants": [own] if own else list(db.restaurant_names()), "scope": own,
                  "title": own or "Вся сеть"})


# --- заказы ------------------------------------------------------------------

def card(row: dict, known: tuple[dict, str | None] | None = None) -> dict | None:
    """Карточка заказа для панели: чек, время, адрес, оплата, ограничения, следующий шаг.
    known — заказ и ссылка на чек, уже прочитанные для всего списка (storage.orders_for_panel)."""
    order, token = known if known else (storage.get_order(row["order_id"]), storage.receipt_token(row["order_id"]))
    if not order:
        return None
    items = [{"name": i["name"], "qty": i["qty"], "sum": i["price"] * i["qty"]} for i in order.get("items", [])]
    groups = [{"name": g["name"], "sum": g["sum"], "note": g.get("note", ""),
               "items": [{"name": i["name"], "qty": i["qty"], "sum": i["price"] * i["qty"]} for i in g["items"]]}
              for g in order.get("table") or []]
    delivery = order.get("method") == DELIVERY
    diet = order.get("diet")
    return {
        "id": row["order_id"], "number": f"{row['order_id']:04d}", "status": row["status"],
        "label": "Отменён" if row["status"] == orders.REJECTED and (row["reason"] or "").startswith("Отменён")
                 else orders.LABELS[row["status"]], "restaurant": row["restaurant"],
        "method": "Доставка" if delivery else "Самовывоз",
        "payment": "Карта (имитация)" if row["payment"] == "card" else "Наличные",
        "paid": row["status"] not in (orders.NEW, orders.ACCEPTED, orders.REJECTED) and row["payment"] == "card",
        "created_at": row["created_at"], "ready_at": row["ready_at"], "time_text": order.get("time_text", ""),
        "preorder": orders.is_preorder(row),
        "total": order["total"], "fee": row["fee"], "to_pay": orders.to_pay(row, order),
        "delivery_free": bool(order.get("delivery_free")),
        "needs_fee": row["status"] == orders.NEW and delivery and not order.get("delivery_free"),
        "items": items, "groups": groups,
        "address": order.get("address") if delivery else None,
        "courier": order.get("address_extra") if delivery else None,
        "zone": ("по городу" if order.get("zone") == CITY else "за город") if delivery and order.get("zone") else None,
        "branch": None if delivery else order.get("branch"),
        "people": order.get("people"),
        "allergens": order.get("allergens") or [], "avoid": order.get("avoid") or [],
        "vegetarian": bool(order.get("vegetarian")), "no_spicy": bool(order.get("no_spicy")),
        "diet": f"Стол №{diet}" if diet else None,
        "ask_kitchen": order.get("ask_kitchen") or [], "diet_ask": order.get("diet_ask") or [],
        "allergy_confirmed": [allergy_line(x) for x in order.get("allergy_confirmed") or []],
        "reason": row["reason"], "rating": row["rating"], "comment": row["comment"],
        "next": [{"to": s, "label": orders.ACTIONS[s]} for s in orders.allowed(row)],
        "waiting_payment": row["status"] == orders.ACCEPTED and row["payment"] == "card",
        "cancel_requested": bool(row.get("cancel_req")) and row["status"] in (orders.ACCEPTED, orders.PAID),
        "receipt": receipts.path(token) if token else None,
    }


def allergy_line(x: dict) -> str:
    """«Гость с аллергией на орехи сам подтвердил: Салат «Сарбон»» — в панели красным."""
    who = f"Гость {x['who']}" if x.get("who") else "Гость"
    return f"{who} с аллергией на {', '.join(x['allergens'])} сам подтвердил: {x['name']}"


@router.get("/api/panel/orders")
def list_orders(request: Request, restaurant: str | None = None):
    rest = _scoped(request, restaurant)
    own = _auth(request)
    rows = orders.rows(rest)
    known = storage.orders_for_panel([r["order_id"] for r in rows])
    cards = [c for c in (card(r, known[r["order_id"]]) for r in rows if r["order_id"] in known) if c]
    # вызовы оператора не привязаны к ресторану: их видит только вход на всю сеть
    return _json({"orders": cards, "handoffs": 0 if own else len(storage.handoffs_recent(50))})


class StepIn(BaseModel):
    to: str = Field(max_length=20)
    fee: int | None = Field(default=None, ge=0, le=orders.MAX_FEE)
    reason: str = Field(default="", max_length=500)
    restaurant: str | None = Field(default=None, max_length=60)


@router.post("/api/panel/orders/{order_id}")
def step(order_id: int, body: StepIn, request: Request, x_panel: str | None = Header(default=None)):
    rest = _scoped(request, body.restaurant)
    _csrf(x_panel)
    try:
        row = orders.advance(order_id, body.to, fee=body.fee, reason=body.reason, restaurant=rest)
    except orders.OrderError as e:
        return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)
    log.info("Панель: заказ №%04d → %s", order_id, row["status"])
    return _json({"order": card(row)})


@router.post("/api/panel/orders/{order_id}/keep")
def keep_order(order_id: int, request: Request, restaurant: str | None = None, x_panel: str | None = Header(default=None)):
    """Гость просил отменить принятый заказ, менеджер оставляет его в силе."""
    rest = _scoped(request, restaurant)
    _csrf(x_panel)
    try:
        row = orders.keep(order_id, restaurant=rest)
    except orders.OrderError as e:
        return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)
    log.info("Панель: заказ №%04d оставлен в силе", order_id)
    return _json({"order": card(row)})


@router.post("/api/panel/orders/{order_id}/receipt")
def send_receipt(order_id: int, request: Request, restaurant: str | None = None,
                 x_panel: str | None = Header(default=None)):
    """«Отправить чек»: картинка уходит гостю в его канал (WhatsApp сразу, веб-чат при следующем опросе)."""
    rest = _scoped(request, restaurant)
    _csrf(x_panel)
    try:
        sent = orders.send_receipt(order_id, restaurant=rest)
    except orders.OrderError as e:
        return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)
    log.info("Панель: чек заказа №%04d отправлен гостю (%s)", order_id, "сразу" if sent else "ждёт гостя")
    return _json({"sent": sent})


# --- разговор с гостем (CLAUDE.md 7.10) -------------------------------------

QUICK = {"kitchen": "talk_kitchen", "late10": "talk_late10"}


def _talk_row(order_id: int, restaurant: str | None) -> tuple[dict, dict]:
    row, order = orders.get(order_id), storage.get_order(order_id)
    if not row or not order or (restaurant and row["restaurant"] != restaurant):
        raise HTTPException(404, "Заказ не найден")
    return row, order


def _talk_state(row: dict) -> dict:
    """Кто гость (4 цифры номера только из памяти), у кого разговор, можно ли писать и сама переписка."""
    user = row.get("user_id")
    whatsapp = row.get("channel") == "meta"
    if not user:
        can, why = False, "Гость попросил забыть его: писать некуда."
    elif whatsapp and not meta.window_open(user):
        can, why = False, "Гость писал больше 24 часов назад (или сервер перезапускался): WhatsApp не даст отправить."
    elif not whatsapp and talk.active_order(user) is None:
        can, why = False, "Прошло больше 24 часов: переписка закрыта."
    else:
        can, why = True, ""
    return {
        "channel": "whatsapp" if whatsapp else "web",
        "tail": meta.tail(user) if whatsapp and user else None,
        "taken": bool(user) and talk.taken(user),
        "can_write": can, "why": why,
        "log": talk.history(user, since=row["created_at"]) if user else [],
    }


@router.get("/api/panel/orders/{order_id}/talk")
def talk_get(order_id: int, request: Request, restaurant: str | None = None):
    row, _ = _talk_row(order_id, _scoped(request, restaurant))
    return _json(_talk_state(row))


class SayIn(BaseModel):
    text: str = Field(default="", max_length=500)
    quick: str | None = Field(default=None, max_length=20)


@router.post("/api/panel/orders/{order_id}/talk")
def talk_say(order_id: int, body: SayIn, request: Request, restaurant: str | None = None,
             x_panel: str | None = Header(default=None)):
    """Менеджер пишет гостю через бота. Первое сообщение забирает разговор: бот молчит до «Вернуть боту»."""
    rest = _scoped(request, restaurant)
    _csrf(x_panel)
    row, order = _talk_row(order_id, rest)
    lang = order.get("lang") or "ru"
    if body.quick:
        if body.quick not in QUICK:
            return JSONResponse({"error": "Нет такой быстрой фразы."}, status_code=400)
        text = t(lang, QUICK[body.quick])
    else:
        text = " ".join(body.text.split())
    if not text:
        return JSONResponse({"error": "Напишите сообщение."}, status_code=400)
    state = _talk_state(row)
    if not state["can_write"]:
        return JSONResponse({"error": state["why"]}, status_code=409)
    talk.take(row["user_id"], order_id)
    sent = orders._send(row, order, t(lang, "talk_from", text=text), [], who="o", note=text)
    return _json({"sent": sent, **_talk_state(row)})


@router.post("/api/panel/orders/{order_id}/talk/release")
def talk_release(order_id: int, request: Request, restaurant: str | None = None,
                 x_panel: str | None = Header(default=None)):
    """«Вернуть боту»: дальше на сообщения гостя снова отвечает бот, гостю одна строка об этом."""
    rest = _scoped(request, restaurant)
    _csrf(x_panel)
    row, order = _talk_row(order_id, rest)
    if row.get("user_id") and talk.release(row["user_id"]):
        orders._send(row, order, t(order.get("lang") or "ru", "talk_back"), [])
    return _json(_talk_state(row))


# --- аналитика ---------------------------------------------------------------

def stats(restaurant: str | None = None, network: bool = True) -> dict:
    """Только настоящие данные из базы. Нет данных — пустые списки, ничего не придумываем.
    network=False — вход одного ресторана: поиск и вызовы оператора общие на сеть, их не показываем."""
    rows = orders.rows(restaurant)
    open_ = [r for r in rows if r["status"] not in orders.CLOSED]
    known = storage.orders_for_panel([r["order_id"] for r in open_])     # одним подключением
    done = [(r, known[r["order_id"]][0]) for r in open_ if r["order_id"] in known]
    revenue = sum(o["total"] for _, o in done)
    dishes: Counter = Counter()
    for _, o in done:
        for i in o.get("items", []):
            dishes[(i["name"], i.get("restaurant") or o.get("restaurant"))] += i["qty"]
    shown = [o for _, o in done if (o.get("upsell") or {}).get("shown")]
    taken = [o for o in shown if o["upsell"].get("taken")]
    rated = [r for r in rows if r["rating"]]
    return {
        "orders": len(done), "rejected": sum(r["status"] == orders.REJECTED for r in rows),
        "revenue": revenue, "average": round(revenue / len(done)) if done else None,
        "upsell": {"shown": len(shown), "taken": len(taken),
                   "share": round(100 * len(taken) / len(shown)) if shown else None},
        "rating": {"count": len(rated), "average": round(sum(r["rating"] for r in rated) / len(rated), 1) if rated else None,
                   "latest": [{"number": f"{r['order_id']:04d}", "rating": r["rating"], "comment": r["comment"] or "",
                               "restaurant": r["restaurant"]} for r in rated[:10]]},
        "popular": [{"name": n, "restaurant": rest, "qty": q} for (n, rest), q in dishes.most_common(10)],
        "not_found": [{"query": q, "count": n} for q, n in storage.not_found_top(10)] if network else [],
        "handoffs": [{"at": at, "reason": reason} for _, at, reason in storage.handoffs_recent(10)] if network else [],
        "network": network,
    }


@router.get("/api/panel/stats")
def stats_api(request: Request, restaurant: str | None = None):
    rest = _scoped(request, restaurant)
    return _json(stats(rest, network=_auth(request) is None))
