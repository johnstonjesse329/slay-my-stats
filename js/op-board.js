// OP runs board on the Overview: the player's OP-rated runs, newest first, grouped by character.
// No ranking or scores. Reads the runs Overview already shows, so its filters apply.

// Every word this board adds lives here (drafts until the owner approves them).
const OP_BOARD_TEXT = {
  heading: "OP runs",
  showAll: "Show all",
  showLess: "Show less",
  multiplayer: "Multiplayer",
  won: "W",
  lost: "L",
};

const OP_BOARD_FIRST = 12, OP_BOARD_SYNERGIES = 3, OP_BOARD_CARDS = 6, OP_BOARD_RELICS = 4;
const opBoardState = { char: null, all: false, runs: [] };

// The synergies a run's deck has (strongest first, as the Overview table counts them) and the
// cards and relics that feed them: rarest cards first, no starters.
function opBoardKeys(run) {
  const families = Object.entries(SYNERGY_FAMILIES[run.char] || {});
  const links = deckLinks(run.finalDeck || [], run.finalRelics || []);
  const names = [], cards = new Map(), relics = new Map();
  for (const link of links) {
    const name = families.find(([, keys]) => keys.includes(link.key))?.[0] || synergyLabel(link.key);
    if (!names.includes(name)) {
      if (names.length >= OP_BOARD_SYNERGIES) continue;
      names.push(name);
    }
    for (const x of [...link.feeders, ...link.users]) {
      if (x.card) { if (cardInfo(x.id)?.rarity !== "Basic" && !cards.has(x.id)) cards.set(x.id, x.card); }
      else if (!relics.has(x.id)) relics.set(x.id, x);
    }
  }
  const rank = c => rarityRank(cardInfo(c.id)?.rarity);
  return {
    names,
    cards: [...cards.values()].sort((a, b) => rank(b) - rank(a)).slice(0, OP_BOARD_CARDS),
    relics: [...relics.values()].slice(0, OP_BOARD_RELICS),
  };
}

const opBoardAttr = s => String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

function opBoardCardHtml(c) {
  const face = typeof cardFaceAvailable === "function" && cardFaceAvailable()
    ? renderCardFace(c.id, c.upgrade, "100%", { thumb: true, props: c.props }) : "";
  const src = cardImgSrc(c.id);
  const inner = face || (src ? `<img loading="lazy" class="opb-card-art" src="${thumbSrc(src)}" alt="${opBoardAttr(cardInfo(c.id)?.title || fmtCardLabel(c.id))}">` : "");
  return inner ? `<span class="opb-card" ${cardPopAttrs(c.id, c.upgrade)} tabindex="0">${inner}</span>` : "";
}

function opBoardRelicHtml(r) {
  const src = relicImgSrc(r.id);
  if (!src) return "";
  const tip = buildRelicTooltip(r.id);
  const name = relicInfo(r.id)?.title || fmtRelicLabel(r.id);
  return `<span class="opb-relic" tabindex="0"${tip ? ` data-tip="${opBoardAttr(tip)}"` : ""}><img loading="lazy" src="${thumbSrc(src)}" alt="${opBoardAttr(name)}"></span>`;
}

function opBoardTileHtml(run) {
  const keys = opBoardKeys(run);
  const date = new Date(run.ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  const result = typeof run.won === "boolean"
    ? `<b class="opb-result" style="color:${run.won ? COLORS.win : COLORS.loss}">${run.won ? OP_BOARD_TEXT.won : OP_BOARD_TEXT.lost}</b>` : "";
  return `<div class="opb-tile" role="link" tabindex="0" data-ts="${run.ts}">
    <div class="opb-meta"><span class="opb-asc">${ascHtml(runAsc(run), "detail-run-dread", true)}</span>${result}` +
    `<span class="opb-date">${date}</span>${run.mp ? `<span class="opb-mp">${OP_BOARD_TEXT.multiplayer}</span>` : ""}<span class="opb-pill">${runReadingHtml(run)}</span></div>
    ${keys.names.length ? `<div class="opb-syn">${keys.names.map(n => `<span>${escapeHtml(n)}</span>`).join("")}</div>` : ""}
    <div class="opb-cards">${keys.cards.map(opBoardCardHtml).join("")}</div>
    ${keys.relics.length ? `<div class="opb-relics">${keys.relics.map(opBoardRelicHtml).join("")}</div>` : ""}
  </div>`;
}

function renderOpBoard(runs) {
  const box = document.getElementById("op-board");
  if (!box) return;
  opBoardState.runs = runs.filter(run => run.mode !== "dread" && runReadingOf(run)?.op)
    .sort((a, b) => b.ts - a.ts);
  paintOpBoard();
}

function paintOpBoard() {
  const box = document.getElementById("op-board");
  const byChar = new Map();
  opBoardState.runs.forEach(run => { if (!byChar.has(run.char)) byChar.set(run.char, []); byChar.get(run.char).push(run); });
  box.hidden = !byChar.size;
  if (!byChar.size) { box.innerHTML = ""; return; }
  const chars = [...byChar.keys()].sort((a, b) => byChar.get(b).length - byChar.get(a).length);
  if (!byChar.has(opBoardState.char)) { opBoardState.char = chars[0]; opBoardState.all = false; }
  const shown = byChar.get(opBoardState.char);
  const tiles = opBoardState.all ? shown : shown.slice(0, OP_BOARD_FIRST);
  box.innerHTML = `<h3>${OP_BOARD_TEXT.heading}</h3>
    <div class="opb-tabs" role="tablist">${chars.map(char => `<button type="button" role="tab" class="opb-tab" aria-selected="${char === opBoardState.char}" data-char="${escapeHtml(char)}" style="--char-color:${charColor(char)}">${charLabelHtml(char)}<span class="opb-count">${byChar.get(char).length}</span></button>`).join("")}</div>
    <div class="opb-grid">${tiles.map(opBoardTileHtml).join("")}</div>
    ${shown.length > OP_BOARD_FIRST ? `<button type="button" class="toggle-btn opb-more" aria-expanded="${opBoardState.all}">${opBoardState.all ? OP_BOARD_TEXT.showLess : OP_BOARD_TEXT.showAll}</button>` : ""}`;
}

document.getElementById("op-board")?.addEventListener("click", e => {
  const tab = e.target.closest(".opb-tab");
  if (tab) { opBoardState.char = tab.dataset.char; opBoardState.all = false; paintOpBoard(); return; }
  if (e.target.closest(".opb-more")) { opBoardState.all = !opBoardState.all; paintOpBoard(); return; }
  const tile = e.target.closest(".opb-tile");
  if (tile) jumpToRun(+tile.dataset.ts);
});
document.getElementById("op-board")?.addEventListener("keydown", e => {
  const tile = e.target.closest?.(".opb-tile");
  if (tile && e.target === tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); jumpToRun(+tile.dataset.ts); }
});
