"""Блюда, которые гость назвал сам: «донер с курицей 2 шт», «плов и чай», «торт из NAN».

Разбор (parse_items) работает по словам, без ИИ: для каждого блюда находим количество,
ресторан и уточнение («с курицей», «чайханский»). Подбор (find) ищет блюдо в базе:
- подходит одно — берём его;
- подходит несколько — движок показывает варианты с номерами;
- в нужном ресторане нет — честно говорим и предлагаем замену оттуда же
  (напиток вместо напитка) или похожее блюдо в другом ресторане;
- блюдо не подходит под аллергию или ограничения — называем причину.
Цены и названия берутся только из базы меню.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from app import diets, menu
from app.menu import Dish
from app.text import norm

# ключ: как пишет гость, как называется в меню (или тип блюда через "course:", раздел меню через "category:")
DISHES: list[tuple[str, str, str]] = [
    ("том ям", r"\bтом[- ]?ям\w*|\bтомям\w*", r"том[- ]?ям"),
    ("сомян", r"\b[сц]омь?ян\w*", r"сомян"),
    ("цезарь", r"\bцезар\w*", r"цезар"),
    ("чобан", r"\bчобан\w*", r"чобан"),
    ("гнездо глухаря", r"\bгнезд\w*\s+глухар\w*", r"гнезд\w* глухар"),
    ("айс-ти", r"\bайс[- ]?ти\b", r"айс[- ]?ти"),
    ("пицца", r"\bпицц\w*", r"пицц"),
    ("пепперони", r"\bпепперон\w*", r"пепперон"),
    ("маргарита", r"\bмаргарит\w*", r"маргарит"),
    ("бургер", r"\w*бургер\w*", r"бургер"),
    ("плов", r"\bплов\w*|\bпалау\w*", r"плов"),
    ("лагман", r"\bлагман\w*", r"лагман"),
    ("манты", r"\bмант(?:ы|а|у|ов|ами)?\b", r"\bмант"),
    ("донер", r"\bдонер\w*", r"донер"),
    ("дурум", r"\bдурум\w*", r"дурум"),
    ("рамен", r"\bрамен\w*", r"рамен"),
    ("шашлык", r"\bшашлык\w*", r"шашлык"),
    ("бешбармак", r"\bбешбармак\w*", r"бешбармак"),
    ("ролл", r"\bролл\w*", r"ролл"),
    ("суши", r"\bсуши\b", r"суши"),
    ("паста", r"\bпаст(?:а|у|ы|ой)\b", r"\bпаст[аы]\b"),
    ("лапша", r"\bлапш\w*", r"лапш"),
    ("рис", r"\bрис(?:а|у)?\b", r"\bрис\b"),
    ("пиде", r"\bпиде\b", r"пиде"),
    ("кебаб", r"\bкебаб\w*", r"кебаб"),
    ("самса", r"\bсамс\w*", r"самс"),
    ("сорпа", r"\bсорп\w*", r"сорп"),
    ("куырдак", r"\bкуырдак\w*", r"куырдак"),
    ("стейк", r"\bстейк\w*", r"стейк"),
    ("омлет", r"\bомлет\w*", r"омлет"),
    ("блины", r"\bблин(?:ы|ов|чик\w*|ами)?\b", r"\bблин"),
    ("сырники", r"\bсырник\w*", r"сырник"),
    ("наггетсы", r"\bнаггетс\w*", r"наггетс"),
    ("хачапури", r"\bхачапури\b", r"хачапури"),
    ("шаурма", r"\bша[ув][рe]?м\w*|\bшаверм\w*", r"шаурм"),
    ("хот-дог", r"\bхот[- ]?дог\w*", r"хот[- ]?дог"),
    ("фри", r"\bфри\b|\bкартошк\w*|\bкартофел\w*", r"\bфри\b|картоф"),
    ("торт", r"\bторт(?:ик)?(?:а|у|ы|ом)?\b", r"\bторт"),
    ("чизкейк", r"\bчизкейк\w*", r"чизкейк"),
    ("пахлава", r"\bпахлав\w*", r"пахлав"),
    ("круассан", r"\bкруассан\w*", r"круассан"),
    ("завтрак", r"\bзавтрак\w*", "category:завтрак"),
    ("капучино", r"\bкапучино\b", r"капучино"),
    ("латте", r"\bлатте\b", r"латте"),
    ("кофе", r"\bкофе\b|\bкофейку\b", r"кофе|капучино|латте|американо|эспрессо|\bраф\b|флэт"),
    ("чай", r"\bча(?:й|я|ю|ем|ек|ик|йку|ечку)\b|\bшай\b", r"\bчай\b"),
    ("лимонад", r"\bлимонад\w*", r"лимонад"),
    ("мохито", r"\bмохито\b", r"мохито"),
    ("кола", r"\bкока[- ]?кол\w*|\bкол(?:а|ы|у|ой)\b|\bcola\b", r"\bкола\b"),
    ("айран", r"\bайран\w*", r"айран"),
    ("компот", r"\bкомпот\w*", r"компот"),
    ("морс", r"\bморс\w*", r"\bморс"),
    ("сок", r"\bсок(?:а|и|у|ом)?\b", r"\bсок\b"),
    ("вода", r"\bвод(?:а|ы|у|ичка|ичку|ички)\b|\bбонаква\b|\bминералк\w*", r"бонаква|\bвода\b|боржоми"),
    ("суп", r"\bсуп\w*", "course:суп"),
    ("салат", r"\bсалат\w*", "course:салат"),
    ("десерт", r"\bдесерт\w*|\bсладко\w*", "course:десерт"),
]
GUEST = {key: re.compile(p) for key, p, _ in DISHES}
SIDE_COURSES = {"напиток", "десерт", "гарнир", "соус", "хлеб"}

# Чем заменить, если в ресторане нет: сначала похожее по названию, потом тот же раздел
SIMILAR = {"чай": r"айс[- ]?ти|\bчай\b|компот", "кофе": r"капучино|латте|кофе|американо",
           "кола": r"кола|пепси|фанта|спрайт", "торт": r"чизкейк|торт|медовик|наполеон|пирог|пирожн|десерт",
           "айран": r"айран|тан\b|ряженк", "лимонад": r"лимонад|мохито|айс[- ]?ти"}

# Блюда нет ни в одном ресторане: что похоже по смыслу («шаурма» → донер, «суши» → роллы)
ALIKE = {"шаурма": r"донер|дурум", "суши": r"ролл", "хот-дог": r"франкфурт|сосиск|корн[- ]?дог",
         "кебаб": r"донер|адана|кебаб", "блины": r"сырник|панкейк|блин",
         "гнездо глухаря": r"салат чобан"}   # салата с картофелем пай нет: ближе всего свежий овощной
# «Чая в AFSONA нет»: родительный падеж для частых напитков и десертов
GENITIVE = {"чай": "чая", "кофе": "кофе", "кола": "колы", "айран": "айрана", "лимонад": "лимонада", "сок": "сока",
            "вода": "воды", "компот": "компота", "морс": "морса", "торт": "торта", "капучино": "капучино",
            "латте": "латте", "мохито": "мохито", "айс-ти": "айс-ти", "чизкейк": "чизкейка", "десерт": "десертов"}


def kind_word(name: str) -> str:
    """«Компот из сухофруктов» → «компот», «Айс-ти персик-манго» → «айс-ти»: вид блюда для короткой фразы."""
    word = re.split(r"[\s«»\"]+", name.strip().strip("«»\""))[0].lower()
    return word or name.lower()


# «салат огурчики, помидоры»: овощи ищем в описании салата
VEG = (("огур", r"огур\w*"), ("помид", r"помидор\w*|томат\w*"))

NUM_WORDS = {"один": 1, "одна": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4,
             "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "пару": 2, "пара": 2,
             "бир": 1, "еки": 2, "уш": 3, "бес": 5, "алты": 6, "жети": 7, "сегиз": 8, "тогыз": 9}
_NUM = r"(\d{1,2}|" + "|".join(NUM_WORDS) + r")"
_UNIT = r"(?:шт\w*\.?|штук\w*|порци\w*|дана)"
_NOT_QTY = r"(?!\s*(?:\d|тыс|мын|т\b|к\b|тг|тенге|₸|мин|час|чел|адам|:|\.\d))"
NEGATION = re.compile(r"(?:\bбез|\bубери\w*|\bубрать|\bне надо|\bне нужно|\bне нужен|\bне хочу|\bне буду|"
                      r"\bотмени\w*|\bвместо|\bкерек емес)\s+(?:\w+\s+)?$")
SPLIT = re.compile(r",|;|\n|\bи\b|\bа также\b|\bплюс\b|\bещ[её]\b|\bжане\b|\bтагы\b")
STOP = {"хочу", "давай", "давайте", "можно", "пожалуйста", "нужно", "надо", "есть", "будет", "еще", "ещё", "маган",
        "керек", "бар", "ма", "мне", "нам", "один", "одна", "одну", "штук", "штуки", "порции", "порций", "заказать",
        "закажу", "возьму", "беру", "тоже", "также", "какой", "какая", "какие", "салатик", "салатика"}


def _stem(word: str) -> str:
    return word[:max(3, len(word) - 3)]


def _qty(word: str) -> int | None:
    n = int(word) if word.isdigit() else NUM_WORDS.get(word)
    return n if n and 0 < n <= 50 else None


def _key_match(key: str, d: Dish) -> bool:
    pattern = next(p for k, _, p in DISHES if k == key)
    if pattern.startswith("course:"):
        return d.course == pattern[7:]
    if pattern.startswith("category:"):
        return re.search(pattern[9:], norm(d.category)) is not None
    return re.search(pattern, norm(d.name)) is not None


def _qualifier(word: str, keys: list[str]) -> str | None:
    """«плов чайханский», «праздничный плов»: слово из названия блюда, а не случайное слово фразы."""
    if len(word) < 4 or word in STOP or word.isdigit() or word in NUM_WORDS or any(GUEST[k].fullmatch(word) for k in GUEST):
        return None
    stem = _stem(word)
    hit = any(stem in norm(d.name) for d in menu.all_dishes() if all(_key_match(k, d) for k in keys))
    return stem if hit else None


def parse_items(t: str, restaurants: list[tuple[str, str]]) -> tuple[list[dict], list[str]]:
    """Блюда из фразы (уже нормализованной) и ключи блюд, от которых гость отказался («без плова»).
    restaurants: таблица (название, шаблон) из rules, чтобы понять «торт из NAN»."""
    named = [name for name, pattern in restaurants if re.search(pattern, t)]
    named = list(dict.fromkeys(named))
    items, removed = [], []
    pos = 0
    for seg in SPLIT.split(t):
        start_of_seg = t.find(seg, pos)
        pos = start_of_seg + len(seg) if start_of_seg >= 0 else pos
        mentions = []
        for key, rx in GUEST.items():
            for m in rx.finditer(seg):
                if not any(m.start() < e and s < m.end() for s, e, _ in mentions):
                    mentions.append((m.start(), m.end(), key))
        mentions.sort()
        # «салат цезарь», «суп том ям»: два ключа подряд — одно блюдо
        merged: list[list] = []
        for s, e, key in mentions:
            if merged and re.fullmatch(r"\s*", seg[merged[-1][1]:s]):
                merged[-1][1] = e
                merged[-1][2].append(key)
            else:
                merged.append([s, e, [key]])
        seg_rest = next((name for name, pattern in restaurants if re.search(pattern, seg)), None)
        used = 0                   # «омлет с пепперони»: «пепперони» — уточнение омлета, а не второе блюдо
        for s, e, keys in merged:
            if s < used:
                continue
            if NEGATION.search(seg[:s]):
                removed += keys
                continue
            words, after = [], seg[e:]
            m = re.match(r"\s*(?:с|со)\s+([а-я]{3,})(?:\s+и\s+([а-я]{3,}))?", after)
            if m:
                words += [_stem(w) for w in m.groups() if w]
                after = after[m.end():]
            else:
                m = re.match(r"\s*из\s+([а-я]{4,})", after)
                if m and not any(re.search(p, m.group(1)) for _, p in restaurants):
                    words.append(_stem(m.group(1)))
                    after = after[m.end():]
            nxt = re.match(r"\s*([а-я]+)", after)
            veg = next((stem for stem, rx in VEG if nxt and re.fullmatch(rx, nxt.group(1))), None)
            if veg and "салат" in keys:
                words.append(veg)
                after = after[nxt.end():]
            elif nxt and (q := _qualifier(nxt.group(1), keys)):
                words.append(q)
                after = after[nxt.end():]
            prev = re.search(r"([а-я]+)\s*$", seg[:s])
            if prev and (q := _qualifier(prev.group(1), keys)):
                words.append(q)
            qty = None
            m = re.search(r"(?:^|\s)" + _NUM + r"\s*(?:" + _UNIT + r"|[xх×])?\s*$", seg[:s])
            if m:
                qty = _qty(m.group(1))
            if qty is None:
                m = re.match(r"\s*(?:[xх×]\s*)?" + _NUM + r"\b" + _NOT_QTY, after)
                if m:
                    qty = _qty(m.group(1))
            if qty is None:
                m = re.match(r"\s*(?:[а-я]+\s+){0,2}" + _NUM + r"\s*" + _UNIT, after)
                if m:
                    qty = _qty(m.group(1))
            rest = seg_rest if len(named) > 1 else (named[0] if named else None)
            used = len(seg) - len(after)
            said = seg[s:len(seg) - len(after)].strip() if words else seg[s:e].strip()
            if prev and words and _qualifier(prev.group(1), keys):
                said = f"{prev.group(1)} {said}"
            items.append({"key": keys[-1], "also": keys[:-1], "said": said, "words": words,
                          "qty": qty, "rest": rest, "id": None})
    return items, list(dict.fromkeys(removed))


@lru_cache(maxsize=1)
def _full_names() -> list[tuple[re.Pattern, list[str]]]:
    """Полные названия блюд из базы (от двух слов): «салат сарбон», «нан стайл люля», «донер из курицы».
    Одно название может быть в нескольких ресторанах — тогда несколько id. Длинные названия проверяем первыми."""
    by_name: dict[str, list[str]] = {}
    for d in menu.all_dishes():
        n = norm(d.name).strip(" .,-")
        if d.course != "соус" and len(n.split()) >= 2 and len(n) >= 8:
            by_name.setdefault(n, []).append(d.id)
    out = []
    for n in sorted(by_name, key=len, reverse=True):
        body = r"\s+".join(re.escape(w) for w in n.split())
        out.append((re.compile(r"(?<![а-яa-z0-9])" + body + r"(?![а-яa-z0-9])"), by_name[n]))
    return out


def exact_items(t: str, restaurants: list[tuple[str, str]]) -> tuple[list[dict], str]:
    """Блюда, названные полным названием из меню, — по ВСЕЙ базе и до любых ограничений гостя.
    Возвращает блюда (с количеством) и текст, где эти названия заменены пробелами: дальше
    разбор по видам блюд («салат», «плов») их не трогает и не подменяет похожими."""
    named = [name for name, pattern in restaurants if re.search(pattern, t)]
    taken: list[tuple[int, int]] = []
    found = []
    for rx, ids in _full_names():
        for m in rx.finditer(t):
            s, e = m.span()
            if any(s < b and a < e for a, b in taken) or NEGATION.search(t[:s]):
                continue
            qty, end = None, e
            after = re.match(r"\s*(?:[xх×]\s*)?" + _NUM + r"\b" + _NOT_QTY + r"(?:\s*" + _UNIT + r")?", t[e:]) \
                or re.match(r"\s*" + _NUM + r"\s*" + _UNIT, t[e:])
            if after:
                qty, end = _qty(after.group(1)), e + after.end()
            else:      # «2 донера из курицы»: число в том же предложении, а не «5 штук.» из прошлого
                pre = re.split(r"[.,;\n]", t[:s])[-1]
                before = re.search(r"(?:^|\s)" + _NUM + r"\s*(?:" + _UNIT + r"|[xх×])?\s*$", pre)
                if before:
                    qty = _qty(before.group(1))
            pick = list(ids)
            rests = list(dict.fromkeys(menu.get(i).restaurant for i in pick))
            here = [r for r in rests if r in named]
            if len(here) == 1 and len(rests) > 1:
                pick = [i for i in pick if menu.get(i).restaurant == here[0]]
            rest = menu.get(pick[0]).restaurant if len({menu.get(i).restaurant for i in pick}) == 1 else None
            if rest is None and any(rx_key.search(m.group(0)) for rx_key in GUEST.values()):
                continue   # «салат цезарь» есть в трёх ресторанах: это вид блюда, ресторан выберет разбор по видам
            taken.append((s, end))
            item = {"key": None, "also": [], "said": menu.get(pick[0]).name, "words": [], "qty": qty,
                    "rest": rest, "id": None, "exact": pick}
            if len(named) == 1 and not here:
                item["asked_in"] = named[0]      # «пицца цезарь из Taksim»: в Taksim её нет, скажем и покажем, где есть
            found.append((s, item))
    for s, e in taken:
        t = t[:s] + " " * (e - s) + t[e:]
    return [item for _, item in sorted(found, key=lambda x: x[0])], t


def generic_item(text: str) -> dict | None:
    """Блюдо, которого нет в таблице (его назвал ИИ): ищем по словам названия."""
    words = [_stem(w) for w in re.findall(r"[а-яa-z]{4,}", norm(text)) if w not in STOP][:3]
    if not words:
        return None
    return {"key": None, "also": [], "said": norm(text)[:40], "words": words, "qty": None, "rest": None, "id": None}


def matches(item: dict, with_words: bool = True) -> list[Dish]:
    """Все блюда базы под название (без учёта ресторана и ограничений)."""
    keys = [k for k in [item.get("key"), *item.get("also", [])] if k]
    words = item.get("words") or []
    if not keys:
        return [d for d in menu.all_dishes() if words and all(w in norm(d.name) for w in words)]
    base = [d for d in menu.all_dishes() if d.course != "соус" and all(_key_match(k, d) for k in keys)]
    if not with_words or not words:
        return base
    in_name = [d for d in base if all(w in norm(d.name) for w in words)]
    return in_name or [d for d in base if all(w in norm(f"{d.name} {d.description}") for w in words)]


def other_dish(d: Dish, key: str) -> bool:
    """В названии есть другое конкретное блюдо («Лагман сомян» для ключа «сомян»): это не вариант ключа."""
    return any(k != key and not p.startswith(("course:", "category:")) and re.search(p, norm(d.name))
               for k, _, p in DISHES)


def _first_word(name: str) -> str:
    return (re.findall(r"[а-яa-z]+", norm(name)) or [""])[0]


def same_kind(new: dict, old: dict) -> bool:
    """«Маргарита» вместо выбранной пиццы пепперони: то же основное блюдо (первое слово названия), другой вариант.
    Тогда новое блюдо заменяет старое, а не добавляется к нему."""
    def dishes(item):
        ids = [item.get("id") or item.get("pending")] if item.get("id") or item.get("pending") else item.get("exact")
        return [menu.get(i) for i in ids if menu.get(i)] if ids else matches(item)
    olds = [d for d in dishes(old) if d.course in menu.MAIN]
    news = dishes(new)
    if not olds or not news or {d.id for d in news} & {d.id for d in olds} == {d.id for d in news}:
        return False
    return bool({_first_word(d.name) for d in olds} & {_first_word(d.name) for d in news if d.course in menu.MAIN})


def is_generic(item: dict) -> bool:
    """«салатик», «суп», «салат с огурцами»: тип блюда, а не блюдо. Ресторан выбирают конкретные блюда."""
    pattern = next((p for k, _, p in DISHES if k == item.get("key")), "")
    return pattern.startswith(("course:", "category:"))


def is_side(item: dict) -> bool:
    """Напиток, десерт, гарнир: к основному блюду, ресторан выбирает основное."""
    found = matches(item, with_words=False)
    return bool(found) and sum(d.course in SIDE_COURSES for d in found) * 2 > len(found)


def why_not(d: Dish, no_spicy=False, allergens=(), avoid=(), vegetarian=False, diet=(), diet_strict=False) -> list[str]:
    """Почему блюдо не подходит под ограничения гостя (пусто — подходит)."""
    why = list(menu.blocked_by(d, allergens, avoid))
    why += [w for w in diets.blocked(d.id, diet, diet_strict) if w not in why]
    if no_spicy and d.spicy:
        why.append("острое")
    if vegetarian and not menu.is_vegetarian_candidate(d):
        why.append("мясо или рыба")
    return why


RELATED = {"рыба": "морепродукты", "морепродукты": "рыба"}


@dataclass
class Found:
    allowed: list[Dish] = field(default_factory=list)              # подходят, в нужном ресторане
    blocked: list[tuple[Dish, list[str]]] = field(default_factory=list)
    related: list[tuple[Dish, str]] = field(default_factory=list)  # аллергия на рыбу, а в блюде морепродукты
    elsewhere: list[Dish] = field(default_factory=list)            # есть в других ресторанах
    instead: list[Dish] = field(default_factory=list)              # замена в том же ресторане


def find(item: dict, scope: str | None, filters: dict) -> Found:
    out = Found()
    every = matches(item)
    here = [d for d in every if scope is None or d.restaurant == scope]
    for d in here:
        why = why_not(d, **filters)
        if why:
            out.blocked.append((d, why))
        else:
            out.allowed.append(d)
    for d in out.allowed:
        rel = [RELATED[a] for a in filters.get("allergens", ()) if a in RELATED and RELATED[a] in d.mentions]
        if rel:
            out.related.append((d, rel[0]))
    rank = lambda d: (d.ask_operator, d.price, d.id)
    out.allowed.sort(key=rank)
    if not here:
        pool = [d for d in every if not why_not(d, **filters)]
        if not pool and item.get("words"):
            pool = [d for d in matches(item, with_words=False) if not why_not(d, **filters)]  # «пицца с ананасами»
        alike = ALIKE.get(item.get("key") or "")
        if not every and alike:
            similar = [d for d in menu.all_dishes() if re.search(alike, norm(d.name)) and not why_not(d, **filters)
                       and (d.course not in SIDE_COURSES or item.get("key") == "гнездо глухаря")]
            pool = [d for d in similar if scope is None or d.restaurant == scope] or similar
        out.elsewhere = sorted(pool, key=rank)
        if scope and is_side(item):
            out.instead = replacements(item, scope, filters)
    return out


def replacements(item: dict, scope: str, filters: dict, limit: int = 3) -> list[Dish]:
    """Чем заменить в том же ресторане: похожее по названию, иначе тот же раздел меню."""
    courses = {d.course for d in matches(item, with_words=False)} or {"напиток"}
    pool = [d for d in menu.all_dishes() if d.restaurant == scope and d.course in courses
            and not why_not(d, **filters)]
    similar = SIMILAR.get(item.get("key") or "")
    first = [d for d in pool if similar and re.search(similar, norm(d.name))]
    rest = [d for d in pool if d not in first]
    return (sorted(first, key=lambda d: (d.price, d.id)) + sorted(rest, key=lambda d: (d.price, d.id)))[:limit]
