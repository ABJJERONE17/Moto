/* Race-weekend page: F1 sessions whose results aren't stored yet are filled from OpenF1
   (/api/f1/session-timing): final classification once over, refreshed every 10 s while live. */
(function () {
  const boxes = document.querySelectorAll(".of-timing[data-start]");
  if (!boxes.length) return;
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const lap = (s) => { if (s == null) return "—"; const m = Math.floor(s / 60), r = s - m * 60; return m ? `${m}:${r.toFixed(3).padStart(6, "0")}` : r.toFixed(3); };
  const gap = (g) => g == null ? "" : typeof g === "number" ? (g ? `+${g.toFixed(3)}` : "") : esc(g);
  const TYRE = { SOFT: "S", MEDIUM: "M", HARD: "H", INTERMEDIATE: "I", WET: "W" };

  function render(box, data) {
    const t = data.timing;
    if (!t || !t.rows || !t.rows.length) {
      box.innerHTML = `<p class="empty">${data.state === "locked"
        ? "This session is running; OpenF1 shares live data only with account holders. Results appear here once it ends."
        : "Results for this session aren't available yet."}</p>`;
      return false;
    }
    const race = t.type === "Race", live = data.state === "live";
    const head = race
      ? `<tr><th class="num">Pos</th><th>Driver</th><th class="hide-sm">Team</th><th class="num">Gap</th><th class="num hide-sm">Best lap</th><th class="num">Laps</th><th>Tyres</th><th class="num hide-sm">Pits</th></tr>`
      : `<tr><th class="num">Pos</th><th>Driver</th><th class="hide-sm">Team</th><th class="num">Best lap</th><th class="num">Gap</th><th class="num">Laps</th><th>Tyres</th></tr>`;
    const rows = t.rows.map((r, i) => {
      const who = `<span class="tt-who"><span class="tt-bar" style="background:${esc(r.color)}"></span><b>${esc(r.code)}</b><span class="muted hide-sm of-name">${esc(r.name)}</span></span>`;
      const tyres = `<span class="tt-tyre">${(r.stints && r.stints.length ? r.stints : (r.tyre ? [{ c: r.tyre }] : [])).map((x) =>
        `<span class="tyre tyre-${esc(String(x.c || "").toLowerCase())}" title="${esc(String(x.c || "").toLowerCase())}${x.laps ? " · " + x.laps + " laps" : ""}">${TYRE[x.c] || "?"}</span>`).join("")}</span>`;
      const best = `<td class="num ${r.fastest ? "t-purple" : ""}">${lap(r.best)}</td>`;
      return race
        ? `<tr><td class="num tt-pos">${r.pos ?? i + 1}</td><td>${who}</td><td class="hide-sm muted">${esc(r.team)}</td><td class="num">${i ? gap(r.gap) : "Leader"}</td>${best.replace('<td class="num', '<td class="num hide-sm')}<td class="num">${r.lap || ""}</td><td>${tyres}</td><td class="num hide-sm">${r.pits || ""}</td></tr>`
        : `<tr><td class="num tt-pos">${r.pos ?? i + 1}</td><td>${who}</td><td class="hide-sm muted">${esc(r.team)}</td>${best}<td class="num">${i ? gap(r.gap) : ""}</td><td class="num">${r.lap || ""}</td><td>${tyres}</td></tr>`;
    }).join("");
    box.innerHTML = `<p class="of-note small">${live ? '<span class="pill pill-live"><span class="dot"></span>Live</span> ' : ""}` +
      `${live ? "Live timing" : "Unofficial classification"} from OpenF1${live ? ", updates every 10 s" : "; the official results replace it after the next data update"}.</p>` +
      `<div class="table-wrap"><table class="timing of-table"><thead>${head}</thead><tbody>${rows}</tbody></table></div>`;
    return live;
  }

  async function load(box) {
    try {
      const data = await (await fetch(`/api/f1/session-timing?start=${encodeURIComponent(box.dataset.start)}`, { cache: "no-store" })).json();
      if (render(box, data) || data.state === "locked") setTimeout(() => load(box), 10000);
    } catch (e) {
      box.innerHTML = `<p class="empty">Couldn't reach OpenF1 right now.</p>`;
    }
  }
  boxes.forEach(load);
})();
