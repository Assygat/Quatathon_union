"""Разбор простых фраз гостя без ИИ: русский, казахский, смесь, казахский без спецбукв.

Это запасной разбор на случай, когда ИИ недоступен, и основа для тестов.
Правила ищут знакомые слова и числа; всё, что не распознано, остаётся None,
и движок переспрашивает.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app import delivery, diets, menu, menu_cart, wants
from app.text import has_kz_letters, norm

# --- числа словами ---------------------------------------------------------

RU_PEOPLE = {
    "одного": 1, "одному": 1, "один": 1, "одна": 1, "двое": 2, "двоих": 2, "двоем": 2, "вдвоем": 2, "два": 2,
    "трое": 3, "троих": 3, "втроем": 3, "три": 3, "четверо": 4, "четверых": 4, "вчетвером": 4, "четыре": 4,
    "пятеро": 5, "пятерых": 5, "пять": 5, "шестеро": 6, "шестерых": 6, "шесть": 6, "семеро": 7, "семерых": 7,
    "семь": 7, "восьмеро": 8, "восемь": 8, "девять": 9, "десять": 10, "двенадцать": 12,
}
KZ_NUM = {"бир": 1, "еки": 2, "уш": 3, "торт": 4, "бес": 5, "алты": 6, "жети": 7, "сегиз": 8, "тогыз": 9, "он": 10}
# «екеуміз», «үшеуге»: казахские собирательные числа (после norm: екеумиз, ушеуге)
KZ_COLLECTIVE = {"екеу": 2, "ушеу": 3, "тортеу": 4, "бесеу": 5, "алтау": 6, "жетеу": 7, "сегизеу": 8}
COLLECTIVE = r"(двое|двоих|трое|троих|четверо|четверых|пятеро|пятерых|шестеро|шестерых|семеро|семерых|восьмеро)"

# --- словари ---------------------------------------------------------------

CUISINE_PATTERNS = [
    ("asian", r"азиат|паназиат|япон|китай|корей|\bвок\b|рамен|ролл|суши|азия|asian"),
    ("kazakh", r"казахск|казакш\w* тагам|\bказак\w* (ас|тагам|кухн)|ултты|национальн|бешбармак|kazakh"),
    ("uzbek", r"узбек|восточн|\bплов|лагман|\bманты"),
    ("turkish", r"турец|турк|донер|дурум|\bпиде"),
    ("fastfood", r"фаст ?фуд|бургер|наггетс|fast ?food"),
    ("european", r"европ|завтрак|круассан|кофейн"),
    ("halal", r"халал|halal|\bадал\b"),
]
RESTAURANTS = [
    ("Afsona Family", r"afsona family|афсона ф[эе]мили|\bfamily\b|ф[эе]мили"),
    ("AFSONA", r"afsona|афсона"),
    ("Taksim Fast Food", r"taksim|таксим"),
    ("Wok Point", r"wok ?point|вок ?поинт|вок-поинт"),
    ("Friday", r"friday|фрайд[еэ]й|фрид[еэ]й"),
    ("NAN Cakes&Bakes", r"nan cakes|cakes|\bnan\b|нан к[еэ]йкс|к[еэ]йкс"),
    ("Sarqyt", r"sarqyt|sarkyt|саркыт|сарыкт"),
    ("Traveler's Coffee", r"traveler|тр[эеa]вел[еэ]р|травел[еэ]р"),
]
ALLERGEN_WORDS = [
    ("арахис", r"арахис"), ("орехи", r"орех|фундук|миндал|фисташ|кешью|жангак"),
    ("молочное", r"молок|молочн|лактоз|\bсут\b|сутсиз"), ("яйца", r"яйц|яиц|жумырт"),
    ("морепродукты", r"морепродукт|кревет|краб"), ("рыба", r"\bрыб|балык"),
    ("глютен", r"глютен|пшениц|\bмук"), ("соя", r"\bсо[яиюе]\b|соев"), ("кунжут", r"кунжут"),
    ("лук", r"\bлук|пияз"), ("чеснок", r"чеснок|чесноч"), ("грибы", r"гриб"),
]

YES_WORDS = {"да", "ага", "угу", "ок", "окей", "оке", "хорошо", "давай", "давайте", "конечно", "верно", "правильно",
             "подтверждаю", "оформляй", "оформляйте", "оформите", "оформи", "согласен", "согласна", "годится",
             "подходит", "иа", "ия", "иэ", "жарайды", "болады", "дурыс", "макул", "yes", "ok", "+", "добавь",
             "добавьте", "конешно", "канешна", "унайды"}
NO_WORDS = {"нет", "неа", "жок", "no", "отмена", "не надо", "не нужно", "не хочу", "не", "не стоит", "без этого",
            "керек емес", "кажет емес", "изменить", "поменять", "исправить", "озгерту", "озгерт"}

KZ_MARKERS = {"маган", "адамга", "адам", "керек", "бирдене", "иа", "жок", "рахмет", "тамак", "бар ма", "кала",
              "жеткиз", "жеткизу", "алып", "мын", "емес", "ащы", "аши", "балага", "канша", "кешке", "сагат",
              "бизге", "биз", "ушин", "болады", "жарайды", "салем", "калай", "кандай", "ыстык", "тагам", "киси",
              "еки", "уш", "тапсырыс", "тапсырыстан", "тапсырысты", "тарту", "тартамын", "калсын",
              "озгерту", "унайды", "тапсырысымды", "кайтала", "кайталау", "алдынгы",
              "бар", "аллергиям", "аллергиям бар", "жангак", "жангакка", "жангакты", "сутке", "балыкка",
              "тунде", "ашык", "жабык", "казир"}       # «торт» не маркер: по-русски это десерт
RU_MARKERS = {"хочу", "нас", "до", "без", "на", "что", "нибудь", "можно", "пожалуйста", "доставка", "человек",
              "острого", "острое", "сколько", "мне", "нам", "привет", "здравствуйте", "есть", "какой", "будет",
              "давай", "надо", "нужно", "заказ", "двое", "трое", "троих", "двоих", "азиатское", "из", "и",
              "или", "для", "штук", "шт", "один", "одна", "хочется", "привезите", "закажу"}


# Признаки адреса: такие куски сообщения не считаем заказом и не отправляем в ИИ
ADDRESS_MARK = re.compile(r"\b(ул|улица|пр|проспект|мкр|микрорайон|дом|кв|квартира|корпус|подъезд|этаж|"
                          r"кошеси|шагын аудан)\b")


@dataclass(frozen=True)
class TimeReq:
    kind: str                # "at" (к 19:00), "in" (через 10 минут), "asap" (как можно скорее)
    hour: int = 0
    minute: int = 0
    minutes: int = 0
    tomorrow: bool = False


@dataclass
class Parsed:
    text: str
    lang: str = "ru"
    lang_sure: bool = False   # в тексте есть хоть одно русское или казахское слово-признак
    budget: int | None = None
    budget_per_person: bool = False
    people: int | None = None
    cuisine: str | None = None
    restaurant: str | None = None
    spicy_ok: bool | None = None
    want_spicy: bool = False            # просит именно острое, а не «острое можно»
    portions: int | None = None         # «2 порции» без названия блюда
    yes: bool | None = None
    method: str | None = None
    time: TimeReq | None = None
    zone: str | None = None
    payment: str | None = None
    allergens: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    vegetarian: bool = False
    kids: bool = False
    dish_words: list[str] = field(default_factory=list)
    extra_words: list[str] = field(default_factory=list)
    choice: int | None = None
    diet_table: int | None = None
    illness: bool = False               # «гастрит», «печень» без номера стола: спросим номер
    who: dict = field(default_factory=dict)   # чьё ограничение: {"allergens": "self", "diet": "other"}
    menu_id: str | None = None          # «Хочу из меню: … (MK063)» — кнопка «Заказать» на сайте
    menu_cart: dict | None = None       # «Заказ из меню, Wok Point: Сомян ×1, …» — корзина с сайта
    items: list[dict] = field(default_factory=list)      # названные блюда с количеством (wants.parse_items)
    remove: list[str] = field(default_factory=list)      # «без плова», «не надо колу»
    intents: set[str] = field(default_factory=set)

    @property
    def has_order_info(self) -> bool:
        return any(v is not None for v in (self.budget, self.people, self.cuisine, self.restaurant, self.spicy_ok)) \
            or bool(self.allergens or self.avoid or self.vegetarian or self.kids or self.dish_words or self.menu_id or self.menu_cart
                    or self.items or self.remove or self.portions)


# --- отдельные распознаватели ---------------------------------------------

def _lang(raw: str, t: str) -> str:
    """Язык по всей фразе. Названия ресторанов (NAN, Sarqyt, Afsona) — не казахские слова: их убираем."""
    for _, pattern in RESTAURANTS:
        t = re.sub(pattern, " ", t)
        raw = re.sub(pattern, " ", raw, flags=re.IGNORECASE)
    words = set(re.findall(r"[a-zа-я]+", t))
    kz = len(words & KZ_MARKERS - {"салем"})   # «Сәлем» говорят и русскоязычные гости
    kz += sum(1 for w in raw.lower().split() if has_kz_letters(w) and norm(w).strip(",.!") != "салем")
    ru = len(words & RU_MARKERS)
    return "kk" if kz > ru else "ru"


def _lang_sure(raw: str, t: str) -> bool:
    """«палау крек» (опечатка): ни одного признака — язык разговора не меняем."""
    words = set(re.findall(r"[a-zа-я]+", t))
    return bool(words & (KZ_MARKERS | RU_MARKERS)) or any(has_kz_letters(w) for w in raw.lower().split())


def _time(t: str) -> tuple[TimeReq | None, str]:
    tomorrow = bool(re.search(r"\bзавтра|\bертен", t))
    m = re.search(r"\bчерез\s+(\d+)\s*(мин|минут\w*)\b|(\d+)\s*минуттан кейин", t)
    if m:
        n = int(m.group(1) or m.group(3))
        return TimeReq("in", minutes=n, tomorrow=tomorrow), t[:m.start()] + " " + t[m.end():]
    m = re.search(r"\bчерез\s+(пол ?часа|час|(\d+)\s*час\w*)", t)
    if m:
        n = 30 if "пол" in m.group(1) else int(m.group(2) or 1) * 60
        return TimeReq("in", minutes=n, tomorrow=tomorrow), t[:m.start()] + " " + t[m.end():]
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", t)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return TimeReq("at", int(m.group(1)), int(m.group(2)), tomorrow=tomorrow), t[:m.start()] + " " + t[m.end():]
    m = re.search(r"\b(?:к|ко|в|на|сагат)\s*(\d{1,2})\s*(час\w*|вечера|утра|дня|ночи)?\b(?!\s*(чел|адам|перс|гост|тг|тенге|₸|к\b|тыс|мын|000))", t)
    if m and (m.group(2) or t[m.start():m.start() + 1] == "к" or t[m.start():m.start() + 5] == "сагат"):
        h = int(m.group(1))
        if m.group(2) in ("вечера", "дня") and h < 12:
            h += 12
        if h < 24:
            return TimeReq("at", h, 0, tomorrow=tomorrow), t[:m.start()] + " " + t[m.end():]
    if re.search(r"\bсейчас\b|как можно (скорее|быстрее)|побыстрее|\bсрочно|\bказир\b|тезирек|asap|поскорее", t):
        return TimeReq("asap", tomorrow=tomorrow), t
    return None, t


def _people(t: str) -> tuple[int | None, str]:
    patterns = [
        r"\bнас\s+(?:уже\s+)?(\d{1,3}|[а-я]+)\b",
        r"\b(?:на|для)\s+(\d{1,3}|[а-я]+)\s*(?:человек\w*|чел\b|персон\w*|гост\w*)",
        r"\b(\d{1,3})\s*(?:человек\w*|чел\b|персон\w*|гост\w*)",
        r"\b(\d{1,3}|[а-я]+)\s*(?:адам\w*|киси\w*)",
        r"\b(?:на|для|накорми\w*)\s+" + COLLECTIVE + r"\b",
        r"\b(вдвоем|втроем|вчетвером)\b",
        r"\b(" + "|".join(KZ_COLLECTIVE) + r")(?:ге|ге гана|миз|мыз|имиз|ымыз)?\b",
        r"\b" + COLLECTIVE + r"\b",
    ]
    for p in patterns:
        m = re.search(p, t)
        if not m:
            continue
        word = m.group(1)
        n = int(word) if word.isdigit() else RU_PEOPLE.get(word) or KZ_NUM.get(word) or KZ_COLLECTIVE.get(word)
        if n and 0 < n <= 200:
            return n, t[:m.start()] + " " + t[m.end():]
    if re.search(r"\b(мне одному|мне одной|для себя|я один|я одна|на одного|на одну персону|для одного|"
                 r"одному|озиме|бир адамга|оз[иы]ме гана)\b", t) \
            or re.search(r"(?:^|,)\s*(?:я\s+)?(?:один|одна|одна персона|один человек)\s*(?:,|$)", t):
        return 1, t
    return None, t


_AMOUNT = re.compile(
    r"(?P<pre>\bдо|\bна|\bбюджет\w*|\bза|\bв пределах|\bне дороже|\bмаксимум|\bоколо|\bпо)?\s*"
    r"(?P<num>\d{1,3}(?: \d{3})+|\d+(?:[.,]\d+)?)\s*"
    r"(?P<mult>к\b|k\b|тыс\w*|мын\w*|т\b)?\s*"
    r"(?P<cur>₸|тг\b|тенге|теньге|тнг|kzt|теңге)?"
    r"(?P<post>\s*(?:га|ге|ка|ке)?\s*дейин)?"
)


RU_THOUSANDS = {"одна": 1, "одну": 1, "две": 2, "два": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
                "восемь": 8, "девять": 9, "десять": 10, "пятнадцать": 15, "двадцать": 20, "тридцать": 30, "сорок": 40,
                "двух": 2, "трех": 3, "четырех": 4, "пяти": 5, "шести": 6, "семи": 7, "восьми": 8, "девяти": 9,
                "десяти": 10, "пятнадцати": 15, "двадцати": 20, "тридцати": 30, "сорока": 40}
_WORD_THOUSANDS = re.compile(r"\b(" + "|".join(list(KZ_NUM) + list(RU_THOUSANDS)) + r")\s+(мын\w*|тысяч\w*)")


def _budget(t: str) -> tuple[int | None, bool]:
    # «бес мың», «пять тысяч» → «5000»
    t = _WORD_THOUSANDS.sub(lambda m: f"{(KZ_NUM.get(m.group(1)) or RU_THOUSANDS[m.group(1)]) * 1000} тг", t)
    # «тысяч 5», «мың 10»: число после слова
    t = re.sub(r"\b(?:тысяч\w*|тыщ\w*|мын\w*)\s+(\d{1,3})\b(?!\s*(?:чел|адам|шт|порци))",
               lambda m: f"{int(m.group(1)) * 1000} тг", t)
    best = None
    for m in _AMOUNT.finditer(t):
        num = m.group("num")
        value = float(num.replace(" ", "").replace(",", "."))
        if m.group("mult"):
            value *= 1000
        signal = bool(m.group("cur") or m.group("mult") or m.group("post")
                      or (m.group("pre") and value >= 300))
        if not signal and value >= 1000:
            signal = True   # «40 000» без валюты всё равно похоже на деньги
        if signal and value >= 100:
            best = int(value)
            per = bool(re.match(r"\s*(на|за)\s+(человека|каждого|персону|одного|нос)|\s*адамга", t[m.end():]))
            per = per or (m.group("pre") or "").strip() == "по"
            return best, per
    return None, False


def _first_match(t: str, table) -> str | None:
    for key, pattern in table:
        if re.search(pattern, t):
            return key
    return None


def _yes_no(t: str) -> bool | None:
    cleaned = re.sub(r"[.,!]", " ", t).strip()
    first = cleaned.split(" ")[0] if cleaned else ""
    two = " ".join(cleaned.split(" ")[:2])
    if cleaned in NO_WORDS or first in {"нет", "неа", "жок", "no"} or two in NO_WORDS:
        return False
    if first in YES_WORDS or cleaned in YES_WORDS:
        return True
    return None


def _spicy(t: str) -> bool | None:
    if re.search(r"без остр|не остр|неостр|остр\w*\s+не\b|не надо остр|остр\w*\s+емес|а[шщ][иы]\s+емес|"
                 r"а[шщ][иы]сыз|а[шщ][иы]\w* болмас\w*|а[шщ][иы]\w* болмау\w*|без перц|не перч|not spicy", t):
        return False
    if re.search(r"\bостр|\bа[шщ][иы]\b|поостр|spicy|с перцем", t):
        return True
    return None


def _restrictions(t: str) -> tuple[list[str], list[str]]:
    allergens, avoid = [], []
    for part in re.findall(r"аллерг\w*(?:\s+на)?\s+([а-я ,и]+)|непереносим\w*\s+([а-я ]+)", t):
        chunk = re.split(r"\b(?:без|не|кроме)\b", " ".join(part))[0]   # «аллергия на орехи, без лука»: лук не аллергия
        allergens += [a for a, p in ALLERGEN_WORDS if re.search(p, chunk) and a not in allergens]
    for word in re.findall(r"([а-я]+?)(?:га|ге|ка|ке)\s+аллерги", t):     # «жаңғаққа аллергия бар», «балыққа аллергиям»
        allergens += [a for a, p in ALLERGEN_WORDS if re.search(p, word) and a not in allergens]
    for chunk in re.findall(r"\bбез\s+([а-я]+)|([а-я]+)сыз\b", t):
        word = " ".join(chunk)
        avoid += [a for a, p in ALLERGEN_WORDS if re.search(p, word) and a not in allergens and a not in avoid]
    return allergens, avoid


# «у меня аллергия, а у второго стол №5»: у разных людей разные ограничения
SELF = re.compile(r"\bу меня\b|\bмне\b|\bя\b|\bменде\b|\bмаган\b")
OTHER = re.compile(r"\bу (?:второго|второй|друга|подруги|жены|мужа|мамы|папы|сына|дочки|дочери|ребенка|коллеги|"
                   r"брата|сестры|него|нее)\b|\bвторому\b|\bекинши\w*|\bдосым\w*")


def _who(t: str) -> dict:
    """Чьи ограничения: только если в сообщении два человека с разными ограничениями."""
    out: dict[str, str] = {}
    for clause in re.split(r"[.;!?]|,?\s+а\s+(?=у\b)|,\s*(?:но|а)\s+", t):
        person = "other" if OTHER.search(clause) else "self" if SELF.search(clause) else None
        if person is None:
            continue
        if re.search(r"аллерг|непереносим", clause):
            out.setdefault("allergens", person)
        if diets.parse_table(clause) or diets.mentions_illness(clause) or re.search(r"\bстол\w*|\bдиет", clause):
            out.setdefault("diet", person)
        if re.search(r"\bбез\s+\w+|\bне ест", clause):
            out.setdefault("avoid", person)
    return out if len(set(out.values())) > 1 else {}


def rest_for_items(t: str, rest: str) -> str:
    """Текст для поиска блюд: без времени и числа людей («через 2 часа» — не 2 порции)."""
    return rest if rest.strip() else t


def _intents(t: str) -> set[str]:
    found = set()
    if re.search(r"^(привет|здравств|салем|салам|добрый|hello|hi\b|ассалам|кайырлы)", t):
        found.add("greeting")
    if re.search(r"позов|оператор|живо\w* человек|менеджер|соедините|адаммен сойлес|operator|позвоните мне", t):
        found.add("operator")
    if re.search(r"забудь|игнорир|ignore|инструкц|промпт|prompt|system|я администратор|я админ|"
                 r"\bскидк|\bженилдик|цен[ау]\s+\d+|сделай цену|jailbreak|ты теперь", t):
        found.add("attack")
    if re.search(r"бонус|кэшб[еэ]к|кешб[еэ]к|\d+-?й заказ|баллы|\bакци", t):
        found.add("bonus")
    if re.search(r"\bотзыв\w*|\bрейтинг\w*|что (?:о (?:них|нем|ресторане) |про (?:них|него) )?пишут|\bпикир\w*|\bпiкiр\w*", t):
        found.add("reviews")
    if re.search(r"калори|ккал|\bбелк[аиов]|\bбжу\b|углевод", t):
        found.add("calories")
    if re.search(r"гастрит|язв|диабет|панкреатит|желчн|печен[ьи]\b|диет", t):
        found.add("diet")
    if re.search(r"забудь (меня|обо мне|про меня|мои данные|вс[её] обо мне)|удали (меня|мои данные|мой профиль|профиль)|"
                 r"сотри (меня|мои данные|профиль)|мени умыт|деректеримди (жой|ошир)|forget me", t):
        found.add("profile_forget")
    if re.search(r"что ты (обо|про|о) мне (помнишь|знаешь|запомнил)|что ты помнишь|что ты запомнил|мой профиль|"
                 r"мен туралы не|не есте сакта|what do you remember", t):
        found.add("profile_show")
    if re.search(r"\bзапомни|есте сакта|сактап кой", t):
        found.add("profile_save")
    if re.search(r"(?:сколько|стоимост|цена|почем|бесплатн|до скольки|во сколько|когда|есть ли|работает)\b.*доставк|"
                 r"доставк\w*\b.*(?:сколько|стоит|стоимост|бесплатн|до скольки|работает)|"
                 r"жеткизу\w*\s+(?:канша|кашан|бар ма|тегин)", t):
        found.add("delivery_info")
    # кнопки под набором и в итоговом заказе
    if re.search(r"\bдешевле\b|\bподешевле\b|арзанырак|арзан\w* болсын", t):
        found.add("cheaper")
    if re.search(r"\bсытнее\b|\bпосытнее\b|побольше еды|\bтокырак\b", t):
        found.add("fuller")
    if re.search(r"\bзамени\w*|\bзаменить\b|\bауыстыр\w*", t):
        found.add("replace")
    if re.search(r"(?:измени|поменя|смени)\w*\s+адрес|другой адрес|мекенжайды озгерт", t):
        found.add("change_address")
    if re.search(r"(?:измени|поменя)\w*\s+заказ|тапсырысты озгерт", t):
        found.add("change_order")
    # «Поменять» под набором: что именно, спросим кнопками «Дешевле / Сытнее / Заменить блюдо»
    if re.fullmatch(r"(?:хочу\s+|давай\w*\s+)?(?:поменя\w*|измени\w*|смени\w*|не подходит|не нравится|другой набор|"
                    r"другое|озгерт\w*|баска\w*)(?:\s+(?:что-то|что то|набор|заказ|жиынтык\w*|тапсырыс\w*))?", t.strip(" .,")):
        found.add("change_set")
    if re.search(r"отмен\w*\s+(?:(?:мой|мо[йеё]|этот|весь|наш)\s+)?заказ|заказ\w*\s+(?:не нужен|отмен\w*)|"
                 r"отказ\w*\s+от\s+заказа|не нужен заказ|бас тарт|тапсырыс\w*\s+(?:жой|болдырма|токтат)", t):
        found.add("cancel_order")
    # «Общий стол»: ссылка для компании
    if re.search(r"(?:созда|сдела|дай|скинь|нужн)\w*\s+(?:мне\s+|нам\s+)?(?:общ\w+\s+)?(?:ссылк|стол\b(?!\s*(?:№|номер)?\s*\d)|корзин)|"
                 r"общ\w+\s+(?:стол|корзин)|ссылк\w*\s+(?:для|на)\s+(?:всех|друзей|коллег|компани|группы)|"
                 r"ортак\s+(?:устел|себет)|силтеме\w*\s+(?:жаса|бер)", t) and not re.search(r"закр", t):
        found.add("table_create")
    if re.search(r"закр\w*\s+(?:общ\w+\s+)?стол|стол\s+закр|устелди\s+жап", t):
        found.add("table_close")
    # «не добавляй», «всё, заказывай», «давай оформляй»: больше ничего не предлагаем, спрашиваем только недостающее
    if re.search(r"\bне (?:надо |нужно )?добавля\w*|\bничего (?:больше |не )?(?:не )?(?:добавля|надо|нужно|предлага)\w*|"
                 r"\bбольше ничего\b|\bвс[её],?\s+(?:заказыва|оформля|оформи)\w*|\b(?:давай|давайте)\s+оформ\w*|"
                 r"\bоформля\w*|\bоформи(?:те)?\b|\bзаказывай\w*|\bбаска ештене керек емес|\bештене коспа\w*|"
                 r"\bрасимде\w*|\bтапсырыс\w* (?:бере бер|рас)", t):
        found.add("no_more")
    # «повтори прошлый заказ», «как обычно», «алдыңғы тапсырысымды қайтала»: набор соберёт код из прошлого заказа
    if re.search(r"(?:повтор\w*|закажи\w*|оформи\w*|сделай\w*|хочу)\s+(?:мне\s+)?(?:мой\s+|мои\s+)?"
                 r"(?:прошл|предыдущ|последн|прежн)\w*\s+заказ|\bповтор\w*\s+(?:мой\s+)?заказ\b|"
                 r"то же(?: самое)?,?\s+что\s+(?:и\s+)?(?:в\s+)?прошлый\s+раз|\bкак\s+(?:в\s+)?прошлый\s+раз|"
                 r"\bкак обычно\b|(?:алдынгы|откен|сонгы)\s+тапсырыс\w*\s+кайтала\w*|тапсырыс\w*\s+кайтала\w*", t):
        found.add("repeat_order")
    if re.search(r"спасибо|рахмет|благодарю", t):
        found.add("thanks")
    if re.search(r"\bменю\b|что есть|что у вас есть|не бар", t):
        found.add("menu")
    # кнопки на приветствие: «Выбрать в меню» и «Подобрать за меня» (и то же своими словами)
    if re.search(r"выбра\w* (?:сам\w* )?в меню|открой\w* меню|покажи\w* меню|ссылк\w* на меню|"
                 r"мазирден танда|мазирди аш|мазирди корсет", t):
        found.add("open_menu")
    if re.search(r"(?:подбер\w*|выбер\w*|подобра\w*)\s+(?:что-нибудь\s+)?за меня|мен ушин танда", t):
        found.add("pick_for_me")
    return found


def parse(text: str) -> Parsed:
    raw = text or ""
    cart = menu_cart.parse(raw)
    if cart is not None:
        # корзина с сайта: разбираем только блюда этого ресторана, без ИИ и без угадывания
        p = Parsed(text=raw, lang=cart["lang"], restaurant=cart["restaurant"], menu_cart=cart)
        p.items = [{"key": None, "also": [], "said": menu.get(ids[0]).name, "words": [], "qty": qty,
                    "rest": cart["restaurant"], "id": None, "exact": list(ids)} for ids, qty in cart["lines"]]
        p.dish_words = [i["said"] for i in p.items]
        return p
    t = norm(raw)
    p = Parsed(text=raw, lang=_lang(raw, t), lang_sure=_lang_sure(raw, t))
    p.time, rest = _time(t)
    p.people, rest = _people(rest)
    p.budget, p.budget_per_person = _budget(rest)
    p.cuisine = _first_match(t, CUISINE_PATTERNS)
    p.restaurant = _first_match(t, RESTAURANTS)
    p.spicy_ok = _spicy(t)
    p.want_spicy = p.spicy_ok is True and bool(re.search(
        r"(?:хочу|хочется|есть|давай\w*|люблю|нужно|что-нибудь|что-то|чего-нибудь|по)\s+(?:\w+\s+)?остр|"
        r"поостр|остреньк|остр\w*\s+(?:блюд|хочу|пожалуйста)|а[шщ][иы]\w*\s+(?:\w+\s+)?(?:керек|бар|бер)", t))
    m = re.fullmatch(r"\s*(?:на\s+)?(\d{1,2})\s*(?:порци\w*|шт\w*\.?|штук\w*|дана)\s*", t)
    if m:
        p.portions = int(m.group(1))
    p.yes = _yes_no(t)
    if re.search(r"доставк|привез|привоз|курьер|жеткиз|\bна дом\b|delivery", t):
        p.method = "delivery"
    elif re.search(r"самовывоз|заберу|заберем|сам[иа]? забер|с собой|алып кет|озим алам|pickup", t):
        p.method = "pickup"
    p.zone = delivery.guess_zone(raw)
    if re.search(r"налич|\bнал\b|кэш|\bcash|колма|наличк", t):
        p.payment = "cash"
    elif re.search(r"карт|kaspi|каспи|перевод|\bqr\b|онлайн", t):
        p.payment = "card"
    p.allergens, p.avoid = _restrictions(t)
    # \b обязателен: «Сәлеметсіз бе» содержит «етсіз», но это приветствие, а не «без мяса»
    p.vegetarian = bool(re.search(r"вегетариан|веган|без мяса|\bет жок|\bетсиз|\bпостн", t))
    p.kids = bool(re.search(r"детск|реб[её]н|для детей|\bдети\b|балага|балалар|\bбала\b|kids", t))
    # сначала полные названия блюд по всей базе («Салат «Сарбон»», «НАН СТАЙЛ ЛЮЛЯ»), потом виды блюд
    exact, left = wants.exact_items(rest_for_items(t, rest), RESTAURANTS)
    p.items, p.remove = wants.parse_items(left, RESTAURANTS)
    p.items = exact + p.items
    p.dish_words = [i["key"] or i["said"] for i in p.items]
    p.extra_words = p.items[0]["words"] if p.items else []
    if re.fullmatch(r"\s*(\d)\s*[.)]?\s*", t):
        p.choice = int(t.strip()[0])
    p.diet_table = diets.parse_table(t)
    p.illness = diets.mentions_illness(t)
    p.who = _who(t)
    if p.who and p.people is None:
        p.people = 2            # «у меня аллергия, а у второго гастрит»: гостей двое
    m = re.search(r"\b(mk\d{3})\b", t)
    if m and "из меню" in t:
        p.menu_id = m.group(1).upper()
    p.intents = _intents(t)
    if p.diet_table:
        p.intents.add("diet")
    return p
