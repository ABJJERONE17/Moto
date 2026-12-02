/* Standings page: points progression with a picker (up to 8 lines, stable colours per entry). */
(() => {
  "use strict";
  const P = window.Paddock;
  const { $, esc } = P;
  const D = P.pageData();
  if (!D || !D.rows.length) return;
  const isTeam = D.kind === "teams";
  const MAX = 8;
  const key = (r) => (isTeam ? r.team.id : r.competitor.id);
  const name = (r) => (isTeam ? r.team.short_name : r.competitor.last_name);
  const short = (r) => (isTeam ? r.team.short_name : r.competitor.code || r.competitor.last_name);
  const rnd = Object.fromEntries(D.rounds.map((r) => [r.round, r]));
  const slots = new Map();
  D.rows.slice(0, 4).forEach((r, i) => slots.set(key(r), i + 1));
  const picker = $("#std-picker");

  function renderPicker() {
    picker.innerHTML = D.rows.map((r) => {
      const s = slots.get(key(r)), t = isTeam ? r.team : r.competitor.team;
      return `<button type="button" class="pick ${s ? "is-on" : ""}" data-id="${key(r)}" aria-pressed="${!!s}"
        style="--team:${t?.color};${s ? `--sel:var(--series-${s})` : ""}"><i class="stripe"></i><span class="num muted">${r.position}</span> ${esc(short(r))}</button>`;
    }).join("") + `<span class="muted small pick-note">${slots.size}/${MAX}</span>`;
  }
  picker.addEventListener("click", (ev) => {
    const b = ev.target.closest(".pick"); if (!b) return;
    const id = +b.dataset.id;
    if (slots.has(id)) slots.delete(id);
    else if (slots.size < MAX) slots.set(id, [1, 2, 3, 4, 5, 6, 7, 8].find((s) => ![...slots.values()].includes(s)));
    renderPicker(); draw();
  });

  function draw() {
    const series = D.rows.filter((r) => slots.has(key(r))).map((r) => ({
      label: `P${r.position} ${name(r)}`, short: short(r), color: P.css(`--series-${slots.get(key(r))}`),
      pts: [{ x: 0, y: 0 }, ...r.rounds.map((x) => ({ x: x.round, y: x.cumulative, tag: x.scored ? `+${P.fmtPts(x.scored)}` : "" }))],
    }));
    P.lineChart($("#std-chart"), {
      series, zero: true, sortTip: true, aria: "Championship points after each round", empty: "Pick an entry above.",
      xFmt: (v) => (v === 0 ? "" : `R${v}`), tipTitle: (x) => (x === 0 ? "Start" : `R${x} · ${rnd[x]?.name || ""}`),
      tipVal: (p) => `${P.fmtPts(p.y)} pts`,
    });
  }
  renderPicker();
  P.responsive(draw);
})();
