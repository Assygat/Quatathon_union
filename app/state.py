"""Состояние диалога одного гостя.

Хранится в runtime.db как JSON, поэтому перезапуск сервера не обрывает заказ.
Меняется одно поле, остальные сохраняются: известное не переспрашиваем.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields


@dataclass
class DialogState:
    lang: str = "ru"                    # "ru" или "kk"
    cuisine: str | None = None          # ключ кухни из menu.CUISINES
    budget: int | None = None           # на всех гостей, ₸
    budget_pp: int | None = None        # «по 2 000 на человека», пока не знаем, сколько людей
    people: int | None = None
    spicy_ok: bool | None = None        # None: не спрашивали; False: без острого
    want_spicy: bool = False            # «есть что-нибудь острое?»: острое ставим первым
    allergens: list[str] = field(default_factory=list)   # орехи, молочное, ...
    avoid: list[str] = field(default_factory=list)       # вкус: «без лука»
    vegetarian: bool = False
    kids: bool = False
    restaurant: str | None = None
    want: list[dict] = field(default_factory=list)       # блюда, которые гость назвал сам (wants.parse_items)
    choosing: dict | None = None        # ждём выбора: {"kind": "dish", "idx", "ids"} или {"kind": "restaurant"}
    later: list[str] = field(default_factory=list)       # блюда из второго ресторана: оформим следующим заказом
    cart: list[list] = field(default_factory=list)       # [[id, qty], ...]
    over_budget: bool = False           # набор дороже бюджета (честно сказали гостю)
    method: str | None = None           # "delivery" или "pickup"
    zone: str | None = None             # "city" или "suburb", всегда со слов гостя
    address: str | None = None
    time: str | None = None             # ISO-время получения
    suggested_time: str | None = None   # предложили ближайшее реальное время, ждём «да»
    payment: str | None = "card"        # только карта (имитация), наличные не принимаем (CLAUDE.md 7.9)
    branch: str | None = None           # адрес филиала для самовывоза
    status: str = "new"                 # new → proposed → method → details → confirm → done / operator
    upsell_offer: str | None = None     # id предложенной допродажи, ждём ответа
    upsell_done: bool = False           # допродажу уже предлагали в этом заказе
    upsell_declined: bool = False       # гость отказался: больше не предлагать
    upsell_shown: str | None = None     # для отчёта ресторану: что предложили и что взяли
    upsell_taken: str | None = None
    order_id: int | None = None
    asked: list[str] = field(default_factory=list)       # что уже спрашивали: не спрашивать дважды
    turns: int = 0                      # сколько сообщений гостя обработано
    ai_tokens: int = 0                  # токены ИИ на этот заказ: для расчёта стоимости в PDF
    options: list[str] = field(default_factory=list)     # тексты кнопок последнего ответа: «2» = вторая кнопка
    buttons: list = field(default_factory=list)          # [[надпись, текст]]: надпись, набранная руками, = кнопка
    voice_pending: str = ""              # распознанное голосовое ждёт «Верно?»
    once_options: list = field(default_factory=list)     # кнопки только к следующему ответу: [[надпись, текст]]
    diet_table: int | None = None       # медицинский стол, который назвал гость
    diet_unknown: bool = False          # «гастрит», а номер стола гость не знает: только мягкие блюда
    diet_question: bool = False         # спросили «Врач назвал номер стола?», ждём ответа
    who: dict = field(default_factory=dict)   # чьё ограничение: {"allergens": "self", "diet": "other"}
    last_reply: str = ""                # прошлый ответ: одинаковый ответ два раза подряд не отправляем
    table_code: str | None = None       # «Общий стол», который создал этот гость (он организатор)
    table_pending: dict | None = None   # «создай ссылку», ждём выбора ресторана: {"people", "budget"}
    table_groups: list = field(default_factory=list)     # блюда стола по людям: [{"name", "items", "note"}]
    profile: dict = field(default_factory=dict)          # сохранённый профиль (с согласия), загружен к заказу
    profile_loaded: bool = False
    profile_offer: dict | None = None   # спросили «запомнить?», ждём ответа
    operator_noted: bool = False        # «состав уточнит оператор» уже сказали в этом заказе
    seat: dict | None = None            # гость за чужим общим столом по коду: {"code", "short", "secret", "step", ...}
    from_menu: bool = False             # корзина пришла с сайта-меню («Заказ из меню, …»)
    set_step: str | None = None         # кнопки под набором: None → «Подходит/Поменять», "method", "change"
    cancel_pending: int | None = None   # спросили «Точно отменить заказ №…?», ждём ответа
    addr_offer: dict | None = None      # спросили «На прошлый адрес: …?»: {"address", "zone", "extra"}
    address_extra: str | None = None    # для курьера: квартира, подъезд, этаж, домофон; "" — гость пропустил
    extra_pending: bool = False         # спросили «Квартира, подъезд, этаж, домофон?», ждём ответа
    from_repeat: bool = False           # набор собран из прошлого заказа («повтори прошлый заказ»)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "DialogState":
        if not data:
            return cls()
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in data.items() if k in known}
        data["want"] = [w for w in data.get("want", []) if isinstance(w, dict)]   # старый формат: строки
        return cls(**data)
