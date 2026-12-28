"""Канал WhatsApp через песочницу Twilio.

Путь сообщения:
1. Twilio присылает POST на /twilio/whatsapp (адрес вписан в песочнице,
   поле «When a message comes in»).
2. Проверяем подпись X-Twilio-Signature: запрос точно от Twilio, а не от чужого.
3. Отсеиваем повторы по MessageSid.
4. Сразу отвечаем Twilio пустым TwiML (200), чтобы он не ждал и не повторял запрос.
5. В фоне спрашиваем движок и отправляем ответ через API Twilio одним сообщением.

Номер гостя нужен только чтобы ответить: в базу пишем его хеш.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from app import engine, storage, userqueue
from app.channels.base import IncomingMessage, Media
from app.config import settings

log = logging.getLogger("quatathon.twilio")
router = APIRouter()

PATH = "/twilio/whatsapp"
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
LIMIT_REACHED = 63038  # код Twilio: дневной лимит сообщений исчерпан


class TwilioChannel:
    name = "twilio"

    def __init__(self, client: Client | None = None):
        self._client = client

    @property
    def client(self) -> Client:
        if self._client is None:
            s = settings()
            self._client = Client(s.twilio_account_sid, s.twilio_auth_token)
        return self._client

    def _send(self, to: str, **fields) -> bool:
        s = settings()
        sent_today = storage.count_outgoing()
        if sent_today >= s.daily_warn_at:
            log.warning("Исходящих сообщений за сутки: %d. Лимит пробного аккаунта может закончиться.", sent_today)
        try:
            self.client.messages.create(from_=s.twilio_whatsapp_from, to=to, **fields)
            return True
        except TwilioRestException as e:
            if e.code == LIMIT_REACHED:
                log.error("Twilio: дневной лимит сообщений исчерпан (63038). Ответ не отправлен.")
            else:
                log.error("Twilio: ошибка %s: %s", e.code, e.msg)
            return False
        except Exception:
            log.exception("Twilio: не удалось отправить сообщение")
            return False

    def send_text(self, to: str, text: str) -> bool:
        return self._send(to, body=text)

    def send_image(self, to: str, image_url: str, caption: str = "") -> bool:
        return self._send(to, body=caption, media_url=[image_url])


channel = TwilioChannel()


def _signed_url(request: Request) -> str:
    """Адрес, который подписал Twilio. За туннелем сервер видит localhost,
    поэтому берём публичный адрес из PUBLIC_BASE_URL."""
    base = settings().public_base_url
    if not base:
        return str(request.url)
    query = f"?{request.url.query}" if request.url.query else ""
    return f"{base}{request.url.path}{query}"


def _parse(params: dict[str, str]) -> IncomingMessage:
    count = int(params.get("NumMedia", "0") or 0)
    media = tuple(Media(params.get(f"MediaUrl{i}", ""), params.get(f"MediaContentType{i}", ""))
                  for i in range(count))
    return IncomingMessage(
        channel="twilio",
        message_id=params["MessageSid"],
        user_id=storage.hash_user(params.get("From", "")),
        text=params.get("Body", ""),
        media=media,
    )


FAILURE_TEXT = "Извините, у меня сбой. Попробуйте написать ещё раз через минуту."


def _deliver(to: str, reply: engine.Reply) -> bool:
    """Один ответ = одно сообщение. Чек уходит картинкой в том же сообщении, текст в подписи:
    если картинка не дойдёт, данные заказа всё равно видны."""
    if not reply.text and not reply.receipt_url:
        return True                     # бот молчит: разговор у менеджера
    base = settings().public_base_url
    text = reply.whatsapp_text          # кнопок в песочнице нет: те же варианты цифрами
    if reply.receipt_url and base:
        return channel.send_image(to, base + reply.receipt_url, caption=text)
    return channel.send_text(to, text)


def _answer(to: str, msg: IncomingMessage, ticket: int) -> None:
    """Ответ в очереди гостя: отправка тоже внутри очереди, порядок не путается."""
    try:
        engine.handle_reply(msg, ticket=ticket, deliver=lambda reply: _deliver(to, reply))
    except Exception:
        log.exception("Движок упал на сообщении %s", msg.message_id)
        channel.send_text(to, FAILURE_TEXT)


@router.post(PATH)
async def incoming(request: Request, background: BackgroundTasks) -> Response:
    params = {k: str(v) for k, v in (await request.form()).items()}
    s = settings()
    if s.validate_signature:
        if not s.twilio_auth_token:
            log.error("TWILIO_AUTH_TOKEN не задан в .env: подпись проверить нечем")
            raise HTTPException(503, "Бот не настроен")
        signature = request.headers.get("X-Twilio-Signature", "")
        if not RequestValidator(s.twilio_auth_token).validate(_signed_url(request), params, signature):
            log.warning("Неверная подпись Twilio, запрос отклонён")
            raise HTTPException(403, "Неверная подпись")
    if not params.get("MessageSid"):
        raise HTTPException(400, "Нет MessageSid")

    msg = _parse(params)
    if storage.first_time(msg.message_id, channel.name):
        ticket = userqueue.take_ticket(msg.user_id)  # номер в очереди: в порядке прихода
        background.add_task(_answer, params.get("From", ""), msg, ticket)
    else:
        log.info("Повтор сообщения %s, пропускаем", msg.message_id)
    return Response(EMPTY_TWIML, media_type="application/xml")
