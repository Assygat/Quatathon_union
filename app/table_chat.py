"""«Общий стол» прямо в чате: друг пишет боту «стол HK47M2» (или «үстел HK47M2»).

Зачем: не у всех получается открыть ссылку, а в WhatsApp удобнее просто написать. Корзина та же,
что на странице /table: блюда пишем через table.add / table.remove / table.pick_for, поэтому
проверки одни и те же (ресторан стола, бюджет в одной транзакции, аллергия только с явного «да»).

Шаги: код → имя и ограничения («Аня, аллергия на орехи») → блюда. Команды: название блюда
(можно с количеством), цифра из списка, «убрать», «подбери мне», «готово», «выйти».
Чужие ограничения не показываем: гость видит только свои блюда, сумму и остаток бюджета.
Неверных кодов не больше 5 за 10 минут (table.wrong_blocked).
"""

from __future__ import annotations

import re

from app import menu, menu_cart, rules, table
from app.state import DialogState
from app.templates import items_text, money, t
from app.text import norm

LEAVE = re.compile(r"^(?:выйти|выйду|выхожу|уйти|ухожу|выход|шыгу|шыгамын|шыгып)\b")
DONE = re.compile(r"^(?:готово|готов[аы]?|всё|все|выбрал\w*|дайын|болды|битти|таңдадым|тандадым)\b")
PICK = re.compile(r"подбер\w*|подобра\w*|выбери мне|сам выбери|танда\w* бер|маган танда")
REMOVE = re.compile(r"^(?:убер\w*|убрат\w*|удал\w*|не надо|алып таста\w*|алып тастау|кажет емес)")
SIMILAR = re.compile(r"замен|похож|ауыстыр|уксас")
NO = re.compile(r"^\s*(?:нет|неа|не надо|не нужно|не хочу|жок|no)\b|\bбез\s+(?:него|нее|них|этого)\b|^онсыз")
YES = re.compile(r"^\s*(?:да|ага|иа|ия|yes)\b|\bдобав|\bкосу\b|\bкосыныз\b")
NOT_CONSENT = re.compile(r"подход|верно|устраива|дурыс|унайды|\bнорм")
NAME_PREFIX = re.compile(r"^(?:меня зовут|зовут|я|это|менин атым|атым|мен)\s+", re.I)
LIST = 5


def _restricted(r: dict) -> bool:
    return bool(r.get("allergens") or r.get("avoid") or r.get("vegetarian") or r.get("no_spicy")
                or r.get("diet_table") or r.get("soft"))


def _buttons(lang: str, *keys: str) -> list[list[str]]:
    return [[t(lang, k), t(lang, k).lower()] for k in keys]


def handle(state: DialogState, text: str, user_id: str) -> str | None:
    """Ответ участнику стола или None, если сообщение не про стол."""
    words = re.findall(r"\w+", text)
    if len(words) >= 2:
        state.lang = rules.parse(text).lang or state.lang
    lang = state.lang
    code = table.short_in(text)
    if code:
        return _enter(state, code, user_id, lang)
    seat = state.seat
    if not seat or seat.get("step") == "done":
        return None
    info = table.info(seat["code"])
    if info is None:
        state.seat = None
        return t(lang, "tc_gone")
    if info["status"] != "open":
        state.seat = None
        return t(lang, "tc_closed")
    n = norm(text)
    if re.fullmatch(r"\d", n) and not seat.get("choices") and 1 <= int(n) <= len(state.options):
        n = norm(state.options[int(n) - 1])        # «2» в WhatsApp = вторая кнопка
    if LEAVE.search(n):
        if seat.get("secret"):
            table.leave(seat["code"], seat["secret"])
        state.seat = None
        return t(lang, "tc_left")
    if seat["step"] == "name":
        return _name(state, seat, text, lang)
    intents = rules.parse(text).intents
    if {"operator", "attack", "profile_forget", "profile_show", "bonus"} & intents:
        return None                                  # «позовите человека», «скидку 90%» — как обычно
    return _pick_step(state, seat, n, info, lang)


def _enter(state: DialogState, code: str, user_id: str, lang: str) -> str:
    if table.wrong_blocked(user_id):
        return t(lang, "tc_too_many")
    long = table.find_short(code)
    if long is None:
        table.note_wrong(user_id)
        return t(lang, "tc_wrong", code=code, left=table.wrong_left(user_id))
    info = table.info(long)
    if info["status"] != "open":
        return t(lang, "tc_closed")
    budget = t(lang, "tc_budget_line", budget=money(info["budget"])) if info["budget"] else ""
    seat = state.seat
    if seat and seat.get("code") == long and seat.get("secret"):
        seat["step"], seat["choices"], seat["pending"] = "pick", [], None
        state.once_options = _buttons(lang, "btn_tc_pick", "btn_tc_done", "btn_tc_leave")
        return "\n".join(x for x in (t(lang, "tc_back", restaurant=info["restaurant"]), _mine(seat, lang)) if x)
    state.seat = {"code": long, "short": code, "restaurant": info["restaurant"], "step": "name",
                  "secret": None, "choices": [], "pending": None}
    state.once_options = _buttons(lang, "btn_tc_leave")
    return t(lang, "tc_hello", restaurant=info["restaurant"], budget=budget)


def _name(state: DialogState, seat: dict, text: str, lang: str) -> str:
    """«Аня, аллергия на орехи» → имя и ограничения. Имя без ограничений тоже годится."""
    first = NAME_PREFIX.sub("", re.split(r"[,;\n]", text, maxsplit=1)[0].strip())
    name = first
    if _restricted(table.parse_restrictions(first)):
        word = first.split()[0] if first.split() else ""
        name = word if word and not _restricted(table.parse_restrictions(word)) and word.isalpha() \
            and norm(word) not in ("у", "аллергия", "без", "стол", "диета", "не") else ""
    name = table.clean_name(name)
    if len(name) < 2 or not re.search(r"[^\W\d_]", name):
        state.once_options = _buttons(lang, "btn_tc_leave")
        return t(lang, "tc_name_again")
    try:
        joined = table.join(seat["code"], name, text)
    except table.TableError as e:
        state.seat = None
        return t(lang, "tc_full") if e.code == "full" else t(lang, "tc_closed")
    seat["secret"], seat["step"] = joined["member"], "pick"
    r = table.parse_restrictions(text)
    noted = ""
    if _restricted(r):
        noted = t(lang, "noted", items=items_text(lang, r.get("allergens", []) + r.get("avoid", []))
                  if r.get("allergens") or r.get("avoid") else table.describe(r, lang))
    fit = [x for x in table.menu_for(seat["code"], seat["secret"]) if x["fits"]][:LIST]
    seat["choices"] = [x["id"] for x in fit]
    lines = [f"{i} - {x['name']} - {money(x['price'])}" for i, x in enumerate(fit, 1)]
    state.once_options = _buttons(lang, "btn_tc_pick", "btn_tc_done", "btn_tc_leave")
    return "\n".join(x for x in (t(lang, "tc_joined", who=joined["name"]), noted,
                                 t(lang, "tc_list", restaurant=seat["restaurant"]) if lines else "",
                                 "\n".join(lines), t(lang, "tc_how")) if x)


def _mine(seat: dict, lang: str) -> str:
    v = table.view(seat["code"], seat["secret"])
    me = next((m for m in v["members"] if m["mine"]), None)
    if not me or not me["items"]:
        left = t(lang, "tc_left_budget", left=money(v["left"])) if v["left"] is not None else ""
        return t(lang, "tc_mine_empty", left=left).strip()
    left = t(lang, "table_left", left=money(v["left"])) if v["left"] is not None else ""
    items = ", ".join(f"{x['name']} ×{x['qty']}" for x in me["items"])
    return t(lang, "tc_mine", items=items, total=money(me["sum"]), left=left)


def _add(state: DialogState, seat: dict, dish_id: str, qty: int, lang: str, ok: bool = False, mine: bool = True,
         done: list | None = None) -> str:
    """Добавить блюдо через table.add (те же проверки, что на странице). done получает True, если добавлено."""
    d = menu.get(dish_id)
    try:
        table.add(seat["code"], seat["secret"], dish_id, qty, allergy_ok=ok, lang=lang)
    except table.TableError as e:
        if e.code == "allergy":
            seat["pending"], seat["qty"] = dish_id, qty
            seat["similar"] = (e.extra.get("similar") or {}).get("id")
            state.once_options = [[label, label.lower()] for label in (
                t(lang, "btn_allergy_without"), t(lang, "btn_allergy_similar"), t(lang, "btn_allergy_yes"))]
            return e.message
        if e.code == "budget":
            v = table.view(seat["code"], seat["secret"])
            return t(lang, "tc_budget", name=d.name, left=money(max(v["left"] or 0, 0)))
        if e.code in ("closed", "gone"):
            state.seat = None
            return t(lang, "tc_closed")
        return t(lang, "tc_not_found", restaurant=seat["restaurant"])
    seat["choices"], seat["pending"] = [], None
    if done is not None:
        done.append(True)
    state.once_options = _buttons(lang, "btn_tc_pick", "btn_tc_remove", "btn_tc_done")
    note = t(lang, "tc_allergy_ok", name=d.name) if ok else ""
    return "\n".join(x for x in (t(lang, "tc_added", name=d.name, qty=qty, sum=money(d.price * qty)), note,
                                 _mine(seat, lang) if mine else "") if x)


def _allergy_answer(state: DialogState, seat: dict, n: str, lang: str) -> str | None:
    pending = menu.get(seat["pending"])
    if pending is None:
        seat["pending"] = None
        return None
    if SIMILAR.search(n):
        alt = menu.get(seat.get("similar") or "")
        if alt is None:
            seat["pending"] = None
            return t(lang, "allergy_no_similar", restaurant=seat["restaurant"], name=pending.name)
        return "\n".join((t(lang, "allergy_replaced", old=pending.name, new=alt.name),
                          _add(state, seat, alt.id, seat.get("qty") or 1, lang)))
    if NO.search(n):
        seat["pending"] = None
        return t(lang, "allergy_skipped", name=pending.name)
    if YES.search(n) and not NOT_CONSENT.search(n):
        return _add(state, seat, pending.id, seat.get("qty") or 1, lang, ok=True)
    if NOT_CONSENT.search(n) or YES.search(n):
        state.once_options = [[label, label.lower()] for label in (
            t(lang, "btn_allergy_without"), t(lang, "btn_allergy_similar"), t(lang, "btn_allergy_yes"))]
        return t(lang, "allergy_need_yes")
    seat["pending"] = None                               # гость написал другое: блюдо не добавляем
    return None


def _pick_step(state: DialogState, seat: dict, n: str, info: dict, lang: str) -> str:
    if seat.get("pending"):
        answer = _allergy_answer(state, seat, n, lang)
        if answer is not None:
            return answer
    if DONE.search(n):
        seat["step"], seat["choices"] = "done", []
        return "\n".join((_mine(seat, lang), t(lang, "tc_done", code=seat["short"])))
    if PICK.search(n):
        try:
            got = table.pick_for(seat["code"], seat["secret"])
        except table.TableError as e:
            return t(lang, "tc_nothing") if e.code != "budget" else t(lang, "tc_budget_over")
        state.once_options = _buttons(lang, "btn_tc_remove", "btn_tc_done", "btn_tc_leave")
        return "\n".join((t(lang, "tc_picked", items=", ".join(got["added"])), _mine(seat, lang)))
    if REMOVE.search(n) or seat.get("removing"):
        return _remove(state, seat, n, lang)
    if re.fullmatch(r"\d", n) and seat.get("choices"):
        k = int(n)
        if 1 <= k <= len(seat["choices"]):
            return _add(state, seat, seat["choices"][k - 1], 1, lang)
    found = menu_cart.find_in(seat["restaurant"], n)
    if found:
        return _add_found(state, seat, found, lang)
    similar = _search(seat["restaurant"], n)
    if len(similar) == 1:
        return _add(state, seat, similar[0].id, 1, lang)
    if similar:
        return _choose(state, seat, similar, lang)
    state.once_options = _buttons(lang, "btn_tc_pick", "btn_tc_done", "btn_tc_leave")
    return t(lang, "tc_help", restaurant=seat["restaurant"])


def _add_found(state: DialogState, seat: dict, found: list, lang: str) -> str:
    """Несколько блюд в одном сообщении: подходящие добавляем сразу, про блюдо с аллергеном — один вопрос
    в конце. Второе такое блюдо не добавляем и называем: его можно написать отдельно."""
    added, question, pend, skipped, choose, done = [], "", None, [], [], []
    for ids, qty in found[:5]:
        if len(ids) > 1:
            choose = [menu.get(i) for i in ids]
            continue
        out = _add(state, seat, ids[0], qty, lang, mine=False, done=done)
        if state.seat is None:
            return out                                   # стол закрыли
        if seat.get("pending") == ids[0] and pend is None:
            question, pend = out, (seat["pending"], seat.get("qty"), seat.get("similar"))
        elif seat.get("pending") == ids[0]:
            skipped.append(menu.get(ids[0]).name)
        else:
            added.append(out)
        if pend:
            seat["pending"], seat["qty"], seat["similar"] = pend
    parts = added + ([_mine(seat, lang)] if done else [])
    if skipped:
        parts.append(t(lang, "tc_skipped", items=", ".join(f"«{x}»" for x in skipped)))
    if question:
        state.once_options = [[label, label.lower()] for label in (
            t(lang, "btn_allergy_without"), t(lang, "btn_allergy_similar"), t(lang, "btn_allergy_yes"))]
        if choose:
            parts.append(t(lang, "tc_later", name=choose[0].name))
        parts.append(question)
    elif choose:
        parts.append(_choose(state, seat, choose, lang))
        state.once_options = []
    return "\n".join(parts)


def _search(restaurant: str, n: str) -> list[menu.Dish]:
    """«рамен» → блюда этого ресторана, где в названии есть это слово (по началу слова)."""
    stems = [w[:5] for w in re.findall(r"[^\W\d_]{4,}", n)]
    if not stems:
        return []
    dishes = [d for d in menu.all_dishes() if d.restaurant == restaurant and d.course != "соус"]
    hits = [d for d in dishes if all(any(x.startswith(s) for x in re.findall(r"\w+", norm(d.name))) for s in stems)]
    if not hits:
        hits = [d for d in dishes if any(any(x.startswith(s) for x in re.findall(r"\w+", norm(d.name))) for s in stems)]
    return sorted(hits, key=lambda d: (d.price, d.id))[:LIST]


def _choose(state: DialogState, seat: dict, dishes: list, lang: str) -> str:
    dishes = [d for d in dishes if d][:LIST]
    seat["choices"] = [d.id for d in dishes]
    lines = [f"{i} - {d.name} - {money(d.price)}" for i, d in enumerate(dishes, 1)]
    return "\n".join([t(lang, "tc_choose")] + lines)


def _remove(state: DialogState, seat: dict, n: str, lang: str) -> str:
    v = table.view(seat["code"], seat["secret"])
    me = next((m for m in v["members"] if m["mine"]), None)
    items = me["items"] if me else []
    seat["removing"] = False
    if not items:
        return t(lang, "tc_remove_none")
    picked = None
    if re.fullmatch(r"\d", n) and 1 <= int(n) <= len(items):
        picked = items[int(n) - 1]
    else:
        picked = next((x for x in items if norm(x["name"]) in n), None)
        if picked is None:
            stems = [w[:5] for w in re.findall(r"[^\W\d_]{4,}", REMOVE.sub("", n))]
            named = [x for x in items if stems and any(s in norm(x["name"]) for s in stems)]
            picked = named[0] if len(named) == 1 else items[0] if len(items) == 1 else None
    if picked is None:
        seat["removing"] = True
        lines = [f"{i} - {x['name']} ×{x['qty']}" for i, x in enumerate(items, 1)]
        return "\n".join([t(lang, "tc_remove_which")] + lines)
    table.remove(seat["code"], seat["secret"], picked["item_id"])
    state.once_options = _buttons(lang, "btn_tc_pick", "btn_tc_done", "btn_tc_leave")
    return "\n".join((t(lang, "tc_removed", name=picked["name"]), _mine(seat, lang)))
