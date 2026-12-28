// Сайт-меню: данные приходят с сервера (/menu/api/data), фильтры работают в браузере.
// Весь текст выводится через textContent, поэтому HTML из базы не выполнится.
(function () {
  "use strict";

  var PAGE = 40;
  var $ = function (id) { return document.getElementById(id); };
  var state = { data: null, shown: PAGE, restaurant: "" };
  var KEY = "mk_menu_cart";
  var MAX_QTY = 20, MAX_LINES = 30;
  // корзина одного ресторана: {rest: "Wok Point", items: {MK068: 1}}; цены не храним, берём из данных
  var cart = { rest: "", items: {} };
  var byId = {};
  var fromWa = false;

  function money(n) {
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00A0") + "\u00A0₸";
  }

  function norm(s) {
    return (s || "").toLowerCase().replace(/ё/g, "е");
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function renderStatus() {
    var d = state.data;
    var open = d.restaurants.filter(function (r) { return r.open; }).length;
    $("status").textContent = "Сейчас " + d.now + " в Актобе. Открыто ресторанов: " + open + " из " +
      d.restaurants.length + ". Доставка " + (d.delivery_now ? "работает" : "сейчас не работает") +
      " (ежедневно 10:00-24:00).";
  }

  function renderRestaurants() {
    var box = $("restaurants");
    box.textContent = "";
    state.data.restaurants.forEach(function (r) {
      var card = el("div", "rest-card");
      var b = el("button", "rest");
      b.type = "button";
      b.setAttribute("aria-pressed", state.restaurant === r.name ? "true" : "false");
      b.appendChild(el("span", "rest-name", r.name));
      b.appendChild(el("span", "rest-cuisine", r.cuisine + (r.kids_menu ? " · есть детское меню" : "")));
      r.branches.forEach(function (br) {
        b.appendChild(el("span", "rest-line", br.address + ": " + br.hours));
      });
      b.appendChild(el("span", "badge " + (r.open ? "open" : "closed"), r.open ? "Открыто сейчас" : "Сейчас закрыто"));
      if (r.next_order) b.appendChild(el("span", "rest-line", "Ближайший заказ: " + r.next_order));
      b.addEventListener("click", function () {
        setRestaurant(state.restaurant === r.name ? "" : r.name);
      });
      card.appendChild(b);
      // отзывы: только ссылки туда, где их пишут гости; тексты и рейтинги не копируем
      var links = el("div", "rest-reviews");
      if ((r.reviews || []).length) links.appendChild(el("span", "reviews-label", "Отзывы:"));
      (r.reviews || []).forEach(function (l) {
        var a = el("a", "review-link", l.label);
        a.href = l.url; a.target = "_blank"; a.rel = "noopener";
        a.setAttribute("aria-label", l.label + ": отзывы о " + r.name);
        links.appendChild(a);
      });
      if (links.childNodes.length > 1) card.appendChild(links);
      box.appendChild(card);
    });
  }

  function setRestaurant(name) {
    state.restaurant = name;
    $("restaurant").value = name;
    fillCategories();
    renderRestaurants();
    update(true);
  }

  function fillSelects() {
    var sel = $("restaurant");
    state.data.restaurants.forEach(function (r) {
      var o = el("option", "", r.name);
      o.value = r.name;
      sel.appendChild(o);
    });
    var box = $("allergens");
    state.data.allergens.forEach(function (a) {
      var label = el("label", "check");
      var input = document.createElement("input");
      input.type = "checkbox";
      input.value = a;
      input.addEventListener("change", function () { update(true); });
      label.appendChild(input);
      label.appendChild(document.createTextNode(a));
      box.appendChild(label);
    });
    fillCategories();
  }

  function fillCategories() {
    var sel = $("category");
    var current = sel.value;
    while (sel.options.length > 1) sel.remove(1);
    var seen = {};
    state.data.dishes.forEach(function (d) {
      if (state.restaurant && d.restaurant !== state.restaurant) return;
      if (seen[d.category]) return;
      seen[d.category] = true;
      var o = el("option", "", d.category);
      o.value = d.category;
      sel.appendChild(o);
    });
    sel.value = seen[current] ? current : "";
  }

  function filtered() {
    var q = norm($("q").value.trim());
    var cat = $("category").value;
    var min = parseInt($("min").value, 10);
    var max = parseInt($("max").value, 10);
    var spice = $("spice").value;
    var no = Array.prototype.map.call(document.querySelectorAll("#allergens input:checked"), function (i) { return i.value; });
    var list = state.data.dishes.filter(function (d) {
      if (state.restaurant && d.restaurant !== state.restaurant) return false;
      if (cat && d.category !== cat) return false;
      if (!isNaN(min) && d.price < min) return false;
      if (!isNaN(max) && d.price > max) return false;
      if (spice === "mild" && d.spice.indexOf("неострое") !== 0) return false;
      if (spice === "hot" && !d.spicy) return false;
      for (var i = 0; i < no.length; i++) if (d.contains.indexOf(no[i]) !== -1) return false;
      if (q && norm(d.name + " " + d.description + " " + d.category + " " + d.restaurant).indexOf(q) === -1) return false;
      return true;
    });
    var sort = $("sort").value;
    if (sort === "cheap") list.sort(function (a, b) { return a.price - b.price; });
    if (sort === "dear") list.sort(function (a, b) { return b.price - a.price; });
    return list;
  }

  function card(d) {
    var a = el("article", "dish");
    a.setAttribute("data-dish", d.id);
    a.appendChild(el("h3", "", d.name));
    var meta = d.restaurant + " · " + d.category;
    if (d.portion) meta += " · " + d.portion;
    else if (d.weight_g) meta += " · " + d.weight_g + " г";
    a.appendChild(el("div", "meta", meta));
    if (d.description) a.appendChild(el("p", "desc", d.description));
    if (d.composition_note) a.appendChild(el("p", "note", "Состав уточнит оператор."));
    if (d.spice && d.spice !== "неострое") {
      var tags = el("div", "tags");
      tags.appendChild(el("span", "tag", d.spice));
      a.appendChild(tags);
    }
    var bottom = el("div", "bottom");
    bottom.appendChild(el("span", "price", money(d.price)));
    bottom.appendChild(control(d));
    a.appendChild(bottom);
    return a;
  }

  // «Добавить», а после него «− 1 +»
  function control(d) {
    var q = cart.items[d.id] || 0;
    if (!q) {
      var add = el("button", "order", "Добавить");
      add.type = "button";
      add.setAttribute("aria-label", "Добавить в корзину: " + d.name + ", " + d.restaurant);
      add.addEventListener("click", function () { addDish(d); });
      return add;
    }
    var box = el("div", "stepper");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", d.name + ": количество");
    var minus = el("button", "", "−");
    minus.type = "button";
    minus.setAttribute("aria-label", "Убрать одну порцию: " + d.name);
    minus.addEventListener("click", function () { setQty(d, q - 1, "minus"); });
    var plus = el("button", "", "+");
    plus.type = "button";
    plus.setAttribute("aria-label", "Добавить ещё одну порцию: " + d.name);
    plus.disabled = q >= MAX_QTY;
    plus.addEventListener("click", function () { setQty(d, q + 1, "plus"); });
    box.appendChild(minus);
    box.appendChild(el("span", "qty", String(q)));
    box.appendChild(plus);
    return box;
  }

  function addDish(d) {
    if (cart.rest && cart.rest !== d.restaurant && Object.keys(cart.items).length) {
      askSwap(d);       // один ресторан в корзине: доставка одна, порог бесплатной считаем с общей суммы
      return;
    }
    if (Object.keys(cart.items).length >= MAX_LINES) return;
    cart.rest = d.restaurant;
    setQty(d, 1, "plus");
  }

  function askSwap(d) {
    var dlg = $("swap");
    $("swapText").textContent = "В корзине блюда из " + cart.rest + ". В одном заказе блюда одного ресторана. " +
      "Очистить корзину и добавить «" + d.name + "» из " + d.restaurant + "?";
    $("swapYes").onclick = function () {
      dlg.close();
      cart = { rest: d.restaurant, items: {} };
      setQty(d, 1, "plus");
    };
    $("swapNo").onclick = function () { dlg.close(); };
    if (dlg.showModal) dlg.showModal();
    else if (window.confirm($("swapText").textContent)) $("swapYes").onclick();
  }

  function setQty(d, q, focus) {
    if (q <= 0) delete cart.items[d.id];
    else cart.items[d.id] = Math.min(q, MAX_QTY);
    if (!Object.keys(cart.items).length) cart.rest = "";
    save();
    update(false);
    renderCart();
    // фокус остаётся на той же кнопке после перерисовки карточек
    var btn = document.querySelector('[data-dish="' + d.id + '"] ' + (cart.items[d.id] ? (focus === "minus" ? ".stepper button" : ".stepper button:last-child") : "button.order"));
    if (btn) btn.focus();
  }

  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(cart)); } catch (e) { /* приватный режим: корзина живёт до перезагрузки */ }
  }

  function load() {
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { saved = null; }
    cart = { rest: "", items: {} };
    if (!saved || typeof saved.items !== "object" || !saved.items) return;
    Object.keys(saved.items).forEach(function (id) {
      var d = byId[id], q = parseInt(saved.items[id], 10);
      if (!d || !(q > 0) || (cart.rest && d.restaurant !== cart.rest)) return;   // блюда нет в базе: выбрасываем
      cart.rest = d.restaurant;
      cart.items[id] = Math.min(q, MAX_QTY);
    });
  }

  function lines() {
    return Object.keys(cart.items).map(function (id) { return [byId[id], cart.items[id]]; });
  }

  function renderCart() {
    var list = lines();
    var bar = $("cartbar");
    bar.hidden = !list.length;
    document.body.classList.toggle("has-cart", list.length > 0);
    if (!list.length) return;
    var n = 0, sum = 0;
    list.forEach(function (l) { n += l[1]; sum += l[0].price * l[1]; });
    $("cartRest").textContent = n + " " + plural(n, "позиция", "позиции", "позиций") + " · " + cart.rest;
    $("cartSum").textContent = money(sum);
  }

  function plural(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  // «Отправить заказ»: из WhatsApp (?from=wa) — назад в WhatsApp с готовым текстом, иначе в веб-чат.
  // Текст строит сервер по id блюд, цены в нём нет: сумму бот посчитает по базе.
  function send() {
    var items = lines().map(function (l) { return l[0].id + "x" + l[1]; }).join(",");
    if (!items) return;
    var num = state.data.wa_number;
    if (fromWa && num) {
      $("cartSend").disabled = true;
      fetch("/chat/api/cart?items=" + encodeURIComponent(items))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          $("cartSend").disabled = false;
          if (!data) return;
          clearCart();
          location.href = "https://wa.me/" + num + "?text=" + encodeURIComponent(data.text);
        })
        .catch(function () { $("cartSend").disabled = false; });
      return;
    }
    clearCart();
    location.href = "/chat?cart=" + encodeURIComponent(items);
  }

  function clearCart() {
    cart = { rest: "", items: {} };
    save();
  }

  function update(resetPage) {
    if (resetPage) state.shown = PAGE;
    var list = filtered();
    var box = $("dishes");
    box.textContent = "";
    list.slice(0, state.shown).forEach(function (d) { box.appendChild(card(d)); });
    $("count").textContent = list.length ? "Найдено блюд: " + list.length : "Ничего не нашлось. Попробуйте другое слово или сбросьте фильтры.";
    $("more-btn").hidden = list.length <= state.shown;
  }

  function wire() {
    var timer;
    $("q").addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(function () { update(true); }, 150); });
    ["category", "min", "max", "spice", "sort"].forEach(function (id) {
      $(id).addEventListener("change", function () { update(true); });
    });
    $("restaurant").addEventListener("change", function () { setRestaurant($("restaurant").value); });
    $("more-btn").addEventListener("click", function () { state.shown += PAGE; update(false); });
    $("cartSend").addEventListener("click", send);
    $("cartClear").addEventListener("click", function () { clearCart(); update(false); renderCart(); });
    $("clear").addEventListener("click", function () {
      $("q").value = ""; $("min").value = ""; $("max").value = ""; $("spice").value = ""; $("sort").value = "";
      Array.prototype.forEach.call(document.querySelectorAll("#allergens input"), function (i) { i.checked = false; });
      setRestaurant("");
    });
  }

  fetch("/menu/api/data").then(function (r) { return r.json(); }).then(function (data) {
    state.data = data;
    data.dishes.forEach(function (d) { byId[d.id] = d; });
    var params = new URLSearchParams(location.search);
    // пришли по ссылке из WhatsApp: запоминаем на эту вкладку, чтобы фильтры и перезагрузка не сбили
    try {
      if (params.get("from") === "wa") sessionStorage.setItem("mk_from_wa", "1");
      fromWa = sessionStorage.getItem("mk_from_wa") === "1";
    } catch (e) { fromWa = params.get("from") === "wa"; }
    load();
    var wanted = params.get("restaurant");
    if (wanted && data.restaurants.some(function (r) { return r.name === wanted; })) state.restaurant = wanted;
    renderStatus();
    fillSelects();
    $("restaurant").value = state.restaurant;
    fillCategories();
    renderRestaurants();
    wire();
    update(true);
    renderCart();
  }).catch(function () {
    $("status").textContent = "Не удалось загрузить меню. Обновите страницу через минуту.";
  });
})();
