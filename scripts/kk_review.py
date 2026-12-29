"""Собирает docs/KK_REVIEW.md: все казахские фразы бота таблицей для проверки носителем языка.

Запуск: .venv/Scripts/python scripts/kk_review.py
Тексты берутся прямо из кода (app/templates.py, receipt/receipt.py и др.), поэтому после правки фраз файл
нужно пересобрать. Тест tests/test_night_fixes.py проверяет, что в документе есть каждая казахская фраза.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import card, menu_cart, templates  # noqa: E402
from app.channels import web  # noqa: E402
from receipt import receipt  # noqa: E402

OUT = ROOT / "docs" / "KK_REVIEW.md"

# где появляется фраза: по ключу шаблона, первое совпадение сверху
WHERE = [
    (r"^(start|no_text|too_long|too_fast|lost_context|error|thanks)$", "Общие ответы: приветствие, сбой, слишком длинно или часто"),
    (r"^ask_(people|budget)", "Уточнение перед набором: сколько вас, бюджет, острое"),
    (r"^(c_diet|diet|ask_table|nothing_diet|who_|for_)", "Медицинские столы и разные ограничения у гостей"),
    (r"^(allergy_|btn_allergy|receipt_allergy_ok$|allergy_note$|avoid_note$)", "Блюдо с аллергеном: вопрос и ответы"),
    (r"^(why_repeat|repeat_|btn_repeat)", "Повтор прошлого заказа"),
    (r"^(why_menu|menu_cart|open_menu|btn_open_menu|btn_menu_link|btn_pick_for_me)", "Корзина с сайта-меню и кнопки приветствия"),
    (r"^(why_|reason_|advice$|suggest_restaurant$|alternative_cuisine$|named_from$|start_with$)", "Первая фраза над набором: почему этот ресторан"),
    (r"^card_table$|^table_|^btn_copy|^btn_manage_table$", "Общий стол: создание и закрытие (организатор)"),
    (r"^(tc_|btn_tc)", "Общий стол по коду в чате (друг организатора)"),
    (r"^c_", "Комментарий внизу чека (набор и заказ)"),
    (r"^(card_|set_for$|total|your_order$|people_unit$)", "Заголовок и итог чека"),
    (r"^(q_set|set_change|confirm_set|updated|no_cheaper|no_fuller|replace_which|no_replace|what_change)", "Под набором: «Ұнайды / Өзгерту», дешевле, сытнее, замена"),
    (r"^cart_", "Правка готового набора: «убери», «добавь ещё»"),
    (r"^(upsell_|above_budget$)", "Допродажа"),
    (r"^(summary$|s_|q_address$|q_pickup$|i_|v_)", "Итоговый заказ перед подтверждением"),
    (r"^(done|receipt_|already_done$)", "После подтверждения: заказ передан оператору"),
    (r"^(st_|rated$)", "Уведомления о статусе заказа и оценка"),
    (r"^(cancel_|change_)", "Отмена и изменение заказа"),
    (r"^talk_", "Разговор с менеджером из панели"),
    (r"^(profile_|p_|forgot$|noted$)", "Профиль гостя: «запомни», «что ты помнишь», «забудь меня»"),
    (r"^(voice_|btn_voice)", "Голосовые"),
    (r"^(photo_|btn_not_that$)", "Заказ по фото"),
    (r"^(reviews|btn_2gis$|btn_google$)", "Отзывы: ссылки на 2ГИС и Google Maps"),
    (r"^(attack|bonus$|calories$|operator$|guard_fallback$|again_)", "Особые ответы: скидка, бонусы, калории, оператор, «не понял»"),
    (r"^(details_|missing$|m_|zone_hint$|time_|min60|ask_new_address$|prev_address$|ask_extra$|private_house$|"
     r"delivery_|today$|tomorrow$|city$|suburb$|fee_|cash|card$|preorder$|open_now$|nobody_open|can_order$|"
     r"closing_soon$|btn_yes$|btn_other_address$|btn_private_house$|btn_skip$|ask_method$)",
     "Получение: доставка или самовывоз, адрес, время, часы работы, оплата"),
    (r"^(want_|dish_|choice_|qty_|menu_pick|side_|by_price$|from_price$|and_more$|one_restaurant|later_order$|nothing_found$)",
     "Блюдо, которое назвал гость: варианты, нет в меню, замены"),
]


EXAMPLE_RU = {
    "Маған екі адамға бірдеңе, ащы емес": "Мне на двоих что-нибудь, не острое",
    "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸": "Привет! (дальше по-русски: смесь языков, как в кейсе)",
}


def where(key: str) -> str:
    for pattern, text in WHERE:
        if re.search(pattern, key):
            return text
    return "Пояснения к набору"


def cell(text: str) -> str:
    text = html.escape(text, quote=False).replace("|", "\\|").replace("*", "\\*")
    return text.replace("\n", "<br>").strip() or "—"


def kk_phrases() -> list[str]:
    """Все казахские фразы, которые бот может показать гостю: тест сверяет их с документом."""
    out = list(templates.KK.values())
    out += [label for label, _ in templates.OPTIONS["kk"].values()]
    out += list(templates.ALLERGEN_KK.values())
    out += list(receipt.T["kk"].values())
    out += [card.people_word("kk", 2), menu_cart.cart_text([(_any_dish(), 1)], "kk").split(",")[0]]
    out += [e for e in web.EXAMPLES if re.search("[әғқңөұүһі]", e.lower())]
    return out


def _any_dish():
    from app import menu
    return menu.all_dishes()[0]


def build() -> str:
    kk, ru = templates.KK, templates.RU
    groups: dict[str, list[str]] = {}
    for key in kk:
        groups.setdefault(where(key), []).append(key)
    lines = [
        "# Казахские фразы бота: проверка носителем языка",
        "",
        "Файл собран скриптом `scripts/kk_review.py` прямо из кода, поэтому здесь все фразы, которые бот может показать гостю.",
        "",
        "Как проверять:",
        "- Колонка «Перевод» — это русская фраза бота с тем же смыслом. Русскую версию гости видят чаще, она проверена в диалогах.",
        "- В фигурных скобках `{…}` бот подставляет название ресторана, блюда, сумму или время. Их не переводить и не удалять.",
        "- Ошибку отметьте в колонке «Замечание» или выпишите номер и правильный вариант. Правка делается в `app/templates.py` (ключ в последней колонке), затем `py scripts/kk_review.py`.",
        "- Гость пишет по-казахски (буквы ә, ғ, қ, ң, ө, ұ, ү, һ, і или казахские слова, в том числе без особых букв) — бот отвечает этими фразами.",
        "",
        f"Всего: фраз в ответах — {len(kk)}, кнопок — {len(templates.OPTIONS['kk'])}, названий продуктов — "
        f"{len(templates.ALLERGEN_KK)}, строк на картинке чека — {len(receipt.T['kk'])}, в других местах — {2 + len([e for e in web.EXAMPLES if re.search("[әғқңөұүһі]", e.lower())])}.",
        "",
        "## 1. Ответы бота",
        "",
    ]
    n = 0
    for group, keys in groups.items():
        lines += [f"### {group}", "", "| № | Фраза | Перевод | Замечание | Ключ |", "|---|---|---|---|---|"]
        for key in keys:
            n += 1
            lines.append(f"| {n} | {cell(kk[key])} | {cell(ru[key])} |  | `{key}` |")
        lines.append("")
    lines += ["## 2. Кнопки", "",
              "Надпись видит гость; нажатие отправляет боту текст из колонки «Отправляет». В WhatsApp кнопок больше трёх — список с номерами.", "",
              "| № | Надпись | Отправляет | Перевод надписи | Замечание |", "|---|---|---|---|---|"]
    for key, (label, sends) in templates.OPTIONS["kk"].items():
        n += 1
        lines.append(f"| {n} | {cell(label)} | {cell(sends)} | {cell(templates.OPTIONS['ru'][key][0])} |  |")
    lines += ["", "## 3. Названия продуктов и ограничений", "",
              "Подставляются в фразы об аллергии и ограничениях, например «Ескеремін: жаңғақ.»", "",
              "| № | По-казахски | По-русски | Замечание |", "|---|---|---|---|"]
    for ru_word, kk_word in templates.ALLERGEN_KK.items():
        n += 1
        lines.append(f"| {n} | {cell(kk_word)} | {cell(ru_word)} |  |")
    lines += ["", "## 4. Картинка чека (`receipt/receipt.py`)", "",
              "| № | Строка | Перевод | Замечание |", "|---|---|---|---|"]
    for key, text in receipt.T["kk"].items():
        n += 1
        lines.append(f"| {n} | {cell(text)} | {cell(receipt.T['ru'][key])} |  |")
    examples = [(e, EXAMPLE_RU.get(e, "—"), "Пример запроса кнопкой в веб-чате (`app/channels/web.py`)")
                for e in web.EXAMPLES if re.search("[әғқңөұүһі]", e.lower())]
    lines += ["", "## 5. Другие места", "",
              "| № | Фраза | Перевод | Где появляется | Замечание |", "|---|---|---|---|---|"]
    for kk_text, ru_text, place in [
        (card.people_word("kk", 2), card.people_word("ru", 2), "Чек: на сколько человек набор (число подставляется)"),
        ("Мәзірден тапсырыс", "Заказ из меню", "Текст заказа из корзины сайта-меню (`app/menu_cart.py`)"),
    ] + examples:
        n += 1
        lines.append(f"| {n} | {cell(kk_text)} | {cell(ru_text)} | {place} |  |")
    lines += ["", "Сайт-меню, страница общего стола, панель менеджера и страница оплаты пока только на русском.", ""]
    return "\n".join(lines)


def main() -> int:
    OUT.write_text(build(), encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(templates.KK)} фраз")
    return 0


if __name__ == "__main__":
    sys.exit(main())
