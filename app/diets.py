"""Медицинские столы №1-10 (CLAUDE.md 7.1): справочник diets/diets.json и оценки блюд diets/diet_tags.json.

Гость называет только номер стола, запреты бот знает сам:
- avoid — блюдо не предлагаем;
- likely — предлагаем первым;
- ask — предлагаем вторым, способ приготовления уточнит кухня.
Чем короче список because (почему блюдо под вопросом), тем выше блюдо.

Бот не врач: номер стола назначает врач. «Гастрит», «печень» без номера — бот спрашивает номер,
а если гость не знает, берёт только мягкие блюда: likely сразу для №1 и №5 (SOFT).
Оценки получены по словам описания (build_diets.py) и кухней не подтверждены.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "diets"
ORDER = {"likely": 0, "ask": 1, "avoid": 2}
SOFT = (1, 5)          # «не знаю номер»: мягкие блюда, подходящие и для №1, и для №5
SHOWN = 5              # сколько запретов называть в комментарии, остальное «и др.»

ORDINALS = {
    "перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8, "девят": 9,
    "десят": 10,
    "бирин": 1, "екин": 2, "ушин": 3, "тортин": 4, "бесин": 5, "алтын": 6, "жетин": 7, "сегизин": 8,
    "тогызын": 9, "онын": 10,
}
_ORD = "|".join(sorted(ORDINALS, key=len, reverse=True))
_SUFFIX = r"(?:ый|ой|ий|ая|ую|ши|шы)"   # «у второго стол» — не стол №2
TABLE_WORD = r"(?:стол\w*|устел\w*|диет\w*|диэт\w*)"
_PATTERNS = [
    re.compile(r"\b" + TABLE_WORD + r"\s*(?:№|номер|нумер|n|#)?\s*(\d{1,2})\b"),      # стол 5, диета №5
    re.compile(r"(?:№|номер)?\s*\b(\d{1,2})\s*(?:-?(?:й|ой|ый|ая|ши|шы))?\s*" + TABLE_WORD),   # 5 стол, 5 диета
    re.compile(r"\b(" + _ORD + r")" + _SUFFIX + r"\s+" + TABLE_WORD),                                   # пятый стол, бесінші үстел
    re.compile(r"\b" + TABLE_WORD + r"\s+(" + _ORD + r")" + _SUFFIX + r"\b"),                              # стол пятый
]
# болезни, при которых назначают стол: номер не выбираем, спрашиваем у гостя
ILLNESS = re.compile(r"гастрит|\bязв\w*|панкреатит|желч\w*|\bпечен[ьию]\w*|холецист|колит|"
                     r"асказан|бауыр\w* ауыр")
UNKNOWN = re.compile(r"не знаю|не помню|не назвал|не сказал|не назначал|без номера|хз|билмеймин|бильмеймин|"
                     r"^нет$|^не$")


@lru_cache(maxsize=1)
def info() -> dict:
    return json.loads((ROOT / "diets.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _tags() -> dict:
    return json.loads((ROOT / "diet_tags.json").read_text(encoding="utf-8"))


def known(table: int | None) -> bool:
    return table is not None and str(table) in info()["diets"]


def tables_of(table: int | None, unknown: bool = False) -> tuple[int, ...]:
    """Столы, по которым фильтруем: названный номер или мягкие блюда, если номер неизвестен."""
    if known(table):
        return (table,)
    return SOFT if unknown else ()


def verdict(dish_id: str, table: int) -> str:
    return _tags().get(dish_id, {}).get(str(table), {}).get("verdict", "ask")


def because(dish_id: str, table: int) -> list[str]:
    return list(_tags().get(dish_id, {}).get(str(table), {}).get("because", []))


def rank(dish_id: str, tables) -> tuple[int, int]:
    """Для сортировки: сначала likely, потом ask; среди них — с меньшим числом вопросов."""
    if not tables:
        return (0, 0)
    worst = max(ORDER[verdict(dish_id, n)] for n in tables)
    return worst, sum(len(because(dish_id, n)) for n in tables)


def blocked(dish_id: str, tables, strict: bool = False) -> list[str]:
    """Почему блюдо не подходит столу (пусто — не исключено). strict: только likely (номер стола неизвестен)."""
    out: list[str] = []
    for n in tables:
        v = verdict(dish_id, n)
        if v == "avoid" or (strict and v != "likely"):
            out += [w for w in because(dish_id, n) if w not in out] or ["не мягкое"]
    return out


def excluded(table: int) -> list[str]:
    return list(info()["diets"][str(table)]["exclude"]) if known(table) else []


def short_list(*tables: int) -> str:
    """«острое, жареное, гриль, копчёное, солёное и др.» — что убрал по столу (столам), коротко."""
    words = list(dict.fromkeys(w for n in tables for w in excluded(n)))
    head = ", ".join(words[:SHOWN])
    return head + (" и др." if len(words) > SHOWN else "")


def parse_table(t: str) -> int | None:
    """Номер стола из нормализованного текста: «стол 5», «5 диета», «пятый стол», «бесинши устел»."""
    for rx in _PATTERNS:
        m = rx.search(t)
        if not m:
            continue
        word = m.group(1)
        n = int(word) if word.isdigit() else next((v for k, v in ORDINALS.items() if word.startswith(k)), None)
        if n is not None and known(n):
            return n
    return None


def mentions_illness(t: str) -> bool:
    return bool(ILLNESS.search(t))


def says_unknown(t: str) -> bool:
    return bool(UNKNOWN.search(t.strip()))
