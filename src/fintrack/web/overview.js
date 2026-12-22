/* Dashboard / report body. Used by the app (interactive) and the PDF (static print).
   renderOverview(root, data, {interactive, go(route, params)}) */
(function () {
  "use strict";
  const { inr, compact, pct, fdate, esc } = window.FT;

  function delta(cur, prev, label, goodUp, mode) {
    if (prev === null || prev === undefined || cur === null) return "";
    if (mode === "pts") {
      const d = (cur - prev) * 100;
      if (Math.abs(d) < 1) return `<span class="delta">about the same as ${esc(label)}</span>`;
      const good = d > 0 === goodUp;
      return `<span class="delta ${good ? "good" : "bad"}">${d > 0 ? "▲" : "▼"} ${Math.abs(Math.round(d))} pts</span>
              <span class="delta-vs">vs ${esc(label)}</span>`;
    }
    if (Math.abs(prev) < 1) return "";
    const ch = (cur - prev) / Math.abs(prev);
    if (Math.abs(ch) < 0.02) return `<span class="delta">about the same as ${esc(label)}</span>`;
    const good = ch > 0 === goodUp;
    return `<span class="delta ${good ? "good" : "bad"}">${ch > 0 ? "▲" : "▼"} ${Math.abs(Math.round(ch * 100))}%</span>
            <span class="delta-vs">vs ${esc(label)}</span>`;
  }

  function card(title, body, opts = {}) {
    return `<section class="card ${opts.cls || ""}">
      <header class="card-head"><h2>${esc(title)}</h2>${opts.aside ? `<div class="card-aside">${opts.aside}</div>` : ""}</header>
      ${opts.sub ? `<p class="card-sub">${opts.sub}</p>` : ""}${body}</section>`;
  }

  function table(head, rows, numeric) {
    return `<div class="table-wrap"><table class="tbl"><thead><tr>${head.map((h, i) =>
      `<th class="${numeric.includes(i) ? "num" : ""}">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(r =>
      `<tr>${r.map((c, i) => `<td class="${numeric.includes(i) ? "num" : ""}">${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  window.renderOverview = function (root, d, ctx = {}) {
    const k = d.kpis, P = d.period, prevL = P.prev_label;
    const months = d.monthly || [];
    const sparkOf = key => months.map(m => key === "rate" ? (m.income > 0 ? (m.income - m.spend) / m.income : 0) : m[key] || 0);
    const span = `${fdate(P.start)} – ${fdate(P.end)}`;
    const tiles = [
      ["Money in", inr(k.income.cur), delta(k.income.cur, k.income.prev, prevL, true), "income"],
      ["Spent", inr(k.spend.cur), delta(k.spend.cur, k.spend.prev, prevL, false), "spend"],
      ["Saved", inr(k.net.cur), (k.rate.cur !== null ? `<span class="delta-vs">${pct(k.rate.cur)} of money in</span> ` : "")
        + delta(k.rate.cur, k.rate.prev, prevL, true, "pts"), "net"],
      ["Invested", inr(k.invest.cur), delta(k.invest.cur, k.invest.prev, prevL, true), "invest"],
    ];
    const notes = [];
    if (P.partial) notes.push("Statements cover only part of this period, so comparisons use the same days of earlier periods.");
    if (k.spend.ly !== null && k.spend.ly !== undefined) {
      notes.push(`Same period last year (${esc(d.period.ly_label)}): spent ${inr(k.spend.ly)}, saved ${inr(k.net.ly)}.`);
    }
    if (k.opening_balance !== undefined) notes.push(`Balance ${inr(k.opening_balance)} → ${inr(k.closing_balance)}.`);

    const go = ctx.interactive && ctx.go ? ctx.go : null;
    let html = `<div class="ov-head">
        <div><div class="kicker">${esc(P.label)}</div><div class="ov-span">${esc(span)} · ${d.count} transactions</div></div></div>
      <div class="kpis">${tiles.map(t => `<div class="kpi"><div class="kpi-label">${t[0]}</div>
          <div class="kpi-value">${t[1]}</div><div class="kpi-delta">${t[2] || "&nbsp;"}</div>
          <div class="kpi-spark" data-spark="${t[3]}"></div></div>`).join("")}</div>
      ${notes.length ? `<p class="ov-notes">${notes.join(" ")}</p>` : ""}`;

    html += `<div class="grid g-2">`;
    html += card("Highlights", `<ul class="insights">${d.insights.map(t => `<li>${esc(t)}</li>`).join("")}</ul>`);
    html += card("Where your money went", `<div id="ov-cats"></div>`,
      { sub: prevL ? `Change is compared with ${esc(prevL)}.` : "",
        aside: go ? `<button class="link" data-go="transactions">All transactions →</button>` : "" });
    html += `</div>`;

    const catRows = d.categories.map(c => [
      go ? `<button class="link" data-cat="${esc(c.name)}">${esc(c.name)}</button>` : esc(c.name),
      inr(c.amount), c.share !== null ? pct(c.share) : "",
      c.change === null ? "–" : `<span class="${Math.abs(c.change) >= 0.1 ? (c.change > 0 ? "bad" : "good") : ""}">${pct(c.change, true)}</span>`]);
    catRows.push([`<b>Total spent</b>`, `<b>${inr(k.spend.cur)}</b>`, "", k.spend.prev !== null && k.spend.prev !== undefined && Math.abs(k.spend.prev) >= 1 ? pct((k.spend.cur - k.spend.prev) / Math.abs(k.spend.prev), true) : "–"]);
    html += card("Spending by category", table(["Category", "Amount", "Share", "Change"], catRows, [1, 2, 3]), { cls: "cat-table" });

    if (months.length >= 2) {
      html += card(`Money in vs spent · last ${months.length} months`,
        `<div class="legend"><span><i class="sw s1"></i>Money in</span><span><i class="sw s2"></i>Spent</span></div><div id="ov-inout"></div>`);
      html += card("Saved each month", `<p class="card-sub">Money in minus spent. Investments and transfers between your accounts are not spending.</p><div id="ov-net"></div>`);
    }
    html += `<div class="grid g-2">`;
    if (d.recurring.length) {
      const total = d.recurring.filter(r => r.active).reduce((s, r) => s + r.annual, 0);
      html += card("Recurring payments", table(["Payment", "Each", "Per year"], d.recurring.map(r => [
        `<div class="cell-main${r.active ? "" : " muted"}">${esc(r.name)}${r.is_new ? ' <span class="badge">new</span>' : ""}${r.active ? "" : ' <span class="badge warn">stopped?</span>'}</div>
         <div class="cell-sub">${esc(r.cadence)}${r.variable ? " (varies)" : ""} · ${r.active ? "next ~" + fdate(r.next_due, false) : "last " + fdate(r.last)}</div>`,
        inr(r.amount), r.active ? inr(r.annual) : "–"]).concat([[`<b>Active total</b>`, "", `<b>${inr(total)}</b>`]]), [1, 2]),
        { sub: "Same payee, similar amount, regular rhythm." });
    }
    if (d.top_payees.length) {
      html += card("Top payees", table(["Paid to", "Times", "Amount"], d.top_payees.map(p => [
        `<div class="cell-main">${go && p.key ? `<button class="link" data-payee="${esc(p.key)}">${esc(p.name)}</button>` : esc(p.name)}</div><div class="cell-sub">${esc(p.category)}</div>`,
        p.count, inr(p.amount)]), [1, 2]));
    }
    html += `</div><div class="grid g-2">`;
    if (d.largest.length) {
      html += card("Largest one-off payments", table(["Date", "Payment", "Amount"], d.largest.map(r => [
        fdate(r.date, false), `<div class="cell-main">${ctx.openTxn ? `<button class="link" data-txn="${esc(r.id)}">${esc(r.name)}</button>` : esc(r.name)}</div><div class="cell-sub">${esc(r.category)}</div>`,
        inr(r.amount)]), [2]));
    }
    if (d.income.length) {
      html += card("Where your money came from", table(["Source", "Amount", "Share"], d.income.map(r => [
        esc(r.name), inr(r.amount), r.share !== null ? pct(r.share) : ""]), [1, 2])
        + (d.payers.length ? `<h3 class="sub-h">Who paid you</h3>` + table(["Payer", "Times", "Amount"],
          d.payers.map(p => [esc(p.name), p.count, inr(p.amount)]), [1, 2]) : ""));
    }
    html += `</div>`;
    if (d.balance.length >= 2) {
      html += card(d.balance_monthly ? "Balance at each month end" : "Account balance", `<div id="ov-balance"></div>`);
    }
    if (d.budgets.length) {
      html += card("Budget", `<div class="meters">${d.budgets.map(b => {
        const used = Math.min(b.used, 1.5), over = b.used > 1;
        // while the month is still running: what's left per day keeps you on budget
        const left = b.per_day !== null && b.per_day !== undefined && b.days_left
          ? `<div class="meter-sub">${over ? "Over budget" : `${inr(b.per_day)}/day left for the next ${b.days_left} day${b.days_left === 1 ? "" : "s"}`}</div>` : "";
        return `<div class="meter-row"><div class="meter-top"><span>${esc(b.category)}</span>
          <span class="${over ? "bad" : ""}">${inr(b.spent)} of ${inr(b.budget)}${over ? " · over" : ""}</span></div>
          <div class="meter"><div class="meter-fill ${over ? "over" : b.used > 0.85 ? "near" : ""}" style="width:${Math.min(used, 1) * 100}%"></div></div>${left}</div>`;
      }).join("")}</div>`, { sub: d.budgets.some(b => b.days_left) ? "This month is still running, so each budget shows what you can spend per day and stay on track." : "" });
    }
    if (d.tax.length) {
      html += card("Tax-relevant totals", table(["Item", "Amount"], d.tax.map(t => [
        `<div class="cell-main">${esc(t.label)}</div><div class="cell-sub">${esc(t.note)}</div>`, inr(t.amount)]), [1]),
        { sub: "Indicative only, from this account. Verify with Form 16, 26AS and AIS; most deductions need the old regime." });
    }
    const h = d.health, lines = [];
    const of = x => d.accounts.length > 1 ? esc(x.account) + ", " : "";
    for (const c of h.coverage) lines.push(`${esc(c.account)}: statements cover ${c.spans.map(s => fdate(s[0]) + " – " + fdate(s[1])).join(", ")}.`);
    for (const m of h.missing) lines.push(`<span class="bad">Missing statement:</span> ${of(m)}${fdate(m.start)} – ${fdate(m.end)}. Import it so totals are complete.`);
    for (const g of h.gaps.slice(0, 3)) lines.push(`<span class="bad">Balance jump:</span> ${of(g)}between ${fdate(g.after)} and ${fdate(g.at)} (${inr(g.missing_net, true)} unaccounted).`);
    for (const a of h.unchecked) lines.push(`<span class="bad">Not checked:</span> a statement of ${esc(a)} has nothing to check its amounts against.`);
    if (h.verified) lines.push(`<span class="good">Verified:</span> ${esc(h.verified)}.`);
    if (h.uncategorized.count) lines.push(`${h.uncategorized.count} transaction(s), ${inr(h.uncategorized.amount)} out, are uncategorised.`);
    html += card("Data health", `<ul class="health">${lines.map(l => `<li>${l}</li>`).join("")}</ul>`, { cls: "health-card" });

    root.innerHTML = html;

    // ---- charts
    root.querySelectorAll("[data-spark]").forEach(el => FT.spark(el, sparkOf(el.dataset.spark)));
    const catItems = d.categories.filter(c => c.amount > 0).slice(0, 10).map(c => ({
      label: c.name, value: c.amount,
      tip: `<div class="tip-title">${esc(c.name)}</div><div class="tip-row">Spent<b>${inr(c.amount)}</b></div>`
        + (c.share !== null ? `<div class="tip-row">Share<b>${pct(c.share)}</b></div>` : "")
        + (c.prev !== null && c.prev !== undefined ? `<div class="tip-row">${esc(prevL || "Before")}<b>${inr(c.prev)}</b></div>` : ""),
      onClick: go ? () => go("transactions", { category: c.name, period: ctx.periodSpec }) : null,
    }));
    const rest = d.categories.filter(c => c.amount > 0).slice(10);
    if (rest.length) catItems.push({ label: `Other (${rest.length})`, value: rest.reduce((s, c) => s + c.amount, 0) });
    FT.rankedBars(root.querySelector("#ov-cats"), catItems);
    const mdata = months.map(m => ({ label: m.label, short: m.short, year: m.month.slice(0, 4), emphasis: m.in_period,
                                      values: { income: m.income, spend: m.spend, net: m.net } }));
    const inout = root.querySelector("#ov-inout");
    if (inout) FT.columns(inout, mdata, [{ key: "income", name: "Money in", cls: "s1" }, { key: "spend", name: "Spent", cls: "s2" }],
      { label: "Money in versus spent per month", onClick: go ? m => go("overview", { period: m.year + "-" + String(FT.MONTHS.indexOf(m.short) + 1).padStart(2, "0") }) : null });
    const net = root.querySelector("#ov-net");
    if (net) FT.columns(net, mdata, [{ key: "net", name: "Saved", cls: "pos" }], { diverging: true, endLabel: true, height: 190, label: "Saved per month" });
    const bal = root.querySelector("#ov-balance");
    if (bal) FT.line(bal, d.balance.map(b => ({ date: b.date, value: b.balance })), { monthly: d.balance_monthly, label: "Account balance" });

    if (go) {
      root.querySelectorAll("[data-cat]").forEach(b => b.addEventListener("click", () => go("transactions", { category: b.dataset.cat, period: ctx.periodSpec })));
      root.querySelectorAll("[data-payee]").forEach(b => b.addEventListener("click", () => go("transactions", { payee: b.dataset.payee, period: ctx.periodSpec })));
      root.querySelectorAll("[data-go]").forEach(b => b.addEventListener("click", () => go(b.dataset.go, { period: ctx.periodSpec })));
    }
    if (ctx.openTxn) root.querySelectorAll("[data-txn]").forEach(b => b.addEventListener("click", () => ctx.openTxn(b.dataset.txn)));
  };
})();
