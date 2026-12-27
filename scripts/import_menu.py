"""Импорт и проверка меню MK Family.

Читает исходное меню data/raw/MK_Family_menu_database.json и теги
menu-tags/menu_tags.json (оба файла не меняем), складывает их в SQLite
data/menu.db и пишет отчёт о качестве данных в data/import_report.md.

База в git не хранится, поэтому на хостинге этот импорт запускается
при старте (app вызывает build()).

Запуск:  .venv/Scripts/python scripts/import_menu.py
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "MK_Family_menu_database.json"
TAGS = ROOT / "menu-tags" / "menu_tags.json"
ISSUES = ROOT / "menu-tags" / "menu_issues.csv"
DB = ROOT / "data" / "menu.db"
REPORT = ROOT / "data" / "import_report.md"

EXPECTED_ITEMS = 763
EXPECTED_RESTAURANTS = 8

MENU_COLS = (
    "id restaurant category name price_kzt old_price_kzt portion weight_g volume_ml "
    "composition description spiciness spiciness_note main_protein_auto source_url"
).split()

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE restaurants (
    name TEXT PRIMARY KEY, cuisine TEXT, hours_source TEXT,
    positions INTEGER, source_url TEXT
);
CREATE TABLE branches (
    id INTEGER PRIMARY KEY, restaurant TEXT NOT NULL REFERENCES restaurants(name),
    address TEXT, opens TEXT, closes TEXT
);
CREATE TABLE menu (
    id TEXT PRIMARY KEY, restaurant TEXT NOT NULL REFERENCES restaurants(name),
    category TEXT, name TEXT NOT NULL, price_kzt INTEGER NOT NULL, old_price_kzt INTEGER,
    portion TEXT, weight_g INTEGER, volume_ml INTEGER,
    composition TEXT, description TEXT,
    spiciness TEXT, spiciness_note TEXT,
    main_protein_auto TEXT, source_url TEXT
);
-- Теги для отбора блюд. Гостю не показываются: цены и названия только из menu.
-- Списки хранятся как JSON-строки.
CREATE TABLE tags (
    id TEXT PRIMARY KEY REFERENCES menu(id),
    course TEXT, proteins TEXT, mentions TEXT, likely_hidden TEXT,
    spice TEXT, serves TEXT, ask_operator INTEGER NOT NULL
);
"""


class ImportError_(Exception):
    """Данные не сходятся: базу собирать нельзя."""


def norm(text: str) -> str:
    """Нижний регистр, ё→е, без кавычек и лишних пробелов: для поиска дублей."""
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[«»\"'`]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def validate(data: dict, tags: dict) -> None:
    """Жёсткие проверки. Если хоть одна не прошла, бот не должен стартовать
    на сломанных данных."""
    menu = data["menu"]
    ids = [i["id"] for i in menu]
    rest_names = {r["name"] for r in data["restaurants"]}
    errors = []
    if len(menu) != EXPECTED_ITEMS:
        errors.append(f"позиций {len(menu)}, ожидали {EXPECTED_ITEMS}")
    if len(rest_names) != EXPECTED_RESTAURANTS:
        errors.append(f"ресторанов {len(rest_names)}, ожидали {EXPECTED_RESTAURANTS}")
    if len(set(ids)) != len(ids):
        errors.append("повторяются id блюд")
    if bad := [i["id"] for i in menu if i["restaurant"] not in rest_names]:
        errors.append(f"блюда без ресторана: {bad[:5]}")
    if bad := [i["id"] for i in menu if not isinstance(i["price_kzt"], int) or i["price_kzt"] <= 0]:
        errors.append(f"нет цены: {bad[:5]}")
    if set(tags) != set(ids):
        errors.append(f"теги не совпадают с меню: нет тегов у {sorted(set(ids) - set(tags))[:5]}, "
                      f"лишние {sorted(set(tags) - set(ids))[:5]}")
    by_id = {i["id"]: i for i in menu}
    if bad := [k for k, t in tags.items() if k in by_id
               and (t["name"], t["restaurant"]) != (by_id[k]["name"], by_id[k]["restaurant"])]:
        errors.append(f"в тегах другое название или ресторан: {bad[:5]}")
    if errors:
        raise ImportError_("; ".join(errors))


def write_db(data: dict, tags: dict, db: Path) -> None:
    tmp = db.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        meta = {
            "updated": data["updated"],
            "currency": data["currency"],
            "delivery": json.dumps(data["delivery"], ensure_ascii=False),
            "notes": json.dumps(data["notes"], ensure_ascii=False),
        }
        con.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
        for r in data["restaurants"]:
            con.execute("INSERT INTO restaurants VALUES (?, ?, ?, ?, ?)",
                        (r["name"], r["cuisine"], r["hours_source"], r["positions"], r["source_url"]))
            con.executemany(
                "INSERT INTO branches (restaurant, address, opens, closes) VALUES (?, ?, ?, ?)",
                [(r["name"], b["address"], b["opens"], b["closes"]) for b in r["branches"]],
            )
        con.executemany(
            f"INSERT INTO menu ({', '.join(MENU_COLS)}) VALUES ({', '.join('?' * len(MENU_COLS))})",
            [tuple(i.get(c) for c in MENU_COLS) for i in data["menu"]],
        )
        dumps = lambda v: json.dumps(v, ensure_ascii=False)
        con.executemany(
            "INSERT INTO tags VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(k, t["course"], dumps(t["proteins"]), dumps(t["mentions"]), dumps(t["likely_hidden"]),
              t["spice"], t["serves"], int(t["ask_operator"])) for k, t in tags.items()],
        )
        con.commit()
    finally:
        con.close()
    tmp.replace(db)  # подмена целиком: бот никогда не увидит полусобранную базу


def report(data: dict, tags: dict) -> list[str]:
    """Отчёт для команды и PDF. Ничего не исправляет, только показывает."""
    menu = data["menu"]
    restaurants = {r["name"]: r for r in data["restaurants"]}
    out: list[str] = []
    w = out.append

    w("# Отчёт импорта меню\n")
    w(f"Источник: `{RAW.relative_to(ROOT).as_posix()}`, обновлён {data['updated']}, валюта {data['currency']}. "
      f"Теги: `{TAGS.relative_to(ROOT).as_posix()}`.\n")

    by_rest = Counter(i["restaurant"] for i in menu)
    w("## Итоги\n")
    w(f"- Позиций: **{len(menu)}**, ресторанов: **{len(restaurants)}**, тегов: **{len(tags)}** (все id совпадают)")
    w(f"- В меню острое / неострое: {sum(i['spiciness'] == 'острое' for i in menu)} / "
      f"{sum(i['spiciness'] == 'неострое' for i in menu)}")
    w(f"- В тегах острота: {dict(Counter(t['spice'] for t in tags.values()))}")
    w(f"- Спросить оператора (`ask_operator`): {sum(t['ask_operator'] for t in tags.values())}\n")
    w("| Ресторан | Позиций | Заявлено | Филиалы и часы |")
    w("|---|---|---|---|")
    for name, r in restaurants.items():
        branches = "; ".join(f"{b['address']}: {b['opens']}-{b['closes']}" for b in r["branches"])
        flag = "" if by_rest[name] == r["positions"] else " ⚠"
        w(f"| {name} | {by_rest[name]}{flag} | {r['positions']} | {branches} |")
    w("")

    d = data["delivery"]
    w("## Доставка (из файла)\n")
    w(f"- Часы {d['opens']}-{d['closes']}; минимум {d['min_minutes']} мин; самовывоз: {'да' if d['pickup'] else 'нет'}")
    w(f"- Курьер от {d['courier_from_kzt']} ₸; бесплатно от {d['free_from_city_kzt']} ₸ по городу, "
      f"от {d['free_from_suburb_kzt']} ₸ за городом ({', '.join(d['suburb'])})\n")

    w("## Пропуски\n")
    no_text = [i for i in menu if not i["description"].strip() and not i["composition"].strip()]
    w(f"- Без описания и без состава комбо: **{len(no_text)}** (о них бот знает только название)")
    for i in no_text:
        w(f"  - {i['id']} {i['restaurant']}: {i['name']} ({i['category']}, {i['price_kzt']} ₸)")
    no_portion = [i for i in menu if not i["portion"].strip()]
    w(f"- Без порции: {len(no_portion)} (из них комбо: {sum(i['category'] == 'Комбо' for i in no_portion)})\n")

    w("## Одинаковые названия\n")
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for i in menu:
        groups[(i["restaurant"], norm(i["name"]))].append(i)
    w("Внутри одного ресторана (поэтому ключ блюда только `id`):\n")
    for (rest, _), items in groups.items():
        if len(items) > 1:
            parts = "; ".join(f"{i['id']} {i['portion'] or 'без порции'}, {i['price_kzt']} ₸" for i in items)
            w(f"- {rest}: «{items[0]['name']}» → {parts}")
    cross: dict[str, set[str]] = defaultdict(set)
    for i in menu:
        cross[norm(i["name"])].add(i["restaurant"])
    w(f"\nОдно название в разных ресторанах: {sum(len(r) > 1 for r in cross.values())}.\n")

    w("## Цены\n")
    prices = sorted(i["price_kzt"] for i in menu)
    w(f"От {prices[0]} до {prices[-1]} ₸, медиана {prices[len(prices) // 2]} ₸. Дороже 30 000 ₸:\n")
    for i in menu:
        if i["price_kzt"] > 30000:
            w(f"- {i['id']} {i['restaurant']}: «{i['name']}» {i['price_kzt']} ₸, порций: {tags[i['id']]['serves'] or 'не указано'}")
    w("")

    if ISSUES.exists():
        with ISSUES.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        w("## Расхождения из `menu-tags/menu_issues.csv`\n")
        for kind, n in Counter(r["тип"] for r in rows).most_common():
            w(f"- {kind}: {n}")
        w("\nГлавные (описание противоречит названию, острота, дубли):\n")
        for r in rows:
            if r["тип"] in ("описание другого блюда или противоречит названию", "острота", "дубль или размеры", "неверный белок"):
                w(f"- {r['id']} {r['ресторан']}: «{r['блюдо']}» — {r['что не так']}")
        w("")

    w("## Сверка с примерами из кейса\n")
    checks = [("Wok Point", "сомян", 3190), ("Wok Point", "жареный рис с курицей", 2790),
              ("Wok Point", "картофель фри", 1190), ("Wok Point", "кимчи бейс", None),
              ("Wok Point", "токпокки", None), ("Wok Point", "маргарита", 2690)]
    for rest, needle, price in checks:
        hits = [i for i in menu if i["restaurant"] == rest and needle in norm(i["name"])]
        if not hits:
            w(f"- ⚠ {rest}: «{needle}» не найдено")
        for i in hits:
            mark = "" if price is None or i["price_kzt"] == price else f" ⚠ в кейсе {price} ₸"
            w(f"- {rest}: {i['id']} «{i['name']}» {i['price_kzt']} ₸, {tags[i['id']]['spice']}{mark}")
    t1590 = [i for i in menu if i["restaurant"] == "Taksim Fast Food" and i["price_kzt"] == 1590]
    w("- Taksim Fast Food за 1 590 ₸: " + (", ".join(f"{i['id']} «{i['name']}»" for i in t1590) or "⚠ нет"))
    w(f"- Пицца в Sarqyt: {'есть ⚠' if any(i['restaurant'] == 'Sarqyt' and 'пицц' in norm(i['name']) for i in menu) else 'нет'}")
    w("")
    return out


def build(db: Path = DB, report_path: Path | None = REPORT) -> int:
    """Проверить данные и собрать базу. Возвращает число позиций."""
    data, tags = load_json(RAW), load_json(TAGS)
    validate(data, tags)
    write_db(data, tags, db)
    if report_path:
        report_path.write_text("\n".join(report(data, tags)) + "\n", encoding="utf-8")
    return len(data["menu"])


def main() -> int:
    try:
        n = build()
    except (FileNotFoundError, ImportError_) as e:
        print(f"IMPORT FAILED: {e}", file=sys.stderr)
        return 1
    print(f"OK: {n} items + tags -> {DB.relative_to(ROOT)}, report -> {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
