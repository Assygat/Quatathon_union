"""Чек заказа в виде картинки для WhatsApp и веб-чата.

Все суммы считаются здесь, в коде, из цен корзины. ИИ к ним не прикасается.
Нужен только Pillow:  pip install pillow
Пример:               python receipt.py
"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:                 # чтобы работал и запуск «python receipt.py»
    sys.path.insert(0, str(ROOT))
from app.delivery import is_free              # пороги бесплатной доставки живут только в delivery.py

FONT = Path(__file__).parent / "fonts" / "Onest.ttf"
W, M, PAD = 1080, 48, 60                      # ширина, поле вокруг чека, отступ внутри
L, R = M + PAD, W - M - PAD                   # левый и правый край текста
BG, PAPER, INK = "#0B4F5C", "#FFFFFF", "#10262B"
MUTED, LINE, ACCENT, SOFT = "#5B7076", "#D5E0E2", "#FF8A3D", "#E8F3F4"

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


def _paint(order, height):
    t = T[order.get("lang", "ru")]
    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)
    d.rectangle((M, M, W - M, height - M), fill=PAPER)
    # узор-треугольники, как на қоржын и коврах
    n, y0, h = 24, M, 40
    step = (W - 2 * M) / n
    for i in range(n):
        x = M + i * step
        d.polygon([(x, y0), (x + step, y0), (x + step / 2, y0 + h)], fill=ACCENT if i % 4 == 1 else BG)

    def text(x, y, s, size, weight=400, fill=INK, right=False):
        d.text((x, y), s, font=font(size, weight), fill=fill, anchor="ra" if right else "la")

    def rule(y):
        for x in range(L, R, 18):
            d.line((x, y, min(x + 9, R), y), fill=LINE, width=3)

    y = M + h + 48
    text(L, y, "MK Family", 34, 700, BG)
    text(R, y, f"{t['order']} №{order['number']}", 34, 500, MUTED, right=True)
    y += 62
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
    text(R, y + 24, money(total), 62, 750, PAPER, right=True)
    if paid_delivery:
        text(R, y + 104, t["no_del"], 28, 400, "#C9E1E4", right=True)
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
        text(R, y - 76, "ДЕМО", 28, 700, BG, right=True)
    return img, y + 40 + M


def render(order, path, format=None):
    _, height = _paint(order, 4000)           # первый проход измеряет высоту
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
