"""Нормализация текста гостя: одна функция для всех модулей.

Гости пишут по-русски, по-казахски, вперемешку, без казахских букв и с опечатками.
Приводим всё к одному виду: нижний регистр, ё → е, казахские буквы → близкие
русские («маған» и «маган» дают одно и то же), без лишних знаков и пробелов.
"""

from __future__ import annotations

import re

KZ_TO_RU = str.maketrans({
    "ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о", "ұ": "у", "ү": "у", "һ": "х", "і": "и", "ё": "е",
})
KZ_LETTERS = set("әғқңөұүһі")


def norm(text: str) -> str:
    text = (text or "").lower().translate(KZ_TO_RU)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[«»\"'`!?;()]", " ", text)
    text = re.sub(r"пепп?ерон", "пепперон", text)    # «пепперони» и «пеперони»: в меню есть оба написания
    return re.sub(r"\s+", " ", text).strip()


def compact(text: str) -> str:
    """Без пробелов и дефисов: «Нур-Сити», «нур сити» и «Нурсити» дают «нурсити»."""
    return re.sub(r"[\s\-‐–—.]", "", norm(text))


def has_kz_letters(text: str) -> bool:
    return any(ch in KZ_LETTERS for ch in (text or "").lower())
