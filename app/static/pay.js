// Имитация оплаты: показываем заказ с сервера и одну кнопку «Оплатить». Полей карты нет.
"use strict";
(function () {
  const token = location.pathname.split("/")[2] || "";
  const box = document.getElementById("receipt");

  function money(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") + "\u00a0₸"; }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function line(name, qty, sum, cls) {
    const li = el("li", cls);
    const left = el("span", null, name + " ");
    if (qty) left.append(el("span", "qty", "×" + qty));
    li.append(left, el("span", "price", money(sum)));
    return li;
  }

  function state(ok, title, text) {
    const s = el("div", "state " + (ok ? "ok" : "bad"), title);
    if (text) s.append(el("p", null, text));
    return s;
  }

  function render(o) {
    box.replaceChildren();
    box.append(el("h1", "r-title", "Заказ №" + o.number), el("p", "r-rest", o.restaurant));
    const list = el("ul", "lines");
    o.items.forEach((i) => list.append(line(i.name, i.qty, i.sum)));
    if (o.fee) list.append(line("Доставка", 0, o.fee, "fee"));
    const total = el("div", "total");
    total.append(el("span", null, o.paid ? "Оплачено" : "К оплате"), el("strong", null, money(o.to_pay)));
    box.append(list, total);
    if (o.rejected) {
      box.append(state(false, "Заказ отклонён", "Оплата не нужна. Подробности в чате с ботом."));
    } else if (o.paid) {
      box.append(state(true, "Оплачено (имитация)", "Деньги не списаны. Статус заказа придёт в чат с ботом."));
    } else {
      const btn = el("button", "pay-btn", "Оплатить " + money(o.to_pay));
      btn.type = "button";
      btn.addEventListener("click", () => pay(btn));
      box.append(btn, el("p", "hint", "Это демонстрация: ни карта, ни деньги не нужны."));
    }
    if (!o.paid && !o.rejected) {
      document.getElementById("qr-img").src = "/pay/" + encodeURIComponent(token) + "/qr.svg";
      document.getElementById("qr").hidden = false;
    } else {
      document.getElementById("qr").hidden = true;
    }
  }

  function fail(text) { box.replaceChildren(state(false, text)); }

  function pay(btn) {
    btn.disabled = true;
    btn.textContent = "Оплачиваю…";
    fetch("/api/pay/" + encodeURIComponent(token), { method: "POST", credentials: "same-origin" })
      .then((r) => r.json().then((data) => ({ status: r.status, data })))
      .then((r) => {
        if (r.status === 200) { render(r.data); return; }
        load(r.data.error);
      })
      .catch(() => { btn.disabled = false; btn.textContent = "Нет связи. Нажмите ещё раз"; });
  }

  function load(note) {
    fetch("/api/pay/" + encodeURIComponent(token), { credentials: "same-origin" })
      .then((r) => r.json().then((data) => ({ status: r.status, data })))
      .then((r) => {
        if (r.status !== 200) { fail(r.data.error || "Ссылка на оплату не найдена."); return; }
        render(r.data);
        if (note) box.append(state(false, note));
      })
      .catch(() => fail("Нет связи с сервером. Обновите страницу."));
  }

  load();
})();
