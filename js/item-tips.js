// =========================================================================
// Card and relic tooltips -- what both the dashboard and the front page show
// =========================================================================
// The lookups and markup behind a card face or a relic's tooltip, moved here
// from card-face.js and run-detail.js so the front page's site-wide stats
// can show the same popouts. Its own file, so that page can
// load it without app.js (build_site.py serves it on its own); run.py's local
// file inlines it with the rest. Everything reads the global DATA, which
// boot.js builds from /catalog.json on both pages.

function cardFaceAvailable() {
  return !!(DATA.cardFinal && Object.keys(DATA.cardFinal).length);
}

// A card's image is keyed by id and upgrade state, plus any per-instance variant.
//
// Most cards have exactly one form, but Mad Science cannot be drawn at all without
// TinkerTimeType and TinkerTimeRider: the Tinker Time event is the only thing that
// ever assigns them, so the unrolled card is type None with a ?????? description.
// tools/ExportCards.cs emits one image per combination, named by the two saved
// integers, and a variant is used only when that image exists -- so a card that
// carries state without a variant bake still falls back to its single canonical
// face rather than rendering a broken image.
function cardVariantSuffix(props) {
  if (!props) return "";
  const { TinkerTimeType: t, TinkerTimeRider: r } = props;
  if (t == null || r == null) return "";
  return `.${t}.${r}`;
}

function cardFaceKey(id, upgrade, props) {
  const upgradeSuffix = upgrade > 0 ? "_UP" : "";
  const variant = cardVariantSuffix(props);
  if (variant) {
    const key = `${id}${variant}${upgradeSuffix}`;
    if (DATA.cardFinal && DATA.cardFinal[key]) return key;
  }
  return `${id}${upgradeSuffix}`;
}

// A card face renders in three different contexts (deck tile, node-tooltip
// card, hover preview), each with its own size (the deck tile and the hover
// preview share one). Picking each one's clamp()
// independently -- as the first pass at this did -- gives each context its
// own vw-breakpoint, so resizing the window shrinks them at different rates
// and points: exactly the "inconsistent sizing" this produces. Deriving every
// clamp from the same breakpoint keeps them shrinking in lockstep (down to
// wherever a given context hits its own min and clamps flat).
// card_final/ ships each card with a transparent margin around it, because the
// game draws the energy cost orb and the frame's own bevel outside the card's
// 300x422 rect (the orb is half outside it; see FaceWidth/FaceHeight in tools/ExportCards.cs).
// A width asked for here is the *card body*, so it is scaled up to the image's
// width -- otherwise every face would render ~10% smaller than before, and the
// margin would eat into the space callers laid out for the card.
//
// The numbers are local to the function on purpose: files earlier in the bundle
// call this while app.js is still executing, and reading a module-level `const`
// that early is a temporal-dead-zone ReferenceError.
function cardOuterWidth(px) {
  const BODY_W = 300;
  const MARGIN = 16;
  return Math.round(px * (BODY_W + 2 * MARGIN) / BODY_W);
}

function cardFaceWidth(minPx, maxPx) {
  const BREAKPOINT = 600;
  const vw = (cardOuterWidth(maxPx) / BREAKPOINT * 100).toFixed(3);
  return `clamp(${cardOuterWidth(minPx)}px, ${vw}vw, ${cardOuterWidth(maxPx)}px)`;
}

// ---- Download size: thumbnails and deferred tooltip art -----------------
//
// Icon-size art (22-26px) uses tools/bake_thumbs.py's small WebP copies
// instead of the full-size file, which can be 20x the bytes. Maps a full-size
// art URL onto its thumbnail; anything without one (no bake, or a folder
// that isn't thumbnailed) comes back unchanged. size "lg" asks for the larger
// copy under thumbs/lg/ (the Cards table's 112px faces); a folder without one
// keeps the full-size art rather than stretching the icon-size copy.
function thumbSrc(src, size) {
  const t = DATA.thumbRoots;
  // A per-build catalog (js/game-builds.js) lists its thumbnails by the art file they belong to.
  if (src && t && t.map) return (t.map[size === "lg" ? "lg" : "sm"] || {})[src] || src;
  if (!src || !t || !t.dirs) return src;
  const prefix = t.art + "/";
  if (!src.startsWith(prefix)) return src;
  const rel = src.slice(prefix.length);
  const top = rel.split("/")[0];
  if (size === "lg") {
    return (t.large || []).includes(top)
      ? `${t.thumbs}/lg/${rel.replace(/\.(png|webp)$/i, ".webp")}` : src;
  }
  if (!t.dirs.includes(top)) return src;
  return `${t.thumbs}/${rel.replace(/\.(png|webp)$/i, ".webp")}`;
}

// Hover tooltips are built into the page up front, hidden with
// visibility:hidden, and a hidden image still downloads. Tooltip art is
// written as data-src instead and only given its real src when its tooltip
// is first opened (hover, focus or tap below; showFloatingHtmlTooltip for
// the floating ones), so a page only downloads the art someone looks at.
function imgSrcAttr(src, deferred) {
  return deferred ? `data-src="${src}"` : `src="${src}"`;
}

function encounterArtHtml(id, deferred = false) {
  const src = DATA.encounterArt?.[id];
  return src ? `<img class="encounter-art" ${imgSrcAttr(src, deferred)} alt="">` : "";
}

function buildEncounterTooltip(id, label) {
  const art = encounterArtHtml(id, true);
  if (!art) return "";
  const title = document.createElement("strong");
  title.textContent = label;
  return `<div class="encounter-tip">${title.outerHTML}${art}</div>`;
}

function encounterTipAttrs(id, label, focusable = true) {
  return DATA.encounterArt?.[id]
    ? `data-encounter-tip="${escapeHtml(id)}" data-tip="${escapeHtml(label)}"${focusable ? ' tabindex="0"' : ""}`
    : "";
}

function loadDeferredImages(root) {
  for (const img of root.querySelectorAll("img[data-src]")) {
    img.src = img.dataset.src;
    img.removeAttribute("data-src");
  }
}

// A tooltip's .card-tooltip-wrap / .relic-tooltip-wrap / .node-tooltip sits right inside
// the element that opens it, so walk up a few levels from whatever the
// pointer or focus landed on and load the art of any tooltip found there.
function loadTooltipArtNear(target) {
  for (let el = target, depth = 0; el && el.children && depth < 6; el = el.parentElement, depth++) {
    for (const child of el.children) {
      if (child.classList.contains("card-tooltip-wrap") || child.classList.contains("relic-tooltip-wrap")) {
        loadDeferredImages(child);
      } else if (child.classList.contains("node-tooltip")) {
        // A map node's tooltip: its fight art only (its cards load with their own tooltips).
        for (const img of child.querySelectorAll(".encounter-art[data-src]")) {
          img.src = img.dataset.src;
          img.removeAttribute("data-src");
        }
      }
    }
  }
}
document.addEventListener("pointerover", e => loadTooltipArtNear(e.target), { passive: true });
document.addEventListener("focusin", e => loadTooltipArtNear(e.target));

// A card face whose art fails to load keeps its box (.cardface aspect-ratio) and is marked
// so the stylesheet paints it as a flat panel instead of an alt-text strip. "error" does not
// bubble, hence the capture listener.
document.addEventListener("error", e => {
  if (e.target && e.target.classList && e.target.classList.contains("cardface")) e.target.classList.add("is-missing");
}, true);

// size: one of the four card-face sizes, "s" "m" "l" "xl" (--card-s|m|l|xl in
// dashboard.css; AGENTS.md "Styling"). The width comes from the .cardface-<size>
// class, never inline. Only the reading views (the hover card pop-up, the phone
// lightbox, the older tooltip) pass a CSS width instead, listed in
// tools/check_styles.py READING_VIEWS, which fails on any other caller.
// opts.thumb: icon-size, use the thumbnail ("lg": the larger one). opts.deferred:
// tooltip art, see imgSrcAttr().
function renderCardFace(id, upgrade = 0, size = "l", opts = {}) {
  let src = DATA.cardFinal && DATA.cardFinal[cardFaceKey(id, upgrade, opts.props)];
  if (!src) return "";
  if (opts.thumb) src = thumbSrc(src, opts.thumb === "lg" ? "lg" : undefined);
  const sized = size === "s" || size === "m" || size === "l" || size === "xl";
  const name = (cardInfo(id) || {}).title || fmtCardLabel(id);
  const cls = sized ? `cardface cardface-${size}` : "cardface";
  const style = sized ? "" : ` style="width:${typeof size === "number" ? `${size}px` : size}"`;
  return `<img loading="lazy" class="${cls}"${style} ${imgSrcAttr(src, opts.deferred)} alt="${name}">`;
}

// =========================================================================
// Card pop -- the one enlarged-card hover, shared by every small card image
// =========================================================================
// A card drawn small (a table thumbnail, a favourites tile, a floor tooltip's
// card) pops its full card_final face open beside it: one popup on <body>, one
// size, one placement rule, so every such image behaves alike. Mark the trigger
// with cardPopAttrs(id, upgrade) in markup, or attachCardPop(el, id, opts) on a
// node; delegated listeners below do the rest, so rows redrawn on every render
// need no re-binding.
//   mouse     hovering the trigger (pointerover/out)
//   keyboard  focusing it (give it tabindex="0"); focus on a container opens
//             the first marked descendant, so a tile can pop from its art only
//   touch     tapping it; a tap anywhere else, Esc, or any scroll closes it
// The popup ignores the pointer (so a trigger inside another hover tooltip
// keeps that open), skips a trigger already about as large as the popup, and
// falls back to the card's hand-built tooltip when there is no baked face.
const CARD_POP_SEL = "[data-card-pop]";
let cardPopEl = null, cardPopTrigger = null;

function cardPopAttrs(id, upgrade = 0) {
  return `data-card-pop="${id}"${upgrade > 0 ? ` data-card-pop-up="1"` : ""}`;
}
function attachCardPop(el, id, opts = {}) {
  el.dataset.cardPop = id;
  if (opts.upgrade > 0) el.dataset.cardPopUp = "1";
  return el;
}

// The no-bake fallback opens the older floating tooltip instead of the pop; it closes the same ways.
let cardPopFallbackOpen = false;
function cardPopHide() {
  cardPopTrigger = null;
  if (cardPopFallbackOpen) { cardPopFallbackOpen = false; hideFloatingHtmlTooltip(); }
  if (cardPopEl) cardPopEl.classList.remove("open");
}

function cardPopShow(trigger) {
  if (cardPopTrigger === trigger) return;
  // Not laid out (inside a shut panel or a hidden tab): nothing to pop beside.
  if (!trigger.getClientRects().length) return;
  const id = trigger.dataset.cardPop;
  const upgrade = trigger.dataset.cardPopUp ? 1 : 0;
  const face = cardFaceAvailable() ? renderCardFace(id, upgrade, cardFaceWidth(210, 300)) : "";
  if (!face) {
    // No bake: the older tooltip, where this page has it.
    cardPopHide();
    if (typeof buildCardTooltip === "function" && typeof showFloatingHtmlTooltip === "function") {
      showFloatingHtmlTooltip(trigger, buildCardTooltip(id, upgrade));
      cardPopTrigger = trigger;
      cardPopFallbackOpen = true;
    }
    return;
  }
  if (!cardPopEl) {
    cardPopEl = document.createElement("div");
    cardPopEl.className = "card-pop";
    cardPopEl.setAttribute("aria-hidden", "true");
    document.body.appendChild(cardPopEl);
  }
  // A table row's counted versions and runs (data-card-since) read under the face.
  const since = trigger.dataset.cardSince;
  cardPopEl.innerHTML = face;
  if (since) {
    const note = document.createElement("div");
    note.className = "card-pop-since";
    note.textContent = since;
    cardPopEl.appendChild(note);
  }
  cardPopEl.style.visibility = "hidden";
  cardPopEl.classList.add("open");
  const anchor = trigger.querySelector("img") || trigger;
  const place = () => {
    // Beside the card, past the whole trigger (a table row's name sits right of its small card, under the
    // pointer); no room beside it (a phone): below or above it.
    placePopup(cardPopEl, anchor, { sides: ["clear-right", "clear-left", "right", "left", "below", "above"], gap: 8, avoid: [trigger] });
    cardPopEl.style.visibility = "";
  };
  place();
  // Nothing to gain when the card is already about this size.
  if (anchor.getBoundingClientRect().width >= cardPopEl.offsetWidth * 0.9) { cardPopHide(); return; }
  cardPopTrigger = trigger;
  const img = cardPopEl.querySelector("img");
  if (img && !img.complete) img.addEventListener("load", () => { if (cardPopTrigger === trigger) place(); }, { once: true });
  // The small card it sits beside may still be loading (lazy): placed on its size so far, it would sit on top of it.
  if (anchor.tagName === "IMG" && !anchor.complete) anchor.addEventListener("load", () => { if (cardPopTrigger === trigger) place(); }, { once: true });
}

document.addEventListener("pointerover", e => {
  if (e.pointerType !== "mouse") return;
  const t = e.target.closest?.(CARD_POP_SEL);
  if (t) cardPopShow(t);
});
document.addEventListener("pointerout", e => {
  if (e.pointerType !== "mouse") return;
  const t = e.target.closest?.(CARD_POP_SEL);
  if (t && !t.contains(e.relatedTarget)) cardPopHide();
});
// A focused container pops its own first marked card -- never one inside a
// hover panel it carries (a floor's "Also offered" faces, a node tooltip's
// cards): those are other cards, and while the panel is shut they have no box,
// so the pop would open on a card the run never took, at a stray spot.
function ownCardPopTrigger(container) {
  if (!container?.querySelectorAll || container === document.body) return null;
  // Focused by script only (a run page section its Jump to button landed on): not a tile someone tabbed to.
  if (container.getAttribute("tabindex") === "-1") return null;
  // A help floor's row: only its own pill pops, never the first card of a row that was clicked or focused.
  if (container.matches("summary, details")) return null;
  return [...container.querySelectorAll(CARD_POP_SEL)].find(el => {
    const panel = el.closest(".node-tooltip, .card-tooltip-wrap");
    return !panel || panel.contains(container);
  }) || null;
}
document.addEventListener("focusin", e => {
  // Keyboard focus only: a mouse click that focuses a pill or a tile must not hold the card open.
  if (!keyboardFocus(e.target)) return;
  const t = e.target.closest?.(CARD_POP_SEL) || ownCardPopTrigger(e.target);
  if (t) { cardPopShow(t); cardPopOpenedByFocusAt = performance.now(); }
});
document.addEventListener("focusout", e => {
  if (cardPopTrigger && !cardPopTrigger.contains(e.relatedTarget)) cardPopHide();
});
document.addEventListener("pointerdown", e => {
  const t = e.target.closest?.(CARD_POP_SEL);
  if (e.pointerType === "mouse") { if (!t) cardPopHide(); return; }
  // A tap: the pill, or the first card of the tabbable tile that was tapped (a favourites row).
  const own = t || ownCardPopTrigger(e.target.closest?.("[tabindex]:not([tabindex='-1'])"));
  if (own) { cardPopShow(own); cardPopOpenedByFocusAt = performance.now(); } else cardPopHide();
}, { capture: true, passive: true });
document.addEventListener("keydown", e => { if (e.key === "Escape") cardPopHide(); });
// Any scroll closes it, except the one the focus or tap that opened it caused (Tab onto a pill below the fold
// scrolls the page to it): that one only puts it back beside its trigger.
let cardPopOpenedByFocusAt = 0;
document.addEventListener("scroll", () => {
  const t = cardPopTrigger;
  if (t && t.isConnected && performance.now() - cardPopOpenedByFocusAt < 400) { cardPopHide(); cardPopShow(t); return; }
  cardPopHide();
}, { capture: true, passive: true });

// =========================================================================
// Tooltips that open by CSS inside their trigger (.card-tooltip-wrap, .relic-tooltip-wrap)
// =========================================================================
// A deck tile, a relic tile or an ancient boon shows its tooltip on :hover / :focus-within, so the
// DOM and the hover behaviour stay as they are. The CSS puts the box above the trigger; when the trigger
// is entered or focused, this fits it with placePopup instead: below when the sticky bars or the window top
// are in the way, shifted sideways at the window's edges, always inside the window.
const HOVER_TIP_TRIGGERS = ".card-tile, .relic-tile, .run-boon-wrap, .fav-item";
let hoverTipLast = null;
function fitHoverTip(trigger) {
  const tip = [...trigger.children].find(c => c.matches(".card-tooltip-wrap, .relic-tooltip-wrap"));
  // Not laid out (display:none: the box is shut, or this relic tile never shows one).
  if (!tip || !tip.getClientRects().length) return false;
  // Fixed to the window while it is open, so no ancestor's overflow (the run banner clips) can cut it off;
  // it stays inside its trigger in the DOM, so the CSS :hover / :focus-within that shows it still holds.
  tip.style.position = "fixed";
  tip.style.right = tip.style.bottom = "auto";
  tip.style.transform = "none";
  const res = placePopup(tip, trigger, {
    sides: ["above", "below", "right", "left"], gap: tip.matches(".relic-tooltip-wrap") ? 6 : 8, avoid: [trigger],
  });
  // An ancestor that is the containing block for fixed boxes (.pivot-wrap's paint containment) measures
  // left/top from itself, not the window: take that offset back out.
  const r = tip.getBoundingClientRect(), dx = res.left - r.left, dy = res.top - r.top;
  if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
    tip.style.left = `${parseFloat(tip.style.left) + dx}px`;
    tip.style.top = `${parseFloat(tip.style.top) + dy}px`;
  }
  hoverTipLast = trigger;
  return true;
}
// The box is only shown once the hover or focus has applied, which can land a few frames after the event:
// fit now, and again on each frame until it is laid out (a trigger with no box gives up after a handful).
function fitHoverTipSoon(trigger, frames = 8) {
  if (fitHoverTip(trigger) || frames <= 0) return;
  requestAnimationFrame(() => fitHoverTipSoon(trigger, frames - 1));
}
document.addEventListener("pointerover", e => {
  if (e.pointerType !== "mouse") return;
  const t = e.target.closest?.(HOVER_TIP_TRIGGERS);
  if (t && !t.contains(e.relatedTarget)) fitHoverTipSoon(t);
});
document.addEventListener("pointerdown", e => {
  if (e.pointerType === "mouse") return;
  const t = e.target.closest?.(HOVER_TIP_TRIGGERS);
  if (t) fitHoverTipSoon(t);
}, { passive: true });
document.addEventListener("focusin", e => {
  const t = e.target.closest?.(HOVER_TIP_TRIGGERS);
  if (t) fitHoverTipSoon(t);
});
// The box is fixed to the window, so a page that scrolled under the pointer or the focus fits it to its trigger again.
let hoverTipScrollFrame = 0;
document.addEventListener("scroll", () => {
  if (hoverTipScrollFrame) return;
  hoverTipScrollFrame = requestAnimationFrame(() => {
    hoverTipScrollFrame = 0;
    if (hoverTipLast?.isConnected && hoverTipLast.matches(":hover, :focus-within, .tip-open")) fitHoverTip(hoverTipLast);
  });
}, { capture: true, passive: true });

function fmtCardLabel(id) {
  if (!id) return id;
  if (DATA.cardLabels && DATA.cardLabels[id]) return DATA.cardLabels[id];
  return titleCaseId(id.replace(/^CARD\./, ""));
}

function fmtRelicLabel(id) {
  if (!id) return id;
  if (DATA.relicLabels && DATA.relicLabels[id]) return DATA.relicLabels[id];
  return titleCaseId(id.replace(/^RELIC\./, ""));
}

function cardInfo(id) {
  return (DATA.cardData && DATA.cardData[id]) || null;
}

function relicInfo(id) {
  return (DATA.relicData && DATA.relicData[id]) || null;
}

// A known item with no art (DEPRECATED_RELIC, DEPRECATED_POTION, MOCK_*
// test potions — the game ships none for them) gets the "?" event icon, so
// it still renders as an icon with its tooltip instead of a bare text label.
// Unknown ids stay null: with no tooltip to name them, the text label is better.
function artOrPlaceholder(info) {
  if (!info) return null;
  return info.imagePath || (DATA.nodeIcons && DATA.nodeIcons.event) || null;
}

function relicImgSrc(id) {
  return artOrPlaceholder(relicInfo(id));
}

// Name, rarity label and description of a relic, as HTML — shared by the hover
// tooltip and the deck's relic tiles (card-face.js).
function relicTextParts(id) {
  const info = relicInfo(id);
  if (!info) return null;
  const rarColor = { Common: "#ccc", Uncommon: "#aad4ff", Rare: "#ffd700", Boss: "#e88", Starter: "#bcbcd0" }[info.rarity] || "#bcbcd0";
  return {
    name: info.title || fmtRelicLabel(id),
    rarHtml: info.rarity ? `<div class="rt-rarity" style="color:${rarColor}">${info.rarity}</div>` : "",
    desc: substituteDescVars(info.desc || "", info.vars).replace(/\n/g, "<br>"),
  };
}

// `descOverride` swaps in a description built by the caller (the Ancient swap relics,
// whose own text only says what they replace).
function buildRelicTooltip(id, descOverride) {
  const parts = relicTextParts(id);
  if (!parts) return "";
  const { name, rarHtml } = parts;
  const desc = descOverride || parts.desc;
  const src  = relicImgSrc(id);
  const artHtml = src ? `<img loading="lazy" class="rt-art" ${imgSrcAttr(src, true)} alt="${name}">` : "";
  const descHtml = desc ? `<div class="rt-desc">${desc}</div>` : "";
  return `<div class="relic-tooltip">
    ${artHtml}
    <div class="rt-header">${name}${rarHtml}</div>
    ${descHtml}
  </div>`;
}

// Relic tip -- the one hover tooltip for a relic icon that has no popup of its
// own in the markup. Mark the trigger with relicTipAttrs(id) (and tabindex="0");
// the delegated listeners below open buildRelicTooltip(id) in the shared
// floating box, which loads the tooltip's deferred art. Don't put the tooltip's
// HTML in data-tip: that bubble is for text and leaves the art unloaded.
function relicTipAttrs(id) {
  return `data-relic-tip="${id}"`;
}
function relicTipOpen(e) {
  const t = e.target.closest?.("[data-relic-tip]");
  if (t) showFloatingHtmlTooltip(t, buildRelicTooltip(t.dataset.relicTip));
}
function relicTipClose(e) {
  const t = e.target.closest?.("[data-relic-tip]");
  if (t && !t.contains(e.relatedTarget)) hideFloatingHtmlTooltip();
}
document.addEventListener("pointerover", e => { if (e.pointerType === "mouse") relicTipOpen(e); });
document.addEventListener("pointerout", e => { if (e.pointerType === "mouse") relicTipClose(e); });
document.addEventListener("focusin", e => { if (keyboardFocus(e.target)) relicTipOpen(e); });
document.addEventListener("pointerdown", e => { if (e.pointerType !== "mouse") relicTipOpen(e); }, { passive: true });
document.addEventListener("focusout", relicTipClose);

// Resolves {{Placeholder}} tokens in a card or relic description.
//
// Shared by cards, relics and potions: each ships a `vars` map read from the
// game's DynamicVars. `vars` is still optional here — glyph tokens default to
// one glyph, and a bare token with no value falls back to "?".
//
// `html: false` emits bare glyphs with no markup, for callers embedding
// the result in an attribute (e.g. data-tip) rather than element content.
// `pool`: the card's color/character (info.pool), so the inline energy glyph
// matches that card's own cost-badge color. Relics/potions aren't tied to a
// pool, so they default to colorless -- the same default DATA.energyIcons
// (run.py's build_energy_icons()) uses for any pool without its own sprite.
function substituteDescVars(desc, vars, { html = true, pool = "colorless" } = {}) {
  if (!desc) return desc;
  const v = vars || {};
  const energyIcons = DATA.energyIcons || {};
  const energyIconUrl = energyIcons[pool?.toLowerCase()] || energyIcons.colorless;
  const b = (inner, style) => html
    ? `<b${style ? ` style="${style}"` : ""}>${inner}</b>`
    : inner;
  // Token grammar, as emitted by tools/desc_tokens.py:
  //   {{Var}}                      the value
  //   {{Var:energy}} {{Var:stars}} that many glyphs
  //   {{Var:plural:one|many}}      word form chosen by the value
  //   {{Var:show:yes|no}}          branch chosen by a flag (e.g. IfUpgraded)
  //
  // plural/show can't be resolved at extract time: a card's base and upgraded
  // forms share one desc string with different vars, so "{{Combats:plural:
  // combat|combats}}" is "combat" at 1 and "combats" at 5. A branch can hold
  // tokens of its own ("{{Combats:plural:combat|{{Combats}} combats}}"), so
  // tokens are matched by depth and the chosen branch is rendered in turn.
  const tokenEnd = (text, start) => {
    for (let i = start, depth = 0; i < text.length - 1;) {
      const pair = text.substr(i, 2);
      if (pair === "{{") { depth++; i += 2; }
      else if (pair === "}}") { depth--; i += 2; if (depth === 0) return i; }
      else i++;
    }
    return -1;
  };
  // "one|many", split at the first | outside a nested token.
  const branches = arg => {
    for (let i = 0, depth = 0; i < arg.length; i++) {
      const pair = arg.substr(i, 2);
      if (pair === "{{") depth++;
      else if (pair === "}}") depth--;
      else if (arg[i] === "|" && depth === 0) return [arg.slice(0, i), arg.slice(i + 1)];
    }
    return [arg];
  };
  // The comparison in a cond: token (">1", ">=2"), or "" for a bare truthiness
  // test. Mirrors _passes_test in tools/bake_finished_cards.py.
  const passesCond = (value, test) => {
    const m = /^(>=|<=|==|!=|>|<)(-?\d+(?:\.\d+)?)$/.exec(test);
    if (!m) return !!value;
    const lhs = Number(value), rhs = Number(m[2]);
    switch (m[1]) {
      case ">=": return lhs >= rhs;
      case "<=": return lhs <= rhs;
      case "==": return lhs === rhs;
      case "!=": return lhs !== rhs;
      case ">":  return lhs > rhs;
      default:   return lhs < rhs;
    }
  };
  const token = raw => {
    // Branch text may itself contain ':', so peel off only the first two
    // segments and keep the remainder of the payload intact.
    const c1 = raw.indexOf(":");
    if (c1 < 0) {
      const val = v[raw];
      return b(val !== undefined ? String(val) : "?");
    }
    const name  = raw.slice(0, c1);
    const after = raw.slice(c1 + 1);
    const c2    = after.indexOf(":");
    const kind  = c2 < 0 ? after : after.slice(0, c2);
    const arg   = c2 < 0 ? "" : after.slice(c2 + 1);

    // The actual in-game energy orb image, colored for this pool -- not a
    // lightning bolt. See .desc-energy-icon in dashboard.css.
    if (kind === "energy") return html
      ? (energyIconUrl ? `<span class="desc-energy-icon" aria-hidden="true" style="background-image:url(${energyIconUrl})"></span>` : "⚡").repeat(v[name] ?? 1)
      : "⚡".repeat(v[name] ?? 1);
    if (kind === "stars")  return b("✦".repeat(v[name] ?? 1), "color:#5b9bd5");
    // Word forms and conditional branches are prose, not values — no <b>.
    if (kind === "plural") {
      const [one, many] = branches(arg);
      return render(v[name] === 1 ? one : (many ?? one));
    }
    if (kind === "show") {
      const [yes, no] = branches(arg);
      return render(v[name] ? yes : (no ?? ""));
    }
    if (kind === "cond") {
      // {Var:cond:>1?one|many} / {Var:cond:one|many}. The variable's value picks
      // the branch, so it survives to here like plural/show. When the variable
      // isn't known at all the branch can't be determined -- show nothing rather
      // than guess, which would put invented text on the card. Mirrors the cond
      // case in tools/bake_finished_cards.py's expand_desc.
      const q = arg.indexOf("?");
      const test = q < 0 ? "" : arg.slice(0, q);
      const [yes, no] = branches(q < 0 ? arg : arg.slice(q + 1));
      if (v[name] === undefined) return "";
      return render(passesCond(v[name], test) ? yes : (no ?? ""));
    }
    if (kind === "percentMore" || kind === "percentLess") {
      // The game's Percent{More,Less}Formatter takes a MULTIPLIER and writes the
      // delta as a whole percent: percentMore is (value - 1) * 100, percentLess is
      // (1 - value) * 100. See src/Core/Localization/Formatters/. The '%' lives in
      // the template, outside this placeholder.
      const n = Number(v[name]);
      if (!Number.isFinite(n)) return "";
      const pct = Math.round((kind === "percentMore" ? n - 1 : 1 - n) * 100);
      return b(String(pct));
    }
    const val = v[name];
    return b(val !== undefined ? String(val) : "?");
  };
  const render = text => {
    let out = "";
    for (let pos = 0;;) {
      const start = text.indexOf("{{", pos);
      const end = start < 0 ? -1 : tokenEnd(text, start);
      if (end < 0) return out + text.slice(pos);
      out += text.slice(pos, start) + token(text.slice(start + 2, end - 2));
      pos = end;
    }
  };
  return render(desc);
}

