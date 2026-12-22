/* fintrack core: api, feedback, pickers, side panel (transaction + day view), command palette, routing.
   Views register themselves in App.views (see views.js). */
(function () {
  "use strict";
  const { inr, fdate, esc, MONTHS } = window.FT;
  const TOKEN = document.querySelector('meta[name="fin-token"]').content;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const App = window.App = { views: {}, state: { meta: null, period: null }, $, $$ };
  const store = App.store = {
    get(k, d) { try { return localStorage.getItem("fin." + k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem("fin." + k, v); } catch { /* private mode */ } },
  };
  App.KIND_LABEL = { expense: "Spending", income: "Income", investment: "Savings & investments",
                     transfer: "Moves between my accounts (ignored)", auto: "Either way (in = income, out = spending)" };
  App.KIND_ORDER = ["expense", "income", "investment", "auto", "transfer"];
  App.ICON_IDEAS = ["🐾", "🏋️", "🎮", "👶", "🎉", "🧹", "🚗", "📚", "💻", "🍺", "☕", "🍔", "🏖️", "🛠️", "🎁", "👗",
                    "💄", "🧘", "🏥", "📦", "🎵", "⚽", "🌱", "🙏", "👪", "🏍️", "🧾", "💼"];
  const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  App.longDate = iso => { const d = new Date(iso + "T00:00:00"); return `${WEEKDAYS[d.getDay()]}, ${fdate(iso)}`; };

  // ---------------------------------------------------------------- api + feedback
  App.api = async function (path, opts = {}) {
    const res = await fetch(path, {
      method: opts.method || (opts.body !== undefined ? "POST" : "GET"),
      headers: Object.assign({ "X-Fin-Token": TOKEN }, opts.raw ? {} : { "Content-Type": "application/json" }),
      body: opts.raw ? opts.body : opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  };
  const api = App.api;

  App.toast = function (msg, kind, opts = {}) {
    const t = document.createElement("div");
    t.className = "toast " + (kind || "");
    t.innerHTML = `<span>${esc(msg)}</span>`;
    if (opts.undo) {
      const b = document.createElement("button");
      b.className = "toast-btn"; b.textContent = "Undo";
      b.onclick = async () => {
        t.remove();
        try { await api("/api/undo", { body: {} }); App.toast("Undone", "ok"); await App.refreshMeta(); App.render(); App.panel.refresh(); }
        catch (e) { App.toast(e.message, "err"); }
      };
      t.appendChild(b);
    }
    const box = $("#toasts");
    box.appendChild(t);
    if (box.showPopover) {  // brings it to the front, where an open dialog would cover it otherwise
      if (box.matches(":popover-open")) box.hidePopover();
      box.showPopover();
    }
    const life = opts.undo ? 8000 : 3200;
    setTimeout(() => t.classList.add("out"), life);
    setTimeout(() => t.remove(), life + 500);
  };
  const toast = App.toast;
  App.changed = async function (msg, rerender = true) {
    toast(msg, "ok", { undo: true });
    await App.refreshMeta();
    if (rerender) App.render();
    App.panel.refresh();
  };

  // ---------------------------------------------------------------- categories helpers
  const cats = App.cats = () => App.state.meta.categories;
  App.accounts = () => App.state.meta.accounts || [];
  // the account's name, where it matters: with only one there is nothing to tell apart
  App.accountTag = key => App.accounts().length > 1 ? (App.accounts().find(a => a.key === key) || { name: key }).name + " · " : "";
  const catOf = App.catOf = name => cats().find(c => c.name === name) || { name, icon: "", kind: "expense" };
  App.icon = name => catOf(name).icon || "•";
  App.catLabel = name => `<span class="ci">${esc(App.icon(name))}</span>${esc(name)}`;
  App.remember = function (name) {
    const r = JSON.parse(store.get("recentCats", "[]")).filter(x => x !== name);
    r.unshift(name);
    store.set("recentCats", JSON.stringify(r.slice(0, 8)));
  };
  App.recents = () => JSON.parse(store.get("recentCats", "[]")).filter(n => cats().some(c => c.name === n)).slice(0, 6);

  /* The one category picker. opts: {title, subtitle, current, scope:{payee, default, count}, extras, onPick(cat, form)} */
  App.pickCategory = function (opts) {
    const dlg = $("#dialog");
    const chip = c => `<button type="button" class="cat-btn ${c.name === opts.current ? "on" : ""}" data-c="${esc(c.name)}">
      <span class="ci">${esc(c.icon || "•")}</span>${esc(c.name)}</button>`;
    const groups = App.KIND_ORDER.map(k => {
      const list = cats().filter(c => c.kind === k);
      return list.length ? `<div class="cat-group" data-group><div class="cat-group-h">${esc(App.KIND_LABEL[k])}</div>
        <div class="cat-grid">${list.map(chip).join("")}</div></div>` : "";
    }).join("");
    const rec = App.recents();
    dlg.innerHTML = `<form method="dialog" class="dlg">
      <div><h2>${esc(opts.title || "Choose a category")}</h2>${opts.subtitle ? `<p class="muted small">${opts.subtitle}</p>` : ""}</div>
      <input type="search" class="dlg-filter" placeholder="Type to find or create a category…" aria-label="Find a category">
      ${rec.length ? `<div class="cat-group" data-group data-recent><div class="cat-group-h">Recent</div><div class="cat-grid">${rec.map(n => chip(catOf(n))).join("")}</div></div>` : ""}
      <div class="cat-scroll">${groups}</div>
      <div class="create-row" hidden>
        <button type="button" class="btn primary create-go">＋ Create</button>
        <label class="select"><span class="sr">Type</span><select class="create-kind">${App.KIND_ORDER.map(k =>
          `<option value="${k}">${esc(App.KIND_LABEL[k])}</option>`).join("")}</select></label>
        <input class="create-icon" maxlength="4" aria-label="Icon" value="${App.ICON_IDEAS[Math.floor(Math.random() * App.ICON_IDEAS.length)]}">
      </div>
      ${opts.scope ? `<fieldset class="scope">
        <label><input type="radio" name="scope" value="payee" ${opts.scope.default !== "one" ? "checked" : ""}> Every payment to/from <b>${esc(opts.scope.payee)}</b>, past and future</label>
        <label><input type="radio" name="scope" value="one" ${opts.scope.default === "one" ? "checked" : ""}> Only ${opts.scope.count > 1 ? "these " + opts.scope.count + " transactions" : "this transaction"}</label></fieldset>` : ""}
      ${opts.extras || ""}
      <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button></div></form>`;
    const filter = $(".dlg-filter", dlg), createRow = $(".create-row", dlg);
    const choose = async name => {
      const form = { scope: ($("input[name=scope]:checked", dlg) || {}).value || "one", dlg };
      try { await opts.onPick(name, form); App.remember(name); dlg.close(); }
      catch (e) { toast(e.message, "err"); }
    };
    const update = () => {
      const q = filter.value.trim().toLowerCase();
      $$(".cat-btn", dlg).forEach(b => b.hidden = q && !b.dataset.c.toLowerCase().includes(q));
      $$("[data-group]", dlg).forEach(g => g.hidden = !$$(".cat-btn", g).some(b => !b.hidden) || (q && g.hasAttribute("data-recent")));
      createRow.hidden = !q || cats().some(c => c.name.toLowerCase() === q);
      $(".create-go", dlg).textContent = `＋ Create “${filter.value.trim()}”`;
    };
    filter.addEventListener("input", update);
    filter.addEventListener("keydown", e => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const first = $$(".cat-scroll .cat-btn", dlg).find(b => !b.hidden);
      if (first && filter.value.trim()) first.click(); else if (!createRow.hidden) $(".create-go", dlg).click();
    });
    $$(".cat-btn", dlg).forEach(b => b.onclick = () => choose(b.dataset.c));
    $(".create-go", dlg).onclick = async () => {
      const name = filter.value.trim();
      try {
        await api("/api/categories/create", { body: { name, kind: $(".create-kind", dlg).value, icon: $(".create-icon", dlg).value } });
        await App.refreshMeta();
        toast(`Created “${name}”`, "ok");
        await choose(name);
      } catch (e) { toast(e.message, "err"); }
    };
    if (!dlg.open) dlg.showModal();
    filter.focus();
    return dlg;
  };

  App.confirmDialog = function (title, bodyHtml, okLabel, onOk, danger) {
    const dlg = $("#dialog");
    dlg.innerHTML = `<form method="dialog" class="dlg"><h2>${esc(title)}</h2><div>${bodyHtml}</div>
      <div class="dlg-actions"><button type="button" class="btn" data-close>Cancel</button>
      <button class="btn ${danger ? "danger" : "primary"}" value="ok" id="dlg-ok">${esc(okLabel)}</button></div></form>`;
    $("#dlg-ok", dlg).onclick = async e => {
      e.preventDefault();
      try { await onOk(dlg); dlg.close(); } catch (err) { toast(err.message, "err"); }
    };
    if (!dlg.open) dlg.showModal();
    const first = $("input, select", dlg);
    if (first) first.focus();
    return dlg;
  };

  // ---------------------------------------------------------------- periods + range picker
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const addDays = (s, n) => { const d = new Date(s + "T00:00:00"); d.setDate(d.getDate() + n); return iso(d); };
  App.addDays = addDays;
  App.presets = function () {
    const m = App.state.meta, end = m.data.end, start = m.data.start;
    const [y, mo] = end.split("-").map(Number);
    const ym = (yy, mm) => `${yy}-${String(mm).padStart(2, "0")}`;
    const prev = mo > 1 ? ym(y, mo - 1) : ym(y - 1, 12);
    const fyStart = mo >= 4 ? y : y - 1;
    const back = months => { const d = new Date(end + "T00:00:00"); d.setMonth(d.getMonth() - months); d.setDate(d.getDate() + 1); return iso(d) < start ? start : iso(d); };
    return [
      ["Latest month", ym(y, mo)], ["Month before", prev], ["Last 30 days", `${addDays(end, -29)}..${end}`],
      ["Last 90 days", `${addDays(end, -89)}..${end}`], ["Last 6 months", `${back(6)}..${end}`],
      ["Last 12 months", `${back(12)}..${end}`], ["This financial year", `FY${fyStart}-${String((fyStart + 1) % 100).padStart(2, "0")}`],
      ["Last financial year", `FY${fyStart - 1}-${String(fyStart % 100).padStart(2, "0")}`], ["This year", String(y)],
      ["All time", `${start}..${end}`],
    ];
  };
  App.specLabel = function (spec) {
    if (!spec) return "All time";
    const m = App.state.meta;
    const all = [...m.periods.months, ...m.periods.quarters, ...m.periods.fys, ...m.periods.years];
    const hit = all.find(p => p.spec === spec);
    if (hit) return hit.label;
    const preset = App.presets().find(p => p[1] === spec);
    if (preset) return preset[0];
    const r = spec.split("..");
    if (r.length === 2) return `${fdate(r[0], r[0].slice(0, 4) !== r[1].slice(0, 4))} – ${fdate(r[1])}`;
    return spec;
  };
  /* A button showing the period; opens presets, month/quarter/FY lists and a custom from–to. */
  /* Buttons are plain HTML in a template string; one document-level listener finds their handler by id,
     so a click works the moment the button exists. */
  const ranges = new Map();
  App.rangeButton = function (spec, onChange, opts = {}) {
    const id = "rb" + Math.random().toString(36).slice(2, 10);
    ranges.set(id, { spec, onChange, opts });
    if (ranges.size > 60) ranges.delete(ranges.keys().next().value);
    return `<button type="button" class="btn range-btn" data-range="${id}" data-spec="${esc(spec || "")}" aria-haspopup="dialog">📅 ${esc(App.specLabel(spec))} <span class="caret">▾</span></button>`;
  };
  document.addEventListener("click", e => {
    const b = e.target.closest && e.target.closest(".range-btn[data-range]");
    const h = b && ranges.get(b.dataset.range);
    if (h) App.openRange(b, h.spec, h.onChange, h.opts);
  });
  let closeRange = null;
  // detachedOnly: after a re-render, close a picker only if its button was replaced
  App.closePopovers = detachedOnly => { if (closeRange && (!detachedOnly || !closeRange.anchor.isConnected)) closeRange(false); };
  App.openRange = function (anchor, spec, onChange, opts) {
    if (closeRange) {  // a second click on the same button closes it
      const same = closeRange.anchor === anchor;
      closeRange(false);
      if (same) return;
    }
    const m = App.state.meta;
    const r = (spec || "").split("..");
    const pop = document.createElement("div");
    pop.className = "pop range-pop";
    pop.setAttribute("role", "dialog");
    const sel = (label, items) => `<label class="field"><span>${label}</span><select data-pick><option value="">—</option>${items.map(i =>
      `<option value="${esc(i.spec)}" ${i.spec === spec ? "selected" : ""}>${esc(i.label)}</option>`).join("")}</select></label>`;
    const presets = (opts.allowAll ? [["All time", ""]] : []).concat(App.presets().filter(p => !(opts.allowAll && p[0] === "All time")));
    const hit = presets.some(p => p[1] === (spec || ""));
    pop.innerHTML = `<div class="range-cols">
        <div class="presets" role="listbox" aria-label="Quick ranges">${presets.map(p => `<button type="button" role="option" class="preset ${p[1] === (spec || "") ? "on" : ""}"
          aria-selected="${p[1] === (spec || "")}" data-spec="${esc(p[1])}"><span class="check">✓</span>${esc(p[0])}</button>`).join("")}</div>
        <div class="range-right">${sel("Month", m.periods.months)}${sel("Quarter", m.periods.quarters)}${sel("Financial year", m.periods.fys)}${sel("Calendar year", m.periods.years)}</div></div>
      <div class="range-foot"><div class="field"><span>Custom range${!hit && r.length === 2 ? " (current)" : ""}</span><div class="custom-range">
          <input type="date" id="rg-from" min="${m.data.start}" max="${m.data.end}" value="${r.length === 2 ? r[0] : ""}" aria-label="From">
          <span>to</span><input type="date" id="rg-to" min="${m.data.start}" max="${m.data.end}" value="${r.length === 2 ? r[1] : ""}" aria-label="To">
          <button type="button" class="btn primary" id="rg-apply">Apply</button></div></div>
        <p class="muted small">Your statements cover ${fdate(m.data.start)} – ${fdate(m.data.end)}.</p></div>`;
    document.body.appendChild(pop);
    const box = anchor.getBoundingClientRect();
    const w = Math.min(600, window.innerWidth - 16);
    pop.style.width = w + "px";
    pop.style.left = Math.max(8, Math.min(box.left, window.innerWidth - w - 8)) + window.scrollX + "px";
    pop.style.top = box.bottom + 6 + window.scrollY + "px";
    const done = (refocus = true) => {
      pop.remove();
      document.removeEventListener("mousedown", outside);
      document.removeEventListener("keydown", onKey, true);
      closeRange = null;
      if (refocus && anchor.isConnected) anchor.focus();
    };
    done.anchor = anchor;
    closeRange = done;
    const pick = s => { done(); onChange(s); };
    $$(".preset", pop).forEach(b => b.onclick = () => pick(b.dataset.spec));
    $$("[data-pick]", pop).forEach(s => s.onchange = () => s.value && pick(s.value));
    $("#rg-apply", pop).onclick = () => {
      const a = $("#rg-from", pop).value, b = $("#rg-to", pop).value;
      if (!a || !b) return toast("Pick both dates", "err");
      pick(a <= b ? `${a}..${b}` : `${b}..${a}`);
    };
    $$("#rg-from, #rg-to", pop).forEach(i => i.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("#rg-apply", pop).click(); } }));
    const outside = e => { if (!pop.contains(e.target) && !anchor.contains(e.target)) done(false); };
    const onKey = e => {
      if (e.key === "Escape") { e.stopPropagation(); done(); return; }
      const rows = $$(".preset", pop), i = rows.indexOf(document.activeElement);
      if (i >= 0 && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        e.preventDefault();
        rows[Math.max(0, Math.min(rows.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)))].focus();
      }
    };
    setTimeout(() => { document.addEventListener("mousedown", outside); document.addEventListener("keydown", onKey, true); });
    ($(".preset.on", pop) || $(".preset", pop)).focus();
  };

  // ---------------------------------------------------------------- side panel: transaction + day view
  const panel = App.panel = { stack: [], seq: 0 };
  panel.open = function (view) {
    if (!panel.stack.length) panel.returnTo = document.activeElement;
    panel.stack.push(view);
    panel.show(true);
  };
  panel.replace = function (view) { panel.stack[panel.stack.length - 1] = view; panel.show(); };
  panel.close = function () {
    if (!panel.stack.length) return;
    panel.stack = [];
    panel.seq++;  // a refresh still loading must not paint into (or re-open) the closed panel
    const el = $("#drawer");
    el.classList.remove("open");
    el.setAttribute("aria-hidden", "true");
    el.inert = true;
    $$(".tx.peek").forEach(r => r.classList.remove("peek"));
    if (panel.returnTo && panel.returnTo.isConnected) panel.returnTo.focus();
  };
  panel.back = function () { panel.stack.pop(); if (panel.stack.length) panel.show(true); else panel.close(); };
  panel.refresh = function () { if (panel.stack.length) panel.show(); };
  panel.show = async function (moveFocus) {
    const v = panel.stack[panel.stack.length - 1];
    const seq = ++panel.seq;
    const el = $("#drawer");
    el.inert = false;
    el.classList.add("open");
    el.setAttribute("aria-hidden", "false");
    const body = $("#drawer-body");
    $("#drawer-back").hidden = panel.stack.length < 2;
    body.classList.add("loading");
    try {
      // fetch first, then paint: the old content stays (dimmed) instead of flashing a skeleton
      const paint = v.type === "txn" ? await loadTxn(v) : await loadDay(v);
      if (seq !== panel.seq) return;
      paint(body);
      body.classList.remove("loading");
      if (moveFocus) el.focus({ preventScroll: true });
      if (v.type === "txn") $$(".tx").forEach(r => r.classList.toggle("peek", r.dataset.id === v.id));
    } catch (e) {
      if (seq === panel.seq) { body.classList.remove("loading"); body.innerHTML = `<p class="bad">${esc(e.message)}</p>`; }
    }
  };
  App.openTxn = id => panel.open({ type: "txn", id });
  App.openDay = (date, opts = {}) => panel.open({ type: "day", date, around: opts.around ?? +store.get("around", "0"), highlight: opts.highlight });

  async function loadTxn(v) {
    const t = await api("/api/transaction?id=" + encodeURIComponent(v.id));
    return body => paintTxn(body, t);
  }
  function paintTxn(body, t) {
    $("#drawer-title").textContent = "Transaction";
    const usual = t.payee_stats.median_out;
    const unusual = t.amount < 0 && usual && -t.amount >= 3 * usual && -t.amount - usual >= 1000;
    const tagChips = (t.tags ? t.tags.split(";") : []).filter(Boolean);
    // dates show a year only when it differs from this transaction's; the same-payee list says what each payment was
    const mini = (list, what) => list.length ? `<ul class="mini-list">${list.map(r => `<li><button class="link plain" data-open="${r.id}">
        <span>${fdate(r.date, r.date.slice(0, 4) !== t.date.slice(0, 4))}</span><span class="narr">${esc(what(r))}</span>
        <span class="${r.amount > 0 ? "good" : ""}">${inr(r.amount, r.amount > 0)}</span></button></li>`).join("")}</ul>` : `<p class="muted small">None.</p>`;
    body.innerHTML = `
      <div class="tx-hero"><div class="tx-hero-amt ${t.amount > 0 ? "in" : ""}">${inr(t.amount, t.amount > 0)}</div>
        <div class="tx-hero-payee">${t.payee_key ? `<button class="link plain" id="pn-payee">${esc(t.payee)}</button>` : esc(t.payee)}</div>
        <div class="muted"><button class="link" id="pn-day">${esc(App.longDate(t.date))}</button></div>
        ${unusual ? `<div class="badge warn">about ${Math.round(-t.amount / usual)}× what you usually pay them (₹${Math.round(usual).toLocaleString("en-IN")})</div>` : ""}</div>
      <div class="pn-row"><span class="muted">Category</span><button class="pill src-${esc(t.source)}" id="pn-cat">${App.catLabel(t.category)}</button></div>
      <label class="field"><span>Note</span><input id="pn-note" maxlength="200" value="${esc(t.note || "")}" placeholder="Add a note (Enter to save)"></label>
      <div class="field"><span>Tags <span class="muted">— trips, events, reimbursements…</span></span>
        <div class="tag-edit" id="pn-tags">${tagChips.map(x => `<span class="tag">#${esc(x)}<button type="button" data-untag="${esc(x)}" aria-label="Remove tag">✕</button></span>`).join("")}
          <input id="pn-tag-in" list="tag-options" placeholder="+ tag" aria-label="Add a tag"></div></div>
      <div class="pn-actions"><button class="btn" id="pn-viewday">📅 View day</button>
        ${t.payee_key ? `<button class="btn" id="pn-all">All from ${esc(t.payee)}</button>` : ""}
        <button class="btn" id="pn-same">Same amount</button><button class="btn" id="pn-rule">Make a rule…</button></div>
      <dl class="facts">
        <dt>Bank description</dt><dd class="mono">${esc(t.narration)}</dd>
        ${t.balance === null ? "" : `<dt>Balance after</dt><dd>${inr(t.balance)}</dd>`}
        <dt>Channel</dt><dd>${esc(t.channel)}</dd>
        ${t.ref_no ? `<dt>Reference</dt><dd class="mono">${esc(t.ref_no)}</dd>` : ""}
        <dt>Account</dt><dd>${esc((App.accounts().find(a => a.key === t.account) || { name: t.account }).name)}</dd>
        ${t.orig_name && t.orig_name !== t.payee ? `<dt>Bank's spelling</dt><dd>${esc(t.orig_name)}</dd>` : ""}
        <dt>Counts as</dt><dd>${esc({ expense: "spending", income: "income", investment: "investment", transfer: "a transfer between your accounts (ignored)" }[t.kind] || t.kind)}</dd>
        <dt>From statement</dt><dd class="small">${esc((t.source_file || "").split("/").pop())}</dd>
      </dl>
      ${t.payee_key ? `<h3 class="sub-h">${esc(t.payee)}: ${t.payee_stats.count} payment${t.payee_stats.count === 1 ? "" : "s"}${t.payee_stats.total_out ? ", " + inr(t.payee_stats.total_out) + " out" : ""}</h3>${mini(t.same_payee, r => r.note || r.narration)}` : ""}
      <h3 class="sub-h">Other transactions of ${inr(Math.abs(t.amount))}</h3>${mini(t.same_amount, r => r.payee)}`;
    $("#pn-day", body).onclick = $("#pn-viewday", body).onclick = () => App.openDay(t.date, { highlight: t.id });
    if ($("#pn-payee", body)) $("#pn-payee", body).onclick = () => { panel.close(); App.go("payee", { key: t.payee_key }); };
    if ($("#pn-all", body)) $("#pn-all", body).onclick = () => { panel.close(); App.go("transactions", { payee: t.payee_key }); };
    $("#pn-same", body).onclick = () => { panel.close(); App.go("transactions", { q: "₹" + Math.abs(t.amount) }); };
    $("#pn-rule", body).onclick = () => App.ruleDialog(t.payee.toUpperCase());
    $("#pn-cat", body).onclick = () => App.pickCategory({
      title: t.payee, subtitle: `${fdate(t.date)} · ${inr(t.amount, t.amount > 0)}`, current: t.category,
      scope: t.payee_key ? { payee: t.payee, default: "payee", count: 1 } : null,
      onPick: async (cat, form) => {
        const res = await api(`/api/transactions/${t.id}/category`, { body: { category: cat, scope: form.scope } });
        await App.changed(form.scope === "payee" ? `${t.payee} → ${cat} (${res.updated} transactions)` : `→ ${cat}`);
      },
    });
    const note = $("#pn-note", body);
    const saveNote = async () => {
      if (note.value.trim() === (t.note || "")) return;
      try { await api(`/api/transactions/${t.id}/note`, { body: { note: note.value } }); t.note = note.value.trim(); await App.changed("Note saved"); }
      catch (e) { toast(e.message, "err"); }
    };
    note.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); saveNote(); } });
    note.addEventListener("blur", saveNote);
    const tagIn = $("#pn-tag-in", body);
    App.fillTagOptions();
    tagIn.addEventListener("keydown", async e => {
      if ((e.key === "Enter" || e.key === ",") && tagIn.value.trim()) {
        e.preventDefault();
        try { await api("/api/tags", { body: { ids: [t.id], add: [tagIn.value.trim()] } }); await App.changed(`Tagged #${tagIn.value.trim().replace(/^#/, "")}`); }
        catch (err) { toast(err.message, "err"); }
      }
    });
    $$("[data-untag]", body).forEach(b => b.onclick = async () => {
      try { await api("/api/tags", { body: { ids: [t.id], remove: [b.dataset.untag] } }); await App.changed("Tag removed"); }
      catch (e) { toast(e.message, "err"); }
    });
    $$("[data-open]", body).forEach(b => b.onclick = () => App.openTxn(b.dataset.open));
  }

  async function loadDay(v) {
    const d = await api(`/api/day?date=${v.date}&around=${v.around || 0}`);
    return body => paintDay(body, v, d);
  }
  function paintDay(body, v, d) {
    $("#drawer-title").textContent = v.around ? `${fdate(d.days[0].date, false)} – ${fdate(d.days[d.days.length - 1].date)}` : App.longDate(v.date);
    const totalIn = d.days.reduce((s, x) => s + x.money_in, 0), totalOut = d.days.reduce((s, x) => s + x.money_out, 0);
    const hl = new Set([].concat(v.highlight || []));  // one id (from a transaction) or the rows that matched your filters
    body.innerHTML = `
      <div class="day-nav"><button class="btn" id="dv-prev" ${d.prev_with_data ? "" : "disabled"} title="Earlier">‹</button>
        <div class="seg" role="group" aria-label="Days around">${[[0, "Day"], [1, "±1"], [3, "±3"], [7, "±7"]].map(([n, l]) =>
          `<button class="${(v.around || 0) === n ? "on" : ""}" data-around="${n}">${l}</button>`).join("")}</div>
        <button class="btn" id="dv-next" ${d.next_with_data ? "" : "disabled"} title="Later">›</button></div>
      <p class="muted small">${d.days.reduce((s, x) => s + x.count, 0)} transactions · ${totalIn ? `<span class="good">in ${inr(totalIn)}</span>` : "nothing in"} · out ${inr(totalOut)}${hl.size > 1 ? ` · <span class="hl-key">${hl.size} highlighted</span>` : ""}</p>
      ${d.days.map(day => `<section class="day-block ${day.date === v.date ? "focus" : ""}">
        <header><b>${esc(App.longDate(day.date))}</b><span class="muted small">${day.count ? (day.opening !== null ? `${inr(day.opening)} → ${inr(day.closing)}` : "") : "no transactions"}</span></header>
        ${day.rows.map(r => `<button class="day-row ${hl.has(r.id) ? "hl" : ""}" data-open="${r.id}">
          <span class="dr-main"><span class="dr-payee">${esc(r.payee)}</span><span class="muted small">${esc(App.accountTag(r.account))}${App.catLabel(r.category)}${r.note ? " · ✎ " + esc(r.note) : ""}</span></span>
          <span class="dr-amt"><span class="${r.amount > 0 ? "good" : ""}">${inr(r.amount, r.amount > 0)}</span>
          <span class="muted small">${r.balance === null ? "" : "bal " + inr(r.balance)}</span></span></button>`).join("")}
      </section>`).join("")}`;
    $$("[data-around]", body).forEach(b => b.onclick = () => { store.set("around", b.dataset.around); panel.replace({ ...v, around: +b.dataset.around }); });
    $("#dv-prev", body).onclick = () => d.prev_with_data && panel.replace({ ...v, date: d.prev_with_data, highlight: null });
    $("#dv-next", body).onclick = () => d.next_with_data && panel.replace({ ...v, date: d.next_with_data, highlight: null });
    $$("[data-open]", body).forEach(b => b.onclick = () => App.openTxn(b.dataset.open));
    const first = $(".day-row.hl", body);
    if (first) first.scrollIntoView({ block: "center" });
  }

  App.fillTagOptions = async function () {
    try {
      const { tags } = await api("/api/tags");
      $("#tag-options").innerHTML = tags.map(t => `<option value="${esc(t.tag)}">`).join("");
    } catch { /* optional */ }
  };

  App.ruleDialog = function (text) {
    const body = `<label class="field"><span>When the bank description contains</span><input id="rd-text" value="${esc(text || "")}" minlength="3"></label>
      <p class="muted small">Then pick the category. Your rules run before the built-in ones and apply to past and future statements.</p>`;
    App.confirmDialog("New rule", body, "Choose category…", async dlg => {
      const txt = $("#rd-text", dlg).value.trim();
      if (txt.length < 3) throw new Error("Use at least 3 characters.");
      setTimeout(() => App.pickCategory({
        title: `“${txt}” goes to…`, onPick: async cat => {
          const res = await api("/api/rules", { body: { text: txt, category: cat } });
          await App.changed(`Rule saved · ${res.matches} transactions match`);
        },
      }));
    });
  };

  // ---------------------------------------------------------------- command palette (Ctrl+K)
  const PAGES = [["overview", "◧", "Overview"], ["transactions", "≡", "Transactions"], ["calendar", "📅", "Calendar"],
                 ["review", "✓", "Review"], ["payees", "👥", "Payees"], ["people", "🤝", "People balances"],
                 ["categories", "🗂️", "Categories"], ["tags", "#", "Tags & trips"], ["ask", "?", "Ask"],
                 ["import", "⇪", "Import statements"], ["reports", "⎙", "Reports"], ["settings", "⚙", "Settings"]];
  App.palette = function () {
    const dlg = $("#dialog");
    dlg.innerHTML = `<div class="dlg palette"><input type="search" id="pal-in" placeholder="Search payees, categories, tags, dates (14 oct), amounts (₹1499)…" aria-label="Search everything" autocomplete="off" spellcheck="false">
      <div id="pal-res" class="pal-res" role="listbox"></div><p class="muted small">↑↓ to move · Enter to open · Esc to close</p></div>`;
    if (!dlg.open) dlg.showModal();
    const input = $("#pal-in", dlg), res = $("#pal-res", dlg);
    let items = [], idx = 0, timer;
    const paint = () => {
      res.innerHTML = items.length ? items.map((it, i) => (it.head ? `<div class="pal-h">${esc(it.head)}</div>` : "")
        + `<button class="pal-item ${i === idx ? "on" : ""}" data-i="${i}" role="option"><span class="pal-ico">${esc(it.icon)}</span>
           <span class="pal-label">${esc(it.label)}</span><span class="muted small">${esc(it.hint || "")}</span></button>`).join("")
        : `<p class="muted small">No matches.</p>`;
      $$(".pal-item", res).forEach(b => b.onclick = () => run(+b.dataset.i));
      const on = $(".pal-item.on", res);
      if (on) on.scrollIntoView({ block: "nearest" });
    };
    const run = i => { const it = items[i]; if (!it) return; dlg.close(); it.run(); };
    const local = q => PAGES.filter(p => !q || p[2].toLowerCase().includes(q)).map((p, i) => ({
      head: i === 0 ? "Go to" : "", icon: p[1], label: p[2], run: () => App.go(p[0]) }));
    const search = async () => {
      const q = input.value.trim();
      items = local(q.toLowerCase()).slice(0, q ? 4 : 12);
      if (q.length >= 2) {
        try {
          const r = await api("/api/search?q=" + encodeURIComponent(q));
          if (r.day) items.push({ head: "Date", icon: "📅", label: App.longDate(r.day), hint: "open the day", run: () => App.openDay(r.day) });
          r.payees.forEach((p, i) => items.push({ head: i ? "" : "Payees", icon: "👤", label: p.name, hint: `${p.count} txn · ${inr(p.total)}`, run: () => App.go("payee", { key: p.key }) }));
          r.categories.forEach((c, i) => items.push({ head: i ? "" : "Categories", icon: App.icon(c), label: c, run: () => App.go("category", { name: c }) }));
          r.tags.forEach((t, i) => items.push({ head: i ? "" : "Tags", icon: "#", label: t, run: () => App.go("transactions", { tag: t }) }));
          r.transactions.forEach((t, i) => items.push({ head: i ? "" : "Transactions", icon: t.amount > 0 ? "↘" : "↗", label: `${t.payee} · ${inr(t.amount, t.amount > 0)}`, hint: fdate(t.date), run: () => App.openTxn(t.id) }));
          items.push({ head: "Search", icon: "≡", label: `All transactions matching “${q}”`, run: () => App.go("transactions", { q }) });
        } catch { /* keep local results */ }
      }
      idx = 0; paint();
    };
    input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 160); });
    input.addEventListener("keydown", e => {
      if (e.key === "ArrowDown") { e.preventDefault(); idx = Math.min(idx + 1, items.length - 1); paint(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); idx = Math.max(idx - 1, 0); paint(); }
      else if (e.key === "Enter") { e.preventDefault(); run(idx); }
    });
    search();
    input.focus();
  };

  App.shortcutsHelp = function () {
    const rows = [["Ctrl + K", "Search everything / jump anywhere"], ["?", "This help"], ["Esc", "Close panel or dialog"],
                  ["/", "Focus the search box (Transactions, Payees)"], ["Enter", "Review: confirm the suggestion"],
                  ["1 – 6", "Review: pick a recent category"], ["S", "Review: skip"], ["← →", "Day panel: earlier / later day"]];
    App.confirmDialog("Keyboard shortcuts", `<table class="tbl">${rows.map(r => `<tr><td><kbd>${esc(r[0])}</kbd></td><td>${esc(r[1])}</td></tr>`).join("")}</table>`, "Got it", async () => {});
  };

  // ---------------------------------------------------------------- routing
  App.parseHash = function () {
    const [path, qs] = location.hash.replace(/^#\/?/, "").split("?");
    return { route: path || "overview", params: Object.fromEntries(new URLSearchParams(qs || "")) };
  };
  App.go = function (route, params = {}) {
    const clean = Object.fromEntries(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ""));
    const qs = new URLSearchParams(clean).toString();
    const next = "#/" + route + (qs ? "?" + qs : "");
    if (location.hash === next) App.render(); else location.hash = next;
  };
  /* Views fetch their data first and only then replace the page, so the old page stays put (dimmed)
     while loading instead of flashing a skeleton. App.seq lets a slow, superseded render bail out:
     views call App.stale(seq) after each await. */
  App.seq = 0;
  App.stale = seq => seq !== App.seq;
  App.render = async function () {
    const { route, params } = App.parseHash();
    const seq = ++App.seq;
    const navKey = { payee: "payees", people: "payees", category: "categories" }[route] || route;
    $$("[data-nav]").forEach(a => a.classList.toggle("active", a.dataset.nav === navKey ||
      (a.dataset.nav === "more" && !$(`.tabbar [data-nav="${navKey}"]`) && navKey !== "overview")));
    const main = $("#main");
    const view = App.views[route] ? route : "overview";
    if (main.dataset.view !== view) { App.onKey = null; window.scrollTo(0, 0); App.closePopovers(); }
    if (!main.children.length) main.innerHTML = `<div class="skeleton"></div>`;
    main.setAttribute("aria-busy", "true");
    const dim = setTimeout(() => main.classList.add("loading"), 120);
    try {
      await App.views[view](main, params, seq);
      if (!App.stale(seq)) { main.dataset.view = view; App.closePopovers(true); }
    } catch (e) {
      if (!App.stale(seq)) {
        main.dataset.view = "error";
        main.innerHTML = `<div class="empty"><h2>Something went wrong</h2><p>${esc(e.message)}</p>
          <button class="btn" id="err-retry">Try again</button></div>`;
        $("#err-retry").onclick = () => App.render();
      }
    } finally {
      clearTimeout(dim);
      if (!App.stale(seq)) { main.classList.remove("loading"); main.removeAttribute("aria-busy"); }
    }
  };
  App.refreshMeta = async function () {
    App.state.meta = await api("/api/meta");
    const n = App.state.meta.review_count;
    $$("[data-badge=review]").forEach(b => { b.textContent = n > 99 ? "99+" : n; b.hidden = !n; });
    const ai = App.state.meta.ai, dot = $("#ai-dot");
    const label = { ready: "Local AI ready", sleeping: "Local AI sleeping (wakes when needed)", broken: "Ollama install incomplete",
                    missing: "Ollama not installed", "no-model": "Model not downloaded", disabled: "Local AI off", error: "Local AI error",
                    recorded: "Recorded AI answers" }[ai.state] || ai.state;
    dot.className = "ai-dot " + (["ready", "sleeping", "recorded"].includes(ai.state) ? "ok" : "warn");
    dot.title = label + " · " + ai.model;
    $("#ai-label").textContent = label;
    App.renderViews();
  };
  App.renderViews = async function () {
    try {
      const { views } = await api("/api/views");
      const box = $("#saved-views");
      box.innerHTML = views.length ? `<div class="nav-h">Saved views</div>` + views.map(v =>
        `<div class="saved-view"><a href="#/transactions?${esc(new URLSearchParams(v.params).toString())}"><span class="ico">★</span><span>${esc(v.name)}</span></a>
          <button type="button" class="sv-del" data-id="${esc(v.id)}" aria-label="Delete saved view ${esc(v.name)}" title="Delete">✕</button></div>`).join("") : "";
      $$(".sv-del", box).forEach(b => b.onclick = async () => {
        try { await api("/api/views/delete", { body: { id: b.dataset.id } }); toast("Saved view deleted", "ok"); App.renderViews(); }
        catch (e) { toast(e.message, "err"); }
      });
      App.savedViews = views;
    } catch { /* optional */ }
  };

  function applyTheme(t) {
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
    else delete document.documentElement.dataset.theme;
    $("#theme").textContent = { light: "☀", dark: "☾" }[t] || "◐";
    $("#theme").title = "Theme: " + (t || "system");
  }

  App.boot = async function () {
    let theme = store.get("theme", "");
    applyTheme(theme);
    $("#theme").onclick = () => { theme = { "": "light", light: "dark", dark: "" }[theme]; store.set("theme", theme); applyTheme(theme); };
    $("#dialog").addEventListener("click", e => { if (e.target.closest("[data-close]")) $("#dialog").close(); });
    $("#drawer").inert = true;
    $("#drawer-close").onclick = panel.close;
    $("#drawer-back").onclick = panel.back;
    $$("[data-palette]").forEach(b => b.onclick = App.palette);
    document.addEventListener("keydown", e => {
      const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName);
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); App.palette(); return; }
      if (e.key === "Escape" && !$("#dialog").open && panel.stack.length) { panel.close(); return; }
      if (typing || $("#dialog").open) return;
      if (e.key === "?") { App.shortcutsHelp(); return; }
      if (panel.stack.length && panel.stack[panel.stack.length - 1].type === "day") {
        if (e.key === "ArrowLeft") $("#dv-prev")?.click();
        if (e.key === "ArrowRight") $("#dv-next")?.click();
      }
      if (e.key === "/" && App.parseHash().route !== "review") {
        const s = $("#main input[type=search]");
        if (s) { e.preventDefault(); s.focus(); }
      }
      if (App.onKey) App.onKey(e);
    });
    App.state.period = store.get("period", null);
    try { await App.refreshMeta(); } catch (e) {
      $("#main").innerHTML = `<div class="empty"><h2>Can't reach fintrack</h2><p>${esc(e.message)}</p></div>`;
      return;
    }
    const demo = App.state.meta.demo;
    if (demo) {
      document.body.classList.add("demo");
      $("#demo-bar").innerHTML = `<b>Live demo with made-up data.</b> Read-only: look at everything, change nothing. <a href="${esc(demo.source)}" target="_blank" rel="noopener">Code on GitHub</a>`;
      $("#demo-bar").hidden = false;
    }
    window.addEventListener("hashchange", () => App.render());
    let rt;
    window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { if (["overview", "calendar", "payee", "category"].includes(App.parseHash().route)) App.render(); }, 250); });
    if (!location.hash) location.hash = App.state.meta.count ? "#/overview" : "#/import";
    else App.render();
  };
  void MONTHS;
})();
