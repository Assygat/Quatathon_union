"""Чат с ботом в терминале: тот же движок, что в WhatsApp, без лимитов и без интернета.

Запуск:
    .venv\\Scripts\\python simulator.py                 # обычный чат, текущее время Актобе
    .venv\\Scripts\\python simulator.py --now 23:30     # как будто сейчас 23:30
    .venv\\Scripts\\python simulator.py --now 09:30 --date 2026-12-29
    .venv\\Scripts\\python simulator.py --now 17:00 -m "нас двое, до 7000" -m "самовывоз"

Команды в чате:
    /now 19:00   поменять время
    /reset       начать диалог заново
    /state       показать состояние диалога
    /quit        выйти

Диалоги симулятора хранятся в data/simulator.db, а не в рабочей базе сервера.
"""

from __future__ import annotations

import argparse
import os
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import engine, hours, storage  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402

DEFAULT_DB = ROOT / "data" / "simulator.db"


def parse_now(hhmm: str | None, date: str | None) -> datetime | None:
    """Время для бота. None значит «настоящее время Актобе»."""
    if not hhmm and not date:
        return None
    base = hours.now()
    if date:
        y, m, d = map(int, date.split("-"))
        base = base.replace(year=y, month=m, day=d)
    if hhmm:
        h, mi = map(int, hhmm.split(":"))
        base = base.replace(hour=h, minute=mi, second=0, microsecond=0)
    return base


class Session:
    def __init__(self, user: str, now: datetime | None):
        self.user, self.now, self.n, self.replies = user, now, 0, 0

    def send(self, text: str) -> str:
        self.n += 1
        msg = IncomingMessage(channel="simulator", message_id=f"sim-{self.user}-{self.n}-{datetime.now().timestamp()}",
                              user_id=self.user, text=text)
        self.replies += 1
        return engine.handle(msg, at=self.now)

    def reset(self) -> None:
        storage.save_state(self.user, {})

    def clock(self) -> str:
        return (self.now or hours.now()).strftime("%d.%m %H:%M")


def show(session: Session, text: str) -> None:
    print(f"\n[{session.clock()}] Гость: {text}")
    print(f"Бот:\n{session.send(text)}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8")   # кириллица в консоли Windows
        except (AttributeError, ValueError, OSError):
            pass
    ap = argparse.ArgumentParser(description="Чат с ботом MK Family в терминале")
    ap.add_argument("--now", help="время в Актобе, например 23:30")
    ap.add_argument("--date", help="дата, например 2026-12-28")
    ap.add_argument("--user", default="sim-guest", help="кто пишет: у каждого свой диалог")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="база диалогов симулятора")
    ap.add_argument("-m", "--message", action="append", help="сообщение гостя; можно несколько, тогда без чата")
    ap.add_argument("--keep", action="store_true", help="продолжить прошлый диалог, а не начинать заново")
    ap.add_argument("--no-ai", action="store_true", help="без ИИ, только правила (лимит Gemini не тратится)")
    args = ap.parse_args(argv)
    if args.no_ai:
        os.environ["GEMINI_API_KEY"] = ""

    storage.DB = Path(args.db)
    session = Session(args.user, parse_now(args.now, args.date))
    if not args.keep:
        session.reset()

    if args.message:
        for text in args.message:
            show(session, text)
        print(f"\nОтветов бота: {session.replies}")
        return 0

    print(f"Симулятор MK Family. Время: {session.clock()}. Команды: /now ЧЧ:ММ, /reset, /state, /quit")
    while True:
        try:
            text = input(f"\n[{session.clock()}] Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text in ("/quit", "/exit", "/q"):
            break
        if text.startswith("/now"):
            parts = text.split()
            session.now = parse_now(parts[1], None) if len(parts) > 1 else None
            print(f"Время: {session.clock()}")
            continue
        if text == "/reset":
            session.reset()
            print("Диалог начат заново.")
            continue
        if text == "/state":
            print(json.dumps(storage.load_state(session.user), ensure_ascii=False, indent=2))
            continue
        print(f"Бот:\n{session.send(text)}")
    print(f"Ответов бота: {session.replies}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
