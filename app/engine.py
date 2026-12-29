"""Движок диалога: весь путь от приветствия до передачи заказа оператору.

Движок получает IncomingMessage и возвращает текст ответа. О каналах он не знает.
Сообщения одного гостя проходят строго по очереди, состояние лежит в runtime.db.

Пока без ИИ: фразы разбирает rules.py. Всё, что видит гость про еду и деньги,
считает код: ресторан и набор (planner), допродажа (upsell), время (hours),
доставка (delivery). Цены и названия берутся только из базы меню.

Путь заказа (state.status):
  new       → собираем бюджет, людей, кухню (1-2 уточнения);
  proposed  → показали набор, спросили «доставка или самовывоз»;
  details   → одним сообщением спросили адрес, зону, время и оплату;
  confirm   → показали итог, ждём «да»;
  done      → заказ в базе и у оператора.
Бюджет, люди, ресторан, кухня, острое меняются в любой момент: набор
пересобирается, остальные поля (адрес, время, оплата) сохраняются.
"""

from __future__ import annotations

import logging
import re
import zlib
from urllib.parse import quote
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta

from app import (talk, card, db, delivery, diets, guard, hours, table, table_chat, llm, menu, orders, planner, profile,
                 photo, receipts, reviews, rules, speech, storage, upsell, userqueue, wants)
from app.config import settings
from app.channels.base import IncomingMessage
from app.delivery import CITY, SUBURB
from app.hours import DELIVERY, PICKUP
from app.menu import Dish
from app.rules import Parsed, TimeReq
from app.state import DialogState
from app.config import settings
from app.templates import items_text, money, option, t
from app.text import norm

log = logging.getLogger("quatathon.engine")

NO_TEXT = t("ru", "no_text")
DEFAULT_PER_PERSON = 4000          # если гость так и не назвал бюджет
SOON = timedelta(minutes=75)       # ресторан «доступен сейчас», если заказ будет готов в течение 75 минут
LOOKUP_LIMIT = 5
MAX_TEXT = 500                     # длиннее не разбираем: защита от мусора и от трат на ИИ

OPEN_QUESTION = re.compile(r"кто (сейчас )?(открыт|работает)|что (сейчас )?(открыто|работает)|часы работы|"
                           r"до скольки|во сколько (открыва|закрыва)|\bашык\b|жумыс уакыт")
ADDRESS_MARK = rules.ADDRESS_MARK
ADDRESS_NOISE = re.compile(r"\b(наличн\w*|картой|карта|каспи|kaspi|по городу|за город\w*|доставк\w*|"
                           r"самовывоз|адрес\w*:?)\b", re.IGNORECASE)


# --- мелкие помощники ------------------------------------------------------

def _lines(cart: list[list]) -> list[tuple[Dish, int]]:
    return [(menu.get(i), q) for i, q in cart if menu.get(i)]


def _total(cart: list[list]) -> int:
    return sum(d.price * q for d, q in _lines(cart))


def _restaurant_of(cart: list[list]) -> str | None:
    lines = _lines(cart)
    return lines[0][0].restaurant if lines else None


def _address(restaurant: str) -> str:
    seen = []
    for b in hours.branches_of(restaurant):
        if b.address not in seen:
            seen.append(b.address)
    return " и ".join(seen)


def _when(dt: datetime, at: datetime, lang: str) -> str:
    dt, at = dt.astimezone(hours.TZ), at.astimezone(hours.TZ)
    hm = dt.strftime("%H:%M")
    if dt.date() == at.date():
        return t(lang, "today", time=hm)
    if dt.date() == (at + timedelta(days=1)).date():
        return t(lang, "tomorrow", time=hm)
    return dt.strftime("%d.%m %H:%M")


def _fmt_lines(lines: list[tuple[Dish, int]]) -> str:
    out = []
    for d, q in lines:
        if q > 1:
            out.append(f"- {d.name}: {q} × {money(d.price)} = {money(d.price * q)}")
        else:
            out.append(f"- {d.name} - {money(d.price)}")
    return "\n".join(out)


def _join(*parts) -> str:
    return "\n".join(p for p in parts if p)


def _blocks(*parts) -> str:
    """Блоки ответа (фраза, чек, вопрос) через пустую строку: так чек читается за секунду."""
    return "\n\n".join(p for p in parts if p)


def _order_restrictions(state: DialogState) -> dict:
    """Ограничения, которые гость назвал в этом заказе (без профиля)."""
    return profile.clean({"allergens": state.allergens, "avoid": state.avoid, "vegetarian": state.vegetarian,
                          "no_spicy": state.spicy_ok is False, "diet_table": state.diet_table})


def _restrictions(state: DialogState) -> dict:
    """Заказ + сохранённый профиль: так подбираем. «Можно острое» в заказе перебивает вкус из профиля,
    но не медицинский стол."""
    saved = profile.clean(state.profile)
    both = profile.merge(saved, _order_restrictions(state))
    tables = (saved["diet_table"], state.diet_table)
    both["no_spicy"] = state.spicy_ok is False or any(n in profile.SPICY_TABLES for n in tables if n) \
        or (saved["no_spicy"] and state.spicy_ok is not True)
    return both


def _diet(state: DialogState) -> tuple[tuple[int, ...], bool]:
    """Столы для подбора: из заказа или профиля. Номер неизвестен («гастрит», «не знаю») — мягкие блюда
    (likely сразу для №1 и №5). Второе значение: только likely."""
    table = state.diet_table or profile.clean(state.profile)["diet_table"]
    unknown = state.diet_unknown and not diets.known(table)
    return diets.tables_of(table, unknown), unknown


def _filters(state: DialogState) -> dict:
    r = _restrictions(state)
    tables, strict = _diet(state)
    return dict(no_spicy=r["no_spicy"], allergens=tuple(r["allergens"]), avoid=tuple(r["avoid"]),
                vegetarian=r["vegetarian"], diet=tables, diet_strict=strict)


def _who_q(state: DialogState) -> str:
    """«…номер стола для второго гостя?»: если стол не у того, кто пишет."""
    return t(state.lang, "who_q_other") if state.who.get("diet") == "other" else ""


def _diet_step(state: DialogState, p: Parsed, text: str) -> bool:
    """Стол №N, «гастрит» без номера, ответ на «Врач назвал номер стола?». True — набор пересобрать.
    Номер стола бот сам не выбирает: его назначает врач."""
    before = (state.diet_table, state.diet_unknown)
    waiting, state.diet_question = state.diet_question, False
    if p.who:
        state.who = {**state.who, **p.who}
    table = p.diet_table
    m = re.fullmatch(r"\s*№?\s*(\d{1,2})\s*", text)
    if table is None and waiting and m and diets.known(int(m.group(1))):
        table = int(m.group(1))                  # «Врач назвал номер?» — «5»
    if table:
        state.diet_table, state.diet_unknown = table, False
        if table in profile.SPICY_TABLES:
            p.spicy_ok = False
        if table == 9:
            state.upsell_declined = True   # допродажа — это напитки и гарниры, при столе №9 не предлагаем
    elif waiting and diets.says_unknown(norm(text)):
        state.diet_unknown = True
    elif p.illness and not _diet(state)[0] and "diet_table" not in state.asked:
        state.asked.append("diet_table")         # спрашиваем один раз; ответ необязателен
        state.diet_question = True
    return (state.diet_table, state.diet_unknown) != before


def _profile_reminder(state: DialogState) -> str:
    if profile.is_empty(state.profile):
        return ""
    return t(state.lang, "profile_reminder", items=profile.describe(state.profile, state.lang))


def _slot_text(state: DialogState, restaurant: str, method: str, at: datetime) -> str:
    slot = hours.earliest_slot(restaurant, method, at)
    return _when(slot.time, at, state.lang) if slot else "—"


def _soon(restaurant: str, method: str, at: datetime) -> bool:
    slot = hours.earliest_slot(restaurant, method, at)
    return slot is not None and slot.time - at <= SOON


def _resolve_time(req: TimeReq, at: datetime) -> datetime | None:
    """Время из фразы гостя. None значит «как можно скорее»."""
    at = at.astimezone(hours.TZ)
    if req.kind == "asap":
        return None
    if req.kind == "in":
        return at + timedelta(minutes=req.minutes)
    dt = at.replace(hour=req.hour, minute=req.minute, second=0, microsecond=0)
    if req.tomorrow:
        dt += timedelta(days=1)
    elif dt < at - timedelta(minutes=30):
        dt += timedelta(days=1)   # в 23:30 «к 9:00» значит завтра утром
    return dt


def _reset(state: DialogState) -> None:
    fresh = DialogState(lang=state.lang, turns=state.turns)
    state.__dict__.update(fresh.__dict__)


KEEP_LIMITS = ("allergens", "avoid", "vegetarian", "kids", "diet_table", "diet_unknown", "who", "spicy_ok",
               "profile", "profile_loaded", "table_code", "ai_tokens", "operator_noted")


def _fresh_order(state: DialogState) -> None:
    """Новая корзина с сайта-меню вместо прежней: заказ с нуля, ограничения гостя остаются."""
    kept = {k: getattr(state, k) for k in KEEP_LIMITS}
    _reset(state)
    state.__dict__.update(kept)


# --- разбор адреса, зоны, времени и оплаты ---------------------------------

def _segments(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[,;\n]+", text) if s.strip()]


def _scan(text: str) -> dict:
    """Что гость написал про получение: время, оплата, зона, адрес, «да/нет».
    Сообщение режем по запятым: «Абая 10, по городу, к 19:00, наличные, да»."""
    found = {"time": None, "payment": None, "zone": None, "address": [], "answers": [], "choice": None,
             "rest": [], "address_raw": []}
    for seg in _segments(text):
        sp = rules.parse(seg)
        if sp.people or sp.budget or sp.portions or (sp.items and not ADDRESS_MARK.search(norm(seg))):
            found["rest"].append(seg)       # «айс-ти 2 шт» — блюдо, а не адрес
            continue
        consumed = False
        rest = norm(seg)
        if sp.time:
            found["time"] = sp.time
            rest = rules._time(rest)[1]
            consumed = True
        if sp.payment:
            found["payment"] = sp.payment
            consumed = True
        zone = delivery.stated_zone(seg)
        if zone:
            found["zone"] = zone
            consumed = True
        if sp.choice is not None:
            found["choice"] = sp.choice
            consumed = True
        rest_clean = ADDRESS_NOISE.sub(" ", rest).strip()
        if (re.search(r"\d", rest_clean) and re.search(r"[а-яa-z]", rest_clean)) or ADDRESS_MARK.search(rest_clean):
            address = seg if not sp.time else rest_clean
            found["address"].append(ADDRESS_NOISE.sub(" ", address).strip(" .-"))
            found["address_raw"].append(seg)
            continue
        if sp.yes is not None and len(rest.split()) <= 3:
            found["answers"].append(sp.yes)
            consumed = True
        if not consumed:
            found["rest"].append(seg)
    return found


def _has_details(found: dict) -> bool:
    return any((found["time"], found["payment"], found["zone"], found["address"]))


# --- ответы, которые не зависят от этапа -----------------------------------

def _open_now(lang: str, at: datetime) -> str:
    opened = hours.open_now(at)
    if not opened:
        best = None
        for r in db.restaurant_names():
            slot = hours.earliest_slot(r, PICKUP, at)
            if slot and (best is None or slot.time < best[1].time):
                best = (r, slot)
        if best is None:
            return t(lang, "nobody_open_plain")
        return t(lang, "nobody_open", first=best[0], time=_when(best[1].time, at, lang))
    names = ", ".join(f"{r} ({', '.join(b.hours_text() for b in bs)})" for r, bs in opened.items())
    ready = [r for r in opened if _soon(r, PICKUP, at)]
    parts = [t(lang, "open_now", names=names)]
    if ready:
        parts.append(t(lang, "can_order", names=", ".join(ready)))
    else:
        parts.append(t(lang, "closing_soon"))
    if not hours.delivery_open(at + timedelta(minutes=60)):
        parts.append(t(lang, "delivery_closed"))
    return _join(*parts)


# --- блюда, которые гость назвал сам (app/wants.py) -----------------------------

def _wanted(state: DialogState) -> list[dict]:
    """Названные блюда, которые уже найдены в базе."""
    return [i for i in state.want if i.get("id") and menu.get(i["id"])]


def _label(d: Dish) -> str:
    return f"{d.name}, {d.restaurant}"


def _item_rest(item: dict) -> str | None:
    d = menu.get(item["id"]) if item.get("id") else None
    return d.restaurant if d else item.get("rest")


def _dish_lines(dishes: list[Dish], numbered: bool = False) -> str:
    return "\n".join(f"{f'{n} ' if numbered else ''}- {_label(d)} - {money(d.price)}" for n, d in enumerate(dishes, 1))


def _names(dishes, lang: str = "ru", limit: int = 4) -> str:
    """«Пицца», «Пицца пепперони» и ещё 19: длинный список в WhatsApp никто не дочитает."""
    unique = list(dict.fromkeys(d.name for d in dishes))
    text = ", ".join(f"«{n}»" for n in unique[:limit])
    return text + (" " + t(lang, "and_more", n=len(unique) - limit) if len(unique) > limit else "")


def _want_sig(state: DialogState) -> tuple:
    return tuple((i.get("key"), i.get("id"), i.get("qty"), i.get("rest"), tuple(i.get("words") or ()))
                 for i in state.want)


ADD_MORE = re.compile(r"(?<![а-яa-z])(?:ещ[её]|добав\w*|плюс|тоже|также|и|тагы|кос\w*|жане)(?![а-яa-z])")


def _swap_same(state: DialogState, p: Parsed) -> bool:
    """«Маргарита» после пиццы пепперони: меняем выбранную пиццу, а не добавляем вторую.
    «И маргариту», «ещё маргариту» — это добавить."""
    if len(p.items) != 1 or ADD_MORE.search(norm(p.text)) or not state.want:
        return False
    new = p.items[0]
    old = next((i for i in state.want if wants.same_kind(new, i)), None)
    if old is None:
        return False
    item = dict(new)
    item["qty"] = new.get("qty") or old.get("qty")
    d = menu.get(old.get("id") or old.get("pending") or "")
    where = d.restaurant if d else old.get("rest")
    if not item.get("rest") and where and any(x.restaurant == where for x in wants.matches(item)):
        item["rest"] = where              # маргарита там же, где была пепперони
    state.want[state.want.index(old)] = item
    return True


def _merge_items(state: DialogState, p: Parsed) -> None:
    """Названные блюда копятся до конца заказа; убираем только то, от чего гость отказался сам."""
    for key in p.remove:
        state.want = [i for i in state.want if i.get("key") != key and key not in i.get("also", [])]
    if _swap_same(state, p):
        return
    more = bool(re.search(r"(?<![а-яa-z])(?:ещ[её]|добав\w*|плюс|тагы|кос|косыныз|косып)(?![а-яa-z])", norm(p.text)))
    for new in p.items:
        if new.get("exact"):
            same = next((i for i in state.want if i.get("exact") == new["exact"]
                         or (i.get("id") or i.get("pending")) in new["exact"]), None)
        elif new.get("id"):
            same = next((i for i in state.want if i.get("id") == new["id"]), None)
        else:
            same = next((i for i in state.want if new.get("key") and i.get("key") == new["key"]), None)
            if same is None and new.get("key"):
                # «2 пиццы маргарита» после выбранной «Пиццы «Маргарита»»: то же блюдо, а не вторая строка
                ids = {d.id for d in wants.matches(new)}
                same = next((i for i in state.want if i.get("id") and i["id"] in ids), None)
        if same is None:
            state.want.append(dict(new))
            continue
        if (new.get("words") and new["words"] != same.get("words")) or (new.get("rest") and new["rest"] != same.get("rest")):
            same.update(words=new.get("words") or same.get("words", []), rest=new.get("rest") or same.get("rest"),
                        said=new.get("said") or same.get("said"), id=new.get("id"))
        if new.get("qty"):
            # «ещё 2 пиццы» к трём пиццам — пять; «2 пиццы» в ответ на «Сколько порций?» — две
            same["qty"] = new["qty"] + same["qty"] if more and same.get("qty") else new["qty"]


def _choose_restaurant(state: DialogState, r: str) -> None:
    keep, later = [], []
    for i in state.want:
        (later if (_item_rest(i) or r) != r else keep).append(i)
    state.want = keep
    state.later = [f"{i['said']} ({_item_rest(i)})" for i in later]
    state.restaurant, state.choosing = r, None
    if state.cuisine and r not in menu.restaurants_for(state.cuisine):
        state.cuisine = None


def _unknown(d: Dish) -> bool:
    """Состав неизвестен: описания нет или оно неточное (ask_operator)."""
    return d.ask_operator or not (d.description or "").strip()


def _skipped(state: DialogState, ids: list[str]) -> str:
    dishes = [menu.get(i) for i in ids if menu.get(i)]
    if len(dishes) == 1:
        return t(state.lang, "allergy_skipped", name=dishes[0].name)
    return t(state.lang, "allergy_skipped_many")


# «аллергия на рыбу»: винительный падеж там, где он отличается от названия аллергена
ON_ALLERGEN = {"рыба": "рыбу", "соя": "сою"}

# Ответ на «Точно добавить?» (блюдо с аллергеном гостя). Кнопки: «Без него», «Заменить похожим», «Да, добавить».
ALLERGY_SIMILAR = re.compile(r"замен|похож|ауыстыр|уксас")
ALLERGY_NO = re.compile(r"^\s*(?:нет|неа|не надо|не нужно|не хочу|жок|no)\b|\bбез\s+(?:него|нее|них|этого|этих)\b|"
                        r"\bне\s+добавля|онсыз|оларсыз|керек емес|\bубер")
ALLERGY_YES = re.compile(r"^\s*(?:да|ага|иа|ия|иэ|yes)\b|\bдобав|\bкосу\b|\bкосыныз\b|\bвсе равно\b|\bбарибир\b")
NOT_CONSENT = re.compile(r"подход|верно|устраива|дурыс|унайды|\bнорм")   # «Подходит», «всё верно» — не согласие


def _similar(state: DialogState, d: Dish) -> Dish | None:
    """«Заменить похожим»: тот же ресторан и раздел, аллерген гостя в описании не назван, состав известен,
    цена ближе всего; сначала то же слово в начале названия («Салат …» вместо «Салат …»)."""
    f = {**_filters(state), "diet": (), "diet_strict": False}
    taken = {i.get("id") for i in state.want}
    first = norm(d.name).split()[0]
    pool = [x for x in menu.all_dishes() if x.restaurant == d.restaurant and x.course == d.course
            and x.id != d.id and x.id not in taken and not _unknown(x) and not wants.why_not(x, **f)]
    return min(pool, key=lambda x: (norm(x.name).split()[0] != first, abs(x.price - d.price), x.id), default=None)


def _allergy_answer(state: DialogState, ch: dict, said: str, p: Parsed, notes: list[str]) -> bool:
    """Согласие только явным «да» и только на блюда из вопроса; «Подходит» согласием не считается."""
    items = [i for i in state.want if i.get("pending") in ch["ids"]]
    if not items:
        state.choosing = None
        return False
    lang = state.lang
    if ALLERGY_SIMILAR.search(said):
        for item in items:
            old = menu.get(item.pop("pending"))
            new = _similar(state, old)
            if new is None:
                state.want.remove(item)
                notes.append(t(lang, "allergy_no_similar", restaurant=old.restaurant, name=old.name))
                continue
            item.update(id=new.id, said=new.name, exact=[new.id], rest=new.restaurant)
            notes.append(t(lang, "allergy_replaced", old=old.name, new=new.name))
    elif ALLERGY_NO.search(said) or p.yes is False:
        for item in items:
            state.want.remove(item)
        notes.append(_skipped(state, [i["pending"] for i in items]))
    elif ALLERGY_YES.search(said) and not NOT_CONSENT.search(said):
        for item in items:
            item["id"], item["allergy_ok"] = item.pop("pending"), True
    elif NOT_CONSENT.search(said) or p.yes is True:
        # вопрос повторится ниже: блюдо ждёт явного ответа. Две формулировки по очереди — одинаковый ответ подряд запрещён
        again = any(i.get("nudged") for i in items)
        for item in items:
            item["nudged"] = not again
        notes.append(t(lang, "allergy_need_yes_again" if again else "allergy_need_yes"))
    else:
        return False
    state.choosing = None
    return True


def _answer_choice(state: DialogState, text: str, p: Parsed, notes: list[str] | None = None) -> bool:
    """Гость ответил на вопрос с вариантами: номер, кнопка или часть названия."""
    ch = state.choosing
    if not ch:
        return False
    said = norm(text)
    if ch["kind"] == "allergy":
        return _allergy_answer(state, ch, said, p, notes if notes is not None else [])
    if ch["kind"] == "restaurant":
        rests = ch["rests"]
        r = next((x for x in rests if norm(x) == said), None) or (p.restaurant if p.restaurant in rests else None)
        if r is None and p.choice and 1 <= p.choice <= len(rests):
            r = rests[p.choice - 1]
        if r is None:
            return False
        _choose_restaurant(state, r)
        return True
    ids = [i for i in ch["ids"] if menu.get(i)]
    picked = next((i for i in ids if said in (norm(_label(menu.get(i))), norm(menu.get(i).name))), None)
    if picked is None and p.choice and 1 <= p.choice <= len(ids):
        picked = ids[p.choice - 1]
    if picked is None and len(ids) == 1 and (p.yes is True or THIS_ONE.search(said)):
        picked = ids[0]                    # «Да, это то»: вариант один
    price = PRICE_SAID.search(said)
    if picked is None and price and int(price.group(1).replace(" ", "")) >= 100:
        # «которая стоит 4990»: выбор по цене, сначала в списке, потом среди всех вариантов этого блюда
        value = int(price.group(1).replace(" ", ""))
        idx = ch.get("idx", -1)
        item = state.want[idx] if 0 <= idx < len(state.want) else None
        hits = [i for i in ids if menu.get(i).price == value]
        if not hits and item is not None:
            hits = [d.id for d in wants.find(item, item.get("rest"), _filters(state)).allowed if d.price == value]
        if len(hits) == 1:
            picked = hits[0]
        elif item is not None:
            if hits:
                item["exact"] = hits       # 3 190 ₸ стоят две пиццы: спросим только из них
            elif notes is not None:
                notes.append(t(state.lang, "choice_no_price", price=money(value)))
            state.choosing = None
            return True
    if picked is None:                     # «чайханский»: часть названия
        words = [wants._stem(w) for w in re.findall(r"[а-яa-z]{4,}", said) if w not in wants.STOP]
        hits = [i for i in ids if words and all(w in norm(menu.get(i).name) for w in words)]
        picked = hits[0] if len(hits) == 1 else None
    if picked is None:
        return False
    idx = ch.get("idx", -1)
    if 0 <= idx < len(state.want):
        state.want[idx]["id"] = picked
    state.choosing = None
    return True


THIS_ONE = re.compile(r"\bэто то\b|\bто самое\b|\bбери\b|\bдавай\b|\bсол\b|\bиа\b")
PRICE_SAID = re.compile(r"(?<!\d)(?<!\d )(\d{1,2} ?\d{3}|\d{3})(?!\d)")


def _auto_choice(state: DialogState, notes: list[str]) -> None:
    """Гость не выбрал из списка, а написал другое: берём первый вариант и честно говорим об этом."""
    if state.choosing.get("photo"):     # варианты по фото: гость написал другое — фото забываем, первый не берём
        _drop_photo(state)
        return
    ch, state.choosing = state.choosing, None
    if ch["kind"] == "allergy":     # не ответил на «Точно добавить?»: без согласия не добавляем и говорим об этом
        dropped = [i for i in state.want if i.get("pending") in ch["ids"]]
        for item in dropped:
            state.want.remove(item)
        if dropped:
            notes.append(_skipped(state, [i["pending"] for i in dropped]))
        return
    if ch["kind"] == "restaurant":
        _choose_restaurant(state, ch["rests"][0])
        notes.append(t(state.lang, "start_with", restaurant=ch["rests"][0]))
        return
    d = next((menu.get(i) for i in ch["ids"] if menu.get(i)), None)
    idx = ch.get("idx", -1)
    if d and 0 <= idx < len(state.want):
        state.want[idx]["id"] = d.id
        notes.append(t(state.lang, "want_auto", name=d.name, restaurant=d.restaurant))


# Похожие блюда, уже показанные в этом ответе: «гнездо глухаря» и «салат огурчики» не повторяют «Салат чобан»
_ALT_SHOWN: ContextVar[set[str] | None] = ContextVar("alt_shown", default=None)


def _missing_item(state: DialogState, item: dict, scope: str | None, found: wants.Found) -> list[str]:
    """Блюда нет (или оно не подходит под ограничения): честно говорим и предлагаем замену из базы."""
    lang, what = state.lang, item["said"]
    if found.blocked:
        dishes = [d for d, _ in found.blocked]
        reasons = list(dict.fromkeys(r for _, why in found.blocked for r in why))
        return [t(lang, "want_allergy", names=_names(dishes, lang), items=", ".join(reasons))]
    storage.log_not_found(what, f"нет в {scope}" if scope else "нет в меню")
    nowhere = not wants.matches(item, with_words=False)      # «гнездо глухаря»: нет ни в одном ресторане
    out = [t(lang, "dish_missing", restaurant=scope, what=what) if scope and not nowhere
           else t(lang, "dish_missing_anywhere", what=what)]
    if found.instead and wants.is_side(item):
        # «плов и чай»: две строки — «Чая в AFSONA нет. Есть компот и айс-ти по 1 090 ₸.»
        similar = wants.SIMILAR.get(item.get("key") or "")
        alike = [d for d in found.instead if similar and re.search(similar, norm(d.name))] or found.instead
        kinds = list(dict.fromkeys(wants.kind_word(d.name) for d in alike))[:3]
        prices = sorted({d.price for d in alike})
        price = t(lang, "by_price" if len(prices) == 1 else "from_price", price=money(prices[0]))
        name = wants.GENITIVE.get(item.get("key") or "", f"«{what}»") if lang == "ru" else f"«{what}»"
        return [t(lang, "side_missing", what=name[0].upper() + name[1:], restaurant=scope),
                t(lang, "side_instead", names=" и ".join(kinds), price=price)]
    if found.instead:
        out += [t(lang, "dish_instead", restaurant=scope), _dish_lines(found.instead), t(lang, "dish_pick_next")]
        where = list(dict.fromkeys(d.restaurant for d in found.elsewhere))[:3]
        if where:
            out.append(t(lang, "want_elsewhere", what=what, names=", ".join(where)))
    elif found.elsewhere:
        shown = _ALT_SHOWN.get()
        if shown is None:
            shown = set()
            _ALT_SHOWN.set(shown)
        # первый список до 3 блюд, следующие только новые и всего не больше 4: ответ короче 1000 знаков
        alts = [d for d in found.elsewhere if d.id not in shown][:min(2, 4 - len(shown)) if shown else 3]
        shown.update(d.id for d in alts)
        if alts:
            out += [t(lang, "dish_alternatives"), _dish_lines(alts)]
    return out


def _resolve_wants(state: DialogState, at: datetime) -> tuple[list[str], str | None]:
    """Ищем названные блюда в базе. Возвращает заметки для ответа и вопрос (выбор варианта
    или ресторана), если без ответа гостя дальше нельзя."""
    lang = state.lang
    _ALT_SHOWN.set(set())
    # Названное гостем блюдо стол не убирает: о нём предупреждаем в чеке. Аллергия убирает всегда.
    f = {**_filters(state), "diet": (), "diet_strict": False}
    notes: list[str] = []
    later: list[str] = []      # блюда из другого ресторана: «закажем следующим заказом» одной строкой
    _drop_unfit(state, f, notes)         # новые ограничения могли закрыть уже выбранное блюдо

    # 1. «торт из NAN»: ресторан назван, а блюда в нём нет
    for item in [i for i in state.want if not i.get("id") and i.get("rest") and not i.get("exact")
                 and not i.get("pending")]:
        found = wants.find(item, item["rest"], f)
        if not found.allowed and not found.blocked:
            others = [i for i in state.want if i is not item and _item_rest(i) and _item_rest(i) != item["rest"]]
            same = {d.id for d in wants.matches(item)}
            elsewhere = [d for d in found.elsewhere if d.id in same]
            if elsewhere and not others and not wants.is_side(item):
                # «пепперони из Taksim»: «В Taksim пепперони нет. Есть в других:» и кнопки «ресторан · цена»
                storage.log_not_found(item["said"], f"нет в {item['rest']}")
                choices = elsewhere[:LOOKUP_LIMIT]
                if state.restaurant == item["rest"] and not [i for i in state.want if i is not item]:
                    state.restaurant = None
                missing_in, item["rest"] = item["rest"], None
                state.choosing = {"kind": "dish", "idx": state.want.index(item), "ids": [d.id for d in choices]}
                _drop_unfit(state, f, notes)
                return notes, _join(t(lang, "dish_missing_other", restaurant=missing_in, what=item["said"]),
                                    _dish_lines(choices, numbered=True), t(lang, "want_choose_hint"))
            notes += _missing_item(state, item, item["rest"], found)
            if others:
                later.append(item["said"])
            state.want.remove(item)
            if state.restaurant == item["rest"] and not state.want:
                state.restaurant = None

    # 2. Блюда из двух ресторанов: один ресторан за раз
    rests = list(dict.fromkeys(r for r in (_item_rest(i) for i in state.want) if r))
    if len(rests) > 1:
        state.choosing = {"kind": "restaurant", "rests": rests}
        lines = "\n".join(f"{n} - {r}: {', '.join(i['said'] for i in state.want if _item_rest(i) == r)}"
                          for n, r in enumerate(rests, 1))
        if later:
            notes.append(t(lang, "one_restaurant_note", what=", ".join(later)))
        return notes, _join(t(lang, "one_restaurant"), lines, t(lang, "one_restaurant_after"))

    # 3. Остальное: сначала основное (оно выбирает ресторан), потом напитки и десерты к нему
    anchor = state.restaurant or (rests[0] if rests else None)
    question = None
    for item in sorted((i for i in state.want if not i.get("id") and not i.get("pending")),
                       key=lambda i: (wants.is_side(i), wants.is_generic(i))):
        side = wants.is_side(item)
        scope = item.get("rest") or anchor
        if item.get("exact"):
            # полное название из меню («Салат «Сарбон»»): найдено по всей базе, ограничения проверим после
            cands = [menu.get(i) for i in item["exact"] if menu.get(i)]
            missing_in = item.pop("asked_in", None)
            if missing_in and question is None and all(d.restaurant != missing_in for d in cands):
                storage.log_not_found(item["said"], f"нет в {missing_in}")
                if state.restaurant == missing_in:
                    state.restaurant = None
                choices = cands[:LOOKUP_LIMIT]
                state.choosing = {"kind": "dish", "idx": state.want.index(item), "ids": [d.id for d in choices]}
                question = _join(t(lang, "dish_missing_other", restaurant=missing_in, what=item["said"]),
                                 _dish_lines(choices, numbered=True), t(lang, "want_choose_hint"))
                continue
            cands = [d for d in cands if d.restaurant == scope] or cands
            if len(cands) == 1:
                item["id"] = cands[0].id
                anchor = anchor or cands[0].restaurant
            elif question is None:
                choices = cands[:LOOKUP_LIMIT]
                state.choosing = {"kind": "dish", "idx": state.want.index(item), "ids": [d.id for d in choices]}
                question = _join(t(lang, "want_choose", what=item["said"]), _dish_lines(choices, numbered=True),
                                 t(lang, "want_choose_hint"))
            continue
        if scope is None and side and any(not i.get("id") and not wants.is_side(i) for i in state.want):
            continue                       # напиток к ещё не выбранному основному: ресторан решит основное
        found = wants.find(item, scope, f)
        if found.related:
            notes.append(t(lang, "want_related", names=_names((d for d, _ in found.related), lang), what=found.related[0][1]))
        allergic = [d for d, _ in found.blocked if menu.blocked_by(d, f.get("allergens", ()))]
        said_name = norm(item.get("said") or "")
        named = [d for d in allergic if norm(d.name) in (said_name, item.get("key") or "")]
        # конкретное блюдо: точное название или одно-два совпадения («том ям» в Wok Point); «пицца» — это вид блюда
        allergic = named or (allergic if len(allergic) <= 2 else [])
        if not found.allowed and allergic and not wants.is_generic(item):
            # гость назвал конкретное блюдо, а в нём его аллерген: берём блюдо, спросим ниже, не отказываем молча
            if len(allergic) == 1:
                item["id"] = allergic[0].id
                anchor = anchor or allergic[0].restaurant
            elif question is None:
                choices = allergic[:LOOKUP_LIMIT]
                state.choosing = {"kind": "dish", "idx": state.want.index(item), "ids": [d.id for d in choices]}
                question = _join(t(lang, "want_choose", what=item["said"]), _dish_lines(choices, numbered=True),
                                 t(lang, "want_choose_hint"))
            continue
        if not found.allowed:
            notes += _missing_item(state, item, scope, found)
            if scope and found.elsewhere and not side and state.want != [item] and wants.matches(item, with_words=False):
                later.append(item["said"])
            state.want.remove(item)
            continue
        if found.blocked and not (found.allowed and wants.is_generic(item)):   # «салат с огурцами»: не шумим
            notes += _missing_item(state, item, scope, wants.Found(blocked=found.blocked))
        # детское блюдо первым вариантом, только если гость говорил о детях
        found.allowed.sort(key=lambda d: d.course == "детское" and not state.kids)
        key = item.get("key") or ""
        said = norm(item.get("said") or "")
        exact_ok = len(said.split()) > 1
        said_exact = [d for d in found.allowed if norm(d.name) == said] if exact_ok else []
        if len(said_exact) == 1:   # одно слово («плов») — это вид блюда, а не название: там выбор
            found.allowed = said_exact       # «донер из курицы» — точное название блюда: берём сразу
        exact = [d for d in found.allowed if norm(d.name) == key]
        # «Лагман сомян» — это лагман, а не другой сомян; «Плов чайханский», «Суп том ям» — тоже варианты
        kinds = [d for d in found.allowed if d not in exact and not wants.other_dish(d, key)]
        if len(exact) == 1 and not item.get("words") and not kinds:
            found.allowed = exact            # «цомьян» → «Сомян», а не «Лагман сомян»
        if len(found.allowed) == 1:
            item["id"] = found.allowed[0].id
            anchor = anchor or found.allowed[0].restaurant
        elif question is None:
            choices = found.allowed[:LOOKUP_LIMIT]
            state.choosing = {"kind": "dish", "idx": state.want.index(item), "ids": [d.id for d in choices]}
            question = _join(t(lang, "want_choose", what=item["said"]), _dish_lines(choices, numbered=True),
                             t(lang, "want_choose_hint"))
    _drop_unfit(state, f, notes)
    if question is None:
        question = _allergy_gate(state, f)
    if later:
        notes.append(t(lang, "one_restaurant_note", what=", ".join(later)))
    return notes, question


def _drop_unfit(state: DialogState, f: dict, notes: list[str]) -> None:
    """Выбранное блюдо не подходит под ограничения (без острого, вегетарианское, «без лука»): убираем и говорим.
    Аллерген гостя так не убираем: о нём спрашивает _allergy_gate."""
    for item in list(state.want):
        d = menu.get(item["id"]) if item.get("id") else None
        if d and not item.get("allergy_ok") and not menu.allergen_hits(d, f.get("allergens", ())) \
                and (why := wants.why_not(d, **f)):
            notes.append(t(state.lang, "menu_pick_blocked", name=d.name, why=items_text(state.lang, why)))
            state.want.remove(item)


def _allergy_gate(state: DialogState, f: dict) -> str | None:
    """Блюдо выбрал гость сам (словами, голосом, кнопкой на /menu, корзиной), а в нём его аллерген
    или состав неизвестен: не добавляем, не выбрасываем и не подменяем, а спрашиваем одним вопросом.
    Остальные блюда уже в наборе. Согласие ставит allergy_ok только этим блюдам."""
    allergens = f.get("allergens") or ()
    if not allergens:
        return None
    for item in state.want:
        d = menu.get(item["id"]) if item.get("id") else None
        if d and not item.get("allergy_ok") and (menu.allergen_hits(d, allergens) or _unknown(d)):
            item["pending"] = item.pop("id")
    dishes = [menu.get(i["pending"]) for i in state.want if i.get("pending") and menu.get(i["pending"])]
    if not dishes:
        return None
    state.choosing = {"kind": "allergy", "ids": [d.id for d in dishes]}
    lang = state.lang
    who = items_text(lang, allergens) if lang == "kk" else ", ".join(ON_ALLERGEN.get(a, a) for a in allergens)

    def what(hits, kind):
        found = [a if lang == "kk" else w for a, k, w in hits if k == kind]
        return items_text(lang, dict.fromkeys(found))

    if len(dishes) == 1:
        d, hits = dishes[0], menu.allergen_hits(dishes[0], allergens)
        if not hits:
            return t(lang, "allergy_unknown_ask", name=d.name, allergens=who)
        kind = "named" if any(k == "named" for _, k, _ in hits) else "maybe"
        return t(lang, f"allergy_gate_{kind}", name=d.name, what=what(hits, kind), allergen=who)
    lines = []
    for d in dishes:
        hits = menu.allergen_hits(d, allergens)
        kind = "named" if any(k == "named" for _, k, _ in hits) else "maybe" if hits else "unknown"
        lines.append(t(lang, f"allergy_line_{kind}", name=d.name, what=what(hits, kind) if hits else ""))
    return _join(t(lang, "allergy_gate_many", allergen=who), "\n".join(lines), t(lang, "allergy_gate_many_q"))


def _ask_qty(state: DialogState) -> str | None:
    """Блюдо есть, а сколько порций и сколько людей — нет: спрашиваем один раз."""
    if (state.people or state.budget is not None or state.budget_pp or "qty" in state.asked
            or any(i.get("qty") for i in _wanted(state))):
        return None
    state.asked.append("qty")
    return t(state.lang, "want_qty")


def _reason(state: DialogState, wanted: list[dict], alt, restaurant: str) -> str:
    """Одна фраза: почему этот ресторан."""
    lang, r = state.lang, restaurant
    if wanted and state.from_repeat:
        return t(lang, "why_repeat")
    if wanted and state.from_menu:
        return t(lang, "why_menu", restaurant=r)
    if wanted:
        return t(lang, "why_dish", restaurant=r)
    if state.restaurant:
        return t(lang, "why_restaurant", restaurant=r)
    if state.cuisine:
        return t(lang, "why_cuisine" if state.budget is not None else "why_cuisine_only", restaurant=r)
    if state.kids:
        return t(lang, "why_kids", restaurant=r)
    if alt is not None:
        return t(lang, "why_two", restaurant=r)
    return t(lang, "why_budget" if state.budget is not None else "why_plain", restaurant=r)


# --- изменения заказа ------------------------------------------------------

def _apply(state: DialogState, p: Parsed) -> bool:
    """Переносим в состояние то, что гость назвал. True, если набор нужно пересобрать."""
    before = (state.people, state.budget, state.restaurant, state.cuisine, state.spicy_ok, state.want_spicy,
              tuple(state.allergens), tuple(state.avoid), state.vegetarian, state.kids, _want_sig(state))
    _merge_items(state, p)
    if p.people:
        state.people = p.people
    if p.budget:
        if p.budget_per_person:
            state.budget_pp = p.budget
            state.budget = None
        else:
            state.budget, state.budget_pp = p.budget, None
    if state.budget_pp and state.people:
        state.budget = state.budget_pp * state.people
    if p.restaurant:
        state.restaurant = p.restaurant
        if state.cuisine and p.restaurant not in menu.restaurants_for(state.cuisine):
            state.cuisine = None
    elif p.cuisine:
        state.cuisine = p.cuisine
        if state.restaurant and state.restaurant not in menu.restaurants_for(p.cuisine):
            state.restaurant = None
    if p.spicy_ok is not None:
        state.spicy_ok = p.spicy_ok
        state.want_spicy = p.want_spicy
    state.allergens += [a for a in p.allergens if a not in state.allergens]
    state.avoid += [a for a in p.avoid if a not in state.avoid and a not in state.allergens]
    state.vegetarian = state.vegetarian or p.vegetarian
    state.kids = state.kids or p.kids
    after = (state.people, state.budget, state.restaurant, state.cuisine, state.spicy_ok, state.want_spicy,
             tuple(state.allergens), tuple(state.avoid), state.vegetarian, state.kids, _want_sig(state))
    return before != after


def _candidates(state: DialogState) -> list[str]:
    wanted = _wanted(state)
    if wanted:
        return [menu.get(wanted[0]["id"]).restaurant]
    if state.restaurant:
        return [state.restaurant]
    found = menu.restaurants_for(state.cuisine)
    if state.kids:
        found = [r for r in found if menu.has_kids_menu(r)] or \
                [r for r in db.restaurant_names() if menu.has_kids_menu(r)]
    return found


def _ask(state: DialogState, p: Parsed, at: datetime, notes: list[str], user_id: str = "") -> str | None:
    """1-2 уточнения перед набором. None, если можно собирать набор."""
    lang = state.lang
    known = any(v is not None for v in (state.people, state.budget, state.budget_pp, state.cuisine,
                                        state.restaurant, state.spicy_ok)) \
        or state.allergens or state.avoid or state.vegetarian or state.kids or state.diet_table or state.diet_unknown
    if not known:
        if "greeting" in p.intents or state.turns <= 1:
            # на приветствие без деталей две кнопки: бот подбирает сам или гость выбирает в меню
            state.once_options = [[t(lang, "btn_pick_for_me"), t(lang, "btn_pick_for_me").lower()],
                                  [t(lang, "btn_open_menu"), t(lang, "btn_open_menu").lower()]]
            if user_id and _last_order(user_id):     # гость уже заказывал: третья кнопка
                state.once_options.append([t(lang, "btn_repeat"), t(lang, "btn_repeat").lower()])
            return _join(*notes, t(lang, "start"))
        if "thanks" in p.intents:
            return t(lang, "thanks")
        storage.log_not_found(p.text[:200], "не понял запрос")
        return _join(*notes, t(lang, "ask_budget_people"))

    suggestion = ""
    if state.cuisine or state.restaurant:
        method = state.method or PICKUP
        open_ = [r for r in _candidates(state) if _soon(r, method, at)]
        if open_:
            suggestion = t(lang, "suggest_restaurant", restaurant=open_[0], address=_address(open_[0]))
    restrictions = state.allergens + state.avoid + (["вегетарианское"] if state.vegetarian else []) + \
        (["детское меню"] if state.kids else [])
    if restrictions:
        notes = notes + [t(lang, "noted", items=items_text(lang, restrictions))]
    tables, strict = _diet(state)
    if strict:
        notes = notes + [t(lang, "diet_soft")]
    elif tables:
        notes = notes + [t(lang, "diet_noted", n=tables[0], items=diets.short_list(tables[0]))]

    budget_known = state.budget is not None or state.budget_pp is not None
    if state.people is None and not budget_known and "people" not in state.asked:
        state.asked += ["people", "budget"]
        return _join(*notes, suggestion, t(lang, "ask_budget_people"))
    if state.people is None and "people" not in state.asked:
        state.asked.append("people")
        if state.spicy_ok is None and "spicy" not in state.asked:
            state.asked.append("spicy")
            return _join(*notes, suggestion, t(lang, "ask_people_spicy"))
        return _join(*notes, suggestion, t(lang, "ask_people"))
    if not budget_known and "budget" not in state.asked:
        state.asked.append("budget")
        if state.spicy_ok is None and "spicy" not in state.asked:
            state.asked.append("spicy")
            return _join(*notes, suggestion, t(lang, "ask_budget_spicy"))
        return _join(*notes, suggestion, t(lang, "ask_budget"))
    return None


def _detail_text(text: str) -> str:
    """Куски сообщения про получение (время, оплата, адрес), без кусков с блюдами и числом людей."""
    keep = []
    for seg in _segments(text):
        sp = rules.parse(seg)
        if not (sp.items or sp.people or sp.budget or sp.cuisine):
            keep.append(seg)
    return ", ".join(keep)


def _propose(state: DialogState, at: datetime, user_id: str, notes: list[str], updated: bool,
             text: str = "", ask: str | None = None) -> str:
    """Показать набор. Два режима:
    - гость назвал блюда, а бюджета нет (или у всех блюд есть количество): заказ ровно из них;
    - иначе набор на всех под бюджет, названные блюда кладём первыми."""
    lang = state.lang
    people = state.people or 1
    if state.budget is None and state.budget_pp:
        state.budget = state.budget_pp * people
    budget = state.budget if state.budget is not None else DEFAULT_PER_PERSON * people
    method = state.method or PICKUP
    wanted = _wanted(state)
    direct = bool(wanted) and (state.budget is None or all(i.get("qty") for i in wanted))
    defaulted, alt = False, None
    if direct:
        r = menu.get(wanted[0]["id"]).restaurant
        best = planner.Plan(r, people, budget)
        for i in wanted:
            d = menu.get(i["id"])
            q = i.get("qty")
            if not q and state.people:
                big = d.serves and d.serves > 1 and d.course in menu.MAIN | menu.GROUP
                q = -(-state.people // d.serves) if big else state.people
            if not q:
                q, defaulted = 1, True
            best.lines.append((d, q))
        plans = [best]
        preorder = not _soon(r, method, at)
    else:
        restaurants = _candidates(state)
        tables = _diet(state)[0]
        if tables and not state.restaurant:
            # при столе подходящего мало: сначала рестораны, где мягких блюд больше (NAN, Sarqyt)
            f = _filters(state)
            restaurants.sort(key=lambda r: -len(menu.search(restaurant=r, courses=menu.MAIN | {"суп", "завтрак"}, **f)))
        open_ = [r for r in restaurants if _soon(r, method, at)]
        preorder = not open_
        # «нам на троих бургеры»: одно названное основное блюдо без количества — каждому по порции
        mains = [i for i in wanted if not i.get("qty") and menu.get(i["id"]).course in menu.MAIN]
        each = state.people if len(mains) == 1 and state.people and state.people > 1 else None
        must = tuple((i["id"], i.get("qty") or (each if i in mains else None), i in mains and each is not None,
                      bool(i.get("allergy_ok"))) for i in wanted)
        kwargs = dict(cuisine=state.cuisine, kids=state.kids, must=must, spicy_first=state.want_spicy,
                      **_filters(state))
        plans = planner.best_plans(open_ or restaurants, people, budget, **kwargs)
        if not plans and state.cuisine and not state.restaurant:
            plans = planner.best_plans(open_ or restaurants, people, budget, **{**kwargs, "cuisine": None})
        if not plans:
            storage.log_not_found(f"{state.cuisine} {state.restaurant} {people} чел. {budget}", "нет набора")
            if state.diet_table and state.restaurant:
                return _join(*notes, t(lang, "nothing_diet", n=state.diet_table, restaurant=state.restaurant))
            return _join(*notes, t(lang, "nothing_found"))
        best = plans[0]
        fitting = [p for p in plans if not p.over_budget]
        if state.want_spicy and not state.restaurant:
            # «есть что-нибудь острое?»: советуем ресторан, где острое в наборе правда есть
            hot = [p for p in fitting if any(d.spicy for d in p.dishes())]
            if hot:
                fitting = hot
                best = best if best in hot else hot[0]
        if not (state.cuisine or state.restaurant or wanted or state.kids or tables) and len(fitting) > 1:
            # Кухню не назвали: все подходящие рестораны равны, первый не всегда Taksim.
            # Набор того же гостя не прыгает между ресторанами при пересборке.
            current = _restaurant_of(state.cart)
            best = next((p for p in fitting if p.restaurant == current), None) \
                or fitting[zlib.crc32(user_id.encode()) % len(fitting)]
        if not state.restaurant and not wanted:
            cuisines = db.restaurant_cuisines()
            others = [p for p in fitting if p.restaurant != best.restaurant]
            different = [p for p in others if cuisines[p.restaurant] != cuisines[best.restaurant]] or others
            alt = different[zlib.crc32(user_id.encode()) // 7 % len(different)] if different else None

    r = best.restaurant
    state.cart = best.cart()
    state.over_budget = best.over_budget and state.budget is not None
    state.upsell_offer, state.upsell_done, state.suggested_time = None, False, None

    # До чека — одна фраза: почему этот ресторан
    if state.over_budget and not direct:
        why = t(lang, "why_over", budget=money(state.budget), people=people, restaurant=r)
    else:
        why = _reason(state, wanted, alt, r)
    # короткие строки («✓ Учёл», «! …») — в комментарий чека; длинные (чего нет, что есть в другом месте) — после чека
    marks = ("✓", "✕", "+", "!")
    comments = [n for n in notes if n.startswith(marks)]
    after = [n for n in notes if not n.startswith(marks)]
    if updated:
        comments.insert(0, t(lang, "c_updated"))
    if direct and defaulted:
        comments.append(t(lang, "c_qty"))
    comments += _want_notes(state, best)
    tail = []
    if preorder:
        tail.append(t(lang, "c_preorder", time=_slot_text(state, r, method, at)))
    if alt is not None:
        tail.append(t(lang, "c_alt", restaurant=alt.restaurant, cuisine=db.restaurant_cuisines()[alt.restaurant],
                      total=money(alt.total)))
    card_text = _set_card(state, best.lines, comments, tail)

    if ask:                  # в наборе безопасные блюда, а по блюду с аллергеном ждём ответа
        state.status, state.set_step = "proposed", None
        question = ask
    elif state.method:
        state.status = "details"
        question = _details_step(state, None, _detail_text(text), at, user_id, entering=True)
    else:
        state.status, state.set_step = "proposed", None
        question = "" if state.diet_question else t(lang, "q_set")   # сначала ответ про номер стола
    return _blocks(why, card_text, _join(*after), question)


def _comments(state: DialogState, lines: list[tuple[Dish, int]], final: bool = False) -> list[str]:
    """Комментарий под чеком: только по делу, каждая строка короткая."""
    lang = state.lang
    out = []
    dishes = [d for d, _ in lines]
    limits = _restrictions(state)
    if not profile.is_empty(state.profile) and not final:
        out.append(t(lang, "c_profile", items=profile.describe(state.profile, lang)))
    if limits["no_spicy"]:
        tables = _diet(state)[0]
        if not final and not (tables and "острое" in diets.excluded(tables[0])):   # стол и так скажет «острое»
            out.append(t(lang, "c_no_spicy"))
        out += [t(lang, "c_spice_warning", name=d.name, warning=d.spice_warning) for d in dishes if d.spice_warning]
    else:
        spicy = [d.name for d in dishes if d.spicy]
        if spicy and state.want_spicy and not final:
            out.append(t(lang, "c_spicy_wanted"))
        elif spicy and not final:
            out.append(t(lang, "c_spicy", names=", ".join(spicy)))
    if limits["allergens"]:
        for d in dict.fromkeys(dishes):          # блюдо с аллергеном гость подтвердил сам: пишем об этом всегда
            kept = menu.blocked_by(d, limits["allergens"])
            if kept:
                out.append(t(lang, "c_allergy_kept", name=d.name, items=items_text(lang, kept)))
        if not final:
            out.append(t(lang, "c_allergy_removed", items=items_text(lang, limits["allergens"])))
        out.append(t(lang, "c_allergy", items=items_text(lang, limits["allergens"])))          # про аллергию — в наборе и в итоговом заказе всегда
    if limits["avoid"] and not final:
        out.append(t(lang, "c_avoid", items=", ".join(limits["avoid"])))
    if limits["vegetarian"] and not final:
        out.append(t(lang, "c_veg"))
    out += _diet_comments(state, lines, final)
    if any(g.get("note") for g in state.table_groups):
        out.append(t(lang, "c_table_notes"))     # чужие ограничения организатору не показываем, только оператору
    unclear = [d for d in dishes if d.ask_operator]
    if unclear and not state.operator_noted:     # «состав уточнит оператор» — один раз за заказ
        state.operator_noted = True
        out.append(t(lang, "c_operator", names=_names(unclear, lang)))
    total = sum(d.price * q for d, q in lines)
    if state.budget is not None:
        if total > state.budget:
            out.append(t(lang, "c_over", over=money(total - state.budget)))
        elif state.budget - total > 0 and not final:
            out.append(t(lang, "c_left", left=money(state.budget - total)))
    if state.method != PICKUP and not final:
        zone = state.zone or CITY
        q = delivery.quote(total, zone)
        if not q.free and q.missing:
            out.append(t(lang, "c_free", zone=t(lang, zone), missing=money(q.missing)))
    return out


def _diet_comments(state: DialogState, lines: list[tuple[Dish, int]], final: bool) -> list[str]:
    """Стол в комментарии: что убрал, какие блюда под вопросом, что не подходит из названного гостем."""
    lang = state.lang
    tables, strict = _diet(state)
    limits = _restrictions(state)
    out = []
    if state.who and not final:
        parts = []
        for key, person in state.who.items():
            label = t(lang, "who_self" if person == "self" else "who_other")
            if key == "allergens" and limits["allergens"]:
                parts.append(f"{label} аллергия ({', '.join(limits['allergens'])})")
            elif key == "diet" and tables:
                parts.append(f"{label} " + ("мягкое питание" if strict else f"стол №{tables[0]}"))
            elif key == "avoid" and limits["avoid"]:
                parts.append(f"{label} без: {', '.join(limits['avoid'])}")
        if len(parts) > 1:
            out.append(t(lang, "c_who", items="; ".join(parts)))
    if not tables:
        if state.diet_question:   # «гастрит», номер ещё не назван: о жареном и остром предупреждаем сразу
            out += [t(lang, "c_diet_named_soft", name=d.name, why=", ".join(why)) for d, _ in lines
                    if (why := diets.blocked(d.id, diets.SOFT))]
        return out
    n = tables[0] if not strict else "1 и №5"
    who = t(lang, "who_tag_other") if state.who.get("diet") == "other" else ""
    if not final:
        out.append(t(lang, "c_diet_soft", who=who, items=diets.short_list(*tables)) if strict
                   else t(lang, "c_diet", n=n, who=who, items=diets.short_list(*tables)))
    dishes = [d for d, _ in lines]
    for d in dishes:
        why = diets.blocked(d.id, tables, strict)
        if why:
            out.append(t(lang, "c_diet_named_soft" if strict else "c_diet_named", name=d.name, why=", ".join(why), n=n))
    asks = [d for d in dishes if not diets.blocked(d.id, tables, strict) and diets.rank(d.id, tables)[0] == 1]
    if asks and not final:
        out.append(t(lang, "c_diet_ask", names=_names(asks, lang)))
    food = menu.MAIN | menu.GROUP | {"суп", "завтрак", "детское"}
    if not any(d.course in food and not diets.blocked(d.id, tables, strict) for d in dishes):
        out.append(t(lang, "c_diet_few", n=n))
    if not final:
        out.append(t(lang, "c_diet_doctor"))
    return out


def _labels(state: DialogState, lines: list[tuple[Dish, int]]) -> dict[str, str]:
    """У разных людей разные ограничения: блюдо, которое не подходит столу второго гостя, подписываем «для вас»."""
    person = state.who.get("diet")
    tables, strict = _diet(state)
    if not person or not tables:
        return {}
    label = t(state.lang, "for_self" if person == "other" else "for_other")
    return {d.id: label for d, _ in lines if diets.blocked(d.id, tables, strict)}


def _groups(state: DialogState) -> list[tuple[str, list[tuple[Dish, int]]]]:
    """Общий стол: блюда по людям для чека."""
    return [(g["name"], [(menu.get(i), q) for i, q in g["items"] if menu.get(i)]) for g in state.table_groups]


def _set_card(state: DialogState, lines: list[tuple[Dish, int]], extra: list[str], tail=()) -> str:
    """Набор как чек: блюда, итог, комментарий внизу (сначала что сделал, потом «Учёл», «Осталось», в конце
    второй вариант)."""
    r = lines[0][0].restaurant
    title = t(state.lang, "card_table" if state.table_groups else "card_set")
    return card.render(card.Card(title, r, list(lines), state.people or 1, state.lang,
                                 comments=[*extra, *_comments(state, lines), *tail], labels=_labels(state, lines),
                                 groups=_groups(state)))


def _want_notes(state: DialogState, best: planner.Plan) -> list[str]:
    """Названное блюдо не попало в набор: оно не помещается в бюджет вместе с едой на всех."""
    in_set = {d.id for d in best.dishes()}
    return [t(state.lang, "c_not_fit", name=d.name) for d in (menu.get(i["id"]) for i in _wanted(state))
            if d.id not in in_set and d.restaurant == best.restaurant]


# --- получение: адрес, зона, время, оплата ---------------------------------

# Одна причина про время на ответ: точная проверка (часы ресторана) важнее общей «быстрее 60 минут»
_SOON_NOTE: ContextVar[str] = ContextVar("soon_note", default="")
_TIME_PROBLEM: ContextVar[bool] = ContextVar("time_problem", default=False)
_CASH_NOTE: ContextVar[str] = ContextVar("cash_note", default="")   # «наличными»: курьер берёт только карту


def _check_time(state: DialogState, at: datetime) -> str | None:
    """Проверяет state.time. Если время нереальное, сбрасывает его,
    запоминает ближайшее реальное и возвращает объяснение."""
    if not state.time:
        return None
    r = _restaurant_of(state.cart)
    requested = datetime.fromisoformat(state.time)
    chk = hours.check_time(r, state.method, requested, at)
    if chk.ok:
        state.branch = chk.slot.branch.address
        return None
    state.time = None
    state.suggested_time = chk.slot.time.isoformat() if chk.slot else None
    slot = _when(chk.slot.time, at, state.lang) if chk.slot else "—"
    req = requested.astimezone(hours.TZ).strftime("%H:%M")
    key = {"too_soon": "time_too_soon", "no_delivery": "time_no_delivery"}.get(chk.reason, "time_closed")
    _TIME_PROBLEM.set(True)
    return t(state.lang, key, requested=req, restaurant=r, slot=slot)


APARTMENT = re.compile(r"\bкв\b|\bкв\.|квартир|подъезд|\bэтаж|домофон|частн\w* дом|\bофис|патер|киребер|\bкабат")


def _absorb(state: DialogState, found: dict, at: datetime) -> list[str]:
    """Записывает в состояние адрес, зону, время, оплату и ответы «да/нет»."""
    problems = []
    if found["payment"]:
        state.payment = "card"      # «наличными»: курьер берёт только карту, об этом скажет respond
    if found["zone"]:
        state.zone = found["zone"]
    elif found["choice"] in (1, 2) and "zone_hint" in state.asked and state.zone is None:
        state.zone = CITY if found["choice"] == 1 else SUBURB
    if found["address"] and state.method == DELIVERY:
        state.address = ", ".join(found["address"])
        if APARTMENT.search(norm(state.address)) and state.address_extra is None:
            state.address_extra = ""      # «ул. Тестовая 10, кв 5»: квартира уже в адресе, курьеру не переспрашиваем
    for yes in found["answers"]:
        if state.suggested_time and not found["time"]:
            if yes:
                state.time, state.suggested_time = state.suggested_time, None
            continue
        if state.upsell_offer:
            if yes:
                state.cart.append([state.upsell_offer, 1])
                state.upsell_taken = state.upsell_offer
            else:
                state.upsell_declined = True
            state.upsell_offer = None
    if found["time"]:
        dt = _resolve_time(found["time"], at)
        if dt is None:
            slot = hours.earliest_slot(_restaurant_of(state.cart), state.method, at)
            state.time = slot.time.isoformat() if slot else None
        else:
            state.time = dt.isoformat()
        state.suggested_time = None
    problem = _check_time(state, at)
    if problem:
        problems.append(problem)
    return problems


def _missing(state: DialogState, at: datetime) -> list[str]:
    r = _restaurant_of(state.cart)
    lang = state.lang
    items = []
    if state.method == DELIVERY:
        if not state.address:
            items.append(t(lang, "m_address"))
        if not state.zone:
            items.append(t(lang, "m_zone"))
    if not state.time and not state.suggested_time:
        items.append(t(lang, "m_time", slot=_slot_text(state, r, state.method, at)))
    return items


def _order_card(state: DialogState, at: datetime, title: str) -> str:
    """Заказ как чек: блюда, итог, комментарий, затем доставка, адрес, время и оплата отдельными строками."""
    lang = state.lang
    r = _restaurant_of(state.cart)
    lines = _lines(state.cart)
    total = _total(state.cart)
    info = []
    if state.method == DELIVERY:
        q = delivery.quote(total, state.zone)
        zone = t(lang, state.zone) if state.zone else ""
        info.append((t(lang, "i_delivery"), t(lang, "v_free", zone=zone) if q.free
                     else t(lang, "v_paid", zone=zone, fee=money(q.fee_from))))
        info.append((t(lang, "i_address"), state.address))
        if state.address_extra:
            info.append((t(lang, "i_extra"), state.address_extra))
    else:
        info.append((t(lang, "i_pickup"), f"{r}, {state.branch or _address(r)}"))
    info.append((t(lang, "i_time"), _when(datetime.fromisoformat(state.time), at, lang)))
    info.append((t(lang, "i_payment"), t(lang, "card")))
    return card.render(card.Card(title, r, lines, state.people or 1, lang,
                                 comments=_comments(state, lines, final=True), info=info,
                                 labels=_labels(state, lines), groups=_groups(state)))


def _summary(state: DialogState, at: datetime) -> str:
    q = "q_address" if state.method == DELIVERY else "q_pickup"
    return _blocks(_order_card(state, at, t(state.lang, "card_order")), t(state.lang, q))


def _allergy_confirmed(state: DialogState) -> list[dict]:
    """Блюда с аллергеном, которые гость подтвердил сам: для оператора, чека и панели (красным).
    В общем столе — по людям: у каждого свои аллергии (участникам их не показываем, оператору — да)."""
    out = []
    if state.table_groups:
        for g in state.table_groups:
            out += [dict(x, who=g["name"]) for x in g.get("allergy", [])]
        return out
    allergens = _restrictions(state)["allergens"]
    for d, _ in _lines(state.cart):
        hits = list(dict.fromkeys(a for a, _, _ in menu.allergen_hits(d, allergens)))
        if hits:
            out.append({"name": d.name, "allergens": hits, "who": ""})
    return out


def _finalize(state: DialogState, at: datetime, user_id: str) -> str:
    problem = _check_time(state, at)   # время могло устареть, пока гость думал
    if problem:
        state.status = "details"
        return problem
    state.payment = "card"             # наличные не принимаем (CLAUDE.md 7.9)
    r = _restaurant_of(state.cart)
    total = _total(state.cart)
    free = state.method != DELIVERY or delivery.quote(total, state.zone).free
    payload = {
        "restaurant": r,
        "items": [{"id": d.id, "name": d.name, "price": d.price, "qty": q, "restaurant": d.restaurant}
                  for d, q in _lines(state.cart)],
        "total": total, "method": state.method, "zone": state.zone, "address": state.address,
        "address_extra": state.address_extra if state.method == DELIVERY else None,
        "branch": state.branch, "time": state.time, "payment": state.payment, "people": state.people,
        "budget": state.budget, "allergens": _restrictions(state)["allergens"], "avoid": _restrictions(state)["avoid"],
        "vegetarian": _restrictions(state)["vegetarian"], "delivery_free": free, "lang": state.lang,
        "time_text": _when(datetime.fromisoformat(state.time), at, state.lang),
        "ai_tokens": state.ai_tokens,
        "upsell": {"shown": state.upsell_shown, "taken": state.upsell_taken},
        "no_spicy": _restrictions(state)["no_spicy"],
        "diet": _restrictions(state)["diet_table"],
        # «уточнить на кухне»: описание неточное, плюс что уточнить по столу (diets.json)
        "ask_kitchen": [d.name for d, _ in _lines(state.cart) if d.ask_operator],
        "allergy_confirmed": _allergy_confirmed(state),
        "diet_ask": diets.info()["diets"].get(str(_restrictions(state)["diet_table"]), {}).get("ask_kitchen", []),
    }
    if state.table_groups:     # один заказ, один чек, блюда по людям с суммой каждого
        payload["table"] = [{"name": g["name"], "note": g.get("note", ""), "owner": bool(g.get("owner")),
                             "items": [{"id": i, "name": menu.get(i).name, "qty": q, "price": menu.get(i).price}
                                       for i, q in g["items"] if menu.get(i)],
                             "sum": sum(menu.get(i).price * q for i, q in g["items"] if menu.get(i))}
                            for g in state.table_groups]
    order_id = storage.save_order(user_id, total, payload)
    receipts.create(order_id)
    if state.table_code:
        table.finish(state.table_code)       # стол удаляем вместе с именами: они остались только в заказе
        state.table_code = None
    state.order_id, state.status = order_id, "done"
    log.info("Заказ №%04d передан оператору: %s, %d ₸, %s", order_id, r, total, state.method)
    done = t(state.lang, "done", number=f"{order_id:04d}", fee_part="" if free else t(state.lang, "done_fee"))
    offer = ""
    current = _order_restrictions(state)
    if current["diet_table"] not in profile.SPICY_TABLES:
        current["no_spicy"] = False          # разовое «без острого» запомнить не предлагаем
    if not profile.is_empty(current) and not profile.covers(storage.load_profile(user_id), current):
        state.profile_offer = current        # о профиле спрашиваем только после заказа
        offer = t(state.lang, "profile_offer", items=profile.describe(current, state.lang))
    later = t(state.lang, "later_order", items=", ".join(state.later)) if state.later else ""
    # те же данные, что на картинке чека: картинка может не дойти
    return _blocks(done, _order_card(state, at, t(state.lang, "card_done", number=f"{order_id:04d}")), offer, later)


SAME_ADDRESS = re.compile(r"(?:тот же|том же|прошл\w*|прежн\w*|стар\w*|предыдущ\w*) адрес\w*|\bтуда же\b|"
                          r"(?:сол|откен|алдынгы|бурынгы|ескі|ески) мекенжай\w*")


def _history(user_id: str) -> list[dict]:
    """Прошлые заказы этого гостя, новые первыми, без отменённых и отклонённых."""
    out = []
    for oid, payload in storage.user_orders(user_id):
        row = orders.get(oid)
        if row is None or row["status"] not in orders.CLOSED:
            out.append({"id": oid, **payload})
    return out


def _last_address(user_id: str) -> dict | None:
    for o in _history(user_id):
        if o.get("method") == DELIVERY and o.get("address"):
            return {"address": o["address"], "zone": o.get("zone"), "extra": o.get("address_extra")}
    return None


# --- правка готового набора: «убери лепешку», «убери один донер», «добавь ещё один», «ещё одну пиццу» ---
CART_REMOVE = re.compile(r"^(?:убери|уберите|убрать|удали|удалите|удалить|минус|не надо|не нужно|не нужен|не нужна)"
                         r"\s+(?P<what>.+)$")
CART_REMOVE_KK = re.compile(r"^(?P<what>.+?)\s+(?:алып таста\w*|алып тастаныз|керек емес|алма)$")
CART_MORE = re.compile(r"^(?:(?:добав\w*|плюс|кос)\s+)?(?P<more>еще|тагы|плюс)?\s*"
                       r"(?P<n>\d{1,2}|один|одну|одно|два|две|три|бир|еки|уш)?\s*(?P<what>.*?)\s*(?:кос\w*)?$")
CART_NUM = {"один": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "бир": 1, "еки": 2, "уш": 3}
CART_FILLER = {"из", "заказа", "набора", "пожалуйста", "все", "это", "мне", "порцию", "порции", "штуку", "штуки",
               "шт", "такой", "такую", "такое", "же", "еще", "тагы", "дана", "из", "корзины"}


def _cart_stems(what: str) -> list[str]:
    words = [w for w in re.findall(r"[а-яa-z]+", what) if len(w) >= 3 and w not in CART_FILLER]
    return [w if len(w) <= 3 else w[:max(3, len(w) - 2)] for w in words]   # «колу» → «кол», «лепешку» → «лепеш»


def _cart_hits(lines: list[tuple[Dish, int]], stems: list[str]) -> list[tuple[Dish, int]]:
    """Строки набора, в названии которых есть слова гостя (с начала слова: «лепешку» → «Лепешка»)."""
    def has(d: Dish, s: str) -> bool:
        return any(w.startswith(s) for w in re.findall(r"[а-яa-z]+", norm(d.name)))
    if not stems:
        return []
    return [x for x in lines if all(has(x[0], s) for s in stems)] or \
        [x for x in lines if any(has(x[0], s) for s in stems)]


def _set_lines(state: DialogState, lines: list[tuple[Dish, int]], note: str, at: datetime, user_id: str,
               touched: str | None = None) -> str:
    """Набор ровно из этих строк: названные гостем блюда с количеством, планировщик ничего не меняет.
    touched — блюдо, которое гость только что правил: «ещё один» потом относится к нему."""
    old = {i.get("id"): i for i in state.want if i.get("id")}
    state.want = [{**old.get(d.id, {"key": None, "also": [], "words": [], "rest": d.restaurant}),
                   "said": old.get(d.id, {}).get("said") or d.name, "id": d.id, "qty": q,
                   "last": d.id == touched} for d, q in lines]
    state.choosing, state.upsell_offer = None, None
    return _propose(state, at, user_id, [note], updated=False)


def _edit_cart(state: DialogState, p: Parsed, text: str, at: datetime, user_id: str) -> str | None:
    """Гость правит показанный набор. Меняем только названную строку, остальное не трогаем."""
    if not state.cart or state.status not in ("proposed", "details") or state.choosing or state.table_groups \
            or state.upsell_offer or state.extra_pending or state.addr_offer:
        return None
    lang, said = state.lang, norm(text).strip(" .!?")
    lines = _lines(state.cart)
    m = CART_REMOVE.match(said) or CART_REMOVE_KK.match(said)
    if m:
        what = m.group("what")
        first = what.split()[0] if what.split() else ""
        n = CART_NUM.get(first) or (int(first) if first.isdigit() else None)
        hits = _cart_hits(lines, _cart_stems(what.split(None, 1)[1] if n and len(what.split()) > 1 else what))
        if len(hits) > 1 and not re.search(r"(?<![а-яa-z])(?:все|всё|оба|обе|барлыгын|бәрін)(?![а-яa-z])", said):
            return t(lang, "cart_which", names=_names([d for d, _ in hits], lang))   # «убери рис», а риса два
        if not hits:
            if p.remove or p.items:
                return t(lang, "cart_absent", what=what)
            return None                           # «убери острое»: это ограничение, его разберут правила
        drop = {d.id for d, _ in hits}
        if n:
            rest = [(d, q - n if d.id in drop else q) for d, q in lines]
            rest = [(d, q) for d, q in rest if q > 0]
        else:
            rest = [(d, q) for d, q in lines if d.id not in drop]
        if not rest:
            _fresh_order(state)
            return t(lang, "cart_all_removed")
        return _set_lines(state, rest, t(lang, "cart_removed", names=_names([d for d, _ in hits], lang)), at, user_id)
    m = CART_MORE.match(said)
    if not m or not (m.group("more") or m.group("n")) or not re.match(r"^(?:добав|плюс|кос|еще|тагы)", said):
        return None
    n = CART_NUM.get(m.group("n") or "") or (int(m.group("n")) if (m.group("n") or "").isdigit() else 1)
    stems = _cart_stems(m.group("what"))
    if stems:
        hits = _cart_hits(lines, stems)[:1]
        if not hits:
            return None                           # «добавь ещё колу»: новое блюдо, обычный путь
    else:
        ids = {d.id for d, _ in lines}
        last = next((i["id"] for i in state.want if i.get("last") and i.get("id") in ids), None) \
            or next((i["id"] for i in reversed(state.want) if i.get("id") in ids), None)
        hits = [x for x in lines if x[0].id == last] if last else (lines if len(lines) == 1 else [])
        if not hits:
            return t(lang, "cart_more_which")
    target = hits[0][0].id
    grown = [(d, q + n if d.id == target else q) for d, q in lines]
    return _set_lines(state, grown, t(lang, "cart_added", names=_names([hits[0][0]], lang), n=n), at, user_id,
                      touched=target)


def _last_order(user_id: str) -> dict | None:
    """Последний неотменённый заказ этого гостя с блюдами. Из общего стола — только блюда самого гостя
    (организатора); если он себе ничего не брал, берём заказ раньше."""
    for o in _history(user_id):
        if o.get("table"):
            mine = [it for g in o["table"] if g.get("owner") for it in g["items"]]
            if not mine:
                continue
            o = {**o, "items": [{**it, "restaurant": o.get("restaurant")} for it in mine]}
        if o.get("items"):
            return o
    return None


def _similar_to(name: str, restaurant: str) -> Dish | None:
    """Блюда из прошлого заказа больше нет: похожее в том же ресторане — по первому слову названия."""
    word = wants._first_word(name)
    found = [d for d in menu.all_dishes() if d.restaurant == restaurant and wants._first_word(d.name) == word]
    return min(found, key=lambda d: (d.price, d.id)) if found else None


def _load_repeat(state: DialogState, prev: dict) -> list[str]:
    """«Повтори прошлый заказ»: блюда и количество из базы заказов, цены сегодняшние из меню.
    Аллергию проверяем заново: старое согласие на блюдо с аллергеном не переносим."""
    lang, notes = state.lang, []
    state.from_repeat = True
    state.people = prev.get("people") or None
    for a in prev.get("allergens") or []:
        if a not in state.allergens:
            state.allergens.append(a)
    merged: dict[str, int] = {}
    old_price: dict[str, int] = {}
    for it in prev["items"]:
        d = menu.get(it.get("id") or "")
        if d is None:
            similar = _similar_to(it.get("name") or "", it.get("restaurant") or prev.get("restaurant") or "")
            notes.append(t(lang, "repeat_gone", what=it.get("name") or ""))
            if similar:
                notes.append(t(lang, "repeat_similar", name=similar.name, price=money(similar.price)))
            continue
        merged[d.id] = merged.get(d.id, 0) + int(it.get("qty") or 1)
        if it.get("price") and int(it["price"]) != d.price:
            old_price[d.id] = int(it["price"])
    for i, q in merged.items():
        d = menu.get(i)
        state.want.append({"key": None, "also": [], "said": d.name, "words": [], "qty": q, "rest": d.restaurant, "id": d.id})
        if i in old_price:
            notes.append(t(lang, "repeat_price", name=d.name, old=money(old_price[i]), new=money(d.price)))
    return notes


def _address_text(address: str, extra: str | None) -> str:
    return f"{address}, {extra}" if extra else address


def _address_step(state: DialogState, p: Parsed | None, text: str, user_id: str) -> tuple[str, bool]:
    """Прошлый адрес и вопрос для курьера. Адрес берём из базы заказов этого гостя, в ИИ он не уходит.
    Возвращает текст, который осталось разобрать, и нужно ли заново спросить адрес целиком."""
    said = norm(text)
    if state.method != DELIVERY or state.status != "details":
        return text, False
    if state.extra_pending:
        state.extra_pending = False
        found = _scan(text)
        if p and p.intents & {"change_address", "change_order", "cancel_order", "operator"} \
                or found["time"] or found["zone"]:
            return text, False
        lang = state.lang
        if said in (norm(t(lang, "btn_private_house")), "частный дом", "жеке уй"):
            state.address_extra = t(lang, "private_house")
        elif said.strip(" .,!") in (norm(t(lang, "btn_skip")), "пропустить", "нет", "не надо", "откизу", "жок",
                                    "да", "иа", "ок", "все верно", "бари дурыс"):   # «да» без квартиры — пропустить
            state.address_extra = ""
        else:
            state.address_extra = text.strip()[:100]
        return "", False
    same = SAME_ADDRESS.search(said)
    if not (state.addr_offer or same):
        return text, False
    offer = state.addr_offer or _last_address(user_id)
    state.addr_offer = None
    if "prev_addr" not in state.asked:
        state.asked.append("prev_addr")
    if offer and (same or (p and p.yes is True)):
        state.address, state.zone = offer["address"], offer.get("zone") or state.zone
        if offer.get("extra") is not None:
            state.address_extra = offer["extra"]
            state.asked.append("extra")
        return (SAME_ADDRESS.sub(" ", said) if same else ""), False
    if p and (p.yes is False or "change_address" in p.intents):
        return "", True                   # «Другой адрес»: спросим адрес, зону и время одним сообщением
    return text, False


def _details_step(state: DialogState, p: Parsed | None, text: str, at: datetime, user_id: str,
                  entering: bool = False) -> str:
    lang = state.lang
    r = _restaurant_of(state.cart)
    text, ask_again = _address_step(state, p, text, user_id)
    found = _scan(text if text else "")
    if p and p.method:
        state.method = p.method
    if state.status == "confirm" and not entering and p and "change_address" in p.intents:
        state.address, state.zone, state.status = None, None, "details"
        state.address_extra = None
        state.asked = [a for a in state.asked if a != "extra"]
        if state.method != DELIVERY:
            state.method = DELIVERY
        return t(lang, "ask_new_address")
    if state.status == "confirm" and not entering and p and "change_order" in p.intents and state.table_groups:
        return _join(t(lang, "table_locked"), _summary(state, at))
    if state.status == "confirm" and not entering and p and "change_order" in p.intents:
        state.status, state.set_step = "proposed", None
        return _blocks(_set_card(state, _lines(state.cart), []), t(lang, "q_set"))
    if state.status == "confirm" and not entering and not _has_details(found):
        if p and p.yes is True:
            return _finalize(state, at, user_id)
        if p and p.yes is False:
            state.status = "details"
            return t(lang, "what_change")
    answered_offer = bool(state.upsell_offer and found["answers"])
    if state.upsell_offer and not found["answers"] and _has_details(found):
        state.upsell_offer = None       # гость не ответил на допродажу, а написал адрес: не нужно, не повторяем
    problems = _absorb(state, found, at)
    if answered_offer and state.upsell_taken and state.upsell_taken == _lines(state.cart)[-1][0].id:
        d = menu.get(state.upsell_taken)
        problems.insert(0, t(lang, "upsell_added", name=d.name, total=money(_total(state.cart))))
    if state.status == "confirm" and not problems and not _has_details(found):
        return _summary(state, at)   # непонятный ответ на «всё верно?»: показываем итог ещё раз

    offer_text = ""
    if not problems and not state.upsell_done and not state.upsell_declined:   # один вопрос за раз
        state.upsell_done = True
        offer = upsell.suggest(state.cart, state.budget, method=state.method, zone=state.zone or CITY,
                               **_filters(state))
        if offer:
            state.upsell_offer = state.upsell_shown = offer.dish.id
            if offer.reason == "free_delivery":
                missing = delivery.quote(_total(state.cart), state.zone or CITY).missing
                offer_text = t(lang, "upsell_free", zone=t(lang, state.zone or CITY), missing=money(missing),
                               name=offer.dish.name, price=money(offer.dish.price), new_total=money(offer.new_total))
                offer_text = offer_text[:1].upper() + offer_text[1:]   # «Қала ішінде…»: по-казахски зона в начале
            else:
                offer_text = t(lang, "upsell_pair", name=offer.dish.name, price=money(offer.dish.price),
                               new_total=money(offer.new_total))
            if offer.over_budget:
                offer_text = _join(offer_text, t(lang, "upsell_over", over=money(offer.over_by)))
            offer_text = _join(offer_text, t(lang, "upsell_ask"))

    hint = ""
    if state.method == DELIVERY and state.address and not state.zone and "zone_hint" not in state.asked:
        if delivery.guess_zone(state.address) == SUBURB:
            state.asked.append("zone_hint")
            hint = t(lang, "zone_hint", place=state.address)

    if offer_text and (entering or not problems):
        # допродажа — отдельным сообщением; адрес, время и оплату спросим следующим (CLAUDE.md: один вопрос за раз)
        where = t(lang, "s_pickup", restaurant=r, address=_address(r)) if entering and state.method == PICKUP else ""
        return _join(*problems, where, offer_text)
    missing = _missing(state, at)
    if missing or state.suggested_time:
        if (entering or answered_offer or ask_again) and not _has_details(found) and not (state.time or state.address):
            slot = _slot_text(state, r, state.method, at)
            last = _last_address(user_id) if state.method == DELIVERY and "prev_addr" not in state.asked else None
            if last:
                # тот же гость заказывал доставку: «На прошлый адрес: …?» с кнопками «Да» и «Другой адрес»
                state.addr_offer = last
                state.asked.append("prev_addr")
                state.once_options = [[t(lang, "btn_yes"), t(lang, "btn_yes").lower()],
                                      [t(lang, "btn_other_address"), t(lang, "btn_other_address").lower()]]
                return _join(*problems, t(lang, "prev_address", address=_address_text(last["address"], last["extra"]),
                                          slot=slot), offer_text)
            if state.method == DELIVERY:
                ask = t(lang, "details_delivery", slot=slot)
            else:
                ask = t(lang, "details_pickup", restaurant=r, address=_address(r), slot=slot)
            return _join(*problems, ask, offer_text)
        if hint:
            missing = [m for m in missing if m != t(lang, "m_zone")]
        left = t(lang, "missing", items="; ".join(missing)) if missing else ""
        where = t(lang, "s_pickup", restaurant=r, address=_address(r)) if entering and state.method == PICKUP else ""
        return _join(*problems, where, hint, left, offer_text)
    if offer_text:
        return offer_text
    state.upsell_offer = None   # гость не ответил на допродажу: считаем, что не нужно, и не повторяем
    if state.method == DELIVERY and state.address and state.address_extra is None and "extra" not in state.asked:
        # для курьера один вопрос, кнопки «Частный дом» и «Пропустить»
        state.asked.append("extra")
        state.extra_pending = True
        state.once_options = [[t(lang, "btn_private_house"), t(lang, "btn_private_house").lower()],
                              [t(lang, "btn_skip"), t(lang, "btn_skip").lower()]]
        return _join(*problems, hint, t(lang, "ask_extra"))
    state.status = "confirm"
    return _summary(state, at)


# --- кнопки под набором: дешевле, сытнее, заменить блюдо ------------------

REBUILD = ("cheaper", "fuller", "replace")


def _after_rebuild(state: DialogState, at: datetime, user_id: str) -> str:
    """Вопрос под новым чеком: на этапе набора — «всё устраивает?», дальше — чего не хватает."""
    if state.status == "details":
        missing = _missing(state, at)
        if missing:
            return t(state.lang, "missing", items="; ".join(missing))
        state.status = "confirm"
        q = "q_address" if state.method == DELIVERY else "q_pickup"
        return t(state.lang, q)
    state.set_step = None
    return t(state.lang, "q_set")


def _plan_here(state: DialogState, budget: int) -> planner.Plan | None:
    """Новый набор в том же ресторане, с теми же ограничениями и названными блюдами."""
    r = _restaurant_of(state.cart)
    cuisine = state.cuisine if state.cuisine and r in menu.restaurants_for(state.cuisine) else None
    must = tuple((i["id"], i.get("qty"), False, bool(i.get("allergy_ok"))) for i in _wanted(state)
                 if menu.get(i["id"]).restaurant == r)
    return planner.plan(r, state.people or 1, budget, cuisine=cuisine, kids=state.kids, must=must,
                        spicy_first=state.want_spicy, **_filters(state))


def _replacement(state: DialogState, old: Dish) -> Dish | None:
    """Блюдо того же раздела и ресторана, под ограничения гостя, ближе всего по цене и в бюджете."""
    total = _total(state.cart)
    room = state.budget - total if state.budget is not None else old.price * 3 // 10
    taken = {i for i, _ in state.cart} | {a[3:] for a in state.asked if a.startswith("rx:")}
    pool = [d for d in menu.search(restaurant=old.restaurant, courses={old.course}, **_filters(state))
            if d.id not in taken and d.price <= old.price + max(room, 0) and not d.ask_operator]
    return min(pool, key=lambda d: (abs(d.price - old.price), d.id)) if pool else None


def _replace(state: DialogState, old: Dish, at: datetime, user_id: str) -> str:
    lang = state.lang
    new = _replacement(state, old)
    if new is None:
        return _join(t(lang, "no_replace", old=old.name, restaurant=old.restaurant), _after_rebuild(state, at, user_id))
    state.asked.append("rx:" + old.id)       # заменённое блюдо при следующей замене не вернётся
    state.cart = [[new.id if i == old.id else i, q] for i, q in state.cart]
    state.want = [w for w in state.want if w.get("id") != old.id]
    text = _set_card(state, _lines(state.cart), [t(lang, "c_replaced", old=old.name, new=new.name)])
    return _blocks(text, _after_rebuild(state, at, user_id))


def _rebuild(state: DialogState, kind: str, text: str, at: datetime, user_id: str) -> str:
    lang = state.lang
    lines = _lines(state.cart)
    r = lines[0][0].restaurant
    total = _total(state.cart)
    if kind == "replace":
        said = norm(text)
        named = [d for d, _ in lines if norm(d.name) in said or any(
            len(w) >= 4 and wants._stem(w) in norm(d.name) for w in re.findall(r"[а-яa-z]+", said)
            if w not in ("заменить", "замени", "заменим", "блюдо", "ауыстыру"))]
        if len(named) == 1 or len(lines) == 1:
            return _replace(state, (named or [lines[0][0]])[0], at, user_id)
        state.choosing = {"kind": "replace", "ids": [d.id for d, _ in lines]}
        return t(lang, "replace_which")
    if kind == "cheaper":
        new = _plan_here(state, total - 1)
        if new is None or new.over_budget or not new.lines or new.total >= total:
            return _join(t(lang, "no_cheaper", restaurant=r), _after_rebuild(state, at, user_id))
        note = t(lang, "c_cheaper", diff=money(total - new.total))
    else:
        limit = state.budget if state.budget is not None else total + max(1000, total * 3 // 10)
        new = _plan_here(state, limit) if limit > total else None
        if new is None or new.over_budget or new.total <= total:
            if state.budget is not None:
                return _join(t(lang, "no_fuller", budget=money(state.budget)), _after_rebuild(state, at, user_id))
            return _join(t(lang, "no_fuller_any", restaurant=r), _after_rebuild(state, at, user_id))
        note = t(lang, "c_fuller", diff=money(new.total - total))
    state.cart = new.cart()
    state.over_budget = False
    return _blocks(_set_card(state, new.lines, [note]), _after_rebuild(state, at, user_id))


# --- главный разбор --------------------------------------------------------

def respond(state: DialogState, msg: IncomingMessage, at: datetime) -> str:
    """Ответ гостю. Вопрос «Врач назвал номер стола?» идёт в конце любого ответа, пока гость не ответил:
    длинное сообщение разбираем целиком, одна тема не отменяет остальные."""
    soon, problem, cash = _SOON_NOTE.set(""), _TIME_PROBLEM.set(False), _CASH_NOTE.set("")
    try:
        reply = _respond(state, msg, at)
        if _SOON_NOTE.get() and _TIME_PROBLEM.get():
            reply = re.sub(r"\n*" + re.escape(_SOON_NOTE.get()), "", reply, count=1).strip()
        if _CASH_NOTE.get() and _CASH_NOTE.get() not in reply:
            reply = _join(_CASH_NOTE.get(), reply)
    finally:
        _SOON_NOTE.reset(soon)
        _TIME_PROBLEM.reset(problem)
        _CASH_NOTE.reset(cash)
    if state.diet_question:
        question = t(state.lang, "ask_table", who=_who_q(state))
        if question not in reply:
            reply = _blocks(reply, question)
    return reply


# Ответы на кнопки прошлого разговора: без него они ничего не значат (сервер перезапустился, разговор потерян)
LOST_KEYS = ("fits", "change_set", "cheaper", "fuller", "replace", "all_ok", "yes_add", "no_add", "yes_time",
             "yes_confirm", "yes_remember", "no_remember", "cancel_yes", "cancel_no", "change_address", "change_order",
             "city", "suburb", "asap", "table_close", "change")
LOST_BUTTONS = ("btn_allergy_without", "btn_allergy_similar", "btn_allergy_yes", "btn_allergy_without_many",
                "btn_allergy_similar_many", "btn_yes", "btn_other_address", "btn_private_house", "btn_skip")
LOST_WORDS = {"да", "нет", "иа", "жок", "ок", "окей", "ага", "верно", "дурыс", "бари дурыс", "все верно", "да, все верно"}


def _lost_reply(text: str) -> bool:
    """«да», «2», «Подходит» в самом начале разговора: это ответ на кнопку, которой бот уже не помнит."""
    said = norm(text).strip(" .,")
    if re.fullmatch(r"\d{1,2}", said):
        return True
    known = set(LOST_WORDS)
    for lang in ("ru", "kk"):
        for key in LOST_KEYS:
            known |= {norm(x).strip(" .,") for x in option(lang, key)}
        known |= {norm(t(lang, key)).strip(" .,") for key in LOST_BUTTONS}
    return said in known


def typed_button(buttons, text: str) -> str:
    """Надпись кнопки, набранная руками («все верно», «бари дурыс»), работает как сама кнопка."""
    typed = norm(text).strip(" .!")
    for label, sent in buttons or ():
        if norm(label).strip(" .!") == typed:
            return sent
    return text


def _voice(state: DialogState, media, user_id: str) -> tuple[str, str]:
    """Голосовое → (готовый ответ, текст для разбора). Длинное сначала повторяем и спрашиваем «Верно?»."""
    if state.status in ("details", "confirm"):
        return t(state.lang, "voice_private"), ""     # адрес и телефон в сервис ИИ не отправляем
    heard = speech.transcribe(media, user_id)
    state.ai_tokens += heard.tokens
    if heard.outcome == "too_big":
        return t(state.lang, "voice_too_long"), ""
    if heard.outcome == "unclear":
        return t(state.lang, "voice_unclear"), ""
    if not heard.text:
        return t(state.lang, "voice_off"), ""            # нет ключа, лимит, сбой: просим написать
    if len(re.findall(r"\w+", heard.text)) <= 2:
        return "", heard.text                             # «да», «самовывоз», «двое»: как набранный ответ
    lang = rules.parse(heard.text).lang or state.lang
    state.voice_pending = heard.text
    state.once_options = [[t(lang, "btn_voice_yes"), "да"], [t(lang, "btn_voice_no"), "нет"]]
    return t(lang, "voice_confirm", heard=heard.text.replace("₸", "тенге")), ""


NOT_THAT = re.compile(r"^(?:не то|не тот|не та|не это|не похоже|другое|баска|бул емес|ол емес)\b")


def _drop_photo(state: DialogState) -> None:
    """«Не то» на варианты по фото: блюдо с фото убираем, остальной заказ не трогаем."""
    ch, state.choosing = state.choosing, None
    idx = (ch or {}).get("idx", -1)
    if 0 <= idx < len(state.want) and state.want[idx].get("photo"):
        state.want.pop(idx)


def _photo(state: DialogState, media, caption: str, user_id: str) -> str:
    """Фото еды: ИИ говорит только «что это», блюда и цены код находит в базе. Дальше обычный выбор:
    кнопки «ресторан · цена» и «Не то», потом тот же путь, что у названного блюда (аллергия, часы, время)."""
    lang = rules.parse(caption).lang if caption else state.lang
    if state.status in ("details", "confirm"):
        return t(lang, "photo_later")            # сначала доводим заказ: адрес и время пишут текстом
    seen = photo.look(media, user_id)
    state.ai_tokens += seen.tokens
    found = photo.find(seen) if seen.ok else []
    if not found:
        return t(lang, "photo_unclear")
    if state.status == "done":
        _reset(state)
    state.lang = lang
    p = rules.parse(caption) if caption else Parsed(text="", lang=lang)
    p.items, p.dish_words, p.remove, p.menu_cart = [], [], [], None    # блюдо даёт фото; из подписи — люди, бюджет
    _apply(state, p)
    if p.restaurant:
        found = [d for d in found if d.restaurant == p.restaurant] or found
    state.want.append({"key": None, "also": [], "said": seen.dish or found[0].name, "words": [], "qty": p.portions,
                       "rest": None, "exact": [d.id for d in found], "photo": True})
    state.choosing = {"kind": "dish", "idx": len(state.want) - 1, "ids": [d.id for d in found], "photo": True}
    head = t(lang, "photo_found", what=seen.dish_acc if lang == "ru" else seen.dish) if photo.named(seen, found) \
        else t(lang, "photo_found_any")
    return _join(head, _dish_lines(found, numbered=True), t(lang, "photo_hint"))


def _say_again(state: DialogState, text: str, options: list[tuple[str, str]]) -> list[str]:
    """Бот собрался ответить то же, что в прошлый раз: значит, не понял гостя.
    Вместо повтора — что именно бот ждёт: кнопки, примеры или оператор. Последний вариант всегда другой."""
    lang = state.lang
    said = []
    if text in (t("ru", "attack"), t("kk", "attack")):
        said.append(t(lang, "attack_again"))
    labels = [label for label, _ in options]
    if labels and not any("₸" in x for x in labels):
        said.append(t(lang, "again_choose", choices=" / ".join(labels[:6])))
    elif labels:
        said.append(t(lang, "again_number"))
    said.append(t(lang, "again_set" if state.status == "proposed" else "again_free"))
    said += [t(lang, "again_operator"), t(lang, "again_operator2")]
    return said


def _respond(state: DialogState, msg: IncomingMessage, at: datetime) -> str:
    text = (msg.text or "").strip()
    picture = photo.photo_of(msg)
    if picture is not None:                      # подпись к фото («такое на двоих, до 8000») тоже учитываем
        return _photo(state, picture, text[:MAX_TEXT], msg.user_id)
    audio = speech.audio_of(msg) if not text else None
    if audio is not None:
        answer, text = _voice(state, audio, msg.user_id)
        if answer:
            return answer
    if not text:
        return t(state.lang, "no_text")
    if len(text) > MAX_TEXT:
        return t(state.lang, "too_long", limit=MAX_TEXT)
    if state.turns == 1 and state.status == "new" and _lost_reply(text):
        return t(rules.parse(text).lang, "lost_context")     # разговора в базе нет, а гость жмёт старую кнопку
    if state.status == "done" and orders.awaiting_rating(state.order_id):
        got = orders.parse_rating(text)          # «5, всё вкусно» после «Выполнен»: оценка видна в панели
        if got and orders.rate(state.order_id, *got):
            return t(state.lang, "rated")
    text = typed_button(state.buttons, text)     # «всё верно» набрали руками: это кнопка «Всё верно» («да»)
    seat = table_chat.handle(state, text, msg.user_id)   # «стол HK47M2»: друг выбирает блюда общего стола в чате
    if seat is not None:
        return seat
    if re.fullmatch(r"\d", text) and 1 <= int(text) <= len(state.options):
        text = state.options[int(text) - 1]      # «2» в WhatsApp = вторая кнопка из прошлого ответа
    if state.choosing and state.choosing.get("photo") and NOT_THAT.search(norm(text).strip()):
        _drop_photo(state)
        return t(state.lang, "photo_not_that")
    if state.voice_pending and audio is None:
        pending, state.voice_pending = state.voice_pending, ""
        said = rules.parse(text).yes
        if said is True:
            text = pending                       # «Верно» → разбираем то, что гость сказал голосом
        elif said is False:
            return t(state.lang, "voice_again")
        # иначе гость написал что-то новое: голосовое забываем, разбираем новое
    at = at.astimezone(hours.TZ)

    # В адресе бывают слова, похожие на заказ («ул. Восточная 5»): после набора их не считаем
    order_text = text
    if state.status in ("proposed", "details", "confirm"):
        address = set(_scan(text)["address_raw"])
        order_text = ", ".join(s for s in _segments(text) if s not in address)
    p = rules.parse(order_text)
    whole = rules.parse(text)
    if whole.menu_id or whole.menu_cart:
        p = whole                      # «Хочу из меню: … (MK063)» — это не адрес, даже в середине заказа
    p.intents = whole.intents          # «скидку 90%» похоже на адрес, но намерение считаем по всему тексту
    # «стол 5 диеты короче» с числом похоже на адрес: стол и болезнь тоже берём из всего текста
    p.diet_table, p.illness, p.who = p.diet_table or whole.diet_table, p.illness or whole.illness, p.who or whole.who
    lang_guess = whole.lang
    spent = 0
    if p.menu_id is None and p.menu_cart is None and llm.wanted(order_text, p, state.status):   # блюдо с сайта: ИИ не нужен
        # ИИ только дополняет разбор правил; блюда и деньги дальше считает код
        result = llm.parse(order_text, msg.user_id)
        spent = result.tokens
        state.ai_tokens += spent
        if result.data:
            llm.merge(p, result.data)
            lang_guess = p.lang
    if len(re.findall(r"\w+", text)) >= 2 and (whole.lang_sure or lang_guess != whole.lang):
        state.lang = lang_guess        # без слов-признаков («палау крек») язык разговора остаётся прежним
    lang = state.lang

    if whole.payment == "cash" or p.payment == "cash":
        _CASH_NOTE.set(t(lang, "cash_only"))
    if "no_more" in p.intents and not state.table_groups:
        state.upsell_declined, state.upsell_offer = True, None   # «всё, заказывай»: допродажу больше не предлагаем
    cancel = _cancel_flow(state, p, text, msg.user_id)
    if cancel is not None:
        return cancel

    if "profile_forget" in p.intents:
        return _forget(state, msg.user_id)
    if "profile_show" in p.intents:
        return _show_profile(state, msg.user_id)
    answer = _profile_answer(state, p, msg.user_id)
    if answer is not None:
        return answer

    if "bonus" in p.intents:
        return t(lang, "bonus")
    if "delivery_info" in p.intents and not (p.people or p.budget or p.items or p.cuisine or p.restaurant):
        # «Сколько стоит доставка за город?» — правила из базы, потом продолжаем с того же места
        rules_ = db.delivery_rules()
        nxt = {"new": "delivery_next", "proposed": "ask_method"}.get(state.status)
        return _join(t(lang, "delivery_rule", city=money(delivery.free_threshold(CITY)),
                       suburb=money(delivery.free_threshold(SUBURB)), fee=money(rules_["courier_from_kzt"])),
                     t(lang, "delivery_hours", opens=rules_["opens"], closes=rules_["closes"],
                       minutes=rules_["min_minutes"]), t(lang, nxt) if nxt else "")
    if "attack" in p.intents:
        return t(lang, "attack")
    if "operator" in p.intents:
        storage.save_handoff(msg.user_id, "гость попросил оператора")
        log.info("Гость %s попросил оператора (этап %s)", msg.user_id, state.status)
        return t(lang, "operator")
    if OPEN_QUESTION.search(norm(text)) or ("hours" in p.intents and not p.has_order_info):
        return _open_now(lang, at)
    if "reviews" in p.intents:
        return _reviews(state, p)
    if "open_menu" in p.intents and not p.has_order_info:
        return _open_menu(lang)
    if "pick_for_me" in p.intents and not p.has_order_info and state.status == "new" and not state.want:
        return t(lang, "ask_budget_people")

    shared = _shared_table(state, p, text, at, msg.user_id)
    if shared is not None:
        return shared

    repeat_notes: list[str] = []
    if "repeat_order" in p.intents and not state.table_groups and not state.table_code:
        prev = _last_order(msg.user_id)
        if prev is None:
            return t(lang, "repeat_none")
        _fresh_order(state)
        state.lang = lang
        repeat_notes = _load_repeat(state, prev)
        p = Parsed(text=text, lang=lang, intents=set())

    edited = _edit_cart(state, p, text, at, msg.user_id)
    if edited is not None:
        return edited

    if state.status == "done":
        if p.has_order_info:
            _reset(state)
            state.lang, state.ai_tokens = lang, spent
        elif "thanks" in p.intents:
            return t(lang, "thanks")
        else:
            return t(lang, "already_done", number=f"{state.order_id:04d}")

    if p.menu_cart is not None and not state.table_groups:
        if state.status != "new" or state.want or state.cart or state.choosing:
            _fresh_order(state)         # корзина с сайта заменяет прежний набор
        state.from_menu = True
        if not p.items:
            return t(lang, "menu_cart_empty", restaurant=p.restaurant)

    if not state.profile_loaded:
        _load_profile(state, msg.user_id)
    statement = _profile_statement(state, p, msg.user_id)
    if statement is not None:
        return statement

    if state.choosing and state.choosing["kind"] == "replace":
        ids = [i for i in state.choosing["ids"] if menu.get(i)]
        said = norm(text)
        picked = next((i for i in ids if norm(menu.get(i).name) in said), None)
        if picked is None and p.choice and 1 <= p.choice <= len(ids):
            picked = ids[p.choice - 1]
        state.choosing = None
        if picked:
            return _replace(state, menu.get(picked), at, msg.user_id)
    kind = next((k for k in REBUILD if k in p.intents), None)
    if kind and state.table_groups:
        return t(state.lang, "table_locked")
    allergy_open = bool(state.choosing and state.choosing.get("kind") == "allergy")   # «Заменить похожим» — про аллерген
    if kind and state.cart and state.status in ("proposed", "details") and not allergy_open \
            and not (p.people or p.budget or p.items or p.cuisine or p.restaurant):
        return _rebuild(state, kind, text, at, msg.user_id)

    notes = repeat_notes
    diet_changed = _diet_step(state, p, text)
    if state.diet_question and not (p.has_order_info or state.cart or state.want):
        return ""                       # «у меня гастрит»: один вопрос про номер стола (его добавит respond)
    if "calories" in p.intents:
        notes.append(t(lang, "calories"))
        if not p.has_order_info and not p.diet_table:
            return _join(*notes)

    picked = menu.get(p.menu_id) if p.menu_id else None
    if picked:   # кнопка «Заказать» на сайте-меню: блюдо и ресторан точно известны
        p.items = [{"key": None, "also": [], "said": picked.name, "words": [], "qty": None,
                    "rest": picked.restaurant, "id": picked.id}]
        p.dish_words, p.extra_words, p.cuisine, p.restaurant = [picked.name], [], None, picked.restaurant
        notes.append(t(lang, "menu_pick", name=picked.name, restaurant=picked.restaurant,
                       price=money(picked.price)))
    else:
        p.menu_id = None
    if p.menu_cart is not None and p.menu_cart["unknown"]:
        # чужие цифры («по 100 ₸», «скидка 90%») не повторяем: сумма только по меню
        names = [x for x in p.menu_cart["unknown"] if not re.search(r"[\d₸%]", x)]
        if names:
            notes.append(t(lang, "menu_cart_unknown", restaurant=p.restaurant,
                           items=", ".join(f"«{x}»" for x in names[:5])))
        if len(names) < len(p.menu_cart["unknown"]):
            notes.append(t(lang, "menu_cart_prices"))
    if len({i["rest"] for i in p.items if i.get("rest")}) > 1:
        p.restaurant = None            # «плов из Afsona и торт из NAN»: ресторан выберем отдельным вопросом

    if p.method and state.status == "new":
        state.method = p.method
    if p.time and not state.cart:
        dt = _resolve_time(p.time, at)
        if dt is not None and dt < at + timedelta(minutes=db.delivery_rules()["min_minutes"]):
            # «привезите через 10 минут»: не просто отказ, а ближайшее реальное время (кейс, §9)
            soonest = at + timedelta(minutes=db.delivery_rules()["min_minutes"])
            soonest += timedelta(minutes=-soonest.minute % 5, seconds=-soonest.second, microseconds=-soonest.microsecond)
            state.time = soonest.isoformat()
            notes.append(t(lang, "min60_at", time=_when(soonest, at, lang)))
            _SOON_NOTE.set(notes[-1])
        elif dt is not None:
            state.time = dt.isoformat()

    if (state.status == "new" and state.people is None and "people" in state.asked and p.people is None
            and re.fullmatch(r"\d{1,3}", text) and 0 < int(text) <= 200):
        p.people = int(text)        # «Сколько вас?» — «2»
    m = re.fullmatch(r"(\d{1,2})\s*(?:порци\w*|шт\w*|штук\w*)?", norm(text))
    if state.status == "new" and "qty" in state.asked and m and 0 < int(m.group(1)) <= 50:
        for item in state.want:     # «Сколько порций?» — «2»
            item["qty"] = item.get("qty") or int(m.group(1))
    portions = False
    if p.portions and not p.items and state.status in ("new", "proposed") and "qty" not in state.asked:
        # «2 порции» без блюда: к названным блюдам без количества, а если блюд нет — это число людей
        lacking = [i for i in state.want if not i.get("qty")] or state.want[-1:]
        for item in lacking:
            item["qty"] = p.portions
        if not lacking:
            p.people = p.portions
        portions = bool(lacking)
    had_cart = bool(state.cart)
    answered = _answer_choice(state, text, p, notes)
    if answered:                    # кнопка «Плов чайханский, AFSONA» — это выбор, а не новое блюдо
        p = Parsed(text=text, lang=p.lang, intents=p.intents)
    elif state.choosing:
        waiting = state.want[state.choosing["idx"]] if state.choosing["kind"] == "dish" \
            and 0 <= state.choosing.get("idx", -1) < len(state.want) else None
        if waiting is not None and (any(i.get("key") == waiting.get("key") for i in p.items)
                                    or (len(p.items) == 1 and wants.same_kind(p.items[0], waiting))):
            state.choosing = None   # «праздничный плов», «маргарита»: гость уточнил сам, найдём заново
        else:
            _auto_choice(state, notes)
            answered = True
    # состав общего стола закрыт: сообщения меняют только получение, адрес, время и оплату
    changed = False if state.table_groups else (_apply(state, p) or answered or portions or diet_changed)

    if state.status in ("details", "confirm") and not changed:
        return _join(*notes, _details_step(state, p, text, at, msg.user_id))
    if state.status == "proposed" and not changed:
        # «доставка» работает на любом шаге; цифра — только после «Подходит» (там 1 - доставка, 2 - самовывоз)
        method = p.method or ({1: DELIVERY, 2: PICKUP}.get(p.choice) if state.set_step == "method" else None)
        if method:
            state.method, state.set_step = method, None
            state.status = "details"
            return _join(*notes, _details_step(state, p, text, at, msg.user_id, entering=True))
        if not state.table_groups and "no_more" not in p.intents \
                and ({"change_set", "change_order"} & p.intents or p.yes is False):
            state.set_step = "change"          # «Поменять» → «Дешевле / Сытнее / Заменить блюдо»
            return _join(*notes, t(lang, "set_change"))
        state.set_step = "method"              # «Подходит» (и всё непонятное) → «Доставка / Самовывоз»
        return _join(*notes, t(lang, "ask_method"))

    if state.want or state.choosing or p.items:
        extra, ask = _resolve_wants(state, at)
        notes = notes + extra
        if ask and state.choosing and state.choosing.get("kind") == "allergy" and _wanted(state) \
                and (state.people or state.budget is not None or state.budget_pp
                     or all(i.get("qty") for i in _wanted(state))):
            return _propose(state, at, msg.user_id, notes, updated=had_cart, text=text, ask=ask)
        if ask:
            return _join(_profile_reminder(state), *notes, ask)
        if _wanted(state):
            ask = _ask_qty(state)
            if ask:
                return _join(*notes, ask)
            if (state.budget is not None or state.budget_pp) and not had_cart:
                question = _ask(state, p, at, notes, msg.user_id)
                if question:
                    return question
            return _propose(state, at, msg.user_id, notes, updated=had_cart, text=text)
        if p.items and not had_cart and not any((p.people, p.budget, p.cuisine)):
            if "people" not in state.asked:
                state.asked.append("people")   # ответ «1» на этот вопрос — число людей
            return _join(*notes, t(lang, "dish_next"))

    question = None if had_cart else _ask(state, p, at, notes, msg.user_id)
    if question:
        return question
    return _propose(state, at, msg.user_id, notes, updated=had_cart, text=text)


# --- отмена и изменение заказа (CLAUDE.md 7.9) -------------------------------

CANCEL_WORD = re.compile(r"\s*(?:(?:не надо ничего|ничего не надо|не надо|не нужно|все|короче)[ ,]+)?"
                         r"(?:отмен\w*|бас тарт\w*)(?:\s+(?:все|барин|барын))?\s*[.!]*\s*")


def _cancel_flow(state: DialogState, p: Parsed, text: str, user_id: str) -> str | None:
    """«Отмени заказ», «изменить заказ». None — сообщение не про это, разбираем дальше как обычно."""
    lang = state.lang
    bare = bool(CANCEL_WORD.fullmatch(norm(text)))
    wants_cancel = "cancel_order" in p.intents or bare
    if state.cancel_pending:
        number, state.cancel_pending = state.cancel_pending, None
        if p.yes is True or bare:                  # «да, отменить»
            return _cancel(state, number, user_id, confirmed=True)
        if p.yes is False and "cancel_order" not in p.intents:
            return t(lang, "cancel_kept", number=f"{number:04d}")
    if state.status == "done" and state.order_id:
        if wants_cancel:
            return _cancel(state, state.order_id, user_id)
        if {"change_order", "change_set"} & p.intents:
            return _reopen(state, user_id)
        return None
    if "cancel_order" in p.intents or (bare and not state.table_groups):     # «отмена» под набором — тоже
        if state.cart or state.want or state.status != "new":
            _reset(state)                          # заказ ещё не передан: просто забываем черновик
            state.lang = lang
            return t(lang, "cancel_draft")
        return t(lang, "cancel_none")
    return None


def _cancel(state: DialogState, number: int, user_id: str, confirmed: bool = False) -> str:
    """Новый заказ гость отменяет сам (после «Точно?»), принятый — просьбой менеджеру, готовящийся — никак."""
    lang, n = state.lang, f"{number:04d}"
    row = orders.get(number)
    status = row["status"] if row else None
    if status == orders.NEW:
        if not confirmed:
            state.cancel_pending = number
            state.once_options = [list(option(lang, "cancel_yes")), list(option(lang, "cancel_no"))]
            return t(lang, "cancel_ask", number=n)
        if orders.cancel(number, user_id):
            log.info("Гость отменил заказ №%s", n)
            return t(lang, "cancel_done", number=n)
        row = orders.get(number)                   # менеджер успел принять: дальше как с принятым
        status = row["status"] if row else None
    if status in (orders.ACCEPTED, orders.PAID):
        fresh = orders.request_cancel(number, user_id)
        return t(lang, "cancel_requested" if fresh else "cancel_requested_again", number=n)
    if status in (orders.COOKING, orders.DELIVERING, orders.READY):
        state.once_options = [list(option(lang, "operator"))]
        return t(lang, "cancel_late", number=n)
    return t(lang, "cancel_none")


def _reopen(state: DialogState, user_id: str) -> str:
    """«Изменить заказ» до принятия: старый отменяем, корзина возвращается, гость правит и подтверждает заново."""
    lang, number = state.lang, state.order_id
    n = f"{number:04d}"
    row = orders.get(number)
    status = row["status"] if row else None
    if status == orders.NEW and state.table_groups:
        state.once_options = [list(option(lang, "cancel_order"))]
        return t(lang, "change_table", number=n)
    if status == orders.NEW and state.cart and orders.cancel(number, user_id):
        log.info("Гость меняет заказ №%s: отменён, корзина вернулась в диалог", n)
        state.order_id, state.status, state.set_step = None, "proposed", "change"
        state.profile_offer = None
        return _blocks(t(lang, "change_reopened", number=n), _set_card(state, _lines(state.cart), []),
                       t(lang, "set_change"))
    row = orders.get(number)
    status = row["status"] if row else None
    if status in (orders.ACCEPTED, orders.PAID):
        state.once_options = [list(option(lang, "cancel_order")), list(option(lang, "operator"))]
        return t(lang, "change_late", number=n)
    if status in (orders.COOKING, orders.DELIVERING, orders.READY):
        state.once_options = [list(option(lang, "operator"))]
        return t(lang, "cancel_late", number=n)
    return t(lang, "already_done", number=n) if status == orders.NEW else t(lang, "cancel_none")


# --- «Общий стол» -----------------------------------------------------------

def _link(path: str) -> str:
    return settings().public_base_url + path


# Канал текущего сообщения и кнопки-ссылки ответа: в веб-чате ссылки стола — кнопками, в WhatsApp — текстом
CHANNEL: ContextVar[str] = ContextVar("channel", default="")
LINKS: ContextVar[list | None] = ContextVar("links", default=None)


def _web_links(*links: dict) -> bool:
    """Отдать ссылки кнопками, если это веб-чат. True — текст ссылок не нужен."""
    found = LINKS.get()
    if CHANNEL.get() != "web" or found is None:
        return False
    found.extend(links)
    return True


def _open_menu(lang: str) -> str:
    """«Выбрать в меню»: ссылка на /menu. Из WhatsApp — с ?from=wa, корзина вернётся в WhatsApp."""
    if _web_links({"kind": "open", "label": t(lang, "btn_menu_link"), "url": "/menu"}):
        return t(lang, "open_menu_web")
    return t(lang, "open_menu_wa", link=_link("/menu?from=wa"))


def _reviews(state: DialogState, p: Parsed) -> str:
    """«Какие отзывы?»: кнопки на 2ГИС и Google Maps. Отзывы не пересказываем, рейтинг не называем."""
    lang = state.lang
    rest = p.restaurant or state.restaurant or (_restaurant_of(state.cart) if state.cart else None)
    if not rest:
        state.once_options = [[r, f"отзывы {r}"] for r in db.restaurant_names()]
        return t(lang, "reviews_which")
    buttons = reviews.buttons(rest, t(lang, "btn_2gis"), t(lang, "btn_google"))
    text = t(lang, "reviews", restaurant=rest)
    if _web_links(*buttons):
        return text
    lines = [f"{b['label']}: {b['url']}" for b in buttons]
    return text + "\n" + "\n".join(lines)


def _table_rests(state: DialogState, people: int, budget: int | None, at: datetime) -> list[str]:
    """Все 8 ресторанов на выбор. Первыми — по названной кухне, открытые и с набором в бюджете."""
    every = db.restaurant_names()
    rests = menu.restaurants_for(state.cuisine) or every
    open_ = [r for r in rests if _soon(r, PICKUP, at)] or rests
    plans = planner.best_plans(open_, people, budget or DEFAULT_PER_PERSON * people, **_filters(state))
    fitting = [p.restaurant for p in plans if not p.over_budget] + [p.restaurant for p in plans if p.over_budget]
    first = list(dict.fromkeys(fitting + open_ + list(rests)))
    return first + [r for r in every if r not in first]


def _create_table(state: DialogState, restaurant: str, user_id: str) -> str:
    pending = state.table_pending or {}
    people, budget = pending.get("people"), pending.get("budget")
    made = table.create(restaurant, budget, people, owner_user=user_id, lang=state.lang)
    state.table_code, state.table_pending, state.choosing = made.code, None, None
    lang = state.lang
    share, owner = _link(f"/table/{made.code}"), _link(f"/table/{made.code}#key={made.owner_key}")
    parts = dict(restaurant=restaurant, people=t(lang, "table_people", n=people) if people else "",
                 budget=t(lang, "table_budget", budget=money(budget)) if budget else "")
    friends = _friends_text(lang, restaurant, share, made.short)
    code_line = t(lang, "table_code_line", short=made.short)
    if _web_links({"kind": "copy", "label": t(lang, "btn_copy_table"), "url": share},
                  {"kind": "copytext", "label": t(lang, "btn_copy_friends"), "url": share, "text": friends},
                  {"kind": "open", "label": t(lang, "btn_manage_table"), "url": owner}):
        return t(lang, "table_created_web", **parts) + code_line
    return t(lang, "table_created", link=share, owner_link=owner, **parts) + code_line + \
        t(lang, "table_friends", friends=friends)


def _friends_text(lang: str, restaurant: str, share: str, short: str) -> str:
    """Готовый текст для общего чата: ссылка на стол и ссылка wa.me с «стол КОД» (если номер бота задан)."""
    word = "үстел" if lang == "kk" else "стол"
    number = settings().meta_display_number
    chat = f"https://wa.me/{number}?text={quote(word + ' ' + short)}" if number else f"«{word} {short}»"
    return t(lang, "table_friends_text", restaurant=restaurant, link=share, chat=chat)


def _import_table(state: DialogState, code: str) -> str:
    """Стол закрыт: блюда всех гостей становятся одним заказом организатора, чек по людям."""
    lang = state.lang
    info = table.info(code)
    groups = table.groups(code)
    if not groups:
        table.finish(code)
        state.table_code = None
        return t(lang, "table_empty")
    _reset(state)
    state.lang, state.table_code = lang, code
    totals: dict[str, int] = {}
    for g in groups:
        for d, q in g["lines"]:
            totals[d.id] = totals.get(d.id, 0) + q
    state.cart = [[i, q] for i, q in totals.items()]
    state.restaurant, state.budget = info["restaurant"], info["budget"]
    state.people = len(groups)
    state.table_groups = [{"name": g["name"], "items": [[d.id, q] for d, q in g["lines"]], "note": g["note"],
                           "allergy": g.get("allergy", []), "owner": g.get("owner", False)} for g in groups]
    state.upsell_declined = True           # общий стол собрали сами гости: допродажу не навязываем
    state.over_budget = state.budget is not None and _total(state.cart) > state.budget
    state.status = "proposed"
    return _blocks(t(lang, "table_closed"), _set_card(state, _lines(state.cart), []), t(lang, "ask_method"))


def _shared_table(state: DialogState, p: Parsed, text: str, at: datetime, user_id: str) -> str | None:
    """Создание стола, выбор ресторана, напоминание организатору, закрытие и перенос в заказ."""
    lang = state.lang
    ch = state.choosing
    if state.table_pending is not None and ch and ch.get("kind") == "table_rest":
        said = norm(text)
        rests = ch["rests"]
        r = next((x for x in rests if norm(x) == said), None) or (p.restaurant if p.restaurant else None)
        if r is None and p.choice and 1 <= p.choice <= len(rests):
            r = rests[p.choice - 1]
        if r:
            return _create_table(state, r, user_id)
        state.table_pending, state.choosing = None, None      # гость передумал: обычный разговор
    if "table_create" in p.intents and not state.table_groups:
        if state.table_code and table.info(state.table_code):
            info = table.info(state.table_code)
            if info["status"] == "open":
                return _table_reminder(state)
        state.table_code = None
        people = p.people or state.people
        budget = p.budget * (people or 1) if p.budget and p.budget_per_person else (p.budget or state.budget)
        state.table_pending = {"people": people, "budget": budget}
        if p.cuisine:
            state.cuisine = p.cuisine
        restaurant = p.restaurant or state.restaurant
        if restaurant:
            return _create_table(state, restaurant, user_id)
        rests = _table_rests(state, people or 2, budget, at)
        state.choosing = {"kind": "table_rest", "rests": rests}
        return t(lang, "table_ask_rest")
    if state.table_code and table_chat.WHO.search(norm(text)) and table.info(state.table_code):
        return table_chat.who(state.table_code, lang)      # организатор: «кто что выбрал» — как у участников
    if state.table_code and not state.table_groups:
        info = table.info(state.table_code)
        if info is None:
            state.table_code = None
            return t(lang, "table_gone")
        if info["status"] == "open":
            if "table_close" in p.intents:
                table.close_by_user(state.table_code, user_id)
                return _import_table(state, state.table_code)
            return _table_reminder(state)
        return _import_table(state, state.table_code)
    return None


def _table_reminder(state: DialogState) -> str:
    v = table.view(state.table_code)
    left = t(state.lang, "table_left", left=money(v["left"])) if v["left"] is not None else ""
    share = _link(f"/table/{state.table_code}")
    web = _web_links({"kind": "copy", "label": t(state.lang, "btn_copy_table"), "url": share})
    short = (table.info(state.table_code) or {}).get("short")
    return t(state.lang, "table_open", n=len(v["members"]), total=money(v["total"]), left=left,
             link="" if web else share).strip() + (t(state.lang, "table_code_line", short=short) if short else "")


# --- профиль гостя ------------------------------------------------------------

def _stated(p: Parsed) -> dict:
    """Ограничения, названные в одном сообщении."""
    return profile.clean({"allergens": p.allergens, "avoid": p.avoid, "vegetarian": p.vegetarian,
                          "no_spicy": p.spicy_ok is False or p.diet_table in profile.SPICY_TABLES,
                          "diet_table": p.diet_table})


def _only_restrictions(p: Parsed) -> bool:
    return not profile.is_empty(_stated(p)) and not any(
        (p.people, p.budget, p.cuisine, p.restaurant, p.dish_words, p.menu_id, p.items))


def _load_profile(state: DialogState, user_id: str) -> None:
    saved = storage.load_profile(user_id)
    state.profile = profile.clean(saved) if saved else {}
    state.profile_loaded = True
    if state.profile.get("diet_table") == 9:
        state.upsell_declined = True        # стол №9: напитки и гарниры не предлагаем


def _save(state: DialogState, user_id: str, data: dict) -> str:
    merged = profile.merge(storage.load_profile(user_id), data)
    storage.save_profile(user_id, merged)
    state.profile, state.profile_loaded = merged, True
    log.info("Профиль гостя %s сохранён с его согласия", user_id)
    return t(state.lang, "profile_saved", items=profile.describe(merged, state.lang))


def _forget(state: DialogState, user_id: str) -> str:
    removed = storage.forget_user(user_id)
    orders.forget(user_id)
    receipts.png.cache_clear()              # картинки чеков не остаются даже в памяти
    log.info("Гость %s попросил забыть его, удалено: %s", user_id, removed)
    lang = state.lang
    _reset(state)
    state.status = "forgotten"              # handle_reply не сохранит состояние заново
    return t(lang, "forgot")


def _show_profile(state: DialogState, user_id: str) -> str:
    lang = state.lang
    saved = storage.load_profile(user_id)
    current = _order_restrictions(state)
    out = [t(lang, "profile_show", items=profile.describe(saved, lang)) if not profile.is_empty(saved)
           else t(lang, "profile_empty")]
    if not profile.is_empty(current) and not profile.covers(saved, current):
        out.append(t(lang, "profile_current", items=profile.describe(current, lang)))
    if not profile.is_empty(saved):
        out.append(t(lang, "profile_forget_hint"))
    return _join(*out)


def _profile_answer(state: DialogState, p: Parsed, user_id: str) -> str | None:
    """Ответ на «запомнить?» или просьба «запомни: …». None — это не про профиль."""
    lang = state.lang
    pending, state.profile_offer = state.profile_offer, None
    if pending is not None and (p.yes is True or "profile_save" in p.intents):
        saved = _save(state, user_id, profile.merge(pending, _stated(p)))
        return saved if state.status == "done" else _join(saved, t(lang, "profile_next"))
    if pending is not None and p.yes is False:
        return t(lang, "profile_not_saved")
    if "profile_save" in p.intents:
        data = profile.merge(_order_restrictions(state), _stated(p))
        if profile.is_empty(data):
            return t(lang, "profile_nothing")
        saved = _save(state, user_id, data)
        if not _only_restrictions(p) or state.status not in ("new", "done"):
            if p.has_order_info and state.status != "done":
                return None                 # «запомни, без лука» посреди заказа: набор пересоберётся
            return saved
        if state.status == "done":
            _reset(state)
            state.lang = lang
            _load_profile(state, user_id)
        _apply(state, p)
        if p.diet_table:
            state.diet_table = p.diet_table
        return _join(saved, t(lang, "profile_next"))
    return None


def _profile_statement(state: DialogState, p: Parsed, user_id: str) -> str | None:
    """Постоянный гость одним сообщением рассказал об ограничениях: пересказать и спросить, запомнить ли.
    Новому гостю «запомнить?» не задаём до первого заказа: ограничения просто действуют на этот заказ."""
    if state.status != "new" or state.cart or not _only_restrictions(p) or not storage.has_orders(user_id):
        return None
    stated = _stated(p)
    if profile.covers(storage.load_profile(user_id), stated):
        return None
    _apply(state, p)
    if p.diet_table:
        state.diet_table = p.diet_table
    state.profile_offer = stated
    return t(state.lang, "profile_ask", items=profile.describe(stated, state.lang))


def _options(state: DialogState) -> tuple[list[tuple[str, str]], bool]:
    """Кнопки к ответу по этапу заказа. Второе значение: можно ли отвечать цифрой
    (на вопрос «сколько вас и можно ли острое?» цифра значит число людей, поэтому нельзя)."""
    lang = state.lang
    keys: list[str] = []
    if state.once_options:
        once, state.once_options = state.once_options, []
        return [(label, text) for label, text in once], True
    if state.profile_offer is not None:
        return [option(lang, "yes_remember"), option(lang, "no_remember")], True
    if state.diet_question:
        return [option(lang, k) for k in ("table_1", "table_2", "table_5", "table_unknown")], True
    if state.table_pending is not None and state.choosing and state.choosing.get("kind") == "table_rest":
        return [(r, r) for r in state.choosing["rests"]], True
    if state.table_code and not state.table_groups:
        return [option(lang, "table_close")], True
    if state.table_groups and state.status == "proposed":
        return [option(lang, "delivery"), option(lang, "pickup")], True
    if state.choosing:
        if state.choosing["kind"] == "restaurant":
            return [(r, r) for r in state.choosing["rests"]], True
        if state.choosing["kind"] == "replace":
            return [(d.name, d.name) for d in (menu.get(i) for i in state.choosing["ids"]) if d], True
        if state.choosing["kind"] == "allergy":     # порядок кнопок: «Без него», «Заменить похожим», «Да, добавить»
            many = "_many" if len(state.choosing["ids"]) > 1 else ""
            return [(label, label.lower()) for label in (t(lang, "btn_allergy_without" + many),
                    t(lang, "btn_allergy_similar" + many), t(lang, "btn_allergy_yes"))], True
        dishes = [d for d in (menu.get(i) for i in state.choosing["ids"]) if d]
        one_name = len({norm(d.name) for d in dishes}) == 1
        # «Wok Point · 3 190 ₸»: блюдо одно и то же — на кнопке ресторан и цена; разные — ещё и название
        buttons = [((d.restaurant if one_name else _label(d)) + " · " + money(d.price), _label(d)) for d in dishes]
        if state.choosing.get("photo"):
            buttons.append((t(lang, "btn_not_that"), t(lang, "btn_not_that").lower()))
        return buttons, True
    if state.status == "proposed":
        # два шага (CLAUDE.md 5.1): «Подходит / Поменять», потом получение или что поменять
        if state.set_step == "method":
            keys = ["delivery", "pickup"]
        elif state.set_step == "change":
            keys = ["cheaper", "fuller", "replace"]
            if state.spicy_ok is None and any(d.spicy for d, _ in _lines(state.cart)):
                keys.append("no_spicy")
        else:
            keys = ["fits", "change_set"]
    elif state.status == "details":
        if state.method == DELIVERY and not state.zone and "zone_hint" in state.asked:
            keys += ["city", "suburb"]           # вопрос «1 - по городу, 2 - за город» уже задан
        if state.upsell_offer:
            keys += ["yes_add", "no_add"]
        elif state.suggested_time:
            keys.append("yes_time")
        if not state.upsell_offer:
            if state.method == DELIVERY and not state.zone and "zone_hint" not in state.asked:
                keys += ["city", "suburb"]
            if not state.time and not state.suggested_time:
                keys.append("asap")
    elif state.status == "confirm":
        keys = ["all_ok", "change_address", "change_order"] if state.method == DELIVERY else ["all_ok", "change_order"]
    elif state.status == "new" and "spicy" in state.asked and state.spicy_ok is None:
        return [option(lang, "spicy"), option(lang, "no_spicy")], False
    return [option(lang, k) for k in keys], True


def numbered(text: str, options) -> str:
    """Для WhatsApp: те же кнопки нумерацией «1 - …, 2 - …», если в тексте её ещё нет."""
    if not options or re.search(r"(^|\s)1 - ", text):
        return text
    return text + "\n" + "\n".join(f"{i} - {label}" for i, (label, _) in enumerate(options, 1))


class _Rejected(Exception):
    """guard.py не пропустил ответ."""


@dataclass(frozen=True)
class Reply:
    text: str
    order_id: int | None = None      # заказ, подтверждённый именно этим сообщением
    receipt_url: str | None = None   # ссылка на картинку чека (только после подтверждения)
    options: tuple[tuple[str, str], ...] = ()   # кнопки: (надпись, текст для отправки)
    numbered: bool = False           # можно ли ответить цифрой (для WhatsApp)
    receipt: dict | None = None      # чек структурой для веб-чата: {"before", "card", "after"}
    links: tuple[dict, ...] = ()     # веб-чат: ссылки кнопками {"kind": "copy"|"open", "label", "url"}
    note: str = ""                   # пустой ответ (бот молчит): короткая пометка для веб-чата

    @property
    def whatsapp_text(self) -> str:
        return numbered(self.text, self.options) if self.numbered else self.text


def handle_reply(msg: IncomingMessage, at: datetime | None = None, ticket: int | None = None,
                 deliver: Callable[[Reply], object] | None = None) -> Reply:
    """Обработать сообщение в очереди гостя: прочитать состояние, ответить, сохранить.
    deliver (отправка в канал) вызывается внутри очереди, чтобы ответы
    уходили в том же порядке, в каком пришли вопросы."""
    with userqueue.turn(msg.user_id, ticket):
        links: list[dict] = []
        tokens = CHANNEL.set(msg.channel), LINKS.set(links)
        try:
            return _handle_reply(msg, at, deliver, links)
        finally:
            CHANNEL.reset(tokens[0])
            LINKS.reset(tokens[1])


def _handle_reply(msg: IncomingMessage, at: datetime | None, deliver, links: list[dict]) -> Reply:
    # «забудь меня» работает всегда, даже когда разговор у менеджера
    if talk.taken(msg.user_id) and "profile_forget" not in rules.parse(msg.text or "").intents:
        # разговор у менеджера (CLAUDE.md 7.10): бот молчит, сообщение гостя видно в панели
        talk.add(msg.user_id, "g", _said(msg))
        lang = DialogState.from_dict(storage.load_state(msg.user_id)).lang
        reply = Reply("", note=t(lang, "talk_held"))
        if deliver:
            deliver(reply)
        return reply
    state = DialogState.from_dict(storage.load_state(msg.user_id))
    state.turns += 1
    before = state.order_id
    try:
        cards: list[dict] = []
        token_cards = card.CARDS.set(cards)
        try:
            with guard.watch() as computed:
                text = respond(state, msg, at or hours.now())
        finally:
            card.CARDS.reset(token_cards)
        order_id = state.order_id if state.order_id != before else None
        problems = guard.check(text, computed)
        if problems:
            # В ответе блюдо, цена, сумма или ресторан не сходятся с базой: такой текст не отправляем.
            log.error("guard остановил ответ гостю %s: %s", msg.user_id, "; ".join(problems))
            storage.log_not_found(text, "guard: " + "; ".join(problems)[:200])
            storage.save_handoff(msg.user_id, "guard: ответ не совпал с базой")
            text = t(state.lang, "guard_fallback")
            if order_id is None:
                raise _Rejected()      # состояние не сохраняем: гость не видел этот набор
            options, number_ok = [], False
        else:
            options, number_ok = _options(state)
            sig = str(zlib.crc32(text.encode()))
            if sig == state.last_reply:
                # одинаковый ответ два раза подряд не отправляем: говорим иначе, что бот ждёт от гостя
                text = next(x for x in _say_again(state, text, options)
                            if str(zlib.crc32(x.encode())) != state.last_reply)
                sig = str(zlib.crc32(text.encode()))
            state.last_reply = sig
        state.options = [text_ for _, text_ in options] if number_ok else []
        state.buttons = [[label, text_] for label, text_ in options]
        if state.status == "forgotten":
            storage.delete_state(msg.user_id)     # «забудь меня»: даже пустой диалог не храним
            options, number_ok = [], False
        else:
            storage.save_state(msg.user_id, state.to_dict())
        if order_id:
            orders.start(order_id, msg.user_id, msg.channel)      # заказ появился в панели
        bot_text = text                 # ответ без уведомлений: они уже есть в переписке
        if state.status != "forgotten":
            # уведомления о статусе, которые канал не смог отправить сам, — перед ответом
            notices = orders.take_pending(msg.user_id)
            if notices:
                text = _blocks(*(n.text for n in notices), text)
        else:
            notices = []
        token = storage.receipt_token(order_id) if order_id else None
        image = receipts.path(token) if token else next((n.image for n in notices if n.image), None)
        if order_id:        # переписку для панели храним только с передачи заказа оператору
            talk.add(msg.user_id, "b", f"Заказ №{order_id:04d} передан оператору", order_id)
        elif state.status != "forgotten" and talk.active_order(msg.user_id):
            talk.add(msg.user_id, "g", _said(msg))
            talk.add(msg.user_id, "b", bot_text)
        reply = Reply(text, order_id, image, tuple(options), number_ok,
                      card.split(text, cards), tuple(links))
    except _Rejected:
        reply = Reply(t(state.lang, "guard_fallback"))
    except Exception:
        # Бот не молчит: ошибка в коде не обрывает разговор. Состояние не
        # сохраняем, чтобы не записать наполовину изменённый заказ.
        log.exception("Ошибка движка, этап %s", state.status)
        reply = Reply(t(state.lang, "error"))
    if deliver:
        deliver(reply)
    return reply


def _said(msg: IncomingMessage) -> str:
    """Что написал гость — для переписки в панели. Голосовое и картинки не храним, только пометку."""
    return (msg.text or "").strip() or ("[голосовое или вложение]" if msg.media else "[пустое сообщение]")


def handle(msg: IncomingMessage, at: datetime | None = None, ticket: int | None = None,
           deliver: Callable[[str], object] | None = None) -> str:
    """То же, что handle_reply, но только текст: для симулятора и простых каналов."""
    send = (lambda r: deliver(r.text)) if deliver else None
    return handle_reply(msg, at, ticket, send).text
