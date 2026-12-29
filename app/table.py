"""«Общий стол» (CLAUDE.md 7.3): компания собирает один заказ по ссылке.

Как устроено:
- Стол создаёт движок по просьбе организатора («нас 5, бюджет 40 000, создай ссылку»).
  Одинаково в WhatsApp и веб-чате: бот присылает обычную ссылку /table/<код>.
- Участник открывает ссылку без входа, пишет имя и, если хочет, ограничения. Получает свой
  секрет (хранится в его браузере): по нему сервер узнаёт, какие блюда его.
- Права организатора — отдельный секрет из личной ссылки, а не из общей.
- Один стол — один ресторан, поэтому доставка одна и порог бесплатной считается с общей суммы.
- Цены только из базы (menu.get), суммы считает этот модуль. Проверка бюджета и запись блюда идут
  в одной транзакции (BEGIN IMMEDIATE): двое добавляют одновременно — ничего не теряется,
  бюджет не превышается. Превысить бюджет может только организатор, и только явно.
- Стол живёт 3 часа. Участников не больше 20. После закрытия менять блюда нельзя
  (организатор может добрать общее). Имена удаляются вместе со столом.
- Чужие ограничения участники не видят: только сам гость; оператору — короткая пометка.
- Кроме длинной ссылки у стола есть короткий код из 6 знаков («стол HK47M2»): друг пишет его боту
  и выбирает блюда прямо в чате (table_chat.py). Код из букв, одинаковых в латинице и кириллице,
  и цифр 2-9, поэтому его можно набрать с любой раскладки. Неверных кодов не больше 5 за 10 минут.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from contextlib import contextmanager
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from app import diets, hours, menu, profile, rules, storage
from app.templates import items_text, t

LIFETIME = timedelta(hours=3)
MAX_MEMBERS = 20
MAX_QTY = 20
NAME_LEN = 24
# порядок разделов в меню стола: сначала еда на человека, потом общее и напитки
COURSES = ["основное", "комбо", "на компанию", "суп", "завтрак", "детское", "салат", "закуска", "гарнир", "хлеб",
           "выпечка", "десерт", "напиток"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS shared_tables (
    code TEXT PRIMARY KEY, owner_hash TEXT NOT NULL, owner_user TEXT, restaurant TEXT NOT NULL,
    budget INTEGER, people INTEGER, lang TEXT, status TEXT NOT NULL, created_at TEXT, expires_at TEXT,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS table_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL, secret_hash TEXT NOT NULL, name TEXT NOT NULL,
    restrictions TEXT NOT NULL, owner INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS table_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL, member_id INTEGER NOT NULL,
    dish_id TEXT NOT NULL, qty INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS table_members_code ON table_members(code);
CREATE INDEX IF NOT EXISTS table_items_code ON table_items(code);
"""


class TableError(Exception):
    """Понятная гостю причина отказа: стол закрыт, бюджет, чужое блюдо."""

    def __init__(self, code: str, message: str, status: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra or {}


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _schema(con) -> None:
    con.executescript(SCHEMA)
    columns = {c[1] for c in con.execute("PRAGMA table_info(shared_tables)")}
    if "summary" not in columns:
        con.execute("ALTER TABLE shared_tables ADD COLUMN summary TEXT")   # база до 29.12
    if "short" not in columns:
        con.execute("ALTER TABLE shared_tables ADD COLUMN short TEXT")     # короткий код, 29.12
    con.execute("CREATE INDEX IF NOT EXISTS shared_tables_short ON shared_tables(short)")


@contextmanager
def _db(write: bool = False):
    """Соединение с runtime.db. write=True: BEGIN IMMEDIATE — запись по одной, проверка и запись вместе."""
    storage.DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(storage.DB, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA secure_delete = ON")     # удалённые имена затираются в файле базы, а не остаются в нём
        storage.once(con, "table", _schema)
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield con
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def _now() -> datetime:
    return hours.now()


def _purge(con) -> None:
    """Устаревшие столы удаляем целиком, вместе с именами и ограничениями."""
    old = [r["code"] for r in con.execute("SELECT code FROM shared_tables WHERE expires_at < ?",
                                          (_now().isoformat(),))]
    for code in old:
        _delete(con, code)


def _delete(con, code: str) -> None:
    con.execute("DELETE FROM table_items WHERE code = ?", (code,))
    con.execute("DELETE FROM table_members WHERE code = ?", (code,))
    con.execute("DELETE FROM shared_tables WHERE code = ?", (code,))


# --- ограничения участника -----------------------------------------------------

def parse_restrictions(text: str) -> dict:
    """«аллергия на орехи, стол 5, без лука» → профиль ограничений (тот же формат, что у профиля гостя)."""
    text = (text or "")[:200]
    p = rules.parse(text)
    data = profile.clean({"allergens": p.allergens, "avoid": p.avoid, "vegetarian": p.vegetarian,
                          "no_spicy": p.spicy_ok is False or p.diet_table in profile.SPICY_TABLES,
                          "diet_table": p.diet_table})
    data["soft"] = bool(p.illness and not p.diet_table)    # «гастрит» без номера: только мягкие блюда
    return data


def filters_of(r: dict) -> dict:
    tables = diets.tables_of(r.get("diet_table"), r.get("soft", False))
    return dict(no_spicy=r.get("no_spicy", False), allergens=tuple(r.get("allergens", ())),
                avoid=tuple(r.get("avoid", ())), vegetarian=r.get("vegetarian", False),
                diet=tables, diet_strict=bool(r.get("soft")) and not r.get("diet_table"))


def describe(r: dict, lang: str = "ru") -> str:
    text = profile.describe(r, lang)
    if r.get("soft"):
        text = "; ".join(x for x in (text, "мягкие блюда (номер стола назначает врач)") if x)
    return text


def operator_note(r: dict) -> str:
    """Пометка для оператора без лишних подробностей: аллергии называем (это безопасность), стол — нет."""
    parts = []
    if r.get("allergens"):
        parts.append("аллергия: " + ", ".join(r["allergens"]))
    if r.get("avoid"):
        parts.append("без: " + ", ".join(r["avoid"]))
    if r.get("no_spicy"):
        parts.append("без острого")
    if r.get("vegetarian"):
        parts.append("вегетарианское")
    if r.get("diet_table") or r.get("soft"):
        parts.append("особое питание")
    return "; ".join(parts)


def clean_name(name: str) -> str:
    """Имя или псевдоним: без цифр-сумм, звёздочек и переносов, чтобы не путать чек и guard."""
    name = re.sub(r"[*_~`₸×:\n\r\t<>]", " ", name or "")
    name = re.sub(r"\d{3,}", "", name)
    name = re.sub(r"\s+", " ", name).strip()[:NAME_LEN]
    return name


# --- создание и чтение -----------------------------------------------------------

@dataclass(frozen=True)
class Created:
    code: str
    owner_key: str
    short: str = ""


# --- короткий код «стол HK47M2» ---------------------------------------------------------------
# Буквы, которые в латинице и кириллице пишутся одинаково (A В С Е Н К М Р Т Х), и цифры без 0 и 1:
# гость наберёт код с любой раскладки и не спутает O с 0. 18^6 — около 34 млн вариантов.
SHORT_LETTERS, SHORT_DIGITS = "ABCEHKMPTX", "23456789"
SHORT_LEN = 6
CYR_TO_LAT = str.maketrans("АВСЕНКМРТХавсенкмртх", "ABCEHKMPTXABCEHKMPTX")
SHORT_IN_TEXT = re.compile(r"(?:^|[\s,.:!])(?:стол\w*|үстел\w*|устел\w*|table)\s*(?:№|#|код\w*|коды)?\s*"
                           r"([0-9A-Za-zА-Яа-яЁё]{6})(?![0-9A-Za-zА-Яа-яЁё])", re.I)
WRONG_LIMIT, WRONG_WINDOW, WRONG_GLOBAL = 5, timedelta(minutes=10), 60
_wrong: dict[str, deque] = {}


def _new_short(con) -> str:
    while True:
        chars = [secrets.choice(SHORT_LETTERS), secrets.choice(SHORT_DIGITS)] + \
                [secrets.choice(SHORT_LETTERS + SHORT_DIGITS) for _ in range(SHORT_LEN - 2)]
        secrets.SystemRandom().shuffle(chars)
        code = "".join(chars)
        if not con.execute("SELECT 1 FROM shared_tables WHERE short = ?", (code,)).fetchone():
            return code


def short_in(text: str) -> str | None:
    """«стол hk47m2», «үстел НК47М2» → «HK47M2». Шесть знаков, хотя бы одна буква и одна цифра
    (иначе это «стол 5» по диете или «стол закрыт»). Код может быть и неверным: это проверит find_short."""
    m = SHORT_IN_TEXT.search(text or "")
    if not m:
        return None
    code = m.group(1).translate(CYR_TO_LAT).upper()
    if not (re.search(r"\d", code) and re.search(r"[A-ZА-ЯЁ]", code)):
        return None
    return code


def wrong_blocked(user: str) -> bool:
    """Больше 5 неверных кодов за 10 минут у гостя (или 60 у всех вместе) — коды не принимаем."""
    edge = _now() - WRONG_WINDOW
    for q in _wrong.values():
        while q and q[0] < edge:
            q.popleft()
    mine = _wrong.get(user, ())
    return len(mine) >= WRONG_LIMIT or sum(len(q) for q in _wrong.values()) >= WRONG_GLOBAL


def note_wrong(user: str) -> None:
    _wrong.setdefault(user, deque()).append(_now())


def wrong_left(user: str) -> int:
    return max(WRONG_LIMIT - len(_wrong.get(user, ())), 0)


def find_short(code: str) -> str | None:
    """Короткий код → длинный код стола. None — нет такого или стол устарел."""
    if not code or set(code) - set(SHORT_LETTERS + SHORT_DIGITS) or len(code) != SHORT_LEN:
        return None
    with _db() as con:
        row = con.execute("SELECT code FROM shared_tables WHERE short = ? AND expires_at >= ?",
                          (code, _now().isoformat())).fetchone()
    return row["code"] if row else None


def create(restaurant: str, budget: int | None, people: int | None, owner_user: str = "",
           lang: str = "ru") -> Created:
    if restaurant not in {d.restaurant for d in menu.all_dishes()}:
        raise TableError("restaurant", "Такого ресторана нет в базе.")
    code, key = secrets.token_urlsafe(12), secrets.token_urlsafe(24)
    now = _now()
    with _db(write=True) as con:
        _purge(con)
        short = _new_short(con)
        con.execute("INSERT INTO shared_tables (code, owner_hash, owner_user, restaurant, budget, people, lang, "
                    "status, created_at, expires_at, summary, short) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, ?)",
                    (code, _hash(key), owner_user, restaurant, budget, people, lang, now.isoformat(),
                     (now + LIFETIME).isoformat(), short))
    return Created(code, key, short)


def _table(con, code: str):
    row = con.execute("SELECT * FROM shared_tables WHERE code = ?", (code or "",)).fetchone()
    if row is None or row["expires_at"] < _now().isoformat():
        raise TableError("gone", "Стол не найден: он закрыт или прошло больше 3 часов.", 404)
    return row


def _member(con, code: str, secret: str | None):
    if not secret:
        return None
    return con.execute("SELECT * FROM table_members WHERE code = ? AND secret_hash = ?",
                       (code, _hash(secret))).fetchone()


def is_owner(row, key: str | None) -> bool:
    return bool(key) and secrets.compare_digest(row["owner_hash"], _hash(key))


def _total(con, code: str) -> int:
    total = 0
    for it in con.execute("SELECT dish_id, qty FROM table_items WHERE code = ?", (code,)):
        d = menu.get(it["dish_id"])
        total += d.price * it["qty"] if d else 0
    return total


def info(code: str) -> dict | None:
    """Стол без секретов (для движка): ресторан, бюджет, статус, владелец-чат. None — нет или устарел."""
    try:
        with _db() as con:
            row = _table(con, code)
            return {k: row[k] for k in ("code", "restaurant", "budget", "people", "status", "owner_user", "lang", "short")}
    except TableError:
        return None


def view(code: str, member_secret: str | None = None, owner_key: str | None = None) -> dict:
    """Что видит участник: общая корзина по людям, итог и остаток. Чужие ограничения не показываем."""
    with _db() as con:
        row = _table(con, code)
        if row["status"] == "ordered":
            # состав из снимка: имена, блюда и суммы, без ограничений; удаляется вместе со столом через 3 часа
            snap = json.loads(row["summary"] or "{}")
            total, budget = snap.get("total", 0), row["budget"]
            return {"code": code, "status": "ordered", "restaurant": row["restaurant"],
                    "members": snap.get("members", []), "total": total, "budget": budget,
                    "left": budget - total if budget is not None else None, "owner": False, "me": None,
                    "message": "Заказ оформлен: организатор передал его в ресторан. Менять уже нечего."}
        me = _member(con, code, member_secret)
        members = con.execute("SELECT * FROM table_members WHERE code = ? ORDER BY id", (code,)).fetchall()
        items = con.execute("SELECT * FROM table_items WHERE code = ? ORDER BY id", (code,)).fetchall()
    people, total = [], 0
    for m in members:
        mine = [i for i in items if i["member_id"] == m["id"]]
        lines = []
        for i in mine:
            d = menu.get(i["dish_id"])
            if d:
                lines.append({"item_id": i["id"], "dish_id": d.id, "name": d.name, "qty": i["qty"],
                              "price": d.price, "sum": d.price * i["qty"]})
        s = sum(x["sum"] for x in lines)
        total += s
        people.append({"name": m["name"], "items": lines, "sum": s, "mine": bool(me and me["id"] == m["id"])})
    budget = row["budget"]
    left = budget - total if budget is not None else None
    expires = datetime.fromisoformat(row["expires_at"])
    out = {
        "code": code, "status": row["status"], "restaurant": row["restaurant"], "budget": budget,
        "people_planned": row["people"], "members": people, "total": total, "left": left,
        "owner": is_owner(row, owner_key), "expires_in_min": max(0, int((expires - _now()).total_seconds() // 60)),
        "max_members": MAX_MEMBERS, "me": None, "short": row["short"],
    }
    if me:
        r = json.loads(me["restrictions"])
        out["me"] = {"name": me["name"], "restrictions": describe(r)}
    return out


def menu_for(code: str, member_secret: str | None = None) -> list[dict]:
    """Меню ресторана стола: подходящее этому гостю — выше, неподходящее — внизу с причиной."""
    with _db() as con:
        row = _table(con, code)
        me = _member(con, code, member_secret)
    r = json.loads(me["restrictions"]) if me else {}
    f = filters_of(r)
    fits = {d.id: i for i, d in enumerate(menu.search(restaurant=row["restaurant"], **f))}
    out = []
    for d in menu.all_dishes():
        if d.restaurant != row["restaurant"] or d.course == "соус":
            continue
        why = [] if d.id in fits else _why(d, f)
        out.append({"id": d.id, "name": d.name, "price": d.price, "category": d.category, "course": d.course,
                    "portion": d.portion, "fits": d.id in fits, "why": ", ".join(why),
                    "allergy": bool(menu.allergen_hits(d, f["allergens"])),
                    "ask_kitchen": bool(f["diet"]) and d.id in fits and diets.rank(d.id, f["diet"])[0] == 1})
    course = {c: i for i, c in enumerate(COURSES)}
    out.sort(key=lambda x: (not x["fits"], course.get(x["course"], len(COURSES)), fits.get(x["id"], 10_000), x["price"]))
    return out


def _why(d, f: dict) -> list[str]:
    from app import wants   # здесь, чтобы не было круговой зависимости при импорте
    return wants.why_not(d, **f) or ["не подходит под ограничения"]


# --- изменения (каждое — одна транзакция) ----------------------------------------------

def join(code: str, name: str, restrictions: str = "", owner_key: str | None = None) -> dict:
    name = clean_name(name)
    if not name:
        raise TableError("name", "Напишите имя или псевдоним.")
    r = parse_restrictions(restrictions)
    secret = secrets.token_urlsafe(16)
    with _db(write=True) as con:
        row = _table(con, code)
        if row["status"] != "open":
            raise TableError("closed", "Стол уже закрыт: присоединиться нельзя.", 409)
        count = con.execute("SELECT COUNT(*) FROM table_members WHERE code = ?", (code,)).fetchone()[0]
        if count >= MAX_MEMBERS:
            raise TableError("full", f"За столом уже {MAX_MEMBERS} человек: это максимум.", 409)
        names = {m["name"].lower() for m in con.execute("SELECT name FROM table_members WHERE code = ?", (code,))}
        base, n = name, 2
        while name.lower() in names:            # два «Ани» — «Аня 2»
            name = f"{base[:NAME_LEN - 3]} {n}"
            n += 1
        con.execute("INSERT INTO table_members (code, secret_hash, name, restrictions, owner) VALUES (?, ?, ?, ?, ?)",
                    (code, _hash(secret), name, json.dumps(r, ensure_ascii=False), int(is_owner(row, owner_key))))
    return {"member": secret, "name": name, "restrictions": describe(r)}


def add(code: str, member_secret: str, dish_id: str, qty: int = 1, owner_key: str | None = None,
        allow_over: bool = False, allergy_ok: bool = False, lang: str = "ru") -> dict:
    return add_many(code, member_secret, [(dish_id, qty)], owner_key, allow_over, allergy_ok, lang)


def allergy_question(d: menu.Dish, allergens, lang: str = "ru") -> str:
    """Тот же вопрос, что в чате: «В описании «Салат «Сарбон»» указано: грецкий орех, а у вас аллергия на орехи»."""
    hits = menu.allergen_hits(d, allergens)
    if lang == "kk":
        on = items_text(lang, allergens)
        named = [a for a, k, _ in hits if k == "named"]
        maybe = [a for a, _, _ in hits]
    else:
        on = ", ".join({"рыба": "рыбу", "соя": "сою"}.get(a, a) for a in allergens)
        named = [w for _, k, w in hits if k == "named"]
        maybe = [a for a, _, _ in hits]
    if named:
        return t(lang, "allergy_gate_named", name=d.name, what=items_text(lang, dict.fromkeys(named)), allergen=on)
    return t(lang, "allergy_gate_maybe", name=d.name, what=items_text(lang, dict.fromkeys(maybe)), allergen=on)


def similar_for(d: menu.Dish, f: dict, taken: set[str]) -> menu.Dish | None:
    """«Заменить похожим»: тот же раздел этого ресторана, аллерген гостя не назван, состав известен, цена ближе."""
    from app import wants   # здесь, чтобы не было круговой зависимости при импорте
    first = d.name.lower().split()[0]
    pool = [x for x in menu.all_dishes() if x.restaurant == d.restaurant and x.course == d.course and x.id != d.id
            and x.id not in taken and not x.ask_operator and (x.description or "").strip()
            and not wants.why_not(x, **{**f, "diet": (), "diet_strict": False})]
    return min(pool, key=lambda x: (x.name.lower().split()[0] != first, abs(x.price - d.price), x.id), default=None)


def add_many(code: str, member_secret: str, lines, owner_key: str | None = None, allow_over: bool = False,
             allergy_ok: bool = False, lang: str = "ru") -> dict:
    """Добавить блюда гостю. Всё или ничего: бюджет проверяется и блюда пишутся в одной транзакции."""
    with _db(write=True) as con:
        row = _table(con, code)
        me = _member(con, code, member_secret)
        if me is None:
            raise TableError("member", "Сначала напишите имя: так видно, чьё блюдо.", 403)
        owner = is_owner(row, owner_key)
        if row["status"] != "open" and not (owner and row["status"] == "closed"):
            raise TableError("closed", "Стол закрыт: менять заказ нельзя.", 409)
        add_sum = 0
        allergens = tuple(json.loads(me["restrictions"]).get("allergens", ()))
        for dish_id, qty in lines:
            d = menu.get(dish_id)
            if d is None or d.restaurant != row["restaurant"]:
                raise TableError("dish", "Такого блюда нет в меню этого ресторана.")
            if allergens and menu.allergen_hits(d, allergens) and not allergy_ok:
                # гость выбрал блюдо со своим аллергеном: не добавляем, а спрашиваем (как в чате)
                alt = similar_for(d, filters_of(json.loads(me["restrictions"])), set())
                raise TableError("allergy", allergy_question(d, allergens, lang), 409, {
                    "dish": d.id, "similar": {"id": alt.id, "name": alt.name, "price": alt.price} if alt else None})
            if not 1 <= int(qty) <= MAX_QTY:
                raise TableError("qty", f"Количество от 1 до {MAX_QTY}.")
            add_sum += d.price * int(qty)
        total = _total(con, code)
        budget = row["budget"]
        if budget is not None and total + add_sum > budget and not (owner and allow_over):
            left = max(budget - total, 0)
            raise TableError("budget", f"Не помещается в общий бюджет: осталось {left:,} ₸.".replace(",", " "), 409)
        for dish_id, qty in lines:
            same = con.execute("SELECT id FROM table_items WHERE code = ? AND member_id = ? AND dish_id = ?",
                               (code, me["id"], dish_id)).fetchone()
            if same:
                con.execute("UPDATE table_items SET qty = MIN(qty + ?, ?) WHERE id = ?", (int(qty), MAX_QTY, same["id"]))
            else:
                con.execute("INSERT INTO table_items (code, member_id, dish_id, qty) VALUES (?, ?, ?, ?)",
                            (code, me["id"], dish_id, int(qty)))
        return {"total": total + add_sum, "left": budget - total - add_sum if budget is not None else None}


def remove(code: str, member_secret: str, item_id: int, owner_key: str | None = None) -> None:
    """Участник удаляет только своё. После закрытия — только организатор (своё и общее)."""
    with _db(write=True) as con:
        row = _table(con, code)
        me = _member(con, code, member_secret)
        item = con.execute("SELECT * FROM table_items WHERE id = ? AND code = ?", (item_id, code)).fetchone()
        if item is None:
            raise TableError("item", "Этого блюда уже нет.", 404)
        if me is None or item["member_id"] != me["id"]:
            raise TableError("not_yours", "Удалять можно только свои блюда.", 403)
        if row["status"] != "open" and not (is_owner(row, owner_key) and row["status"] == "closed"):
            raise TableError("closed", "Стол закрыт: менять заказ нельзя.", 409)
        con.execute("DELETE FROM table_items WHERE id = ?", (item_id,))


def set_restrictions(code: str, member_secret: str, text: str) -> dict:
    """Ограничения, названные позже («аллергия на рыбу» вторым сообщением): добавляем к прежним."""
    new = parse_restrictions(text)
    with _db(write=True) as con:
        _table(con, code)
        me = _member(con, code, member_secret)
        if me is None:
            raise TableError("member", "Сначала напишите имя: так видно, чьё блюдо.", 403)
        r = json.loads(me["restrictions"])
        for key in ("allergens", "avoid"):
            r[key] = list(dict.fromkeys(list(r.get(key, [])) + list(new.get(key, []))))
        for key in ("vegetarian", "no_spicy", "soft"):
            r[key] = bool(r.get(key) or new.get(key))
        r["diet_table"] = new.get("diet_table") or r.get("diet_table")
        con.execute("UPDATE table_members SET restrictions = ? WHERE id = ?", (json.dumps(r, ensure_ascii=False), me["id"]))
    return r


def leave(code: str, member_secret: str) -> None:
    """«Выйти» в чате: гость уходит из-за стола, его блюда и имя удаляются. После закрытия — нельзя."""
    with _db(write=True) as con:
        row = _table(con, code)
        me = _member(con, code, member_secret)
        if me is None:
            return
        if row["status"] != "open":
            raise TableError("closed", "Стол закрыт: менять заказ нельзя.", 409)
        con.execute("DELETE FROM table_items WHERE code = ? AND member_id = ?", (code, me["id"]))
        con.execute("DELETE FROM table_members WHERE id = ?", (me["id"],))


def pick_for(code: str, member_secret: str) -> dict:
    """«Подбери мне»: блюдо под ограничения гостя на его долю оставшегося бюджета."""
    with _db() as con:
        row = _table(con, code)
        me = _member(con, code, member_secret)
        if me is None:
            raise TableError("member", "Сначала напишите имя: так видно, чьё блюдо.", 403)
        r = json.loads(me["restrictions"])
        total = _total(con, code)
        rows = con.execute("SELECT member_id, dish_id FROM table_items WHERE code = ?", (code,)).fetchall()
        with_items = {m for m, _ in rows}
        taken = {d for _, d in rows}
        members = con.execute("SELECT COUNT(*) FROM table_members WHERE code = ?", (code,)).fetchone()[0]
    planned = max(row["people"] or 0, members)
    waiting = max(planned - len(with_items - {me["id"]}), 1)
    share = (row["budget"] - total) // waiting if row["budget"] is not None else 4000
    if share <= 0:
        raise TableError("budget", "Общий бюджет закончился.", 409)
    picked = _pick(row["restaurant"], share, filters_of(r), taken)
    if not picked:
        raise TableError("nothing", "Под ваши ограничения и остаток бюджета ничего не нашёл. Выберите сами из меню.", 409)
    add_many(code, member_secret, [(d.id, 1) for d in picked])
    return {"added": [d.name for d in picked]}


PICK_MAINS = ("основное", "комбо", "суп", "завтрак", "детское")


def _pick(restaurant: str, share: int, f: dict, taken: set[str]) -> list[menu.Dish]:
    """Основное блюдо на долю бюджета (около 80% доли), которого ещё нет на столе, и напиток, если хватает.
    Так двое, нажавшие «Подбери мне», получают разные блюда."""
    mains = menu.search(restaurant=restaurant, courses=PICK_MAINS, max_price=share, **f)
    if not mains:
        return []
    fresh = [d for d in mains if d.id not in taken] or mains
    target = share * 0.8
    main = min(fresh, key=lambda d: (d.ask_operator, diets.rank(d.id, f.get("diet", ())), abs(target - d.price), d.id))
    out = [main]
    room = share - main.price
    drinks = [d for d in menu.search(restaurant=restaurant, courses=("напиток",), max_price=room, **f)]
    drinks = [d for d in drinks if d.id not in taken] or drinks
    if drinks:
        out.append(min(drinks, key=lambda d: (d.ask_operator, d.price, d.id)))
    return out


def close(code: str, owner_key: str) -> None:
    with _db(write=True) as con:
        row = _table(con, code)
        if not is_owner(row, owner_key):
            raise TableError("owner", "Закрыть стол может только организатор.", 403)
        if row["status"] == "open":
            con.execute("UPDATE shared_tables SET status = 'closed' WHERE code = ?", (code,))


def close_by_user(code: str, owner_user: str) -> bool:
    """«Закрой стол» в чате: организатор узнаётся по своему диалогу, а не по ссылке."""
    with _db(write=True) as con:
        row = _table(con, code)
        if not owner_user or row["owner_user"] != owner_user:
            return False
        if row["status"] == "open":
            con.execute("UPDATE shared_tables SET status = 'closed' WHERE code = ?", (code,))
        return True


def groups(code: str) -> list[dict]:
    """Блюда по людям для итогового чека и оператора: [{name, lines: [(Dish, qty)], sum, note}]."""
    with _db() as con:
        _table(con, code)
        members = con.execute("SELECT * FROM table_members WHERE code = ? ORDER BY id", (code,)).fetchall()
        items = con.execute("SELECT * FROM table_items WHERE code = ? ORDER BY id", (code,)).fetchall()
    out = []
    for m in members:
        lines = [(menu.get(i["dish_id"]), i["qty"]) for i in items if i["member_id"] == m["id"] and menu.get(i["dish_id"])]
        if lines:
            r = json.loads(m["restrictions"])
            allergens = r.get("allergens", ())
            # блюда со своим аллергеном участник подтвердил сам (без согласия сервер их не добавляет)
            allergy = [{"name": d.name, "allergens": list(dict.fromkeys(a for a, _, _ in menu.allergen_hits(d, allergens)))}
                       for d, _ in lines if menu.allergen_hits(d, allergens)]
            out.append({"name": m["name"], "lines": lines, "sum": sum(d.price * q for d, q in lines),
                        "note": operator_note(r), "allergy": allergy, "owner": bool(m["owner"])})
    return out


def finish(code: str) -> None:
    """Заказ передан оператору: участников, их секреты и ограничения удаляем. Остаётся отметка «заказ оформлен»
    и снимок состава (кто что взял и суммы, без ограничений), чтобы гости видели итог, а не «стол не найден».
    Снимок живёт столько же, сколько стол (3 часа), и удаляется вместе с ним."""
    with _db(write=True) as con:
        members = con.execute("SELECT * FROM table_members WHERE code = ? ORDER BY id", (code,)).fetchall()
        items = con.execute("SELECT * FROM table_items WHERE code = ? ORDER BY id", (code,)).fetchall()
        people = []
        for m in members:
            lines = []
            for i in items:
                d = menu.get(i["dish_id"]) if i["member_id"] == m["id"] else None
                if d:
                    lines.append({"name": d.name, "qty": i["qty"], "price": d.price, "sum": d.price * i["qty"]})
            if lines:
                people.append({"name": m["name"], "items": lines, "sum": sum(x["sum"] for x in lines), "mine": False})
        snapshot = {"members": people, "total": sum(p["sum"] for p in people)}
        con.execute("UPDATE shared_tables SET summary = ? WHERE code = ?", (json.dumps(snapshot, ensure_ascii=False), code))
        con.execute("DELETE FROM table_items WHERE code = ?", (code,))
        con.execute("DELETE FROM table_members WHERE code = ?", (code,))
        con.execute("UPDATE shared_tables SET status = 'ordered', owner_user = NULL, expires_at = ? WHERE code = ?",
                    ((_now() + LIFETIME).isoformat(), code))

