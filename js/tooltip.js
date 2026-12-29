// -------------------------------------------------------------------------
// Shared floating tooltip — charts and plain table cells alike
// -------------------------------------------------------------------------
//
// Two problems, one fix. Chart.js's built-in canvas-drawn tooltip only
// tries to stay inside the chart's own plot area — it has no idea where
// the browser viewport ends, so a tooltip near the edge of a chart (e.g.
// the last point on a line chart) can render partly or fully off-screen.
// Separately, table cells across the dashboard used the native `title`
// attribute for hover detail, which renders in the browser's own slow,
// unstyled tooltip — visually inconsistent with everything else here.
//
// Both are replaced by one real DOM element, reused for both cases (a
// viewer only ever hovers a chart or a table cell, never both at once),
// positioned by whichever caller is active and clamped to the viewport so
// it can never render off-screen. Chart hovers go through
// chartTooltipHandler, wired in globally via Chart.defaults so every chart
// gets it for free — each chart's own `callbacks` (title/label/
// beforeLabel/afterLabel) are untouched and still drive the content, since
// Chart.js still runs them and builds tooltip.title/tooltip.body even with
// the canvas draw disabled. Table cells opt in with a `data-tip` attribute
// (instead of `title`) — see the delegated listeners at the bottom of this
// section.

// WebKit re-hit-tests a tap's point after the tap swaps the page, and sends mouse-type hover events to
// whatever is there now though nothing moved. Drop those, or that element's tip opens by itself. It also
// sets :hover there, with no event at all when the swap didn't scroll, so a tap's click shuts the CSS
// :hover popups until a mouse moves (js/card-face.js lifts it). A tapped popup is .tip-open, which that
// rule exempts; the event art preview has no such class, so a tap on its thumbnail is left alone.
let touchPressed = null, tapPoint = null;
window.addEventListener("pointerdown", e => { touchPressed = e.pointerType !== "mouse" ? e.target : null; },
  { capture: true, passive: true });
window.addEventListener("mousedown", e => { if (touchPressed) tapPoint = { x: e.clientX, y: e.clientY }; },
  { capture: true, passive: true });
window.addEventListener("click", e => {
  if (touchPressed && !e.target.closest?.(".event-art-thumbnail")) document.body.classList.add("suppress-hover-tooltips");
}, true);
function dropTapGhostHover(e) {
  if (e.pointerType !== undefined && e.pointerType !== "mouse") return;
  if (!touchPressed || !tapPoint) return;
  if (Math.abs(e.clientX - tapPoint.x) > 1 || Math.abs(e.clientY - tapPoint.y) > 1) {
    // A pointer event elsewhere is a real mouse; a plain mouse event there is a new tap's own.
    if (e.pointerType === "mouse") touchPressed = tapPoint = null;
    return;
  }
  if (e.target === touchPressed || e.target.contains?.(touchPressed)) return;   // the tap's own events
  e.stopImmediatePropagation();
}
for (const type of ["pointerover", "pointerenter", "pointermove", "mouseover", "mouseenter", "mousemove"])
  window.addEventListener(type, dropTapGhostHover, true);
let floatingTooltipEl = null;
function getFloatingTooltipEl(anchor = null) {
  if (!floatingTooltipEl) {
    floatingTooltipEl = document.createElement("div");
    floatingTooltipEl.className = "chart-tooltip";
    floatingTooltipEl.addEventListener("pointerdown", e => {
      // A touch card preview opens on pointerdown. Keep the metric focused
      // so mobile Safari doesn't close the preview when it moves focus.
      if (e.pointerType !== "mouse" && e.target.closest(".party-support-card")) e.preventDefault();
    });
    floatingTooltipEl.addEventListener("focusout", e => {
      if (tipTrigger?.classList.contains("party-support-example") &&
          !floatingTooltipEl.contains(e.relatedTarget) && e.relatedTarget !== tipTrigger) scheduleTipHide();
    });
  }
  if (anchor) {
    if (floatingTooltipEl.previousElementSibling !== anchor) anchor.after(floatingTooltipEl);
  } else if (floatingTooltipEl.parentNode !== document.body) {
    document.body.appendChild(floatingTooltipEl);
  }
  return floatingTooltipEl;
}

// Every box this file shows is placed by placePopup (js/popup-place.js): inside the window, below
// the sticky bars, off what it describes. viewportSize and clampAxis live there too.

// How the shared box is hidden. The three rules below are WCAG 1.4.13 (content
// on hover or focus), which is what Tippy.js and Floating UI implement too:
//   hoverable   the pointer can travel onto the box without it closing (a short
//               grace delay on leaving the trigger, cancelled by entering the box)
//   persistent  it stays until the pointer is outside both, or focus moves on
//   dismissible Esc, or a tap/click anywhere outside it, closes it
// Chart tooltips follow the pointer and aren't enterable; text tips and rich
// card/relic tips are ("tip-live").
const TIP_GRACE_MS = 150;
let tipTrigger = null;
let tipHideTimer = null;
let tapTitleTrigger = null;
let tapDataTrigger = null;
function cancelTipHide() {
  clearTimeout(tipHideTimer);
  tipHideTimer = null;
}
// `from`: the element the pointer or focus left, when the caller knows it.
function scheduleTipHide(from = null) {
  // A tapped title's box has no hover or focus to leave: the mouseout and blur a browser sends after
  // the tap must not close it. It closes on an outside press, Escape or a scroll.
  if (tipTrigger && tipTrigger === tapTitleTrigger) return;
  // A tapped data-tip's box closes on leaving its own trigger only: the mouseout and blur that follow the
  // tap come from the trigger pressed before it.
  if (tipTrigger && tipTrigger === tapDataTrigger && !tipTrigger.contains(from)) return;
  cancelTipHide();
  tipHideTimer = setTimeout(hideSharedTooltip, TIP_GRACE_MS);
}
// `onPurpose`: the page closed it because of what the player did, so it did not shut by itself.
function hideSharedTooltip(onPurpose) {
  cancelTipHide();
  if (tipTrigger?.classList.contains("party-support-example")) floatingTooltipEl?.replaceChildren();
  tipTrigger = null;
  tapTitleTrigger = null;
  tapDataTrigger = null;
  window.SmsSpeed?.tipHidden(onPurpose === true);   // site/speed.js counts a tapped box that shuts by itself
  if (!floatingTooltipEl) return;
  unwatchPopup(floatingTooltipEl);
  floatingTooltipEl.style.opacity = 0;
  floatingTooltipEl.classList.remove("chart-tooltip-rich", "tip-live");
}

function chartTooltipHandler({ chart, tooltip }) {
  const el = getFloatingTooltipEl();

  if (tooltip.opacity === 0) {
    el.style.opacity = 0;
    el.classList.remove("tip-live");
    return;
  }
  cancelTipHide();
  tipTrigger = null;
  el.classList.remove("tip-live", "chart-tooltip-rich");

  const colors = tooltip.labelColors || [];
  el.innerHTML =
    (tooltip.title || []).map(t => `<div class="chart-tooltip-title">${t}</div>`).join("") +
    (tooltip.body || []).map((b, i) => {
      // "index" mode + intersect:false (used throughout so a near-zero bar/
      // point is still hoverable) means every dataset shows up in the
      // tooltip at every x position, even where a dataset's own label
      // callback returns null for "no data here" (e.g. no run reached a
      // 7th Act 1 elite). Chart.js's canvas tooltip quietly drew nothing
      // for those; a real DOM row can't just omit itself the same way
      // without leaving a swatch with nothing next to it, so fall back to
      // an explicit "no data" line instead.
      const lines = [...b.before, ...b.lines, ...b.after];
      const text = lines.length
        ? lines.join("<br>")
        : ` ${tooltip.dataPoints[i]?.dataset?.label ?? "—"}: N/A`;
      const swatch = colors[i]
        ? `<span class="chart-tooltip-swatch" style="background:${colors[i].backgroundColor};border-color:${colors[i].borderColor}"></span>`
        : "";
      return `<div class="chart-tooltip-row">${swatch}<span class="chart-tooltip-lines">${text}</span></div>`;
    }).join("");

  unwatchPopup(el);
  el.style.opacity = tooltip.opacity;

  // Beside the point(s) the readout is about, never over them: the caret and every active
  // data point make up the area it keeps clear of.
  const canvasRect = chart.canvas.getBoundingClientRect();
  let l = tooltip.caretX, r = tooltip.caretX, t = tooltip.caretY, b = tooltip.caretY;
  for (const dp of tooltip.dataPoints || []) {
    const e = dp.element;
    const p = e && (e.tooltipPosition ? e.tooltipPosition(true) : e);
    if (!p || !isFinite(p.x) || !isFinite(p.y)) continue;
    l = Math.min(l, p.x); r = Math.max(r, p.x); t = Math.min(t, p.y); b = Math.max(b, p.y);
  }
  const pad = 4;
  placePopup(el, {
    left: canvasRect.left + l - pad, right: canvasRect.left + r + pad,
    top: canvasRect.top + t - pad, bottom: canvasRect.top + b + pad,
  }, { sides: ["right", "left", "above", "below"], gap: 12, keepOut: floatingWidgetRects() });
}

Chart.defaults.plugins.tooltip.enabled = false;
Chart.defaults.plugins.tooltip.external = chartTooltipHandler;
// Applies to every chart via defaults, same as enabled/external above — an
// instant pop reads as more responsive and matches the rest of the
// dashboard's hover tooltips (card/relic/node), which are plain CSS
// :hover with no fade.
Chart.defaults.plugins.tooltip.animation = false;

// `data-tip` replaces `title` on table cells (and a couple of other spots)
// so they get the same instant, styled, viewport-clamped tooltip as charts
// instead of the browser's native one. A literal "\n" in the tip text
// becomes a line break, matching how native title tooltips rendered
// multi-line content — every data-tip value in this file was written with
// that in mind.
function showTableTooltip(target, clientX = null, clientY = null) {
  const text = target.dataset.tip;
  if (!text) return;
  if (target.dataset.encounterTip) {
    const html = buildEncounterTooltip(target.dataset.encounterTip, text);
    if (html) {
      showFloatingHtmlTooltip(target, html);
      return;
    }
  }
  const template = target.querySelector(":scope > template");
  const el = getFloatingTooltipEl(template ? target : null);
  cancelTipHide();
  if (template && tipTrigger === target) return;
  tipTrigger = target;
  el.classList.remove("chart-tooltip-rich", "tip-passive");
  el.classList.add("tip-live");
  unwatchPopup(el);
  if (template) el.replaceChildren(template.content.cloneNode(true));
  else el.innerHTML = text.split("\n").map(line => `<div>${line}</div>`).join("");
  el.style.opacity = 1;
  window.SmsSpeed?.tipShown(target);

  const rect = target.getBoundingClientRect();
  // Anchor next to the pointer when a mouse supplied one: data-tip targets can
  // be full-width blocks (section headings), where centering on the element
  // would pop the tooltip in the middle of the chart instead of under the
  // text being hovered. Without pointer coords (keyboard focus) fall back to
  // centering under the element.
  if (!template && clientX != null && clientY != null) {
    // Below and to the right of the pointer; above it when the window ends below.
    placePopup(el, { x: clientX + 14, y: clientY }, { sides: ["below", "above", "right", "left"], gap: { x: 6, y: 16 }, align: "start", scrollable: true });
  } else {
    placePopup(el, rect, { sides: ["below", "above", "right", "left"], gap: 6, avoid: [rect], scrollable: true });
  }
  // scrollable: a list too long for the window (a run's 30 loaded mods on a phone) keeps to the room beside
  // its trigger and scrolls. Clamped whole into the window it covered the trigger, and the tap that opened
  // it then closed it: the press's mouse events left the trigger for the box now under the finger.
}
function hideTableTooltip(from) {
  scheduleTipHide(from);
}
document.addEventListener("mouseover", e => {
  const target = e.target.closest("[data-tip]");
  if (target) showTableTooltip(target, e.clientX, e.clientY);
});
document.addEventListener("mouseout", e => {
  const target = e.target.closest("[data-tip]");
  // Moving onto the box itself is not leaving: it is read (and scrolled) there.
  if (target && !target.contains(e.relatedTarget) && !floatingTooltipEl?.contains(e.relatedTarget)) hideTableTooltip(target);
});
// Keyboard parity: hover-only data-tip content is invisible to keyboard users.
// When a data-tip-bearing control gains focus (e.g. the tabindexed Personal
// Bests stat links), surface the same floating tooltip; dismiss on blur.
document.addEventListener("focusin", e => {
  const target = e.target.closest("[data-tip]");
  if (target) showTableTooltip(target);
});
document.addEventListener("focusout", e => {
  const target = e.target.closest("[data-tip]");
  if (target && !target.contains(e.relatedTarget) &&
      !(floatingTooltipEl?.previousElementSibling === target && floatingTooltipEl.contains(e.relatedTarget))) hideTableTooltip(target);
});
// These open on any touch release over them, controls included. Every other data-tip opens on a tap (below).
const RELEASE_TIPS = "[data-encounter-tip], .event-share[data-tip], .party-support-example";
document.addEventListener("pointerup", e => {
  if (e.pointerType === "touch" || e.pointerType === "pen") {
    const target = e.target.closest(RELEASE_TIPS);
    if (target) showTableTooltip(target);
  }
});

// Rich-content variant of the same floating element, for callers that need
// the full card/relic tooltip markup (buildCardTooltip/buildRelicTooltip)
// rather than plain text lines. Needed anywhere that markup would otherwise
// sit inside a scrolling `.pivot-wrap` (overflow-y:auto clips an absolutely-
// positioned .card-tooltip-wrap child) -- appending to document.body instead
// sidesteps that clipping entirely, same as the chart tooltip above.
// `passive`: the box can't be entered (pointer-events:none), for triggers that sit
// inside another hover tooltip -- a box the pointer can land on would take the
// hover away from that tooltip and close it.
function showFloatingHtmlTooltip(target, html, passive = false) {
  if (!html) return;
  const el = getFloatingTooltipEl();
  cancelTipHide();
  tipTrigger = target;
  el.classList.add("chart-tooltip-rich", "tip-live");
  el.classList.toggle("tip-passive", passive);
  el.innerHTML = html;
  loadDeferredImages(el);
  el.style.opacity = 1;
  window.SmsSpeed?.tipShown(target);

  const rect = target.getBoundingClientRect();
  const place = () => placePopup(el, rect, { sides: ["below", "above", "right", "left"], gap: 6, align: "start", avoid: [rect] });
  place();
  // A card face's art only starts loading now (loadDeferredImages), so the box
  // grows after it's placed; watchPopup places it again, or one near the bottom
  // of the window runs off it.
  watchPopup(el, place);
}
function hideFloatingHtmlTooltip(e) {
  scheduleTipHide(e?.target);
}

// Entering the box keeps it; leaving it (with a mouse) starts the same grace
// delay, so moving back onto the trigger doesn't flicker it shut.
document.addEventListener("pointerenter", e => {
  if (floatingTooltipEl && e.target === floatingTooltipEl) cancelTipHide();
}, true);
document.addEventListener("pointerleave", e => {
  if (floatingTooltipEl && e.target === floatingTooltipEl && e.pointerType === "mouse"
      && floatingTooltipEl.classList.contains("tip-live")) scheduleTipHide(tipTrigger);
}, true);

// Card/relic/node tooltips (card-face.js, run-detail.js, render-helpers.js)
// open via :focus-within on a tabindex="0" trigger, so a touch tap can
// reveal them the same way a mouse hover does. But a tap only ever *moves*
// focus on iOS/Android when it lands on something itself focusable --
// tapping blank space elsewhere on the page doesn't blur the trigger, so
// the tooltip lingers open forever. The same goes for the shared box
// (data-tip text, rich card/relic, a chart's): no mouseout ever comes on a
// touch screen. So any press outside a tooltip and its trigger closes it; a
// press inside it (to read or scroll it) keeps it. A press on a different
// trigger closes this one and the browser's own focus-follows-tap, the
// compat mouseover that follows, or the tap's own release opens that one right after.
const TIP_FOCUS_TRIGGERS = ".card-tile, .relic-tile, .fav-item, .run-boon-wrap, .node-card, .site-tip, .event-art-thumbnail";
function dismissTipsOutside(target) {
  const active = document.activeElement;
  if (active && active.matches(TIP_FOCUS_TRIGGERS) && !active.contains(target)) active.blur();
  const inBox = floatingTooltipEl && floatingTooltipEl.contains(target);
  const onTrigger = tipTrigger && tipTrigger.contains(target);
  if (!inBox && !onTrigger) hideSharedTooltip();
  // Chart.js keeps its hover state until the pointer next moves over a
  // canvas, so tapping the same point again would change nothing and the box
  // would stay hidden. Clear it on every chart but the one pressed.
  if (typeof Chart !== "undefined" && Chart.instances) {
    for (const chart of Object.values(Chart.instances)) {
      if (chart.canvas.contains(target) || !chart.tooltip?.getActiveElements().length) continue;
      chart.tooltip.setActiveElements([], { x: 0, y: 0 });
      chart.setActiveElements([]);
      chart.update("none");
    }
  }
}
document.addEventListener("pointerdown", e => dismissTipsOutside(e.target), { capture: true, passive: true });

// ---- Which input opened it: a card or tooltip pops only for the pointer over its own trigger ----
// A mouse click focuses a control (and a click on a row focuses the row), but that focus must never
// open or hold a popup once the pointer has left: only keyboard focus opens one. :focus-visible is
// false after a mouse click in Chromium and WebKit but not on every engine and not after a key
// pressed mid-click, so the last input is tracked as well: keyboardFocus() is true only for a focus
// that follows a key press and that the browser itself calls focus-visible. A phone tap has its own
// path (pointerdown with a non-mouse pointer opens the popup, a press elsewhere closes it), so a
// hybrid device that has both a mouse and a screen behaves by the input actually used.
let lastInputKeyboard = false;
document.addEventListener("keydown", e => {
  lastInputKeyboard = true;
  if (e.key === "Tab") {
    closeTouchTips();
    document.documentElement.classList.add("kbd-nav"); // the CSS openers' keyboard gate (dashboard.css :root.kbd-nav)
  }
}, { capture: true, passive: true });
document.addEventListener("pointerdown", () => {
  lastInputKeyboard = false;
  document.documentElement.classList.remove("kbd-nav");
}, { capture: true, passive: true });
function keyboardFocus(el) {
  return lastInputKeyboard && !!el?.matches?.(":focus-visible");
}
// The CSS popups that open on :hover (deck tiles, relic tiles, boons, favourites, map nodes) open on a tap
// by the class this sets (`.tip-open`, which the CSS lists next to :hover and :focus-visible), not by
// :focus-within, which a mouse click would leave on. A press anywhere else closes it.
const TOUCH_TIP_TRIGGERS = ".card-tile, .relic-tile, .fav-item, .run-boon-wrap, .node-card";
const TOUCH_TIP_BOXES = ".card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .deck-offers-tip";
let touchTipOpenedAt = 0;
function closeTouchTips(except = null) {
  for (const el of document.querySelectorAll(".tip-open")) if (el !== except) el.classList.remove("tip-open");
}
// True when the trigger has a box that is showing (a relic tile only has one inside the phone layout).
function tipBoxShows(trigger) {
  // A scroll shuts every hover popup until the mouse moves (suppress-hover-tooltips); a tap still owns its own.
  const suppressed = document.body.classList.contains("suppress-hover-tooltips");
  if (suppressed) document.body.classList.remove("suppress-hover-tooltips");
  const shows = [...trigger.querySelectorAll(TOUCH_TIP_BOXES)].some(b => {
    const cs = getComputedStyle(b);
    return cs.display !== "none" && cs.visibility !== "hidden";
  });
  if (suppressed) document.body.classList.add("suppress-hover-tooltips");
  return shows;
}
document.addEventListener("pointerdown", e => {
  const t = e.pointerType !== "mouse" ? e.target.closest?.(TOUCH_TIP_TRIGGERS) : null;
  closeTouchTips(t);
  if (!t) return;
  t.classList.add("tip-open");
  if (tipBoxShows(t)) touchTipOpenedAt = performance.now();
  else t.classList.remove("tip-open"); // nothing shows here: leave no class behind
}, { capture: true, passive: true });
// A tap owns the popup only until the input changes: a mouse moving, Tab, focus leaving it, or a scroll
// (the scroll a tap's own focus causes is let through).
document.addEventListener("pointermove", e => {
  if (e.pointerType === "mouse" && document.querySelector(".tip-open")) closeTouchTips();
}, { capture: true, passive: true });
document.addEventListener("focusout", e => {
  const owner = e.target.closest?.(".tip-open");
  if (owner && !owner.contains(e.relatedTarget)) owner.classList.remove("tip-open");
});
document.addEventListener("scroll", () => {
  if (performance.now() - touchTipOpenedAt > 400) closeTouchTips();
}, { capture: true, passive: true });
// A floating tooltip a control opens on focus: keyboard focus only, or a tap (pointerdown, non-mouse).
// The mouse opens it by hovering the control itself.
function bindFocusTip(el, show, hide = hideFloatingHtmlTooltip) {
  el.addEventListener("focus", () => { if (keyboardFocus(el)) show(); });
  el.addEventListener("pointerdown", e => { if (e.pointerType !== "mouse") show(); });
  el.addEventListener("blur", hide);
}

// Tap-through: on a touch screen the tap that opens a tooltip lands its click on whatever the
// tooltip put under the finger, so a link or button in it fired at once with no second tap.
// A click inside a tooltip is kept only when its press began inside one too.
const TIP_BOXES = ".chart-tooltip, .card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .floor-tip";
let pressStartedInTip = false, pressWasTouch = false, touchTipStart = null;
document.addEventListener("pointerdown", e => {
  pressStartedInTip = !!e.target.closest(TIP_BOXES);
  pressWasTouch = e.pointerType === "touch" || e.pointerType === "pen";
  touchTipStart = pressStartedInTip && e.pointerType === "touch" ? [e.clientX, e.clientY] : null;
}, { capture: true, passive: true });

function dismissTipSurface(box, target) {
  const control = target.closest("a, button, input, select, textarea, summary, [data-pick], [data-card-pop]");
  if (control && box.contains(control)) return false;
  if (box.classList.contains("floor-tip")) closeFloorTip();
  dismissTips();
  return true;
}

// Mobile Safari can omit click on tooltip text and images. Handle the tap
// there directly, while leaving swipes and presses on controls alone.
document.addEventListener("touchend", e => {
  const box = e.target.closest(TIP_BOXES);
  const touch = e.changedTouches[0];
  if (!box || !touch || !touchTipStart) return;
  const [x, y] = touchTipStart;
  touchTipStart = null;
  if (Math.hypot(touch.clientX - x, touch.clientY - y) > 10 || !dismissTipSurface(box, e.target)) return;
  e.preventDefault();
  e.stopPropagation();
}, { capture: true, passive: false });

document.addEventListener("click", e => {
  const box = e.target.closest(TIP_BOXES);
  if (!box) return;
  if ((pressWasTouch && !pressStartedInTip) || dismissTipSurface(box, e.target)) {
    e.preventDefault();
    e.stopPropagation();
  }
}, true);

// Close shared and inline tooltips on Escape or a click on their surface.
function dismissTips() {
  hideSharedTooltip();
  closeTouchTips();
  const active = document.activeElement;
  if (active && active.matches(TIP_FOCUS_TRIGGERS)) active.blur();
  document.body.classList.add("suppress-hover-tooltips");
}
document.addEventListener("keydown", e => {
  if (e.key === "Escape") dismissTips();
});

// ---- What opens on a tap -----------------------------------------------------------------------
// A tap opens a data-tip itself. The mouseover and focus a browser sends after a tap are not enough: a
// swipe closes the box but sends no mouse events and moves no focus, so the next tap on the same trigger
// still counts as hovered and focused, and neither event fires.
// A touch screen also has no hover, so what lives only in a title attribute or an SVG <title> opens in the
// shared box on a tap. A mouse keeps the browser's own title tooltip. Anything a tap already does
// something with is left alone. The listeners are bubble-phase on purpose: the feedback element
// picker (site/feedback.js) stops its presses in capture, so nothing here runs while it is active.
const TAP_CONTROLS = "a[href], button:not(:disabled), input, select, textarea, label, summary, " +
  "[role=button], [role=option], [data-sort], [data-pick], [data-card-pop]";
const TAP_TITLE_SKIP = `${TAP_CONTROLS}, [data-tip], [data-encounter-tip], ` +
  `.party-support-example, ${TOUCH_TIP_TRIGGERS}, ${TIP_FOCUS_TRIGGERS}, ${TIP_BOXES}`;
const TAP_SLOP = 10;
let lastTap = null, tappedTipOpenedAt = 0;

// A touch that only stops a flinging page sends a press and a release with no movement, like a tap. So a
// press on something that scrolled this recently (the page, or a list it sits in) opens nothing.
const SCROLL_SETTLE_MS = 100;
const scrolledAt = new WeakMap();   // what scrolled (the document or an element) -> when it last did
function stillScrolling(el) {
  for (; el; el = el.parentNode) if (performance.now() - scrolledAt.get(el) < SCROLL_SETTLE_MS) return true;
  return false;
}

// zoom-in: an Act map opens large on a tap, so its titles open on the large one.
const hasTapCursor = el => ["pointer", "zoom-in"].includes(getComputedStyle(el).cursor);

function showTappedDataTip(tip, { target, x, y }) {
  if (!target.isConnected || target.closest(`${TAP_CONTROLS}, ${TIP_BOXES}, ${RELEASE_TIPS}`) ||
      hasTapCursor(target)) return;
  tapDataTrigger = tip;
  // Placed where the first tap leaves it: a focusable trigger's focus centres the box under it, any
  // other keeps the mouseover's place beside the finger.
  if (tip.matches("[tabindex]")) showTableTooltip(tip);
  else showTableTooltip(tip, x, y);
  tappedTipOpenedAt = performance.now();
}

function titleTextOf(el) {
  const attr = el.getAttribute("title");
  if (attr?.trim()) return attr;
  const svg = [...el.children].find(c => c instanceof SVGTitleElement);
  return svg?.textContent.trim() ? svg.textContent : "";
}

function showTitleTip(target) {
  if (!target.isConnected || target.closest(TAP_TITLE_SKIP) || hasTapCursor(target)) return;
  let owner = target;
  while (owner && !titleTextOf(owner)) owner = owner.parentElement;
  if (!owner) return;
  const el = getFloatingTooltipEl();
  target.closest("dialog[open]")?.appendChild(el);   // a modal dialog covers everything outside it
  cancelTipHide();
  unwatchPopup(el);
  tipTrigger = tapTitleTrigger = owner;
  el.classList.remove("chart-tooltip-rich", "tip-passive");
  el.classList.add("tip-live");
  // textContent only: titles carry player names.
  el.replaceChildren(...titleTextOf(owner).split("\n").map(line => {
    const row = document.createElement("div");
    row.className = "tap-title-line";
    row.textContent = line;
    return row;
  }));
  el.style.opacity = 1;
  window.SmsSpeed?.tipShown(owner);
  tappedTipOpenedAt = performance.now();
  const rect = owner.getBoundingClientRect();
  placePopup(el, rect, { sides: ["below", "above", "right", "left"], gap: 6, avoid: [rect], scrollable: true });
}

const movedTooFar = e => Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) >= TAP_SLOP;
document.addEventListener("pointerdown", e => {
  // A second finger (not primary) makes the gesture a pinch or a two-finger scroll: no tap.
  lastTap = e.isPrimary && e.pointerType !== "mouse" && !stillScrolling(e.target)
    ? { id: e.pointerId, x: e.clientX, y: e.clientY, target: e.target } : null;
}, { passive: true });
document.addEventListener("pointermove", e => {
  if (lastTap && e.pointerId === lastTap.id && movedTooFar(e)) lastTap = null;
}, { capture: true, passive: true });
document.addEventListener("pointercancel", () => { lastTap = null; }, { capture: true, passive: true });
document.addEventListener("pointerup", e => {
  if (!lastTap || e.pointerId !== lastTap.id || e.pointerType === "mouse") return;
  const tap = lastTap, far = movedTooFar(e);
  lastTap = null;
  if (far) return;
  const tip = tap.target.closest("[data-tip]");
  if (tip) showTappedDataTip(tip, tap);
  else showTitleTip(tap.target);
});
// A tapped box is fixed on screen, so a scroll outside it closes it (not the one the tap's own focus causes).
document.addEventListener("scroll", e => {
  scrolledAt.set(e.target, performance.now());
  if (tipTrigger && (tipTrigger === tapTitleTrigger || tipTrigger === tapDataTrigger)
      && !floatingTooltipEl.contains(e.target) && performance.now() - tappedTipOpenedAt > 400) hideSharedTooltip();
}, { capture: true, passive: true });

// "IRONCLAD" -> "Ironclad", for legends, labels, and tooltips
function fmtCharName(char) {
  return titleCaseId(char);
}

// "LIGHT_ATTACK" -> "Light Attack": an id's words, title-cased. The one copy, so a card, relic,
// potion, node or character with no label in the catalog reads the same everywhere. Strip any
// "CARD."-style prefix first.
// Every count shown to a player goes through this, so 10000 reads "10,000" everywhere.
// tools/check_styles.py fails on a `${n} runs`-style count that skips it.
const fmtInt = n => Number(n).toLocaleString();

function titleCaseId(id) {
  return String(id).replace(/_/g, " ").toLowerCase().replace(/\b\w/g, c => c.toUpperCase());
}

// The colour of a character no colour list knows (see charColor in data.js).
const CHAR_FALLBACK_COLOR = "#a0a0b8";

// The character's head from the game's top panel, to sit before its name
// wherever the name is shown. A card pool with no character (colorless) keeps
// its energy icon; "" when neither exists (an unknown character).
function charIconUrl(char) {
  return (DATA.charIcons || {})[String(char).toUpperCase()]?.icon
    || (DATA.energyIcons || {})[String(char).toLowerCase()];
}
function charIconHtml(char) {
  const url = charIconUrl(char);
  return url ? `<img class="char-icon" src="${url}" alt="">` : "";
}

// A character's name as the site shows it everywhere: the head, then the name in the character's
// color (see .char-label in dashboard.css, the one place its size and weight are set). Pass large
// for a character's own pane or heading, the only place it is bigger. icon=false leaves the head out
// where the character is already shown larger beside it (the Ascension tracker's portrait).
function charLabelHtml(char, large = false, icon = true) {
  const color = charColor(char);
  return `<span class="char-label${large ? " char-label-lg" : ""}" style="--char-color:${color};--char-text:${charTextColor(char)}">${icon ? charIconHtml(char) : ""}${fmtCharName(char)}</span>`;
}

