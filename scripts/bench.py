"""Замер скорости и памяти на своём компьютере: страницы, опрос панели, сообщение гостя, картинка чека.

Запуск: .venv/Scripts/python scripts/bench.py        (отчёт печатается и пишется в docs/bench_report.txt)
        .venv/Scripts/python scripts/bench.py --orders 30 --repeat 40

Как устроено:
- Рабочая база временная (папка tmp), ваш data/runtime.db не трогается. ИИ, Meta и Twilio выключены, сеть не нужна.
- 30 заказов оформляет сам бот через движок, как настоящие гости, часть проводится по статусам в панели.
- Каждый адрес запрашивается 40 раз тестовым клиентом FastAPI; в отчёте медиана времени и среднее процессорное
  время (около 4 мс из них занимает сам тестовый клиент). Сервера с 0,1 CPU на ПК нет, поэтому для него время
  честно оцениваем как процессорное × 10.
- Чтобы сравнить с версией до ускорения (ветка night, коммит c55fe43), запустите этот же файл в копии той версии:
    git worktree add ../q-before c55fe43
    cd ../q-before  и  <путь к проекту>/.venv/Scripts/python <путь к проекту>/scripts/bench.py --out bench_before.txt
"""
from __future__ import annotations

import argparse
import gzip
import os
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path.cwd() if (Path.cwd() / "app").is_dir() else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
for key in ("GEMINI_API_KEY", "META_TOKEN", "META_PHONE_NUMBER_ID", "META_APP_SECRET", "TWILIO_AUTH_TOKEN"):
    os.environ[key] = ""
os.environ["PANEL_PASSWORD"] = "bench-only-password"
os.environ.setdefault("PUBLIC_BASE_URL", "https://demo.example")


def memory_mb() -> tuple[float, float]:
    """Сейчас и пик, МБ. Windows: рабочий набор процесса; Linux: RSS."""
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes as wt

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t)] + [(f"x{i}", ctypes.c_size_t) for i in range(6)]
        k32, ps = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
        k32.GetCurrentProcess.restype = wt.HANDLE
        ps.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PMC), wt.DWORD]
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        ps.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return c.WorkingSetSize / 2**20, c.PeakWorkingSetSize / 2**20
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    try:
        now = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
    except OSError:
        now = peak
    return now, peak


def seed(n: int) -> list[int]:
    """n заказов оформляет сам бот; часть принимается, оплачивается, готовится и выполняется."""
    from app import engine, orders, storage
    from app.channels.base import IncomingMessage
    from app.state import DialogState
    flows = ["донер из курицы 2 шт", "нас двое, до 8000, Wok Point", "хочу плов из AFSONA, двое",
             "аллергия на орехи, нас трое, до 12000, NAN Cakes&Bakes", "стол 5, один, до 5000, Sarqyt",
             "нас 4, до 20000, Friday", "детское меню, нас двое, до 9000, Afsona Family",
             "кофе и десерт, один, до 4000, Traveler's Coffee"]
    ids = []
    for i in range(n):
        uid, k = f"bench-{i}", 0

        def say(text):
            nonlocal k
            k += 1
            return engine.handle_reply(IncomingMessage("web", f"{uid}-{k}", uid, text))
        say(flows[i % len(flows)])
        if i % 2:
            say("самовывоз")
            say("как можно скорее, картой, нет")
        else:
            say("доставка")
            say("нет")
            say(f"по городу, ул. Демо {i + 1}, как можно скорее, картой")
            say("пропустить")
        say("да")
        st = DialogState.from_dict(storage.load_state(uid))
        if st.status == "done" and st.order_id:
            ids.append(st.order_id)
    for j, oid in enumerate(ids):
        step = j % 4                       # 0 новый, 1 принят, 2 готовится, 3 выполнен
        if not step:
            continue
        o = storage.get_order(oid)
        row = orders.advance(oid, "accepted", fee=700 if o["method"] == "delivery" and not o["delivery_free"] else None)
        if step == 1:
            continue
        if row.get("payment") == "card" and row.get("pay_token"):
            orders.pay(row["pay_token"])
        orders.advance(oid, "cooking")
        if step == 3:
            orders.advance(oid, "delivering" if o["method"] == "delivery" else "ready")
            orders.advance(oid, "completed")
    return ids


def measure(client, url: str, repeat: int) -> dict:
    walls, cpus = [], []
    r = client.get(url, headers={"Accept-Encoding": "gzip"})
    for _ in range(repeat):
        t0, p0 = time.perf_counter(), time.process_time()
        r = client.get(url, headers={"Accept-Encoding": "gzip"})
        walls.append((time.perf_counter() - t0) * 1000)
        cpus.append((time.process_time() - p0) * 1000)
    sent = int(r.headers.get("content-length") or 0) or len(gzip.compress(r.content, 6)) \
        if r.headers.get("content-encoding") == "gzip" else len(r.content)
    return {"url": url, "code": r.status_code, "raw": len(r.content), "sent": sent,
            "wall": statistics.median(walls), "cpu": statistics.mean(cpus)}


def main() -> int:
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--orders", type=int, default=30)
    ap.add_argument("--repeat", type=int, default=40)
    ap.add_argument("--out", default=str(ROOT / "docs" / "bench_report.txt"))
    args = ap.parse_args()

    m_start = memory_mb()
    from app import engine, hours, receipts, storage
    from app.channels.base import IncomingMessage
    tmp = Path(tempfile.mkdtemp(prefix="bench_"))
    storage.DB = tmp / "runtime.db"
    day = datetime(2026, 12, 28, 13, 0, tzinfo=hours.TZ)
    hours.now = lambda: day
    from fastapi.testclient import TestClient
    from app.main import app
    ids = seed(args.orders)
    m_loaded = memory_mb()

    client = TestClient(app)
    login = client.post("/api/panel/login", json={"password": "bench-only-password", "scope": "ALL"},
                        headers={"X-Panel": "1"})
    rows = [measure(client, u, args.repeat) for u in
            ["/", "/menu", "/chat", "/panel", "/menu/api/data", "/api/panel/orders", "/api/panel/stats"]]

    assets: set[str] = set()
    for u in ["/", "/menu", "/chat", "/panel"]:
        html = client.get(u).text
        assets |= set(re.findall(r'(?:href|src)="(/[^"#?]+\.(?:css|js|svg|png|webp|ico))"', html))
        for css in re.findall(r'href="(/[^"]+\.css)"', html):
            assets |= set(re.findall(r'url\(["\']?(/[^"\')]+\.(?:svg|png|webp))', client.get(css).text))
    asset_rows = [measure(client, a, 3) for a in sorted(assets)]

    # сообщение гостя: фраза из кейса, каждый раз новый гость
    msg = []
    for i in range(args.repeat):
        t0 = time.perf_counter()
        engine.handle_reply(IncomingMessage("web", f"m-{i}", f"bench-msg-{i}",
                                            "Сәлем! Хочу что-нибудь азиатское, нас двое, до 7 000 ₸"))
        msg.append((time.perf_counter() - t0) * 1000)

    # картинка чека: первый раз и повтор той же картинки без кеша готового PNG
    token = storage.receipt_token(ids[0]) if ids else None
    first = again = None
    if token:
        receipts.png.cache_clear()
        t0 = time.perf_counter()
        client.get(f"/receipt/{token}.png")
        first = (time.perf_counter() - t0) * 1000
        receipts.png.cache_clear()
        t0 = time.perf_counter()
        client.get(f"/receipt/{token}.png")
        again = (time.perf_counter() - t0) * 1000
    m_end = memory_mb()

    raw = sum(r["raw"] for r in rows + asset_rows)
    sent = sum(r["sent"] for r in rows + asset_rows)
    lines = [f"Замер {datetime.now():%Y-%m-%d %H:%M}, Python {sys.version.split()[0]}, {sys.platform}",
             f"Заказов в панели: {len(ids)}, вход в панель: {login.status_code}, повторов на адрес: {args.repeat}",
             f"Память, МБ: при запуске {m_start[0]:.0f}; после загрузки и заказов {m_loaded[0]:.0f}; "
             f"в конце {m_end[0]:.0f}, пик {m_end[1]:.0f}",
             "", "адрес | код | байт | передано | мс (медиана) | CPU мс | на 0,1 CPU, мс (CPU × 10)"]
    for r in rows:
        lines.append(f"{r['url']} | {r['code']} | {r['raw']} | {r['sent']} | {r['wall']:.1f} | {r['cpu']:.1f} | "
                     f"{r['cpu'] * 10:.0f}")
    lines += ["", f"Сообщение гостя (фраза из кейса): медиана {statistics.median(msg):.1f} мс, "
                  f"максимум {max(msg):.1f} мс",
              f"Картинка чека: первый раз {first or 0:.0f} мс, повтор {again or 0:.0f} мс",
              f"Все страницы, данные меню и файлы оформления ({len(rows) + len(asset_rows)} шт.): "
              f"без сжатия {raw / 1024:.0f} КБ, передано {sent / 1024:.0f} КБ"]
    text = "\n".join(lines) + "\n"
    Path(args.out).write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
