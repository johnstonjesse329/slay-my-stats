// =========================================================================
// Jump to bars
// =========================================================================
// The sticky "Jump to" bar of the run page and of the Overview: a click scrolls to the section
// under the button (data-section is its id), the section nearest the top is marked active, and
// the side of the bar that has more buttons past it fades. Returns the two updaters for callers
// that change which buttons show.

// `anchor` is the element that stands for a target on screen, `reveal` opens a folded one before
// the scroll; both default to a target that is always there.
function setupJumpBar(nav, { anchor = section => section, reveal = () => {} } = {}) {
  nav.addEventListener("click", event => {
    const button = event.target.closest("[data-section]");
    if (!button) return;
    const section = document.getElementById(button.dataset.section);
    if (!section) return;
    reveal(section.id);
    section.focus({ preventScroll: true });
    anchor(section).scrollIntoView({ block: "start" });
  });
  // Marks the section nearest the top as the current one.
  function markSection() {
    if (!nav.offsetParent) return;
    // The run page's bar on a phone has the line naming the run above it, stuck with it.
    const above = nav.previousElementSibling?.matches(".detail-run-line") ? nav.previousElementSibling.offsetHeight : 0;
    const line = above + nav.offsetHeight + (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--filter-bar-h")) || 0) + 24;
    // Targets that share a row (side-by-side boxes) have the same top: all of their buttons are
    // current together, so the first of a row can be highlighted too.
    let currentTop = null;
    const buttons = nav.querySelectorAll("[data-section]");
    const tops = new Map();
    for (const b of buttons) {
      const section = document.getElementById(b.dataset.section);
      const el = section && anchor(section);
      if (!el || !el.getClientRects().length) continue;
      const top = el.getBoundingClientRect().top;
      tops.set(b, top);
      if (top <= line) currentTop = top;
    }
    const currentSet = [...tops].filter(([, top]) => currentTop !== null && Math.abs(top - currentTop) <= 2).map(([b]) => b);
    const current = currentSet[0] || null;
    const moved = current && !current.classList.contains("active");
    for (const b of buttons) b.classList.toggle("active", currentSet.includes(b));
    // Where the bar is narrower than its buttons it scrolls sideways: keep the current one in it.
    if (moved) {
      const bar = nav.getBoundingClientRect(), box = current.getBoundingClientRect(), pad = 40;
      const shown = [...buttons].filter(b => !b.hidden);
      if (current === shown[0]) nav.scrollLeft = 0;
      else if (current === shown[shown.length - 1]) nav.scrollLeft = nav.scrollWidth;
      else if (box.left < bar.left + pad) nav.scrollLeft -= bar.left + pad - box.left;
      else if (box.right > bar.right - pad) nav.scrollLeft += box.right - (bar.right - pad);
    }
    markEdges();
  }
  // Fades the side of the bar that has more buttons past it.
  function markEdges() {
    nav.classList.toggle("more-left", nav.scrollLeft > 2);
    nav.classList.toggle("more-right", nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 2);
  }
  nav.addEventListener("scroll", markEdges, { passive: true });
  window.addEventListener("resize", markEdges, { passive: true });
  window.addEventListener("scroll", markSection, { passive: true });
  return { markSection, markEdges };
}

// Phones fold the Overview's longer sections. Each gets a button, in its heading or before a box
// that has none, which hides its boxes with a class that only counts at phone width (dashboard.css):
// never `hidden` or `display`, which mean the section has no data. The buttons exist on phones only.
const boxOf = id => document.getElementById(id);
const siblingsAfter = (el, stop) => {
  const out = [];
  for (let n = el.nextElementSibling; n && n !== stop; n = n.nextElementSibling) out.push(n);
  return out;
};
const OVERVIEW_FOLDS = [
  { id: "overview-drafting-help", boxes: () => [boxOf("helpWinBox")] },
  { id: "overview-run-readings", boxes: () => [boxOf("asc-readings-chart")] },
  { id: "overview-synergies-head", boxes: () => [boxOf("overview-synergies")] },
  { id: "overview-time", headless: true, boxes: () => [boxOf("overview-time").parentElement] },
  { id: "overview-by-month", boxes: () => [boxOf("overview-month").parentElement] },
  { id: "overview-by-ascension", boxes: () => [boxOf("overview-asc-win").parentElement] },
  { id: "op-board", headless: true, boxes: () => [boxOf("op-board")] },
  { id: "overview-choices", boxes: () => siblingsAfter(boxOf("overview-choices"), boxOf("overview-fights")).filter(el => !el.classList.contains("ov-fold-btn") && el.id !== "overview-fold-all") },
  { id: "overview-fights", boxes: () => siblingsAfter(boxOf("overview-fights")) },
];
// Every fold starts open. Seeded once, so what the reader folds stays folded.
const overviewOpen = new Set(OVERVIEW_FOLDS.map(f => f.id));

function applyOverviewFolds() {
  const phone = isPhone();
  for (const fold of OVERVIEW_FOLDS) {
    const section = boxOf(fold.id);
    const boxes = fold.boxes();
    if (!phone) {
      if (!fold.button) continue;
      if (fold.headless) fold.button.remove();
      else section.textContent = fold.button.textContent;
      fold.button = null;
      boxes.forEach(box => box.classList.remove("fold-shut", "fold-titled"));
      continue;
    }
    if (!fold.button) {
      const button = fold.button = document.createElement("button");
      button.type = "button";
      button.className = "ov-fold-btn";
      button.addEventListener("click", () => setOverviewFold(fold.id, !overviewOpen.has(fold.id)));
      if (fold.headless) {
        (fold.id === "overview-time" ? boxes[0] : section).before(button);
      } else {
        button.textContent = section.textContent;
        section.textContent = "";
        section.append(button);
      }
      button.setAttribute("aria-controls", boxes.map((box, i) => box.id || (box.id = `${fold.id}-fold-${i}`)).join(" "));
    }
    const open = overviewOpen.has(fold.id);
    fold.button.setAttribute("aria-expanded", String(open));
    boxes.forEach(box => box.classList.toggle("fold-shut", !open));
    if (fold.headless) {
      // The box's own title, which the button now shows.
      const title = section.querySelector(":scope > h3");
      if (title) fold.button.textContent = title.textContent;
      section.classList.add("fold-titled");
      fold.button.hidden = section.hidden || section.style.display === "none" || !title;
    }
  }
  let all = boxOf("overview-fold-all");
  if (!phone) { all?.remove(); return; }
  if (!all) {
    all = document.createElement("button");
    all.type = "button";
    all.id = "overview-fold-all";
    all.className = "run-tag run-tag-btn fold-all";
    all.addEventListener("click", () => {
      const open = !shownOverviewFolds().every(f => overviewOpen.has(f.id));
      shownOverviewFolds().forEach(f => overviewOpen[open ? "add" : "delete"](f.id));
      applyOverviewFolds();
      redrawUnfolded();
    });
  }
  // Right above the first section it folds, which the filters can change.
  const shown = shownOverviewFolds();
  all.hidden = !shown.length;
  if (shown.length) {
    const first = shown[0].headless ? shown[0].button : boxOf(shown[0].id);
    if (first.previousElementSibling !== all) first.before(all);
  } else if (!all.isConnected) {
    boxOf("overview-section-nav").after(all);
  }
  const open = shown.every(f => overviewOpen.has(f.id));
  all.textContent = open ? HELP_WORDS.collapseAll : HELP_WORDS.expandAll;
  all.setAttribute("aria-expanded", String(open));
}

// Folds whose section has data.
function shownOverviewFolds() {
  return OVERVIEW_FOLDS.filter(f => !boxOf(f.id).hidden && !f.button?.hidden);
}

// A chart first drawn folded had no size: the resize tells the charts to measure again.
function redrawUnfolded() {
  window.dispatchEvent(new Event("resize"));
}

function setOverviewFold(id, open) {
  if (!OVERVIEW_FOLDS.some(f => f.id === id)) return;
  overviewOpen[open ? "add" : "delete"](id);
  applyOverviewFolds();
  if (open) redrawUnfolded();
  else overviewJump.markSection();
}

// The Overview's bar. A section that is hidden (no OP runs, Run readings outside the modes that
// have them, Drafting help with no run to plot) loses its button, and a group heading over boxes
// that may be hidden (data-follows: their ids, space-separated) goes with them once all are hidden.
const overviewJump = setupJumpBar(document.getElementById("overview-section-nav"), {
  anchor: section => OVERVIEW_FOLDS.find(f => f.id === section.id && f.headless)?.button || section,
  // Only a folded section is opened: opening resizes, which redraws the charts.
  reveal: id => { if (isPhone() && !overviewOpen.has(id)) setOverviewFold(id, true); },
});
PHONE_MQ.addEventListener("change", () => { syncOverviewJump(); redrawUnfolded(); });
function syncOverviewJump() {
  const gone = el => !el || el.hidden || el.style.display === "none";
  for (const button of document.querySelectorAll("#overview-section-nav [data-section]")) {
    const target = document.getElementById(button.dataset.section);
    if (target.dataset.follows) {
      target.hidden = button.hidden = target.dataset.follows.split(/\s+/).every(id => gone(document.getElementById(id)));
    } else {
      button.hidden = target.hidden;
    }
  }
  applyOverviewFolds();
  overviewJump.markSection();
  overviewJump.markEdges();
}
