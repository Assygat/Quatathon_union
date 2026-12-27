"""Доступ к базе меню data/menu.db.

Единственное место, откуда код берёт цены, названия, часы и правила доставки.
Если базы нет (например, на хостинге после свежей сборки), она собирается
из исходного JSON при первом обращении.
"""

from __future__ import annotations

import json
import sqlite3
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "menu.db"


def connect() -> sqlite3.Connection:
    if not DB.exists():
        from scripts import import_menu

        import_menu.build(db=DB)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def _query(sql: str, *args) -> list[sqlite3.Row]:
    con = connect()
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


@lru_cache(maxsize=1)
def delivery_rules() -> dict:
    """Правила доставки из файла организаторов: часы, пороги, минимум минут, пригород."""
    return json.loads(_query("SELECT value FROM meta WHERE key = 'delivery'")[0][0])


@lru_cache(maxsize=1)
def branches() -> tuple[dict, ...]:
    """Все филиалы: ресторан, адрес, открытие, закрытие ('ЧЧ:ММ')."""
    return tuple(dict(r) for r in _query("SELECT restaurant, address, opens, closes FROM branches ORDER BY id"))


@lru_cache(maxsize=1)
def restaurant_names() -> tuple[str, ...]:
    return tuple(r[0] for r in _query("SELECT name FROM restaurants ORDER BY rowid"))


@lru_cache(maxsize=1)
def restaurant_cuisines() -> dict[str, str]:
    """Ресторан → кухня, как её описали организаторы."""
    return {r[0]: r[1] for r in _query("SELECT name, cuisine FROM restaurants ORDER BY rowid")}


def get_item(item_id: str) -> dict | None:
    """Блюдо по id. None, если такого id нет."""
    rows = _query("SELECT id, restaurant, name, price_kzt, portion, category FROM menu WHERE id = ?", item_id)
    return dict(rows[0]) if rows else None
