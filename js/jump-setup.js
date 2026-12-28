// =========================================================================
// Jump to bars
// =========================================================================
// The sticky "Jump to" bar of the run page, the Overview and the Hall of Fame: a click scrolls to the section
// under the button (data-section is its id), the section nearest the top is marked active, and
// the side of the bar that has more buttons past it fades. Returns the two updaters for callers
// that change which buttons show.

// `anchor` is the element that stands for a target on screen, `reveal` opens a folded one before
// the scroll; both default to a target that is always there.
function setupJumpBar(nav, { anchor = section => section, reveal = () => {} } = {}) {
  // The button last tapped, until the reader scrolls by hand: at the end of the page it stays the current one.
  let tapped = null;
  for (const type of ["wheel", "touchstart", "mousedown", "keydown"]) window.addEventListener(type, () => { tapped = null; }, { capture: true, passive: true });
  nav.addEventListener("click", event => {
    const button = event.target.closest("[data-section]");
    if (!button) return;
    const section = document.getElementById(button.dataset.section);
    if (!section) return;
    reveal(section.id);
    section.focus({ preventScroll: true });
    anchor(section).scrollIntoView({ block: "start" });
    tapped = button;
    markSection();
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
    // Scrolled to the end, a short last section never reaches the top: it is the current one, unless another was tapped.
    if (window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2 && tops.size) currentTop = tops.get(tapped) ?? Math.max(...tops.values());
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
