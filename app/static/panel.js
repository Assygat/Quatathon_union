// Панель менеджера: вход, заказы по этапам, смена статуса, аналитика.
// Данные только с сервера (/api/panel/*). Карточка перерисовывается, только если заказ изменился:
// так опрос раз в 5 секунд не стирает введённую цену доставки или причину отказа.
"use strict";

const $ = (id) => document.getElementById(id);
const TZ = "Asia/Aqtobe";
const POLL_MS = 5000;
const COLS = [
  { key: "new", title: "Новые", empty: "Новых заказов нет. Новый появится сам, со звуком.",
    match: (o) => o.status === "new" && !o.preorder, sort: (a, b) => a.id - b.id },
  { key: "pre", title: "Предзаказы", empty: "Предзаказов нет.",
    match: (o) => o.preorder && ["new", "accepted", "paid"].includes(o.status), sort: byTime },
  { key: "cook", title: "Готовятся", empty: "Сейчас ничего не готовится.",
    match: (o) => (!o.preorder && ["accepted", "paid"].includes(o.status)) || o.status === "cooking", sort: byTime },
  { key: "way", title: "В пути и к выдаче", empty: "Ничего не ждёт курьера или гостя.",
    match: (o) => ["delivering", "ready"].includes(o.status), sort: byTime },
  { key: "done", title: "Готово", empty: "Выполненных заказов пока нет.",
    match: (o) => ["completed", "rejected"].includes(o.status), sort: (a, b) => b.id - a.id, limit: 30 },
];
const QUICK_REASONS = ["Блюдо закончилось", "Не успеваем к этому времени", "Адрес вне зоны доставки", "Ресторан закрыт"];

const ui = {
  restaurants: [], rest: localStorage.getItem("panel.rest") || "", col: "new", known: null,
  cards: new Map(), fresh: new Map(), sound: localStorage.getItem("panel.sound") !== "off", timer: null, audio: null,
};

function byTime(a, b) { return (a.ready_at || "").localeCompare(b.ready_at || "") || a.id - b.id; }

function money(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") + "\u00a0₸";
}

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
    node.append(typeof kid === "string" ? document.createTextNode(kid) : kid);
  return node;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", "X-Panel": "1", ...(options.headers || {}) },
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* пустой ответ */ }
  return { status: res.status, data };
}

// --- время -------------------------------------------------------------------------------

const timeFmt = new Intl.DateTimeFormat("ru-RU", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("ru-RU", { timeZone: TZ, day: "numeric", month: "short" });
const keyFmt = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });

function when(iso) {
  if (!iso) return "как можно скорее";
  const d = new Date(iso);
  const today = keyFmt.format(new Date()) === keyFmt.format(d);
  return today ? "к " + timeFmt.format(d) : dayFmt.format(d).replace(".", "") + ", " + timeFmt.format(d);
}

function minutesSince(iso) { return Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000)); }

function waitText(iso) {
  const m = minutesSince(iso);
  return m < 1 ? "только что" : m < 60 ? `ждёт ${m} мин` : `ждёт ${Math.floor(m / 60)} ч ${m % 60} мин`;
}

// --- звук и объявления -------------------------------------------------------------------

function unlockAudio() {
  if (!ui.audio && window.AudioContext) ui.audio = new AudioContext();
  if (ui.audio && ui.audio.state === "suspended") ui.audio.resume();
}

function beep() {
  if (!ui.sound || !ui.audio) return;
  const t0 = ui.audio.currentTime;
  [880, 1320].forEach((freq, i) => {
    const osc = ui.audio.createOscillator();
    const gain = ui.audio.createGain();
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t0 + i * 0.18);
    gain.gain.exponentialRampToValueAtTime(0.18, t0 + i * 0.18 + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + i * 0.18 + 0.16);
    osc.connect(gain).connect(ui.audio.destination);
    osc.start(t0 + i * 0.18);
    osc.stop(t0 + i * 0.18 + 0.18);
  });
}

function announce(text) { $("live").textContent = text; }

let toastTimer = null;
function toast(text, error = false) {
  const t = $("toast");
  t.textContent = text;
  t.classList.toggle("error", error);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, error ? 6000 : 3500);
}

// --- вход --------------------------------------------------------------------------------

function showLogin(message = "") {
  stopPolling();
  $("tools").hidden = true;
  $("orders-view").hidden = true;
  $("stats-view").hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message;
  $("password").value = "";
  $("password").focus();
}

async function onLogin(event) {
  event.preventDefault();
  unlockAudio();
  const input = $("password");
  if (!input.value) {
    input.setAttribute("aria-invalid", "true");
    $("login-error").textContent = "Введите пароль.";
    input.focus();
    return;
  }
  $("login-btn").disabled = true;
  const { status, data } = await api("/api/panel/login", { method: "POST", body: JSON.stringify({ password: input.value }) });
  $("login-btn").disabled = false;
  if (status === 200) {
    input.removeAttribute("aria-invalid");
    $("login").hidden = true;
    await start();
    return;
  }
  input.setAttribute("aria-invalid", "true");
  $("login-error").textContent = data.error || "Не получилось войти. Попробуйте ещё раз.";
  input.select();
}

async function logout() {
  await api("/api/panel/logout", { method: "POST" });
  ui.known = null;
  ui.cards.clear();
  showLogin("Вы вышли из панели.");
}

// --- разделы -----------------------------------------------------------------------------

function view() { return location.hash === "#stats" ? "stats" : "orders"; }

function route() {
  const v = view();
  $("orders-view").hidden = v !== "orders";
  $("stats-view").hidden = v !== "stats";
  $("tab-orders").toggleAttribute("aria-current", v === "orders");
  $("tab-stats").toggleAttribute("aria-current", v === "stats");
  if (v === "orders") $("tab-orders").setAttribute("aria-current", "page");
  else $("tab-stats").setAttribute("aria-current", "page");
  if (v === "stats") loadStats();
  else loadOrders();
}

async function start() {
  const { status, data } = await api("/api/panel/me");
  if (status === 404) {
    $("login").hidden = false;
    $("login-form").replaceChildren(el("h2", { text: "Панель выключена" }),
      el("p", { class: "muted", text: "Администратор не задал пароль панели (PANEL_PASSWORD)." }));
    return;
  }
  if (status !== 200) { showLogin(); return; }
  ui.restaurants = data.restaurants;
  if (ui.rest && !ui.restaurants.includes(ui.rest)) ui.rest = "";
  const select = $("rest");
  select.replaceChildren(el("option", { value: "", text: "Все рестораны" }),
    ...ui.restaurants.map((r) => el("option", { value: r, text: r })));
  select.value = ui.rest;
  $("tools").hidden = false;
  $("login").hidden = true;
  buildBoard();
  route();
  startPolling();
}

function startPolling() {
  stopPolling();
  ui.timer = setInterval(() => {
    if (document.hidden) return;
    if (view() === "orders") loadOrders(); else loadStats();
  }, POLL_MS);
}

function stopPolling() { if (ui.timer) clearInterval(ui.timer); ui.timer = null; }

// --- доска заказов -----------------------------------------------------------------------

function buildBoard() {
  const tabs = $("col-tabs");
  const board = $("board");
  tabs.replaceChildren();
  board.replaceChildren();
  COLS.forEach((c, i) => {
    tabs.append(el("button", {
      type: "button", role: "tab", id: `tab-${c.key}`, "aria-controls": `col-${c.key}`, class: "col-tab",
      "aria-selected": String(c.key === ui.col), tabindex: c.key === ui.col ? "0" : "-1",
      onclick: () => selectCol(c.key), onkeydown: (e) => tabKeys(e, i),
    }, c.title, el("span", { class: "n", id: `tabn-${c.key}` })));
    board.append(el("section", {
      class: `col ${c.key}${c.key === ui.col ? " active" : ""}`, id: `col-${c.key}`, role: "tabpanel",
      "aria-labelledby": `head-${c.key}`,
    }, el("div", { class: "col-head" }, el("h2", { id: `head-${c.key}`, text: c.title }),
      el("span", { class: "col-count", id: `count-${c.key}`, "aria-label": "Заказов" })),
    el("div", { class: "list", id: `list-${c.key}` })));
  });
}

function tabKeys(e, i) {
  if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
  const next = COLS[(i + (e.key === "ArrowRight" ? 1 : COLS.length - 1)) % COLS.length];
  selectCol(next.key);
  $(`tab-${next.key}`).focus();
}

function selectCol(key) {
  ui.col = key;
  COLS.forEach((c) => {
    const tab = $(`tab-${c.key}`);
    tab.setAttribute("aria-selected", String(c.key === key));
    tab.tabIndex = c.key === key ? 0 : -1;
    $(`col-${c.key}`).classList.toggle("active", c.key === key);
  });
}

let loading = false;
async function loadOrders() {
  if (loading) return;
  loading = true;
  try {
    const q = ui.rest ? "?restaurant=" + encodeURIComponent(ui.rest) : "";
    const { status, data } = await api("/api/panel/orders" + q);
    if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
    if (status !== 200) return;
    renderOrders(data.orders);
  } catch (_) {
    toast("Нет связи с сервером. Пробую снова…", true);
  } finally {
    loading = false;
  }
}

function renderOrders(list) {
  const newOnes = list.filter((o) => o.status === "new");
  if (ui.known) {
    const appeared = newOnes.filter((o) => !ui.known.has(o.id));
    if (appeared.length) {
      appeared.forEach((o) => ui.fresh.set(o.id, Date.now()));
      beep();
      announce(appeared.length === 1 ? `Новый заказ №${appeared[0].number}` : `Новых заказов: ${appeared.length}`);
    }
  }
  ui.known = new Set(list.map((o) => o.id));
  for (const [id, t] of ui.fresh) if (Date.now() - t > 60000) ui.fresh.delete(id);

  document.title = (newOnes.length ? `(${newOnes.length}) ` : "") + "Панель заказов · ДЕМО";
  const badge = $("new-count");
  badge.hidden = !newOnes.length;
  badge.textContent = newOnes.length ? String(newOnes.length) : "";

  const seen = new Set();
  for (const c of COLS) {
    let items = list.filter(c.match).sort(c.sort);
    const total = items.length;
    if (c.limit) items = items.slice(0, c.limit);
    const nodes = items.map((o) => { seen.add(o.id); return cardNode(o); });
    const box = $(`list-${c.key}`);
    if (!nodes.length) nodes.push(el("p", { class: "empty", text: c.empty }));
    const same = box.children.length === nodes.length && nodes.every((n, i) => box.children[i] === n);
    if (!same) box.replaceChildren(...nodes);
    $(`count-${c.key}`).textContent = String(total);
    $(`count-${c.key}`).dataset.n = String(total);
    $(`tabn-${c.key}`).textContent = String(total);
  }
  for (const id of [...ui.cards.keys()]) if (!seen.has(id)) ui.cards.delete(id);
  tick();
}

function cardNode(o) {
  const sig = JSON.stringify(o) + (ui.fresh.has(o.id) ? "*" : "") + (ui.rest ? "" : "all");
  const cached = ui.cards.get(o.id);
  if (cached && (cached.sig === sig || cached.busy)) return cached.node;
  const node = buildCard(o);
  ui.cards.set(o.id, { sig, node, busy: false });
  return node;
}

function buildCard(o) {
  const chips = [el("li", { class: "chip", text: o.method }), el("li", { class: "chip", text: o.payment })];
  if (o.status === "new") chips.push(el("li", { class: "chip wait", "data-created": o.created_at, text: waitText(o.created_at) }));
  else chips.push(el("li", { class: `chip ${o.paid && o.status === "paid" ? "paid" : "status"}`,
    text: o.waiting_payment ? "Ждёт оплату" : o.label }));
  if (o.preorder) chips.push(el("li", { class: "chip", text: "Предзаказ" }));
  if (!ui.rest) chips.push(el("li", { class: "chip", text: o.restaurant }));

  const soft = [];
  if (o.avoid.length) soft.push("Без: " + o.avoid.join(", "));
  if (o.no_spicy) soft.push("Без острого");
  if (o.vegetarian) soft.push("Вегетарианское");

  const lines = o.groups.length
    ? o.groups.map((g) => el("div", { class: "group" },
        el("div", { class: "group-head" }, el("span", { text: g.name }), el("span", { class: "price", text: money(g.sum) })),
        g.note ? el("div", { class: "group-note", text: g.note }) : null,
        el("ul", { class: "lines" }, g.items.map(lineNode))))
    : [el("ul", { class: "lines" }, o.items.map(lineNode))];

  const info = el("dl", { class: "info" });
  const addInfo = (k, v) => { if (v) info.append(el("dt", { text: k }), el("dd", { text: v })); };
  addInfo("Адрес", o.address ? o.address + (o.zone ? `, ${o.zone}` : "") : null);
  addInfo("Филиал", o.branch);
  if (o.people) addInfo("Гостей", String(o.people));

  const node = el("article", {
    class: "order" + (ui.fresh.has(o.id) ? " fresh" : ""), id: `order-${o.id}`, tabindex: "-1",
    "aria-label": `Заказ ${o.number}, ${o.label}`,
  },
    el("div", { class: "o-head" },
      el("span", { class: "o-num", text: "№" + o.number }),
      el("span", { class: "o-sum", text: money(o.to_pay) }),
      el("span", { class: "o-when", text: when(o.ready_at) }),
      el("span", { class: "o-fee", text: o.fee ? `в т.ч. доставка ${money(o.fee)}` : o.needs_fee ? "+ доставка" : "" })),
    el("ul", { class: "chips" }, chips),
    o.allergens.length ? el("p", { class: "alert allergy", text: "Аллергия: " + o.allergens.join(", ") }) : null,
    o.diet ? el("p", { class: "alert diet", text: o.diet + (o.diet_ask.length ? " · уточнить на кухне: " + o.diet_ask.join(", ") : "") }) : null,
    soft.length ? el("p", { class: "alert soft", text: soft.join(" · ") }) : null,
    lines,
    info.children.length ? info : null,
    o.ask_kitchen.length ? el("p", { class: "ask", text: "Уточнить на кухне состав: " + o.ask_kitchen.map((n) => `«${n}»`).join(", ") }) : null,
    o.reason ? el("p", { class: "reason", text: "Отклонён: " + o.reason }) : null,
    o.status === "completed" ? el("p", { class: "rating" },
      o.rating ? [el("strong", { text: `Оценка ${o.rating} из 5` }), o.comment ? ` · «${o.comment}»` : ""] : "Оценки пока нет") : null,
    actionsNode(o));
  return node;
}

function lineNode(i) {
  return el("li", {}, el("span", {}, i.name + " ", el("span", { class: "qty", text: "×" + i.qty })),
    el("span", { class: "price", text: money(i.sum) }));
}

function actionsNode(o) {
  const box = el("div", { class: "actions" });
  if (o.waiting_payment) box.append(el("p", { class: "note-wait", text: "Ждём оплату гостя (имитация). Ссылку бот уже отправил." }));
  const main = o.next.find((n) => n.to !== "rejected");
  const canReject = o.next.some((n) => n.to === "rejected");
  let fee = null;
  if (o.needs_fee && main) {
    const id = `fee-${o.id}`;
    fee = el("input", { id, type: "number", inputmode: "numeric", min: "1", max: "20000", step: "10", placeholder: "например, 800",
      "aria-describedby": `${id}-hint` });
    box.append(el("div", { class: "fee" },
      el("label", { for: id, text: "Цена доставки, ₸" }),
      el("div", { class: "fee-row" }, fee),
      el("p", { class: "fee-hint", id: `${id}-hint`, text: "Сумма ниже порога бесплатной доставки. Гость увидит цену отдельной строкой." })));
  }
  if (main) {
    box.append(el("button", { type: "button", class: "primary", text: main.label,
      onclick: (e) => act(o, main.to, { fee, button: e.currentTarget }) }));
  }
  if (canReject) {
    const toggle = el("button", { type: "button", class: "quiet", text: "Отклонить", "aria-expanded": "false" });
    const reasonId = `reason-${o.id}`;
    const reason = el("input", { id: reasonId, type: "text", maxlength: "200", autocomplete: "off" });
    const confirm = el("div", { class: "reject-box", hidden: true },
      el("label", { for: reasonId, text: "Причина отказа (её увидит гость)" }), reason,
      el("div", { class: "quick" }, QUICK_REASONS.map((r) => el("button", { type: "button", text: r,
        onclick: () => { reason.value = r; reason.focus(); } }))),
      el("div", { class: "reject-actions" },
        el("button", { type: "button", class: "danger-btn", text: "Да, отклонить",
          onclick: (e) => act(o, "rejected", { reason, button: e.currentTarget }) }),
        el("button", { type: "button", class: "quiet", text: "Отмена", onclick: () => closeReject() })));
    const closeReject = () => {
      confirm.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      setBusy(o.id, false);
      toggle.focus();
    };
    toggle.addEventListener("click", () => {
      const open = confirm.hidden;
      confirm.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      setBusy(o.id, open);
      if (open) reason.focus();
    });
    confirm.addEventListener("keydown", (e) => { if (e.key === "Escape") closeReject(); });
    box.append(toggle, confirm);
  }
  if (fee) {
    fee.addEventListener("input", () => { fee.removeAttribute("aria-invalid"); setBusy(o.id, !!fee.value); });
  }
  return box.children.length ? box : null;
}

function setBusy(id, busy) { const c = ui.cards.get(id); if (c) c.busy = busy; }

async function act(o, to, { fee = null, reason = null, button = null } = {}) {
  const body = { to, restaurant: ui.rest || null };
  if (fee) {
    const value = parseInt(fee.value, 10);
    if (!value || value < 1 || value > 20000) {
      fee.setAttribute("aria-invalid", "true");
      fee.focus();
      toast("Укажите цену доставки: от 1 до 20 000 ₸.", true);
      return;
    }
    body.fee = value;
  }
  if (reason) {
    if (!reason.value.trim()) { reason.setAttribute("aria-invalid", "true"); reason.focus(); toast("Напишите причину отказа.", true); return; }
    body.reason = reason.value.trim();
  }
  if (button) button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}`, { method: "POST", body: JSON.stringify(body) });
  if (button) button.disabled = false;
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200) { toast(data.error || "Не получилось. Обновите страницу.", true); setBusy(o.id, false); await loadOrders(); return; }
  setBusy(o.id, false);
  ui.cards.delete(o.id);
  toast(`Заказ №${o.number}: ${data.order.label.toLowerCase()}. Гость получил уведомление.`);
  await loadOrders();
}

function tick() {
  document.querySelectorAll(".chip.wait[data-created]").forEach((chip) => {
    chip.textContent = waitText(chip.dataset.created);
    chip.classList.toggle("late", minutesSince(chip.dataset.created) >= 5);
  });
}

// --- аналитика ---------------------------------------------------------------------------

async function loadStats() {
  const q = ui.rest ? "?restaurant=" + encodeURIComponent(ui.rest) : "";
  const { status, data } = await api("/api/panel/stats" + q);
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200) return;
  renderStats(data);
}

function kpi(label, value, sub) {
  return el("div", { class: "kpi" }, el("div", { class: "k-label", text: label }),
    el("div", { class: "k-value", text: value }), sub ? el("div", { class: "k-sub", text: sub }) : null);
}

function statTable(title, note, head, rows, empty) {
  return el("section", { class: "stat" }, el("h3", { text: title }), note ? el("p", { class: "sub", text: note }) : null,
    rows.length
      ? el("table", {}, el("thead", {}, el("tr", {}, head.map((h, i) => el("th", { scope: "col", class: i ? "n" : null, text: h })))),
          el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: i ? "n" : null }, c))))))
      : el("p", { class: "empty", text: empty }));
}

function renderStats(s) {
  $("stats-scope").textContent = (ui.rest ? `Ресторан: ${ui.rest}` : "Все рестораны") + " · только настоящие заказы из бота";
  const none = "—";
  $("kpis").replaceChildren(
    kpi("Заказов", String(s.orders), s.rejected ? `отклонено: ${s.rejected}` : "без отклонённых"),
    kpi("Средний чек", s.average === null ? none : money(s.average), "блюда, без доставки"),
    kpi("Сумма заказов", s.orders ? money(s.revenue) : none, "по ценам меню"),
    kpi("Допродажи", s.upsell.share === null ? none : s.upsell.share + "%",
      s.upsell.shown ? `взяли ${s.upsell.taken} из ${s.upsell.shown}` : "ещё не предлагали"),
    kpi("Оценка", s.rating.average === null ? none : String(s.rating.average).replace(".", ","),
      s.rating.count ? `оценок: ${s.rating.count}` : "оценок пока нет"));
  const empty = "Пока пусто: данные появятся после первых заказов.";
  $("stat-grid").replaceChildren(
    statTable("Популярные блюда", null, ["Блюдо", "Порций"],
      s.popular.map((p) => [el("span", {}, p.name, el("br"), el("span", { class: "sub", text: p.restaurant })), String(p.qty)]), empty),
    statTable("Искали и не нашли", "По всем ресторанам: чего гости просили, а в меню нет", ["Запрос", "Раз"],
      s.not_found.map((q) => [q.query, String(q.count)]), "Пока все запросы нашлись в меню."),
    statTable("Последние оценки", null, ["Заказ", "Оценка"],
      s.rating.latest.map((r) => [el("span", {}, `№${r.number}`, r.comment ? el("br") : null,
        r.comment ? el("span", { class: "sub", text: `«${r.comment}»` }) : null), `${r.rating} из 5`]),
      "Оценок пока нет. Бот попросит оценку после выполненного заказа."),
    statTable("Позвали оператора", "По всем ресторанам", ["Причина", "Когда"],
      s.handoffs.map((h) => [h.reason, when(h.at).replace("к ", "")]), "Никто не просил оператора."));
}

// --- запуск ------------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", onLogin);
  $("logout").addEventListener("click", logout);
  $("rest").addEventListener("change", (e) => {
    ui.rest = e.target.value;
    localStorage.setItem("panel.rest", ui.rest);
    ui.cards.clear();
    ui.known = null;
    route();
  });
  const sound = $("sound");
  const paintSound = () => { sound.setAttribute("aria-pressed", String(ui.sound)); sound.textContent = ui.sound ? "Звук вкл." : "Звук выкл."; };
  paintSound();
  sound.addEventListener("click", () => {
    ui.sound = !ui.sound;
    localStorage.setItem("panel.sound", ui.sound ? "on" : "off");
    paintSound();
    unlockAudio();
    if (ui.sound) beep();
  });
  document.addEventListener("pointerdown", unlockAudio, { once: true });
  window.addEventListener("hashchange", route);
  setInterval(tick, 30000);
  start();
});
