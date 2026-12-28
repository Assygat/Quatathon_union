// «Общий стол»: страница только показывает. Цены, суммы и бюджет считает сервер по базе меню.
(function () {
  "use strict";
  var code = location.pathname.split("/").filter(Boolean)[1] || "";
  var $ = function (id) { return document.getElementById(id); };

  // Секрет организатора приходит после #key= (серверу эта часть ссылки не уходит), храним его в браузере
  var m = location.hash.match(/key=([A-Za-z0-9_-]{20,64})/);
  if (m) {
    localStorage.setItem("owner:" + code, m[1]);
    history.replaceState(null, "", location.pathname);
  }
  var ownerKey = localStorage.getItem("owner:" + code) || "";
  var member = localStorage.getItem("member:" + code) || "";
  var dishes = [], last = null, busy = false;

  function money(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00A0") + "\u00A0₸"; }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function headers() {
    var h = { "Content-Type": "application/json" };
    if (member) h["X-Member"] = member;
    if (ownerKey) h["X-Owner"] = ownerKey;
    return h;
  }
  function say(text, error) {
    var s = $("status");
    s.textContent = text || "";
    s.className = "status" + (error ? " error" : "");
  }
  function api(method, path, body) {
    return fetch("/api/table/" + code + path, {
      method: method, headers: headers(), body: body ? JSON.stringify(body) : undefined
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) { data._status = r.status; return data; });
    });
  }

  function render(s) {
    last = s;
    if (s.status === "ordered") {                   // заказ уже у ресторана: не ошибка, а хорошая новость
      ["joinBox", "meBox", "menuBox", "ownerBox", "copy"].forEach(function (id) { $(id).hidden = true; });
      $("rest").textContent = s.restaurant;
      say(s.message);
      $("status").className = "status done";
      totals(s);
      $("peopleTitle").textContent = "Состав заказа";
      $("peopleBox").hidden = !s.members.length;
      renderMembers(s, false);
      stop();
      return;
    }
    $("rest").textContent = s.restaurant + (s.people_planned ? " · на " + s.people_planned : "") +
      " · ещё " + Math.floor(s.expires_in_min / 60) + " ч " + (s.expires_in_min % 60) + " мин" +
      (s.short ? " · код для чата: " + s.short : "");      // друг может написать боту «стол КОД»
    totals(s);
    var open = s.status === "open";
    $("joinBox").hidden = !!s.me || !open;
    $("meBox").hidden = !s.me || !open;
    $("menuBox").hidden = !s.me || !(open || (s.owner && s.status === "closed"));
    $("ownerBox").hidden = !s.owner;
    $("close").hidden = !open;
    if (s.owner && !open) {
      $("ownerText").textContent = "Стол закрыт. Можно добрать общее из меню ниже. Затем напишите боту любое сообщение: пришлю итог и спрошу адрес.";
    }
    if (s.me) {
      $("me").textContent = "Вы: " + s.me.name + (s.me.restrictions ? ". Учёл: " + s.me.restrictions : "");
    }
    if (!open && !s.owner) say("Стол закрыт: организатор оформляет заказ. Менять блюда уже нельзя.");
    renderMembers(s, open || s.owner);
  }

  function totals(s) {
    $("total").textContent = money(s.total);
    $("budget").textContent = s.budget === null ? "без лимита" : money(s.budget);
    $("left").textContent = s.left === null ? "—" : money(s.left);
  }

  // Кто что взял. editable: своё можно убрать (стол открыт или это организатор)
  function renderMembers(s, editable) {
    var box = $("members");
    box.textContent = "";
    if (!s.members.length) box.appendChild(el("p", "hint", "Пока никого. Напишите имя и выберите блюда."));
    s.members.forEach(function (p) {
      var div = el("div", "member" + (p.mine ? " mine" : ""));
      var head = el("div", "member-head");
      var who = el("span", "", p.name);
      if (p.mine) who.appendChild(el("span", "you", "это вы"));
      head.appendChild(who);
      head.appendChild(el("span", "sum", money(p.sum)));
      div.appendChild(head);
      if (!p.items.length) div.appendChild(el("p", "hint", "ещё выбирает"));
      p.items.forEach(function (it) {
        var line = el("div", "line");
        line.appendChild(el("span", "", it.name + " ×" + it.qty));
        line.appendChild(el("span", "sum", money(it.sum)));
        if (p.mine && editable) {
          var del = el("button", "del", "Убрать");
          del.type = "button";
          del.setAttribute("aria-label", "Убрать " + it.name);
          del.addEventListener("click", function () { removeItem(it.item_id); });
          line.appendChild(del);
        } else {
          line.appendChild(el("span", ""));
        }
        div.appendChild(line);
      });
      box.appendChild(div);
    });
  }

  function renderMenu() {
    var list = $("menu"), q = $("search").value.trim().toLowerCase();
    list.textContent = "";
    dishes.filter(function (d) { return !q || d.name.toLowerCase().indexOf(q) >= 0; }).slice(0, 120).forEach(function (d) {
      var li = el("li", "dish" + (d.fits ? "" : " no"));
      li.appendChild(el("span", "name", d.name));
      var meta = money(d.price) + (d.portion ? " · " + d.portion : "") + " · " + d.category;
      if (!d.fits) meta += " · не подходит: " + d.why;
      else if (d.ask_kitchen) meta += " · как готовят, уточнит кухня";
      li.appendChild(el("span", "meta", meta));
      var b = el("button", "add", "+");
      b.type = "button";
      b.setAttribute("aria-label", "Добавить " + d.name);
      b.addEventListener("click", function () { addDish(d); });
      li.appendChild(b);
      list.appendChild(li);
    });
  }

  function loadMenu() {
    api("GET", "/menu").then(function (r) {
      if (r.dishes) { dishes = r.dishes; renderMenu(); }
    });
  }

  function refresh() {
    if (busy) return;
    api("GET", "").then(function (s) {
      if (s._status === 404) { say("Стол не найден: он закрыт или прошло больше 3 часов.", true); stop(); return; }
      if (s.error) { say(s.message, true); return; }
      var hadMe = last && last.me;
      render(s);
      if (s.me && !hadMe) loadMenu();
    }).catch(function () { say("Нет связи, пробую ещё раз…", true); });
  }

  // Блюдо со своим аллергеном: сервер не добавляет его без явного «Да, добавить» и присылает вопрос
  function askAllergy(d, r) {
    var box = $("allergy");
    $("allergyText").textContent = r.message;
    $("alSimilar").hidden = !r.similar;
    $("allergyNone").hidden = !!r.similar;
    $("alNo").onclick = function () { box.close(); say("Хорошо, «" + d.name + "» не добавляю."); };
    $("alSimilar").onclick = function () { box.close(); addDish({ id: r.similar.id, name: r.similar.name, fits: true }); };
    $("alYes").onclick = function () { box.close(); addDish(d, false, true); };
    box.showModal();
  }

  function addDish(d, over, allergyOk) {
    if (!d.fits && !d.allergy && !over && !confirm("«" + d.name + "» не подходит: " + d.why + ". Всё равно добавить?")) return;
    busy = true;
    api("POST", "/items", { dish_id: d.id, qty: 1, over: !!over, allergy_ok: !!allergyOk }).then(function (r) {
      busy = false;
      if (r.error === "allergy") { askAllergy(d, r); return; }
      if (r.error === "budget" && last && last.owner && !over) {
        if (confirm(r.message + " Вы организатор: превысить бюджет?")) addDish(d, true, allergyOk);
        return;
      }
      if (r.error) { say(r.message, true); return; }
      say("Добавил: " + d.name);
      refresh();
    }).catch(function () { busy = false; say("Не получилось, попробуйте ещё раз.", true); });
  }

  function removeItem(id) {
    api("POST", "/items/" + id + "/delete").then(function (r) {
      if (r.error) say(r.message, true); else { say("Убрал."); refresh(); }
    });
  }

  $("join").addEventListener("submit", function (e) {
    e.preventDefault();
    api("POST", "/join", { name: $("name").value, restrictions: $("restr").value }).then(function (r) {
      if (r.error) { say(r.message, true); return; }
      member = r.member;
      localStorage.setItem("member:" + code, member);
      say("Вы за столом, " + r.name + ". Выберите блюда ниже.");
      refresh();
    });
  });

  $("pick").addEventListener("click", function () {
    $("pick").disabled = true;
    api("POST", "/pick").then(function (r) {
      $("pick").disabled = false;
      if (r.error) say(r.message, true); else { say("Подобрал: " + r.added.join(", ")); refresh(); }
    });
  });

  $("close").addEventListener("click", function () {
    if (!confirm("Закрыть стол? После этого участники не смогут менять блюда.")) return;
    api("POST", "/close").then(function (r) {
      if (r.error) say(r.message, true); else { say("Стол закрыт. Напишите боту любое сообщение: пришлю итог."); refresh(); }
    });
  });

  $("copy").addEventListener("click", function () {
    var link = location.origin + location.pathname;      // общая ссылка, без ключа организатора
    if (navigator.clipboard) {
      navigator.clipboard.writeText(link).then(function () { say("Ссылка скопирована: отправьте её в общий чат."); });
    } else {
      prompt("Скопируйте ссылку:", link);
    }
  });

  $("search").addEventListener("input", renderMenu);

  var timer = setInterval(refresh, 3000);            // обновление раз в 3 секунды
  function stop() { clearInterval(timer); }
  refresh();
})();
