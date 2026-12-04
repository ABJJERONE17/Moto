/* Paddock dashboard: local time, countdown, theme/favourites, charts. */
(() => {
  "use strict";
  const D = JSON.parse(document.getElementById("dashboard-data").textContent);
  const SERIES = D.series.slug;
  const FAV_KEY = `paddock.fav.${SERIES}`;
  const $ = (s, el = document) => el.querySelector(s);
  const fmtPts = (x) => { x = Number(x) || 0; return x % 1 ? x.toFixed(1) : String(Math.round(x)); };
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const userTZ = Intl.DateTimeFormat().resolvedOptions().timeZone;

  /* ------------------------------------------------------------ local time */
  function fmt(date, kind, tz) {
    const o = { timeZone: tz || userTZ };
    switch (kind) {
      case "dow": return date.toLocaleDateString(undefined, { ...o, weekday: "short" });
      case "hm": return date.toLocaleTimeString(undefined, { ...o, hour: "2-digit", minute: "2-digit" });
      case "track": return date.toLocaleTimeString(undefined, { ...o, weekday: "short", hour: "2-digit", minute: "2-digit" });
      default: return date.toLocaleString(undefined, { ...o, weekday: "long", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
    }
  }
  $$("time[data-utc]").forEach((t) => {
    const d = new Date(t.dataset.utc);
    t.dateTime = t.dataset.utc;
    t.textContent = fmt(d, t.dataset.fmt, t.dataset.tz);
  });
  const tzEl = $("#tz-label");
  if (tzEl) tzEl.textContent = userTZ.replace(/_/g, " ");

  $$(".flag[data-cc]").forEach((f) => {
    const cc = (f.dataset.cc || "").toLowerCase();
    if (cc.length === 2) f.innerHTML = `<img src="https://flagcdn.com/w40/${cc}.png" alt="" width="22" height="15" style="border-radius:3px;display:block">`;
  });

  /* ------------------------------------------------------------ countdown */
  const cd = $("#countdown");
  if (cd) {
    const start = new Date(cd.dataset.start).getTime();
    const end = new Date(cd.dataset.end || cd.dataset.start).getTime();
    const label = $("#cd-label");
    const live = $("#live-pill");
    const name = D.next.session.name;
    const cells = Object.fromEntries($$(".cd-num", cd).map((n) => [n.dataset.unit, n]));
    let reloaded = false;
    const tick = () => {
      const now = Date.now();
      let target = start;
      if (now >= start && now < end) {
        target = end;
        cd.classList.add("is-live");
        live.hidden = false;
        label.textContent = `${name} is live · ends in`;
      } else if (now >= end) {
        if (!reloaded) { reloaded = true; setTimeout(() => location.reload(), 1500); }
        return;
      }
      let s = Math.max(0, Math.floor((target - now) / 1000));
      const d = Math.floor(s / 86400); s -= d * 86400;
      const h = Math.floor(s / 3600); s -= h * 3600;
      const m = Math.floor(s / 60); s -= m * 60;
      cells.d.textContent = String(d).padStart(2, "0");
      cells.h.textContent = String(h).padStart(2, "0");
      cells.m.textContent = String(m).padStart(2, "0");
      cells.s.textContent = String(s).padStart(2, "0");
    };
    tick();
    setInterval(tick, 1000);
  }

  /* ------------------------------------------------------------ favourites + theme */
  const teams = D.roster.teams;
  const allComps = teams.flatMap((t) => t.competitors.map((c) => ({ ...c, team: t })));
  let fav = (() => { try { return JSON.parse(localStorage.getItem(FAV_KEY)) || {}; } catch { return {}; } })();

  function applyTheme() {
    const r = document.documentElement.style;
    const t = teams.find((x) => x.slug === fav.team);
    if (t) {
      fav.accent = t.color; fav.ink = t.ink;
    } else if (!fav.team) {
      delete fav.accent; delete fav.ink;
    }
    r.setProperty("--accent", fav.accent || D.series.color);
    r.setProperty("--accent-ink", fav.ink || "#FFFFFF");
  }
  function save() {
    localStorage.setItem(FAV_KEY, JSON.stringify(fav));
    applyTheme();
    renderFav();
    highlight();
    renderCustomizer();
    renderPodium(podiumMode);
  }

  function highlight() {
    $$("#drivers-table tr[data-comp]").forEach((tr) => tr.classList.toggle("is-fav", tr.dataset.comp === fav.competitor));
    $$(".team-row").forEach((li) => li.classList.toggle("is-fav", li.dataset.team === fav.team));
  }

  function sparkPath(values, w, h, max, pad = 2) {
    if (!values.length) return "";
    const n = values.length;
    const x = (i) => (n === 1 ? w / 2 : (i / (n - 1)) * w);
    const y = (v) => h - pad - (v / (max || 1)) * (h - pad * 2);
    return values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  }

  function renderFav() {
    const el = $("#fav-card");
    const row = D.drivers.rows.find((r) => r.competitor.slug === fav.competitor);
    const trow = D.teams.rows.find((r) => r.team.slug === fav.team);
    const label = D.series.competitor_label;
    if (!row && !trow) {
      const pinnedElsewhere = fav.competitor && !row;
      el.innerHTML = `<div class="fav-empty">
          <div class="fav-label" style="color:var(--text-2)">Your paddock</div>
          <h3>${pinnedElsewhere ? `Not racing in ${esc(D.series.category)}` : `Pin your ${label.toLowerCase()}`}</h3>
          <p class="muted">${pinnedElsewhere ? `Your pinned ${label.toLowerCase()} races in another class. Pick one here, or switch class.` :
            `Choose a team to repaint the whole app in its colours, and pin a ${label.toLowerCase()} to keep their numbers right here.`}</p>
          <div><button class="btn btn-accent" type="button" data-open-customizer><i data-lucide="pin"></i><span>Pick favourites</span></button></div>
        </div>`;
      el.style.removeProperty("--fav-c");
      icons();
      return;
    }
    const max = D.drivers.rows.length ? D.drivers.rows[0].points : 1;
    if (row) {
      const c = row.competitor;
      el.style.setProperty("--fav-c", c.team.color);
      el.style.setProperty("--fav-ink", c.team.ink);
      el.innerHTML = `
        <div class="fav-hero">
          <div class="fav-label">Your ${esc(label)}</div>
          <div class="fav-name">${esc(c.first_name)}</div>
          <div class="fav-last">${esc(c.last_name)}</div>
          <div class="fav-team">${esc(c.team.name)}</div>
          <div class="fav-num">${esc(c.number ?? "")}</div>
        </div>
        <div class="fav-stats">
          <div class="fav-stat"><div class="v">P${row.position}</div><div class="k">Championship</div></div>
          <div class="fav-stat"><div class="v">${fmtPts(row.points)}</div><div class="k">Points</div></div>
          <div class="fav-stat"><div class="v">${row.wins}</div><div class="k">Wins</div></div>
        </div>
        <div class="fav-foot">
          <div class="small muted" style="display:flex;justify-content:space-between">
            <span>Points progression</span><span class="num">${row.gap ? `−${fmtPts(row.gap)} to leader` : "Leading"} · ${row.podiums} podiums · ${row.poles} poles</span>
          </div>
          <svg class="fav-spark" viewBox="0 0 300 54" preserveAspectRatio="none" role="img" aria-label="Points after each round">
            <path d="${sparkPath(row.progression, 300, 54, max, 4)}" fill="none" stroke="var(--accent)" stroke-width="2.5" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>
          </svg>
          ${trow ? teamMini(trow) : ""}
        </div>`;
    } else {
      const t = trow.team;
      el.style.setProperty("--fav-c", t.color);
      el.style.setProperty("--fav-ink", t.ink);
      el.innerHTML = `
        <div class="fav-hero">
          <div class="fav-label">Your ${esc(D.series.team_label)}</div>
          <div class="fav-last" style="margin-top:12px">${esc(t.short_name)}</div>
          <div class="fav-team">${esc(t.name)}</div>
          <div class="fav-num">P${trow.position}</div>
        </div>
        <div class="fav-stats">
          <div class="fav-stat"><div class="v">P${trow.position}</div><div class="k">Standing</div></div>
          <div class="fav-stat"><div class="v">${fmtPts(trow.points)}</div><div class="k">Points</div></div>
          <div class="fav-stat"><div class="v">${trow.wins}</div><div class="k">Wins</div></div>
        </div>
        <div class="fav-foot"><p class="muted small" style="margin:0">${esc(trow.drivers.join(" · "))}</p>
          <button class="btn" type="button" data-open-customizer><i data-lucide="pin"></i><span>Pin a ${esc(label.toLowerCase())}</span></button></div>`;
    }
    icons();
  }
  function teamMini(trow) {
    return `<div class="fav-team-mini" style="--team:${trow.team.color}">
      <span class="sw"></span><span style="flex:1"><strong>${esc(trow.team.short_name)}</strong><br><span class="muted small">${esc(D.series.team_label)} · P${trow.position}</span></span>
      <span class="num strong" style="font:800 22px var(--font-display)">${fmtPts(trow.points)}</span></div>`;
  }

  /* ------------------------------------------------------------ customizer */
  const dlg = $("#customizer");
  function renderCustomizer() {
    $("#team-swatches").innerHTML = teams.map((t) => `
      <button type="button" class="swatch ${t.slug === fav.team ? "is-active" : ""}" data-team="${t.slug}" style="--c1:${t.color};--c2:${t.color2}">
        <span class="chipc"></span><span>${esc(t.short_name)}</span></button>`).join("");
    $("#driver-pick").innerHTML = allComps.map((c) => `
      <button type="button" class="drv-btn ${c.slug === fav.competitor ? "is-active" : ""}" data-comp="${c.slug}" style="--team:${c.team.color}">
        <span class="n num">${esc(c.number ?? "")}</span><span>${esc(c.first_name[0])}. ${esc(c.last_name)}</span></button>`).join("");
  }
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-open-customizer], #open-customizer")) { renderCustomizer(); dlg.showModal(); return; }
    const sw = e.target.closest(".swatch");
    if (sw) { fav.team = fav.team === sw.dataset.team ? undefined : sw.dataset.team; save(); return; }
    const db = e.target.closest(".drv-btn");
    if (db) {
      const c = allComps.find((x) => x.slug === db.dataset.comp);
      fav.competitor = fav.competitor === c.slug ? undefined : c.slug;
      if (fav.competitor && !fav.team) fav.team = c.team.slug;
      save();
      return;
    }
    if (e.target.closest("#reset-fav")) { fav = {}; save(); }
  });
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });

  /* ------------------------------------------------------------ podium */
  let podiumMode = "drivers";
  function renderPodium(mode) {
    podiumMode = mode;
    const rows = (mode === "drivers" ? D.drivers.rows : D.teams.rows).slice(0, 3);
    const el = $("#podium");
    if (!rows.length) { el.innerHTML = `<p class="muted">No results yet.</p>`; return; }
    const order = [rows[1], rows[0], rows[2]].filter(Boolean);
    el.innerHTML = order.map((r) => {
      const isD = mode === "drivers";
      const t = isD ? r.competitor.team : r.team;
      const who = isD ? r.competitor.last_name : t.short_name;
      const sub = isD ? t.short_name : `${r.wins} win${r.wins === 1 ? "" : "s"}`;
      const c = r.competitor;
      const face = !isD ? "" : `<div class="pod-face" aria-hidden="true">${
        c.photo ? `<img src="${esc(c.photo)}" alt="" loading="lazy" decoding="async" onerror="this.remove()">` : ""}<span class="num">${esc(c.number ?? c.code ?? "")}</span></div>`;
      return `<div class="pod pod-${r.position}" style="--team:${t.color}">${face}
        <div class="pod-who">${esc(who)}</div><div class="pod-sub">${esc(sub)}</div>
        <div class="pod-block"><span class="p">${r.position}</span><span class="pts num">${fmtPts(r.points)} pts</span></div></div>`;
    }).join("");
    const lead = rows[0], second = rows[1];
    const leadName = mode === "drivers" ? `${lead.competitor.first_name} ${lead.competitor.last_name}` : lead.team.short_name;
    const remaining = D.progress.total - D.progress.completed;
    const margin = second ? fmtPts(lead.points - second.points) : 0;
    $("#podium-note").textContent = !second ? `${leadName} leads.`
      : remaining <= 0 ? `${D.season.year} champion${mode === "drivers" ? "" : "s"}: ${leadName}, by ${margin} pt${margin === "1" ? "" : "s"}.`
      : `${leadName} leads by ${margin} pt${margin === "1" ? "" : "s"} with ${remaining} round${remaining === 1 ? "" : "s"} left.`;
  }
  $$("[data-podium]").forEach((b) => b.addEventListener("click", () => {
    $$("[data-podium]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", x === b); });
    renderPodium(b.dataset.podium);
  }));

  /* ------------------------------------------------------------ sparklines (shared scale) */
  const sparkMax = Math.max(1, ...D.drivers.rows.map((r) => r.points));
  $$("svg.spark[data-points]").forEach((svg) => {
    const vals = svg.dataset.points.split(",").filter(Boolean).map(Number);
    svg.innerHTML = `<path d="${sparkPath(vals, 120, 28, sparkMax)}"/>`;
  });

  /* ------------------------------------------------------------ pace chart */
  const chartEl = $("#pace-chart");
  let paceMode = "time";
  const NS = "http://www.w3.org/2000/svg";
  const fmtLap = (ms) => { const s = ms / 1000; const m = Math.floor(s / 60); return m ? `${m}:${(s - m * 60).toFixed(3).padStart(6, "0")}` : s.toFixed(3); };

  function paceSeries() {
    const S = D.last_race?.pace?.series || [];
    if (!S.length) return [];
    const cum = S.map((s) => { let t = 0; const m = new Map(); s.laps.forEach((l) => { t += l.ms; m.set(l.lap, t); }); return m; });
    return S.map((s, i) => ({
      c: s.competitor,
      color: css(`--series-${i + 1}`),
      pts: s.laps.map((l) => {
        if (paceMode === "time") return { x: l.lap, y: (l.lap === 1 || l.pit) ? null : l.ms / 1000, raw: l };
        const lead = cum[0].get(l.lap);
        return { x: l.lap, y: lead == null ? null : (cum[i].get(l.lap) - lead) / 1000, raw: l };
      }),
    }));
  }

  function drawPace() {
    if (!chartEl) return;
    const series = paceSeries();
    if (!series.length) { chartEl.innerHTML = `<p class="muted">No lap data yet.</p>`; return; }
    const W = chartEl.clientWidth, H = chartEl.clientHeight - 26;
    const m = { l: 52, r: 50, t: 10, b: 24 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const xs = series.flatMap((s) => s.pts.map((p) => p.x));
    const ys = series.flatMap((s) => s.pts.map((p) => p.y)).filter((v) => v != null);
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    let y0 = Math.min(...ys), y1 = Math.max(...ys);
    const pad = (y1 - y0) * 0.08 || 1; y0 -= pad; y1 += pad;
    if (paceMode === "gap") y0 = Math.min(0, y0);
    const X = (v) => m.l + ((v - x0) / (x1 - x0 || 1)) * iw;
    // Lap time: faster = higher on screen. Gap: P1 (0s) at top.
    const Y = (v) => m.t + ((v - y0) / (y1 - y0)) * ih;

    const ticks = niceTicks(y0, y1, 5);
    const xticks = niceTicks(x0, x1, 8).filter((v) => Number.isInteger(v));
    const yLabel = (v) => paceMode === "time" ? fmtLap(v * 1000).replace(/\.\d+$/, (s) => s.slice(0, 2)) : (v === 0 ? "P1" : `+${v.toFixed(v < 10 ? 1 : 0)}s`);

    let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Lap ${paceMode === "time" ? "times" : "gaps"} for the top three">`;
    svg += `<g class="grid">${ticks.map((t) => `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(t)}" y2="${Y(t)}"/>`).join("")}</g>`;
    svg += `<g class="axis">${ticks.map((t) => `<text x="${m.l - 8}" y="${Y(t) + 4}" text-anchor="end">${yLabel(t)}</text>`).join("")}`;
    svg += xticks.map((t) => `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${t}</text>`).join("");
    svg += `<text x="${W - m.r}" y="${H - 6}" text-anchor="start" dx="6">LAP</text></g>`;
    series.forEach((s) => {
      let d = "", pen = false;
      s.pts.forEach((p) => { if (p.y == null) { pen = false; return; } d += `${pen ? "L" : "M"}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`; pen = true; });
      svg += `<path class="line" d="${d}" stroke="${s.color}"/>`;
    });
    // direct end labels, de-collided
    const ends = series.map((s) => { const last = [...s.pts].reverse().find((p) => p.y != null); return { s, x: X(last.x), y: Y(last.y) }; })
      .sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
    svg += ends.map((e) => `<text class="end-label" x="${e.x + 8}" y="${e.y + 4}">${esc(e.s.c.code || e.s.c.last_name)}</text>`).join("");
    svg += `<g class="hover" visibility="hidden"><line class="crosshair" y1="${m.t}" y2="${m.t + ih}"/>${series.map((s) => `<circle class="hover-dot" r="5" fill="${s.color}"/>`).join("")}</g>`;
    svg += `<rect class="hit" x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent"/></svg>`;

    const legend = `<div class="chart-legend">${series.map((s) => `<span><i style="background:${s.color}"></i>P${s.pts.length ? D.last_race.podium.find((p) => p.competitor.id === s.c.id)?.position : ""} ${esc(s.c.last_name)} <span class="muted">· ${esc(s.c.team.short_name)}</span></span>`).join("")}<span class="muted" style="margin-left:auto">${paceMode === "time" ? "Lap 1 & pit laps hidden" : "Cumulative gap"}</span></div>`;
    chartEl.innerHTML = legend + svg + `<div class="tooltip" hidden></div>`;

    const root = chartEl.querySelector("svg"), hover = root.querySelector(".hover"), tip = chartEl.querySelector(".tooltip");
    const line = hover.querySelector("line"), dots = [...hover.querySelectorAll("circle")];
    const move = (ev) => {
      const r = root.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * W;
      const lap = Math.max(x0, Math.min(x1, Math.round(x0 + ((px - m.l) / iw) * (x1 - x0))));
      hover.setAttribute("visibility", "visible");
      line.setAttribute("x1", X(lap)); line.setAttribute("x2", X(lap));
      const rows = series.map((s, i) => {
        const p = s.pts.find((q) => q.x === lap);
        if (p && p.y != null) { dots[i].setAttribute("cx", X(lap)); dots[i].setAttribute("cy", Y(p.y)); dots[i].setAttribute("visibility", "visible"); }
        else dots[i].setAttribute("visibility", "hidden");
        const val = !p ? "—" : paceMode === "time" ? fmtLap(p.raw.ms) : (p.y === 0 ? "Leader" : `+${p.y.toFixed(3)}s`);
        const tag = p?.raw ? `${p.raw.compound ? p.raw.compound[0] : ""}${p.raw.pit ? " · PIT" : ""}` : "";
        return `<div class="tt-row"><i style="background:${s.color}"></i><span>${esc(s.c.code || s.c.last_name)}</span><span class="num">${val}</span><span class="tt-c">${tag}</span></div>`;
      });
      tip.innerHTML = `<h4>Lap ${lap}</h4>${rows.join("")}`;
      tip.hidden = false;
      const cw = chartEl.clientWidth, tx = (X(lap) / W) * cw;
      tip.style.left = `${tx + 14 + 180 > cw ? tx - 14 - tip.offsetWidth : tx + 14}px`;
      tip.style.top = `34px`;
    };
    root.addEventListener("pointermove", move);
    root.addEventListener("pointerdown", move);
    root.addEventListener("pointerleave", () => { hover.setAttribute("visibility", "hidden"); tip.hidden = true; });
  }
  function niceTicks(a, b, n) {
    const span = b - a, step0 = span / n, mag = 10 ** Math.floor(Math.log10(step0));
    const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => span / s <= n) || mag * 10;
    const out = []; for (let v = Math.ceil(a / step) * step; v <= b + 1e-9; v += step) out.push(+v.toFixed(6));
    return out;
  }
  $$("[data-pace]").forEach((b) => b.addEventListener("click", () => {
    $$("[data-pace]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", x === b); });
    paceMode = b.dataset.pace; drawPace();
  }));
  let rz; window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(drawPace, 120); });

  /* ------------------------------------------------------------ boot */
  function icons() { if (window.lucide) window.lucide.createIcons(); }
  applyTheme();
  renderFav();
  highlight();
  renderPodium("drivers");
  drawPace();
  icons();
  window.addEventListener("load", icons);
})();
