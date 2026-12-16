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
          `<div class="multiple-panel multiple-panel-${p.key}">${p.label ? `<span class="panel-label">${p.label}</span>` : ""}<div class="panel-canvas"><canvas id="${id}-${p.key}"></canvas></div></div>`).join("")}</div>`
      : `<div class="multiple-plot"><canvas id="${id}"></canvas></div>`;
    cell.innerHTML = `<h4>${charLabelHtml(char, true)}</h4>${plot}`;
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
//  - win % over the last HELP_WINDOW runs the filters let through, from the window's first full run on;
//  - between them, each ascension's label at the run of its first win (the ascensions the filter shows), stacked
//    in one column where labels would overlap;
//  - the share of draft screens (card rewards, shops, card grids) the player asked the mod's "?" for over
//    the same window. Only runs the mod logged every draft screen for count (run.helpEvery): on an older
//    mod's run the stored "asked" is a default, not a click. A window with any other run has no point.
// -------------------------------------------------------------------------
const HELP_WINDOW = 20;
const HELP_ASKED_RUNS = 10;
const HELP_DRAFT_KINDS = ["card", "shop", "grid"];
const HELP_PANELS = [{ key: "win", label: "Win %" }, { key: "first", label: "" }, { key: "asked", label: "Draft screens asked (%)" }];
const HELP_AXIS_W = 44;        // the y axes are one width in all three plots, so their x axes line up

// Per character: its runs oldest first, each run's number (1-based), and the first win at each ascension.
const helpHistory = (() => {
  const byChar = {};
  [...DATA.runsData].sort((a, b) => a.ts - b.ts).forEach(run => { (byChar[run.char] ??= []).push(run); });
  const out = {};
  DATA.characters.forEach(char => {
    const runs = byChar[char] || [], no = new Map(), first = new Map();
    runs.forEach((run, i) => {
      no.set(run, i + 1);
      if (run.won && !first.has(runAsc(run))) first.set(runAsc(run), i + 1);
    });
    out[char] = { runs, no, firstWins: [...first].map(([asc, at]) => ({ asc, at })).sort((a, b) => a.at - b.at) };
  });
  return out;
})();

const helpPlural = (n, one, many) => `${fmtInt(n)} ${n === 1 ? one : many}`;
const helpWinsText = (wins, runs) => `${helpPlural(wins, "win", "wins")} in ${helpPlural(runs, "run", "runs")}`;

// The first-win labels: each ascension's label ("A5"; Dread as the gem) sits at the run of its first win, on
// the same x scale as the plots above and below, in the character's colour. Labels that would run into each
// other form one column (lowest ascension on top) centred on the median of their runs, so none is hidden. Hovering or tapping one names its run.
const FIRST_ROW_H = 18, FIRST_TOP = 22, FIRST_BOTTOM = 2, FIRST_GEM = 16;
function firstWinLayout(chart) {
  const ctx = chart.ctx, x = chart.scales.x;
  ctx.save();
  ctx.font = `14px ${Chart.defaults.font.family}`;
  // Each first win starts as its own column; columns that would overlap merge into one, centred at the
  // median of its runs' positions, until none overlap. A column lists its ascensions lowest first.
  let cols = chart.data.datasets[0].data.map(d => {
    const w = d.asc === DREAD_ASC ? FIRST_GEM * (DREAD_GEM.naturalWidth || FIRST_GEM) / (DREAD_GEM.naturalHeight || FIRST_GEM) : ctx.measureText(ascLabel(d.asc)).width;
    return { w, xs: [x.getPixelForValue(d.x)], items: [d] };
  });
  ctx.restore();
  const centre = c => { const v = [...c.xs].sort((p, q) => p - q), m = v.length >> 1; return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2; };
  for (let merged = true; merged;) {
    merged = false;
    cols.forEach(c => { c.cx = centre(c); });
    cols.sort((p, q) => p.cx - q.cx);
    for (let i = 0; i + 1 < cols.length; i++) {
      const p = cols[i], q = cols[i + 1];
      if (q.cx - q.w / 2 > p.cx + p.w / 2 + 4) continue;
      cols.splice(i, 2, { w: Math.max(p.w, q.w), xs: [...p.xs, ...q.xs], items: [...p.items, ...q.items] });
      merged = true;
      break;
    }
  }
  const boxes = [];
  cols.forEach(c => c.items.sort((p, q) => p.asc - q.asc).forEach((d, row) => boxes.push({ d, cx: c.cx, w: c.w, row })));
  return { rows: Math.max(0, ...cols.map(c => c.items.length)), boxes };
}
const firstWinStrip = {
  id: "firstWinStrip",
  afterEvent(chart, args) {
    const e = args.event, was = chart._firstHot;
    if (e.type === "mouseout") chart._firstHot = null;
    else if (e.type === "mousemove" || e.type === "click" || e.type === "mousedown") {
      const top = chart.chartArea.top;
      chart._firstHot = (chart._firstBoxes || []).find(b => Math.abs(e.x - b.cx) <= b.w / 2 + 3 && e.y >= top + b.row * FIRST_ROW_H && e.y < top + (b.row + 1) * FIRST_ROW_H) || null;
    } else return;
    if (chart._firstHot !== was) args.changed = true;
  },
  afterDatasetsDraw(chart) {
    const { ctx, chartArea: area } = chart, set = chart.data.datasets[0];
    const { boxes } = firstWinLayout(chart), hot = chart._firstHot;
    chart._firstBoxes = boxes;
    ctx.save();
    ctx.font = `14px ${Chart.defaults.font.family}`;
    ctx.textBaseline = "top";
    ctx.textAlign = "left";
    ctx.fillStyle = CHART_UI.faint;
    ctx.fillText("First recorded wins", 0, 0);
    ctx.textAlign = "center";
    boxes.forEach(b => {
      const on = hot && hot.d === b.d, y = area.top + b.row * FIRST_ROW_H + 1;
      if (b.d.asc === DREAD_ASC) {
        if (DREAD_GEM.naturalWidth) drawDreadGem(ctx, b.cx, y, FIRST_GEM);
      } else {
        ctx.fillStyle = on ? CHART_UI.ring : set.borderColor;
        ctx.fillText(ascLabel(b.d.asc), b.cx, y);
      }
    });
    if (hot) {
      const text = `First won on run ${hot.d.x}`, w = ctx.measureText(text).width + 14;
      const left = Math.min(Math.max(hot.cx - w / 2, 0), chart.width - w), y = area.top + (hot.row + 1) * FIRST_ROW_H + 2;
      ctx.fillStyle = "rgba(20, 16, 40, 0.95)";
      ctx.strokeStyle = CHART_UI.grid;
      ctx.fillRect(left, y, w, 24);
      ctx.strokeRect(left + 0.5, y + 0.5, w - 1, 23);
      ctx.fillStyle = CHART_UI.text;
      ctx.textBaseline = "middle";
      ctx.fillText(text, left + w / 2, y + 12.5);
    }
    ctx.restore();
  },
};

const helpYAxis = () => ({ min: 0, max: 100, ticks: { stepSize: 50 }, afterFit: axis => { axis.width = HELP_AXIS_W; } });
const helpXAxis = shown => ({
  type: "linear", min: 1, max: 2, grid: { display: false },
  ticks: shown ? { maxRotation: 0, precision: 0, maxTicksLimit: 6, padding: 6 } : { display: false },
  title: shown ? { display: true, text: "Run number" } : { display: false },
});

function makeHelpLine(canvas, color, spanGaps, shownX) {
  return new Chart(canvas, {
    type: "line",
    data: { datasets: [{
      data: [], borderColor: color, backgroundColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
      borderWidth: 2, pointRadius: 0, spanGaps, clip: false,
    }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: 6, right: 20 } },
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { title: items => items[0].raw.whole ? "" : `Runs ${items[0].raw.from}–${items[0].raw.to}`, label: ctx => ` ${ctx.raw.text}` } },
      },
      scales: { x: helpXAxis(shownX), y: helpYAxis() },
    },
  });
}

const helpCharts = makeMultiples(document.getElementById("helpWinGrid"), "helpWinChart", HELP_PANELS).map(({ char, cell, canvases }) => {
  const color = charColor(char);
  const count = document.createElement("p");
  count.className = "panel-count";
  count.hidden = true;
  cell.querySelector(".multiple-panel-win").appendChild(count);
  const first = new Chart(canvases.first, {
    type: "scatter",
    plugins: [firstWinStrip],
    data: { datasets: [{ data: [], borderColor: color, backgroundColor: color, pointRadius: 0, hitRadius: 12, hoverRadius: 0 }] },
    options: {
      responsive: true, maintainAspectRatio: false,
      layout: { padding: { top: FIRST_TOP, bottom: FIRST_BOTTOM, right: 20 } },
      events: ["mousemove", "mouseout", "click", "touchstart", "touchmove"],
      plugins: { legend: { display: false }, tooltip: { enabled: false } },
      scales: {
        x: { ...helpXAxis(false), display: false },
        y: { min: 0, max: 1, grid: { display: false }, ticks: { display: false }, afterFit: axis => { axis.width = HELP_AXIS_W; } },
      },
    },
  });
  return { win: makeHelpLine(canvases.win, color, true, false), first, asked: makeHelpLine(canvases.asked, color, false, true), count, cell };
});

// The strip is as tall as the tallest column among the characters on its screen row (one row of the grid
// on desktop, each character alone on a phone). Run again once the canvases have their final width.
function sizeFirstStrips() {
  const lines = new Map(), tops = helpCharts.map(c => Math.round(c.cell.getBoundingClientRect().top));
  helpCharts.forEach((c, i) => lines.set(tops[i], Math.max(lines.get(tops[i]) || 1, firstWinLayout(c.first).rows)));
  helpCharts.forEach((c, i) => {
    const rows = lines.get(tops[i]);
    c.first.canvas.closest(".panel-canvas").style.height = `${FIRST_TOP + FIRST_BOTTOM + rows * FIRST_ROW_H}px`;
    c.first.resize();
  });
}
// The canvases settle on their width after the first update and again when the page is resized.
let firstStripWidth = 0;
new ResizeObserver(() => {
  const w = document.getElementById("helpWinGrid").clientWidth;
  if (w === firstStripWidth) return;
  firstStripWidth = w;
  requestAnimationFrame(() => requestAnimationFrame(sizeFirstStrips));
}).observe(document.getElementById("helpWinGrid"));

function updateHelpWinCharts(filteredRuns) {
  const passing = new Set(filteredRuns), shown = [];
  DATA.characters.forEach((char, i) => {
    const { win, first, asked, count, cell } = helpCharts[i];
    const history = helpHistory[char], match = history.runs.filter(run => passing.has(run));
    const winPts = [], askedPts = [];
    for (let j = HELP_WINDOW - 1; j < match.length; j++) {
      const group = match.slice(j - HELP_WINDOW + 1, j + 1);
      const from = history.no.get(group[0]), to = history.no.get(group[HELP_WINDOW - 1]);
      const wins = group.filter(run => run.won).length;
      winPts.push({ x: to, y: winPctNum(wins, HELP_WINDOW), from, to, text: helpWinsText(wins, HELP_WINDOW) });
    }
    // Draft screens asked: the last HELP_ASKED_RUNS runs the mod logged every draft screen for, whatever
    // runs lie between them (unflagged runs are skipped, not gaps), placed at the window's last run.
    const complete = match.filter(run => run.helpEvery);
    for (let j = HELP_ASKED_RUNS - 1; j < complete.length; j++) {
      const group = complete.slice(j - HELP_ASKED_RUNS + 1, j + 1);
      let ask = 0, total = 0;
      group.forEach(run => (run.help || []).forEach(e => { if (HELP_DRAFT_KINDS.includes(e.kind)) { total++; if (e.asked) ask++; } }));
      if (!total) continue;
      const from = history.no.get(group[0]), to = history.no.get(group[HELP_ASKED_RUNS - 1]);
      askedPts.push({ x: to, y: winPctNum(ask, total), from, to,
        text: `${HELP_ASKED_RUNS} complete runs · ${fmtInt(ask)} of ${fmtInt(total)} draft screens asked` });
    }
    // Under a full window there is no line to draw: the plain count says it.
    const short = match.length > 0 && match.length < HELP_WINDOW;
    count.hidden = !short;
    cell.querySelector(".multiple-panel-win .panel-canvas").hidden = short;
    if (short) count.textContent = helpWinsText(match.filter(run => run.won).length, match.length);
    const firsts = history.firstWins.filter(f => sharedActiveAscs.has(f.asc)).map(f => ({ x: f.at, y: 0.5, asc: f.asc }));
    const max = Math.max(history.runs.length, 2);
    [[win, winPts], [first, firsts], [asked, askedPts]].forEach(([chart, data]) => {
      chart.data.datasets[0].data = data;
      chart.options.scales.x.max = max;
    });
    // A character's bottom panel (and its label) shows once it has a point; without one the run number
    // axis sits under the win % plot, so with no point anywhere the whole bottom row is gone.
    cell.querySelector(".multiple-panel-asked").hidden = !askedPts.length;
    shown.push(askedPts.length > 0);
  });
  helpCharts.forEach((c, i) => {
    const x = c.win.options.scales.x, axis = helpXAxis(!shown[i]);
    x.ticks = axis.ticks;
    x.title = axis.title;
    c.win.update();
    c.first.update();
    if (shown[i]) c.asked.update();
  });
  sizeFirstStrips();
  requestAnimationFrame(sizeFirstStrips);
}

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
    if (chart === monthlyWinCharts[0] && patchStripFor(rows) !== patchStrip) requestAnimationFrame(() => fitPatchStrip(rows));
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
      const defeated = run.won || act < lastAct;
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
