// =========================================================================
// Sticky offsets
// =========================================================================
// The filter bar clears the sticky page tabs. Other sticky controls clear
// the height of the tabs and, when it is sticky, the filter bar.

// On a profile the tabs sit inside the site nav (boot.js joinPageTabs), and the nav is what sticks.
function stickyTabsBar() {
  const tabs = document.querySelector(".page-tabs");
  return (tabs && tabs.closest(".site-nav")) || tabs;
}

function syncFilterBarOffset() {
  const bar = document.getElementById("shared-filter-bar");
  if (!bar) return;
  const tabs = stickyTabsBar();
  // On narrow screens the nav is rows (players.css grid) and only its tabs row stays on screen: the
  // nav sticks at minus the height of the rows above the tabs, so those scroll away.
  let lift = 0;
  // (On a phone the nav does not stick at all, so there is nothing to lift: the filter bar is the sticky bar.)
  if (tabs && tabs.classList.contains("site-nav") && getComputedStyle(tabs).display === "grid" && getComputedStyle(tabs).position === "sticky") {
    lift = Math.floor(tabs.querySelector(".page-tabs").offsetTop);
  }
  if (tabs && tabs.classList.contains("site-nav")) tabs.style.top = lift ? `${-lift}px` : "";
  const tabsHeight = tabs && getComputedStyle(tabs).position === "sticky"
    ? Math.ceil(tabs.getBoundingClientRect().height) - lift : 0;
  const barHeight = getComputedStyle(bar).position === "sticky"
    ? Math.ceil(bar.getBoundingClientRect().height) : 0;
  document.documentElement.style.setProperty("--page-tabs-h", `${tabsHeight}px`);
  document.documentElement.style.setProperty("--filter-bar-h", `${tabsHeight + barHeight}px`);
}

(function watchFilterBarOffset() {
  const bar = document.getElementById("shared-filter-bar");
  if (!bar) return;
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(syncFilterBarOffset);
    ro.observe(bar);
    const tabs = stickyTabsBar();
    if (tabs) ro.observe(tabs);
  }
  window.addEventListener("resize", syncFilterBarOffset);
  syncFilterBarOffset();
})();

// Sticky rows under a "Jump to" bar dock at its height, which differs by page, width and font: measure it
// into --detail-nav-h. While the bar is hidden the stylesheet's value stands. On a phone the run page's
// bar carries a line naming the open run on top of it: that counts towards the height, and its own height
// goes into --detail-run-line-h, where the bar sticks (dashboard.css).
(function watchSectionNavOffset() {
  if (typeof ResizeObserver !== "function") return;
  for (const nav of document.querySelectorAll(".detail-section-nav")) {
    const page = nav.closest("#detail-content, #page-overview");
    if (!page) continue;
    const line = page.querySelector(".detail-run-line");
    const ro = new ResizeObserver(() => {
      const lineHeight = line ? line.getBoundingClientRect().height : 0;
      const height = nav.getBoundingClientRect().height;
      if (height) page.style.setProperty("--detail-nav-h", `${height + lineHeight}px`);
      else page.style.removeProperty("--detail-nav-h");
      if (line) document.documentElement.style.setProperty("--detail-run-line-h", `${lineHeight}px`);
    });
    ro.observe(nav, { box: "border-box" });
    if (line) ro.observe(line, { box: "border-box" });
  }
})();
