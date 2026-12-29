"""Чек заказа в виде картинки для WhatsApp и веб-чата.

Все суммы считаются здесь, в коде, из цен корзины. ИИ к ним не прикасается.
Нужен только Pillow:  pip install pillow
Пример:               python receipt.py
"""
import math
import random
import sys
from functools import lru_cache
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:                 # чтобы работал и запуск «python receipt.py»
    sys.path.insert(0, str(ROOT))
from app.delivery import is_free              # пороги бесплатной доставки живут только в delivery.py

FONT = Path(__file__).parent / "fonts" / "Onest.ttf"
ICON = Path(__file__).parent / "icon.jpg"      # уменьшенная docs/app-icon.png
W, M, PAD = 1080, 48, 60                      # ширина, поле вокруг чека, отступ внутри
L, R = M + PAD, W - M - PAD                   # левый и правый край текста
# цвета иконки: солнечный фон, тёмно-зелёный нори, красный лак палочек, снег
BG, PAPER, INK = "#12302A", "#FFFFFF", "#142520"
SUN_TOP, SUN_BOTTOM, YELLOW, RED = "#FFD23C", "#FF9A14", "#FFD23C", "#C8102E"
MUTED, LINE, SOFT = "#5E6B66", "#E6DCC8", "#FFF4D6"
SNOW, SHADE = "#FFFFFF", "#F3E3CF"
TOP = 250                                     # высота шапки с иконкой над листом
DRIFT = 150                                   # место под сугроб внизу

T = {
    "ru": dict(title="Ваш заказ", order="Заказ", delivery="Доставка", pickup="Самовывоз",
               free="бесплатно", ask="от 600 ₸, уточнит оператор", total="Итого",
               no_del="без стоимости доставки", time="Время", addr="Адрес", pay="Оплата",
               people="Гостей", note="Уточнит оператор",
               foot="Предварительный чек, не фискальный.\nИтоговую цену подтверждает оператор."),
    "kk": dict(title="Сіздің тапсырысыңыз", order="Тапсырыс", delivery="Жеткізу", pickup="Өзі алып кету",
               free="тегін", ask="600 ₸-ден, оператор нақтылайды", total="Барлығы",
               no_del="жеткізу құнынсыз", time="Уақыты", addr="Мекенжай", pay="Төлем",
               people="Қонақ саны", note="Оператор нақтылайды",
               foot="Алдын ала чек, фискалдық емес.\nСоңғы бағаны оператор растайды."),
}


def money(n):
    return f"{n:,}".replace(",", "\u00a0") + "\u00a0₸"


def totals(order):
    """Сумма по каждому ресторану и общая. Доставка каждого ресторана считается отдельно."""
    groups = []
    for r in order["restaurants"]:
        s = sum(i["price"] * i["qty"] for i in r["items"])
        free = order["method"] == "delivery" and is_free(s, order["zone"])
        groups.append({"name": r["name"], "sum": s, "free": free})
    return groups, sum(g["sum"] for g in groups)


def commission(total, percent=1):
    """Комиссия сервиса. Только для отчёта ресторану, в чек гостя не попадает."""
    return round(total * percent / 100)


def font(size, weight=400):
    f = ImageFont.truetype(str(FONT), size)
    f.set_variation_by_axes([weight])
    return f


def wrap(d, text, f, width):
    out = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            test = f"{line} {word}".strip()
            if line and d.textlength(test, font=f) > width:
                out.append(line)
                line = word
            else:
                line = test
        out.append(line)
    return out


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _flake(d, x, y, r, turn):
    """Шестиконечная снежинка с веточками."""
    w = max(2, round(r / 9))
    for k in range(6):
        a = turn + k * math.pi / 3
        at = lambda dist, side=0.0: (x + dist * math.cos(a) - side * math.sin(a), y + dist * math.sin(a) + side * math.cos(a))
        d.line((x, y, *at(r)), fill=SNOW, width=w)
        for dist, ln in ((.45, .3), (.7, .22)):
            for s in (1, -1):
                d.line((*at(r * dist), *at(r * (dist + ln * .7), s * r * ln)), fill=SNOW, width=w)


@lru_cache(maxsize=2)
def _icon(size=170):
    k = 4
    mask = Image.new("L", (size * k, size * k), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size * k - 1, size * k - 1), 40 * k, fill=255)
    return Image.open(ICON).convert("RGB").resize((size, size), Image.LANCZOS), mask.resize((size, size), Image.LANCZOS)


@lru_cache(maxsize=3)          # одна картинка 1080×~1500 — около 5 МБ памяти, держим три
def _backdrop(height):
    """Фон с наложенным снегом. Рисунок одинаковый у всех чеков одной высоты, поэтому считаем его
    один раз на высоту (сглаживание снега — самая дорогая часть картинки); _paint берёт копию."""
    img, snow = _background(height)
    img.paste(snow, (0, 0), snow)
    return img


def _background(height):
    """Солнечный фон со снегопадом и сугробом. Рисунок одинаковый у всех чеков одной высоты."""
    a, b = _rgb(SUN_TOP), _rgb(SUN_BOTTOM)
    strip = Image.new("RGB", (1, height))
    strip.putdata([tuple(round(p + (q - p) * y / max(1, height - 1)) for p, q in zip(a, b)) for y in range(height)])
    img = strip.resize((W, height))
    k = 2                                     # снег рисуем вдвое крупнее и уменьшаем: края гладкие
    mask = Image.new("RGBA", (W * k, height * k), (255, 255, 255, 0))
    d = ImageDraw.Draw(mask)
    rnd = random.Random(7)
    for x, y, r in ((720, 70, 26), (862, 140, 42), (1000, 62, 30), (742, 196, 22), (1012, 208, 24), (52, 180, 20)):
        _flake(d, x * k, y * k, r * k, rnd.random())
    for _ in range(26):
        x, y, r = rnd.uniform(0, W), rnd.uniform(0, TOP), rnd.uniform(3, 6)
        if L - 10 < x < 690 and 30 < y < 215:       # под названием и номером чисто
            continue
        d.ellipse(((x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k), fill=SNOW)
    for y in range(TOP + 60, height - DRIFT - 60, 130):       # снег по бокам листа
        for x in (rnd.uniform(14, M - 14), W - rnd.uniform(14, M - 14)):
            yy, r = y + rnd.uniform(-40, 40), rnd.uniform(4, 8)
            d.ellipse(((x - r) * k, (yy - r) * k, (x + r) * k, (yy + r) * k), fill=SNOW)
    return img, mask.resize((W, height), Image.LANCZOS)


def _drift(img, height):
    """Сугроб поверх нижнего края листа. Форма, тень и цвет от высоты не зависят: считаем один раз."""
    shape, shadow, snow = _drift_parts()
    img.paste(Image.new("RGB", (W, DRIFT), "#C99B62"), (0, height - DRIFT - 8), shadow)
    img.paste(snow, (0, height - DRIFT), shape)


@lru_cache(maxsize=1)
def _drift_parts():
    k = 2
    shape = Image.new("L", (W * k, DRIFT * k), 0)
    top = [(x * k, (64 - 30 * math.cos((x - 190) / 172) - 10 * math.sin(x / 95)) * k) for x in range(0, W + 1, 4)]
    ImageDraw.Draw(shape).polygon([(0, DRIFT * k), *top, (W * k, DRIFT * k)], fill=255)
    shape = shape.resize((W, DRIFT), Image.LANCZOS)
    # мягкая тень над сугробом, чтобы белый снег читался на белом листе
    shadow = shape.filter(ImageFilter.GaussianBlur(14)).point(lambda v: v * 5 // 10)
    a, b = _rgb(SNOW), _rgb(SHADE)
    strip = Image.new("RGB", (1, DRIFT))
    strip.putdata([tuple(round(p + (q - p) * y / DRIFT) for p, q in zip(a, b)) for y in range(DRIFT)])
    return shape, shadow, strip.resize((W, DRIFT))


def _paint(order, height, final=True):
    t = T[order.get("lang", "ru")]
    if final:
        img = _backdrop(height).copy()
    else:
        img = Image.new("RGB", (W, height), PAPER)    # черновой проход только меряет высоту
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((M, TOP, W - M, height + 60), 44, fill=PAPER)
    d.rounded_rectangle((L, TOP + 20, R, TOP + 28), 4, fill=RED)          # лаковая палочка
    icon, mask = _icon()
    img.paste(icon, (L, 40), mask)

    def text(x, y, s, size, weight=400, fill=INK, right=False):
        d.text((x, y), s, font=font(size, weight), fill=fill, anchor="ra" if right else "la")

    def rule(y):
        for x in range(L, R, 18):
            d.line((x, y, min(x + 9, R), y), fill=LINE, width=3)

    text(L + 200, 72, "MK Family", 54, 800, BG)
    text(L + 200, 142, f"{t['order']} №{order['number']}", 38, 600, BG)
    y = TOP + 64
    text(L, y, t["title"], 64, 750)
    y += 104

    groups, total = totals(order)
    for r, g in zip(order["restaurants"], groups):
        rule(y); y += 34
        text(L, y, r["name"], 38, 700, BG)
        y += 64
        for it in r["items"]:
            price = money(it["price"] * it["qty"])
            f = font(36, 450)
            pw = d.textlength(price, font=font(36, 600))
            lines = wrap(d, it["name"], f, R - L - pw - 40)
            text(R, y, price, 36, 600, right=True)
            for ln in lines:
                text(L, y, ln, 36, 450); y += 46
            if it["qty"] > 1:
                text(L, y, f"{it['qty']} × {money(it['price'])}", 30, 400, MUTED); y += 40
            y += 16
        if order["method"] == "delivery":
            text(L, y, t["delivery"], 32, 400, MUTED)
            text(R, y, t["free"] if g["free"] else t["ask"], 32, 500, MUTED, right=True)
            y += 60
    y += 8
    paid_delivery = order["method"] == "delivery" and not all(g["free"] for g in groups)
    box = 160 if paid_delivery else 124
    d.rectangle((M, y, W - M, y + box), fill=BG)
    text(L, y + 36, t["total"], 44, 600, PAPER)
    text(R, y + 24, money(total), 62, 750, YELLOW, right=True)
    if paid_delivery:
        text(R, y + 104, t["no_del"], 28, 400, "#D8E4DE", right=True)
    y += box + 40

    rows = [(t["delivery"] if order["method"] == "delivery" else t["pickup"], order["time"]),
            (t["addr"], order["address"]), (t["pay"], order["payment"]), (t["people"], str(order["people"]))]
    for k, v in rows:
        text(L, y, k, 32, 400, MUTED)
        for ln in wrap(d, v, font(32, 550), R - L - 300):
            text(L + 300, y, ln, 32, 550); y += 44
        y += 10
    if order.get("note"):
        y += 14
        lines = wrap(d, order["note"], font(30, 400), R - L - 64)
        bh = 44 + 42 + len(lines) * 40 + 22
        d.rectangle((L, y, R, y + bh), fill=SOFT)
        text(L + 32, y + 28, t["note"], 30, 700, BG)
        yy = y + 74
        for ln in lines:
            text(L + 32, yy, ln, 30); yy += 40
        y += bh
    y += 36
    rule(y); y += 28
    for ln in t["foot"].split("\n"):
        text(L, y, ln, 28, 400, MUTED); y += 38
    if order.get("demo", True):
        text(R, y - 76, "ДЕМО", 28, 700, RED, right=True)
    if final:
        _drift(img, height)
    return img, y + 30 + DRIFT


def render(order, path, format=None):
    _, height = _paint(order, 200, final=False)   # первый проход измеряет высоту
    img, _ = _paint(order, int(height))
    img.save(path, format=format)             # path может быть и файлом в памяти (format="PNG")
    return path


DEMO = {
    "number": "0427", "lang": "ru", "people": 2, "method": "delivery", "zone": "city",
    "time": "сегодня к 19:00", "address": "ул. Тестовая, 1 (вымышленный)", "payment": "Картой (имитация)",
    "note": "Блюда без острого: в меню отмечены как неострые.",
    "restaurants": [{"name": "Wok Point", "items": [
        {"name": "Сомян", "price": 3190, "qty": 1},
        {"name": "Жареный рис с курицей", "price": 2790, "qty": 1},
        {"name": "Картофель фри", "price": 1190, "qty": 1}]}],
}

if __name__ == "__main__":
    print(render(DEMO, "receipt-example.png"), "итого", totals(DEMO)[1], "комиссия 1%:", commission(totals(DEMO)[1]))
