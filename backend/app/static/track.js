/* Track map card: white circuit outline + live car dots (F1, via /api/f1/live). */
(function () {
  const card = document.getElementById("track-card");
  if (!card) return;
  const D = JSON.parse(document.getElementById("dashboard-data").textContent);
  const n = D.next || {};
  const circuit = n.circuit || {};
  const svg = card.querySelector("svg.track-svg");
  const statusEl = card.querySelector(".track-status");
  const legendEl = card.querySelector(".track-legend");
  const NS = "http://www.w3.org/2000/svg";
  const SIZE = 1000, PAD = 60;          // normalised drawing box (viewBox units)
  const POLL_MS = 3000;
  let track = null, project = null, timer = null;
  const dots = new Map();                // driver number -> <g>
  // Replay a past session through the same code path: /f1?replay=<openf1 session_key>&at=<UTC ISO time>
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

  function setStatus(html, live) {
    statusEl.innerHTML = html;
    card.classList.toggle("is-live", !!live);
  }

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
  function unit() { return project ? project.w / Math.max(1, svg.clientWidth) : 1; }
  function resize() {
    const k = unit();
    svg.style.setProperty("--k", k);
    svg.querySelectorAll(".car circle").forEach((c) => c.setAttribute("r", 7 * k));
    svg.querySelectorAll(".car text").forEach((t) => { t.setAttribute("font-size", 13 * k); t.setAttribute("x", 10 * k); t.setAttribute("y", 4.5 * k); });
    svg.querySelectorAll(".corner").forEach((t) => t.setAttribute("font-size", 9 * k));
    svg.querySelectorAll(".track-line").forEach((p) => p.setAttribute("stroke-width", (p.classList.contains("under") ? 9 : 4) * k));
  }

  function drawTrack() {
    project = buildProjection(track.points, track.rotation || 0);
    svg.setAttribute("viewBox", `0 0 ${project.w.toFixed(0)} ${project.h.toFixed(0)}`);
    svg.innerHTML = "";
    const d = "M" + track.points.map((p) => project.fn(p).map((v) => v.toFixed(1)).join(",")).join("L") + "Z";
    el("path", { d, class: "track-line under" }, svg);
    el("path", { d, class: "track-line" }, svg);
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
    const layer = svg.querySelector("g.cars");
    const seen = new Set();
    const k = unit();
    for (const car of cars) {
      seen.add(car.n);
      let g = dots.get(car.n);
      if (!g) {
        g = el("g", { class: "car" }, layer);
        const title = el("title", {}, g);
        el("circle", { r: 7 * k }, g);
        el("text", { x: 10 * k, y: 4.5 * k, "font-size": 13 * k }, g);
        dots.set(car.n, g);
        title.textContent = car.name || car.code;
      }
      g.querySelector("circle").setAttribute("fill", car.color);
      g.querySelector("text").textContent = car.code;
      const [x, y] = project.fn([car.x, car.y]);
      g.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
    }
    for (const [num, g] of dots) if (!seen.has(num)) { g.remove(); dots.delete(num); }
    legendEl.innerHTML = cars.map((c) => `<span class="tl-item" title="${esc(c.name)}"><i style="background:${esc(c.color)}"></i>${esc(c.code)}</span>`).join("");
    legendEl.hidden = !cars.length;
  }

  function clearCars() {
    dots.forEach((g) => g.remove()); dots.clear();
    legendEl.innerHTML = ""; legendEl.hidden = true;
  }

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

  function idleStatus() {
    const w = sessionWindow();
    if (w.next) setStatus(`Next: <b>${esc(w.next.name)}</b> · ${fmtTime(w.next.start_utc)}. Cars appear here live once it starts.`);
    else if (w.done) setStatus("Weekend complete.");
    else setStatus("");
    return w;
  }

  async function poll() {
    clearTimeout(timer);
    const w = replay ? { live: { name: "Replay" } } : sessionWindow();
    if (!w.live) {
      clearCars(); idleStatus();
      // Wake up when the next session's window opens (if it's within a day).
      if (w.next) {
        const wait = Date.parse(w.next.start_utc) - 5 * 60e3 - Date.now();
        if (wait < 864e5) timer = setTimeout(poll, Math.max(wait, 1000));
      }
      return;
    }
    try {
      const url = replay ? `/api/f1/live?session_key=${encodeURIComponent(replay.key)}&at=${new Date(replay.t0 + Date.now() - replay.wall0).toISOString()}`
                         : "/api/f1/live";
      const r = await fetch(url, { cache: "no-store" });
      const data = await r.json();
      if (data.state === "live" && (replay || !track.circuit_key || data.session.circuit_key === track.circuit_key)) {
        drawCars(data.cars);
        setStatus(`<span class="pill pill-live"><span class="dot"></span>Live</span> <b>${esc(data.session.name)}</b> · ${data.cars.length} cars on track`, true);
      } else if (data.state === "locked") {
        clearCars();
        setStatus(`<b>${esc(w.live.name)}</b> is running, but OpenF1 only shares live car positions with account holders` +
          (data.has_key ? " (the configured OpenF1 login was refused)." : ". Positions appear here once the session is over."));
      } else {
        clearCars();
        setStatus(`<b>${esc(w.live.name)}</b> · waiting for live positions…`);
      }
    } catch (e) {
      setStatus(`<b>${esc(w.live.name)}</b> · live positions unavailable right now.`);
    }
    timer = setTimeout(poll, document.hidden ? 15000 : POLL_MS);
  }

  async function init() {
    if (D.series.slug !== "f1" || !circuit.track_url) return;   // MotoGP: static image in the template
    const url = replay && /^[a-z0-9-]+$/.test(qs.get("track") || "") ? `/static/tracks/${qs.get("track")}.json` : circuit.track_url;
    try {
      track = await (await fetch(url)).json();
    } catch (e) { setStatus("Track map unavailable."); return; }
    drawTrack();
    new ResizeObserver(resize).observe(svg);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
    poll();
  }
  init();
})();
