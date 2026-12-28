"""Страница «Общего стола» /table/<код> и её API.

Страница открывается по ссылке без входа. Секреты не попадают в адрес запроса:
- секрет участника выдаёт сервер при входе, страница хранит его в браузере и шлёт в заголовке X-Member;
- секрет организатора приходит в личной ссылке после «#key=» (часть после # браузер серверу не отправляет),
  страница переносит его в браузер и шлёт в заголовке X-Owner.
Все суммы и цены считает app/table.py по базе меню; страница только показывает.
Обновление: страница сама спрашивает состояние раз в 3 секунды.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from app import table
from app.channels.web import CSP, STATIC, RateLimiter, _client_ip

router = APIRouter()
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{10,40}$")
# Опрос раз в 3 секунды = 20 запросов в минуту на человека. Основной лимит — по секрету участника
# (у каждого свой), по адресу — высокий: 20 человек за одним Wi-Fi не должны мешать друг другу.
per_member = RateLimiter(per_minute=90)
per_ip = RateLimiter(per_minute=1500)


def _static(name: str, media_type: str) -> FileResponse:
    response = FileResponse(STATIC / name, media_type=media_type)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"      # код стола не уходит на чужие сайты
    response.headers["Cache-Control"] = "no-store"
    return response


def _check(code: str, request: Request, secret: str | None = None) -> None:
    if not CODE_RE.match(code):
        raise HTTPException(404, "Стол не найден")
    if not per_ip.allow(_client_ip(request)) or (secret and not per_member.allow(f"{code}:{secret[:64]}")):
        raise HTTPException(429, "Слишком часто, подождите немного")


def _error(e: table.TableError) -> JSONResponse:
    return JSONResponse({"error": e.code, "message": e.message, **e.extra}, status_code=e.status)


@router.get("/table/{code}", include_in_schema=False)
def page(code: str) -> FileResponse:
    if not CODE_RE.match(code):
        raise HTTPException(404, "Стол не найден")
    return _static("table.html", "text/html; charset=utf-8")


@router.get("/table-static/table.css", include_in_schema=False)
def css() -> FileResponse:
    return _static("table.css", "text/css; charset=utf-8")


@router.get("/table-static/table.js", include_in_schema=False)
def js() -> FileResponse:
    return _static("table.js", "text/javascript; charset=utf-8")


@router.get("/api/table/{code}")
def state(code: str, request: Request, x_member: str | None = Header(None), x_owner: str | None = Header(None)):
    _check(code, request, x_member or x_owner)
    try:
        return table.view(code, x_member, x_owner)
    except table.TableError as e:
        return _error(e)


@router.get("/api/table/{code}/menu")
def table_menu(code: str, request: Request, x_member: str | None = Header(None)):
    _check(code, request, x_member)
    try:
        return {"dishes": table.menu_for(code, x_member)}
    except table.TableError as e:
        return _error(e)


class JoinIn(BaseModel):
    name: str = Field(max_length=60)
    restrictions: str = Field("", max_length=200)


@router.post("/api/table/{code}/join")
def join(code: str, body: JoinIn, request: Request, x_owner: str | None = Header(None)):
    _check(code, request, x_owner)
    try:
        return table.join(code, body.name, body.restrictions, x_owner)
    except table.TableError as e:
        return _error(e)


class ItemIn(BaseModel):
    dish_id: str = Field(max_length=10)
    qty: int = Field(1, ge=1, le=table.MAX_QTY)
    over: bool = False          # «превысить бюджет» — только организатор
    allergy_ok: bool = False    # «Да, добавить» на вопрос про свой аллерген


@router.post("/api/table/{code}/items")
def add_item(code: str, body: ItemIn, request: Request, x_member: str | None = Header(None),
             x_owner: str | None = Header(None)):
    _check(code, request, x_member or x_owner)
    try:
        return table.add(code, x_member or "", body.dish_id, body.qty, x_owner, body.over, body.allergy_ok)
    except table.TableError as e:
        return _error(e)


@router.post("/api/table/{code}/items/{item_id}/delete")
def delete_item(code: str, item_id: int, request: Request, x_member: str | None = Header(None),
                x_owner: str | None = Header(None)):
    _check(code, request, x_member or x_owner)
    try:
        table.remove(code, x_member or "", item_id, x_owner)
        return {"ok": True}
    except table.TableError as e:
        return _error(e)


@router.post("/api/table/{code}/pick")
def pick(code: str, request: Request, x_member: str | None = Header(None)):
    _check(code, request, x_member)
    try:
        return table.pick_for(code, x_member or "")
    except table.TableError as e:
        return _error(e)


@router.post("/api/table/{code}/close")
def close(code: str, request: Request, x_owner: str | None = Header(None)):
    _check(code, request, x_owner)
    try:
        table.close(code, x_owner or "")
        return {"ok": True}
    except table.TableError as e:
        return _error(e)
