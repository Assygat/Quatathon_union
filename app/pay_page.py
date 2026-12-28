"""Имитация оплаты /pay/<код> (CLAUDE.md 7.8). Настоящих платежей нет: правила хакатона их запрещают.

- Ссылку и QR гость получает, когда менеджер принял заказ с оплатой картой.
- На странице крупно «ИМИТАЦИЯ ОПЛАТЫ, деньги не списываются», сумма и кнопка «Оплатить».
  Полей для карты нет, названий и цветов банков нет.
- Сумма: блюда из базы плюс цена доставки из записи заказа (её ввёл менеджер).
- Оплатить можно один раз и только принятый заказ; отклонённый оплатить нельзя (orders.pay).
- Код ссылки случайный (16 байт). На странице нет адреса и других данных гостя.
- В настоящей версии здесь будет счёт ресторана через его банк.
"""

from __future__ import annotations

import io
import re

import segno
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from app import orders, storage
from app.channels.web import RateLimiter, _client_ip, _static

router = APIRouter()
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
limiter = RateLimiter(per_minute=30)


def _token(token: str) -> str:
    if not TOKEN_RE.match(token):
        raise HTTPException(404, "Ссылка не найдена")
    return token


def _view(row: dict) -> dict:
    order = storage.get_order(row["order_id"]) or {}
    return {
        "number": f"{row['order_id']:04d}", "restaurant": row["restaurant"], "status": row["status"],
        "items": [{"name": i["name"], "qty": i["qty"], "sum": i["price"] * i["qty"]} for i in order.get("items", [])],
        "total": order.get("total", 0), "fee": row["fee"], "to_pay": orders.to_pay(row, order),
        "paid": row["status"] not in (orders.NEW, orders.ACCEPTED, orders.REJECTED),
        "rejected": row["status"] == orders.REJECTED, "link": orders.pay_link(row),
    }


@router.get("/pay/{token}", include_in_schema=False)
def pay_page(token: str) -> FileResponse:
    _token(token)
    response = _static("pay.html", "text/html; charset=utf-8")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/pay-static/pay.css", include_in_schema=False)
def pay_css() -> FileResponse:
    return _static("pay.css", "text/css; charset=utf-8")


@router.get("/pay-static/pay.js", include_in_schema=False)
def pay_js() -> FileResponse:
    return _static("pay.js", "text/javascript; charset=utf-8")


@router.get("/api/pay/{token}")
def pay_info(token: str, request: Request):
    if not limiter.allow(_client_ip(request)):
        return JSONResponse({"error": "Слишком часто. Подождите минуту."}, status_code=429)
    row = orders.by_token(_token(token))
    if not row:
        return JSONResponse({"error": "Ссылка на оплату не найдена."}, status_code=404)
    response = JSONResponse(_view(row))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/api/pay/{token}")
def pay(token: str, request: Request):
    if not limiter.allow(_client_ip(request)):
        return JSONResponse({"error": "Слишком часто. Подождите минуту."}, status_code=429)
    try:
        row = orders.pay(_token(token))
    except orders.OrderError as e:
        return JSONResponse({"error": e.message, "code": e.code}, status_code=e.status)
    return JSONResponse(_view(row))


@router.get("/pay/{token}/qr.svg", include_in_schema=False)
def pay_qr(token: str, request: Request) -> Response:
    """QR со ссылкой на эту же страницу: открыть оплату на телефоне, если гость сидит за компьютером."""
    row = orders.by_token(_token(token))
    if not row or not row.get("pay_token"):
        raise HTTPException(404, "Ссылка не найдена")
    link = orders.pay_link(row)
    if not link.startswith("http"):          # PUBLIC_BASE_URL не задан (запуск на своём компьютере)
        link = str(request.base_url).rstrip("/") + link
    out = io.BytesIO()
    segno.make(link, error="m").save(out, kind="svg", scale=6, border=2, dark="#10262B", xmldecl=False)
    return Response(out.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
