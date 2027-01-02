// -------------------------------------------------------------------------
// Chart creation
// -------------------------------------------------------------------------

// ---- The chart system ----------------------------------------------------
// Every chart on the site (Overview and the run page) is drawn from the one set
// of defaults, helpers and plugin below, so a chart's own code says only what
// is particular to it: its data, its tooltip, its scales' ranges.
//
// Canvas can't read CSS variables, so the colours are the tokens' values
// (dashboard.css :root): CHART_UI.text is --text-dim, .faint is --text-faint.
const CHART_UI = {
  text: "#c9c4e2",                       // ticks, legends, axis titles (14px)
  faint: "#a39dc6",                      // game-patch labels
  grid: "rgba(140, 125, 200, 0.14)",     // horizontal grid
  patchLine: "rgba(163, 157, 198, 0.55)",
  ref: "rgba(201, 196, 226, 0.78)",      // reference / benchmark lines, dashed
  cross: "rgba(247, 245, 255, 0.28)",    // hover crosshair
  ring: "#fff",                          // a hovered point's ring
};
const CHART_LINE = 3, CHART_REF_LINE = 2, CHART_POINT = 4, CHART_POINT_HOVER = 7, CHART_FILL_TOP = 0.12, CHART_DIM = 0.45;
const CHART_REF_DASH = [8, 6];

// Chart.js defaults its labels to Helvetica/Arial. Every chart on the page is
// a label next to other labels, so inherit the page's own stack (body,
// dashboard.css) instead of rendering the data in a second typeface.
Chart.defaults.font.family = '"Segoe UI", system-ui, sans-serif';
// Canvas text can't read dashboard.css's type scale, so this is --fs-xs (the 14px floor) in px.
Chart.defaults.font.size = 14;
Chart.defaults.color = CHART_UI.text;
Chart.defaults.borderColor = CHART_UI.grid;
Chart.defaults.animation = false;
Chart.defaults.scale.grid.color = CHART_UI.grid;
Chart.defaults.scale.grid.lineWidth = 1;
Chart.defaults.scale.border.display = false;
Chart.defaults.scale.ticks.color = CHART_UI.text;
Chart.defaults.scale.title.color = CHART_UI.text;
Chart.defaults.scales.category.ticks.color = CHART_UI.text;
// Lines: 3px, straight segments (every point is its own floor or count), 4px points, a white ring when hovered.
Chart.defaults.elements.line.borderWidth = CHART_LINE;
Chart.defaults.elements.line.tension = 0;
Chart.defaults.elements.point.radius = CHART_POINT;
Chart.defaults.elements.point.hoverRadius = CHART_POINT_HOVER;
Chart.defaults.elements.point.hoverBorderWidth = 2;
Chart.defaults.elements.point.hoverBorderColor = CHART_UI.ring;
Chart.defaults.elements.bar.borderRadius = 6;
Chart.defaults.elements.bar.borderSkipped = false;
// Legends sit on top, left-aligned, led by the series' own point shape.
Chart.defaults.plugins.legend.align = "start";
Chart.defaults.plugins.legend.labels.usePointStyle = true;
Chart.defaults.plugins.legend.labels.boxWidth = 9;
Chart.defaults.plugins.legend.labels.boxHeight = 9;
Chart.defaults.plugins.legend.labels.padding = 16;
Chart.defaults.plugins.legend.labels.font = { weight: 600 };
Chart.defaults.plugins.legend.labels.color = CHART_UI.text;

// A color with another alpha: "#rrggbb" or any CSS color the canvas can parse.
const chartAlpha = (() => {
  let probe = null;
  return (color, alpha) => {
    probe ||= document.createElement("canvas").getContext("2d");
    probe.fillStyle = "#000";
    probe.fillStyle = color;
    const v = String(probe.fillStyle);
    if (v[0] === "#") {
      const n = parseInt(v.slice(1), 16);
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
    }
    return v.replace(/^rgba?\(([^)]+)\)/, (m, p) => `rgba(${p.split(",").slice(0, 3).join(",")},${alpha})`);
  };
})();

// The area under a line: the line's color fading from CHART_FILL_TOP at the top of the plot to nothing at
// the bottom. A scriptable backgroundColor for a `fill` dataset.
const chartGradient = color => ctx => {
  const { chart } = ctx, area = chart.chartArea;
  if (!area) return "rgba(0,0,0,0)";
  const g = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
  g.addColorStop(0, chartAlpha(color, CHART_FILL_TOP));
  g.addColorStop(1, chartAlpha(color, 0));
  return g;
};

// A reference or benchmark line (an average win, the max HP): 2px, dashed, lavender, no points. `ref` also
// keeps it out of the hover emphasis.
const chartRefLine = (extra = {}) => ({
  ref: true, borderColor: CHART_UI.ref, borderWidth: CHART_REF_LINE, borderDash: CHART_REF_DASH,
  pointRadius: 0, pointHoverRadius: 0, fill: false, ...extra,
});

// A line that skips months or floors with no data: 1.5px, dashed, 60% of its color; the stretches
// between adjacent points keep the dataset's own look. Needs spanGaps.
const chartGapSegment = color => {
  const gap = c => !!(c.p0 && c.p0.skip) || !!(c.p1 && c.p1.skip) || c.p0DataIndex + 1 !== c.p1DataIndex;
  return {
    borderDash: c => gap(c) ? [6, 5] : undefined,
    borderWidth: c => gap(c) ? CHART_LINE / 2 : (c.chart.data.datasets[c.datasetIndex].borderWidth ?? CHART_LINE),
    borderColor: c => gap(c) ? chartAlpha(color, 0.6) : undefined,
  };
};

// The same shapes for the same acts everywhere (circle, triangle, square) on top of their colour, so
// the legend and the lines read without colour.
const ACT_POINTS = { 1: "circle", 2: "triangle", 3: "rect" };
const actSeriesStyle = (act, color) => ({
  borderColor: color, backgroundColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
  pointStyle: ACT_POINTS[act] || "circle", pointRadius: act === 2 ? 5.5 : 4.5, pointHoverRadius: 8, clip: false,
});

// drawImage throws InvalidStateError for an image the browser holds as broken. Chart.js draws point
// images itself, so the guard sits on each chart's context: that one picture is left out, and each
// such image is reported once.
const brokenImagesReported = new Set(), guardedContexts = new WeakSet();
const safeDrawPlugin = {
  id: "smstSafeDraw",
  beforeInit({ ctx }) {
    if (guardedContexts.has(ctx)) return;
    guardedContexts.add(ctx);
    const draw = ctx.drawImage;
    ctx.drawImage = function (img, ...rest) {
      try {
        draw.call(this, img, ...rest);
      } catch (e) {
        if (e.name !== "InvalidStateError") throw e;
        if (brokenImagesReported.has(img.src)) return;
        brokenImagesReported.add(img.src);
        if (typeof reportError === "function") reportError(e);
      }
    };
  },
};
Chart.register(safeDrawPlugin);

// Shared by every chart through Chart.register:
//  - a crosshair at the hovered x on line charts that read by index;
//  - on a chart with two or more data lines, the line nearest the pointer goes one px wider and the
//    others fade to CHART_DIM (back to normal when the pointer leaves);
//  - for a dataset with `areaRuns` (a color), the area under it, drawn only across runs of adjacent
//    points, so a stretch that skips months stays unfilled.
// Every chart canvas gets an accessible name, from the headings around it: the panel's title and the
// nearest heading above the chart (a character's name on a small multiple, "HP by floor" in a run's
// panel). A canvas that already has a label keeps it. tools/check_charts.py fails on an unnamed one.
const headingText = el => (el?.textContent || "").replace(/\s+/g, " ").trim();
function chartAccessibleName(canvas) {
  const wrap = canvas.closest(".chart-wrap, .multiple-plot") || canvas;
  let near = null;
  for (let el = wrap; el && !near; el = el.previousElementSibling)
    if (/^H[2-4]$/.test(el.tagName) || el.classList?.contains("party-member")) near = el;
  if (!near) near = wrap.parentElement?.querySelector(":scope > h2, :scope > h3, :scope > h4");
  const box = canvas.closest(".chart-box");
  const title = box ? box.querySelector(":scope > h2") : null;
  const parts = [headingText(title), headingText(near)].filter((t, i, all) => t && all.indexOf(t) === i);
  return parts.join(", ") || canvas.id || "Chart";
}
Chart.register({
  id: "smstChartName",
  beforeInit(chart) {
    const canvas = chart.canvas;
    if (canvas.getAttribute("aria-label")) return;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", chartAccessibleName(canvas));
  },
});

Chart.register({
  id: "smstChart",
  afterEvent(chart, args) {
    const area = chart.chartArea, x = chart.scales.x;
    if (!area || !x || chart.config.type !== "line") return;
    const st = chart.$hover ||= { x: null, near: null };
    const e = args.event;
    if (e.type === "mouseout" || !args.inChartArea) {
      if (st.x != null || st.near != null) { st.x = null; setNearLine(chart, st, null); args.changed = true; }
      return;
    }
    if (e.type !== "mousemove" || !x.getValueForPixel) return;
    const i = Math.round(x.getValueForPixel(e.x));
    let px = null, near = null;
    if (chart.options.interaction?.mode === "index" && i >= 0 && i < chart.data.labels.length) px = x.getPixelForValue(i);
    const lines = lineDatasets(chart);
    if (lines.length >= 2) {
      let best = Infinity;
      lines.forEach(k => {
        const p = chart.getDatasetMeta(k).data[i];
        if (!p || chart.data.datasets[k].data[i] == null) return;
        const dy = Math.abs(p.y - e.y);
        if (dy < best) { best = dy; near = k; }
      });
    }
    if (px !== st.x || near !== st.near) { st.x = px; setNearLine(chart, st, near); args.changed = true; }
  },
  beforeDatasetsDraw(chart) {
    const x = chart.$hover?.x, area = chart.chartArea;
    if (x == null) return;
    const { ctx } = chart;
    ctx.save();
    ctx.strokeStyle = CHART_UI.cross;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, area.top);
    ctx.lineTo(x, area.bottom);
    ctx.stroke();
    ctx.restore();
  },
  beforeDatasetDraw(chart, args) {
    const d = chart.data.datasets[args.index], near = chart.$hover?.near;
    chart.$dimmed = near != null && !d.ref && d.showLine !== false && args.index !== near;
    chart.ctx.save();
    if (chart.$dimmed) chart.ctx.globalAlpha = CHART_DIM;
    if (d.areaRuns) drawAreaRuns(chart, args.index, d);
  },
  afterDatasetDraw(chart) { chart.ctx.restore(); },
});
// The datasets a hover can single out: the data lines, not the reference lines or stacked bands.
function lineDatasets(chart) {
  const sets = chart.data.datasets;
  if (sets.some(d => d.stack != null)) return [];
  return sets.map((d, k) => k).filter(k => {
    const d = sets[k];
    return (d.type || chart.config.type) === "line" && !d.ref && d.showLine !== false && chart.isDatasetVisible(k);
  });
}
function setNearLine(chart, st, near) {
  if (near === st.near) return;
  st.near = near;
  chart.data.datasets.forEach((d, k) => {
    if (d.ref) return;
    d.$width ??= d.borderWidth ?? CHART_LINE;
    d.borderWidth = k === near ? d.$width + 1 : d.$width;
  });
  chart.update("none");
}
function drawAreaRuns(chart, k, d) {
  const pts = chart.getDatasetMeta(k).data, area = chart.chartArea, y = chart.scales.y, { ctx } = chart;
  if (!area || !pts.length) return;
  const base = Math.min(area.bottom, Math.max(area.top, y.getPixelForValue(Math.max(0, y.min))));
  const g = ctx.createLinearGradient(0, area.top, 0, area.bottom);
  g.addColorStop(0, chartAlpha(d.areaRuns, CHART_FILL_TOP));
  g.addColorStop(1, chartAlpha(d.areaRuns, 0));
  ctx.fillStyle = g;
  let i = 0;
  while (i < pts.length - 1) {
    if (pts[i].skip || pts[i + 1].skip) { i++; continue; }
    let j = i + 1;
    while (j + 1 < pts.length && !pts[j + 1].skip) j++;
    ctx.beginPath();
    ctx.moveTo(pts[i].x, base);
    for (let n = i; n <= j; n++) ctx.lineTo(pts[n].x, pts[n].y);
    ctx.lineTo(pts[j].x, base);
    ctx.closePath();
    ctx.fill();
    i = j + 1;
  }
}

// Shared y-axis config for win-% charts: cap at 105 for headroom above 100,
// hide the 105 tick label, and force a 100 tick to always exist
const WIN_PCT_Y_AXIS = {
  max: 105,
  ticks: { stepSize: 25, callback: v => v <= 100 ? v : null },
  afterBuildTicks: axis => {
    if (!axis.ticks.some(t => t.value === 100))
      axis.ticks.push({ value: 100 });
  },
};

// Six small multiples (one per character, in the character's color) share one layout: a name heading
// over a plot, the same 0-100 win % axis in all of them. `cells` builds them once, in `host`; the chart
// in each is updated, not rebuilt, when the filters change.
// `panels` ([{ key, label }], optional) stacks several plots in one cell instead of one: each gets its own
// canvas under `canvases[key]`, with `label` (if any) above it.
function makeMultiples(host, idPrefix, panels = null) {
  return DATA.characters.map(char => {
    const cell = document.createElement("div");
    const id = `${idPrefix}-${String(char || "").toLowerCase()}`;
    cell.className = "multiple";
    const plot = panels
      ? `<div class="multiple-plot multiple-stack">${panels.map(p =>
          `<div class="multiple-panel multiple-panel-${p.key}">${p.label ? `<span class="panel-label">${p.label}<span class="panel-value"></span></span>` : ""}<div class="panel-canvas"><canvas id="${id}-${p.key}"></canvas></div></div>`).join("")}</div>`
      : `<div class="multiple-plot"><canvas id="${id}"></canvas></div>`;
    cell.innerHTML = `<h4 class="multiple-head">${charLabelHtml(char, true)}</h4>${plot}`;
    host.appendChild(cell);
    const canvases = {};
    if (panels) panels.forEach(p => {
      const canvas = cell.querySelector(`#${id}-${p.key}`);
      canvas.setAttribute("role", "img");
      canvas.setAttribute("aria-label", `${headingText(cell.querySelector("h4"))}, ${p.label || p.key}`);
      canvases[p.key] = canvas;
    });
    return { char, cell, canvas: cell.querySelector("canvas"), canvases };
  });
}

const fmtHrsMin = m => {
  if (m == null) return "—";
  const totalMin = Math.round(m);
  return totalMin >= 60 ? `${Math.floor(totalMin/60)}h ${totalMin%60}m` : `${totalMin}m`;
};
const fmtHrsMinSec = m => {
  if (m == null) return "—";
  const totalSec = Math.round(m * 60);
  const h = Math.floor(totalSec / 3600);
  const min = Math.floor((totalSec % 3600) / 60);
  const sec = totalSec % 60;
  return h > 0 ? `${h}h ${min}m ${sec}s` : `${min}m ${sec}s`;
};

// Single shared pattern for every chart/table tooltip in the dashboard:
// a "Label: value" line per stat, then a "Runs: N" line (collapsed with the
// win/loss record when available) last.
const runsRecord = (n, wins, losses) =>
  wins != null && losses != null ? `Runs: ${n} (${fmtRecord(wins, losses)})` : `Runs: ${n}`;

// An ascension axis shows Dread as the game's own gem, not the word: the tick's text is left
// empty and the gem is drawn in its place, which also keeps "10" and Dread apart on a phone.
const DREAD_GEM = new Image();
DREAD_GEM.src = "/ui_icons/dread.png";
function ascTickLabel(value) {
  const label = this.getLabelForValue(value);
  return label === "Dread" ? "" : label;
}
// The gem, h px tall, centred on cx with its top at y.
function drawDreadGem(ctx, cx, y, h) {
  const w = h * DREAD_GEM.naturalWidth / DREAD_GEM.naturalHeight;
  ctx.drawImage(DREAD_GEM, cx - w / 2, y, w, h);
}
const dreadGemTick = {
  id: "dreadGemTick",
  afterDraw(chart) {
    const x = chart.scales.x, at = chart.data.labels.indexOf("Dread");
    if (at < 0 || !DREAD_GEM.naturalWidth) return;
    drawDreadGem(chart.ctx, x.getPixelForValue(at), x.top + 10, 18);
  },
};

// Win % by ascension: one small bar chart per character, side by side in the same
// 0-100 axis. A character with no runs at an ascension gets no bar there (null),
// not a 0% one.
const ascWinCharts = makeMultiples(document.getElementById("ascWinGrid"), "ascWinChart").map(({ char, canvas }) =>
  new Chart(canvas, {
    type: "bar",
    data: {
      labels:   DATA.ascensions.map(asc => asc === DREAD_ASC ? "Dread" : asc),
      datasets: [],
    },
    plugins: [dreadGemTick],
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { right: 8 } },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: ctx => ctx[0].label === "Dread" ? "Dread" : `Ascension ${ctx[0].label}`,
            label: ctx => {
              const n = ctx.dataset.runCounts?.[ctx.dataIndex] ?? 0;
              const w = ctx.dataset.winCounts?.[ctx.dataIndex] ?? 0;
              return ` ${ctx.dataset.label} — ${ctx.parsed.y}% (${fmtRecord(w, n - w)})`;
            },
          },
        },
      },
      scales: {
        x: {
          grid:  { display: false },
          ticks: { autoSkip: false, maxRotation: 0, callback: ascTickLabel },
          title: { display: true, text: "Ascension" },
        },
        y: {
          title:       { display: true, text: "Win %" },
          beginAtZero: true,
          ...WIN_PCT_Y_AXIS,
        },
      },
    },
  }));

function aggregateAscBarDatasets(filteredRuns) {
  const byCharAsc = {};
  filteredRuns.forEach(run => {
    const bucket = (byCharAsc[run.char] ??= {});
    const b = (bucket[runAsc(run)] ??= { wins: 0, runs: 0 });
    b.runs += 1;
    if (run.won) b.wins += 1;
  });

  return DATA.characters.map(char => {
    const color = charColor(char);
    const bucket = byCharAsc[char] || {};
    const cells = DATA.ascensions.map(asc => bucket[asc] || { wins: 0, runs: 0 });
    return {
      label: fmtCharName(char),
      data:      cells.map(b => winPctNum(b.wins, b.runs)),
      runCounts: cells.map(b => b.runs),
      winCounts: cells.map(b => b.wins),
      backgroundColor: color,
    };
  });
}

function updateAscWinChart(filteredRuns) {
  const datasets = aggregateAscBarDatasets(filteredRuns);
  ascWinCharts.forEach((chart, i) => {
    chart.data.datasets = [{ ...datasets[i], barPercentage: 0.72, categoryPercentage: 0.86 }];
    chart.update();
  });
}

// -------------------------------------------------------------------------
// Wins and drafting help (per character): three plots on one run-number axis, each character's own
// runs counted from its first (all of its history, before any filter, so a run keeps its number):
//  - win % over the last HELP_WINDOW runs the filters let through, from the window's first full run on (worked out
//    over the whole history, then cropped to the plotted range);
//  - between them, a step line of the highest ascension won so far (all of its history, before any filter);
//  - the number of suggestions the player asked the mod for in each run (every screen kind the mod logs), a dot
//    per run and a line of the average over the last HELP_ASKED_RUNS such runs (from the third run on). Only runs uploaded by a mod
//    version that offers suggestions count (helpCounted), with 0 when they hold no ask; other runs are gaps.
//    A run with a screen whose ask is not recorded (helpState: unknown) keeps its dot, counting confirmed asks only, and is left out of the average.
// Only a character with a counted run is shown, over the range from its first to its last counted run; the
// suggestions plot comes first, each character's own suggestions plot scales to its own most-asked run, and
// every panel's label carries that panel's current value, right-aligned in the character's colour.
// -------------------------------------------------------------------------
const HELP_WINDOW = 20;
const HELP_ASKED_RUNS = 10;
const HELP_PANELS = [{ key: "asked", label: "Suggestions asked" }, { key: "win", label: "Win %" }, { key: "first", label: "Highest ascension won" }];
// The first mod release that offers suggestions; a pre-release of it counts only when it logged help.
const HELP_FIRST_VERSION = [0, 0, 9];

// Whether the run came from the mod with suggestions available: it logged help, or the mod's version (run.mods)
// is the first suggestion release or later. A run without the mod (or from a mod before suggestions) is no count.
function helpCounted(run) {
  if (run.help && run.help.length) return true;
  const mod = (run.mods || []).find(m => m.id === "SlayMyStats");
  const parts = mod && /^v?(\d+)\.(\d+)\.(\d+)(-.*)?$/.exec(String(mod.version));
  if (!parts) return false;
  for (let i = 0; i < 3; i++) {
    const v = +parts[i + 1];
    if (v !== HELP_FIRST_VERSION[i]) return v > HELP_FIRST_VERSION[i];
  }
  return !parts[4];
}

// Suggestions in a run, by what is known of each screen: {asked, notAsked, unknown}. Counted over helpDrawn(run), the same
// normalized entry list the run page's header counts (run-help.js: one filter for no-choice and reward screens, the legacy
// map dedupe, merged repeats), with helpState telling asked / notAsked / unknown, so the two cannot differ.
const helpAsks = run => helpAskCounts(helpDrawn(run));

// A y axis from 0 to a round maximum with at most four steps.
function helpNiceMax(top) {
  for (let m = 1; ; m *= 10) {
    const step = [1, 2, 5].map(f => f * m).find(st => top <= 4 * st);
    if (step) return { step, max: Math.max(Math.ceil(top / step), 1) * step };
  }
}
const HELP_AXIS_W = 44;        // the y axes are one width in all three plots, so their x axes line up
const HELP_TICK = { color: "#d8d4ee", font: { size: 13 }, padding: 10 };   // y ticks: larger and brighter than the other charts' (14px axes elsewhere)
const HELP_LINE_W = 3;         // one line weight on every plot
const HELP_FILL_ALPHA = "26";  // the soft fill under the win % and highest-ascension lines: the character's colour at 15%
const HELP_DOT_ALPHA = "99";   // the suggestions dots, 60%, so the average line stands out

// Per character: its runs oldest first, each run's number (1-based), and the highest ascension won so far at each run.
const HELP_DREAD_LEVEL = 14;   // where a Dread win sits on the highest-ascension plot (its asc stays DREAD_ASC)
const helpHistory = (() => {
  const byChar = {};
  [...DATA.runsData].sort((a, b) => a.ts - b.ts).forEach(run => { (byChar[run.char] ??= []).push(run); });
  const out = {};
  DATA.characters.forEach(char => {
    const runs = byChar[char] || [], no = new Map(), rises = [];
    let best = -1;
    runs.forEach((run, i) => {
      no.set(run, i + 1);
      if (run.won && runAsc(run) > best) { best = runAsc(run); rises.push({ x: i + 1, y: best === DREAD_ASC ? HELP_DREAD_LEVEL : best, asc: best }); }
    });
    out[char] = { runs, no, rises };
  });
  return out;
})();

const helpPlural = (n, one, many) => `${fmtInt(n)} ${n === 1 ? one : many}`;
const helpWinsText = (wins, runs) => `${helpPlural(wins, "win", "wins")} in ${helpPlural(runs, "run", "runs")}`;

// Highest ascension won: a step line on the same run-number scale as the plots above and below, always 0 to
// HELP_DREAD_TOP with the labels A0, A10 and the Dread level (HELP_DREAD_LEVEL, well above A10 so it never reads as
// A10): the gem is shown for every character as the next step up, and the line only reaches it after a Dread win.
// That level's label is the game's gem
// (js: drawDreadGem, as the ascension axes do, the tick's text left empty), lit as the summary lights a Dread win;
// the first Dread win is a normal point marker like the other rises (helpGemTick).
const HELP_GEM_H = 18;
const HELP_DREAD_TOP = 16;
const helpGemTick = {
  id: "helpGemTick",
  afterDraw(chart) {
    const y = chart.scales.y;
    if (!DREAD_GEM.naturalWidth) return;
    const ctx = chart.ctx;
    ctx.save();
    ctx.shadowColor = "rgba(80, 230, 220, 0.7)";   // .asc-dread-won
    ctx.shadowBlur = 6;
    drawDreadGem(ctx, chart.chartArea.left - 8 - HELP_GEM_H / 2, y.getPixelForValue(HELP_DREAD_LEVEL) - HELP_GEM_H / 2, HELP_GEM_H);
    ctx.restore();
  },
};
const helpFirstTicks = axis => { axis.ticks = [0, 10, HELP_DREAD_LEVEL].map(value => ({ value })); };

const helpYAxis = () => ({ min: 0, max: 100, ticks: { ...HELP_TICK, stepSize: 50 }, afterFit: axis => { axis.width = HELP_AXIS_W; } });
const helpXAxis = shown => ({
  type: "linear", min: 1, max: 2, grid: { display: false },
  ticks: shown ? { maxRotation: 0, precision: 0, maxTicksLimit: 6, padding: 10 } : { display: false },
  // A tick close to either end of a short range would print over the end's own label.
  afterBuildTicks: axis => { const gap = (axis.max - axis.min) * 0.1; axis.ticks = axis.ticks.filter(t => t.value === axis.min || t.value === axis.max || (t.value - axis.min >= gap && axis.max - t.value >= gap)); },
  title: shown ? { display: true, text: "Run number", padding: { top: 10 } } : { display: false },
});

// One hover for the three plots of a character: a crosshair at the hovered run on each (this plugin, driven by
// chart.$helpRun) and one box with the three stats of that run (helpHoverBox). The plots' own tooltips are off.
const helpCrosshair = {
  id: "helpCrosshair",
  afterDatasetsDraw(chart) {
    if (chart.$helpRun == null) return;
    const { top, bottom } = chart.chartArea, x = Math.round(chart.scales.x.getPixelForValue(chart.$helpRun)) + 0.5;
    const ctx = chart.ctx;
    ctx.save();
    ctx.strokeStyle = "rgba(247, 245, 255, 0.55)";
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.restore();
  },
};
const HELP_NO_TIP = { enabled: false, external: () => {} };

function makeHelpLine(canvas, color, spanGaps, shownX) {
  return new Chart(canvas, {
    type: "line",
    plugins: [helpCrosshair],
    data: { datasets: [{
      data: [], borderColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
      borderWidth: HELP_LINE_W, pointRadius: 0, spanGaps, clip: false,
      fill: "origin", backgroundColor: color + HELP_FILL_ALPHA,
    }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 6, right: 20, bottom: 8 } },
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: HELP_NO_TIP,
      },
      scales: { x: helpXAxis(shownX), y: helpYAxis() },
    },
  });
}

function makeAskedChart(canvas, color) {
  return new Chart(canvas, {
    type: "line",
    plugins: [helpCrosshair],
    data: { datasets: [
      { data: [], showLine: false, borderColor: color + HELP_DOT_ALPHA, backgroundColor: color + HELP_DOT_ALPHA, pointRadius: 3, pointHoverRadius: 5, pointHitRadius: 8, clip: false },
      { data: [], borderColor: color, backgroundColor: color, borderWidth: HELP_LINE_W, pointStyle: "line", pointRadius: ctx => ctx.dataset.data.length === 1 ? 7 : 0, pointHoverRadius: 7, pointHitRadius: 8, clip: false },
    ] },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 6, right: 20, bottom: 8 } },
      interaction: { mode: "nearest", axis: "x", intersect: false },   // the run under the pointer: its dot and the average there (like the sibling plots)
      plugins: { legend: { display: false }, tooltip: HELP_NO_TIP },
      scales: { x: helpXAxis(false), y: { ...helpYAxis(), max: 4, ticks: { ...HELP_TICK, stepSize: 1 } } },
    },
  });
}

const helpBox = document.getElementById("helpWinBox");
const helpCharts = makeMultiples(document.getElementById("helpWinGrid"), "helpWinChart", HELP_PANELS).map(({ char, cell, canvases }) => {
  const color = charColor(char);
  const count = document.createElement("p");
  count.className = "panel-count";
  count.hidden = true;
  cell.querySelector(".multiple-panel-win").appendChild(count);
  const first = new Chart(canvases.first, {
    type: "line",
    plugins: [helpGemTick, helpCrosshair],
    data: { datasets: [{
      data: [], borderColor: color, backgroundColor: color + HELP_FILL_ALPHA, borderWidth: HELP_LINE_W, stepped: "before", fill: "origin", spanGaps: false,
      pointRadius: ctx => ctx.raw && !ctx.raw.end ? 3 : 0,
      pointHoverRadius: ctx => ctx.raw && !ctx.raw.end ? 5 : 0,
      pointHitRadius: 10, clip: false,
    }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 10, right: 20, bottom: 8 } },
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: HELP_NO_TIP,
      },
      scales: {
        x: helpXAxis(true),
        y: {
          type: "linear", min: 0, max: HELP_DREAD_TOP, grid: { color: CHART_UI.grid },
          afterBuildTicks: helpFirstTicks,
          ticks: {
            ...HELP_TICK,
            callback: v => v === HELP_DREAD_LEVEL ? "" : `A${v}`,
          },
          afterFit: axis => { axis.width = HELP_AXIS_W; },
        },
      },
    },
  });
  const values = Object.fromEntries(HELP_PANELS.map(p => [p.key, cell.querySelector(`.multiple-panel-${p.key} .panel-value`)]));
  values.asked.style.color = values.win.style.color = values.first.style.color = color;
  return { win: makeHelpLine(canvases.win, color, true, false), first, asked: makeAskedChart(canvases.asked, color), count, cell, values };
});

function updateHelpWinCharts(filteredRuns) {
  const passing = new Set(filteredRuns), plans = [];
  DATA.characters.forEach(char => {
    const history = helpHistory[char], match = history.runs.filter(run => passing.has(run));
    const counted = match.filter(helpCounted), counts = counted.map(helpAsks);
    // A run with a screen whose ask is not recorded keeps its dot (confirmed asks only) but stays out of the average.
    const sure = counted.filter((run, j) => !counts[j].unknown), sureAsks = sure.map(run => counts[counted.indexOf(run)].asked);
    if (!counted.length) { plans.push(null); return; }
    // The plotted range: the character's first to last counted run, with its real run numbers.
    const lo = history.no.get(counted[0]), hi = history.no.get(counted[counted.length - 1]);
    const winPts = [], askedPts = [], askedAvg = [];
    for (let j = HELP_WINDOW - 1; j < match.length; j++) {
      const group = match.slice(j - HELP_WINDOW + 1, j + 1);
      const from = history.no.get(group[0]), to = history.no.get(group[HELP_WINDOW - 1]);
      if (to < lo || to > hi) continue;
      const wins = group.filter(run => run.won).length;
      winPts.push({ x: to, y: winPctNum(wins, HELP_WINDOW), from, to, text: helpWinsText(wins, HELP_WINDOW) });
    }
    // Suggestions asked: a dot per counted run, and from the third fully recorded run on the average of the last
    // HELP_ASKED_RUNS fully recorded runs (fewer until that many exist; the filtered ones, whatever runs lie between),
    // placed at the last run of the group.
    counted.forEach((run, j) => askedPts.push({ x: history.no.get(run), y: counts[j].asked, unknown: counts[j].unknown, text: helpDotText(history.no.get(run), counts[j]) }));
    for (let j = 2; j < sure.length; j++) {
      const n = Math.min(j + 1, HELP_ASKED_RUNS);
      const avg = sureAsks.slice(j - n + 1, j + 1).reduce((t, v) => t + v, 0) / n;
      const from = history.no.get(sure[j - n + 1]), to = history.no.get(sure[j]);
      askedAvg.push({ x: to, y: avg, text: `Runs ${from}–${to}: ${avg.toFixed(1)} asked per run (avg of ${n})` });
    }
    // Highest ascension won: the level reached before the range carries into its left edge, and the line holds
    // its last level to the right edge. Only the rises inside the range carry a point.
    const rises = history.rises.filter(r => r.x >= lo && r.x <= hi);
    const before = history.rises.filter(r => r.x < lo).pop();
    if (before && (!rises.length || rises[0].x > lo)) rises.unshift({ x: lo, y: before.y, asc: before.asc, end: true });
    const last = rises[rises.length - 1];
    if (last && last.x < hi) rises.push({ x: hi, y: last.y, asc: last.asc, end: true });
    plans.push({ lo, hi, winPts, rises, askedPts, askedAvg, short: match.length > 0 && match.length < HELP_WINDOW, match });
  });
  helpBox.hidden = !plans.some(Boolean);
  helpCharts.forEach((c, i) => {
    const plan = plans[i];
    c.cell.hidden = !plan;
    c.plan = plan;
    if (!plan) { helpHoverEnd(c); return; }
    // Under a full window there is no line to draw: the plain count says it.
    c.count.hidden = !plan.short;
    c.cell.querySelector(".multiple-panel-win .panel-canvas").hidden = plan.short;
    if (plan.short) c.count.textContent = helpWinsText(plan.match.filter(run => run.won).length, plan.match.length);
    const [min, max] = plan.lo === plan.hi ? [plan.lo - 1, plan.hi + 1] : [plan.lo, plan.hi];
    [[c.win, plan.winPts], [c.first, plan.rises], [c.asked, plan.askedPts]].forEach(([chart, data]) => {
      chart.data.datasets[0].data = data;
      chart.options.scales.x.min = min;
      chart.options.scales.x.max = max;
    });
    c.asked.data.datasets[1].data = plan.askedAvg;
    // Each character's suggestions plot scales to its own data.
    const nice = helpNiceMax(Math.max(0, ...plan.askedPts.map(pt => pt.y)));
    c.asked.options.scales.y.max = nice.max;
    c.asked.options.scales.y.ticks.stepSize = nice.step;
    // Each panel's label carries the current value: the last average, the last full window's win %, the highest ascension won.
    const last = a => a[a.length - 1], lastAvg = last(plan.askedAvg), lastWin = last(plan.winPts), lastRise = last(plan.rises);
    c.values.asked.textContent = lastAvg ? `${lastAvg.y.toFixed(0)} per run lately` : "";
    c.values.win.textContent = plan.short || !lastWin ? "" : `${lastWin.y}% (last ${fmtInt(HELP_WINDOW)} runs)`;
    c.values.first.innerHTML = lastRise ? ascHtml(lastRise.asc, "detail-run-dread", true) : "none";
    c.win.update();
    c.first.update();
    c.asked.update();
    helpHoverEnd(c);
  });
}

// ---- the synced hover ----
// Pointer over any of a character's three plots (mouse hover, or a touch / drag on a phone): the run nearest the
// pointer along x gets a crosshair on all three and one box with its three stats. The run is the plotted range's
// own run number; a stat the run has no value for says why.
const helpHover = { cell: null };
function helpHoverEnd(c) {
  [c.asked, c.win, c.first].forEach(chart => { if (chart.$helpRun != null) { chart.$helpRun = null; chart.draw(); } });
  if (helpHover.cell === c) { helpHover.cell = null; if (floatingTooltipEl) floatingTooltipEl.style.opacity = 0; }
}
function helpHoverHtml(c, run) {
  const { plan } = c, history = helpHistory[c.char];
  const row = (label, value, sub = "") =>
    `<div class="chart-tooltip-row"><span class="chart-tooltip-lines"><b>${label}:</b> ${value}${sub ? `<br><span class="help-tip-sub">${sub}</span>` : ""}</span></div>`;
  const ask = plan.askedPts.find(p => p.x === run), avg = plan.askedAvg.find(p => p.x === run), win = plan.winPts.find(p => p.x === run);
  const rise = history.rises.filter(r => r.x <= run).pop();
  return `<div class="chart-tooltip-title">Run ${run}</div>` +
    row("Suggestions asked", ask ? fmtInt(ask.y) + (ask.unknown ? ` · ${ask.unknown} screen${ask.unknown === 1 ? "" : "s"} not recorded` : "") : "no suggestions logged for this run",
      avg ? `${avg.y.toFixed(1)} per run over the last ${fmtInt(avg.text.match(/avg of (\d+)/)[1])} runs` : "") +
    row("Win %", win ? `${win.y}%` : `not shown for this run`,
      win ? `${win.text}, runs ${win.from}–${win.to}` : `needs ${fmtInt(HELP_WINDOW)} runs in the filters`) +
    row("Highest ascension won", rise ? ascHtml(rise.asc, "detail-run-dread", true) : "none yet", rise ? `first won on run ${rise.x}` : "");
}
function helpHoverAt(c, clientX, clientY) {
  const plan = c.plan;
  if (!plan) return;
  const rect = c.asked.canvas.getBoundingClientRect(), area = c.asked.chartArea, xs = c.asked.scales.x;
  const px = clientX - rect.left;
  if (px < area.left - 6 || px > area.right + 6) { helpHoverEnd(c); return; }
  const run = Math.min(plan.hi, Math.max(plan.lo, Math.round(xs.getValueForPixel(Math.min(area.right, Math.max(area.left, px))))));
  if (helpHover.cell && helpHover.cell !== c) helpHoverEnd(helpHover.cell);
  helpHover.cell = c;
  [c.asked, c.win, c.first].forEach(chart => { if (chart.$helpRun !== run) { chart.$helpRun = run; chart.draw(); } });
  const el = getFloatingTooltipEl();
  cancelTipHide();
  tipTrigger = null;
  el.classList.remove("tip-live", "chart-tooltip-rich");
  el.innerHTML = helpHoverHtml(c, run);
  unwatchPopup(el);
  el.style.opacity = 1;
  const x = rect.left + xs.getPixelForValue(run), stack = c.stack.getBoundingClientRect();
  placePopup(el, { left: x - 4, right: x + 4, top: stack.top, bottom: stack.bottom },
    { sides: ["right", "left", "above", "below"], gap: 12, center: { x, y: clientY }, keepOut: floatingWidgetRects() });
}
helpCharts.forEach(c => {
  c.char = DATA.characters[helpCharts.indexOf(c)];
  c.stack = c.cell.querySelector(".multiple-stack");
  const move = e => helpHoverAt(c, e.clientX, e.clientY);
  c.stack.addEventListener("pointermove", move);
  c.stack.addEventListener("pointerdown", move);
  c.stack.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") helpHoverEnd(c); });
});
// A touch has no leave: the box stays until the next touch elsewhere (or a scroll).
document.addEventListener("pointerdown", e => { if (helpHover.cell && !helpHover.cell.stack.contains(e.target)) helpHoverEnd(helpHover.cell); }, true);
window.addEventListener("scroll", () => { if (helpHover.cell) helpHoverEnd(helpHover.cell); }, { passive: true });

// -------------------------------------------------------------------------
// Win % by month (per character) — dotted vlines mark game version changes
// -------------------------------------------------------------------------

// Bucket key uses local-time year/month per the project's local-time convention
// for all date display/filtering.
function monthKey(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function monthLabel(key) {
  const [y, m] = key.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(undefined, { month: "short", year: "2-digit" });
}

// Groups filtered runs into chronological month buckets, computing win% per
// character per month, plus which builds were first seen in which month (for
// the version-change vlines). A build only counts as "new this month" if it
// has at least MIN_BUILD_RUNS runs total in the filtered set, to avoid noise
// from a handful of stray runs on a build that was barely played.
function aggregateMonthlyWinPct(filteredRuns) {
  const MIN_BUILD_RUNS = 3;
  const months = new Set();
  const byMonth = {}; // monthKey -> { [char]: {wins, total} }
  const buildTotals = {};
  const buildFirstTs = {}; // build -> earliest run.ts seen (exact date, not month-bucketed)

  filteredRuns.forEach(run => {
    const key = monthKey(run.ts);
    months.add(key);
    if (!byMonth[key]) byMonth[key] = {};
    if (!byMonth[key][run.char]) byMonth[key][run.char] = { wins: 0, total: 0 };
    const b = byMonth[key][run.char];
    b.total++;
    if (run.won) b.wins++;

    buildTotals[run.build] = (buildTotals[run.build] || 0) + 1;
    if (!buildFirstTs[run.build] || run.ts < buildFirstTs[run.build]) buildFirstTs[run.build] = run.ts;
  });

  const sortedMonths = [...months].sort();
  // Group first-seen builds by month index — a month can introduce more than
  // one build (e.g. a quick hotfix), so each index maps to a list, not a single build.
  const buildsByIndex = {};
  Object.entries(buildFirstTs)
    .filter(([build]) => buildTotals[build] >= MIN_BUILD_RUNS)
    .forEach(([build, ts]) => {
      const index = sortedMonths.indexOf(monthKey(ts));
      if (index < 0) return;
      if (!buildsByIndex[index]) buildsByIndex[index] = [];
      buildsByIndex[index].push({ build, ts });
    });
  const buildChangeMonths = Object.entries(buildsByIndex)
    .map(([index, builds]) => ({ index: +index, builds: builds.sort((a, b) => a.ts - b.ts) }));

  return { months: sortedMonths, byMonth, buildChangeMonths };
}

// Win % by month: one small multiple per character (see makeMultiples), each with the
// game-patch markers: a dashed line at every month a build first appeared and, in a strip above
// the plot, every build version stacked. The strip is as tall on all six (the tallest stack).
let lastMonthlyRuns = [];
const PATCH_ROW = 15;              // line height of a build label, px
const monthlyPatch = { builds: [] }; // the visible months' build changes: [{ index, builds: [{ build, ts }] }]

// Draws dashed vertical lines at the given x-axis indices, one per month a
// new game build first appeared (see aggregateMonthlyWinPct's MIN_BUILD_RUNS
// filtering), and the version labels above the plot.
const buildChangeVlinePlugin = {
  id: "buildVlines",
  beforeDatasetsDraw(chart) {
    const { ctx, chartArea: { top, bottom }, scales: { x } } = chart;
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1;
    ctx.strokeStyle = CHART_UI.patchLine;
    monthlyPatch.builds.forEach(({ index }) => {
      const px = x.getPixelForValue(index);
      ctx.beginPath();
      ctx.moveTo(px, top);
      ctx.lineTo(px, bottom);
      ctx.stroke();
    });
    ctx.restore();
  },
  afterDatasetsDraw(chart) {
    const { ctx, chartArea: { top }, scales: { x } } = chart;
    // Build version labels, drawn solid (no dash) just above the chart area.
    // Stack upward if a month introduced more than one build.
    ctx.save();
    ctx.font = `600 14px ${Chart.defaults.font.family}`;
    ctx.fillStyle = CHART_UI.faint;
    ctx.textBaseline = "bottom";
    ctx.textAlign = "center";
    const { labels, rows } = patchLabelLayout(chart);
    labels.forEach(({ build, cx, row }) => ctx.fillText(build, cx, top - 9 - row * PATCH_ROW));
    chart.$patchDrawn = { labels: labels.length, rows, boxes: labels.map(l => { const w = ctx.measureText(l.build).width; return { row: l.row, x0: l.cx - w / 2, x1: l.cx + w / 2 }; }) };   // read by tools/check_charts.py
    ctx.restore();
    // The chart's real width is known only once it has been sized, so the strip is fitted to the rows this
    // layout needs (both ways: grown or shrunk) after the draw; widths don't change with the strip, so it settles.
    // A chart opened large is far wider than its page copy, so it needs fewer rows: it fits its own strip,
    // and the page's strip (and the other charts) stay as they were.
    const needed = patchStripFor(rows);
    if (chart.canvas.closest(".chart-expand-panel")) {
      if (chart.options.layout.padding.top !== needed) requestAnimationFrame(() => {
        if (!chart.canvas?.isConnected) return;
        chart.options.layout.padding.top = needed;
        chart.update("none");
      });
      return;
    }
    if (chart.options.layout.padding.top !== patchStrip) requestAnimationFrame(() => {   // back from the large view
      if (!chart.canvas?.isConnected) return;
      chart.options.layout.padding.top = patchStrip;
      chart.update("none");
    });
    if (chart === monthlyWinCharts[0] && needed !== patchStrip) requestAnimationFrame(() => fitPatchStrip(rows));
  },
};

// Where every build label goes: centred on its dashed line, in the lowest row where it clears the
// labels already there. A month's own builds share one line, so they stack; on a narrow chart the
// neighbouring months' labels would touch, so they stagger into higher rows instead of being left
// out. Used for drawing and for sizing the strip, so the two can't disagree. Needs ctx.font set.
function patchLabelLayout(chart) {
  const { ctx, scales: { x } } = chart;
  const rightEdge = [], labels = [];
  monthlyPatch.builds.forEach(({ index, builds }) => {
    const px = x.getPixelForValue(index);
    builds.forEach(b => {
      // A version first seen in the very first or last month sits near a chart edge, where centring
      // would push half the label off it. Clamp horizontally so it can't clip.
      const half = ctx.measureText(b.build).width / 2;
      const cx = Math.min(Math.max(px, 4 + half), chart.width - 4 - half);
      let row = 0;
      while (cx - half < (rightEdge[row] ?? -Infinity) + 6) row++;
      rightEdge[row] = cx + half;
      labels.push({ build: b.build, cx, row });
    });
  });
  return { labels, rows: rightEdge.length };
}

// The strip above the plot holds exactly the rows the build labels use.
const patchStripFor = rows => rows ? rows * PATCH_ROW + 10 : 8;
let patchStrip = 0;
function setPatchStrip(strip) {
  patchStrip = strip;
  document.getElementById("monthlyWinGrid").style.setProperty("--strip", `${strip}px`);
  monthlyWinCharts.forEach(chart => { chart.options.layout.padding.top = strip; });
}
function fitPatchStrip(rows) {
  if (patchStripFor(rows) === patchStrip) return;
  setPatchStrip(patchStripFor(rows));
  monthlyWinCharts.forEach(chart => chart.update());
}

const monthlyWinCharts = makeMultiples(document.getElementById("monthlyWinGrid"), "monthlyWinChart").map(({ char, canvas }) => {
  const color = charColor(char);
  return new Chart(canvas, {
    type: "line",
    plugins: [buildChangeVlinePlugin],
    data: {
      labels: [],
      datasets: [{
        label: fmtCharName(char), data: [], counts: [], wins: [],
        borderColor: color, backgroundColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
        spanGaps: true, clip: false, areaRuns: color, segment: chartGapSegment(color),
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 8, right: 14 } },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: ctx => {
              if (ctx.raw == null) return null;
              const n = ctx.dataset.counts?.[ctx.dataIndex] ?? 0;
              const w = ctx.dataset.wins?.[ctx.dataIndex] ?? 0;
              return ` ${ctx.dataset.label} — ${ctx.formattedValue}% (${fmtRecord(w, n - w)})`;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, padding: 6 } },
        y: { min: 0, max: 100, title: { display: true, text: "Win %" }, ticks: { stepSize: 25 } },
      },
    },
  });
});

// On a phone the charts open on the latest months only (a point per month is
// unreadable across all of them); a button reveals the rest.
const PHONE_MONTHS = 6;
let monthlyShowAll = false;

function updateMonthlyWinChart(filteredRuns) {
  const full = aggregateMonthlyWinPct(filteredRuns);
  const phone = isPhone();
  const clipped = phone && !monthlyShowAll && full.months.length > PHONE_MONTHS;
  const first = clipped ? full.months.length - PHONE_MONTHS : 0;
  const months = full.months.slice(first);
  const byMonth = full.byMonth;
  // A build first seen before the visible window has no line in it.
  monthlyPatch.builds = full.buildChangeMonths
    .filter(g => g.index >= first)
    .map(g => ({ index: g.index - first, builds: g.builds }));

  const host = document.getElementById("monthlyWinGrid");
  let more = document.getElementById("monthlyWinMore");
  if (!more) {
    more = document.createElement("button");
    more.type = "button";
    more.id = "monthlyWinMore";
    more.className = "chart-more";
    more.addEventListener("click", () => { monthlyShowAll = !monthlyShowAll; updateMonthlyWinChart(lastMonthlyRuns); });
    host.after(more);
  }
  lastMonthlyRuns = filteredRuns;
  more.hidden = !(phone && full.months.length > PHONE_MONTHS);
  more.textContent = monthlyShowAll ? `Show latest ${PHONE_MONTHS} months` : `Show all ${full.months.length} months`;
  // The version labels are stacked upward above the plot (see patchLabelLayout), so the strip needs
  // that many rows or the stack clips off the top of the chart. Every chart reserves the same strip.
  // The rows a chart needs depend on where its months fall at its real width, which is known only once it
  // has been laid out: the strip starts from the tallest stack and the draw fits it to the rows used
  // (fitPatchStrip), so one row on a wide chart takes one row of space.
  setPatchStrip(patchStripFor(monthlyPatch.builds.reduce((m, g) => Math.max(m, g.builds.length), 0)));

  DATA.characters.forEach((char, i) => {
    const chart = monthlyWinCharts[i], ds = chart.data.datasets[0];
    chart.data.labels = months.map(monthLabel);
    ds.data   = months.map(m => { const b = (byMonth[m] || {})[char]; return b ? winPctNum(b.wins, b.total) : null; });
    ds.counts = months.map(m => (byMonth[m] || {})[char]?.total ?? 0);
    ds.wins   = months.map(m => (byMonth[m] || {})[char]?.wins ?? 0);
    chart.options.scales.x.ticks.maxTicksLimit = phone ? 6 : 24;
    chart.update();
  });
}
// Crossing the phone breakpoint changes how many months and labels show.
PHONE_MQ.addEventListener("change", () => updateMonthlyWinChart(lastMonthlyRuns));

// -------------------------------------------------------------------------
// Act Boss Defeated, by Rest Site Choices: a Heal chart and a Smith chart,
// one line per act
//
// A run is on an act's line once it reaches that act's boss. Every rest site
// of the act comes before the boss, so the act's count is complete, and a run
// that died earlier in the act is on none of the lines. A point is the share
// of those runs that defeated the boss -- in Act 3 every boss there (two at
// Ascension 10), which is winning the run. Only Heal and Smith are drawn: the
// relic-granted options (Dig, Lift, Hatch, ...) are ~3% of rest picks.
// -------------------------------------------------------------------------

const REST_ACTS = [1, 2, 3];
const REST_CHOICES = ["HEAL", "SMITH"];
// Acts get their own palette, not a character's colour: blue, amber and red,
// also told apart by the point shapes above.
const ACT_COLORS = { 1: "#9ecfff", 2: "#e8a930", 3: "#e05c5c" };

// Sized from the data, like ELITE_TOTAL_X below and for the same reason.
const REST_ACT_X = Array.from(
  { length: 1 + Math.max(0, ...DATA.runsData.flatMap(run =>
      Object.values(run.restChoices || {}).flatMap(c => REST_CHOICES.map(ch => c[ch] || 0)))) },
  (_, i) => i
);

function makeRestActChart(id) {
  return new Chart(document.getElementById(id), {
    type: "line",
    data: {
      labels: REST_ACT_X,
      datasets: REST_ACTS.map(act => ({
        label: `Act ${act}`, data: [], ...actSeriesStyle(act, ACT_COLORS[act]),
      })),
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 8, right: 14 } },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {},
        tooltip: {
          callbacks: {
            title: items => `${items[0].label} ${+items[0].label === 1 ? "time" : "times"} chosen`,
            label: ctx => {
              if (ctx.parsed.y == null) return null;
              const n = ctx.dataset.counts[ctx.dataIndex];
              const w = ctx.dataset.beat[ctx.dataIndex];
              return ` ${ctx.dataset.label}: ${ctx.parsed.y.toFixed(0)}% defeated the boss (${fmtRecord(w, n - w)})`;
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          title: { display: true, text: "Times chosen" },
        },
        y: {
          title: { display: true, text: "Act boss defeated %" },
          beginAtZero: true,
          ...WIN_PCT_Y_AXIS,
        },
      },
    },
  });
}

const restActCharts = {
  HEAL:  makeRestActChart("restHealChart"),
  SMITH: makeRestActChart("restSmithChart"),
};

// bucket[choice][act][timesChosen] = { runs, beat }: the runs that reached
// that act's boss having made that choice that many times in the act, and
// how many of them defeated the boss. A run past an act's boss has nodes in
// a later act; the last act's boss is defeated only by winning.
// Whether the boss on a lost run's last floor had already fallen. Either the floor holds what only a won boss
// fight gives (a card reward row, or the boss gold: 100, 75 with Poverty, more with Bowler Hat), with the
// player alive or the run abandoned; or the run was abandoned from the main menu off the save the game makes
// after a win, which has the turn count but no HP yet. Less gold than that is Maw Bank or Hand of Greed.
function bossBeatenOnLastFloor(run) {
  const n = run.timeline?.at(-1);
  if (n?.type !== "boss") return false;
  if (run.end?.abandoned && n.maxHp === 0 && n.turns > 0) return true;
  if (!(n.hpAfter > 0 || run.end?.abandoned)) return false;
  return !!(n.cardsRewarded?.length || n.cardsSkipped?.length || n.goldGained >= 75);
}

function aggregateRestActs(filteredRuns) {
  const bucket = {};
  REST_CHOICES.forEach(ch => {
    bucket[ch] = {};
    REST_ACTS.forEach(act => { bucket[ch][act] = {}; });
  });

  filteredRuns.forEach(run => {
    const timeline = run.timeline || [];
    const lastAct = timeline.length ? timeline[timeline.length - 1].act : 0;
    const bossActs = new Set(timeline.filter(n => n.type === "boss").map(n => n.act));
    REST_ACTS.forEach(act => {
      if (!bossActs.has(act)) return;
      const defeated = run.won || act < lastAct || bossBeatenOnLastFloor(run);
      const chosen = (run.restChoices || {})[act] || {};
      REST_CHOICES.forEach(ch => {
        const b = (bucket[ch][act][chosen[ch] || 0] ??= { runs: 0, beat: 0 });
        b.runs += 1;
        if (defeated) b.beat += 1;
      });
    });
  });

  return bucket;
}

function updateRestActCharts(filteredRuns) {
  const bucket = aggregateRestActs(filteredRuns);
  REST_CHOICES.forEach(ch => {
    const chart = restActCharts[ch];
    REST_ACTS.forEach((act, i) => {
      const ds = chart.data.datasets[i];
      const cells = REST_ACT_X.map(n => bucket[ch][act][n] || { runs: 0, beat: 0 });
      // Same floor as the elites chart: one or two runs would put a 0% or
      // 100% dot on the line.
      ds.data   = cells.map(b => b.runs >= ELITE_CHECKPOINT_MIN_RUNS ? +(b.beat / b.runs * 100).toFixed(1) : null);
      ds.counts = cells.map(b => b.runs);
      ds.beat   = cells.map(b => b.beat);
    });
    chart.update();
  });
}

// -------------------------------------------------------------------------
// Elites and how the run ended: two charts
//
// Both count elites across the WHOLE run, not reset per act: an Act 3 elite
// comes after everything in Acts 1 and 2, and what the earlier ones gave
// (relics, cards, gold) is still with the run.
//
// "Win % by Elites Defeated" asks where a run has taken
// enough elites to be safer. A run counts once per act boss it reached, at
// the number of elites it had beaten by then, so along one line every run
// is at the same point and only the elite total differs. Counting by "beat
// its Nth elite" alone would mix that with simply being further into the
// run. It is still correlational: a strong run is the one that can afford
// another elite.
//
// The win-rate chart is a DIFFERENT question: of runs that fought exactly
// N total elites (by the run's end), what % won the whole run? Also
// correlational, for the same reason.
//
// Ascension is a second, separate confound (A8 gives enemies more HP, A9
// more damage) that used to be handled here with a hardcoded A0-7/A8+
// split. The page's shared ascension filter (sharedActiveAscs) now does
// that job for every chart on Overview, these included, so the split was
// redundant — removed in favor of the page-level filter.
// -------------------------------------------------------------------------

// Upper bound derived from the actual data (not hardcoded) so a future run
// that fights more elites than any run so far isn't silently folded into
// the top bucket. Recomputed against DATA.runsData (not the live filtered
// set) purely to size the chart's x-axis once at load; the chart itself is
// populated per the active filter in updateEliteActCharts.
const ELITE_TOTAL_X = Array.from(
  { length: Math.max(0, ...DATA.runsData.map(run => (run.timeline || []).filter(n => n.type === "elite").length)) },
  (_, i) => i + 1
);

// A point is only drawn with at least this many runs behind it: one or two
// runs would put a 0% or 100% dot on the line.
const ELITE_CHECKPOINT_MIN_RUNS = 10;
// A run can reach an act boss having beaten no elites at all.
const ELITE_CHECKPOINT_X = [0, ...ELITE_TOTAL_X];

const eliteCheckpointChart = new Chart(document.getElementById("eliteCheckpointChart"), {
  type: "line",
  data: {
    labels: ELITE_CHECKPOINT_X,
    datasets: Object.keys(ACT_COLORS).map(act => ({
      label: `At the Act ${act} boss`, data: [], ...actSeriesStyle(+act, ACT_COLORS[act]),
    })),
  },
  options: {
    responsive: true, maintainAspectRatio: false,
    layout: { padding: { top: 8, right: 14 } },
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: {},
      tooltip: {
        callbacks: {
          title: items => `${items[0].label} ${+items[0].label === 1 ? "elite" : "elites"} defeated so far`,
          label: ctx => {
            if (ctx.parsed.y == null) return null;
            const n = ctx.dataset.counts[ctx.dataIndex];
            const w = ctx.dataset.wins[ctx.dataIndex];
            return ` ${ctx.dataset.label}: ${ctx.parsed.y.toFixed(0)}% won the run (${fmtRecord(w, n - w)})`;
          },
        },
      },
    },
    scales: {
      x: {
        grid: { display: false },
        title: { display: true, text: "Elites defeated" },
      },
      y: {
        title: { display: true, text: "Win %" },
        beginAtZero: true,
        ...WIN_PCT_Y_AXIS,
      },
    },
  },
});

// bucket[act][elitesBeaten] = { runs, wins }: the runs that reached that
// act's boss having beaten that many elites so far, and how many of them
// went on to win. Only an act's first boss counts (Ascension 10 has two in
// Act 3), so a run is in each act's line at most once.
function aggregateEliteCheckpoints(filteredRuns) {
  const bucket = {};
  REST_ACTS.forEach(act => { bucket[act] = {}; });

  filteredRuns.forEach(run => {
    let beaten = 0;
    const actsSeen = new Set();
    (run.timeline || []).forEach(node => {
      if (node.type === "elite") {
        if (node.hpAfter > 0) beaten += 1;
      } else if (node.type === "boss" && bucket[node.act] && !actsSeen.has(node.act)) {
        actsSeen.add(node.act);
        const b = (bucket[node.act][beaten] ??= { runs: 0, wins: 0 });
        b.runs += 1;
        if (run.won) b.wins += 1;
      }
    });
  });

  return bucket;
}

function updateEliteActCharts(filteredRuns) {
  const checkpoints = aggregateEliteCheckpoints(filteredRuns);

  REST_ACTS.forEach((act, i) => {
    const ds = eliteCheckpointChart.data.datasets[i];
    const cells = ELITE_CHECKPOINT_X.map(n => checkpoints[act][n] || { runs: 0, wins: 0 });
    ds.data   = cells.map(b => b.runs >= ELITE_CHECKPOINT_MIN_RUNS ? winPctNum(b.wins, b.runs) : null);
    ds.counts = cells.map(b => b.runs);
    ds.wins   = cells.map(b => b.wins);
  });
  eliteCheckpointChart.update();

  // A run that never got to a boss is on none of the lines; say how many.
  const missing = filteredRuns.filter(run => !(run.timeline || []).some(n => n.type === "boss")).length;
  document.getElementById("elite-checkpoint-missing").textContent = missing
    ? `${fmtInt(missing)} run${missing !== 1 ? "s" : ""} ended before the Act 1 boss and ${missing !== 1 ? "aren't" : "isn't"} shown.` : "";
}



DREAD_GEM.addEventListener("load", () => ascWinCharts.forEach(chart => chart.draw()));
