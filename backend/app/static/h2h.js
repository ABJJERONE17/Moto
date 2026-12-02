/* Head-to-head page: auto-submit pickers, points race chart. A = series slot 1, B = slot 2 everywhere. */
(() => {
  "use strict";
  const P = window.Paddock;
  P.$$("select[data-autosubmit]").forEach((s) => s.addEventListener("change", () => s.form.submit()));
  const D = P.pageData();
  if (!D) return;
  const mk = (c, key, slot, prog) => ({
    label: `${c.first_name} ${c.last_name}`, short: c.code || c.last_name, color: P.css(`--series-${slot}`),
    pts: [{ x: 0, y: 0 }, ...prog.map((p) => ({ x: p.round, y: p.points, tag: p.position ? `P${p.position}` : "" }))],
  });
  const names = Object.fromEntries(D.rounds.map((r) => [r.round, r.name]));
  P.responsive(() => P.lineChart(P.$("#h2h-chart"), {
    series: [mk(D.a, "a", 1, D.progression.a), mk(D.b, "b", 2, D.progression.b)],
    zero: true, aria: "Championship points after each round for both", xFmt: (v) => (v === 0 ? "" : `R${v}`),
    tipTitle: (x) => (x === 0 ? "Start" : `R${x}${names[x] ? " · " + names[x] : ""}`),
    tipVal: (p) => `${P.fmtPts(p.y)} pts`,
  }));
})();
