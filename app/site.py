"""Сайт-меню /menu: все 763 позиции из базы, поиск и фильтры, часы работы и «открыто ли сейчас».

- Названия, цены, разделы и описания берутся только из базы (data/menu.db, собрана из JSON
  организаторов). Ничего не дописываем; фото блюд не используем: чужие брать нельзя.
- Состава полностью нет ни у одного блюда. Если описания нет или оно неточное
  (ask_operator), пишем «состав уточнит оператор».
- Фильтр «не содержит в описании» исключает блюда, где продукт назван в описании
  или обычно есть в соусе (теги menu-tags). Это не гарантия, и страница так и пишет.
- «Заказать» открывает чат с этим блюдом: /chat?dish=MK063. Текст сообщения
  строит сервер по id, поэтому по ссылке нельзя подсунуть гостю чужой текст.
"""

from __future__ import annotations

import gzip
import html
import json
import re
from datetime import datetime
from functools import lru_cache

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from app import db, hours, menu, menu_cart, reviews
from app.config import settings
from app.channels.web import CSP, STATIC
from app.rules import ALLERGEN_WORDS
from app.templates import money

router = APIRouter()

ALLERGENS = [a for a, _ in ALLERGEN_WORDS]
NO_INFO = "состав уточнит оператор"


def _static(name: str, media_type: str) -> FileResponse:
    response = FileResponse(STATIC / name, media_type=media_type)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# --- главная / по макету design/home.html --------------------------------------
# Рестораны, адреса, часы и пример общего стола берём из базы меню: на странице нет ни одной
# цены или часов «от руки». Имена в примере вымышленные, это подписано.

EXAMPLE = (("Айгерим", "Краб-крем ролл", 2), ("Данияр", "Сомян", 1), ("Алия", "Жареный рис с курицей", 1))
EXAMPLE_REST = "Wok Point"


def _split() -> str:
    dishes = {d.name: d for d in menu.all_dishes() if d.restaurant == EXAMPLE_REST}
    rows, total = [], 0
    for who, name, qty in EXAMPLE:
        d = dishes.get(name)
        if d is None:
            continue
        total += d.price * qty
        dish = html.escape(d.name) + (f" ×{qty}" if qty > 1 else "")
        rows.append(f'<div><span>{html.escape(who)}<small>{dish}</small></span><span>{money(d.price * qty)}</span></div>')
    if not rows:
        return ""
    return (f'<div class="split num" aria-label="Пример общего стола"><span class="note">Например, стол в {EXAMPLE_REST}:</span>'
            + "".join(rows) + f'<div class="t"><span>Весь стол</span><b>{money(total)}</b></div></div>')


def _places() -> str:
    cuisines = db.restaurant_cuisines()
    out = []
    for name in db.restaurant_names():
        branches = hours.branches_of(name)
        addresses = list(dict.fromkeys(b.address for b in branches))
        times = list(dict.fromkeys(b.hours_text().replace("-", "–") for b in branches))
        out.append(f'<li><a href="/menu"><b class="serif">{html.escape(name)}</b>'
                   f'<span>{html.escape(cuisines.get(name, ""))}</span><span>{html.escape("; ".join(addresses))}</span>'
                   f'<span class="num">{html.escape(" и ".join(times))}</span></a></li>')
    return "".join(out)


@lru_cache(maxsize=1)
def home_html() -> str:
    page = (STATIC / "home.html").read_text(encoding="utf-8")
    return page.replace("{{SPLIT}}", _split()).replace("{{PLACES}}", _places())


@router.get("/", include_in_schema=False)
def home() -> HTMLResponse:
    response = HTMLResponse(home_html())
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/home/static/home.css", include_in_schema=False)
def home_css() -> FileResponse:
    return _static("home.css", "text/css; charset=utf-8")


@router.get("/menu", include_in_schema=False)
def menu_page() -> FileResponse:
    return _static("menu.html", "text/html; charset=utf-8")


@router.get("/menu/static/menu.css", include_in_schema=False)
def menu_css() -> FileResponse:
    return _static("menu.css", "text/css; charset=utf-8")


@router.get("/menu/static/menu.js", include_in_schema=False)
def menu_js() -> FileResponse:
    return _static("menu.js", "text/javascript; charset=utf-8")


def dish_card(d: menu.Dish) -> dict:
    incomplete = not d.description.strip() or d.ask_operator
    return {
        "id": d.id, "name": d.name, "restaurant": d.restaurant, "category": d.category, "price": d.price,
        "portion": d.portion or "", "weight_g": d.weight_g, "description": d.description.strip(),
        "spice": d.spice, "spicy": d.spicy, "composition_note": NO_INFO if incomplete else "",
        "contains": [a for a in ALLERGENS if menu.blocked_by(d, allergens=(a,))],
    }


@lru_cache(maxsize=1)
def _dishes() -> tuple[dict, ...]:
    return tuple(dish_card(d) for d in menu.all_dishes())


def _when(dt: datetime, at: datetime) -> str:
    day = "сегодня" if dt.date() == at.date() else "завтра" if (dt.date() - at.date()).days == 1 else dt.strftime("%d.%m")
    return f"{day} в {dt.strftime('%H:%M')}"


def restaurants(at: datetime) -> list[dict]:
    cuisines = db.restaurant_cuisines()
    out = []
    for name in db.restaurant_names():
        branches = [{"address": b.address, "hours": b.hours_text(), "open": hours.is_open(b, at)}
                    for b in hours.branches_of(name)]
        slot = hours.earliest_slot(name, hours.PICKUP, at)
        out.append({
            "name": name, "cuisine": cuisines.get(name, ""), "branches": branches,
            "open": any(b["open"] for b in branches),
            "next_order": _when(slot.time.astimezone(hours.TZ), at) if slot else None,
            "kids_menu": menu.has_kids_menu(name),
            "reviews": [{"label": b["label"], "url": b["url"]} for b in reviews.buttons(name, "2ГИС", "Google Maps", short=True)],   # 2ГИС и Google Maps
        })
    return out


@lru_cache(maxsize=4)
def _data_body(at: datetime, wa_number: str) -> tuple[bytes, bytes]:
    """Данные меню на эту минуту: JSON и он же в gzip.

    Почти весь ответ (763 блюда, около 400 КБ) не меняется, а «открыто сейчас» меняется не чаще раза в минуту.
    Поэтому собираем и сжимаем один раз в минуту, а не на каждый запрос: на слабом сервере (0,1 CPU)
    это 0,18 с процессора на каждое открытие /menu. Содержимое то же, что отдал бы FastAPI.
    """
    body = json.dumps({
        "now": at.strftime("%H:%M"),
        "delivery_now": hours.delivery_open(at),
        "restaurants": restaurants(at),
        "dishes": list(_dishes()),
        "allergens": ALLERGENS,
        "wa_number": wa_number,   # пусто: «Отправить заказ» ведёт в веб-чат
    }, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return body, gzip.compress(body, 6)


@router.get("/menu/api/data")
def data(request: Request) -> Response:
    at = hours.now().astimezone(hours.TZ).replace(second=0, microsecond=0)
    body, packed = _data_body(at, settings().meta_display_number)
    if "gzip" in request.headers.get("accept-encoding", "").lower():
        # уже сжато: GZipMiddleware видит Content-Encoding и второй раз не сжимает
        return Response(packed, media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(body, media_type="application/json")


@router.get("/chat/api/dish/{dish_id}")
def order_text(dish_id: str) -> dict:
    """Текст для чата по кнопке «Заказать»: блюдо и ресторан из базы, а не из ссылки."""
    d = menu.get(dish_id.upper())
    if d is None:
        raise HTTPException(404, "Блюдо не найдено")
    return {"text": f"Хочу из меню: {d.name}, {d.restaurant} ({d.id})"}


def cart_lines(items: str) -> list[tuple[menu.Dish, int]]:
    """«MK068x1,MK091x2» → блюда из базы. Один ресторан, 1-20 штук, не больше 30 строк."""
    lines: list[tuple[menu.Dish, int]] = []
    for part in (items or "").split(",")[:menu_cart.MAX_LINES + 1]:
        m = re.fullmatch(r"\s*(MK\d{3})x(\d{1,2})\s*", part, re.I)
        d = menu.get(m.group(1).upper()) if m else None
        if d is None or not 1 <= int(m.group(2)) <= menu_cart.MAX_QTY:
            raise HTTPException(400, "Неверная корзина")
        lines.append((d, int(m.group(2))))
    if not lines or len(lines) > menu_cart.MAX_LINES or len({d.restaurant for d, _ in lines}) != 1:
        raise HTTPException(400, "В корзине должны быть блюда одного ресторана")
    return lines


@router.get("/chat/api/cart")
def cart_text(items: str = "", lang: str = "ru") -> dict:
    """Текст корзины для чата и WhatsApp строит сервер: названия из базы, цен в тексте нет."""
    lines = cart_lines(items)
    return {"text": menu_cart.cart_text(lines, "kk" if lang == "kk" else "ru"),
            "total": sum(d.price * q for d, q in lines)}
