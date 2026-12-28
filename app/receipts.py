"""Чек после подтверждения заказа: картинка из receipt/receipt.py по секретной ссылке.

- Ссылка вида /receipt/<токен>.png, токен случайный (128 бит): чужой чек не угадать
  перебором, а номер заказа в ссылке не виден.
- Картинка рисуется из заказа, сохранённого для оператора (runtime.db), поэтому
  блюда, цены и итог на чеке те же, что в тексте бота и у оператора.
- Суммы и бесплатную доставку чек считает сам по порогам из delivery.py.
- Те же данные бот всегда пишет текстом: картинка может не дойти.
"""

from __future__ import annotations

import io
import logging
import re
import secrets
from functools import lru_cache

from fastapi import APIRouter, HTTPException, Response

from app import storage
from app.templates import items_text, t
from receipt import receipt

log = logging.getLogger("quatathon.receipt")
router = APIRouter()

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


def create(order_id: int) -> str:
    """Выдать секретную ссылку на чек заказа. Вызывается один раз при подтверждении."""
    token = secrets.token_urlsafe(16)
    storage.save_receipt(token, order_id)
    return token


def path(token: str) -> str:
    return f"/receipt/{token}.png"


def receipt_order(order_id: int, order: dict) -> dict:
    """Заказ из базы → данные для receipt.render()."""
    lang = order.get("lang", "ru")
    names = []
    for item in order["items"]:
        if item["restaurant"] not in names:
            names.append(item["restaurant"])
    if order["method"] == "delivery":
        address = f"{order['address']}, {t(lang, order['zone'])}"
        if order.get("address_extra"):
            address += f", {order['address_extra']}"      # для курьера: квартира, подъезд, этаж, домофон
    else:
        address = f"{order['restaurant']}, {order.get('branch') or ''}".strip(", ")
    notes = []
    if order.get("allergens"):
        notes.append(t(lang, "receipt_allergy", items=items_text(lang, order["allergens"])))
    if order.get("allergy_confirmed"):
        names = ", ".join(dict.fromkeys(f"«{x['name']}»" for x in order["allergy_confirmed"]))
        notes.append(t(lang, "receipt_allergy_ok", names=names))
    if order.get("vegetarian"):
        notes.append(t(lang, "receipt_veg"))
    return {
        "number": f"{order_id:04d}", "lang": lang, "people": order.get("people") or "—",
        "method": order["method"], "zone": order.get("zone") or "city",
        "time": order.get("time_text", ""), "address": address,
        "payment": t(lang, order["payment"]), "note": " ".join(notes), "demo": True,
        "restaurants": [{"name": r, "items": [{"name": i["name"], "price": i["price"], "qty": i["qty"]}
                                              for i in order["items"] if i["restaurant"] == r]}
                        for r in names],
    }


@lru_cache(maxsize=64)
def png(token: str) -> bytes | None:
    if not TOKEN_RE.match(token):
        return None
    order_id = storage.receipt_order_id(token)
    order = storage.get_order(order_id) if order_id else None
    if not order:
        return None
    buf = io.BytesIO()
    receipt.render(receipt_order(order_id, order), buf, format="PNG")
    return buf.getvalue()


@router.get("/receipt/{token}.png", include_in_schema=False)
def receipt_png(token: str) -> Response:
    data = png(token)
    if data is None:
        raise HTTPException(404, "Чек не найден")
    return Response(data, media_type="image/png", headers={
        "Cache-Control": "private, max-age=3600", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})
