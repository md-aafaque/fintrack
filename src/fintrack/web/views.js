/* fintrack screens. Each view renders into <main> and registers in App.views. */
(function () {
  "use strict";
  const { inr, compact, fdate, esc, pct } = window.FT;
  const App = window.App, { api, toast, $, $$ } = App;
  const V = App.views;

  function noData(main) {
    main.innerHTML = `<div class="empty hero-empty"><div class="empty-icon">₹</div><h2>No statements yet</h2>
      <p>Import your bank statements (Excel, CSV or PDF) to see where your money goes.</p>
      <button class="btn primary" id="go-import">Import statements</button></div>`;
    $("#go-import").onclick = () => App.go("import");
  }
  const has = () => App.state.meta.count > 0;
  const head = (title, tools = "", sub = "") =>
    `<div class="page-head"><div><h1>${title}</h1>${sub ? `<div class="muted small">${sub}</div>` : ""}</div><div class="page-tools">${tools}</div></div>`;

  // ================================================================ overview
  V.overview = async function (main, params, seq) {
    if (!has()) return noData(main);
    let spec = params.period || App.state.period || App.state.meta.default_period;
    const load = s => Promise.all([
      api("/api/overview?period=" + encodeURIComponent(s)),
      api("/api/alerts?period=" + encodeURIComponent(s)).catch(() => ({ alerts: [] })),
      api("/api/upcoming?days=31").catch(() => null)]);
    let data, al, up;
    try { [data, al, up] = await load(spec); } catch (e) {
      if (params.period || spec === App.state.meta.default_period) throw e;
      spec = App.state.meta.default_period;  // a remembered period that has no data any more
      [data, al, up] = await load(spec);
    }
    if (App.stale(seq)) return;
    App.state.period = spec; App.store.set("period", spec);
    main.innerHTML = head("Overview", `${App.rangeButton(spec, s => App.go("overview", { period: s }))}
        <button class="btn" id="ov-pdf" title="Save this period as a PDF">PDF</button>`) + `<div id="ov-body"></div>`;
    $("#ov-pdf").onclick = () => App.go("reports", { period: spec });
    window.renderOverview($("#ov-body"), data, { interactive: true, go: App.go, periodSpec: spec, openTxn: App.openTxn });
    const showUp = up && data.period.end >= up.as_of && (up.items.length || up.series.length > 1);
    const parts = [alertsCard(al.alerts), showUp ? upcomingCard(up) : ""].filter(Boolean);
    if (parts.length) {
      const extra = document.createElement("div");
      extra.className = "grid ov-extra" + (parts.length === 2 ? " g-2" : "");
      extra.innerHTML = parts.join("");
      ($(".ov-notes", main) || $(".kpis", main)).insertAdjacentElement("afterend", extra);
      wireAlerts(extra, al.alerts);
      if (showUp) wireUpcoming(extra, up);
    }
  };

  const ALERT_ICON = { duplicate: "⚠️", unusual: "📈", new_payee: "🆕", price_change: "🏷️" };
  function alertsCard(list) {
    if (!list.length) return "";
    return `<section class="card"><header class="card-head"><h2>Things to check · ${list.length}</h2><span class="muted small">possible double charges, unusual amounts, price changes</span></header>
      <ul class="alerts">${list.slice(0, 6).map(a => `<li class="alert sev-${a.severity}"><span class="al-ico" aria-hidden="true">${ALERT_ICON[a.type] || "•"}</span>
        <button class="link plain al-main" data-al="${a.id}"><b>${esc(a.title)}</b><span class="muted small">${esc(a.detail)}</span></button>
        <button class="link small al-ok" data-dismiss="${a.id}" title="Hide this - it's fine">Looks fine</button></li>`).join("")}</ul>
      ${list.length > 6 ? `<p class="muted small">${list.length - 6} more; mark these as fine to see the rest.</p>` : ""}</section>`;
  }
  function wireAlerts(root, list) {
    $$("[data-al]", root).forEach(b => b.onclick = () => {
      const a = list.find(x => x.id === b.dataset.al);
      if (a.ids.length > 1) App.openDay(a.date, { around: 3, highlight: a.ids }); else App.openTxn(a.ids[0]);
    });
    $$("[data-dismiss]", root).forEach(b => b.onclick = async () => {
      try { await api("/api/alerts/dismiss", { body: { id: b.dataset.dismiss } }); await App.changed("Marked as fine"); }
      catch (e) { toast(e.message, "err"); }
    });
  }
  function upcomingCard(up) {
    const items = up.items.slice(0, 7);
    return `<section class="card"><header class="card-head"><h2>Coming up</h2><span class="muted small">next 31 days after ${fdate(up.as_of)}</span></header>
      ${items.length ? `<ul class="mini-list">${items.map(i => `<li><span>${fdate(i.date, false)}</span><span class="narr">${esc(App.icon(i.category))} ${esc(i.name)}
          <span class="muted small">${esc(i.cadence)}${i.variable ? ", varies" : ""}</span></span>
        <span class="${i.direction === "in" ? "good" : ""}">${i.direction === "in" ? "+" : "−"}${inr(i.amount)}</span></li>`).join("")}</ul>`
        : `<p class="muted">No regular payments expected in the next month.</p>`}
      ${up.items.length > items.length ? `<p class="muted small">${up.items.length - items.length} more expected.</p>` : ""}
      ${up.series.length > 1 ? `<h3 class="sub-h">Projected balance <span class="muted">(estimate)</span></h3><div id="up-chart"></div>
        <p class="muted small up-sum">${[up.month_end && `About <b>${inr(up.month_end.balance)}</b> on ${fdate(up.month_end.date, false)}`,
          up.lowest && `lowest point ${inr(up.lowest.balance)} around ${fdate(up.lowest.date, false)}`].filter(Boolean).join(" · ")}${up.month_end || up.lowest ? ". " : ""}
        Assumes the regular payments above plus ~${inr(up.daily_spend)}/day of everyday spending (your 90-day average).</p>` : ""}</section>`;
  }
  function wireUpcoming(root, up) {
    const el = $("#up-chart", root);
    if (el) FT.line(el, up.series.map(s => ({ date: s.date, value: s.balance })), { height: 150, dashed: true, name: "Projected balance", label: "Projected balance" });
  }

  // A re-render recreates a page's search box: keep what was typed meanwhile, and the caret.
  function liveInput(sel) {
    const el = $(sel);
    return el && document.activeElement === el ? { value: el.value, a: el.selectionStart, b: el.selectionEnd } : null;
  }
  function restoreInput(sel, live, current) {
    const el = $(sel);
    if (!el || !live) return;
    el.value = live.value;
    el.focus();
    el.setSelectionRange(live.a, live.b);
    if (live.value.trim() !== current) el.dispatchEvent(new Event("input"));
  }

  // ================================================================ transactions
  const FILTER_KEYS = ["q", "period", "category", "payee", "account", "dir", "channel", "tag", "min", "max", "sort"];
  const CHANNELS = ["UPI", "CARD", "ATM", "NEFT", "IMPS", "RTGS", "NACH", "BILLPAY", "INTEREST", "CHARGES", "CHEQUE", "SWEEP", "TRANSFER", "CASH", "OTHER"];
  const SORTS = { date_desc: "Newest first", date_asc: "Oldest first", amount_desc: "Largest first", amount_asc: "Smallest first" };
  const TX = { f: {}, selected: new Map(), offset: 0, payeeName: "" };
  const txQs = (f, extra = {}) => new URLSearchParams({ ...Object.fromEntries(Object.entries(f).filter(([, v]) => v)), ...extra });
  const txGo = changes => App.go("transactions", { ...TX.f, ...changes });
  const isFiltered = f => FILTER_KEYS.some(k => f[k] && k !== "sort" && k !== "period");

  /* The page frame (search box, filters, selection bar) is built once and kept while you refine the
     filters; only the chips, summary and list are repainted. So typing is never interrupted. */
  V.transactions = async function (main, params, seq) {
    if (!has()) return noData(main);
    const f = Object.fromEntries(FILTER_KEYS.map(k => [k, params[k] || ""]));
    const data = await api("/api/transactions?" + txQs(f, { offset: 0, limit: 100 }));
    if (App.stale(seq)) return;
    TX.f = f;
    TX.payeeName = f.payee ? (data.rows.find(r => r.payee_key === f.payee) || {}).payee || "" : "";
    if (!(main.dataset.view === "transactions" && $("#tx-list"))) buildTxFrame(main);
    syncTxFilters();
    paintTxResults(data, true);
  };

  function buildTxFrame(main) {
    main.innerHTML = head("Transactions", `<div class="seg" role="group" aria-label="View"><button class="on" aria-pressed="true">List</button><button id="to-cal" aria-pressed="false">Calendar</button></div>
        <button class="btn" id="tx-save" title="Save these filters as a view in the sidebar">★ Save view</button>
        <button class="btn" id="tx-export" title="Download what's shown as a spreadsheet">Export CSV</button>`) + `
      <div class="filters">
        <input type="search" id="tx-q" placeholder="Search… try  swiggy >500   #goa   1499   cat:food" aria-label="Search transactions" autocomplete="off" spellcheck="false">
        <span id="tx-range" class="range-slot"></span>
        <label class="select"><span class="sr">Category</span><select id="tx-cat"></select></label>
        <button class="btn" id="tx-more-f" aria-haspopup="dialog">Filters</button>
      </div>
      <div class="chips" id="tx-chips"></div>
      <section id="tx-summary" class="card tx-summary-card" hidden></section>
      <div id="tx-list" class="tx-list"></div>
      <div class="center"><button class="btn" id="tx-more" hidden>Load more</button></div>
      <div class="selbar" id="selbar" hidden><span id="sel-n"></span>
        <button class="btn primary" id="sel-cat">Set category…</button><button class="btn" id="sel-tag">Add tag…</button>
        <button class="btn" id="sel-all">Select all shown</button><button class="btn" id="sel-clear">Clear</button></div>`;
    $("#to-cal").onclick = () => App.go("calendar", /^\d{4}-\d{2}$/.test(TX.f.period) ? { month: TX.f.period } : {});
    let timer;
    const q = $("#tx-q");
    q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => txGo({ q: q.value.trim() }), 350); });
    q.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); clearTimeout(timer); txGo({ q: q.value.trim() }); } });
    $("#tx-cat").onchange = e => txGo({ category: e.target.value });
    $("#tx-more-f").onclick = () => moreFilters(TX.f, txGo);
    $("#tx-export").onclick = exportCsv;
    $("#tx-save").onclick = saveView;
    $("#sel-clear").onclick = () => { TX.selected.clear(); syncSel(); };
    $("#sel-all").onclick = () => { $$("#tx-list .tx").forEach(r => TX.selected.set(r.dataset.id, r._row)); syncSel(); };
    $("#sel-cat").onclick = bulkCategory;
    $("#sel-tag").onclick = bulkTag;
    $("#tx-more").onclick = async () => {
      const b = $("#tx-more");
      b.disabled = true;
      try { paintTxResults(await api("/api/transactions?" + txQs(TX.f, { offset: TX.offset, limit: 200 })), false); }
      catch (e) { toast(e.message, "err"); }
      b.disabled = false;
    };
  }

  const CHIP_TEXT = {
    q: v => `“${v}”`, period: v => "📅 " + App.specLabel(v), category: v => `${App.icon(v)} ${v}`, payee: () => "👤 " + (TX.payeeName || "One payee"),
    dir: v => v === "in" ? "Money in" : "Money out", channel: v => "via " + v, tag: v => "#" + v,
    account: v => "🏦 " + (App.accounts().find(a => a.key === v) || { name: v }).name,
    min: v => "≥ " + inr(+v), max: v => "≤ " + inr(+v), sort: v => "↕ " + SORTS[v],
  };
  function syncTxFilters() {
    const f = TX.f, q = $("#tx-q");
    if (document.activeElement !== q) q.value = f.q;
    const rb = $("#tx-range .range-btn");  // keep the button (and an open picker) unless the range changed
    if (!rb || rb.dataset.spec !== (f.period || "")) $("#tx-range").innerHTML = App.rangeButton(f.period, s => txGo({ period: s }), { allowAll: true });
    $("#tx-cat").innerHTML = `<option value="">All categories</option>` + App.cats().map(c =>
      `<option value="${esc(c.name)}" ${c.name === f.category ? "selected" : ""}>${esc(c.icon)} ${esc(c.name)}</option>`).join("");
    const n = ["account", "dir", "channel", "tag", "min", "max", "sort"].filter(k => f[k]).length;
    $("#tx-more-f").textContent = n ? `Filters · ${n}` : "Filters";
    $("#tx-more-f").classList.toggle("on", n > 0);
    const active = FILTER_KEYS.filter(k => f[k]);
    const chips = $("#tx-chips");
    chips.innerHTML = active.map(k => `<button class="chip on" data-rm="${k}" title="Remove this filter">${esc(CHIP_TEXT[k](f[k]))}<span class="x" aria-hidden="true">✕</span></button>`).join("")
      + (active.length > 1 ? `<button class="chip" id="tx-clear-all">Clear all</button>` : "");
    $$("[data-rm]", chips).forEach(b => b.onclick = () => txGo({ [b.dataset.rm]: "" }));
    if ($("#tx-clear-all")) $("#tx-clear-all").onclick = () => App.go("transactions");
    $("#tx-list").classList.toggle("filtered", isFiltered(f));
  }

  function paintTxResults(data, first) {
    const f = TX.f, list = $("#tx-list");
    if (first) {
      TX.selected.clear();
      TX.offset = 0;
      paintTxSummary(data);
      const narrowed = isFiltered(f) || f.period;
      list.innerHTML = data.total ? "" : `<div class="empty"><p>No transactions match${narrowed ? " these filters" : ""}.</p>
        ${narrowed ? `<button class="btn" id="tx-reset">Clear filters</button>` : ""}</div>`;
      if ($("#tx-reset")) $("#tx-reset").onclick = () => App.go("transactions");
      list.dataset.last = "";
    }
    const byDay = !f.sort || f.sort.startsWith("date");
    let lastDate = list.dataset.last;
    const frag = document.createDocumentFragment();
    for (const r of data.rows) {
      if (byDay && r.date !== lastDate) {
        const h = document.createElement("div");
        h.className = "tx-day";
        h.innerHTML = `<span>${esc(App.longDate(r.date))}</span><button class="link small" data-day="${r.date}">View whole day →</button>`;
        $("[data-day]", h).onclick = () => {
          // show the full day, with the rows that matched your filters highlighted
          const ids = isFiltered(TX.f) ? $$("#tx-list .tx").filter(x => x._row.date === r.date).map(x => x.dataset.id) : null;
          App.openDay(r.date, { highlight: ids });
        };
        frag.appendChild(h);
        lastDate = r.date;
      }
      frag.appendChild(txRow(r, byDay));
    }
    list.dataset.last = lastDate;
    list.appendChild(frag);
    TX.offset += data.rows.length;
    const left = data.total - TX.offset;
    $("#tx-more").hidden = left <= 0;
    $("#tx-more").textContent = `Load more (${left.toLocaleString("en-IN")} left)`;
    syncSel();
  }

  function paintTxSummary(data) {
    const f = TX.f, box = $("#tx-summary"), s = data.summary;
    box.hidden = !(isFiltered(f) || f.period) || !s.count;
    if (box.hidden) return;
    const stat = (label, value) => `<div><span class="muted small">${label}</span><b>${value}</b></div>`;
    const months = data.monthly.length;
    const perMonth = months >= 2 ? data.monthly.reduce((t, m) => t + m.out, 0) / months : null;
    const sameYear = s.first && s.first.slice(0, 4) === s.last.slice(0, 4);
    box.innerHTML = `<div class="sum-stats">
        ${stat("Transactions", s.count.toLocaleString("en-IN"))}
        ${s.money_out ? stat("Money out", inr(s.money_out)) : ""}
        ${s.money_in ? stat("Money in", `<span class="good">${inr(s.money_in)}</span>`) : ""}
        ${s.money_in && s.money_out ? stat("Net", `<span class="${s.net >= 0 ? "good" : ""}">${inr(s.net, true)}</span>`) : ""}
        ${perMonth ? stat("Out per month", inr(perMonth)) : ""}
        ${s.median_out ? stat("Typical payment", inr(s.median_out)) : ""}
        ${s.biggest ? `<div><span class="muted small">Largest</span><button class="link" id="sum-big">${inr(s.biggest.amount)} · ${esc(s.biggest.payee)}</button></div>` : ""}
        ${s.first ? stat(s.days === 1 ? "Date" : `Across ${s.days} days`, s.first === s.last ? fdate(s.first) : `${fdate(s.first, !sameYear)} – ${fdate(s.last)}`) : ""}</div>
      ${months >= 2 ? `<div class="sum-chart"><div class="legend" id="tx-legend"></div><div id="tx-chart"></div></div>` : ""}`;
    if (s.biggest) $("#sum-big").onclick = () => App.openTxn(s.biggest.id);
    if (months >= 2) {
      const hasIn = data.monthly.some(m => m.in > 0), hasOut = data.monthly.some(m => m.out > 0);
      const series = [hasOut && { key: "out", name: "Money out", cls: "s2" }, hasIn && { key: "in", name: "Money in", cls: "s1" }].filter(Boolean);
      $("#tx-legend").innerHTML = (series.length > 1 ? series.map(x => `<span><i class="sw ${x.cls}"></i>${x.name}</span>`).join("") : `<span>${series[0].name}</span>`)
        + `<span class="muted">per month · click a month to narrow to it</span>`;
      const md = data.monthly.slice(-24).map(m => ({ label: m.label, short: m.short, year: m.month.slice(0, 4), month: m.month, values: { out: m.out, in: m.in } }));
      FT.columns($("#tx-chart"), md, series, { height: 160, label: "Filtered transactions per month", onClick: d => txGo({ period: d.month }) });
    }
  }

  function txRow(r, byDay) {
    const f = TX.f;
    const row = document.createElement("div");
    row.className = "tx";
    row.dataset.id = r.id;
    row._row = r;
    const tags = (r.tags || "").split(";").filter(Boolean);
    row.innerHTML = `<label class="tx-check"><input type="checkbox" aria-label="Select ${esc(r.payee)} ${inr(r.amount)}"></label>
      <button class="tx-main link plain" data-txn><span class="tx-payee">${esc(r.payee)}${byDay ? "" : ` <span class="muted small">· ${fdate(r.date)}</span>`}</span>
        <span class="tx-narr">${tags.map(t => `<span class="tag sm">#${esc(t)}</span>`).join("")}${r.note ? `<span class="note">✎ ${esc(r.note)}</span> · ` : ""}${f.account ? "" : esc(App.accountTag(r.account))}${esc(r.narration)}</span></button>
      <button class="pill src-${esc(r.source)}" title="Change category">${App.catLabel(r.category)}</button>
      <button class="tx-amt link plain ${r.amount > 0 ? "in" : ""}" data-txn tabindex="-1">${inr(r.amount, r.amount > 0)}</button>`;
    $("input", row).onchange = e => { if (e.target.checked) TX.selected.set(r.id, r); else TX.selected.delete(r.id); syncSel(); };
    $$("[data-txn]", row).forEach(b => b.onclick = () => App.openTxn(r.id));
    $(".pill", row).onclick = () => App.pickCategory({
      title: r.payee, subtitle: `${fdate(r.date)} · ${inr(r.amount, r.amount > 0)} · ${esc(r.narration)}`, current: r.category,
      scope: r.payee_key ? { payee: r.payee, default: "payee", count: 1 } : null,
      onPick: async (cat, form) => {
        const res = await api(`/api/transactions/${r.id}/category`, { body: { category: cat, scope: form.scope } });
        await App.changed(form.scope === "payee" ? `${r.payee} → ${cat} (${res.updated} transactions)` : `→ ${cat}`);
      },
    });
    return row;
  }

  function syncSel() {
    const sel = [...TX.selected.values()];
    $("#selbar").hidden = !sel.length;
    const out = sel.reduce((s, r) => s + (r.amount < 0 ? -r.amount : 0), 0), inn = sel.reduce((s, r) => s + (r.amount > 0 ? r.amount : 0), 0);
    $("#sel-n").innerHTML = `<b>${sel.length} selected</b>${out ? ` · out ${inr(out)}` : ""}${inn ? ` · in ${inr(inn)}` : ""}`;
    $$("#tx-list .tx").forEach(r => {
      const on = TX.selected.has(r.dataset.id);
      r.classList.toggle("sel", on);
      $("input", r).checked = on;
    });
  }

  function bulkCategory() {
    const rows = [...TX.selected.values()];
    const payees = new Set(rows.map(r => r.payee_key).filter(Boolean));
    App.pickCategory({
      title: `Category for ${rows.length} transactions`, subtitle: `${payees.size} payee${payees.size === 1 ? "" : "s"} involved`,
      scope: { payee: payees.size === 1 ? rows[0].payee : `these ${payees.size} payees`, default: "one", count: rows.length },
      onPick: async (cat, form) => {
        const res = await api("/api/transactions/bulk", { body: { ids: [...TX.selected.keys()], category: cat, scope: form.scope } });
        await App.changed(`${res.updated} transactions → ${cat}`);
      },
    });
  }

  function bulkTag() {
    App.fillTagOptions();
    App.confirmDialog(`Tag ${TX.selected.size} transactions`,
      `<label class="field"><span>Tag</span><input id="bt-tag" list="tag-options" placeholder="e.g. Goa trip, Diwali 2026, reimbursable" maxlength="30"></label>
       <p class="muted small">Tags cut across categories, so you can total a trip, an event or expenses to claim back. See them all under Tags &amp; trips.</p>`, "Add tag", async dlg => {
        const tag = $("#bt-tag", dlg).value.trim().replace(/^#/, "");
        if (!tag) throw new Error("Type a tag.");
        await api("/api/tags", { body: { ids: [...TX.selected.keys()], add: [tag] } });
        await App.changed(`Tagged ${TX.selected.size} as #${tag}`);
      });
  }

  async function exportCsv() {
    try {
      const data = await api("/api/transactions?" + txQs(TX.f, { all: 1 }));
      const cols = ["date", "payee", "category", "amount", "balance", "note", "tags", "channel", "ref_no", "narration", "account"];
      // quote everything that could break a cell, and defuse spreadsheet formulas (=, +, -, @ at the start)
      const cell = v => {
        let s = v === null || v === undefined ? "" : String(v);
        if (typeof v === "string" && /^[=+\-@]/.test(s)) s = "'" + s;
        return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
      };
      const csv = "﻿" + [cols.join(","), ...data.rows.map(r => cols.map(c => cell(r[c])).join(","))].join("\r\n");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
      a.download = `fintrack transactions ${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast(`Exported ${data.rows.length.toLocaleString("en-IN")} transactions`, "ok");
    } catch (e) { toast(e.message, "err"); }
  }

  function saveView() {
    const f = TX.f;
    const guess = [f.q && `“${f.q}”`, f.category, f.tag && "#" + f.tag, f.dir === "in" ? "money in" : f.dir === "out" ? "money out" : "",
                   f.min && "over ₹" + f.min, f.max && "under ₹" + f.max, f.payee && TX.payeeName, f.period && App.specLabel(f.period)].filter(Boolean).join(" · ");
    App.confirmDialog("Save this view",
      `<label class="field"><span>Name</span><input id="sv-name" value="${esc(guess.slice(0, 40))}" placeholder="e.g. Food delivery over ₹500" maxlength="40"></label>
       <p class="muted small">Saved views appear in the sidebar, so you can come back to these exact filters with one click.</p>`, "Save", async dlg => {
        const params = Object.fromEntries(Object.entries(f).filter(([, v]) => v));
        await api("/api/views", { body: { name: $("#sv-name", dlg).value, params } });
        await App.renderViews();
        toast("View saved", "ok");
      });
  }

  async function moreFilters(f, go) {
    const { tags } = await api("/api/tags");
    const body = `<div class="filter-grid">
      <div class="field"><span>Direction</span><div class="seg" id="mf-dir" role="group">${[["", "All"], ["out", "Money out"], ["in", "Money in"]].map(([v, l]) =>
        `<button type="button" class="${f.dir === v ? "on" : ""}" data-v="${v}" aria-pressed="${f.dir === v}">${l}</button>`).join("")}</div></div>
      <div class="field"><span>Amount (₹)</span><div class="custom-range"><input type="number" id="mf-min" min="0" placeholder="min" value="${esc(f.min)}" aria-label="Minimum amount">
        <span>to</span><input type="number" id="mf-max" min="0" placeholder="max" value="${esc(f.max)}" aria-label="Maximum amount"></div></div>
      ${App.accounts().length > 1 ? `<label class="field"><span>Account</span><select id="mf-acct"><option value="">All accounts</option>${App.accounts().map(a =>
        `<option value="${esc(a.key)}" ${f.account === a.key ? "selected" : ""}>${esc(a.name)}</option>`).join("")}</select></label>` : ""}
      <label class="field"><span>Paid by</span><select id="mf-ch"><option value="">Any method</option>${CHANNELS.map(c => `<option ${f.channel === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
      <label class="field"><span>Tag</span><select id="mf-tag"><option value="">Any tag</option>${tags.map(t => `<option ${f.tag.toLowerCase() === t.tag.toLowerCase() ? "selected" : ""}>${esc(t.tag)}</option>`).join("")}</select></label>
      <label class="field"><span>Sort</span><select id="mf-sort">${Object.entries(SORTS).map(([k, l]) => `<option value="${k}" ${(f.sort || "date_desc") === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      </div><p class="muted small">Tip: you can type these straight into the search box too: <code>&gt;500</code> <code>&lt;=2k</code> <code>#goa</code> <code>cat:food</code>, or a bare number to match an amount or a reference number.</p>`;
    let dir = f.dir;
    const dlg = App.confirmDialog("Filters", body, "Apply", async d => {
      go({ dir, account: $("#mf-acct", d) ? $("#mf-acct", d).value : "", min: $("#mf-min", d).value, max: $("#mf-max", d).value, channel: $("#mf-ch", d).value,
           tag: $("#mf-tag", d).value, sort: $("#mf-sort", d).value === "date_desc" ? "" : $("#mf-sort", d).value });
    });
    $$("#mf-dir button", dlg).forEach(b => b.onclick = () => {
      dir = b.dataset.v;
      $$("#mf-dir button", dlg).forEach(x => { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); });
    });
  }

  // ================================================================ calendar
  V.calendar = async function (main, params, seq) {
    if (!has()) return noData(main);
    const c = await api("/api/calendar?month=" + encodeURIComponent(params.month || App.state.meta.data.end.slice(0, 7)));
    if (App.stale(seq)) return;
    const [y, m] = c.month.split("-").map(Number);
    const prev = m > 1 ? `${y}-${String(m - 1).padStart(2, "0")}` : `${y - 1}-12`;
    const next = m < 12 ? `${y}-${String(m + 1).padStart(2, "0")}` : `${y + 1}-01`;
    const canPrev = prev >= c.data_start.slice(0, 7), canNext = next <= c.data_end.slice(0, 7);
    const lead = (new Date(c.month + "-01T00:00:00").getDay() + 6) % 7;  // weeks start on Monday
    // one hue, light -> dark (flipped in dark mode by the tokens); the 90th-percentile day saturates
    const level = d => d.spend > 0 && c.scale ? 0.12 + 0.88 * Math.min(d.spend / c.scale, 1) : 0;
    const known = d => d.date >= c.data_start && d.date <= c.data_end;
    const cells = Array(lead).fill(`<div class="cal-cell blank" aria-hidden="true"></div>`).concat(c.days.map(d => {
      const h = level(d);
      if (!known(d)) return `<div class="cal-cell nodata" title="No statement for this day"><span class="cal-d">${+d.date.slice(8)}</span></div>`;
      return `<button class="cal-cell ${d.spend > 0 ? "" : "zero"} ${h > 0.6 ? "t1 t2" : h > 0.45 ? "t1" : ""}" data-day="${d.date}" style="--h:${h.toFixed(3)}"
        aria-label="${esc(App.longDate(d.date))}: spent ${inr(d.spend)}${d.income ? ", money in " + inr(d.income) : ""}, ${d.count} transactions">
        <span class="cal-d">${+d.date.slice(8)}</span>${d.spend > 0 ? `<span class="cal-v">${compact(d.spend)}</span>` : ""}
        ${d.income > 0 ? `<span class="cal-in" aria-hidden="true">+${compact(d.income)}</span>` : ""}</button>`;
    })).join("");
    const covered = c.days.filter(known);
    const noSpend = covered.filter(d => d.spend === 0).length;
    const peak = covered.reduce((a, d) => (d.spend > (a ? a.spend : 0) ? d : a), null);
    main.innerHTML = head("Calendar", `<div class="seg" role="group" aria-label="View"><button id="to-list" aria-pressed="false">List</button><button class="on" aria-pressed="true">Calendar</button></div>`) + `
      <section class="card cal-card"><div class="cal-head"><button class="btn" id="cal-prev" ${canPrev ? "" : "disabled"} aria-label="Previous month">‹</button>
          <h2>${esc(c.label)}</h2><button class="btn" id="cal-next" ${canNext ? "" : "disabled"} aria-label="Next month">›</button></div>
        <div class="cal-stats"><span>Spent <b>${inr(c.total_spend)}</b></span><span>Money in <b class="good">${inr(c.total_income)}</b></span>
          <span>No-spend days <b>${noSpend}</b> of ${covered.length}</span>
          ${peak && peak.spend > 0 ? `<span>Biggest day <button class="link" data-day="${peak.date}">${fdate(peak.date, false)} · ${inr(peak.spend)}</button></span>` : ""}</div>
        <div class="cal-grid">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map(d => `<div class="cal-wd" aria-hidden="true">${d}</div>`).join("")}${cells}</div>
        <div class="cal-legend"><span class="muted small">Less</span>${[0.12, 0.34, 0.56, 0.78, 1].map(h => `<i style="--h:${h}"></i>`).join("")}<span class="muted small">More spending</span>
          <span class="small"><span class="good">+₹</span> <span class="muted">money in · click any day to open it</span></span></div></section>
      <section class="card"><h2>Average spend by weekday</h2><p class="card-sub">${esc(c.label)}: which days of the week cost you most.</p><div id="cal-wd"></div></section>`;
    $("#to-list").onclick = () => App.go("transactions", { period: c.month });
    $("#cal-prev").onclick = () => canPrev && App.go("calendar", { month: prev });
    $("#cal-next").onclick = () => canNext && App.go("calendar", { month: next });
    $$("[data-day]", main).forEach(b => b.onclick = () => App.openDay(b.dataset.day));
    $$(".cal-cell[data-day]", main).forEach(b => {
      const d = c.days.find(x => x.date === b.dataset.day);
      b.addEventListener("mousemove", e => FT.showTip(`<div class="tip-title">${esc(App.longDate(d.date))}</div>
        <div class="tip-row">Spent<b>${inr(d.spend)}</b></div>${d.income ? `<div class="tip-row">Money in<b>${inr(d.income)}</b></div>` : ""}
        <div class="tip-row">Transactions<b>${d.count}</b></div>`, e.clientX, e.clientY));
      b.addEventListener("mouseleave", FT.hideTip);
    });
    FT.rankedBars($("#cal-wd"), c.by_weekday.map(w => ({ label: w.day, value: w.avg,
      tip: `<div class="tip-title">${w.day}</div><div class="tip-row">Average spend<b>${inr(w.avg)}</b></div>` })));
    App.onKey = e => {
      if (App.panel.stack.length) return;
      if (e.key === "ArrowLeft" && canPrev) App.go("calendar", { month: prev });
      if (e.key === "ArrowRight" && canNext) App.go("calendar", { month: next });
    };
  };

  // ================================================================ review
  V.review = async function (main, params, seq) {
    if (!has()) return noData(main);
    const { items } = await api("/api/review?limit=60");
    if (App.stale(seq)) return;
    let i = 0;
    const show = () => {
      if (i >= items.length) {
        main.innerHTML = head("Review") + `<div class="empty"><div class="empty-icon">✓</div>
          <h2>All caught up</h2><p>Every payee worth checking has a confirmed category.</p>
          <div class="row-btns center-btns"><button class="btn primary" id="rv-done">See overview</button><button class="btn" id="rv-dup">Check for duplicate payees</button></div></div>`;
        $("#rv-done").onclick = () => App.go("overview");
        $("#rv-dup").onclick = () => App.go("payees");
        App.refreshMeta();
        return;
      }
      const it = items[i];
      const src = { llm: "suggested by the local AI", heuristic: "looks like a person's name", none: "not categorised yet" }[it.source] || it.source;
      const quick = [...new Set([...App.recents(), "Food & Dining", "Groceries", "Shopping", "People", "Transport"])]
        .filter(n => n !== it.category && App.cats().some(c => c.name === n)).slice(0, 6);
      main.innerHTML = head("Review", `<span class="muted">${i + 1} of ${items.length}</span>`) + `
        <div class="progress"><div style="width:${i / items.length * 100}%"></div></div>
        <section class="card review-card">
          <div class="rv-top"><div><h2 class="rv-name"><button class="link plain" id="rv-payee">${esc(it.name)}</button></h2>
            <div class="muted">${it.count} transaction${it.count === 1 ? "" : "s"} · out ${inr(it.out)}${it.in ? ` · in ${inr(it.in)}` : ""}</div></div>
            <div class="rv-guess"><div class="muted small">${esc(src)}</div><div class="pill big">${App.catLabel(it.category)}</div></div></div>
          <ul class="samples">${it.samples.map(s => `<li><span>${fdate(s.date)}</span><span class="narr">${esc(s.narration)}</span>
            <span class="${s.amount > 0 ? "good" : ""}">${inr(s.amount, s.amount > 0)}</span></li>`).join("")}</ul>
          <div class="rv-actions"><button class="btn primary" id="rv-ok">${esc(App.icon(it.category))} Yes, ${esc(it.category)} <kbd>Enter</kbd></button>
            ${quick.map((n, k) => `<button class="btn" data-quick="${esc(n)}">${esc(App.icon(n))} ${esc(n)} <kbd>${k + 1}</kbd></button>`).join("")}
            <button class="btn" id="rv-other">Something else… <kbd>/</kbd></button>
            <button class="btn ghost" id="rv-skip">Skip <kbd>S</kbd></button></div>
        </section>
        <p class="muted small center">Your answer applies to all of this payee's transactions, including future statements.</p>`;
      const choose = async cat => {
        try {
          await api("/api/payees/label", { body: { key: it.key, category: cat } });
          App.remember(cat);
          toast(`${it.name} → ${cat}`, "ok", { undo: true });
          i++; show();
        } catch (e) { toast(e.message, "err"); }
      };
      $("#rv-ok").onclick = () => choose(it.category);
      $("#rv-payee").onclick = () => App.go("payee", { key: it.key });
      $$("[data-quick]", main).forEach(b => b.onclick = () => choose(b.dataset.quick));
      $("#rv-other").onclick = () => App.pickCategory({ title: it.name, current: it.category, onPick: async cat => { await choose(cat); } });
      $("#rv-skip").onclick = () => { i++; show(); };
    };
    App.onKey = e => {
      if (e.key === "Enter" && $("#rv-ok")) { e.preventDefault(); $("#rv-ok").click(); }
      else if ((e.key === "s" || e.key === "S") && $("#rv-skip")) $("#rv-skip").click();
      else if (e.key === "/" && $("#rv-other")) { e.preventDefault(); $("#rv-other").click(); }
      else if (/^[1-6]$/.test(e.key)) { const b = $$("[data-quick]")[+e.key - 1]; if (b) b.click(); }
    };
    show();
  };

  // ================================================================ payees, people, duplicates
  V.people = (main, params, seq) => V.payees(main, { ...params, tab: "people" }, seq);
  const payeesHead = tab => head("Payees &amp; people", `<div class="seg" role="group" aria-label="Show">
      <button class="${tab === "all" ? "on" : ""}" data-tab="all" aria-pressed="${tab === "all"}">All payees</button>
      <button class="${tab === "people" ? "on" : ""}" data-tab="people" aria-pressed="${tab === "people"}">People balances</button></div>`);
  V.payees = async function (main, params, seq) {
    if (!has()) return noData(main);
    const tab = params.tab || "all", sort = params.sort || "money", q = params.q || "";
    if (tab === "people") {
      const { people } = await api("/api/people");
      if (App.stale(seq)) return;
      main.innerHTML = payeesHead(tab) + `<div id="py-body"></div>`;
      $$("[data-tab]", main).forEach(b => b.onclick = () => App.go(b.dataset.tab === "people" ? "people" : "payees"));
      return peopleTab($("#py-body"), params, people);
    }
    const [list, dups] = await Promise.all([api(`/api/payees?sort=${sort}&q=${encodeURIComponent(q)}`),
                                            q ? { groups: [] } : api("/api/payees/duplicates")]);
    if (App.stale(seq)) return;
    const live = liveInput("#py-q");
    main.innerHTML = payeesHead(tab) + `<div id="dups"></div>
      <div class="filters"><input type="search" id="py-q" placeholder="Search payees (any spelling)" value="${esc(q)}" aria-label="Search payees" autocomplete="off" spellcheck="false">
        <div class="seg" role="group" aria-label="Sort"><button class="${sort === "money" ? "on" : ""}" data-sort="money">Most money</button><button class="${sort === "name" ? "on" : ""}" data-sort="name">A–Z</button></div></div>
      <div id="py-list" class="tx-list"></div>
      <div class="selbar" id="py-bar" hidden><span id="py-n"></span><button class="btn primary" id="py-merge">Merge into one payee…</button><button class="btn" id="py-clear">Clear</button></div>`;
    $$("[data-tab]", main).forEach(b => b.onclick = () => App.go(b.dataset.tab === "people" ? "people" : "payees"));
    let t;
    $("#py-q").addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => App.go("payees", { q: $("#py-q").value.trim(), sort }), 350); });
    restoreInput("#py-q", live, q);
    $$("[data-sort]", main).forEach(b => b.onclick = () => App.go("payees", { q, sort: b.dataset.sort }));
    const sel = new Map();
    const sync = () => { $("#py-bar").hidden = sel.size < 1; $("#py-n").textContent = `${sel.size} selected`; $("#py-merge").disabled = sel.size < 2; };
    $("#py-clear").onclick = () => { sel.clear(); $$("#py-list input").forEach(c => c.checked = false); sync(); };
    $("#py-merge").onclick = () => mergeDialog([...sel.values()]);
    renderDups($("#dups"), dups.groups);
    $("#py-list").innerHTML = list.payees.length ? "" : `<div class="empty"><p>No payees match.</p></div>`;
    for (const p of list.payees) {
      const row = document.createElement("div");
      row.className = "tx py";
      row.innerHTML = `<label class="tx-check"><input type="checkbox" aria-label="Select ${esc(p.name)}"></label>
        <button class="tx-main link plain"><span class="tx-payee">${esc(p.name)}${p.variants > 1 ? ` <span class="badge">${p.variants} spellings</span>` : ""}</span>
          <span class="tx-narr">${p.count} transaction${p.count === 1 ? "" : "s"} · last ${fdate(p.last)}</span></button>
        <button class="pill src-${esc(p.source)}" title="Change category">${App.catLabel(p.category)}</button>
        <div class="tx-amt">${p.out ? inr(-p.out) : ""}${p.in ? `<div class="good small">${inr(p.in, true)}</div>` : ""}</div>`;
      $("input", row).onchange = e => { if (e.target.checked) sel.set(p.key, p); else sel.delete(p.key); sync(); };
      $(".tx-main", row).onclick = () => App.go("payee", { key: p.key });
      $(".pill", row).onclick = () => App.pickCategory({
        title: `Category for ${p.name}`, subtitle: "Applies to every payment to/from this payee, past and future.", current: p.category,
        onPick: async cat => { await api("/api/payees/label", { body: { key: p.key, category: cat } }); await App.changed(`${p.name} → ${cat}`); },
      });
      $("#py-list").appendChild(row);
    }
    if (list.total > list.payees.length) $("#py-list").insertAdjacentHTML("beforeend", `<div class="tx-day">Showing ${list.payees.length} of ${list.total}. Search to find the others.</div>`);
  };

  function peopleTab(body, params, people) {
    const both = params.both === "1";
    const list = both ? people.filter(p => p.both_ways) : people;
    const sent = list.reduce((s, p) => s + p.sent, 0), got = list.reduce((s, p) => s + p.received, 0);
    body.innerHTML = `<p class="muted">Money you've sent to and received from people (the <b>People</b> category): splits, loans, family support.
        Totals: sent ${inr(sent)}, received <span class="good">${inr(got)}</span>.</p>
      <div class="filters"><label class="toggle"><input type="checkbox" id="pp-both" ${both ? "checked" : ""}> Only people where money went both ways (splits, loans)</label></div>
      <div class="tx-list">${list.map(p => `<button class="tx people-row" data-key="${esc(p.key)}">
        <span class="tx-main"><span class="tx-payee">${esc(p.name)}</span><span class="tx-narr">${p.count} transaction${p.count === 1 ? "" : "s"} · last ${fdate(p.last)}</span></span>
        <span class="pp-col"><span class="muted small">Sent</span>${inr(p.sent)}</span>
        <span class="pp-col"><span class="muted small">Received</span><span class="${p.received ? "good" : "muted"}">${inr(p.received)}</span></span>
        ${Math.abs(p.net) < 1 ? `<span class="pp-col"><span class="muted small">Balance</span><b class="muted">Settled</b></span>`
          : `<span class="pp-col"><span class="muted small">${p.net > 0 ? "Net received" : "Net sent"}</span><b class="${p.net > 0 ? "good" : ""}">${inr(Math.abs(p.net))}</b></span>`}</button>`).join("")
        || `<div class="empty"><p>No one here yet. Payments to people land in the People category automatically.</p></div>`}</div>`;
    $("#pp-both").onchange = e => App.go("people", { both: e.target.checked ? "1" : "" });
    $$("[data-key]", body).forEach(b => b.onclick = () => App.go("payee", { key: b.dataset.key }));
  }

  function renderDups(box, groups) {
    if (!groups.length) { box.innerHTML = ""; return; }
    box.innerHTML = `<section class="card dup-card"><header class="card-head"><h2>Possible duplicates · ${groups.length}</h2>
        <span class="muted small">The bank (or the AI) may spell one person several ways. Merging keeps every transaction, and you can separate them again.</span></header>
      <div class="dup-list">${groups.slice(0, 8).map((g, gi) => `<div class="dup" data-g="${gi}">
        <div class="dup-why muted small">${esc(g.reason)}</div>
        ${g.members.map((m, mi) => `<label class="dup-m"><input type="radio" name="keep${gi}" value="${esc(m.key)}" ${mi === 0 ? "checked" : ""} title="Keep this name">
          <span class="dup-name">${esc(m.name)}</span><span class="muted small">${m.count} txn · ${inr(m.out + m.in)} · ${esc(App.icon(m.category))} ${esc(m.category)}</span></label>`).join("")}
        <div class="row-btns"><button class="btn primary" data-merge="${gi}">Merge (keep selected name)</button><button class="btn" data-nope="${gi}">Not the same</button></div></div>`).join("")}</div>
      ${groups.length > 8 ? `<p class="muted small">${groups.length - 8} more after these.</p>` : ""}</section>`;
    $$("[data-merge]", box).forEach(b => b.onclick = async () => {
      const g = groups[+b.dataset.merge];
      const into = $(`input[name=keep${b.dataset.merge}]:checked`, box).value;
      try {
        const res = await api("/api/payees/merge", { body: { keys: g.members.map(m => m.key), into } });
        await App.changed(`Merged ${g.members.length} into ${g.members.find(m => m.key === into).name} (${res.count} transactions)`);
      } catch (e) { toast(e.message, "err"); }
    });
    $$("[data-nope]", box).forEach(b => b.onclick = async () => {
      const g = groups[+b.dataset.nope];
      try { await api("/api/payees/not-duplicates", { body: { keys: g.members.map(m => m.key) } }); await App.changed("Got it, won't suggest these again"); }
      catch (e) { toast(e.message, "err"); }
    });
  }

  function mergeDialog(list) {
    const body = `<p class="muted small">All their transactions will count as one payee. The category you set for the kept payee applies to all.</p>
      <div class="cat-group-h">Keep which name?</div>${list.map((p, i) => `<label class="dup-m"><input type="radio" name="keep" value="${esc(p.key)}" ${i === 0 ? "checked" : ""}>
        <span class="dup-name">${esc(p.name)}</span><span class="muted small">${p.count} txn · ${esc(p.category)}</span></label>`).join("")}
      <label class="field"><span>…or call it</span><input id="mg-name" placeholder="optional new name"></label>`;
    App.confirmDialog(`Merge ${list.length} payees`, body, "Merge", async dlg => {
      const into = $("input[name=keep]:checked", dlg).value;
      const res = await api("/api/payees/merge", { body: { keys: list.map(p => p.key), into, name: $("#mg-name", dlg).value.trim() || null } });
      await App.changed(`Merged into one payee (${res.count} transactions)`);
    });
  }

  // ================================================================ payee page
  V.payee = async function (main, params, seq) {
    const p = await api("/api/payees/detail?key=" + encodeURIComponent(params.key || ""));
    if (App.stale(seq)) return;
    const pr = p.profile;
    main.innerHTML = `<button class="link back" id="pg-back">‹ Back</button>` + head(esc(p.name),
      `<button class="pill big" id="pg-cat" title="Change category">${App.catLabel(p.category)}</button><button class="btn" id="pg-rename">Rename</button><button class="btn" id="pg-rule">Make a rule…</button>`,
      `First seen ${fdate(pr.first)} · last ${fdate(pr.last)}`) + `
      <div class="kpis"><div class="kpi"><div class="kpi-label">Paid to them</div><div class="kpi-value">${inr(p.out)}</div><div class="kpi-delta muted">${p.count} transactions</div></div>
        <div class="kpi"><div class="kpi-label">Received from them</div><div class="kpi-value ${p.in ? "good" : ""}">${inr(p.in)}</div><div class="kpi-delta muted">${p.in && p.out ? "net " + inr(p.in - p.out, true) : "&nbsp;"}</div></div>
        <div class="kpi"><div class="kpi-label">Typical payment</div><div class="kpi-value">${pr.median_out ? inr(pr.median_out) : "–"}</div><div class="kpi-delta muted">${pr.biggest ? "largest " + inr(pr.biggest) : "&nbsp;"}</div></div>
        <div class="kpi"><div class="kpi-label">How often</div><div class="kpi-value">${pr.per_month}×</div><div class="kpi-delta muted">payments a month while active</div></div></div>
      <section class="card"><header class="card-head"><h2>By month</h2><button class="link" id="pg-all">All transactions →</button></header>
        ${p.in && p.out ? `<div class="legend"><span><i class="sw s2"></i>Paid</span><span><i class="sw s1"></i>Received</span></div>` : ""}<div id="pg-chart"></div></section>
      <div class="grid g-2"><section class="card"><header class="card-head"><h2>Recent transactions</h2></header>
          <ul class="mini-list">${p.transactions.slice(0, 12).map(t => `<li><button class="link plain" data-open="${t.id}"><span>${fdate(t.date)}</span>
            <span class="narr">${esc(t.narration)}</span><span class="${t.amount > 0 ? "good" : ""}">${inr(t.amount, t.amount > 0)}</span></button></li>`).join("")}</ul></section>
        <section class="card"><header class="card-head"><h2>Spellings</h2></header>
          ${p.variants.length > 1 ? `<ul class="variants">${p.variants.map(v => `<li><span>${esc(v.name)} <span class="muted small">· ${v.count} txn</span></span>
            ${v.merged ? `<button class="link" data-unmerge="${esc(v.key)}">Separate</button>` : `<span class="badge">main</span>`}</li>`).join("")}</ul>`
            : `<p class="muted">Just one spelling. If this person appears under another name, select both on the Payees screen and merge them.</p>`}</section></div>`;
    $("#pg-back").onclick = () => history.back();
    $("#pg-all").onclick = () => App.go("transactions", { payee: p.key });
    $("#pg-rule").onclick = () => App.ruleDialog(p.name.toUpperCase());
    $$("[data-open]", main).forEach(b => b.onclick = () => App.openTxn(b.dataset.open));
    $("#pg-cat").onclick = () => App.pickCategory({
      title: `Category for ${p.name}`, subtitle: "Applies to every payment to/from this payee, past and future.", current: p.category,
      onPick: async cat => { await api("/api/payees/label", { body: { key: p.key, category: cat } }); await App.changed(`${p.name} → ${cat}`); },
    });
    $("#pg-rename").onclick = () => App.confirmDialog("Rename payee", `<label class="field"><span>Name</span><input id="rn" value="${esc(p.name)}"></label>`, "Rename", async d => {
      await api("/api/payees/rename", { body: { key: p.key, name: $("#rn", d).value } }); await App.changed("Renamed");
    });
    $$("[data-unmerge]", main).forEach(b => b.onclick = async () => {
      try { await api("/api/payees/unmerge", { body: { key: b.dataset.unmerge } }); await App.changed("Separated"); } catch (e) { toast(e.message, "err"); }
    });
    const md = pr.monthly.slice(-24).map(m => ({ label: m.label, short: m.short, year: m.month.slice(0, 4), month: m.month, values: { out: m.out, in: m.in } }));
    const series = [p.out && { key: "out", name: "Paid", cls: "s2" }, p.in && { key: "in", name: "Received", cls: "s1" }].filter(Boolean);
    if (md.length && series.length) FT.columns($("#pg-chart"), md, series, { height: 190, label: `${p.name} per month`,
      onClick: d => App.go("transactions", { payee: p.key, period: d.month }) });
  };

  // ================================================================ category page
  V.category = async function (main, params, seq) {
    const spec = params.period || "";
    const qs = new URLSearchParams({ name: params.name || "" });
    if (spec) qs.set("period", spec);
    const c = await api("/api/category?" + qs);
    if (App.stale(seq)) return;
    const word = { spend: "Spent", income: "Received", invest: "Invested" }[c.value_kind] || "Total";
    main.innerHTML = `<button class="link back" id="cg-back">‹ Back</button>` + head(`${esc(c.icon || "")} ${esc(c.name)}`,
      `${App.rangeButton(spec, s => App.go("category", { name: c.name, period: s }), { allowAll: true })}<button class="btn" id="cg-tx">Transactions</button>
       <button class="btn" id="cg-edit">Edit</button>`,
      esc(App.KIND_LABEL[c.kind] || c.kind) + (c.description ? " · " + esc(c.description) : "")) + `
      <div class="kpis kpis-2"><div class="kpi"><div class="kpi-label">${word} · ${esc(App.specLabel(spec))}</div><div class="kpi-value">${inr(c.total)}</div><div class="kpi-delta muted">${c.count} transactions</div></div>
        <div class="kpi"><div class="kpi-label">Average month</div><div class="kpi-value">${inr(c.avg_month)}</div><div class="kpi-delta muted">over the last 12 months</div></div></div>
      <section class="card"><header class="card-head"><h2>${word} per month</h2><span class="muted small">click a month to see its transactions</span></header><div id="cg-chart"></div></section>
      <section class="card"><header class="card-head"><h2>Top payees · ${esc(App.specLabel(spec))}</h2></header>${c.payees.length ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>Payee</th><th class="num">Times</th><th class="num">Amount</th></tr></thead><tbody>
        ${c.payees.map(p => `<tr><td><button class="link" data-key="${esc(p.key)}">${esc(p.name)}</button></td><td class="num">${p.count}</td><td class="num">${inr(p.amount)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">Nothing in this period.</p>`}</section>`;
    $("#cg-back").onclick = () => history.back();
    $("#cg-tx").onclick = () => App.go("transactions", { category: c.name, period: spec });
    $("#cg-edit").onclick = () => App.go("categories");
    $$("[data-key]", main).forEach(b => b.onclick = () => App.go("payee", { key: b.dataset.key }));
    if (c.monthly.length) FT.columns($("#cg-chart"), c.monthly.map(m => ({ label: m.label, short: m.short, year: m.month.slice(0, 4), month: m.month, values: { v: m.value } })),
      [{ key: "v", name: word, cls: c.value_kind === "spend" ? "s2" : "s1" }], { height: 200, label: `${c.name} per month`,
        onClick: d => App.go("transactions", { category: c.name, period: d.month }) });
    else $("#cg-chart").innerHTML = `<p class="muted">No transactions in this category yet.</p>`;
  };

  // ================================================================ categories (+ rules)
  V.categories = async function (main, params, seq) {
    const [{ categories }, { rules }] = await Promise.all([api("/api/categories"), api("/api/rules")]);
    if (App.stale(seq)) return;
    main.innerHTML = head("Categories", `<button class="btn primary" id="cat-new">＋ New category</button>`) + `
      ${App.KIND_ORDER.map(k => {
        const list = categories.filter(c => c.kind === k);
        if (!list.length) return "";
        return `<section class="card"><header class="card-head"><h2>${esc(App.KIND_LABEL[k])}</h2></header><div class="cat-rows">${list.map(c => `
          <div class="cat-row"><span class="cat-icon">${esc(c.icon || "•")}</span>
            <div class="cat-info"><button class="link plain" data-view="${esc(c.name)}">${esc(c.name)}</button>
              <div class="muted small">${c.count ? `${c.count} transactions${c.out ? " · out " + inr(c.out) : ""}${c.in ? " · in " + inr(c.in) : ""}` : "not used yet"}</div></div>
            <div class="cat-acts"><button class="btn small-btn" data-edit="${esc(c.name)}">Edit</button>
              ${c.protected ? "" : `<button class="btn small-btn" data-del="${esc(c.name)}">Delete / merge</button>`}</div></div>`).join("")}</div></section>`;
      }).join("")}
      <section class="card"><header class="card-head"><h2>Your rules</h2><span class="muted small">Checked before the built-in rules</span></header>
        <form class="rule-form" id="rule-form"><span>When the description contains</span><input id="rule-text" placeholder="e.g. SHREE BALAJI" required minlength="3">
          <span>put it in</span><label class="select"><span class="sr">Category</span><select id="rule-cat">${categories.map(c => `<option>${esc(c.name)}</option>`).join("")}</select></label>
          <button class="btn primary">Add rule</button></form>
        <ul class="rules">${rules.filter(r => r.mine).map(r => `<li><span>“${esc(r.text)}” → ${App.catLabel(r.category)}</span><button class="link" data-rdel="${r.index}">Remove</button></li>`).join("") || `<li class="muted">No rules of your own yet.</li>`}</ul>
        <details><summary class="muted small">Built-in rules (${rules.filter(r => !r.mine).length})</summary>
          <ul class="rules builtin">${rules.filter(r => !r.mine).map(r => `<li><code>${esc(r.pattern.length > 120 ? r.pattern.slice(0, 120) + "…" : r.pattern)}</code><span>→ ${App.catLabel(r.category)}</span><button class="link" data-rdel="${r.index}">Remove</button></li>`).join("")}</ul></details>
      </section>`;
    $("#cat-new").onclick = () => categoryForm(null);
    $$("[data-edit]", main).forEach(b => b.onclick = () => categoryForm(categories.find(c => c.name === b.dataset.edit)));
    $$("[data-view]", main).forEach(b => b.onclick = () => App.go("category", { name: b.dataset.view }));
    $$("[data-del]", main).forEach(b => b.onclick = () => {
      const c = categories.find(x => x.name === b.dataset.del);
      App.pickCategory({
        title: `Delete “${c.name}”`,
        subtitle: `${c.count} transaction(s), its rules, payee labels and budget will move to the category you pick. This also merges two categories.`,
        onPick: async to => {
          if (to === c.name) throw new Error("Pick a different category.");
          await api("/api/categories/delete", { body: { name: c.name, move_to: to } });
          await App.changed(`Deleted ${c.name}; moved to ${to}`);
        },
      });
    });
    $("#rule-form").onsubmit = async e => {
      e.preventDefault();
      try { const res = await api("/api/rules", { body: { text: $("#rule-text").value, category: $("#rule-cat").value } }); await App.changed(`Rule added · ${res.matches} transactions match`); }
      catch (err) { toast(err.message, "err"); }
    };
    $$("[data-rdel]", main).forEach(b => b.onclick = async () => {
      try { await api("/api/rules/delete", { body: { index: +b.dataset.rdel } }); await App.changed("Rule removed"); } catch (e) { toast(e.message, "err"); }
    });
  };

  function categoryForm(c) {
    const body = `<label class="field"><span>Name</span><input id="cf-name" value="${esc(c ? c.name : "")}" ${c && c.protected ? "disabled" : ""} maxlength="40" required></label>
      <label class="field"><span>Counts as</span><select id="cf-kind">${App.KIND_ORDER.map(k => `<option value="${k}" ${c && c.kind === k ? "selected" : ""}>${esc(App.KIND_LABEL[k])}</option>`).join("")}</select></label>
      <div class="field"><span>Icon</span><div class="icon-pick"><input id="cf-icon" maxlength="4" value="${esc(c ? c.icon : App.ICON_IDEAS[0])}">
        ${App.ICON_IDEAS.map(i => `<button type="button" class="icon-opt" data-i="${i}">${i}</button>`).join("")}</div></div>
      <label class="field"><span>Description <span class="muted">(helps the local AI choose it)</span></span><input id="cf-desc" value="${esc(c ? c.description : "")}" placeholder="e.g. pet food, vet visits, grooming"></label>`;
    const dlg = App.confirmDialog(c ? `Edit ${c.name}` : "New category", body, c ? "Save" : "Create", async d => {
      const payload = { kind: $("#cf-kind", d).value, icon: $("#cf-icon", d).value, description: $("#cf-desc", d).value };
      if (c) await api("/api/categories/update", { body: { name: c.name, new_name: $("#cf-name", d).value, ...payload } });
      else await api("/api/categories/create", { body: { name: $("#cf-name", d).value, ...payload } });
      await App.changed(c ? "Saved" : `Created ${$("#cf-name", d).value}`);
    });
    $$(".icon-opt", dlg).forEach(b => b.onclick = () => { $("#cf-icon", dlg).value = b.dataset.i; });
  }

  // ================================================================ tags
  V.tags = async function (main, params, seq) {
    if (!has()) return noData(main);
    const { tags } = await api("/api/tags");
    if (App.stale(seq)) return;
    main.innerHTML = head("Tags & trips", "", "Group transactions across categories: a trip, a wedding, a home renovation, reimbursable work expenses…") + (tags.length
      ? `<div class="tag-grid">${tags.map(t => `<section class="card tag-card"><header class="card-head"><h2>#${esc(t.tag)}</h2>
          <span class="muted small">${fdate(t.first)}${t.first !== t.last ? " – " + fdate(t.last) : ""}</span></header>
          <div class="tag-total">${inr(t.out)}<span class="muted small"> out${t.in ? ` · ${inr(t.in)} in` : ""} · ${t.count} transactions</span></div>
          <div class="tag-cats">${Object.entries(t.top_categories).map(([c, v]) => `<span class="chip">${esc(App.icon(c))} ${esc(c)} ${compact(v)}</span>`).join("")}</div>
          <div class="row-btns"><button class="btn" data-view="${esc(t.tag)}">Transactions</button><button class="btn" data-ren="${esc(t.tag)}">Rename</button>
            <button class="btn ghost" data-del="${esc(t.tag)}">Remove tag</button></div></section>`).join("")}</div>`
      : `<div class="empty"><div class="empty-icon">#</div><h2>No tags yet</h2><p>On Transactions, tick a few payments and choose <b>Add tag…</b>, or add a tag from any transaction's panel.</p>
         <button class="btn primary" id="tg-go">Go to transactions</button></div>`);
    if ($("#tg-go")) $("#tg-go").onclick = () => App.go("transactions");
    const idsFor = async tag => (await api("/api/transactions?" + new URLSearchParams({ tag, all: 1 }))).rows.map(r => r.id);
    $$("[data-view]", main).forEach(b => b.onclick = () => App.go("transactions", { tag: b.dataset.view }));
    $$("[data-ren]", main).forEach(b => b.onclick = () => App.confirmDialog(`Rename #${b.dataset.ren}`,
      `<label class="field"><span>New name</span><input id="tr-name" value="${esc(b.dataset.ren)}"></label>`, "Rename", async d => {
        const ids = await idsFor(b.dataset.ren);
        await api("/api/tags", { body: { ids, remove: [b.dataset.ren], add: [$("#tr-name", d).value] } });
        await App.changed("Tag renamed");
      }));
    $$("[data-del]", main).forEach(b => b.onclick = () => App.confirmDialog(`Remove #${b.dataset.del}?`,
      `<p>The tag is taken off its transactions. The transactions themselves stay as they are.</p>`, "Remove", async () => {
        const ids = await idsFor(b.dataset.del);
        await api("/api/tags", { body: { ids, remove: [b.dataset.del] } });
        await App.changed("Tag removed");
      }, true));
  };

  // ================================================================ more (phone)
  V.more = async function (main) {
    const items = [["calendar", "📅", "Calendar", "Daily spending heatmap"], ["people", "🤝", "People balances", "Sent vs received, splits"],
                   ["tags", "#", "Tags & trips", "Totals across categories"], ["categories", "🗂️", "Categories", "Create, edit, merge; rules"],
                   ["ask", "💬", "Ask", "Questions in plain English"], ["import", "⇪", "Import", "Add statements"],
                   ["reports", "⎙", "Reports", "PDF for any period"], ["settings", "⚙", "Settings", "Your name, budgets, AI"]];
    main.innerHTML = head("More", `<button class="btn" data-palette>⌕ Search</button>`) + `<div class="more-list">${items.map(i =>
      `<a class="more-item" href="#/${i[0]}"><span class="cat-icon">${i[1]}</span><span><b>${i[2]}</b><span class="muted small">${i[3]}</span></span></a>`).join("")}</div>`;
    $$("[data-palette]", main).forEach(b => b.onclick = App.palette);
  };

  // ================================================================ ask
  const chat = [];
  let paintChat = () => {};  // the Ask page currently on screen; an answer may arrive after you left and came back
  function answerTable(columns, rows) {
    const isNumber = v => /^([+\u2212-]?₹?\d[\d,.]*%?|-)$/.test(v);  // names and dates stay on the left
    const cls = columns.map((_, i) => i && rows.every(r => isNumber(r[i])) ? "num" : "");
    return `<div class="table-wrap"><table class="tbl"><thead><tr>${columns.map((c, i) => `<th class="${cls[i]}">${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map((c, i) => `<td class="${cls[i]}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  V.ask = async function (main) {
    if (!has()) return noData(main);
    const ai = App.state.meta.ai.state, demo = App.state.meta.demo;
    const examples = demo ? demo.questions : ["How much did I spend on food last month?", "Compare my spending this year with last year",
                                             "Top 10 payees this financial year", "Savings rate by month this year", "How much did I pay Swiggy vs Zomato?"];
    main.innerHTML = head("Ask", `<span class="muted small">${demo ? "Recorded replies of" : "Runs on this PC ·"} ${esc(App.state.meta.ai.model)}</span>`) + `
      ${["broken", "missing", "no-model", "disabled"].includes(ai) ? `<div class="banner warn">The local AI isn't available (${esc($("#ai-label").textContent)}). See Settings.</div>` : ""}
      <div class="chat" id="chat"></div>
      <div class="suggest">${examples.map(q => `<button class="chip" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>
      <form class="ask-bar" id="ask-form"><input id="ask-in" autocomplete="off" placeholder="Ask anything about your money…" aria-label="Question">
        <button class="btn primary">Ask</button></form>`;
    const box = $("#chat");
    const paint = () => {
      if (!box.isConnected) return;  // you're on another page: don't scroll it, show the answer when you're back
      box.innerHTML = chat.length ? chat.map(m => m.role === "user"
        ? `<div class="msg user">${esc(m.text)}</div>`
        : `<div class="msg bot">${m.pending ? `<span class="typing"><i></i><i></i><i></i></span> <span class="muted">${esc(m.text)}</span>`
          : m.error ? `<span class="bad">${esc(m.error)}</span>`
          : `<div class="answer">${esc(m.text)}</div>${m.rows && m.rows.length ? answerTable(m.columns, m.rows) : ""}
              <div class="how">${m.mode === "sql" ? '<span class="badge warn">free-form query</span> check the SQL: ' + esc(m.sql) : m.understood ? "Understood as: " + esc(m.understood) : ""}</div>`}</div>`).join("")
        : `<div class="empty small-empty"><p>Ask in plain English. Numbers always come from your data; the AI only works out what you mean.</p>
            ${demo ? `<p class="muted">There is no AI model on this demo's server, so it replays what the model replied to the questions below.</p>` : ""}</div>`;
      window.scrollTo(0, document.body.scrollHeight);
    };
    paintChat = paint;
    const ask = async q => {
      if (!q) return;
      chat.push({ role: "user", text: q });
      const pending = { role: "bot", pending: true, text: ["ready", "recorded"].includes(App.state.meta.ai.state) ? "Thinking…" : "Waking the local AI (up to a minute the first time)…" };
      chat.push(pending); paintChat();
      try { Object.assign(pending, await api("/api/ask", { body: { question: q } }), { pending: false }); }
      catch (e) { Object.assign(pending, { pending: false, error: e.message }); }
      paintChat(); App.refreshMeta();
    };
    $("#ask-form").onsubmit = e => { e.preventDefault(); const v = $("#ask-in").value.trim(); $("#ask-in").value = ""; ask(v); };
    $$("[data-q]", main).forEach(b => b.onclick = () => ask(b.dataset.q));
    paint();
    $("#ask-in").focus();
  };

  // ================================================================ import
  V.import = async function (main) {
    if (App.state.meta.demo) {
      main.innerHTML = head("Import statements") + `<div class="empty"><h2>This demo doesn't take files</h2>
        <p>Your statements belong on your own computer. There you drop them here, and fintrack checks every row against
          the running balance. Nothing is uploaded anywhere.</p>
        <p><a class="btn primary" href="${esc(App.state.meta.demo.source)}" target="_blank" rel="noopener">Get fintrack</a></p></div>`;
      return;
    }
    main.innerHTML = head("Import statements") + `
      <label class="drop" id="drop" tabindex="0">
        <input type="file" id="files" multiple accept=".pdf,.csv,.xls,.xlsx,.txt,.htm,.html" hidden>
        <div class="drop-icon">⇪</div><div><b>Drop bank statements here</b> or click to choose</div>
        <div class="muted small">Kotak and HDFC accounts, and credit cards of HDFC, ICICI, Axis and SBI. Excel or CSV (at HDFC: Delimited) is most exact; PDF works too. Any period: overlaps are handled, duplicates are skipped.</div>
      </label>
      <p class="muted" id="waiting"></p>
      <div id="imp-out"></div>`;
    const drop = $("#drop"), input = $("#files");
    drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
    ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", e => upload([...e.dataTransfer.files]));
    input.addEventListener("change", () => upload([...input.files]));
    const showWaiting = () => {
      const n = App.state.meta.inbox.length;
      $("#waiting").innerHTML = n ? `${n} file(s) waiting in the inbox. <button class="link" id="run-inbox">Import them</button>` : "";
      if (n) $("#run-inbox").onclick = () => runImport();
    };
    showWaiting();
    async function upload(files) {
      if (!files.length) return;
      const out = $("#imp-out");
      out.innerHTML = `<div class="card"><p><span class="typing"><i></i><i></i><i></i></span> Uploading ${files.length} file(s)…</p></div>`;
      try {
        for (const f of files) await api("/api/upload?name=" + encodeURIComponent(f.name), { body: await f.arrayBuffer(), raw: true });
        await runImport();
      } catch (e) { out.innerHTML = `<div class="banner err">${esc(e.message)}</div>`; }
    }
    async function runImport(password) {
      const out = $("#imp-out");
      out.innerHTML = `<div class="card"><p><span class="typing"><i></i><i></i><i></i></span> Reading and verifying statements…</p></div>`;
      const res = await api("/api/import", { body: { password } });
      const cards = res.files.map(f => {
        const ok = f.status === "imported";
        const badge = f.verified ? `<span class="badge ok">✓ ${esc(f.checked_with)} verified</span>` : f.status === "unverified"
          ? `<span class="badge err">✕ doesn't reconcile</span>` : f.status === "skipped" ? `<span class="badge">already imported</span>`
          : ok ? `<span class="badge warn">not verifiable</span>` : `<span class="badge err">${esc(f.status)}</span>`;
        return `<div class="file-card ${ok ? "" : "dim"}"><div class="fc-top"><b>${esc(f.name)}</b>${badge}</div>
          ${f.start ? `<div class="muted small">${esc(f.account)} · ${fdate(f.start)} – ${fdate(f.end)} · ${f.rows} rows: ${f.added} new, ${f.duplicates} already had</div>` : ""}
          ${[f.message, ...f.warnings].filter(Boolean).map(w => `<div class="small ${ok ? "" : "bad"}">${esc(w)}</div>`).join("")}
          ${f.needs_password ? `<form class="pw" data-pw><input type="password" placeholder="PDF password" aria-label="PDF password"><button class="btn">Unlock & import</button></form>` : ""}</div>`;
      }).join("");
      out.innerHTML = `<section class="card"><h2>${res.added ? `Added ${res.added.toLocaleString("en-IN")} transactions` : "Nothing new to add"}</h2>${cards || "<p class='muted'>No files found.</p>"}</section><div id="ai-progress"></div>`;
      $$("[data-pw]", out).forEach(fm => fm.onsubmit = e => { e.preventDefault(); runImport($("input", fm).value); });
      await App.refreshMeta();
      if ($("#waiting")) showWaiting();
      if (res.added) aiLabel();
    }
  };

  async function aiLabel(retry) {
    const st0 = await api("/api/ai/start", { body: { retry: !!retry } });
    const paint = s => {
      const box = $("#ai-progress");
      if (!box) return;
      if (s.state === "running") {
        const pctDone = s.total ? Math.round(s.done / s.total * 100) : 0;
        box.innerHTML = `<section class="card"><h2>Labelling new payees with the local AI</h2>
          <p class="muted small">${s.total ? `${s.done} of ${s.total} payees` : "Starting the model (up to a minute the first time)…"}</p>
          <div class="progress"><div style="width:${pctDone}%"></div></div></section>`;
      } else {
        box.innerHTML = `<section class="card"><h2>${s.error ? "Local AI unavailable" : "Payees labelled"}</h2>
          <p>${s.error ? esc(s.error) + " Rules still categorised everything they know." : `${s.labelled} new payee${s.labelled === 1 ? "" : "s"} labelled.`}</p>
          <div class="row-btns"><button class="btn primary" id="to-review">Review the biggest ones</button><button class="btn" id="to-dups">Check for duplicate payees</button><button class="btn" id="to-ov">See overview</button></div></section>`;
        $("#to-review").onclick = () => App.go("review");
        $("#to-dups").onclick = () => App.go("payees");
        $("#to-ov").onclick = () => App.go("overview");
        App.refreshMeta();
      }
    };
    paint(st0);
    while (true) {
      await new Promise(r => setTimeout(r, 1200));
      const s = await api("/api/ai/status");
      paint(s);
      if (s.state !== "running") break;
    }
  }

  // ================================================================ reports
  V.reports = async function (main, params) {
    if (!has()) return noData(main);
    let spec = params.period || App.state.period || App.state.meta.default_period;
    main.innerHTML = head("Reports") + (App.state.meta.demo ? `
      <p class="card-sub">These PDFs are ready to open. On your own computer you can create one for any period.</p>` : `
      <section class="card"><h2>Create a PDF</h2>
        <p class="card-sub">The same design as the Overview, laid out to read on a phone (or printed on A4). Any period, including custom ranges.</p>
        <div class="row-btns">${App.rangeButton(spec, s => App.go("reports", { period: s }))}
          <div class="seg" role="group" aria-label="Layout"><button data-layout="phone">Phone</button><button data-layout="a4">A4</button></div>
          <button class="btn primary" id="rp-go">Create PDF</button></div>
        <div id="rp-out"></div></section>`) + `
      <section class="card"><h2>Saved reports</h2><div id="rp-list"></div></section>`;
    let layout = App.store.get("layout", "phone");
    $$("[data-layout]", main).forEach(b => {
      b.classList.toggle("on", b.dataset.layout === layout);
      b.onclick = () => { layout = b.dataset.layout; App.store.set("layout", layout); $$("[data-layout]", main).forEach(x => x.classList.toggle("on", x === b)); };
    });
    const list = async () => {
      const r = await api("/api/reports");
      $("#rp-list").innerHTML = r.files.length ? `<ul class="files">${r.files.map(f => `<li><a href="${f.url}" target="_blank" rel="noopener">${esc(f.name)}</a>
        <span class="muted small">${Math.round(f.size / 1024)} KB · ${new Date(f.modified * 1000).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })}</span></li>`).join("")}</ul>
        ${r.folder ? `<p class="muted small">Saved in ${esc(r.folder)}</p>` : ""}` : `<p class="muted">No reports yet.</p>`;
    };
    if (App.state.meta.demo) return list();
    $("#rp-go").onclick = async () => {
      const btn = $("#rp-go");
      btn.disabled = true; btn.textContent = "Creating…";
      try {
        const r = await api("/api/report", { body: { period: spec, layout } });
        $("#rp-out").innerHTML = `<p class="good">Ready: <a href="${r.url}" target="_blank" rel="noopener">${esc(r.name)}</a></p>`;
        window.open(r.url, "_blank", "noopener");
        list();
      } catch (e) { $("#rp-out").innerHTML = `<p class="bad">${esc(e.message)}</p>`; }
      btn.disabled = false; btn.textContent = "Create PDF";
    };
    list();
  };

  // ================================================================ settings
  V.settings = async function (main, params, seq) {
    const s = await api("/api/settings");
    if (App.stale(seq)) return;
    const budgetCats = App.cats().filter(c => c.kind === "expense" || c.kind === "auto");
    const ai = App.state.meta.ai;
    main.innerHTML = head("Settings") + `
      <section class="card"><h2>Your name on transfers</h2>
        <p class="card-sub">As your bank prints it on transfers to your other accounts (e.g. UPI/IMPS to yourself), so those count as moving money, not spending. Separate several with commas.</p>
        <div class="row-btns"><input id="st-names" value="${esc(s.self_names.join(", "))}" placeholder="e.g. FIRSTNAME LASTNAME"><button class="btn primary" id="st-save-names">Save</button></div></section>
      <section class="card"><h2>Monthly budgets</h2><p class="card-sub">Leave empty for no budget. Shown on the Overview (with a per-day allowance while a month is in progress) and in reports.</p>
        <div class="budget-grid">${budgetCats.map(c => `<label><span>${esc(c.icon)} ${esc(c.name)}</span><input type="number" min="0" step="500" data-b="${esc(c.name)}" value="${s.budgets[c.name] ? Math.round(s.budgets[c.name]) : ""}" placeholder="–"></label>`).join("")}</div>
        <div class="row-btns"><button class="btn primary" id="st-save-b">Save budgets</button></div></section>
      <section class="card"><h2>Categories, payees & tags</h2><div class="row-btns"><button class="btn" data-g="categories">Categories</button><button class="btn" data-g="payees">Payees</button><button class="btn" data-g="tags">Tags</button></div></section>
      ${App.state.meta.demo ? "" : `<section class="card"><h2>Local AI</h2><p>${esc($("#ai-label").textContent)} · model <code>${esc(ai.model)}</code></p>
        <p class="card-sub">Runs entirely on this PC through Ollama. It labels new payees (once each) and powers Ask.</p>
        <div class="row-btns"><button class="btn" id="st-ai">Label unknown payees now</button><button class="btn" id="st-ai-retry">Re-ask about AI-labelled payees</button></div>
        <div id="ai-progress"></div></section>`}
      <section class="card"><h2>Keyboard</h2><p class="card-sub">Press <kbd>Ctrl</kbd> + <kbd>K</kbd> anywhere to search everything, <kbd>?</kbd> for all shortcuts.</p></section>
      ${App.state.meta.demo ? "" : `<section class="card"><h2>Your data</h2><p class="small">Data: <code>${esc(s.data_dir)}</code><br>Reports: <code>${esc(s.reports_dir)}</code></p>
        <p class="card-sub">Everything stays on this PC. Back up the data and statements folders now and then.
          To open this app on your phone over home Wi-Fi, start it with <code>fin ui --phone</code>.</p></section>`}`;
    $("#st-save-names").onclick = async () => {
      const names = $("#st-names").value.split(",").map(x => x.trim()).filter(Boolean);
      try { await api("/api/settings", { body: { self_names: names } }); toast("Saved. Transfers re-categorised.", "ok"); App.refreshMeta(); }
      catch (e) { toast(e.message, "err"); }
    };
    $("#st-save-b").onclick = async () => {
      const budgets = {};
      $$("[data-b]", main).forEach(i => { if (i.value) budgets[i.dataset.b] = Number(i.value); });
      try { await api("/api/settings", { body: { budgets } }); toast("Budgets saved", "ok"); } catch (e) { toast(e.message, "err"); }
    };
    $$("[data-g]", main).forEach(b => b.onclick = () => App.go(b.dataset.g));
    if (App.state.meta.demo) return;
    $("#st-ai").onclick = () => aiLabel(false);
    $("#st-ai-retry").onclick = () => aiLabel(true);
  };

  App.boot();
  void pct;
})();
