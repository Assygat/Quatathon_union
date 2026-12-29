"""Страницы /privacy и /terms: нужны Meta для публикации приложения и честны перед гостем.

Текст описывает то, что бот делает на самом деле. Меняете хранение данных в коде - поправьте и здесь.
CONTACT_EMAIL в .env необязателен: если задан, адрес виден на странице.
"""

from __future__ import annotations

import html
import os

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.channels.web import ICON_LINKS

router = APIRouter()

# Цвета и шрифты берём из /brand/tokens.css (CLAUDE.md 7.10), здесь только раскладка страницы.
STYLE = """
:root{color-scheme:light}
body{background:var(--snow);font-size:17px;line-height:1.6}
header{background:var(--sun);padding:28px 20px 24px}header div,main{max-width:720px;margin:0 auto}
.home{display:inline-flex;align-items:center;gap:10px;font-weight:650;margin-bottom:14px;min-height:44px}
.home img{display:block;height:40px;width:auto}
h1{font-family:var(--serif);font-weight:900;font-size:clamp(26px,6.8vw,44px);line-height:1.1;letter-spacing:-.01em;overflow-wrap:break-word}
header p{margin:8px 0 0;opacity:.85}
main{max-width:760px;padding:24px 20px 56px}p{margin:10px 0}
h2{font-family:var(--serif);font-weight:900;font-size:24px;line-height:1.2;margin:30px 0 8px}
ul{padding-left:22px;margin:8px 0}li{margin:6px 0}
main a{text-decoration:underline;text-underline-offset:3px;font-weight:650}
"""

PRIVACY = """
<p>Это учебный прототип команды хакатона QUATATHON. Он помогает выбрать блюда в ресторанах MK Family.
Заказы не настоящие, оплата только имитируется.</p>
<h2>Какие данные мы получаем</h2><ul>
<li><b>Номер телефона в WhatsApp.</b> В базе хранится только его зашифрованный отпечаток (хеш). Сам номер бот держит
в памяти сервера до 24 часов, чтобы ответить и сообщить о заказе.</li>
<li><b>Сообщения о заказе:</b> блюда, бюджет, число гостей, время, адрес. Пожалуйста, пишите вымышленный адрес.</li>
<li><b>Адрес и данные для курьера</b> (квартира, подъезд, этаж, домофон) хранятся вместе с заказом. В следующий раз бот
спросит в этом же чате «На прошлый адрес?»: адрес видите только вы и менеджер ресторана. В Google Gemini прошлый адрес
не отправляется.</li>
<li><b>Ограничения в еде</b> (аллергия, диета): для текущего заказа. Запоминаем их дольше только с вашего согласия.</li>
<li><b>Имя и блюда в «Общем столе»:</b> участники видят имена и блюда друг друга, но не чужие ограничения.</li>
<li><b>Голосовые сообщения:</b> нужны только чтобы распознать текст, сами записи мы не храним.</li>
<li><b>Фото еды:</b> нужно только чтобы подобрать похожие блюда из меню. Само фото мы не храним и в журнал не пишем.</li>
<li><b>Переписка с менеджером.</b> После того как заказ передан оператору, сообщения в этом чате видит менеджер ресторана и может ответить сам. Эту переписку мы храним только 24 часа, потом она удаляется.</li>
<li><b>Оценка заказа,</b> если вы её оставили.</li></ul>
<h2>Кому передаём</h2><ul>
<li><b>Meta (WhatsApp)</b> доставляет сообщения.</li>
<li><b>Google Gemini</b> помогает понять текст. Перед отправкой программа старается убрать из него адрес, телефон, имя и почту.
Голосовое уходит туда целиком, поэтому не диктуйте личные данные: адрес лучше написать текстом.
Фото тоже уходит в Google Gemini целиком: присылайте только еду, а людей и документы не присылайте.</li>
<li><b>Менеджер ресторана</b> в демонстрации видит заказ, адрес, ограничения и переписку по заказу за последние 24 часа. Из номера телефона он видит только последние 4 цифры, и только пока сервер не перезапускался.</li></ul>
<p>Мы не продаём данные, не показываем рекламу и не делаем рассылок.</p>
<h2 id="delete">Как удалить свои данные</h2>
<p>Напишите боту в том же чате: <b>«забудь меня»</b>. Он удалит диалог, запомненные предпочтения, заказы с адресами, чеки и переписку с менеджером.
Данные каждого чата удаляются отдельно. Чтобы связаться с командой, напишите боту «оператор».</p>
"""

TERMS = """
<p>Это демонстрация для хакатона QUATATHON, а не настоящий сервис заказа еды.</p><ul>
<li>Заказы не готовятся и не доставляются, деньги не списываются.</li>
<li>Цены взяты из меню, которое организаторы дали командам в декабре 2026 года, и могли измениться.</li>
<li>Состав блюд в базе неполный. При аллергии или лечебной диете не полагайтесь на ответ бота: уточняйте в ресторане
и у врача.</li>
<li>Пишите вымышленные адреса и не отправляйте данные карт и документов.</li>
<li>Не используйте бота для рассылок и попыток нарушить его работу.</li></ul>
<p>Как мы обращаемся с данными: <a href="/privacy">политика конфиденциальности</a>.</p>
"""


def _page(title: str, body: str) -> HTMLResponse:
    email = os.environ.get("CONTACT_EMAIL", "").strip()
    contact = f"<h2>Почта для связи</h2><p>{html.escape(email)}</p>" if email else ""
    return HTMLResponse(
        f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#FFC72E">'
        f'<title>{title}</title>{ICON_LINKS}<link rel="stylesheet" href="/brand/tokens.css">'
        f'<style>{STYLE}</style></head><body><header><div><a class="home" href="/"><picture><source media="(max-width: 359px)" srcset="/brand/logo/icon.svg"><img class="logo-img" src="/brand/logo/logo.svg" alt="MK Family" height="40"></picture><span>демо</span></a><h1>{title}</h1>'
        f"<p>Quatathon Food Guide, демо-версия. Обновлено 28 декабря 2026</p></div></header>"
        f"<main>{body}{contact}</main></body></html>",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/privacy", include_in_schema=False)
def privacy() -> HTMLResponse:
    return _page("Политика конфиденциальности", PRIVACY)


@router.get("/terms", include_in_schema=False)
def terms() -> HTMLResponse:
    return _page("Условия использования", TERMS)
