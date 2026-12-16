// "Open this graph large": a button at the right end of a graph's title row opens the graph over
// the page. The graph's own nodes (its legend and chart, or the whole graph) are moved into the
// overlay rather than rebuilt, so the legend toggles and the chart's state come with them; a
// placeholder of the same size holds their place in the page, and they go back on close.
// Every graph is registered through addChartExpand, on the page's title row. The lane cards (Time played, Cards &
// relics) hold two charts side by side, each with its own button, added when renderCharLanes draws them.
const CHART_EXPAND_ICON = `<svg class="chart-expand-zoom" viewBox="0 0 20 20" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5"/><path d="M12.5 12.5 18 18M6 8.5h5M8.5 6v5"/></svg>`;
let chartExpand = null;   // the open overlay: { ov, panel, moved: [{ node, ph }], opener, charts }
const chartExpandButtons = [];

const chartExpandCharts = nodes => nodes.flatMap(node => [...(node.matches?.("canvas") ? [node] : []), ...node.querySelectorAll("canvas")])
  .map(canvas => Chart.getChart(canvas)).filter(Boolean);

// A hover left on a chart (its tooltip, the floor box beside it) must not outlive the move.
function chartExpandClearHover(charts) {
  closeFloorTip();
  const all = new Set([...charts, ...floorCharts()]);
  all.forEach(chart => {
    if (!chart.canvas) return;
    chart.setActiveElements([]);
    chart.tooltip?.setActiveElements([], { x: 0, y: 0 });
    chart.update("none");
  });
  document.querySelectorAll(".drag-hint").forEach(hint => hint.remove());
}

// title: the graph's name. nodes(): the live nodes to show, resolved when the button is pressed.
// caption: the text under the title (an element, or a function returning one), when the page has one.
function addChartExpand(heading, title, nodes, caption = null) {
  if (!heading) return null;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "chart-expand";
  button.setAttribute("aria-label", `Expand ${title}`);
  button.innerHTML = CHART_EXPAND_ICON;
  heading.classList.add("chart-expand-head-row");
  heading.append(button);
  const spec = { button, title, nodes, caption };
  button.addEventListener("click", () => openChartExpand(spec));
  chartExpandButtons.push(spec);
  return button;
}

// The title of a heading, without its button.
function chartExpandTitle(heading) {
  const copy = heading.cloneNode(true);
  copy.querySelectorAll(".chart-expand, .fl-legend").forEach(node => node.remove());
  return copy.textContent.replace(/\s+/g, " ").trim();
}

function openChartExpand(spec) {
  closeChartExpand();
  const nodes = spec.nodes().filter(node => node?.isConnected);
  if (!nodes.length) return;
  const ov = document.createElement("div");
  ov.className = "act-map-overlay chart-expand-overlay";
  ov.innerHTML = `<div class="chart-expand-panel" role="dialog" aria-modal="true" aria-labelledby="chart-expand-title"><div class="chart-expand-head"><h2 id="chart-expand-title"></h2><button type="button" class="chart-expand-close" aria-label="Close">×</button></div><div class="chart-expand-body"></div></div>`;
  const panel = ov.firstElementChild, body = panel.querySelector(".chart-expand-body");
  panel.querySelector("h2").textContent = spec.title;
  const caption = typeof spec.caption === "function" ? spec.caption() : spec.caption;
  if (caption) {
    const copy = caption.cloneNode(true);
    copy.removeAttribute("id");
    copy.querySelectorAll("[id]").forEach(node => node.removeAttribute("id"));
    body.append(copy);
  }
  // Sizes first, then the moves: a placeholder keeps the page from jumping.
  const sizes = nodes.map(node => {
    const style = getComputedStyle(node);
    return { height: node.getBoundingClientRect().height, margin: style.margin, flex: style.flex };
  });
  const moved = nodes.map((node, i) => {
    const ph = document.createElement("div");
    ph.className = "chart-expand-ph";
    ph.style.height = `${sizes[i].height}px`;
    ph.style.margin = sizes[i].margin;
    ph.style.flex = sizes[i].flex;
    node.replaceWith(ph);
    body.append(node);
    return { node, ph };
  });
  const charts = chartExpandCharts(nodes);
  chartExpandClearHover(charts);
  const onKey = e => {
    if (e.key === "Escape") {
      e.stopPropagation(); e.preventDefault();
      // A span summary open in the overlay goes first (as on the page); the next Esc closes the overlay.
      if (body.querySelector(".range-panel")) clearRange(); else closeChartExpand();
      return;
    }
    if (e.key !== "Tab") return;
    const items = [...panel.querySelectorAll("button, a[href], input, select, textarea, [tabindex]")]
      .filter(el => el.tabIndex >= 0 && !el.disabled && el.getClientRects().length);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (!panel.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  window.addEventListener("keydown", onKey, true);
  // A click beside the panel closes the summary if one is open (the page's own pointerdown clears it
  // first), and only the next click closes the overlay.
  let hadSummary = false;
  ov.addEventListener("pointerdown", e => { hadSummary = e.target === ov && !!body.querySelector(".range-panel"); }, true);
  ov.addEventListener("click", e => { if (e.target === ov && !hadSummary) closeChartExpand(); hadSummary = false; });
  panel.querySelector(".chart-expand-close").addEventListener("click", closeChartExpand);
  const onResize = () => chartExpandRangeLayout(true);
  window.addEventListener("resize", onResize);
  chartExpand = { ov, panel, body, moved, opener: spec.button, charts, onKey, onResize };
  document.body.append(ov);
  document.documentElement.classList.add("chart-expanded");
  charts.forEach(chart => chart.resize());
  panel.querySelector(".chart-expand-close").focus({ preventScroll: true });
}

// Back to the page: nodes into their placeholders, hover cleared, focus on the button that opened it.
// A graph the page has since rebuilt has no placeholder left, and its moved nodes are dropped.
function closeChartExpand() {
  const open = chartExpand;
  if (!open) return;
  chartExpand = null;
  window.removeEventListener("keydown", open.onKey, true);
  window.removeEventListener("resize", open.onResize);
  chartExpandClearHover(open.charts);
  for (const { node, ph } of open.moved) {
    if (ph.isConnected) ph.replaceWith(node);
    else node.remove();
  }
  open.ov.remove();
  document.documentElement.classList.remove("chart-expanded");
  open.charts.forEach(chart => { if (chart.canvas?.isConnected) chart.resize(); });
  // A chosen span of floors has its list under each chart; the one that sat in the overlay is back in the page.
  if (rangeSel) showRange(rangeSel.from, rangeSel.to);
  if (open.opener.isConnected && open.opener.getClientRects().length) open.opener.focus({ preventScroll: true });
}

// The span summary of a floor chart opened large (the "Floors 18–25" box). The overlay body never
// scrolls with it open: wide, it docks to the right of the chart at full chart height; narrow, it sits
// under the chart, capped at 40% of the body, and the chart takes the rest. Either way the summary
// scrolls inside itself with its header pinned, and the charts are resized so the span's band is redrawn.
// Called after every change to the summary; relayout = true re-measures (a window resize).
const CHART_EXPAND_DOCK = 420, CHART_EXPAND_MIN_CHART = 1000, CHART_EXPAND_PAD = 14;
function chartExpandRangeLayout(relayout = false) {
  const open = chartExpand;
  if (!open) return;
  const { body, panel, charts } = open;
  const cls = body.classList;
  const sum = body.querySelector(".range-panel");
  const docked = cls.contains("with-range");
  const resizeAll = () => charts.forEach(chart => { if (chart.canvas?.isConnected) chart.resize(); });
  const undock = () => {
    cls.remove("with-range", "range-wide", "range-stacked", "range-pending");
    panel.style.height = "";
    body.style.removeProperty("--range-max");
  };
  if (!sum) {
    if (docked || cls.contains("range-pending")) { undock(); resizeAll(); }
    return;
  }
  if (docked && !relayout) return;   // a new span only changes the summary's text
  // A drag in progress would move the chart under the pointer: the summary waits for the release.
  if (rangeDrag && !docked) { cls.add("range-pending"); return; }
  if (docked) undock();
  // The panel keeps the height it had; the summary takes room inside it.
  cls.add("range-pending");
  panel.style.height = `${panel.offsetHeight}px`;
  const wide = body.clientWidth - 2 * CHART_EXPAND_PAD >= CHART_EXPAND_DOCK + CHART_EXPAND_PAD + CHART_EXPAND_MIN_CHART;
  cls.remove("range-pending");
  cls.add("with-range", wide ? "range-wide" : "range-stacked");
  body.style.setProperty("--range-max", `${Math.round(body.clientHeight * 0.4)}px`);
  resizeAll();
}

// A button shows only while its graph does (a run without per-turn data has no such chart).
function refreshChartExpandButtons() {
  if (chartExpand && chartExpand.moved.some(({ ph }) => !ph.isConnected)) closeChartExpand();
  for (let i = chartExpandButtons.length - 1; i >= 0; i--)   // a rebuilt graph's old button
    if (!chartExpandButtons[i].button.isConnected) chartExpandButtons.splice(i, 1);
  chartExpandButtons.forEach(({ button, nodes }) => {
    if (chartExpand?.opener === button) return;   // its nodes are in the overlay
    const shown = nodes().some(node => node?.getClientRects().length);
    if (button.hidden === shown) button.hidden = !shown;
  });
}

// The graphs that are in the page's own markup. The run page's per-player charts are added as they are built.
function initChartExpand() {
  const byId = (...ids) => () => ids.map(id => document.getElementById(id));
  // The caption between the title and the graph, when the page has one there.
  const captionOf = (heading, first) => () => {
    for (let el = heading.nextElementSibling; el && el !== first() && !el.contains(first()); el = el.nextElementSibling)
      if (el.classList.contains("chart-caption")) return el;
    return null;
  };
  const graphs = [
    // [an element in the graph's panel, the nodes that show it]
    ["eliteCheckpointChart", () => [document.getElementById("eliteCheckpointChart")?.closest(".chart-wrap")]],
    ["win-lanes", byId("win-lanes")],
    ["hp-lanes", byId("hp-lanes")],
    ["dmg-lanes", byId("dmg-lanes")],
  ];
  for (const [anchor, nodes] of graphs) {
    const heading = document.getElementById(anchor)?.closest(".chart-box")?.querySelector(":scope > h2, :scope > h3");
    if (!heading) continue;
    addChartExpand(heading, chartExpandTitle(heading), nodes, captionOf(heading, () => nodes().find(Boolean)));
  }
  // Panels that hold several small charts side by side: no button on the panel, one beside each
  // chart's label that opens just that chart. The title keeps the panel's name; the caption goes with
  // it only where it explains how to read the chart (keepCaption).
  const groups = [
    // [an element in the panel, the cells (label + plot), keep the panel's caption]
    ["monthlyWinGrid", () => [...document.querySelectorAll("#monthlyWinGrid > .multiple")].map(cell =>
      ({ label: cell.querySelector(":scope > h4"), plot: () => cell.querySelector(".multiple-plot") })), true],
    ["ascWinGrid", () => [...document.querySelectorAll("#ascWinGrid > .multiple")].map(cell =>
      ({ label: cell.querySelector(":scope > h4"), plot: () => cell.querySelector(".multiple-plot") })), false],
    // A character's three stacked plots in "Wins and drafting help" are one cell: its button opens all three.
    ["helpWinGrid", () => [...document.querySelectorAll("#helpWinGrid > .multiple")].map(cell =>
      ({ label: cell.querySelector(":scope > h4"), plot: () => cell.querySelector(".multiple-plot") })), false],
    ["restHealChart", () => [...document.querySelectorAll(".rest-act-pair > div")].map(cell =>
      ({ label: cell.querySelector(":scope > h3"), plot: () => cell.querySelector(".chart-wrap") })), true],
  ];
  for (const [anchor, cells, keepCaption] of groups) {
    const heading = document.getElementById(anchor)?.closest(".chart-box")?.querySelector(":scope > h2, :scope > h3");
    if (!heading) continue;
    const group = chartExpandTitle(heading);
    for (const { label, plot } of cells()) {
      if (!label) continue;
      addChartExpand(label, `${group} — ${chartExpandTitle(label)}`, () => [plot()],
        keepCaption ? () => heading.parentElement.querySelector(":scope > .chart-caption") : null);
    }
  }
  // The run page's charts: a legend row and its chart.
  const runGraphs = [
    ["detail-keep-share-legend", "detail-keep-share-chart"],
    ["detail-hp-legend", "detail-hp-chart"],
    ["detail-keep-in-legend", "detail-keep-in-chart"],
    ["detail-keep-damage-legend", "detail-keep-damage-chart"],
    ["detail-keep-deck-legend", "detail-keep-deck-chart"],
    ["detail-keep-play-legend", "detail-keep-play-chart"],
    ["detail-gold-legend", "detail-gold-chart"],
    ["detail-deck-legend", "detail-deck-chart"],
    ["detail-relic-legend", "detail-relic-chart"],
  ];
  for (const [legendId, canvasId] of runGraphs) {
    const legend = document.getElementById(legendId);
    if (!legend) continue;
    // The title is the nearest heading above the legend, or the box's own title.
    let heading = null;
    for (let el = legend.closest("#detail-keep-play") || legend; el && !heading; el = el.previousElementSibling)
      if (/^H[23]$/.test(el.tagName)) heading = el;
    if (!heading) heading = legend.closest(".chart-box")?.querySelector(":scope > h2");
    if (!heading) continue;
    const nodes = () => [document.getElementById(legendId), document.getElementById(canvasId)?.closest(".chart-wrap")];
    const caption = legendId === "detail-keep-play-legend"
      ? () => document.querySelector("#detail-keep-play-solo > .chart-caption")
      : captionOf(heading, () => legend);
    addChartExpand(heading, chartExpandTitle(heading), nodes, caption);
  }
  new MutationObserver(() => requestAnimationFrame(refreshChartExpandButtons)).observe(document.getElementById("main-content") || document.body, {
    subtree: true, childList: true, attributes: true, attributeFilter: ["hidden", "style", "class"],
  });
  refreshChartExpandButtons();
}
initChartExpand();
