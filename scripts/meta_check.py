"""Проверка подключения WhatsApp (Meta): почему бот молчит.

Запуск:  .venv/Scripts/python scripts/meta_check.py
Ключи берёт из .env и никогда не печатает. Меняет что-то в Meta только после ответа «да».
"""

from __future__ import annotations

import hashlib
import hmac
import sys
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import settings  # noqa: E402

GRAPH = "https://graph.facebook.com"
NEED = {"whatsapp_business_messaging", "whatsapp_business_management"}


def ok(t): print("  [ОК]    ", t)
def bad(t): print("  [ОШИБКА]", t)
def info(t): print("          ", t)


def call(client, method, path, token, **kw):
    """(данные, ошибка). Адрес запроса и ключи в текст ошибки не попадают."""
    s = settings()
    try:
        r = client.request(method, f"{GRAPH}/{s.meta_graph_version}/{path}",
                           headers={"Authorization": f"Bearer {token}"}, **kw)
        data = r.json()
    except httpx.HTTPError as e:
        return {}, f"нет связи с Meta ({type(e).__name__})"
    except ValueError:
        return {}, f"непонятный ответ Meta ({r.status_code})"
    if r.status_code >= 400 or "error" in data:
        e = data.get("error", {})
        text = str(e.get("message", ""))[:200]
        for secret in (s.meta_token, s.meta_app_secret):
            if secret:
                text = text.replace(secret, "***")
        return {}, f"код {e.get('code')}: {text}"
    return data, ""


def main(client: httpx.Client, ask=input) -> int:
    s = settings()
    print("\n1. Файл .env")
    empty = [n for n, v in (("META_TOKEN", s.meta_token), ("META_PHONE_NUMBER_ID", s.meta_phone_number_id),
                            ("META_APP_SECRET", s.meta_app_secret), ("META_VERIFY_TOKEN", s.meta_verify_token)) if not v]
    if empty:
        bad("пустые строки: " + ", ".join(empty))
        return 1
    ok("все четыре строки заполнены")

    print("\n2. Токен")
    app, err = call(client, "GET", "app", s.meta_token, params={"fields": "id,name"})
    if err:
        bad("META_TOKEN не подошёл: " + err)
        info("Нужен новый токен.")
        return 1
    app_id = app["id"]
    ok(f"работает, приложение «{app.get('name')}» (ID {app_id})")
    app_token = f"{app_id}|{s.meta_app_secret}"
    dbg, err = call(client, "GET", "debug_token", app_token, params={"input_token": s.meta_token})
    if err:
        bad("META_APP_SECRET не от этого приложения: " + err)
        return 1
    ok("META_APP_SECRET от этого же приложения")
    dbg = dbg.get("data", {})
    exp = dbg.get("expires_at") or 0
    info("срок токена: " + (datetime.fromtimestamp(exp).strftime("%d.%m.%Y %H:%M") if exp else "без срока"))
    missing = NEED - set(dbg.get("scopes", []))
    if missing:
        bad("у токена нет разрешений: " + ", ".join(sorted(missing)))

    print("\n3. Номер бота")
    phone, err = call(client, "GET", s.meta_phone_number_id, s.meta_token, params={"fields": "display_phone_number,verified_name"})
    if err:
        bad("META_PHONE_NUMBER_ID не подошёл: " + err)
        return 1
    ok(f"писать надо сюда: {phone.get('display_phone_number')} ({phone.get('verified_name')})")

    print("\n4. Адрес webhook")
    subs, err = call(client, "GET", f"{app_id}/subscriptions", app_token)
    wa = next((x for x in subs.get("data", []) if x.get("object") == "whatsapp_business_account"), None)
    url = ""
    if err or not wa:
        bad("в приложении не настроен webhook WhatsApp " + err)
    else:
        url = wa.get("callback_url", "")
        fields = [f.get("name") if isinstance(f, dict) else f for f in wa.get("fields", [])]
        info("адрес: " + url)
        (ok if "messages" in fields else bad)("подписка на messages " + ("есть" if "messages" in fields else "НЕ включена"))
        if not wa.get("active", True):
            bad("webhook выключен")
        if s.public_base_url and not url.startswith(s.public_base_url + "/"):
            bad("PUBLIC_BASE_URL в .env другой: " + s.public_base_url)
        body = b'{"object":"whatsapp_business_account","entry":[]}'
        sign = "sha256=" + hmac.new(s.meta_app_secret.encode(), body, hashlib.sha256).hexdigest()
        try:
            code = client.post(url, content=body, headers={"X-Hub-Signature-256": sign, "Content-Type": "application/json"}).status_code
        except httpx.HTTPError as e:
            code = type(e).__name__
        if code == 200:
            ok("бот отвечает по этому адресу")
        else:
            bad(f"бот по этому адресу не отвечает как надо ({code})")
            info("403: перезапустите бота, у него старый .env. 502: бот не запущен. 530: туннель закрыт или адрес сменился.")

    print("\n5. Связь номера с приложением")
    ids = []
    for g in dbg.get("granular_scopes", []):
        if g.get("scope") in NEED:
            ids += [i for i in g.get("target_ids", []) if i not in ids]
    # запасные пути узнать аккаунт: чего у Meta нет или на что нет прав, просто пропускаем
    data, _ = call(client, "GET", s.meta_phone_number_id, s.meta_token, params={"fields": "whatsapp_business_account"})
    found = (data.get("whatsapp_business_account") or {}).get("id")
    if found:
        ids.append(found)
    data, _ = call(client, "GET", "me/assigned_whatsapp_business_accounts", s.meta_token)
    ids += [x["id"] for x in data.get("data", []) if x.get("id")]

    def owner(i):
        """Принадлежит ли номер аккаунту i: (да/нет, пояснение)."""
        phones, e = call(client, "GET", f"{i}/phone_numbers", s.meta_token, params={"fields": "id,display_phone_number"})
        if e:
            return False, e
        have = phones.get("data", [])
        if any(p.get("id") == s.meta_phone_number_id for p in have):
            return True, ""
        return False, "в этом аккаунте другие номера: " + (", ".join(str(p.get("display_phone_number")) for p in have) or "ни одного")

    waba = next((i for i in dict.fromkeys(ids) if owner(i)[0]), None)
    if waba:
        ok(f"аккаунт WhatsApp нашёл сам: {waba}")
    for _ in range(3):
        if waba:
            break
        typed = "".join(c for c in ask("  Вставьте «Идентификатор аккаунта WhatsApp Business» и нажмите Enter: ") if c.isdigit())
        if not typed:
            continue
        if typed == s.meta_phone_number_id:
            bad("это идентификатор НОМЕРА. Нужен соседний: «Идентификатор аккаунта WhatsApp Business»")
            continue
        if typed == app_id:
            bad("это идентификатор приложения, нужен идентификатор аккаунта WhatsApp Business")
            continue
        good, why = owner(typed)
        if good:
            waba = typed
        else:
            bad("не подошёл: " + why)
    if not waba:
        info("Пришлите эти строки целиком: по ним видно причину.")
        return 1

    def linked():
        data, e = call(client, "GET", f"{waba}/subscribed_apps", s.meta_token)
        mine = [a for a in data.get("data", []) if a.get("whatsapp_business_api_data", {}).get("id") == app_id]
        return mine, e

    mine, err = linked()
    if err:
        bad("не удалось проверить связь: " + err)
        return 1
    if not mine:
        bad("ПРИЧИНА НАЙДЕНА: номер не связан с вашим приложением, поэтому Meta не присылает сообщения боту")
        if ask("  Связать сейчас? Напишите да и нажмите Enter: ").strip().lower() not in ("да", "д", "yes", "y"):
            return 1
        _, err = call(client, "POST", f"{waba}/subscribed_apps", s.meta_token)
        mine, err2 = linked() if not err else ([], "")
        if not mine:
            bad("связать не получилось: " + (err or err2 or "Meta не подтвердила"))
            return 1
        ok("связал. Напишите боту новое сообщение")
    else:
        ok("номер связан с приложением")
    other = mine[0].get("override_callback_uri")
    if other and other != url:
        bad("для номера задан другой адрес webhook: " + other)
    print("\nГотово. Опубликовано ли приложение, эта проверка не видит: посмотрите в кабинете Meta.\n")
    return 0


if __name__ == "__main__":
    with httpx.Client(timeout=20) as c:
        sys.exit(main(c))
