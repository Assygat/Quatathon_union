// Панель менеджера по макету design/panel.html: этапы цифрами → очередь слева → заказ по центру →
// разговор с гостем справа. Все данные с сервера (/api/panel/*), текст выводится только через
// textContent: имя блюда, адрес или сообщение гостя не могут стать HTML.
// Опрос раз в 5 секунд. Лист заказа перерисовывается, только если заказ изменился и менеджер
// ничего не вводит: цена доставки и причина отказа не стираются.
"use strict";

const $ = (id) => document.getElementById(id);
const TZ = "Asia/Aqtobe";
const POLL_MS = 5000;
const STAGES = ["Новые", "Ждут оплату", "Готовятся", "В пути", "Завершены"];
const EMPTY = [
  "Новых заказов нет. Новый появится сам, со звуком.",
  "Никто не ждёт оплату.",
  "Сейчас ничего не готовится.",
  "Ничего не ждёт курьера или гостя.",
  "Завершённых заказов пока нет.",
];
const GO = { accepted: "Принять заказ", cooking: "Начать готовить", delivering: "Передать курьеру",
  ready: "Готов к выдаче", completed: "Заказ выдан" };
const QUICK_REASONS = ["Блюдо закончилось", "Не успеваем к этому времени", "Адрес вне зоны доставки", "Ресторан закрыт"];

const ui = {
  restaurants: [], rest: localStorage.getItem("panel.rest") || "", scope: null, stage: 0, sel: null, list: [],
  known: null, fresh: new Map(), sound: localStorage.getItem("panel.sound") !== "off",
  timer: null, audio: null, sheetSig: "", queueSig: "", hold: false,
  open: parseInt(new URLSearchParams(location.search).get("order") || "", 10) || null,   // /panel?order=12
};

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
    credentials: "same-origin", ...options,
    headers: { "Content-Type": "application/json", "X-Panel": "1", ...(options.headers || {}) },
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* пустой ответ */ }
  return { status: res.status, data };
}

function restQuery(sep = "?") { return ui.rest ? sep + "restaurant=" + encodeURIComponent(ui.rest) : ""; }

// --- время -------------------------------------------------------------------------------

const timeFmt = new Intl.DateTimeFormat("ru-RU", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("ru-RU", { timeZone: TZ, day: "numeric", month: "short" });
const keyFmt = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });

function hhmm(iso) { return iso ? timeFmt.format(new Date(iso)) : "—"; }
function isToday(iso) { return !iso || keyFmt.format(new Date()) === keyFmt.format(new Date(iso)); }
function day(iso) { return dayFmt.format(new Date(iso)).replace(".", ""); }
function minutesSince(iso) { return Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000)); }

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
  const box = $("toast");
  box.textContent = text;
  box.classList.toggle("error", error);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, error ? 6000 : 3500);
}

// --- вход --------------------------------------------------------------------------------

async function loadScopes() {
  // «Вся сеть» и рестораны, у которых администратор задал пароль. Сами пароли сервер не отдаёт.
  const { status, data } = await api("/api/panel/scopes");
  if (status !== 200) return;
  const keep = localStorage.getItem("panel.scope") || "ALL";
  $("scope").replaceChildren(...data.scopes.map((s) => el("option", { value: s.key, text: s.name })));
  if (data.scopes.some((s) => s.key === keep)) $("scope").value = keep;
}

function showLogin(message = "") {
  stopPolling();
  loadScopes();
  $("place").hidden = true;
  $("tools").hidden = true;
  $("nav").hidden = true;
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
  const scope = $("scope").value || "ALL";
  localStorage.setItem("panel.scope", scope);
  const { status, data } = await api("/api/panel/login", { method: "POST", body: JSON.stringify({ password: input.value, scope }) });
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
  ui.sel = null;
  showLogin("Вы вышли из панели.");
}

// --- разделы -----------------------------------------------------------------------------

function view() { return location.hash === "#stats" ? "stats" : "orders"; }

function route() {
  const v = view();
  $("orders-view").hidden = v !== "orders";
  $("stats-view").hidden = v !== "stats";
  for (const [id, on] of [["tab-orders", v === "orders"], ["tab-stats", v === "stats"]]) {
    $(id).classList.toggle("on", on);
    if (on) $(id).setAttribute("aria-current", "page"); else $(id).removeAttribute("aria-current");
  }
  if (v === "stats") loadStats(); else loadOrders();
}

async function start() {
  const { status, data } = await api("/api/panel/me");
  if (status === 404) {
    $("login").hidden = false;
    $("login-form").replaceChildren(el("p", { class: "hint", text: "Панель выключена: администратор не задал пароль (PANEL_PASSWORD или PANEL_PASSWORD_<РЕСТОРАН>)." }));
    return;
  }
  if (status !== 200) { showLogin(); return; }
  ui.restaurants = data.restaurants;
  ui.scope = data.scope;
  // вход одного ресторана: выбора нет, в шапке его название; сервер всё равно отдаёт только его заказы
  $("rest").hidden = Boolean(ui.scope);
  $("place").hidden = !ui.scope;
  $("place").textContent = ui.scope || "";
  if (ui.scope) ui.rest = ui.scope;
  else if (ui.rest && !ui.restaurants.includes(ui.rest)) ui.rest = "";
  $("rest").replaceChildren(el("option", { value: "", text: "Все рестораны" }),
    ...ui.restaurants.map((r) => el("option", { value: r, text: r })));
  $("rest").value = ui.rest;
  $("tools").hidden = false;
  $("nav").hidden = false;
  $("login").hidden = true;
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

// --- заказы ------------------------------------------------------------------------------

function stageOf(o) {
  if (o.status === "new") return 0;
  if (o.status === "accepted" && o.waiting_payment) return 1;
  if (["accepted", "paid", "cooking"].includes(o.status)) return 2;
  if (["delivering", "ready"].includes(o.status)) return 3;
  return 4;
}

function inStage(i) {
  const list = ui.list.filter((o) => stageOf(o) === i);
  if (i === 4) return list.sort((a, b) => b.id - a.id).slice(0, 30);
  if (i === 0) return list.sort((a, b) => a.id - b.id);
  return list.sort((a, b) => (a.ready_at || "").localeCompare(b.ready_at || "") || a.id - b.id);
}

let loading = false;
async function loadOrders() {
  if (loading) return;
  loading = true;
  try {
    const { status, data } = await api("/api/panel/orders" + restQuery());
    if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
    if (status !== 200) return;
    takeOrders(data.orders);
  } catch (_) {
    toast("Нет связи с сервером. Пробую снова…", true);
  } finally {
    loading = false;
  }
}

function takeOrders(list) {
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
  ui.list = list;
  const wanted = ui.open && list.find((o) => o.id === ui.open);
  if (wanted) { ui.stage = stageOf(wanted); ui.sel = wanted.id; ui.open = null; }
  document.title = (newOnes.length ? `(${newOnes.length}) ` : "") + "Панель заказов · ДЕМО";
  $("new-count").hidden = !newOnes.length;
  $("new-count").textContent = newOnes.length ? String(newOnes.length) : "";
  draw();
}

function selected() { return ui.list.find((o) => o.id === ui.sel) || null; }

function draw() {
  const stageList = inStage(ui.stage);
  // менеджер вводит цену или причину: выбранный заказ не меняем, даже если он ушёл на другой этап
  if (!ui.hold && !stageList.some((o) => o.id === ui.sel)) ui.sel = stageList.length ? stageList[0].id : null;
  drawStages();
  drawQueue(stageList);
  drawSheet();
}

function drawStages() {
  const box = $("stages");
  box.replaceChildren(...STAGES.map((title, i) => el("button", {
    type: "button", role: "tab", class: i === ui.stage ? "on" : null, "aria-selected": String(i === ui.stage),
    onclick: () => { ui.stage = i; ui.sel = null; ui.hold = false; draw(); },
  }, el("b", { text: String(ui.list.filter((o) => stageOf(o) === i).length) }), title)));
}

function rowNote(o) {
  if (o.cancel_requested) return { text: "просит отменить", wait: true };
  if (o.status === "new") {
    const m = minutesSince(o.created_at);
    return { text: (o.preorder ? "Предзаказ, " : "") + (m < 1 ? "только что" : `ждёт ${m} мин`), wait: m >= 1 || o.preorder };
  }
  if (stageOf(o) === 4) return { text: o.label, wait: false };
  return { text: (o.preorder ? "Предзаказ, " : "") + o.method, wait: false };
}

function drawQueue(list) {
  const sig = JSON.stringify([ui.stage, ui.sel, list.map((o) => [o.id, o.status, o.to_pay, rowNote(o).text, ui.fresh.has(o.id)])]);
  if (sig === ui.queueSig) return;
  ui.queueSig = sig;
  const box = $("queue");
  if (!list.length) { box.replaceChildren(el("p", { class: "empty", text: EMPTY[ui.stage] })); return; }
  box.replaceChildren(...list.map((o) => {
    const note = rowNote(o);
    const fresh = ui.fresh.has(o.id) && Date.now() - ui.fresh.get(o.id) < 4000;
    return el("button", {
      type: "button", class: "row" + (o.id === ui.sel ? " on" : "") + (fresh ? " fresh" : ""),
      "aria-current": o.id === ui.sel ? "true" : null, "aria-label": `Заказ ${o.number}, ${o.restaurant}, ${money(o.to_pay)}`,
      onclick: () => {
        ui.sel = o.id;
        ui.hold = false;
        draw();
        if (matchMedia("(max-width: 760px)").matches) $("body").scrollIntoView({ behavior: "smooth", block: "start" });
      },
    },
    el("time", { datetime: o.ready_at || "" }, hhmm(o.ready_at), isToday(o.ready_at) ? null : el("small", { text: day(o.ready_at) })),
    el("strong", { text: o.restaurant }),
    el("i", { class: "num", text: money(o.to_pay) }),
    el("span", { class: note.wait ? "wait" : null, text: note.text }));
  }));
}

// --- лист заказа -------------------------------------------------------------------------

function steps(o) {
  const names = ["Новый", o.status === "paid" ? "Оплачен" : "Принят", "Готовится",
    o.method === "Доставка" ? "В пути" : "К выдаче", "Выполнен"];
  const at = { new: 0, accepted: 1, paid: 1, cooking: 2, delivering: 3, ready: 3, completed: 5 }[o.status];
  return el("ol", { class: "steps", "aria-label": "Этапы заказа" }, names.map((n, i) =>
    el("li", { class: i < at ? "done" : i === at ? "now" : null, "aria-current": i === at ? "step" : null, text: n })));
}

function line(name, qty, sum, extra = false) {
  return el("div", { class: extra ? "extra" : null },
    el("span", {}, name, qty > 1 ? el("b", { text: "×" + qty }) : null), el("span", { class: "num", text: money(sum) }));
}

function drawSheet() {
  const o = selected();
  const sig = JSON.stringify(o);
  if (ui.hold && o && sig !== ui.sheetSig && (JSON.parse(ui.sheetSig || "null") || {}).status === o.status) return;
  if (sig === ui.sheetSig) { if (o) loadTalk(o); return; }   // переписку обновляем при каждом опросе
  ui.sheetSig = sig;
  ui.hold = false;
  const body = $("body");
  const act = $("act");
  if (!o) {
    body.replaceChildren(el("div", { class: "blank" }, el("div", {},
      el("h1", { class: "serif", text: "Здесь пусто" }), el("p", { text: EMPTY[ui.stage] }))));
    act.replaceChildren();
    act.hidden = true;
    drawTalk(null);
    return;
  }
  act.hidden = false;
  const delivery = o.method === "Доставка";
  const kids = [];
  kids.push(el("div", { class: "head" },
    el("div", {}, el("h1", { class: "serif num", text: "№" + o.number }),
      el("p", { text: `${o.restaurant}, ${o.method.toLowerCase()}` + (o.preorder ? ", предзаказ" : "") })),
    el("div", { class: "due" }, delivery ? "Доставить к" : "Выдать к", el("b", { text: hhmm(o.ready_at) }),
      isToday(o.ready_at) ? null : el("small", { text: day(o.ready_at) }))));
  if (["rejected", "cancelled"].includes(o.status)) {
    kids.push(el("div", { class: "alert closed" }, o.status === "cancelled" ? "Гость отменил заказ" : "Заказ отклонён",
      o.reason ? el("small", { text: "Причина: " + o.reason }) : null));
  } else {
    kids.push(steps(o));
  }
  if (o.cancel_requested) {
    kids.push(el("div", { class: "alert" }, "Гость просит отменить заказ",
      el("small", { text: "Решите ниже: отменить или оставить в силе. Гость получит ответ в чате." })));
  }
  if (o.allergens.length) {
    kids.push(el("div", { class: "alert" }, "Аллергия: " + o.allergens.join(", "),
      el("small", { text: o.status === "new" ? "Проверьте состав на кухне до того, как принять заказ"
        : "Перед готовкой ещё раз проверьте состав на кухне" })));
  }
  for (const line of o.allergy_confirmed || []) {
    kids.push(el("div", { class: "alert", text: line }));   // гость сам выбрал блюдо со своим аллергеном
  }
  if (o.diet) {
    kids.push(el("div", { class: "alert soft" }, o.diet,
      o.diet_ask.length ? el("small", { text: "Уточнить на кухне: " + o.diet_ask.join(", ") }) : null));
  }
  const soft = [];
  if (o.avoid.length) soft.push("Без: " + o.avoid.join(", "));
  if (o.no_spicy) soft.push("без острого");
  if (o.vegetarian) soft.push("вегетарианское");
  if (soft.length) kids.push(el("div", { class: "alert soft", text: soft.join(" · ") }));

  const items = el("div", { class: "items" });
  if (o.groups.length) {
    for (const g of o.groups) {
      items.append(el("div", { class: "who" }, el("span", {}, g.name, g.note ? el("small", { text: g.note }) : null),
        el("span", { class: "num", text: money(g.sum) })));
      g.items.forEach((i) => items.append(line(i.name, i.qty, i.sum)));
    }
  } else {
    o.items.forEach((i) => items.append(line(i.name, i.qty, i.sum)));
  }
  if (o.fee) items.append(line("Доставка", 1, o.fee, true));
  kids.push(items);

  let fee = null;
  const main = o.next.find((n) => n.to !== "rejected");
  const total = el("b", { class: "num", text: money(o.to_pay) });
  if (o.needs_fee && main) {
    fee = el("input", { id: "fee", type: "text", inputmode: "numeric", maxlength: "5", placeholder: "800",
      autocomplete: "off", "aria-describedby": "fee-hint" });
    fee.addEventListener("input", () => {
      fee.removeAttribute("aria-invalid");
      const v = parseInt(fee.value.replace(/\D/g, ""), 10) || 0;
      total.textContent = money(o.total + v);
      ui.hold = !!fee.value;
    });
    kids.push(el("label", { class: "fee", for: "fee" },
      el("span", {}, "Цена доставки, ₸", el("small", { id: "fee-hint", text: "Ниже порога бесплатной. Гость увидит её отдельной строкой." })), fee));
  }
  kids.push(el("div", { class: "sum" }, el("span", { text: "Итого" }), total));

  const facts = el("dl", { class: "facts" });
  const fact = (k, v) => { if (v) facts.append(el("dt", { text: k }), el("dd", { text: v })); };
  fact("Адрес", o.address ? o.address + (o.zone ? `, ${o.zone}` : "") : null);
  fact("Для курьера", o.courier);
  fact("Филиал", o.branch);
  fact("Время", o.time_text);
  fact("Гостей", o.people ? String(o.people) : null);
  fact("Оплата", o.payment + (o.paid ? ", оплачено" : ""));
  fact("Уточнить состав", o.ask_kitchen.length ? o.ask_kitchen.map((n) => `«${n}»`).join(", ") : null);
  if (o.status === "completed") fact("Оценка", o.rating ? `${o.rating} из 5` + (o.comment ? ` · «${o.comment}»` : "") : "пока нет");
  kids.push(facts);
  if (o.waiting_payment) kids.push(el("p", { class: "wait-pay", text: "Ждём оплату гостя по ссылке (имитация). Оплату отмечает только страница оплаты." }));
  body.replaceChildren(...kids);
  body.scrollTop = 0;

  drawAct(o, main, fee);
  drawTalk(o);
}

function drawAct(o, main, fee) {
  const act = $("act");
  const kids = [];
  const canReject = o.next.some((n) => n.to === "rejected");
  if (o.cancel_requested) {
    kids.push(el("button", { type: "button", class: "pill dark go", text: "Отменить заказ",
      onclick: (e) => step(o, "rejected", { reason: "Отменён по просьбе гостя", button: e.currentTarget }) }));
    kids.push(el("button", { type: "button", class: "pill line", text: "Оставить в силе",
      onclick: (e) => keep(o, e.currentTarget) }));
  } else if (main) {
    const label = main.to === "completed" && o.method === "Доставка" ? "Заказ доставлен" : GO[main.to] || main.label;
    kids.push(el("button", { type: "button", class: "pill dark go", text: label,
      onclick: (e) => step(o, main.to, { fee, button: e.currentTarget }) }));
  }
  if (o.receipt) kids.push(el("a", { class: "pill line", href: o.receipt, target: "_blank", rel: "noopener", text: "Посмотреть чек" }));
  if (canReject && !o.cancel_requested) {
    const toggle = el("button", { type: "button", class: "pill calm", text: "Отклонить", "aria-expanded": "false", "aria-controls": "reject" });
    const reason = el("input", { id: "reason", type: "text", maxlength: "200", autocomplete: "off" });
    const box = el("div", { class: "reject", id: "reject", hidden: true },
      el("label", { for: "reason", text: "Причина отказа (её увидит гость)" }), reason,
      el("div", { class: "chips" }, QUICK_REASONS.map((r) => el("button", { type: "button", text: r,
        onclick: () => { reason.value = r; reason.focus(); } }))),
      el("div", { class: "row-btns" },
        el("button", { type: "button", class: "pill danger", text: "Да, отклонить",
          onclick: (e) => step(o, "rejected", { reason: reason.value, input: reason, button: e.currentTarget }) }),
        el("button", { type: "button", class: "pill line", text: "Не отклонять", onclick: () => close() })));
    const close = () => { box.hidden = true; toggle.setAttribute("aria-expanded", "false"); ui.hold = false; toggle.focus(); };
    toggle.addEventListener("click", () => {
      const open = box.hidden;
      box.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      ui.hold = open;
      if (open) reason.focus();
    });
    box.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    kids.push(toggle, box);
  }
  act.replaceChildren(...kids);
}

async function step(o, to, { fee = null, reason = null, input = null, button = null } = {}) {
  const body = { to, restaurant: ui.rest || null };
  if (fee) {
    const value = parseInt(fee.value.replace(/\D/g, ""), 10);
    if (!value || value < 1 || value > 20000) {
      fee.setAttribute("aria-invalid", "true");
      fee.focus();
      toast("Укажите цену доставки: от 1 до 20 000 ₸.", true);
      return;
    }
    body.fee = value;
  }
  if (to === "rejected") {
    if (!reason || !reason.trim()) {
      if (input) { input.setAttribute("aria-invalid", "true"); input.focus(); }
      toast("Напишите причину отказа.", true);
      return;
    }
    if (o.cancel_requested && !confirm(`Отменить заказ №${o.number} по просьбе гостя?`)) return;
    body.reason = reason.trim();
  }
  if (button) button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}`, { method: "POST", body: JSON.stringify(body) });
  if (button) button.disabled = false;
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  ui.hold = false;
  ui.sheetSig = "";
  if (status !== 200) { toast(data.error || "Не получилось. Обновите страницу.", true); await loadOrders(); return; }
  toast(`Заказ №${o.number}: ${data.order.label.toLowerCase()}. Гость получил уведомление.`);
  ui.stage = stageOf(data.order);
  ui.sel = data.order.id;
  await loadOrders();
}

async function keep(o, button) {
  button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}/keep${restQuery()}`, { method: "POST" });
  button.disabled = false;
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  ui.sheetSig = "";
  if (status !== 200) { toast(data.error || "Не получилось. Обновите страницу.", true); await loadOrders(); return; }
  toast(`Заказ №${o.number} остаётся в силе. Гость получил ответ.`);
  await loadOrders();
}

// --- разговор с гостем (CLAUDE.md 7.10) ---------------------------------------------------
// Менеджер пишет гостю через бота. Первое сообщение забирает разговор: бот молчит, пока менеджер
// не нажмёт «Вернуть боту». Номер — только последние 4 цифры и только пока сервер его помнит.

const talkUi = { id: null, sig: "", busy: false, state: null };

function drawTalk(o) {
  $("talk").hidden = !o;
  if (!o) { talkUi.id = null; return; }
  if (talkUi.id !== o.id) {
    talkUi.id = o.id;
    talkUi.sig = "";
    talkUi.state = null;
    $("log").replaceChildren();
    $("say-text").value = "";
  }
  paintTalk(o);
  loadTalk(o);
}

async function loadTalk(o) {
  const { status, data } = await api(`/api/panel/orders/${o.id}/talk${restQuery()}`);
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200 || talkUi.id !== o.id) return;
  talkUi.state = data;
  paintTalk(o);
}

function guestTitle(s) {
  if (s && s.tail) return ["Гость ", el("em", { class: "num", text: `•• ${s.tail.slice(0, 2)} ${s.tail.slice(2)}` })];
  if (s && s.channel === "whatsapp") return ["Гость из ", el("em", { text: "WhatsApp" })];
  return ["Гость из ", el("em", { text: "веб-чата" })];
}

function paintTalk(o) {
  const s = talkUi.state;
  $("who").replaceChildren(...guestTitle(s));
  let mode = "Загружаю переписку…";
  if (s) mode = !s.can_write ? s.why : s.taken
    ? "Отвечаете вы. Бот молчит, пока вы не вернёте ему разговор."
    : "Сейчас отвечает бот. Напишите, и разговор перейдёт к вам.";
  $("mode").textContent = mode;

  const sig = JSON.stringify(s ? s.log : null);
  if (sig !== talkUi.sig) {
    talkUi.sig = sig;
    const log = $("log");
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
    const lines = s && s.log.length
      ? s.log.map((m) => el("p", { class: m.who, title: hhmm(m.at), text: m.text }))   // только textContent
      : [el("p", { class: "none", text: s ? "Переписки пока нет. Она хранится 24 часа с передачи заказа." : "" })];
    log.replaceChildren(...lines);
    if (nearBottom || !talkUi.busy) log.scrollTop = log.scrollHeight;
  }

  const can = !!(s && s.can_write);
  const quick = [];
  if (s && s.taken) quick.push(el("button", { type: "button", text: "Вернуть боту", onclick: (e) => releaseTalk(o, e.currentTarget) }));
  if (o.receipt) quick.push(el("button", { type: "button", text: "Отправить чек", disabled: !can, onclick: (e) => sendReceipt(o, e.currentTarget) }));
  quick.push(el("button", { type: "button", text: "Уточняем состав", disabled: !can, onclick: (e) => say(o, { quick: "kitchen" }, e.currentTarget) }));
  quick.push(el("button", { type: "button", text: "Задержимся на 10 минут", disabled: !can, onclick: (e) => say(o, { quick: "late10" }, e.currentTarget) }));
  $("quick").replaceChildren(...quick);
  $("say-text").disabled = !can;
  $("say-btn").disabled = !can;
}

async function say(o, body, button) {
  if (talkUi.busy) return;
  talkUi.busy = true;
  if (button) button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}/talk${restQuery()}`, { method: "POST", body: JSON.stringify(body) });
  talkUi.busy = false;
  if (button) button.disabled = false;
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return false; }
  if (status !== 200) { toast(data.error || "Сообщение не отправилось.", true); await loadTalk(o); return false; }
  talkUi.state = data;
  paintTalk(o);
  $("log").scrollTop = $("log").scrollHeight;
  if (!data.sent) toast("Гость увидит сообщение, когда откроет чат.");
  return true;
}

async function releaseTalk(o, button) {
  button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}/talk/release${restQuery()}`, { method: "POST" });
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200) { button.disabled = false; toast(data.error || "Не получилось.", true); return; }
  talkUi.state = data;
  paintTalk(o);
  toast("Разговор снова у бота.");
}

async function sendReceipt(o, button) {
  button.disabled = true;
  const { status, data } = await api(`/api/panel/orders/${o.id}/receipt${restQuery()}`, { method: "POST" });
  button.disabled = false;
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200) { toast(data.error || "Чек не отправился.", true); return; }
  toast(data.sent ? `Чек №${o.number} отправлен гостю.` : `Чек №${o.number} ждёт гостя: он увидит его в чате.`);
  await loadTalk(o);
}

// --- аналитика ---------------------------------------------------------------------------

async function loadStats() {
  const { status, data } = await api("/api/panel/stats" + restQuery());
  if (status === 401) { showLogin("Сессия закончилась. Войдите снова."); return; }
  if (status !== 200) return;
  renderStats(data);
}

function kpi(label, value, sub) {
  return el("div", { class: "kpi" }, el("b", { text: value }), el("span", { text: label }), sub ? el("small", { text: sub }) : null);
}

function statTable(title, note, head, rows, empty) {
  return el("section", { class: "stat" }, el("h2", { class: "serif", text: title }), note ? el("p", { class: "sub", text: note }) : null,
    rows.length
      ? el("table", {}, el("thead", {}, el("tr", {}, head.map((h, i) => el("th", { scope: "col", class: i ? "n" : null, text: h })))),
          el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: i ? "n" : null }, c))))))
      : el("p", { class: "empty", text: empty }));
}

function renderStats(s) {
  $("stats-scope").textContent = (ui.rest || "Все рестораны") + " · только настоящие заказы из бота";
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
  $("stat-grid").replaceChildren(...[
    statTable("Популярные блюда", null, ["Блюдо", "Порций"],
      s.popular.map((p) => [el("span", {}, p.name, el("br"), el("span", { class: "sub", text: p.restaurant })), String(p.qty)]), empty),
    s.network ? statTable("Искали и не нашли", "По всем ресторанам: чего гости просили, а в меню нет", ["Запрос", "Раз"],
      s.not_found.map((q) => [q.query, String(q.count)]), "Пока все запросы нашлись в меню.") : null,
    statTable("Последние оценки", null, ["Заказ", "Оценка"],
      s.rating.latest.map((r) => [el("span", {}, `№${r.number}`, r.comment ? el("br") : null,
        r.comment ? el("span", { class: "sub", text: `«${r.comment}»` }) : null), `${r.rating} из 5`]),
      "Оценок пока нет. Бот попросит оценку после выполненного заказа."),
    s.network ? statTable("Позвали оператора", "По всем ресторанам", ["Причина", "Когда"],
      s.handoffs.map((h) => [h.reason, (isToday(h.at) ? "" : day(h.at) + ", ") + hhmm(h.at)]), "Никто не просил оператора.") : null].filter(Boolean));
}

// --- запуск ------------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", onLogin);
  $("say").addEventListener("submit", async (e) => {
    e.preventDefault();
    const o = selected();
    const input = $("say-text");
    if (!o || !input.value.trim()) { input.focus(); return; }
    if (await say(o, { text: input.value }, $("say-btn"))) input.value = "";
    input.focus();
  });
  $("logout").addEventListener("click", logout);
  $("rest").addEventListener("change", (e) => {
    ui.rest = e.target.value;
    localStorage.setItem("panel.rest", ui.rest);
    ui.known = null;
    ui.sel = null;
    ui.sheetSig = ui.queueSig = "";
    route();
  });
  const sound = $("sound");
  const paint = () => {
    sound.setAttribute("aria-pressed", String(ui.sound));
    sound.title = ui.sound ? "Звук новых заказов включён" : "Звук выключен";
  };
  paint();
  sound.addEventListener("click", () => {
    ui.sound = !ui.sound;
    localStorage.setItem("panel.sound", ui.sound ? "on" : "off");
    paint();
    unlockAudio();
    if (ui.sound) beep();
  });
  document.addEventListener("pointerdown", unlockAudio, { once: true });
  window.addEventListener("hashchange", route);
  setInterval(() => { for (const [id, t] of ui.fresh) if (Date.now() - t > 60000) ui.fresh.delete(id); }, 30000);
  start();
});
