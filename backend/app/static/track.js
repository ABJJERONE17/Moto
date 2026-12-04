/* F1 live module: track map (white outline + car dots) and the live timing tower, both fed by /api/f1/live. */
(function () {
  const card = document.getElementById("track-card");
  const tcard = document.getElementById("timing-card");
  if (!card && !tcard) return;
  const D = JSON.parse(document.getElementById("dashboard-data").textContent);
  const raceMode = !!(card && card.dataset.mode === "race");   // the Race tab (vs. the dashboard cards)
  const pageEl = document.getElementById("race-page");
  const n = D.next || {};
  const isF1 = D.series.slug === "f1";                   // MotoGP: no live feed, schedule-based status only
  const circuit = n.circuit || {};
  const svg = card && card.querySelector("svg.track-svg");
  const statusEl = card && card.querySelector(".track-status");
  const NS = "http://www.w3.org/2000/svg";
  const SIZE = 1000, PAD = 60;          // normalised drawing box (viewBox units)
  const POLL_MS = 3000;
  let track = null, project = null, timer = null, last = null;
  let gapMode = "int";
  const dots = new Map();                // driver number -> <g>
  // Replay a past session through the same code path: /f1?replay=<openf1 session_key>&at=<UTC ISO time>&track=<circuit>
  const qs = new URLSearchParams(location.search);
  const replay = qs.get("replay") && qs.get("at") ? { key: qs.get("replay"), t0: Date.parse(qs.get("at")), wall0: Date.now() } : null;

  const el = (tag, attrs = {}, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (parent) parent.appendChild(e);
    return e;
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const fmtTime = (iso) => new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
  const clock = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  /* 87.643 -> "1:27.643" */
  function lapTime(s) {
    if (s == null) return "—";
    const m = Math.floor(s / 60), r = s - m * 60;
    return m ? `${m}:${r.toFixed(3).padStart(6, "0")}` : r.toFixed(3);
  }
  /* 2.156 -> "+2.156"; "+1 LAP" stays as is. */
  const gapTxt = (g) => g == null ? "" : typeof g === "number" ? `+${g.toFixed(3)}` : esc(g);

  function setStatus(html, live) {
    if (!statusEl) return;
    statusEl.innerHTML = html;
    card.classList.toggle("is-live", !!live);
  }

  /* ------------------------------------------------------------ track map */
  /* Rotate OpenF1/MultiViewer x,y by the circuit's rotation, flip y for screen, fit into SIZE x h. */
  function buildProjection(points, rotation) {
    const a = (rotation * Math.PI) / 180, cos = Math.cos(a), sin = Math.sin(a);
    const rot = ([x, y]) => [x * cos - y * sin, -(x * sin + y * cos)];
    const r = points.map(rot);
    const xs = r.map((p) => p[0]), ys = r.map((p) => p[1]);
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    const s = (SIZE - 2 * PAD) / Math.max(maxX - minX, maxY - minY);
    const w = (maxX - minX) * s + 2 * PAD, h = (maxY - minY) * s + 2 * PAD;
    return { w, h, fn: (p) => { const [x, y] = rot(p); return [(x - minX) * s + PAD, (y - minY) * s + PAD]; } };
  }

  /* Keep dots and labels a constant on-screen size whatever the card width. */
  function unit() { return project && svg ? project.w / Math.max(1, svg.clientWidth) : 1; }
  function resize() {
    if (!svg) return;
    const k = unit();
    svg.style.setProperty("--k", k);
    svg.querySelectorAll(".car circle").forEach((c) => c.setAttribute("r", 7 * k));
    svg.querySelectorAll(".car text").forEach((t) => { t.setAttribute("font-size", 13 * k); t.setAttribute("x", 10 * k); t.setAttribute("y", 4.5 * k); });
    svg.querySelectorAll(".corner").forEach((t) => t.setAttribute("font-size", 9 * k));
    svg.querySelectorAll(".track-line").forEach((p) => p.setAttribute("stroke-width", (p.classList.contains("under") ? 9 : p.classList.contains("sector") ? 5 : 4) * k));
    svg.querySelectorAll(".sf-line rect").forEach((r) => {
      const w = 4 * k, h = 20 * k;
      r.setAttribute("x", -w / 2); r.setAttribute("y", -h / 2); r.setAttribute("width", w); r.setAttribute("height", h);
    });
  }

  function drawTrack() {
    project = buildProjection(track.points, track.rotation || 0);
    svg.setAttribute("viewBox", `0 0 ${project.w.toFixed(0)} ${project.h.toFixed(0)}`);
    svg.innerHTML = "";
    const P = track.points.map((p) => project.fn(p));
    const d = "M" + P.map((v) => v[0].toFixed(1) + "," + v[1].toFixed(1)).join("L") + "Z";
    el("path", { d, class: "track-line under" }, svg);
    if (raceMode && track.sectors) {
      // Three sector paths (indices can wrap past the end of the closed outline).
      const N = P.length - 1, [a, b, c] = track.sectors;
      const seg = (i, j) => { const out = []; for (let k = i; ; k = (k + 1) % N) { out.push(P[k]); if (k === j) break; } return out; };
      [[a, b], [b, c], [c, a]].forEach(([i, j], idx) => {
        const pts = seg(i, j);
        el("path", { d: "M" + pts.map((v) => v[0].toFixed(1) + "," + v[1].toFixed(1)).join("L"), class: `track-line sector s${idx + 1}` }, svg);
      });
      // Start/finish: a short chequered bar across the track.
      const p0 = P[a], p1 = P[(a + 1) % N], ang = Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180 / Math.PI;
      const g = el("g", { class: "sf-line", transform: `translate(${p0[0].toFixed(1)},${p0[1].toFixed(1)}) rotate(${ang.toFixed(1)})` }, svg);
      el("rect", { class: "sf-bg" }, g); el("rect", { class: "sf-fg" }, g);
    } else {
      el("path", { d, class: "track-line" }, svg);
    }
    const corners = el("g", { class: "corners" }, svg);
    for (const c of track.corners || []) {
      const [x, y] = project.fn([c.x, c.y]);
      const t = el("text", { x: x.toFixed(1), y: y.toFixed(1), class: "corner", dy: "-0.9em", "text-anchor": "middle" }, corners);
      t.textContent = c.n;
    }
    el("g", { class: "cars" }, svg);
    resize();
  }

  function drawCars(cars) {
    if (!project) return;
    const layer = svg.querySelector("g.cars");
    const seen = new Set();
    const k = unit();
    for (const car of cars) {
      seen.add(car.n);
      let g = dots.get(car.n);
      if (!g) {
        g = el("g", { class: "car" }, layer);
        el("title", {}, g).textContent = car.name || car.code;
        el("circle", { r: 7 * k }, g);
        el("text", { x: 10 * k, y: 4.5 * k, "font-size": 13 * k }, g);
        dots.set(car.n, g);
      }
      g.querySelector("circle").setAttribute("fill", car.color);
      g.querySelector("text").textContent = car.code;
      const [x, y] = project.fn([car.x, car.y]);
      g.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    }
    for (const [num, g] of dots) if (!seen.has(num)) { g.remove(); dots.delete(num); }
  }
  function clearCars() { dots.forEach((g) => g.remove()); dots.clear(); }

  /* ------------------------------------------------------------ timing tower */
  const TYRE = { SOFT: "S", MEDIUM: "M", HARD: "H", INTERMEDIATE: "I", WET: "W" };
  const FLAG = { YELLOW: ["Yellow flag", "flag-yellow"], SC: ["Safety car", "flag-yellow"], VSC: ["Virtual safety car", "flag-yellow"],
                 SC_ENDING: ["Safety car in this lap", "flag-yellow"], RED: ["Red flag", "flag-red"], CHEQUERED: ["Chequered flag", "flag-chq"] };

  function renderTiming(data) {
    if (!tcard) return;
    const t = data && data.timing;
    const $ = (s) => tcard.querySelector(s);
    const meta = $(".timing-meta"), flag = $(".timing-flag"), empty = $(".timing-empty");
    const table = $("table.timing"), wx = $(".timing-wx"), rc = $("details.rc"), mode = $(".timing-mode");
    const show = !!(t && t.rows && t.rows.length);
    table.hidden = !show; mode.hidden = !(show && t.type === "Race"); wx.hidden = !(show && t.weather); rc.hidden = !(show && t.messages.length);
    flag.hidden = true;
    if (!show) {
      meta.innerHTML = "";
      empty.hidden = false;
      empty.textContent = data && data.state === "locked"
        ? `${data.session ? data.session.name + " is running. " : ""}OpenF1 shares timing during a session only with account holders${data.has_key ? " (the configured login was refused)" : ""}. Full timing appears here once it ends.`
        : "Live timing appears here during every F1 session: practice, qualifying, sprint and race.";
      return;
    }
    empty.hidden = true;
    const s = data.session, live = data.state === "live";
    const tag = live ? (data.replay ? `<span class="pill">Replay</span>` : `<span class="pill pill-live"><span class="dot"></span>Live</span>`)
                     : `<span class="pill">Final</span>`;
    const laps = t.type === "Race" && t.lap ? ` · Lap <b class="num">${t.lap}</b>${s.name === "Race" && circuit.race_laps ? `<span class="muted">/${circuit.race_laps}</span>` : ""}` : "";
    meta.innerHTML = `${tag} <b>${esc(s.name)}</b> <span class="muted">· ${esc(s.country || s.circuit || "")}</span>${laps}`;
    if (FLAG[t.status] && (live || t.status === "CHEQUERED")) {
      flag.hidden = false; flag.className = `timing-flag ${FLAG[t.status][1]}`; flag.textContent = FLAG[t.status][0];
    }

    const race = t.type === "Race";
    const hist = raceMode && race;
    $("thead").innerHTML = race
      ? `<tr><th class="num">Pos</th><th>Driver</th><th class="num">${gapMode === "int" ? "Interval" : "Leader"}</th><th class="num">Last lap</th><th class="hide-xs">Sectors</th><th>Tyre</th>${hist ? '<th class="hide-sm">Tyre history</th>' : ""}<th class="num hide-xs">Pit</th></tr>`
      : `<tr><th class="num">Pos</th><th>Driver</th><th class="num">Best</th><th class="num">Gap</th><th class="hide-xs">Sectors</th><th>Tyre</th><th class="num hide-xs">Laps</th></tr>`;
    $("tbody").innerHTML = t.rows.map((r, i) => {
      const moved = race && r.start && r.pos ? r.start - r.pos : 0;
      const delta = moved ? `<span class="pd ${moved > 0 ? "up" : "down"}">${moved > 0 ? "▲" : "▼"}${Math.abs(moved)}</span>` : "";
      const sectors = `<span class="sectors">${(r.sectors || []).map((x) => `<i class="sec ${x.c ? "sec-" + x.c : ""}" title="${x.t != null ? x.t.toFixed(3) + " s" : "—"}"></i>`).join("")}</span>`;
      const tyre = r.tyre ? `<span class="tyre tyre-${esc(r.tyre.toLowerCase())}" title="${esc(r.tyre.toLowerCase())}">${TYRE[r.tyre] || "?"}</span><span class="muted num small">${r.tyre_age ?? ""}</span>` : "";
      const who = `<span class="tt-bar" style="background:${esc(r.color)}"></span><b>${esc(r.code)}</b>${r.in_pit ? '<span class="pit-tag">PIT</span>' : ""}`;
      const pos = `<td class="num tt-pos">${r.pos ?? i + 1}${delta}</td>`;
      const lead = i === 0;
      if (race) {
        const g = lead ? `<span class="muted">Leader</span>` : gapTxt(gapMode === "int" ? r.int : r.gap);
        const lastCls = r.fastest && r.last === r.best ? "t-purple" : r.last_pb ? "t-green" : "";
        return `<tr title="${esc(r.name)} · ${esc(r.team)}">${pos}<td class="tt-who">${who}</td><td class="num">${g}</td>
          <td class="num ${lastCls}">${lapTime(r.last)}</td><td class="hide-xs">${sectors}</td><td class="tt-tyre">${tyre}</td>${hist ? `<td class="hide-sm"><span class="stint-hist">${(r.stints || []).map((x) => `<i class="tyre-${esc(String(x.c || "").toLowerCase())}" style="flex-grow:${x.laps}" title="${esc(String(x.c || "").toLowerCase())} · ${x.laps} laps"></i>`).join("")}</span></td>` : ""}<td class="num hide-xs">${r.pits || ""}</td></tr>`;
      }
      return `<tr title="${esc(r.name)} · ${esc(r.team)}">${pos}<td class="tt-who">${who}</td><td class="num ${r.fastest ? "t-purple" : ""}">${lapTime(r.best)}</td>
        <td class="num">${lead ? "" : gapTxt(r.gap)}</td><td class="hide-xs">${sectors}</td><td class="tt-tyre">${tyre}</td><td class="num hide-xs">${r.lap || ""}</td></tr>`;
    }).join("");

    if (t.weather) {
      const w = t.weather;
      wx.innerHTML = [["Air", w.air != null ? `${w.air.toFixed(0)}°` : "—"], ["Track", w.track != null ? `${w.track.toFixed(0)}°` : "—"],
                      ["Humidity", w.humidity != null ? `${w.humidity.toFixed(0)}%` : "—"], ["Wind", w.wind != null ? `${w.wind.toFixed(1)} m/s` : "—"],
                      ["Rain", w.rain ? "Yes" : "No"]].map(([k, v]) => `<div><dt>${k}</dt><dd class="num">${v}</dd></div>`).join("");
    }
    const fl = $(".fastest-lap"), pl = $(".pit-list");
    if (fl) {
      fl.hidden = !t.fastest;
      if (t.fastest) fl.innerHTML = `<i data-lucide="zap"></i><span>Fastest lap</span><b>${esc(t.fastest.code)}</b><b class="num t-purple">${lapTime(t.fastest.time)}</b><span class="muted">lap ${t.fastest.lap}</span>`;
    }
    if (pl) {
      pl.hidden = !(t.pit_stops && t.pit_stops.length);
      pl.querySelector("ol").innerHTML = (t.pit_stops || []).map((x) =>
        `<li><b>${esc(x.code)}</b><span class="muted">Lap ${x.lap ?? "—"}</span><span class="num">${x.dur != null ? x.dur.toFixed(1) + " s" : "—"}</span></li>`).join("");
    }
    if (window.lucide) window.lucide.createIcons();
    $(".rc-list").innerHTML = t.messages.map((m) =>
      `<li class="${m.flag ? "rc-flag rc-" + esc(String(m.flag).toLowerCase().replace(/\s+/g, "-")) : ""}"><time class="num muted">${clock(m.date)}${m.lap ? ` · L${m.lap}` : ""}</time><span>${esc(m.text)}</span></li>`).join("");
  }

  tcard && tcard.querySelectorAll("[data-gap]").forEach((b) => b.addEventListener("click", () => {
    gapMode = b.dataset.gap;
    tcard.querySelectorAll("[data-gap]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", x === b); });
    renderTiming(last);
  }));

  /* ------------------------------------------------------------ gap strip (Race tab) */
  /* Each driver as a dot on a 0..max seconds axis; labels stack into lanes so none overlap. */
  function renderGaps(t) {
    const block = document.getElementById("gap-block");
    if (!block) return;
    const rows = (t && t.rows || []).filter((r) => r.pos);
    if (!rows.length) { block.hidden = true; return; }
    block.hidden = false;
    const race = t.type === "Race";
    const num = (r) => typeof r.gap === "number" ? r.gap : null;
    const lead = rows[0];
    const timed = rows.filter((r) => r === lead || num(r) != null);
    const lapped = rows.filter((r) => r !== lead && num(r) == null && r.gap);
    const maxGap = Math.max(1, ...timed.map((r) => num(r) || 0));
    const step = [0.2, 0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120].find((s) => maxGap / s <= 6) || 120;
    const top = Math.ceil(maxGap / step) * step;
    const strip = block.querySelector(".gap-strip"), W = strip.clientWidth || 600;
    const LAP_ZONE = lapped.length ? 56 : 0, PADL = 18, PADR = 34 + LAP_ZONE;
    const xOf = (g) => PADL + (g / top) * (W - PADL - PADR);
    block.querySelector(".gap-note").textContent = race ? "seconds behind P1" : "seconds off the fastest lap";
    let ticks = "";
    for (let v = 0; v <= top + 1e-9; v += step) ticks += `<span class="gap-tick" style="left:${xOf(v)}px">${v ? "+" + (+v.toFixed(1)) : "0"}</span>`;
    if (LAP_ZONE) ticks += `<span class="gap-tick gap-lap" style="left:${W - LAP_ZONE / 2 - 10}px">Lapped</span>`;
    block.querySelector(".gap-axis").innerHTML = ticks;
    // Lane packing: lane i's last label end must be left of this label's start.
    const ends = [];
    const placed = [...timed.map((r) => ({ r, x: xOf(num(r) || 0) })),
                    ...lapped.map((r, i) => ({ r, x: W - LAP_ZONE + 10 + (i % 3) * 14 }))].sort((a, b) => a.x - b.x);
    const dots = block.querySelector(".gap-dots");
    const LABEL = 40;
    placed.forEach((p) => {
      let lane = ends.findIndex((e) => e <= p.x - 4);
      if (lane === -1) { lane = ends.length; ends.push(0); }
      ends[lane] = p.x + LABEL;
      p.lane = Math.min(lane, 5);
    });
    const lanes = Math.min(6, Math.max(1, ends.length));
    strip.style.setProperty("--lanes", lanes);
    const seen = new Set();
    placed.forEach(({ r, x, lane }) => {
      seen.add(String(r.n));
      let d = dots.querySelector(`[data-n="${r.n}"]`);
      if (!d) { d = document.createElement("div"); d.className = "gap-dot"; d.dataset.n = r.n; d.innerHTML = "<i></i><b></b>"; dots.appendChild(d); }
      d.style.transform = `translate(${x.toFixed(1)}px, ${(lanes - 1 - lane) * 20 + 4}px)`;
      d.querySelector("i").style.background = r.color;
      d.querySelector("b").textContent = r.code;
      d.title = `P${r.pos} ${r.name || r.code}: ${r === lead ? (race ? "leader" : "fastest") : (num(r) != null ? "+" + num(r).toFixed(3) + " s" : r.gap)}`;
    });
    dots.querySelectorAll(".gap-dot").forEach((d) => { if (!seen.has(d.dataset.n)) d.remove(); });
  }

  /* ------------------------------------------------------------ Race tab state */
  function setRaceState(isLive, w) {
    if (!pageEl) return;
    pageEl.classList.toggle("is-idle", !isLive);
    const badge = document.getElementById("live-badge"), ns = document.getElementById("not-started");
    if (badge) badge.hidden = !isLive;
    if (ns) {
      ns.hidden = isLive;
      const next = w && w.next;
      ns.querySelector(".ns-next").innerHTML = next ? `Next: <b>${esc(next.name)}</b> · ${fmtTime(next.start_utc)}` : (w && w.done ? "This weekend's sessions are over." : "");
    }
    if (tcard) tcard.hidden = !isLive;
    if (project) resize();
  }

  /* ------------------------------------------------------------ polling */
  /* Is any session of this weekend running (with a little slack either side)? */
  function sessionWindow() {
    const now = Date.now();
    const sched = (n.schedule || []).filter((s) => s.status !== "CANCELLED");
    for (const s of sched) {
      const a = Date.parse(s.start_utc) - 5 * 60e3, b = Date.parse(s.end_utc || s.start_utc) + 10 * 60e3;
      if (now >= a && now <= b) return { live: s };
    }
    const next = sched.find((s) => Date.parse(s.start_utc) > now);
    return { next, done: !next && sched.length };
  }

  async function poll() {
    clearTimeout(timer);
    const w = replay ? { live: { name: "Replay" } } : sessionWindow();
    const url = replay ? `/api/f1/live?session_key=${encodeURIComponent(replay.key)}&at=${new Date(replay.t0 + Date.now() - replay.wall0).toISOString()}`
                       : "/api/f1/live";
    let data = null;
    try { data = await (await fetch(url, { cache: "no-store" })).json(); } catch (e) { data = { state: "error" }; }
    last = data;
    if (raceMode) {
      // The schedule decides whether a session is on; OpenF1 decides whether we get its data.
      const isLive = data.state === "live" || data.state === "locked" || !!(w.live && !replay);
      setRaceState(isLive, w);
      if (data.state === "live") { renderTiming(data); renderGaps(data.timing); }
      else {
        renderGaps(null);
        if (isLive) renderTiming({ state: "locked", has_key: data.has_key, session: data.session && data.state === "locked" ? data.session : { name: w.live.name } });
      }
    } else {
      renderTiming(data);
    }

    if (w.live) {
      if (data.state === "live" && (replay || !track || !track.circuit_key || data.session.circuit_key === track.circuit_key)) {
        drawCars(data.cars || []);
        setStatus(`<span class="pill pill-live"><span class="dot"></span>${replay ? "Replay" : "Live"}</span> <b>${esc(data.session.name)}</b> · ${(data.cars || []).length} cars on track`, true);
      } else if (data.state === "locked") {
        clearCars();
        setStatus(`<b>${esc(w.live.name)}</b> is running, but OpenF1 only shares live car positions with account holders. Positions appear once it's over.`);
      } else {
        clearCars();
        setStatus(`<b>${esc(w.live.name)}</b> · ${data.state === "error" ? "live data unavailable right now" : "waiting for live positions…"}`);
      }
      timer = setTimeout(poll, document.hidden ? 15000 : POLL_MS);
      return;
    }
    clearCars();
    if (raceMode) setStatus("");
    else if (w.next) setStatus(`Next: <b>${esc(w.next.name)}</b> · ${fmtTime(w.next.start_utc)}. Cars appear here live once it starts.`);
    else setStatus(w.done ? "Weekend complete." : "");
    // Sleep until the next session's window opens (re-check at least every 10 minutes).
    const wait = w.next ? Date.parse(w.next.start_utc) - 5 * 60e3 - Date.now() : 6e5;
    timer = setTimeout(poll, Math.min(Math.max(wait, 1000), 6e5));
  }

  /* MotoGP Race tab: live timing from /api/motogp/live (MotoGP's free live-timing feed). The feed covers
     whichever class is on track, so the feed (not this page's class schedule) decides when a session is live. */
  function motogpRace() {
    const box = document.getElementById("mgp-timing");
    const force = qs.get("timing") === "1";               // show the latest feed even when nothing is running (testing)
    const sched = (n.schedule || []).filter((x) => x.status !== "CANCELLED");
    let mode = "int", lastData = null, timer2 = null;

    function feedIsLive(d) {
      if (!d || d.state !== "live" || !d.session) return false;
      const a = Date.parse(d.session.event_start), b = Date.parse(d.session.event_end), now = Date.now();
      return !(a && b) || (now >= a - 36e5 && now <= b + 36e5);  // the feed can hold an old event
    }

    function render(d, live) {
      if (!box) return;
      const s = d.session || {}, $ = (q) => box.querySelector(q);
      $(".timing-meta").innerHTML = `${live ? `<span class="pill pill-live"><span class="dot"></span>Live</span>` : `<span class="pill">Final</span>`} ` +
        `<b>${esc(s.category || "")} ${esc(s.short || s.name || "")}</b> <span class="muted">· ${esc(s.event || "")}</span>`;
      $("thead").innerHTML = `<tr><th class="num">Pos</th><th>Rider</th><th class="num">${mode === "int" ? "Interval" : "Leader"}</th><th class="num">Best lap</th><th class="num hide-xs">Last lap</th><th class="num">Laps</th></tr>`;
      $("tbody").innerHTML = (d.rows || []).map((r, i) => {
        const g = mode === "int" ? r.int : r.gap;
        const gap = i === 0 ? '<span class="muted">Leader</span>' : (g && g !== "0.000" ? `+${esc(g)}` : "");
        return `<tr title="${esc(r.name)} · ${esc(r.team)}"><td class="num tt-pos">${r.pos ?? i + 1}</td>
          <td class="tt-who"><span class="tt-bar" style="background:${esc(r.color)}"></span><b>${esc(r.code)}</b><span class="muted num small">${esc(r.n || "")}</span>${r.in_pit ? '<span class="pit-tag">PIT</span>' : ""}</td>
          <td class="num">${gap}</td><td class="num ${i === 0 ? "t-purple" : ""}">${esc(r.best || "—")}</td>
          <td class="num hide-xs">${esc(r.last || "—")}</td><td class="num">${r.laps ?? ""}</td></tr>`;
      }).join("");
    }

    async function tick() {
      clearTimeout(timer2);
      let d = null;
      try { d = await (await fetch("/api/motogp/live", { cache: "no-store" })).json(); } catch (e) { d = null; }
      lastData = d;
      const live = feedIsLive(d), show = live || (force && d && d.rows && d.rows.length);
      const now = Date.now(), next = sched.find((x) => Date.parse(x.start_utc) > now);
      pageEl && pageEl.classList.toggle("is-idle", !show);
      const badge = document.getElementById("live-badge"), ns = document.getElementById("not-started");
      if (badge) badge.hidden = !live;
      if (ns) {
        ns.hidden = !!show;
        ns.querySelector("strong").textContent = "Session Not Started Yet";
        ns.querySelector(".ns-next").innerHTML = next ? `Next: <b>${esc(next.name)}</b> · ${fmtTime(next.start_utc)}` : "";
      }
      if (box) box.hidden = !show;
      if (show) render(d, live);
      timer2 = setTimeout(tick, live ? 5000 : 60000);
    }

    box && box.querySelectorAll("[data-gap]").forEach((b) => b.addEventListener("click", () => {
      mode = b.dataset.gap;
      box.querySelectorAll("[data-gap]").forEach((x) => { x.classList.toggle("is-active", x === b); x.setAttribute("aria-selected", x === b); });
      if (lastData) render(lastData, feedIsLive(lastData));
    }));
    document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
    tick();
  }

  async function init() {
    if (svg && circuit.track_url) {
      const url = replay && /^[a-z0-9-]+$/.test(qs.get("track") || "") ? `/static/tracks/${qs.get("track")}.json` : circuit.track_url;
      try {
        track = await (await fetch(url)).json();
        drawTrack();
        new ResizeObserver(resize).observe(svg);
      } catch (e) { setStatus("Track map unavailable."); }
    }
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
    poll();
  }
  if (isF1) init();
  else if (raceMode) motogpRace();
})();
