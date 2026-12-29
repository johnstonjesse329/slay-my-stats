// OP runs board on the Overview: the player's OP-rated runs, newest first, grouped by character.
// No ranking or scores. Reads the runs Overview already shows, so its filters apply.
// The all-players OP runs page (/op-runs, site/boot.js) draws the same tiles, pager and sorts
// through opBoardHtml, with its own search and character controls instead of the tabs; a run
// there carries `player` ({slug, name}), which adds the player's name to the tile.

// Every word this board adds lives here (drafts until the owner approves them).
const OP_BOARD_TEXT = {
  heading: "OP runs",
  all: "All",
  prev: "Prev",
  next: "Next",
  sortLabel: "Sort",
  sortNewest: "Newest",
  sortOldest: "Oldest",
  sortAscension: "Ascension",
  range: (from, to, total) => `${from}\u2013${to} of ${total}`,
  multiplayer: "Multiplayer",
  synergies: "Synergies",
  sortPeakDamage: "Peak damage",
  sortPeakBlock: "Peak Block",
  recordDamage: "Peak damage in a turn",
  recordBlock: "Peak Block in a turn",
  recordEnergy: "Highest energy in a single turn",
  deckSize: "Cards in deck",
};

const OP_BOARD_PAGE = 12, OP_BOARD_PAGE_PHONE = 6, OP_BOARD_SYNERGIES = 3, OP_BOARD_CARDS = 6, OP_BOARD_RELICS = 4;
const opBoardState = { char: "all", sort: "newest", page: 0, runs: [] };
// The Overview board is two tiles wide, so it pages by one row of two (the same on a phone); /op-runs passes its own, larger page.
const OP_BOARD_PAGE_OVERVIEW = 2, OP_BOARD_PAGE_OVERVIEW_PHONE = 2;
const opBoardPageSize = () => window.matchMedia("(max-width: 700px)").matches ? OP_BOARD_PAGE_OVERVIEW_PHONE : OP_BOARD_PAGE_OVERVIEW;
const OP_BOARD_SORTS = {
  newest: (a, b) => b.ts - a.ts,
  oldest: (a, b) => a.ts - b.ts,
  ascension: (a, b) => runAsc(b) - runAsc(a) || b.ts - a.ts,
  peakDamage: (a, b) => opBoardPeak(b, "damageInTurn") - opBoardPeak(a, "damageInTurn") || b.ts - a.ts,
  peakBlock: (a, b) => opBoardPeak(b, "blockInTurn") - opBoardPeak(a, "blockInTurn") || b.ts - a.ts,
};
// A run's turn records: its own, or (local preview) the ones exported from this machine's files.
const opBoardRecords = run => run.records || DATA.runRecords?.runs?.[run.ts]?.records || null;
// A record's number, or -1 so runs without it sort last.
const opBoardPeak = (run, key) => opBoardRecords(run)?.[key]?.n ?? -1;

// The final deck's size, then peak damage, peak Block and highest energy in a turn, as icon +
// number; each record's tip says what it is and where (encounter, turn) as recordsPlace does.
// Icons: the game's top-bar deck, attack intent and Block shield (DATA.statIcons, from
// tools/bake_stat_icons.py) and the character's own energy icon; keepIcon only if those files
// are missing (the deck size then goes without an icon).
function opBoardRecordsHtml(run) {
  const r = opBoardRecords(run) || {};
  const statIcon = name => {
    const url = (DATA.statIcons || {})[name];
    return url ? `<span class="opb-energy" aria-hidden="true" style="background-image:url(${url})"></span>` : "";
  };
  const energyUrl = (DATA.energyIcons || {})[String(run.char).toLowerCase()] || (DATA.energyIcons || {}).colorless;
  const items = [
    ["damageInTurn", OP_BOARD_TEXT.recordDamage, statIcon("damage") || keepIcon("damage", "var(--loss)")],
    ["blockInTurn", OP_BOARD_TEXT.recordBlock, statIcon("block") || keepIcon("blocked", "var(--op)")],
    ["energyInTurn", OP_BOARD_TEXT.recordEnergy, energyUrl ? `<span class="opb-energy" aria-hidden="true" style="background-image:url(${energyUrl})"></span>` : keepIcon("energy", "var(--gold)")],
  ];
  const deck = run.finalDeck?.length
    ? `<span class="opb-rec" tabindex="0" data-tip="${OP_BOARD_TEXT.deckSize}">${statIcon("deck")}<b>${fmtInt(run.finalDeck.length)}</b></span>` : "";
  const html = deck + items.filter(([key]) => r[key]?.n != null).map(([key, label, icon]) => {
    const row = r[key];
    const name = row.enc ? encLabel({ enc: `ENCOUNTER.${row.enc}` }) : "";
    const place = row.turn != null ? `${name ? name + ", " : ""}turn ${row.turn}` : "";
    const tip = [label, place].filter(Boolean).join(String.fromCharCode(10));
    return `<span class="opb-rec" tabindex="0" data-tip="${opBoardAttr(tip)}">${icon}<b>${fmtInt(row.n)}</b></span>`;
  }).join("");
  return html ? `<div class="opb-records">${html}</div>` : "";
}

// Page numbers with gaps: 1 2 3 \u2026 9
function opBoardPages(page, pages) {
  const keep = new Set([0, pages - 1, page - 1, page, page + 1]);
  const out = [];
  for (let i = 0; i < pages; i++) {
    if (!keep.has(i)) { if (out[out.length - 1] !== null) out.push(null); continue; }
    out.push(i);
  }
  return out;
}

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
    ? renderCardFace(c.id, c.upgrade, "l", { thumb: "lg", props: c.props }) : "";
  const src = cardImgSrc(c.id);
  const inner = face || (src ? `<img loading="lazy" class="opb-card-art" src="${thumbSrc(src)}" alt="${opBoardAttr(cardInfo(c.id)?.title || fmtCardLabel(c.id))}">` : "");
  return inner ? `<span class="opb-card" ${cardPopAttrs(c.id, c.upgrade)} tabindex="0">${inner}</span>` : "";
}

function opBoardRelicHtml(r) {
  const src = relicImgSrc(r.id);
  if (!src) return "";
  const name = relicInfo(r.id)?.title || fmtRelicLabel(r.id);
  return `<span class="opb-relic" tabindex="0" ${relicTipAttrs(opBoardAttr(r.id))}><img loading="lazy" src="${thumbSrc(src)}" alt="${opBoardAttr(name)}"></span>`;
}

function opBoardTileHtml(run) {
  const keys = opBoardKeys(run);
  const player = run.player ? `<a class="opb-player" href="/u/${encodeURIComponent(run.player.slug)}" target="_blank" rel="noopener">${escapeHtml(run.player.name)}</a>` : "";
  const date = new Date(run.ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  return `<div class="opb-tile" role="link" tabindex="0" data-ts="${run.ts}"${run.player ? ` data-slug="${opBoardAttr(run.player.slug)}"` : ""} style="--char-color:${charColor(run.char)}">
    <div class="opb-top"><div class="opb-head">${player}
    <div class="opb-meta">${charLabelHtml(run.char)}<span class="opb-asc">${ascHtml(runAsc(run), "detail-run-dread", true)}</span>` +
    `<span class="opb-date">${date}</span>${run.mp ? `<span class="opb-mp">· ${OP_BOARD_TEXT.multiplayer}</span>` : ""}<span class="opb-pill">${runReadingHtml(run)}</span></div>
    ${keys.names.length ? `<div class="opb-syn"><span class="opb-syn-label">${OP_BOARD_TEXT.synergies}</span>${keys.names.map(n => `<span>${escapeHtml(n)}</span>`).join("")}</div>` : ""}
    ${opBoardRecordsHtml(run)}</div>
    ${keys.relics.length ? `<div class="opb-relics">${keys.relics.map(opBoardRelicHtml).join("")}</div>` : ""}</div>
    <div class="opb-cards">${keys.cards.map(opBoardCardHtml).join("")}</div>
  </div>`;
}

function renderOpBoard(runs) {
  const box = document.getElementById("op-board");
  if (!box) return;
  opBoardState.runs = runs.filter(run => run.mode !== "dread" && run.won === true && runReadingOf(run)?.op);
  paintOpBoard();
}

function paintOpBoard() {
  const box = document.getElementById("op-board");
  const html = opBoardHtml(opBoardState);
  box.hidden = !html;
  box.innerHTML = html;
}

// The board's markup for a state ({char, sort, page, runs}), "" with no runs. It sets state.char
// back to "all" when the character has no runs and keeps state.page in range. Options: `tabs`
// false leaves out the character tabs (the page has its own control), `heading` false the
// heading, `size` is the tiles per page.
// The sort menu; the OP runs page puts it in its own filter bar (cls), so the board leaves it out (sort: false).
function opBoardSortHtml(sort, cls = "opb-sort") {
  return `<select class="${cls}" aria-label="${OP_BOARD_TEXT.sortLabel}">${Object.entries({ newest: OP_BOARD_TEXT.sortNewest, oldest: OP_BOARD_TEXT.sortOldest, ascension: OP_BOARD_TEXT.sortAscension, peakDamage: OP_BOARD_TEXT.sortPeakDamage, peakBlock: OP_BOARD_TEXT.sortPeakBlock }).map(([k, l]) => `<option value="${k}"${k === sort ? " selected" : ""}>${l}</option>`).join("")}</select>`;
}

// The tiles a first screen shows (a few rows of the grid) load their images at once; the rest wait to be scrolled to.
const OP_BOARD_EAGER_TILES = 6;

function opBoardHtml(state, { tabs = true, heading = true, sort = true, size = opBoardPageSize() } = {}) {
  const byChar = new Map();
  state.runs.forEach(run => { if (!byChar.has(run.char)) byChar.set(run.char, []); byChar.get(run.char).push(run); });
  if (!byChar.size) return "";
  const chars = [...byChar.keys()].sort((a, b) => byChar.get(b).length - byChar.get(a).length);
  if (state.char !== "all" && !byChar.has(state.char)) state.char = "all";
  const shown = [...(state.char === "all" ? state.runs : byChar.get(state.char))]
    .sort(OP_BOARD_SORTS[state.sort]);
  const pages = Math.ceil(shown.length / size);
  state.page = Math.max(0, Math.min(state.page, pages - 1));
  const page = state.page;
  const tab = (key, label, n, style) => `<button type="button" role="tab" class="opb-tab" aria-selected="${key === state.char}" data-char="${escapeHtml(key)}"${style}>${label}<span class="opb-count">${fmtInt(n)}</span></button>`;
  const step = (text, to) => `<button type="button" class="opb-step" data-goto-page="${to}"${to < 0 || to >= pages ? " disabled" : ""}>${text}</button>`;
  const numbers = opBoardPages(page, pages).map(n => n === null ? `<span class="opb-gap">…</span>`
    : `<button type="button" class="opb-num" data-goto-page="${n}"${n === page ? ` aria-current="page"` : ""}>${n + 1}</button>`).join("");
  return `${heading ? `<h3>${OP_BOARD_TEXT.heading}</h3>` : ""}
    ${tabs || sort ? `<div class="opb-bar">${tabs ? `<div class="opb-tabs" role="tablist">${tab("all", OP_BOARD_TEXT.all, state.runs.length, "")}${chars.map(char => tab(char, `<span class="char-label" style="--char-color:${charColor(char)};--char-text:${charTextColor(char)}">${charIconHtml(char)}<span class="opb-name">${fmtCharName(char)}</span></span>`, byChar.get(char).length, ` style="--char-color:${charColor(char)}"`)).join("")}</div>` : ""}
    ${sort ? opBoardSortHtml(state.sort) : ""}</div>` : ""}
    <div class="opb-list"><div class="opb-grid">${shown.slice(page * size, (page + 1) * size).map((run, i) => i < OP_BOARD_EAGER_TILES ? opBoardTileHtml(run).replaceAll('loading="lazy"', 'loading="eager"') : opBoardTileHtml(run)).join("")}</div>
    ${pages > 1 ? `<div class="opb-pager list-pager">${step(OP_BOARD_TEXT.prev, page - 1)}<span class="opb-nums">${numbers}</span>${step(OP_BOARD_TEXT.next, page + 1)}<span class="opb-range">${OP_BOARD_TEXT.range(page * size + 1, Math.min(shown.length, (page + 1) * size), shown.length)}</span></div>` : ""}</div>`;
}

document.getElementById("op-board")?.addEventListener("click", e => {
  const tab = e.target.closest(".opb-tab");
  if (tab) { opBoardState.char = tab.dataset.char; opBoardState.page = 0; paintOpBoard(); return; }
  const go = e.target.closest("[data-goto-page]");
  if (go && e.currentTarget.contains(go) && !go.disabled) {
    opBoardState.page = +go.dataset.gotoPage; paintOpBoard();
    const box = document.getElementById("op-board");
    if (box.getBoundingClientRect().top < 0) box.scrollIntoView({ block: "start" });
    return;
  }
  const tile = e.target.closest(".opb-tile");
  if (tile) jumpToRun(+tile.dataset.ts);
});
document.getElementById("op-board")?.addEventListener("change", e => {
  if (e.target.closest(".opb-sort")) { opBoardState.sort = e.target.value; opBoardState.page = 0; paintOpBoard(); }
});
document.getElementById("op-board")?.addEventListener("keydown", e => {
  const tile = e.target.closest?.(".opb-tile");
  if (tile && e.target === tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); jumpToRun(+tile.dataset.ts); }
});
