/* fintrack charts + formatting. No dependencies. Exposes window.FT.
   Marks follow the data-viz rules: thin marks, rounded data-ends square at the baseline,
   hairline grids, a legend for 2+ series, values labelled sparingly, hover tooltips. */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";

  // ---------------------------------------------------------------- formatting
  const inrFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  function inr(v, signed) {
    if (v === null || v === undefined || isNaN(v)) return "–";
    const r = Math.round(Math.abs(v));
    const sign = v < 0 && r !== 0 ? "−" : signed && r !== 0 ? "+" : "";
    return sign + "₹" + inrFmt.format(r);
  }
  function compact(v) {
    if (v === null || v === undefined || isNaN(v)) return "–";
    const a = Math.abs(v), s = v < 0 && Math.round(a) !== 0 ? "−" : "";
    const trim = (x, d) => x.toFixed(d).replace(/\.?0+$/, "");
    if (a >= 1e7) return s + "₹" + trim(a / 1e7, 2) + "Cr";
    if (a >= 1e5) return s + "₹" + trim(a / 1e5, 2) + "L";
    if (a >= 1e3) return s + "₹" + trim(a / 1e3, 1) + "K";
    return s + "₹" + Math.round(a);
  }
  function pct(v, signed) {
    if (v === null || v === undefined || isNaN(v)) return "–";
    const n = Math.round(v * 100);
    return (signed && n > 0 ? "+" : n < 0 ? "−" : "") + Math.abs(n) + "%";
  }
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fdate(iso, withYear) {
    if (!iso) return "";
    const [y, m, d] = iso.split("-").map(Number);
    return d + " " + MONTHS[m - 1] + (withYear === false ? "" : " " + y);
  }
  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // ---------------------------------------------------------------- tooltip
  let tip;
  function tooltip() {
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "tip";
      tip.setAttribute("role", "status");
      document.body.appendChild(tip);
    }
    return tip;
  }
  function showTip(html, x, y) {
    const t = tooltip();
    t.innerHTML = html;
    t.style.display = "block";
    const w = t.offsetWidth, h = t.offsetHeight;
    let left = x + 14, top = y - h - 10;
    if (left + w > window.innerWidth - 8) left = x - w - 14;
    if (top < 8) top = y + 16;
    t.style.left = left + window.scrollX + "px";
    t.style.top = top + window.scrollY + "px";
  }
  function hideTip() { if (tip) tip.style.display = "none"; }

  // ---------------------------------------------------------------- svg helpers
  function svg(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }
  function ticks(lo, hi, n) {
    const span = hi - lo, raw = span / n;
    const p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
    const step = [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw) || raw;
    const out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Math.round(v));
    return out;
  }
  // bar path: rounded at the data end, square at the baseline (y0 = baseline)
  function vbarPath(x, w, y0, y1, r) {
    const up = y1 < y0, h = Math.abs(y1 - y0);
    r = Math.min(r, w / 2, h);
    if (h < 0.5) return "";
    if (up) return `M${x},${y0}V${y1 + r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 + r}V${y0}Z`;
    return `M${x},${y0}V${y1 - r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 - r}V${y0}Z`;
  }

  // ---------------------------------------------------------------- ranked bars (HTML)
  // items: [{label, value, sub, onClick}] - one hue, largest first, value at the tip
  function rankedBars(el, items, opts = {}) {
    const pos = items.filter(i => i.value > 0);
    const max = Math.max(...pos.map(i => i.value), 1);
    el.innerHTML = "";
    el.classList.add("rbars");
    for (const it of pos) {
      const row = document.createElement(it.onClick ? "button" : "div");
      row.className = "rbar" + (it.onClick ? " clickable" : "");
      if (it.onClick) { row.type = "button"; row.addEventListener("click", it.onClick); }
      row.innerHTML = `<span class="rbar-label">${esc(it.label)}</span>
        <span class="rbar-track"><span class="rbar-fill" style="--p:${(it.value / max).toFixed(4)}"></span>
        <span class="rbar-value">${esc((opts.format || compact)(it.value))}</span></span>`;
      if (it.tip) {
        row.addEventListener("mousemove", e => showTip(it.tip, e.clientX, e.clientY));
        row.addEventListener("mouseleave", hideTip);
      }
      el.appendChild(row);
    }
  }

  // ---------------------------------------------------------------- columns (SVG)
  // data: [{label, short, values:{key:v}, emphasis}], series: [{key, name, cls}]
  // diverging: single series coloured by sign (pos / neg classes)
  function columns(el, data, series, opts = {}) {
    el.innerHTML = "";
    const W = Math.max(el.clientWidth || 600, 280), H = opts.height || 220;
    const m = { l: 46, r: 8, t: 10, b: 30 };
    const vals = data.flatMap(d => series.map(s => d.values[s.key] || 0));
    let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    hi = hi > 0 ? niceMax(hi * 1.02) : 0;
    lo = lo < 0 ? -niceMax(-lo * 1.02) : 0;
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const y = v => m.t + (hi - v) / (hi - lo || 1) * ih;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", class: "chart", role: "img",
                               "aria-label": opts.label || "chart" }, el);
    const tks = ticks(lo, hi, 4);
    const big = Math.max(Math.abs(lo), Math.abs(hi)) >= 10000;
    for (const t of tks) {
      svg("line", { x1: m.l, x2: W - m.r, y1: y(t), y2: y(t), class: t === 0 ? "ax" : "gl" }, root);
      svg("text", { x: m.l - 6, y: y(t) + 4, class: "tick", "text-anchor": "end" }, root).textContent =
        t === 0 ? "0" : big ? compact(t) : inr(t);
    }
    const slot = iw / data.length, gap = 2;
    const groupW = Math.min(slot * 0.7, series.length * 14 + (series.length - 1) * gap);
    const bw = (groupW - (series.length - 1) * gap) / series.length;
    data.forEach((d, i) => {
      const x0 = m.l + i * slot + (slot - groupW) / 2;
      series.forEach((s, j) => {
        const v = d.values[s.key] || 0;
        const cls = opts.diverging ? (v >= 0 ? "pos" : "neg") : s.cls;
        const p = vbarPath(x0 + j * (bw + gap), bw, y(0), y(v), 3);
        if (p) svg("path", { d: p, class: "mark " + cls }, root);
      });
      const every = Math.ceil(30 / slot);  // thin out month labels when slots are narrow
      const showLbl = i % every === (data.length - 1) % every || d.emphasis;
      const lbl = svg("text", { x: m.l + i * slot + slot / 2, y: H - 12, class: "tick" + (d.emphasis ? " em" : ""),
                                 "text-anchor": "middle" }, root);
      lbl.textContent = showLbl ? d.short : "";
      if (showLbl && (i === 0 || d.short === "Jan")) {
        svg("text", { x: m.l + i * slot + slot / 2, y: H - 1, class: "tick", "text-anchor": "middle" }, root)
          .textContent = d.year || "";
      }
      // hover target covering the whole slot
      const hit = svg("rect", { x: m.l + i * slot, y: m.t, width: slot, height: ih, class: "hit" }, root);
      hit.addEventListener("mousemove", e => {
        const rows = series.map(s => {
          const v = d.values[s.key] || 0;
          const cls = opts.diverging ? (v >= 0 ? "pos" : "neg") : s.cls;
          return `<div class="tip-row"><i class="sw ${cls}"></i>${esc(opts.diverging ? (v >= 0 ? "Saved" : "Overspent") : s.name)}<b>${inr(v)}</b></div>`;
        }).join("");
        showTip(`<div class="tip-title">${esc(d.label)}</div>${rows}`, e.clientX, e.clientY);
        hit.classList.add("on");
      });
      hit.addEventListener("mouseleave", () => { hideTip(); hit.classList.remove("on"); });
      if (opts.onClick) hit.addEventListener("click", () => opts.onClick(d));
    });
    if (opts.endLabel && data.length) {
      const last = data[data.length - 1], v = last.values[series[0].key] || 0;
      svg("text", { x: m.l + (data.length - 0.5) * slot, y: v >= 0 ? y(v) - 6 : y(v) + 14, class: "vlabel",
                    "text-anchor": "middle" }, root).textContent = compact(v);
    }
  }

  // ---------------------------------------------------------------- line (SVG)
  function line(el, points, opts = {}) {
    el.innerHTML = "";
    if (points.length < 2) { el.innerHTML = '<p class="muted small">Not enough data for a trend yet.</p>'; return; }
    const W = Math.max(el.clientWidth || 600, 280), H = opts.height || 200;
    const m = { l: 50, r: 64, t: 12, b: 26 };
    const xs = points.map(p => new Date(p.date).getTime()), ys = points.map(p => p.value);
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    let lo = Math.min(...ys), hi = Math.max(...ys);
    const pad = (hi - lo) * 0.15 || Math.abs(hi) * 0.1 || 1;
    lo = lo >= 0 ? Math.max(0, lo - pad) : lo - pad; hi = hi + pad;
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const X = t => m.l + (t - x0) / (x1 - x0 || 1) * iw, Y = v => m.t + (hi - v) / (hi - lo || 1) * ih;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", class: "chart", role: "img",
                               "aria-label": opts.label || "line chart" }, el);
    for (const t of ticks(lo, hi, 4)) {
      svg("line", { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t), class: "gl" }, root);
      svg("text", { x: m.l - 6, y: Y(t) + 4, class: "tick", "text-anchor": "end" }, root).textContent = compact(t);
    }
    const nLabels = Math.max(2, Math.min(6, points.length, Math.floor(iw / 62)));
    for (let k = 0; k < nLabels; k++) {
      const i = Math.round(k * (points.length - 1) / Math.max(nLabels - 1, 1));
      const d = points[i].date.split("-");
      svg("text", { x: X(xs[i]), y: H - 6, class: "tick", "text-anchor": "middle" }, root).textContent =
        opts.monthly ? MONTHS[+d[1] - 1] + " " + d[0].slice(2) : (+d[2]) + " " + MONTHS[+d[1] - 1];
    }
    const dpath = points.map((p, i) => (i ? "L" : "M") + X(xs[i]).toFixed(1) + "," + Y(p.value).toFixed(1)).join("");
    // dashed = a projection, not recorded history
    svg("path", { d: dpath + `L${X(x1)},${Y(lo)}L${X(x0)},${Y(lo)}Z`, class: "area" + (opts.dashed ? " proj" : "") }, root);
    svg("path", { d: dpath, class: "line" + (opts.dashed ? " proj" : "") }, root);
    const lp = points[points.length - 1];
    svg("circle", { cx: X(x1), cy: Y(lp.value), r: 4.5, class: "dot" }, root);
    svg("text", { x: X(x1) + 8, y: Y(lp.value) + 4, class: "vlabel" }, root).textContent = compact(lp.value);
    const cross = svg("line", { y1: m.t, y2: m.t + ih, class: "cross", style: "display:none" }, root);
    const cdot = svg("circle", { r: 4.5, class: "dot", style: "display:none" }, root);
    const hit = svg("rect", { x: m.l, y: m.t, width: iw, height: ih, class: "hit" }, root);
    hit.addEventListener("mousemove", e => {
      const box = root.getBoundingClientRect(), mx = (e.clientX - box.left) * W / box.width;
      let best = 0;
      xs.forEach((t, i) => { if (Math.abs(X(t) - mx) < Math.abs(X(xs[best]) - mx)) best = i; });
      const p = points[best];
      cross.setAttribute("x1", X(xs[best])); cross.setAttribute("x2", X(xs[best])); cross.style.display = "";
      cdot.setAttribute("cx", X(xs[best])); cdot.setAttribute("cy", Y(p.value)); cdot.style.display = "";
      showTip(`<div class="tip-title">${fdate(p.date)}</div><div class="tip-row">${esc(opts.name || "Balance")}<b>${inr(p.value)}</b></div>`,
              e.clientX, e.clientY);
    });
    hit.addEventListener("mouseleave", () => { hideTip(); cross.style.display = "none"; cdot.style.display = "none"; });
  }

  // ---------------------------------------------------------------- sparkline
  function spark(el, values, opts = {}) {
    el.innerHTML = "";
    if (!values || values.length < 2) return;
    const W = 120, H = 32, lo = Math.min(...values, 0), hi = Math.max(...values, 0) || 1;
    const X = i => 2 + i * (W - 6) / (values.length - 1), Y = v => 3 + (hi - v) / (hi - lo || 1) * (H - 6);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "spark", "aria-hidden": "true" }, el);
    svg("path", { d: values.map((v, i) => (i ? "L" : "M") + X(i).toFixed(1) + "," + Y(v).toFixed(1)).join(""),
                  class: "spark-line" }, root);
    const li = values.length - 1;
    svg("circle", { cx: X(li), cy: Y(values[li]), r: 3, class: "spark-dot" }, root);
  }

  window.FT = { inr, compact, pct, fdate, esc, MONTHS, rankedBars, columns, line, spark, showTip, hideTip };
})();
