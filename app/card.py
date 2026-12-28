"""Набор и заказ в виде чека (CLAUDE.md 5.1): заказ читается за секунду.

Один и тот же чек уходит в два места:
- WhatsApp получает текст: заголовок, ресторан, черта, блюда, черта, итог, черта, комментарий;
- веб-чат получает те же данные структурой (Reply.receipt) и рисует карточку с ценами справа.

Все суммы форматирует templates.money, поэтому guard.py видит, что их посчитал код.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field

from app.menu import Dish
from app.templates import money, t

SEP = "- - - - - - - - - - - - - -"

# Чеки, собранные в текущем ответе: handle_reply отдаёт последний в веб-чат структурой.
CARDS: ContextVar[list[dict] | None] = ContextVar("cards", default=None)


@dataclass
class Card:
    title: str
    restaurant: str
    lines: list[tuple[Dish, int]]
    people: int = 1
    lang: str = "ru"
    comments: list[str] = field(default_factory=list)   # «✓ Учёл: …», «Осталось из бюджета: …»
    info: list[tuple[str, str]] = field(default_factory=list)   # («Доставка», «по городу, бесплатно»)
    labels: dict[str, str] = field(default_factory=dict)        # id блюда → для кого («для вас»)
    groups: list[tuple[str, list[tuple[Dish, int]]]] = field(default_factory=list)   # «Общий стол»: блюда по людям

    @property
    def total(self) -> int:
        return sum(d.price * q for d, q in self.lines)

    def people_line(self) -> str:
        if self.people <= 1:
            return ""
        return t(self.lang, "card_people", who=people_word(self.lang, self.people),
                 each=money(round(self.total / self.people)))

    def text(self) -> str:
        """Текст для WhatsApp. *жирный* — разметка WhatsApp, веб-чат звёздочки не показывает."""
        blocks = [f"*{self.title}*\n{self.restaurant}", SEP]
        if self.groups:      # общий стол: сначала имя и сумма человека, под ним его блюда
            blocks.append("\n\n".join(f"{name} · {money(sum(d.price * q for d, q in lines))}\n"
                                      + "\n".join(f"{d.name}  ×{q}\n{money(d.price * q)}" for d, q in lines)
                                      for name, lines in self.groups))
        else:
            blocks.append("\n\n".join(f"{d.name}  ×{q}\n{money(d.price * q)}"
                                      + (f"\n{self.labels[d.id]}" if self.labels.get(d.id) else "")
                                      for d, q in self.lines))
        blocks.append(SEP)
        blocks.append("\n".join(x for x in (f"*{t(self.lang, 'card_total', total=money(self.total))}*",
                                            self.people_line()) if x))
        tail = [c for c in self.comments if c]
        info = [f"{label}: {value}" for label, value in self.info if value]
        if tail or info:
            blocks.append(SEP)
            blocks.append("\n\n".join(x for x in ("\n".join(tail), "\n".join(info)) if x))
        return "\n\n".join(blocks)

    def data(self) -> dict:
        """Структура для веб-чата: та же информация, что в тексте, без разметки."""
        return {
            "title": self.title,
            "restaurant": self.restaurant,
            "items": [{"name": d.name, "qty": q, "price": d.price, "sum": d.price * q,
                       "who": self.labels.get(d.id, "")} for d, q in self.lines],
            "total": self.total,
            "total_text": t(self.lang, "card_total", total=_plain(self.total)),
            "people": self.people_line(),
            "groups": [{"name": name, "sum": sum(d.price * q for d, q in lines),
                        "items": [{"name": d.name, "qty": q, "price": d.price, "sum": d.price * q} for d, q in lines]}
                       for name, lines in self.groups],
            "comments": [c for c in self.comments if c],
            "info": [{"label": label, "value": value} for label, value in self.info if value],
        }


def _plain(n: int) -> str:
    """Сумма без записи в guard: структура для страницы, а не текст гостю."""
    return f"{n:,}".replace(",", " ") + " ₸"


def people_word(lang: str, n: int) -> str:
    if lang == "kk":
        return f"{n} адамға"
    return {2: "На двоих", 3: "На троих", 4: "На четверых", 5: "На пятерых", 6: "На шестерых"}.get(n, f"На {n} человек")


def render(card: Card) -> str:
    """Текст чека; структура запоминается для веб-чата."""
    text = card.text()
    seen = CARDS.get()
    if seen is not None:
        seen.append({"text": text, "card": card.data()})
    return text


def split(reply_text: str, cards: list[dict]) -> dict | None:
    """Для веб-чата: что было до чека, сам чек структурой и что после (вопрос)."""
    for c in reversed(cards or []):
        if c["text"] in reply_text:
            before, after = reply_text.split(c["text"], 1)
            return {"before": before.strip(), "card": c["card"], "after": after.strip()}
    return None
