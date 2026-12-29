// Веб-чат: одно сообщение гостя → один ответ бота. Ответ показываем как текст (textContent),
// поэтому HTML из сообщений не выполнится. История хранится только в этом браузере.
(function () {
  "use strict";

  var HISTORY_KEY = "mk_chat_history";
  var log = document.getElementById("log");
  var form = document.getElementById("form");
  var input = document.getElementById("input");
  var send = document.getElementById("send");
  var mic = document.getElementById("mic");
  var counter = document.getElementById("counter");
  var examples = document.getElementById("examples");
  var chips = document.getElementById("chips");
  var config = { greeting: "", examples: [], max_length: 500 };
  var history = [];
  var busy = false;

  function newId() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  function save() {
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(history.slice(-80))); } catch (e) { /* приватный режим */ }
  }

  function load() {
    try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]"); } catch (e) { return []; }
  }

  // Новое сообщение — плавно вниз. instant — сразу, без анимации через всю историю (открытие страницы).
  function scrollDown(instant) {
    if (instant === true) log.style.scrollBehavior = "auto";
    log.scrollTop = log.scrollHeight;
    if (instant === true) log.style.scrollBehavior = "";
  }
  // Шрифты, аватар и картинка чека догружаются позже и удлиняют ленту: при открытии страницы
  // снова показываем низ с последними кнопками. Картинка догрузилась потом — листаем вниз,
  // только если гость и так был внизу, а не читает историю.
  window.addEventListener("load", function () { scrollDown(true); });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { scrollDown(true); });
  log.addEventListener("load", function (e) {             // событие load картинок не всплывает: ловим на захвате
    var grown = e.target && e.target.offsetHeight || 0;
    if (log.scrollHeight - log.scrollTop - log.clientHeight - grown < 80) scrollDown(true);
  }, true);

  // «*жирный*» — разметка WhatsApp; в веб-чате звёздочки не показываем
  function plain(text) {
    return (text || "").replace(/\*([^*\n]+)\*/g, "$1")
      .replace(/(\d) (?=\d{3}(?!\d))/g, "$1\u00A0").replace(/(\d) ₸/g, "$1\u00A0₸");
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function money(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00A0") + "\u00A0₸"; }

  // Карточка-чек: те же данные, что в тексте для WhatsApp, цены справа
  // Ссылки в ответе бота (общий стол): кликабельные и с кнопкой «Скопировать». Только наш сайт.
  function withLinks(div, text) {
    var re = /(https?:\/\/[^\s]+|\/table\/[A-Za-z0-9_#=-]+)/g, last = 0, m;
    while ((m = re.exec(text))) {
      div.appendChild(document.createTextNode(text.slice(last, m.index)));
      var href = m[1];
      var url;
      try { url = new URL(href, location.origin); } catch (e) { url = null; }
      if (url && url.origin === location.origin || url && /\/table\//.test(url.pathname)) {
        var a = el("a", "msg-link", href);
        a.href = url.href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        div.appendChild(a);
        var copy = el("button", "copy-link", "Скопировать");
        copy.type = "button";
        copy.addEventListener("click", (function (u, b) {
          return function () {
            if (navigator.clipboard) navigator.clipboard.writeText(u).then(function () { b.textContent = "Скопировано"; });
            else prompt("Скопируйте ссылку:", u);
          };
        })(url.href, copy));
        div.appendChild(copy);
      } else {
        div.appendChild(document.createTextNode(href));
      }
      last = re.lastIndex;
    }
    div.appendChild(document.createTextNode(text.slice(last)));
  }

  function receiptCard(c) {
    var box = el("div", "card");
    var head = el("div", "card-head");
    head.appendChild(el("div", "card-title", c.title));
    head.appendChild(el("div", "card-rest", c.restaurant));
    box.appendChild(head);
    var list = el("ul", "card-items");
    (c.groups || []).forEach(function (g) {          // общий стол: имя и сумма человека, под ним его блюда
      var head = el("li", "card-group");
      head.appendChild(el("span", "card-name", g.name));
      head.appendChild(el("span", "card-sum", money(g.sum)));
      list.appendChild(head);
      g.items.forEach(function (it) {
        var li = el("li", "card-item");
        li.appendChild(el("span", "card-name", it.name));
        li.appendChild(el("span", "card-qty", "×" + it.qty));
        li.appendChild(el("span", "card-sum", money(it.sum)));
        list.appendChild(li);
      });
    });
    (c.groups && c.groups.length ? [] : c.items).forEach(function (it) {
      var li = el("li", "card-item");
      li.appendChild(el("span", "card-name", it.name));
      li.appendChild(el("span", "card-qty", "×" + it.qty));
      li.appendChild(el("span", "card-sum", money(it.sum)));
      if (it.who) li.appendChild(el("span", "card-who", it.who));   // «для вас»: у гостей разные ограничения
      list.appendChild(li);
    });
    box.appendChild(list);
    var total = el("div", "card-total");
    total.appendChild(el("span", "", c.total_text.split(":")[0]));
    total.appendChild(el("span", "card-total-sum", money(c.total)));
    box.appendChild(total);
    if (c.people) box.appendChild(el("div", "card-people", c.people));
    if (c.comments.length || c.info.length) {
      var notes = el("div", "card-notes");
      c.comments.forEach(function (line) { notes.appendChild(el("div", "card-note", line)); });
      c.info.forEach(function (row) {
        var d = el("div", "card-info");
        d.appendChild(el("span", "card-label", row.label));
        d.appendChild(el("span", "card-value", row.value));
        notes.appendChild(d);
      });
      box.appendChild(notes);
    }
    return box;
  }

  function bubble(item) {
    var div = document.createElement("div");
    div.className = "msg " + item.who;
    if (item.card && item.card.card) {
      if (item.card.before) div.appendChild(el("p", "card-before", plain(item.card.before)));
      div.appendChild(receiptCard(item.card.card));
      if (item.card.after) div.appendChild(el("p", "card-after", plain(item.card.after)));
    } else if (item.who === "bot" && /(https?:\/\/[^\s]+|\/table\/[A-Za-z0-9_-]+)/.test(item.text || "")) {
      withLinks(div, plain(item.text));
      var pay = /\/pay\/([A-Za-z0-9_-]{16,64})/.exec(item.text || "");
      if (pay) {                                    // ссылка на имитацию оплаты: рядом QR, чтобы открыть на телефоне
        var qr = document.createElement("img");
        qr.className = "msg-qr";
        qr.src = "/pay/" + pay[1] + "/qr.svg";
        qr.alt = "QR-код со ссылкой на оплату (имитация)";
        qr.width = 140; qr.height = 140;
        div.appendChild(qr);
      }
    } else {
      div.textContent = plain(item.text);
    }
    if (item.receipt) {
      var link = document.createElement("a");
      link.className = "receipt";
      link.href = item.receipt;
      link.target = "_blank";
      link.rel = "noopener";
      var img = document.createElement("img");
      img.src = item.receipt;
      img.alt = "Чек заказа: те же блюда и итог, что в тексте выше";
      img.loading = "lazy";
      link.appendChild(img);
      div.appendChild(link);
      var cap = document.createElement("span");
      cap.className = "receipt-caption";
      cap.textContent = "Предварительный чек, не фискальный. Нажмите, чтобы открыть.";
      div.appendChild(cap);
    }
    if (item.links && item.links.length) div.appendChild(linkButtons(item.links));
    if (item.who === "bot") {                       // аватар бота: иконка MK Family слева от сообщения
      var row = el("div", "bot-row");
      var face = document.createElement("img");
      face.className = "avatar"; face.src = "/brand/logo/icon.svg"; face.alt = ""; face.width = 30; face.height = 32;
      row.appendChild(face); row.appendChild(div);
      log.appendChild(row);
    } else {
      log.appendChild(div);
    }
    if (item.options && item.options.length) log.appendChild(optionRow(item.options));
    scrollDown();
    return div;
  }

  // Ссылки стола кнопками (движок прислал Reply.links): «Скопировать ссылку для друзей», «Управлять столом»
  function copyText(text, done) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed"; area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); } catch (e) { /* браузер не дал: ссылку видно в кнопке «Управлять столом» */ }
    area.remove();
  }

  function linkButtons(links) {
    var box = el("div", "msg-actions");
    links.forEach(function (l) {
      var url = new URL(l.url, location.origin).href;
      if (l.kind === "copy" || l.kind === "copytext") {
        // copytext: готовый текст для друзей (код стола и ссылки), copy: только ссылка
        var value = l.kind === "copytext" ? String(l.text || "") : url;
        var b = el("button", "msg-btn", l.label);
        b.type = "button";
        b.addEventListener("click", function () {
          copyText(value, function () { b.textContent = "Скопировано ✓"; setTimeout(function () { b.textContent = l.label; }, 2500); });
        });
        box.appendChild(b);
      } else {
        var a = el("a", "msg-btn ghost", l.label);
        a.href = url; a.target = "_blank"; a.rel = "noopener";
        box.appendChild(a);
      }
    });
    return box;
  }

  // Кнопки быстрых ответов: список прислал движок, кнопка отправляет обычный текст
  function optionRow(options) {
    var row = document.createElement("div");
    row.className = "options";
    row.setAttribute("role", "group");
    row.setAttribute("aria-label", "Быстрые ответы");
    options.forEach(function (opt) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "opt";
      b.textContent = opt.label;
      b.addEventListener("click", function () { submit(opt.text); });
      row.appendChild(b);
    });
    return row;
  }

  function clearOptions() {
    Array.prototype.forEach.call(log.querySelectorAll(".options"), function (el) { el.remove(); });
  }

  function add(item, keep) {
    bubble(item);
    if (keep !== false) { history.push(item); save(); }
  }

  function showExamples(show) {
    examples.hidden = !show;
  }

  function renderChips() {
    chips.textContent = "";
    config.examples.forEach(function (text) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.textContent = text;
      b.addEventListener("click", function () { submit(text); });
      chips.appendChild(b);
    });
  }

  function setBusy(value) {
    busy = value;
    send.disabled = value;
    if (clip) clip.disabled = value;
    if (mic && !recording) mic.disabled = value;
  }

  function updateCounter() {
    var left = config.max_length - input.value.length;
    counter.textContent = left <= 100 ? String(left) : "";
    counter.className = "counter" + (left <= 20 ? " warn" : "");
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  }

  function submit(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    showExamples(false);
    clearOptions();
    add({ who: "guest", text: text });
    input.value = "";
    updateCounter();
    setBusy(true);
    exchange(fetch("/chat/api/message", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ text: text, id: newId() })
    }));
  }

  // Ответ бота на сообщение или голосовое: одинаково показываем ответ, ошибку или «нет связи»
  function exchange(request) {
    setBusy(true);
    var pending = bubble({ who: "bot pending", text: "Бот отвечает" });
    pending.setAttribute("aria-label", "Бот отвечает");
    var dots = document.createElement("span");
    dots.className = "dots";
    pending.appendChild(dots);
    request.then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        return { status: res.status, data: data };
      });
    }).then(function (r) {
      pending.remove();
      if (r.status === 200 && r.data.reply) {
        add({ who: "bot", text: r.data.reply, receipt: r.data.receipt || null, card: r.data.card || null,
              options: r.data.options || [], links: r.data.links || [] });
      } else if (r.data && r.data.error) {
        add({ who: "note", text: r.data.error }, false);
      } else if (r.data && r.data.note) {      // «Сообщение передано менеджеру»: спокойная подпись, не ошибка
        add({ who: "info", text: r.data.note }, false);
      } else if (r.status !== 200) {
        add({ who: "note", text: "Не получилось отправить. Проверьте интернет и попробуйте ещё раз." }, false);
      }
    }).catch(function () {
      pending.remove();
      add({ who: "note", text: "Нет связи с сервером. Попробуйте ещё раз через минуту." }, false);
    }).then(function () {
      setBusy(false);
      input.focus();
    });
  }

  // --- голосовое: запись в браузере → WAV 16 кГц → /chat/api/voice. Аудио нигде не сохраняется ---
  var recording = null;
  var MAX_SECONDS = 30;

  function wav(chunks, rate) {
    var length = chunks.reduce(function (n, c) { return n + c.length; }, 0);
    var ratio = rate / 16000, out = new Int16Array(Math.floor(length / ratio)), all = new Float32Array(length), at = 0;
    chunks.forEach(function (c) { all.set(c, at); at += c.length; });
    for (var i = 0; i < out.length; i++) {
      var s = Math.max(-1, Math.min(1, all[Math.floor(i * ratio)]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }
    var buf = new ArrayBuffer(44 + out.length * 2), v = new DataView(buf);
    function str(o, s) { for (var k = 0; k < s.length; k++) v.setUint8(o + k, s.charCodeAt(k)); }
    str(0, "RIFF"); v.setUint32(4, 36 + out.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 16000, true);
    v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, "data");
    v.setUint32(40, out.length * 2, true);
    new Int16Array(buf, 44).set(out);
    return new Blob([buf], { type: "audio/wav" });
  }

  function stopRecording(sendIt) {
    var r = recording;
    if (!r) return;
    recording = null;
    clearInterval(r.timer);
    r.node.disconnect(); r.source.disconnect();
    r.stream.getTracks().forEach(function (tr) { tr.stop(); });
    r.ctx.close();
    mic.setAttribute("aria-pressed", "false");
    mic.setAttribute("aria-label", "Записать голосовое");
    input.placeholder = r.placeholder;
    var seconds = Math.round((Date.now() - r.started) / 1000);
    if (!sendIt || seconds < 1) { setBusy(false); return; }
    showExamples(false);
    clearOptions();
    add({ who: "guest", text: "Голосовое сообщение, " + seconds + " с" });
    exchange(fetch("/chat/api/voice", {
      method: "POST",
      headers: { "Content-Type": "audio/wav", "X-Message-Id": newId() },
      credentials: "same-origin",
      body: wav(r.chunks, r.ctx.sampleRate)
    }));
  }

  function startRecording() {
    if (busy || recording) return;
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
      var source = ctx.createMediaStreamSource(stream), node = ctx.createScriptProcessor(4096, 1, 1);
      var r = { stream: stream, ctx: ctx, source: source, node: node, chunks: [], started: Date.now(),
                placeholder: input.placeholder };
      node.onaudioprocess = function (e) { r.chunks.push(new Float32Array(e.inputBuffer.getChannelData(0))); };
      source.connect(node); node.connect(ctx.destination);
      r.timer = setInterval(function () {
        var s = Math.round((Date.now() - r.started) / 1000);
        input.placeholder = "Говорите… " + s + " с из " + MAX_SECONDS + ". Нажмите микрофон, чтобы отправить";
        if (s >= MAX_SECONDS) stopRecording(true);
      }, 500);
      recording = r;
      busy = true; send.disabled = true;
      mic.setAttribute("aria-pressed", "true");
      mic.setAttribute("aria-label", "Остановить и отправить голосовое");
      input.placeholder = "Говорите… нажмите микрофон, чтобы отправить";
    }).catch(function () {
      add({ who: "note", text: "Нет доступа к микрофону. Разрешите его в браузере или напишите текстом." }, false);
    });
  }

  // --- фото еды: файл → /chat/api/photo, подпись из поля ввода. Фото нигде не сохраняется ---
  var clip = document.getElementById("clip");
  var photoFile = document.getElementById("photo-file");
  var PHOTO_MAX = 5 * 1024 * 1024;
  if (clip && photoFile) {
    clip.addEventListener("click", function () { if (!busy) photoFile.click(); });
    photoFile.addEventListener("change", function () {
      var file = photoFile.files && photoFile.files[0];
      photoFile.value = "";
      if (!file || busy) return;
      if (["image/jpeg", "image/png", "image/webp"].indexOf(file.type) < 0) {
        add({ who: "note", text: "Это не фото. Подходят JPG, PNG и WebP до 5 МБ." }, false);
        return;
      }
      if (file.size > PHOTO_MAX) {
        add({ who: "note", text: "Фото больше 5 МБ. Пришлите поменьше или напишите словами." }, false);
        return;
      }
      var caption = input.value.trim();
      showExamples(false);
      clearOptions();
      add({ who: "guest", text: caption ? "Фото: " + caption : "Фото" });
      input.value = "";
      updateCounter();
      exchange(fetch("/chat/api/photo", {
        method: "POST",
        headers: { "Content-Type": file.type, "X-Message-Id": newId(), "X-Caption": encodeURIComponent(caption) },
        credentials: "same-origin",
        body: file
      }));
    });
  }

  if (mic && window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia &&
      (window.AudioContext || window.webkitAudioContext)) {
    mic.hidden = false;
    mic.addEventListener("click", function () { if (recording) stopRecording(true); else startRecording(); });
  }

  function startOver() {
    if (busy) return;
    if (history.length > 1 && !window.confirm("Начать новый диалог? Текущий заказ сотрётся.")) return;
    setBusy(true);
    fetch("/chat/api/reset", { method: "POST", credentials: "same-origin" })
      .then(function (res) { return res.json(); })
      .then(function (data) { if (data.greeting) config.greeting = data.greeting; })
      .catch(function () { /* сессия всё равно сменится при следующем ответе */ })
      .then(function () {
        history = [];
        save();
        log.textContent = "";
        add({ who: "bot", text: config.greeting });
        showExamples(true);
        setBusy(false);
        input.focus();
      });
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); submit(input.value); });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(input.value); }
  });
  input.addEventListener("input", updateCounter);
  document.getElementById("reset").addEventListener("click", startOver);

  fetch("/chat/api/config").then(function (r) { return r.json(); }).then(function (data) {
    config = data;
    input.maxLength = data.max_length;
  }).catch(function () {
    config.greeting = "Здравствуйте! Напишите, что хотите, сколько вас и бюджет.";
  }).then(function () {
    renderChips();
    history = load();
    if (history.length) {
      history.forEach(function (item, i) {
        var last = i === history.length - 1;
        bubble(last ? item : { who: item.who, text: item.text, receipt: item.receipt, card: item.card, links: item.links });
      });
      showExamples(history.length <= 1);
      scrollDown(true);                            // история восстановлена: сразу к последним кнопкам
    } else {
      add({ who: "bot", text: config.greeting });
      showExamples(true);
    }
    orderFromMenu();
  });

  // Статус заказа (менеджер нажал кнопку в панели): уведомления приходят сами, без сообщения гостя.
  function pollUpdates() {
    if (document.hidden || busy) return;
    fetch("/chat/api/updates", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : { notices: [] }; })
      .then(function (data) {
        (data.notices || []).forEach(function (n) {
          if (n.options && n.options.length) clearOptions();
          add({ who: "bot", text: n.text, receipt: n.receipt || null, options: n.options || [] });
        });
      })
      .catch(function () { /* нет связи: спросим в следующий раз */ });
  }
  setInterval(pollUpdates, 6000);

  // Кнопка «Заказать» на сайте-меню ведёт сюда: /chat?dish=MK063.
  // Текст сообщения берём у сервера по id, а не из ссылки.
  function orderFromMenu() {
    var params = new URLSearchParams(location.search);
    var cartItems = params.get("cart");
    if (cartItems) {
      // корзина с сайта-меню: /chat?cart=MK068x1,MK091x2; текст с названиями строит сервер
      window.history.replaceState(null, "", location.pathname);
      if (!/^(MK\d{3}x\d{1,2})(,MK\d{3}x\d{1,2}){0,29}$/i.test(cartItems)) return;
      fetch("/chat/api/cart?items=" + encodeURIComponent(cartItems))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) { if (data && data.text) submit(data.text); })
        .catch(function () { /* корзина не прошла проверку: гость пишет сам */ });
      return;
    }
    var dish = params.get("dish");
    if (!dish) return;
    window.history.replaceState(null, "", location.pathname);
    if (!/^MK\d{3}$/i.test(dish)) return;
    fetch("/chat/api/dish/" + encodeURIComponent(dish))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) { if (data && data.text) submit(data.text); })
      .catch(function () { /* блюдо не нашлось: гость просто пишет сам */ });
  }
})();
