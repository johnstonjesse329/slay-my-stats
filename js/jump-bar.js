// =========================================================================
// Jump to bars
// =========================================================================
// The sticky "Jump to" bar of the run page and of the Overview: a click scrolls to the section
// under the button (data-section is its id), the section nearest the top is marked active, and
// the side of the bar that has more buttons past it fades. Returns the two updaters for callers
// that change which buttons show.

function setupJumpBar(nav) {
  nav.addEventListener("click", event => {
    const button = event.target.closest("[data-section]");
    if (!button) return;
    const section = document.getElementById(button.dataset.section);
    if (!section) return;
    section.focus({ preventScroll: true });
    section.scrollIntoView({ block: "start" });
  });
  // Marks the section nearest the top as the current one.
  function markSection() {
    if (!nav.offsetParent) return;
    const line = nav.offsetHeight + (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--filter-bar-h")) || 0) + 24;
    // Targets that share a row (side-by-side boxes) have the same top: all of their buttons are
    // current together, so the first of a row can be highlighted too.
    let currentTop = null;
    const buttons = nav.querySelectorAll("[data-section]");
    const tops = new Map();
    for (const b of buttons) {
      const el = document.getElementById(b.dataset.section);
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

// The Overview's bar. A section that is hidden (no OP runs, Run readings outside the modes that
// have them, Drafting help with no run to plot) loses its button, and a group heading over boxes
// that may be hidden (data-follows: their ids, space-separated) goes with them once all are hidden.
const overviewJump = setupJumpBar(document.getElementById("overview-section-nav"));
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
  overviewJump.markSection();
  overviewJump.markEdges();
}
