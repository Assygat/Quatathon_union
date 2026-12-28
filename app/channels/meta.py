"""Канал WhatsApp через официальный WhatsApp Cloud API (Meta), тестовый номер.

Путь сообщения:
1. Meta один раз проверяет адрес: GET /meta/webhook с hub.verify_token и hub.challenge.
   Токен совпал с META_VERIFY_TOKEN — возвращаем challenge, иначе 403.
2. Сообщения приходят POST на /meta/webhook. Проверяем подпись X-Hub-Signature-256
   (HMAC-SHA256 тела запроса ключом META_APP_SECRET): запрос точно от Meta.
3. Сразу отвечаем 200, иначе Meta будет повторять запрос. Ответ гостю считаем в фоне.
4. Повторы отсеиваем по id сообщения (wamid). События statuses (доставлено, прочитано)
   сообщениями не считаем.
5. Отвечаем одним сообщением: до 3 вариантов — кнопками, до 10 — списком, больше или длинный
   текст — обычным текстом с номерами «1 - …». После подтверждения заказа — картинка чека
   с тем же текстом в подписи.

Ключи только из .env, в лог они не пишутся. Номер гостя нужен только чтобы ответить:
в базу идёт его хеш (storage.hash_user). Движок о Meta ничего не знает.

Уведомления о статусе заказа (панель менеджера): номер гостя держим только в памяти сервера
и только 24 часа после его последнего сообщения — столько Meta разрешает писать первым.
Перезапуск сервера или окно закрыто: уведомление придёт вместе со следующим ответом бота.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from app import engine, orders, storage, userqueue
from app.channels.base import IncomingMessage, Media
from app.config import settings

log = logging.getLogger("quatathon.meta")
router = APIRouter()

PATH = "/meta/webhook"
GRAPH = "https://graph.facebook.com"
MAX_BUTTONS = 3          # ограничения WhatsApp Cloud API
MAX_ROWS = 10
BODY_LIMIT = 1024        # текст сообщения с кнопками и подпись картинки
TEXT_LIMIT = 4096
BUTTON_TITLE = 20
ROW_TITLE = 24
ROW_DESCRIPTION = 72
ID_LIMIT = 200
FAILURE_TEXT = "Извините, у меня сбой. Попробуйте написать ещё раз через минуту."
WINDOW = 24 * 3600       # Meta: бот пишет первым только 24 часа после сообщения гостя

_recent: dict[str, tuple[str, float]] = {}     # хеш гостя → (номер, когда писал); только в памяти
_recent_lock = threading.Lock()


def remember(user_id: str, wa_id: str, at: float | None = None) -> None:
    now = time.monotonic() if at is None else at
    with _recent_lock:
        _recent[user_id] = (wa_id, now)
        if len(_recent) > 5000:
            for k in [k for k, (_, seen) in _recent.items() if now - seen > WINDOW]:
                del _recent[k]


def notify(user_id: str, text: str, options, image: str | None = None) -> bool:
    """Уведомление о статусе заказа: отправляем, только пока открыто окно 24 часа."""
    with _recent_lock:
        wa_id, seen = _recent.get(user_id, ("", 0.0))
    if not wa_id or time.monotonic() - seen > WINDOW:
        return False
    return deliver(wa_id, engine.Reply(text, receipt_url=image, options=tuple(options), numbered=bool(options)))


def window_open(user_id: str) -> bool:
    """Можно ли написать гостю в WhatsApp: он писал меньше 24 часов назад (и сервер это помнит)."""
    with _recent_lock:
        wa_id, seen = _recent.get(user_id, ("", 0.0))
    return bool(wa_id) and time.monotonic() - seen <= WINDOW


def tail(user_id: str) -> str | None:
    """Последние 4 цифры номера для панели: только из памяти, в базе номера нет."""
    with _recent_lock:
        wa_id, _ = _recent.get(user_id, ("", 0.0))
    return wa_id[-4:] if len(wa_id) >= 4 else None


_alt_format: set[str] = set()      # хеши номеров, которые Meta приняла только в запасном виде; в памяти


def alt_number(to: str) -> str:
    """Запасная запись номера +7 для списка получателей тестового номера: 77011234567 → 787011234567.

    Кабинет Meta иногда хранит такие номера с восьмёркой после кода страны, тогда ответ на обычный
    вид получает 131030. На рабочем номере этой ошибки нет, поэтому запасной вид там не включается.
    """
    return "78" + to[1:] if len(to) == 11 and to.isdigit() and to.startswith("7") else ""


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class MetaChannel:
    """Отправка через Graph API. transport подменяется в тестах (поддельная Meta), сеть не нужна."""
    name = "meta"

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    def _post(self, to: str, payload: dict, retry: bool = True) -> bool:
        s = settings()
        if not (s.meta_token and s.meta_phone_number_id):
            log.error("META_TOKEN или META_PHONE_NUMBER_ID не заданы в .env: ответ не отправлен")
            return False
        sent_today = storage.count_outgoing()
        if sent_today >= s.daily_warn_at:
            log.warning("Исходящих сообщений за сутки: %d. Следите за лимитом тестового номера.", sent_today)
        alt = alt_number(to)
        key = storage.hash_user(to)
        if retry and alt and key in _alt_format:
            return self._post(alt, payload, retry=False)
        url = f"{GRAPH}/{s.meta_graph_version}/{s.meta_phone_number_id}/messages"
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **payload}
        try:
            with httpx.Client(transport=self.transport, timeout=15) as client:
                r = client.post(url, json=body, headers={"Authorization": f"Bearer {s.meta_token}"})
        except httpx.HTTPError as e:
            log.error("Meta: сеть недоступна (%s)", type(e).__name__)   # без адреса и ключа
            return False
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
            except ValueError:
                err = {}
            if err.get("code") == 131030 and retry and alt:
                log.info("Meta: 131030, пробуем запасную запись номера")
                if self._post(alt, payload, retry=False):
                    _alt_format.add(key)
                    return True
                return False
            # 131030 — номер не в списке получателей тестового номера, 131047 — прошло больше 24 часов
            log.error("Meta: ошибка %s (код %s): %s", r.status_code, err.get("code"), str(err.get("message", ""))[:200])
            return False
        return True

    def send_text(self, to: str, text: str) -> bool:
        return self._post(to, {"type": "text", "text": {"body": _cut(text, TEXT_LIMIT), "preview_url": True}})

    def send_image(self, to: str, image_url: str, caption: str = "") -> bool:
        return self._post(to, {"type": "image", "image": {"link": image_url, "caption": _cut(caption, BODY_LIMIT)}})

    def send_buttons(self, to: str, text: str, options) -> bool:
        """До 3 кнопок. id кнопки — текст, который она «отправит»: ответ гостя разбирается как обычный текст."""
        buttons = [{"type": "reply", "reply": {"id": _cut(send, ID_LIMIT), "title": _cut(label, BUTTON_TITLE)}}
                   for label, send in options]
        return self._post(to, {"type": "interactive", "interactive": {
            "type": "button", "body": {"text": text}, "action": {"buttons": buttons}}})

    def send_list(self, to: str, text: str, options, button: str = "Выбрать") -> bool:
        """До 10 вариантов списком. Длинное название — ещё и в описании строки."""
        rows = []
        for label, send in options:
            row = {"id": _cut(send, ID_LIMIT), "title": _cut(label, ROW_TITLE)}
            if len(label) > ROW_TITLE:
                row["description"] = _cut(label, ROW_DESCRIPTION)
            rows.append(row)
        return self._post(to, {"type": "interactive", "interactive": {
            "type": "list", "body": {"text": text},
            "action": {"button": button, "sections": [{"title": "Варианты", "rows": rows}]}}})


channel = MetaChannel()


def deliver(to: str, reply: engine.Reply) -> bool:
    """Один ответ — одно сообщение (каждое платное, CLAUDE.md 6)."""
    if not reply.text and not reply.receipt_url:
        return True                 # бот молчит: разговор у менеджера, ничего не отправляем
    base = settings().public_base_url
    if reply.receipt_url and base:
        image = base + reply.receipt_url
        if len(reply.text) <= BODY_LIMIT:
            return channel.send_image(to, image, caption=reply.text)
        # текст длиннее подписи: сначала полный текст (картинка может не дойти), потом чек
        ok = channel.send_text(to, reply.text)
        return channel.send_image(to, image, caption="Чек заказа") and ok
    options = list(reply.options)
    if options and reply.numbered and len(reply.text) <= BODY_LIMIT:
        if len(options) <= MAX_BUTTONS:
            return channel.send_buttons(to, reply.text, options)
        if len(options) <= MAX_ROWS:
            return channel.send_list(to, reply.text, options)
    return channel.send_text(to, reply.whatsapp_text)       # те же варианты цифрами


def valid_signature(raw: bytes, header: str, secret: str) -> bool:
    if not secret or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def parse(payload: dict) -> list[tuple[str, IncomingMessage]]:
    """Сообщения гостей из события Meta: (номер для ответа, сообщение). statuses пропускаем."""
    found = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for m in value.get("messages") or []:
                wa_id, mid = m.get("from", ""), m.get("id", "")
                if not wa_id or not mid:
                    continue
                kind = m.get("type")
                text, media = "", ()
                if kind == "text":
                    text = (m.get("text") or {}).get("body", "")
                elif kind == "interactive":
                    inter = m.get("interactive") or {}
                    reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    text = reply.get("id") or reply.get("title", "")
                elif kind == "button":
                    btn = m.get("button") or {}
                    text = btn.get("payload") or btn.get("text", "")
                elif kind in ("audio", "image", "sticker", "video", "document"):
                    item = m.get(kind) or {}
                    text = item.get("caption", "")
                    media = (Media("meta:" + item.get("id", ""), item.get("mime_type", ""),
                                   kind="photo" if kind == "image" else kind),)
                found.append((wa_id, IncomingMessage("meta", mid, storage.hash_user(wa_id), text, media)))
    return found


def _answer(to: str, msg: IncomingMessage, ticket: int) -> None:
    """Ответ в очереди гостя: отправка тоже внутри очереди, порядок не путается."""
    try:
        engine.handle_reply(msg, ticket=ticket, deliver=lambda reply: deliver(to, reply))
    except Exception:
        log.exception("Движок упал на сообщении %s", msg.message_id)
        channel.send_text(to, FAILURE_TEXT)


@router.get(PATH)
def verify(request: Request) -> Response:
    q = request.query_params
    token = settings().meta_verify_token
    if token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", "").encode(), token.encode()):
        return Response(q.get("hub.challenge", ""), media_type="text/plain")
    log.warning("Meta: проверка webhook не прошла (неверный verify token)")
    raise HTTPException(403, "Неверный токен")


@router.post(PATH)
async def incoming(request: Request, background: BackgroundTasks) -> Response:
    raw = await request.body()
    secret = settings().meta_app_secret
    if not secret:
        log.error("META_APP_SECRET не задан в .env: подпись проверить нечем")
        raise HTTPException(503, "Бот не настроен")
    if not valid_signature(raw, request.headers.get("X-Hub-Signature-256", ""), secret):
        log.warning("Meta: неверная подпись, запрос отклонён")
        raise HTTPException(403, "Неверная подпись")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "Не JSON") from None
    for to, msg in parse(payload):
        remember(msg.user_id, to)
        if storage.first_time(msg.message_id, channel.name):
            ticket = userqueue.take_ticket(msg.user_id)
            background.add_task(_answer, to, msg, ticket)
        else:
            log.info("Повтор сообщения %s, пропускаем", msg.message_id)
    return Response("ok", media_type="text/plain")      # 200 сразу: Meta не повторяет запрос


orders.SENDERS["meta"] = notify      # панель меняет статус → гостю уходит сообщение в WhatsApp
