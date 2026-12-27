"""Корзина заказа.

- Позиция добавляется только по id из базы: название и цена берутся оттуда,
  а не из текста ИИ или гостя.
- У каждой позиции хранится ресторан, поэтому корзина сразу умеет заказ
  из нескольких ресторанов. Доставка считается по каждому ресторану отдельно.
- Итог равен сумме цен из базы. Доставка ниже порога к итогу не прибавляется
  (точную цену называет оператор), скидок и бонусов нет.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app import db, delivery
from app.hours import DELIVERY, PICKUP


class UnknownItem(KeyError):
    """В базе нет блюда с таким id."""


@dataclass
class CartItem:
    id: str
    restaurant: str
    name: str
    price: int  # цена за штуку из базы, ₸
    qty: int

    @property
    def sum(self) -> int:
        return self.price * self.qty


@dataclass
class Group:
    """Часть заказа одного ресторана."""
    restaurant: str
    items: list[CartItem]
    subtotal: int
    delivery: delivery.Quote | None  # None при самовывозе


@dataclass
class Summary:
    groups: list[Group]
    total: int        # сумма блюд, без доставки
    method: str
    zone: str | None

    @property
    def delivery_unknown(self) -> bool:
        """Есть ли рестораны с платной доставкой (цену назовёт оператор)."""
        return any(g.delivery and not g.delivery.free for g in self.groups)


@dataclass
class Cart:
    items: dict[str, CartItem] = field(default_factory=dict)  # id → позиция, порядок добавления

    def add(self, item_id: str, qty: int = 1) -> CartItem:
        if not isinstance(qty, int) or qty <= 0:
            raise ValueError("Количество должно быть целым и больше нуля")
        if item_id in self.items:
            self.items[item_id].qty += qty
            return self.items[item_id]
        row = db.get_item(item_id)
        if row is None:
            raise UnknownItem(item_id)
        item = CartItem(row["id"], row["restaurant"], row["name"], row["price_kzt"], qty)
        self.items[item_id] = item
        return item

    def set_qty(self, item_id: str, qty: int) -> None:
        if item_id not in self.items:
            raise UnknownItem(item_id)
        if not isinstance(qty, int) or qty < 0:
            raise ValueError("Количество должно быть целым и не меньше нуля")
        if qty == 0:
            del self.items[item_id]
        else:
            self.items[item_id].qty = qty

    def remove(self, item_id: str) -> None:
        self.items.pop(item_id, None)

    def clear(self) -> None:
        self.items.clear()

    def is_empty(self) -> bool:
        return not self.items

    def restaurants(self) -> list[str]:
        return list(dict.fromkeys(i.restaurant for i in self.items.values()))

    def subtotal(self, restaurant: str | None = None) -> int:
        return sum(i.sum for i in self.items.values() if restaurant is None or i.restaurant == restaurant)

    @property
    def total(self) -> int:
        return self.subtotal()

    def summary(self, method: str, zone: str | None = None) -> Summary:
        if method == DELIVERY and zone is None:
            raise ValueError("Для доставки нужна зона: город или пригород")
        if method not in (DELIVERY, PICKUP):
            raise ValueError(f"Неизвестный способ получения: {method}")
        groups = []
        for r in self.restaurants():
            items = [i for i in self.items.values() if i.restaurant == r]
            sub = sum(i.sum for i in items)
            groups.append(Group(r, items, sub, delivery.quote(sub, zone) if method == DELIVERY else None))
        return Summary(groups, self.total, method, zone if method == DELIVERY else None)

    def to_receipt_order(self, *, number: str, method: str, zone: str | None, time: str, address: str,
                         payment: str, people: int, lang: str = "ru", note: str = "") -> dict:
        """Данные для receipt.render(). Суммы чек считает сам из этих же цен."""
        return {
            "number": number, "lang": lang, "people": people, "method": method,
            "zone": zone or delivery.CITY, "time": time, "address": address, "payment": payment, "note": note,
            "restaurants": [
                {"name": r, "items": [{"name": i.name, "price": i.price, "qty": i.qty}
                                      for i in self.items.values() if i.restaurant == r]}
                for r in self.restaurants()
            ],
        }
