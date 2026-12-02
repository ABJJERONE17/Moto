/* Race Weekend Hub: session tabs, tyre strategy and lap-time charts (F1 races with lap data). */
(() => {
  "use strict";
  const P = window.Paddock;
  const { $, $$, esc } = P;
  const tabRoot = $("[data-tabs]");
  if (tabRoot) P.tabs(tabRoot);

  const D = P.pageData();
  if (!D) return;
  const rows = D.laps.slice().sort((a, b) => (a.pos ?? 99) - (b.pos ?? 99));
  const N = D.race_laps || Math.max(...rows.flatMap((r) => r.laps.map((l) => l[0])));

  /* ---------------------------------------------------- tyre strategy */
  // Pirelli's own compound colours: a domain convention readers already know (legend + letters inside bars too).
  const TYRE = { SOFT: ["#E8002D", "S", "#fff"], MEDIUM: ["#FFD12E", "M", "#0B0B0F"], HARD: ["#F0F0EC", "H", "#0B0B0F"],
                 INTERMEDIATE: ["#43B02A", "I", "#0B0B0F"], WET: ["#2F7FD8", "W", "#fff"] };
  const tyre = (c) => TYRE[(c || "").toUpperCase()] || ["#6C6C7A", "?", "#fff"];
  const used = [...new Set(rows.flatMap((r) => r.stints.map((s) => (s.compound || "UNKNOWN").toUpperCase())))];
  $("#tyre-legend").innerHTML = used.map((c) => `<span><i style="background:${tyre(c)[0]};height:10px;width:10px;border-radius:3px"></i>${esc(c[0] + c.slice(1).toLowerCase())}</span>`).join("");
  const tipEl = document.createElement("div");
  tipEl.className = "tooltip"; tipEl.hidden = true;
  const tc = $("#tyre-chart");
  tc.innerHTML = rows.map((r) => {
    const last = r.laps.length ? r.laps[r.laps.length - 1][0] : 0;
    const segs = r.stints.map((s) => {
      const end = Math.min(s.lap_end ?? last, last || N), start = s.lap_start;
      const len = Math.max(0, end - start + 1);
      const [bg, letter, ink] = tyre(s.compound);
      const w = (len / N) * 100;
      return `<span class="seg-t" style="left:${((start - 1) / N) * 100}%;width:${w}%;background:${bg};color:${ink}"
        data-tip="${esc(`${r.c.code || r.c.last_name} · stint ${s.stint}|${s.compound || "Unknown"} · laps ${start}–${end} (${len})${s.tyre_age_at_start ? ` · ${s.tyre_age_at_start} laps old` : ""}`)}">${w > 4 ? letter : ""}${w > 9 ? `<small>${len}</small>` : ""}</span>`;
    }).join("");
    return `<div class="tyre-row"><span class="tyre-pos num">${r.pos ?? "—"}</span><span class="tyre-name" style="--team:${r.c.team?.color}"><i class="stripe"></i>${esc(r.c.code || r.c.last_name)}</span>
      <span class="tyre-track">${segs}${last && last < N ? `<span class="tyre-out" style="left:${(last / N) * 100}%">${last ? "OUT" : ""}</span>` : ""}</span></div>`;
  }).join("") + `<div class="tyre-row tyre-axis"><span></span><span></span><span class="tyre-track">${[1, ...P.niceTicks(1, N, 8).filter((t) => t > 1 && t < N), N].map((t) => `<b style="left:${((t - 0.5) / N) * 100}%">${t}</b>`).join("")}</span></div>`;
  tc.appendChild(tipEl);
  tc.addEventListener("pointermove", (ev) => {
    const seg = ev.target.closest(".seg-t");
    if (!seg) { tipEl.hidden = true; return; }
    const [h, body] = seg.dataset.tip.split("|");
    tipEl.innerHTML = `<h4>${esc(h)}</h4><div>${esc(body)}</div>`;
    tipEl.hidden = false;
    const r = tc.getBoundingClientRect();
    const x = ev.clientX - r.left, y = ev.clientY - r.top;
    tipEl.style.left = `${x + 14 + tipEl.offsetWidth > r.width ? x - 14 - tipEl.offsetWidth : x + 14}px`;
    tipEl.style.top = `${y + 12}px`;
  });
  tc.addEventListener("pointerleave", () => { tipEl.hidden = true; });

  /* ---------------------------------------------------- lap times */
  const MAX = 6;
  const slots = new Map(); // competitor id -> categorical slot (stable while selected)
  rows.slice(0, 3).forEach((r, i) => slots.set(r.c.id, i + 1));
  let mode = "time";
  const picker = $("#lap-picker");
  const cum = new Map(rows.map((r) => { let t = 0; return [r.c.id, new Map(r.laps.map((l) => [l[0], (t += l[1] || 0)]))]; }));
  const leader = rows.find((r) => r.pos === 1) || rows[0];

  function renderPicker() {
    picker.innerHTML = rows.map((r) => {
      const slot = slots.get(r.c.id);
      return `<button type="button" class="pick ${slot ? "is-on" : ""}" data-id="${r.c.id}" aria-pressed="${!!slot}"
        style="--team:${r.c.team?.color};${slot ? `--sel:var(--series-${slot})` : ""}"><i class="stripe"></i>${esc(r.c.code || r.c.last_name)}</button>`;
    }).join("") + `<span class="muted small pick-note">${slots.size}/${MAX} selected</span>`;
  }
  picker.addEventListener("click", (ev) => {
    const b = ev.target.closest(".pick"); if (!b) return;
    const id = +b.dataset.id;
    if (slots.has(id)) slots.delete(id);
    else if (slots.size < MAX) { const free = [1, 2, 3, 4, 5, 6].find((s) => ![...slots.values()].includes(s)); slots.set(id, free); }
    renderPicker(); draw();
  });

  function draw() {
    const series = rows.filter((r) => slots.has(r.c.id)).map((r) => ({
      label: `${r.pos ? "P" + r.pos + " " : ""}${r.c.last_name}`, short: r.c.code || r.c.last_name,
      color: P.css(`--series-${slots.get(r.c.id)}`),
      pts: r.laps.map(([lap, ms, comp, pit]) => {
        if (mode === "time") return { x: lap, y: lap === 1 || pit || !ms ? null : ms / 1000, ms, tag: `${comp ? comp[0] : ""}${pit ? " · PIT" : ""}` };
        const lead = cum.get(leader.c.id).get(lap), me = cum.get(r.c.id).get(lap);
        return { x: lap, y: lead == null || me == null ? null : (me - lead) / 1000, tag: comp ? comp[0] : "" };
      }),
    }));
    P.lineChart($("#lap-chart"), {
      series, lowOnTop: true, zero: mode === "gap", xTitle: "LAP", aria: `Race ${mode === "time" ? "lap times" : "gap to the leader"}`,
      empty: "Pick a driver above.",
      yFmt: mode === "time" ? (v) => P.fmtLap(v * 1000).replace(/\.\d+$/, (s) => s.slice(0, 2)) : (v) => (v === 0 ? "Leader" : `+${v.toFixed(v < 10 ? 1 : 0)}s`),
      tipVal: mode === "time" ? (p) => P.fmtLap(p.ms) : (p) => (p.y === 0 ? "Leader" : `+${p.y.toFixed(3)}s`),
      tipTitle: (x) => `Lap ${x}`,
      note: mode === "time" ? "Lap 1 & pit laps hidden" : `Cumulative gap to ${leader.c.code || leader.c.last_name}`,
    });
  }
  $$("[data-mode]").forEach((b) => b.addEventListener("click", () => {
    $$("[data-mode]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", x === b); });
    mode = b.dataset.mode; draw();
  }));
  renderPicker();
  P.responsive(draw);
})();
