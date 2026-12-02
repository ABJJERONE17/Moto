/* Paddock core: helpers shared by every page (local time, flags, icons, a reusable line chart). */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtPts = (x) => { x = Number(x) || 0; return x % 1 ? x.toFixed(1) : String(Math.round(x)); };
  const fmtLap = (ms) => { const s = ms / 1000; const m = Math.floor(s / 60); return m ? `${m}:${(s - m * 60).toFixed(3).padStart(6, "0")}` : s.toFixed(3); };
  const userTZ = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const pageData = () => { const el = $("#page-data"); return el ? JSON.parse(el.textContent) : null; };

  function fmt(date, kind, tz) {
    const o = { timeZone: tz || userTZ };
    switch (kind) {
      case "dow": return date.toLocaleDateString(undefined, { ...o, weekday: "short" });
      case "hm": return date.toLocaleTimeString(undefined, { ...o, hour: "2-digit", minute: "2-digit" });
      case "day": return date.toLocaleDateString(undefined, { ...o, weekday: "short", day: "numeric", month: "short" });
      case "dayhm": return date.toLocaleString(undefined, { ...o, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      default: return date.toLocaleString(undefined, { ...o, weekday: "long", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
    }
  }
  function hydrate(root = document) {
    $$("time[data-utc]", root).forEach((t) => {
      t.dateTime = t.dataset.utc;
      t.textContent = fmt(new Date(t.dataset.utc), t.dataset.fmt, t.dataset.tz);
    });
    $$(".flag[data-cc]", root).forEach((f) => {
      const cc = (f.dataset.cc || "").toLowerCase();
      if (cc.length === 2 && !f.firstChild) f.innerHTML = `<img src="https://flagcdn.com/w40/${cc}.png" alt="" width="22" height="15" loading="lazy">`;
    });
    if (window.lucide) window.lucide.createIcons();
  }

  function niceTicks(a, b, n) {
    const span = b - a || 1, step0 = span / n, mag = 10 ** Math.floor(Math.log10(step0));
    const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => span / s <= n) || mag * 10;
    const out = []; for (let v = Math.ceil(a / step) * step; v <= b + 1e-9; v += step) out.push(+v.toFixed(6));
    return out;
  }

  /**
   * Line chart with crosshair + tooltip.
   * cfg.series: [{label, short, color, pts: [{x, y, raw?}]}]   (y null = gap in the line)
   * cfg.yFmt / cfg.xFmt / cfg.tipVal(p, s) / cfg.tipTitle(x) / cfg.lowOnTop / cfg.zero / cfg.xTitle / cfg.note
   * Legend for ≥2 series; direct end labels when ≤4 (identity is never colour-alone).
   */
  function lineChart(el, cfg) {
    const series = cfg.series.filter((s) => s.pts.some((p) => p.y != null));
    if (!series.length) { el.innerHTML = `<p class="muted">${esc(cfg.empty || "No data yet.")}</p>`; return; }
    const legendH = series.length > 1 || cfg.note ? 26 : 0;
    const W = el.clientWidth, H = (el.clientHeight || 280) - legendH;
    const direct = series.length <= 4;
    const m = { l: cfg.ml || 52, r: direct ? 58 : 16, t: 10, b: 24 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const xs = series.flatMap((s) => s.pts.map((p) => p.x));
    const ys = series.flatMap((s) => s.pts.map((p) => p.y)).filter((v) => v != null);
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    let y0 = Math.min(...ys), y1 = Math.max(...ys);
    const pad = (y1 - y0) * 0.06 || 1; y0 -= pad; y1 += pad;
    if (cfg.zero) y0 = Math.min(0, Math.min(...ys));
    const X = (v) => m.l + ((v - x0) / (x1 - x0 || 1)) * iw;
    const Y = (v) => cfg.lowOnTop ? m.t + ((v - y0) / (y1 - y0)) * ih : m.t + (1 - (v - y0) / (y1 - y0)) * ih;
    const yFmt = cfg.yFmt || ((v) => fmtPts(v));
    const xFmt = cfg.xFmt || ((v) => v);
    const ticks = niceTicks(y0, y1, 5).filter((t) => t >= y0 && t <= y1);
    const xticks = niceTicks(x0, x1, Math.max(3, Math.min(10, Math.floor(iw / 60)))).filter((v) => Number.isInteger(v));

    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(cfg.aria || "Line chart")}">`;
    svg += `<g class="grid">${ticks.map((t) => `<line x1="${m.l}" x2="${m.l + iw}" y1="${Y(t)}" y2="${Y(t)}"/>`).join("")}</g>`;
    svg += `<g class="axis">${ticks.map((t) => `<text x="${m.l - 8}" y="${Y(t) + 4}" text-anchor="end">${esc(yFmt(t))}</text>`).join("")}`;
    svg += xticks.map((t) => `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${esc(xFmt(t))}</text>`).join("");
    if (cfg.xTitle) svg += `<text x="${m.l + iw}" y="${H - 6}" text-anchor="start" dx="6">${esc(cfg.xTitle)}</text>`;
    svg += `</g>`;
    series.forEach((s) => {
      let d = "", pen = false;
      s.pts.forEach((p) => { if (p.y == null) { pen = false; return; } d += `${pen ? "L" : "M"}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`; pen = true; });
      svg += `<path class="line" d="${d}" stroke="${s.color}"/>`;
    });
    if (direct) {
      const ends = series.map((s) => { const last = [...s.pts].reverse().find((p) => p.y != null); return { s, x: X(last.x), y: Y(last.y) }; })
        .sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
      svg += ends.map((e) => `<text class="end-label" x="${e.x + 8}" y="${e.y + 4}">${esc(e.s.short || e.s.label)}</text>`).join("");
    }
    svg += `<g class="hover" visibility="hidden"><line class="crosshair" y1="${m.t}" y2="${m.t + ih}"/>${series.map((s) => `<circle class="hover-dot" r="5" fill="${s.color}"/>`).join("")}</g>`;
    svg += `<rect class="hit" x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent"/></svg>`;
    const legend = legendH ? `<div class="chart-legend">${series.length > 1 ? series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`).join("") : ""}${cfg.note ? `<span class="muted" style="margin-left:auto">${esc(cfg.note)}</span>` : ""}</div>` : "";
    el.innerHTML = legend + svg + `<div class="tooltip" hidden></div>`;

    const root = $("svg", el), hover = $(".hover", root), tip = $(".tooltip", el);
    const line = $("line", hover), dots = $$("circle", hover);
    const allX = [...new Set(xs)].sort((a, b) => a - b);
    const move = (ev) => {
      const r = root.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * W;
      const target = x0 + ((px - m.l) / iw) * (x1 - x0);
      const x = allX.reduce((best, v) => (Math.abs(v - target) < Math.abs(best - target) ? v : best), allX[0]);
      hover.setAttribute("visibility", "visible");
      line.setAttribute("x1", X(x)); line.setAttribute("x2", X(x));
      const rows = series.map((s, i) => {
        const p = s.pts.find((q) => q.x === x);
        if (p && p.y != null) { dots[i].setAttribute("cx", X(x)); dots[i].setAttribute("cy", Y(p.y)); dots[i].setAttribute("visibility", "visible"); }
        else dots[i].setAttribute("visibility", "hidden");
        const val = !p || p.y == null ? "—" : (cfg.tipVal ? cfg.tipVal(p, s) : yFmt(p.y));
        return { y: p?.y ?? null, html: `<div class="tt-row"><i style="background:${s.color}"></i><span>${esc(s.short || s.label)}</span><span class="num">${esc(val)}</span><span class="tt-c">${esc(p?.tag || "")}</span></div>` };
      });
      if (cfg.sortTip) rows.sort((a, b) => (b.y ?? -1e9) - (a.y ?? -1e9));
      tip.innerHTML = `<h4>${esc(cfg.tipTitle ? cfg.tipTitle(x) : x)}</h4>${rows.map((r) => r.html).join("")}`;
      tip.hidden = false;
      const cw = el.clientWidth, tx = (X(x) / W) * cw;
      tip.style.left = `${tx + 14 + tip.offsetWidth > cw ? tx - 14 - tip.offsetWidth : tx + 14}px`;
      tip.style.top = `${legendH + 8}px`;
    };
    root.addEventListener("pointermove", move);
    root.addEventListener("pointerdown", move);
    root.addEventListener("pointerleave", () => { hover.setAttribute("visibility", "hidden"); tip.hidden = true; });
  }

  /* redraw helper: calls fn now and on (debounced) resize */
  function responsive(fn) {
    fn();
    let t; window.addEventListener("resize", () => { clearTimeout(t); t = setTimeout(fn, 120); });
  }

  /* simple tab sets: [data-tabs] container with [data-tab=key] buttons and [data-panel=key] panels */
  function tabs(root, onChange) {
    const btns = $$("[data-tab]", root.closest("[data-tabs-scope]") || document).filter((b) => b.closest("[data-tabs]") === root);
    const scope = root.closest("[data-tabs-scope]") || document;
    const show = (key, push) => {
      btns.forEach((b) => { const on = b.dataset.tab === key; b.classList.toggle("is-active", on); b.setAttribute("aria-selected", on); });
      $$("[data-panel]", scope).forEach((p) => { p.hidden = p.dataset.panel !== key; });
      if (push && root.dataset.tabsHash != null) history.replaceState(null, "", `#${key}`);
      onChange && onChange(key);
    };
    btns.forEach((b) => b.addEventListener("click", () => show(b.dataset.tab, true)));
    const initial = (root.dataset.tabsHash != null && btns.find((b) => `#${b.dataset.tab}` === location.hash)) || btns.find((b) => b.classList.contains("is-active")) || btns[0];
    if (initial) show(initial.dataset.tab, false);
  }

  window.Paddock = { $, $$, css, esc, fmt, fmtPts, fmtLap, userTZ, pageData, hydrate, niceTicks, lineChart, responsive, tabs };

  hydrate();
  const tzEl = $("#tz-label");
  if (tzEl) tzEl.textContent = userTZ.replace(/_/g, " ");
  window.addEventListener("load", () => window.lucide && window.lucide.createIcons());
})();
