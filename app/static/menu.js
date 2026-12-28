// Сайт-меню: данные приходят с сервера (/menu/api/data), фильтры работают в браузере.
// Весь текст выводится через textContent, поэтому HTML из базы не выполнится.
(function () {
  "use strict";

  var PAGE = 40;
  var $ = function (id) { return document.getElementById(id); };
  var state = { data: null, shown: PAGE, restaurant: "" };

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
    var order = el("a", "order", "Заказать");
    order.href = "/chat?dish=" + encodeURIComponent(d.id);
    order.setAttribute("aria-label", "Заказать: " + d.name + ", " + d.restaurant);
    bottom.appendChild(order);
    a.appendChild(bottom);
    return a;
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
    $("clear").addEventListener("click", function () {
      $("q").value = ""; $("min").value = ""; $("max").value = ""; $("spice").value = ""; $("sort").value = "";
      Array.prototype.forEach.call(document.querySelectorAll("#allergens input"), function (i) { i.checked = false; });
      setRestaurant("");
    });
  }

  fetch("/menu/api/data").then(function (r) { return r.json(); }).then(function (data) {
    state.data = data;
    var wanted = new URLSearchParams(location.search).get("restaurant");
    if (wanted && data.restaurants.some(function (r) { return r.name === wanted; })) state.restaurant = wanted;
    renderStatus();
    fillSelects();
    $("restaurant").value = state.restaurant;
    fillCategories();
    renderRestaurants();
    wire();
    update(true);
  }).catch(function () {
    $("status").textContent = "Не удалось загрузить меню. Обновите страницу через минуту.";
  });
})();
