// -------------------------------------------------------------------------
// One placement rule for every floating box
// -------------------------------------------------------------------------
//
// Boxes that float next to something (a tooltip, the floor box, a card pop) used to carry their
// own placement maths, and each one failed in its own way: cut off at a window edge, scrolling
// although the window had room, or sitting on the thing they describe. placePopup does the
// geometry for all of them: measure the box, pick a side, set left/top (and max-height when it
// must scroll), report. Hover intent, focus, dismissal, touch and content stay with each caller.
//
// A box that uses it is listed in tools/check_popups.py's inventory; the check fails for a
// helper-placed box that was shown without the stamp placePopup leaves (box.dataset.placed).

// The window's size without the page's scrollbar (innerWidth/Height include it, which pushed a
// box near the right edge under the scrollbar and squeezed it narrower).
function viewportSize() {
  const { clientWidth: vw, clientHeight: vh } = document.documentElement;
  return { vw, vh };
}
// One axis: `raw` (the box's near edge) held `margin` inside a viewport `room` long, for a box
// `size` long. A box longer than the room sits at the margin.
function clampAxis(raw, size, room, margin = 8) {
  return Math.min(Math.max(raw, margin), Math.max(room - size - margin, margin));
}
// How far down the viewport the page's sticky bars (the nav, the filter bar, the run's jump bar) cover
// what scrolls under them: a box must open below that line, not under them. A bar holding `inside`
// (the filter bar, for its own lists) does not count.
function stickyClearance(inside = null) {
  let bottom = 0;
  for (const el of document.querySelectorAll(".site-nav, #shared-filter-bar, .detail-section-nav")) {
    const css = getComputedStyle(el);
    if (css.position !== "sticky" || (inside && el.contains(inside))) continue;
    const r = el.getBoundingClientRect();
    if (r.height && r.top <= (parseFloat(css.top) || 0) + 1) bottom = Math.max(bottom, r.bottom);
  }
  return bottom;
}

// Where a scrolling list under a button goes, from numbers only: below when its whole height fits
// there, else on the side with more room. `top`/`bottom` are the button's edges, `height` the list's
// CSS-capped height, `clear` the sticky bars' bottom. maxHeight is null when no cap is needed.
function listPlacement(top, bottom, height, vh, clear = 0, gap = 4, margin = 8) {
  const below = vh - margin - (bottom + gap);
  const above = top - gap - Math.max(margin, clear + 6);
  const up = height > below && above > below;
  const room = up ? above : below;
  return { up, maxHeight: height > room ? Math.max(Math.floor(room), 0) : null };
}
// Places an open list (position: absolute in the wrapper that holds its button).
function placeList(list) {
  list.classList.remove("opens-up");
  list.style.maxHeight = "";
  const r = list.parentElement.getBoundingClientRect();
  const { up, maxHeight } = listPlacement(r.top, r.bottom, list.offsetHeight, viewportSize().vh, stickyClearance(list));
  list.classList.toggle("opens-up", up);
  if (maxHeight != null) list.style.maxHeight = `${maxHeight}px`;
}

// A rect {left, top, right, bottom} from an element, a DOMRect, a {left, top, right, bottom}
// or a point {x, y} (a zero-size rect).
function popupRect(a) {
  if (!a) return null;
  if (a.getBoundingClientRect) a = a.getBoundingClientRect();
  if (a.left != null && a.right != null) return { left: a.left, top: a.top, right: a.right, bottom: a.bottom };
  return { left: a.x, top: a.y, right: a.x, bottom: a.y };
}
const popupOverlap = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
// Under this much room a box that scrolls is not worth showing as a sliver: it is clamped into
// the whole free window instead.
const POPUP_MIN_ROOM = 160;
// The least gap between a box beside its anchor and the anchor, when the preferred one doesn't fit.
const POPUP_MIN_GAP = 4;
// The furthest a candidate is nudged, along either axis, to clear a keepOut rect; only placePopup's third pass
// moves one further, and then only up or down.
const POPUP_MAX_SLIDE = 80;

// placePopup(box, anchor, opts) -> { side, left, top, clipped, fits }
//   box     the element, already filled and displayed (position: fixed, or absolute inside `container`)
//   anchor  the thing it describes: an element, a rect or a point {x, y}
//   opts.sides       preference order, from below | above | right | left | clear-left | clear-right
//                    (clear-*: beside everything in `avoid` / `clearFrom`, not just the anchor)
//   opts.gap         number, or {x, y}: the gap on the left/right sides and on the below/above ones
//   opts.margin      distance kept from the window edge (8)
//   opts.avoid       rects the box must not cover if any side can help (a chart's plot area, its legend,
//                    the trigger); below/above also step past the ones in their way
//   opts.keepOut     rects the box never covers while any position can avoid them (a widget fixed to the
//                    window's edge): a candidate over one is slid clear, or dropped if it can't be
//   opts.clearFrom   a rect clear-left/clear-right try first (the whole chart, so the box leaves its axis free)
//   opts.within      a rect clear-left/clear-right must stay inside (the chart's panel): past it they are dropped
//   opts.center      a point {x, y} the box centres on across its side instead of the anchor's centre
//                    (the pointer, when the anchor is a tall column)
//   opts.align       "center" (on the anchor, the default) or "start" (at its near edge)
//   opts.stickyAware the free area starts under the page's sticky bars (default true)
//   opts.container   the positioned ancestor the box sits in (it has no left/top relative to the window)
//   opts.scrollable  the user can reach the box to scroll it. Only then may it get a max-height and a
//                    `clipped` class; any other box is never given a scrollbar or a height smaller than its
//                    content: it is clamped into the window and may overlap `avoid`.
// The first side where the whole box fits without covering the anchor or `avoid` wins; else the first where it
// fits whole covering only `avoid` (never the anchor); else the first where it fits whole once moved under a keepOut
// rect, or over it, by however far that takes (the two passes before nudge at most POPUP_MAX_SLIDE); else, for a
// scrollable box taller than the window, the roomiest side with a max-height; else the box is clamped into the
// window. Always inside the window on both axes.
function placePopup(box, anchor, opts = {}) {
  const { sides = ["below", "above", "right", "left"], margin = 8, align = "center", stickyAware = true,
    scrollable = false, container = null } = opts;
  const gapX = typeof opts.gap === "object" && opts.gap ? opts.gap.x : opts.gap ?? 8;
  const gapY = typeof opts.gap === "object" && opts.gap ? opts.gap.y : opts.gap ?? 8;
  const a = popupRect(anchor);
  const avoid = (opts.avoid || []).map(popupRect).filter(Boolean);
  const clearFrom = popupRect(opts.clearFrom);
  const within = popupRect(opts.within);
  const keep = (opts.keepOut || []).map(popupRect).filter(Boolean);

  box.style.maxHeight = "";
  box.classList.remove("clipped");
  box.style.left = "0px";
  box.style.top = "0px";
  if (container) { box.style.right = box.style.bottom = "auto"; box.style.transform = "none"; }
  let w = box.offsetWidth, h = box.offsetHeight;

  const { vw, vh } = viewportSize();
  const free = { left: margin, right: vw - margin, top: stickyAware ? Math.max(margin, stickyClearance() + 6) : margin, bottom: vh - margin };
  const clampX = x => Math.min(Math.max(x, free.left), Math.max(free.right - w, free.left));
  const clampY = y => Math.min(Math.max(y, free.top), Math.max(free.bottom - h, free.top));
  const cx = opts.center?.x ?? (a.left + a.right) / 2, cy = opts.center?.y ?? (a.top + a.bottom) / 2;
  const xStart = () => clampX(align === "start" ? a.left : cx - w / 2);
  const yStart = () => clampY(align === "start" ? a.top : cy - h / 2);

  // Where the box would sit on a side: left/top, the cross axis held inside the free area, the main axis not.
  const cand = (side, raw = false, far = false) => {
    let left, top;
    if (side === "below" || side === "above") {
      left = xStart();
      const hit = avoid.filter(r => r.left < left + w && r.right > left);
      if (side === "below") {
        top = Math.max(a.bottom, ...hit.filter(r => r.bottom > a.top).map(r => r.bottom)) + gapY;
      } else {
        top = Math.min(a.top, ...hit.filter(r => r.top < a.bottom).map(r => r.top)) - gapY - h;
      }
    } else if (side === "right") {
      // The gap shrinks (to POPUP_MIN_GAP) before the box gives up the side.
      left = a.right + gapX; top = yStart();
      if (left + w > free.right) left = Math.max(a.right + POPUP_MIN_GAP, free.right - w);
    } else if (side === "left") {
      left = a.left - gapX - w; top = yStart();
      if (left < free.left) left = Math.min(a.left - POPUP_MIN_GAP - w, free.left);
    } else {
      // clear-left / clear-right: past the chart (clearFrom) when the window has room there, else past
      // everything to avoid, else past the anchor.
      const set = avoid.length ? avoid : [a];
      const lo = Math.min(...set.map(r => r.left)), hi = Math.max(...set.map(r => r.right));
      top = yStart();
      if (side === "clear-left") {
        left = clearFrom && clearFrom.left - gapX - w >= free.left ? clearFrom.left - gapX - w : lo - gapX - w;
      } else {
        left = clearFrom && clearFrom.right + gapX + w <= free.right ? clearFrom.right + gapX : hi + gapX;
      }
    }
    const c = { left, top, right: left + w, bottom: top + h };
    // clear-* past the edge of opts.within is no side at all (kept in the raw form, which only sizes a fallback).
    if (!raw && within && (side === "clear-left" || side === "clear-right") &&
        (c.left < within.left - 0.5 || c.right > within.right + 0.5)) return null;
    return raw ? c : slide(c, far);
  };
  // A candidate over a keepOut rect, moved so it is clear of them, the anchor and the window's edge; null when no
  // move does. Normally the shortest such move along either axis, at most POPUP_MAX_SLIDE. `far`: any distance,
  // but only vertically (sideways could leave `within` or cross the anchor), under the rect before over it, so
  // the box doesn't change ends as the pointer crosses the rect's middle.
  const slide = (c, far) => {
    const hit = keep.find(r => popupOverlap(c, r));
    if (!hit) return c;
    const up = [0, hit.top - margin - c.bottom], down = [0, hit.bottom + margin - c.top];
    const moves = far ? [down, up] : [[hit.left - margin - c.right, 0], [hit.right + margin - c.left, 0], up, down]
      .sort((m, n) => Math.abs(m[0] + m[1]) - Math.abs(n[0] + n[1]));
    for (const [dx, dy] of moves) {
      if (!far && Math.abs(dx + dy) > POPUP_MAX_SLIDE) break;   // a nudge, not a different position
      const m = { left: c.left + dx, right: c.right + dx, top: c.top + dy, bottom: c.bottom + dy };
      if (inside(m) && !popupOverlap(m, a) && !keep.some(r => popupOverlap(m, r))) return m;
    }
    return null;
  };
  const inside = c => c.left >= free.left - 0.5 && c.right <= free.right + 0.5 && c.top >= free.top - 0.5 && c.bottom <= free.bottom + 0.5;

  let pick = null;
  for (const side of sides) {
    const c = cand(side);
    if (c && inside(c) && !popupOverlap(c, a) && !avoid.some(r => popupOverlap(c, r))) { pick = { side, c, fits: true }; break; }
  }
  if (!pick) for (const side of sides) {
    const c = cand(side);
    if (c && inside(c) && !popupOverlap(c, a)) { pick = { side, c, fits: true }; break; }
  }
  // No side within a nudge: a long move past keepOut still beats clamping the box over its anchor.
  if (!pick && keep.length) for (const side of sides) {
    const c = cand(side, false, true);
    if (c && inside(c) && !popupOverlap(c, a)) { pick = { side, c, fits: true }; break; }
  }
  let clipped = false;
  // A box that fits the window's height never scrolls: it is held inside the window below instead.
  if (!pick && scrollable && h > free.bottom - free.top) {
    // The roomiest side, if that is more than a sliver: its room becomes the box's max-height.
    let best = null;
    for (const side of sides) {
      const c = cand(side, true);
      let room;
      if (side === "below") room = free.bottom - Math.max(c.top, free.top);
      else if (side === "above") room = Math.min(c.bottom, free.bottom) - free.top;
      else room = c.left >= free.left - 0.5 && c.right <= free.right + 0.5 && !popupOverlap(c, a) ? free.bottom - free.top : 0;
      if (room >= POPUP_MIN_ROOM && (!best || room > best.room)) best = { side, room };
    }
    if (best) {
      box.style.maxHeight = Math.floor(best.room) + "px";
      box.classList.add("clipped");
      w = box.offsetWidth; h = box.offsetHeight;   // a scrollbar can change the width
      const c = cand(best.side, true);
      if (best.side === "below") c.top = Math.max(c.top, free.top);
      else if (best.side === "above") c.top = Math.max(free.top, c.bottom - h);
      else c.top = free.top;
      clipped = true;
      pick = { side: best.side, c: { ...c, bottom: c.top + h }, fits: false };
    }
  }
  if (!pick) {
    // Nothing fits whole and nothing may scroll (or the window is too small): held inside the window,
    // on the first side that leaves the anchor uncovered and off keepOut, covering `avoid` if it has to;
    // else the side that covers the least of the anchor.
    let least = null;
    for (const side of sides) {
      const c = cand(side, true), left = clampX(c.left), top = clampY(c.top);
      const r = { left, top, right: left + w, bottom: top + h };
      const hit = popupOverlap(r, a);
      const area = hit ? (Math.min(r.right, a.right) - Math.max(r.left, a.left) || 1) * (Math.min(r.bottom, a.bottom) - Math.max(r.top, a.top) || 1) : 0;
      const over = keep.some(k => popupOverlap(r, k));
      if (!hit && !over) { pick = { side, c: r, fits: false }; break; }
      const score = area + (over ? 1e6 : 0);
      if (!least || score < least.score) least = { score, side, c: r };
    }
    if (!pick) pick = { side: least.side, c: least.c, fits: false };
  }

  let { left, top } = pick.c;
  if (container) {
    // The box's own coordinates: from the container's padding edge, scrolled with it.
    const cr = container.getBoundingClientRect();
    left += container.scrollLeft - cr.left - container.clientLeft;
    top += container.scrollTop - cr.top - container.clientTop;
    box.style.right = box.style.bottom = "auto";
    box.style.transform = "none";
  }
  box.style.left = `${left}px`;
  box.style.top = `${top}px`;
  box.dataset.placed = pick.side;
  return { side: pick.side, left: pick.c.left, top: pick.c.top, clipped, fits: pick.fits };
}

// Placement again when the box changes size after it was placed (card pictures that load late make a
// tooltip taller): `replace` is the caller's own re-run of placePopup. Watches until the returned stop
// function is called (on close), or the box is shut. Its own max-height changes don't re-trigger it:
// the size it settled on is the baseline.
function watchPopup(box, replace) {
  unwatchPopup(box);
  if (typeof ResizeObserver === "undefined") return () => {};
  let w = box.offsetWidth, h = box.offsetHeight;
  const ro = new ResizeObserver(() => {
    if (!box.isConnected || !box.offsetWidth) { unwatchPopup(box); return; }
    if (box.offsetWidth === w && box.offsetHeight === h) return;
    ro.disconnect();
    const scrolled = box.scrollTop;   // a reader part-way down a clipped box stays there
    replace();
    box.scrollTop = scrolled;
    w = box.offsetWidth; h = box.offsetHeight;
    ro.observe(box);
  });
  ro.observe(box);
  box._popupWatch = ro;
  return () => unwatchPopup(box);
}
function unwatchPopup(box) {
  if (box._popupWatch) { box._popupWatch.disconnect(); box._popupWatch = null; }
}
