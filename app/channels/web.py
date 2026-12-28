"""Веб-чат: тот же движок, что в WhatsApp, но открывается по ссылке без входа.

Сейчас это главный канал: жюри открывает /chat на телефоне или компьютере.

Как устроено:
- GET /chat отдаёт страницу (app/static/chat.html), стили и скрипт лежат рядом.
- Посетитель получает случайный номер сессии в cookie. По его хешу движок
  хранит диалог, поэтому у каждого посетителя свой разговор.
- POST /chat/api/message: одно сообщение гостя → один ответ бота (JSON).
- POST /chat/api/voice: голосовое (аудио в теле запроса, до 2 МБ) → тот же ответ; аудио не сохраняется.
- POST /chat/api/reset: «Начать заново», текущий диалог стирается (профиль остаётся).
- Защита: не чаще одного сообщения в секунду и не больше 15 в минуту на сессию,
  40 в минуту на один адрес; текст длиннее 500 знаков движок не разбирает.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app import engine, orders, photo, speech, storage
from app.channels.base import IncomingMessage, Media
from app.templates import t

log = logging.getLogger("quatathon.web")
router = APIRouter()

STATIC = Path(__file__).resolve().parent.parent / "static"
FONT = Path(__file__).resolve().parent.parent.parent / "receipt" / "fonts" / "Onest.ttf"
COOKIE = "mk_chat"
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
COOKIE_DAYS = 3

EXAMPLES = [
    "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸",
    "Что-нибудь до 5 000 ₸",
    "Маған екі адамға бірдеңе, ащы емес",
    "Нас 6 человек, казахская кухня",
]

# Content-Security-Policy: страница грузит только свои файлы, чужие скрипты не выполнятся
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


# --- защита от слишком частых сообщений -------------------------------------

class RateLimiter:
    """Скользящее окно в памяти. Сервер запускается одним процессом, этого хватает."""

    def __init__(self, per_minute: int, min_gap: float = 0.0):
        self.per_minute, self.min_gap = per_minute, min_gap
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute or (hits and now - hits[-1] < self.min_gap):
                return False
            hits.append(now)
            if len(self._hits) > 10_000:   # не копим память на брошенных сессиях
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > 60]:
                    del self._hits[k]
            return True

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


per_session = RateLimiter(per_minute=15, min_gap=1.0)
per_poll = RateLimiter(per_minute=30)          # опрос уведомлений о статусе заказа
per_voice = RateLimiter(per_minute=6)           # голосовые дороже: каждое — запрос к ИИ
per_ip = RateLimiter(per_minute=300)            # высокий: жюри и гости часто сидят в одном Wi-Fi


# --- сессия посетителя -----------------------------------------------------

def _session(request: Request) -> tuple[str, bool]:
    """Номер сессии из cookie или новый. Второе значение: True, если сессия новая."""
    sid = request.cookies.get(COOKIE, "")
    if SESSION_RE.match(sid):
        return sid, False
    return secrets.token_urlsafe(24), True


def _set_cookie(request: Request, response: Response, sid: str) -> None:
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, sid, max_age=COOKIE_DAYS * 86400, httponly=True, samesite="lax", secure=https)


def user_id(sid: str) -> str:
    """По cookie узнаём посетителя, но в базу пишем только хеш."""
    return storage.hash_user("web:" + sid)


def _from_proxy(peer: str) -> bool:
    """Запрос пришёл от своего прокси: туннель на этом компьютере или балансировщик хостинга (внутренний адрес)."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def _client_ip(request: Request) -> str:
    """Адрес гостя. За туннелем и хостингом настоящий адрес в X-Forwarded-For: берём последний,
    его дописал наш прокси (первые гость может подделать). Без прокси заголовку не верим."""
    peer = request.client.host if request.client else "?"
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded and _from_proxy(peer):
        return forwarded.split(",")[-1].strip() or peer
    return peer


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


# --- страница --------------------------------------------------------------

def _static(name: str, media_type: str) -> FileResponse:
    response = FileResponse(STATIC / name, media_type=media_type)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/chat", include_in_schema=False)
def chat_page() -> FileResponse:
    return _static("chat.html", "text/html; charset=utf-8")


@router.get("/chat/static/chat.css", include_in_schema=False)
def chat_css() -> FileResponse:
    return _static("chat.css", "text/css; charset=utf-8")


@router.get("/chat/static/chat.js", include_in_schema=False)
def chat_js() -> FileResponse:
    return _static("chat.js", "text/javascript; charset=utf-8")


# Иконка сайта (из docs/app-icon.png): вкладка браузера и ярлык на телефоне, одна на все страницы
ICONS = {"favicon.ico": "image/x-icon", "favicon-32.png": "image/png", "apple-touch-icon.png": "image/png"}
ICON_LINKS = ('<link rel="icon" href="/favicon.ico" sizes="any">'
              '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">'
              '<link rel="apple-touch-icon" href="/apple-touch-icon.png">')


def _icon(name: str) -> FileResponse:
    return FileResponse(STATIC / name, media_type=ICONS[name], headers={"Cache-Control": "public, max-age=86400"})


@router.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return _icon("favicon.ico")


@router.get("/favicon-32.png", include_in_schema=False)
def favicon_png() -> FileResponse:
    return _icon("favicon-32.png")


@router.get("/apple-touch-icon.png", include_in_schema=False)
def apple_icon() -> FileResponse:
    return _icon("apple-touch-icon.png")


@router.get("/chat/static/onest.ttf", include_in_schema=False)
def chat_font() -> FileResponse:
    return FileResponse(FONT, media_type="font/ttf")


@router.get("/chat/api/config")
def config() -> dict:
    return {"greeting": t("ru", "start"), "examples": EXAMPLES, "max_length": engine.MAX_TEXT}


# --- сообщения -------------------------------------------------------------

class ChatIn(BaseModel):
    text: str = Field(default="", max_length=5000)
    id: str = Field(default="", max_length=64)


def _too_fast(lang: str = "ru") -> JSONResponse:
    return JSONResponse({"error": t(lang, "too_fast")}, status_code=429)


@router.post("/chat/api/message")
def message(body: ChatIn, request: Request, response: Response):
    sid, new = _session(request)
    if not per_ip.allow(_client_ip(request)) or not per_session.allow(sid):
        log.warning("Веб-чат: слишком часто, сессия %s", user_id(sid))
        return _too_fast()
    if new:
        _set_cookie(request, response, sid)
    uid = user_id(sid)
    msg_id = body.id if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", body.id or "") else secrets.token_hex(8)
    if not storage.first_time(f"web:{uid}:{msg_id}", "web"):
        return _no_store(JSONResponse({"reply": None, "duplicate": True}))
    reply = engine.handle_reply(IncomingMessage("web", msg_id, uid, body.text))
    _no_store(response)
    return _payload(reply)


def _payload(reply: engine.Reply) -> dict:
    # card: тот же чек структурой (что до чека, сам чек, вопрос после) — страница рисует карточку
    if not reply.text and not reply.receipt_url:      # бот молчит: разговор у менеджера
        return {"reply": None, "note": reply.note, "options": [], "links": []}
    return {"reply": reply.text, "receipt": reply.receipt_url, "card": reply.receipt,
            "options": [{"label": label, "text": text} for label, text in reply.options],
            "links": list(reply.links)}


VOICE_TYPES = {"audio/wav", "audio/x-wav", "audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/aac"}


@router.post("/chat/api/voice")
async def voice(request: Request, response: Response):
    """Голосовое из веб-чата: аудио в теле запроса. Не сохраняем: байты живут только до ответа."""
    sid, new = _session(request)
    if not per_ip.allow(_client_ip(request)) or not per_session.allow(sid) or not per_voice.allow(sid):
        return _too_fast()
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in VOICE_TYPES:
        return JSONResponse({"error": "Такой формат аудио не поддерживается."}, status_code=415)
    if int(request.headers.get("content-length") or 0) > speech.MAX_BYTES:
        return JSONResponse({"error": t("ru", "voice_too_long")}, status_code=413)
    audio = bytearray()
    async for chunk in request.stream():
        audio += chunk
        if len(audio) > speech.MAX_BYTES:
            return JSONResponse({"error": t("ru", "voice_too_long")}, status_code=413)
    if not audio:
        return JSONResponse({"error": t("ru", "voice_unclear")}, status_code=400)
    if new:
        _set_cookie(request, response, sid)
    uid = user_id(sid)
    raw_id = request.headers.get("x-message-id", "")
    msg_id = raw_id if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw_id) else secrets.token_hex(8)
    if not storage.first_time(f"web:{uid}:{msg_id}", "web"):
        return _no_store(JSONResponse({"reply": None, "duplicate": True}))
    msg = IncomingMessage("web", msg_id, uid, "", (Media("web:voice", kind, bytes(audio)),))
    del audio
    reply = await run_in_threadpool(engine.handle_reply, msg)
    _no_store(response)
    return _payload(reply)


@router.post("/chat/api/photo")
async def photo_upload(request: Request, response: Response):
    """Фото еды из веб-чата (кнопка со скрепкой): картинка в теле запроса, подпись в заголовке X-Caption.
    Не сохраняем: байты живут только до ответа. Тип проверяем по первым байтам файла, а не по заголовку."""
    sid, new = _session(request)
    if not per_ip.allow(_client_ip(request)) or not per_session.allow(sid) or not per_voice.allow(sid):
        return _too_fast()
    bad = JSONResponse({"error": t("ru", "photo_bad_file")}, status_code=415)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() not in photo.TYPES:
        return bad
    if int(request.headers.get("content-length") or 0) > photo.MAX_BYTES:
        return JSONResponse({"error": t("ru", "photo_too_big")}, status_code=413)
    image = bytearray()
    async for chunk in request.stream():
        image += chunk
        if len(image) > photo.MAX_BYTES:
            return JSONResponse({"error": t("ru", "photo_too_big")}, status_code=413)
    kind = photo.sniff(bytes(image[:16]))
    if kind is None:
        return bad                                   # «фото.jpg», а внутри не картинка
    if new:
        _set_cookie(request, response, sid)
    uid = user_id(sid)
    raw_id = request.headers.get("x-message-id", "")
    msg_id = raw_id if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw_id) else secrets.token_hex(8)
    if not storage.first_time(f"web:{uid}:{msg_id}", "web"):
        return _no_store(JSONResponse({"reply": None, "duplicate": True}))
    caption = " ".join(unquote(request.headers.get("x-caption", ""))[:engine.MAX_TEXT].split())
    msg = IncomingMessage("web", msg_id, uid, caption, (Media("web:photo", kind, bytes(image), kind="photo"),))
    del image
    reply = await run_in_threadpool(engine.handle_reply, msg)
    _no_store(response)
    return _payload(reply)


@router.get("/chat/api/updates")
def updates(request: Request):
    """Уведомления о статусе заказа (панель менеджера): страница спрашивает раз в несколько секунд."""
    sid, new = _session(request)
    if new or not per_poll.allow(sid):
        return _no_store(JSONResponse({"notices": []}))
    notices = orders.take_pending(user_id(sid))
    return _no_store(JSONResponse({"notices": [
        {"text": n.text, "receipt": n.image,
         "options": [{"label": label, "text": text} for label, text in n.options]} for n in notices]}))


@router.post("/chat/api/reset")
def reset(request: Request, response: Response) -> dict:
    """«Начать заново»: стираем текущий диалог. Профиль (если гость разрешил его запомнить)
    остаётся; всё целиком удаляет команда «забудь меня»."""
    sid, new = _session(request)
    if new:
        _set_cookie(request, response, sid)
    else:
        storage.delete_state(user_id(sid))
    _no_store(response)
    return {"greeting": t("ru", "start")}
