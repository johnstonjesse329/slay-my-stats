// =========================================================================
// Cards page
// =========================================================================

// ---- Shared with the Relics page (relics-page.js): the two tabs show the same kinds of thing the same way. ----

// Both pick tables open sorted by this.
const PICK_SORT = { key: "offered", dir: -1 };
// The figure columns both pick tables start with, in this order: [key, label].
const PICK_FIGURES = [["offered", "Offered"], ["pickRate", "Pick rate"], ["winPicked", "Win % picked"], ["winSkipped", "Win % skipped"]];
// The Cards columns where one block of figures shows (701-900px).
const CARDS_ONE_BLOCK_WIDTHS = { title: "32.4%", "owner": "12.2%", type: "7.4%", rarity: "10.2%",
  offered: "11%", pickRate: "9%", winPicked: "8.9%", winSkipped: "8.9%" };
// The same figure's column in the All players block: "offered" -> "gOffered".
const allKey = key => "g" + key[0].toUpperCase() + key.slice(1);
// Below this width a pick table shows one block of figures at a time, under the You / All players switch
// (dashboard.css has the same width).
const PICK_ONE_BLOCK_MQ = window.matchMedia("(max-width: 900px)");
// Phones hide the text columns after the name: a sort by one would be out of sight.
const pickSortHidden = key => PHONE_MQ.matches && ["owner", "type", "rarity"].includes(key);

// Under this many all-players offers (or, for Win % obtained, times obtained) a rate is mostly luck, so it
// can't top a sort in either direction. Rate column -> the count behind it.
const PICK_THIN = 50;
const PICK_RATE_COUNTS = { gPickRate: "gOffered", gWinPicked: "gOffered", gWinSkipped: "gOffered", gWinObtained: "gObtained" };
// Sorts a pick table's rows in place by the chosen column.
function sortPickRows(rows, key, dir) {
  const count = PICK_RATE_COUNTS[key];
  const thin = r => !!count && !(r[count] >= PICK_THIN);
  const text = ["title", "owner", "type", "rarity"].includes(key);
  return rows.sort((a, b) => {
    if (thin(a) !== thin(b)) return thin(a) ? 1 : -1;
    const av = a[key], bv = b[key];
    const cmp = text ? String(av ?? "").localeCompare(String(bv ?? "")) : (av ?? -Infinity) - (bv ?? -Infinity);
    return dir * (cmp || a.title.localeCompare(b.title));
  });
}

// `key` moved into one audience's block, when it is one of the table's figure columns (`figures`, their keys).
function sortKeyFor(key, showAll, figures) {
  const base = figures.find(k => k === key || allKey(k) === key);
  return base ? (showAll ? allKey(base) : base) : key;
}

const pickPct = (v, none = "—") => v == null ? `<span class="cards-none">${none}</span>` : `<span>${v.toFixed(1)}%</span>`;
// A pick table heading; the sort arrow (dir 0: not sorted) is kept on the line of the heading's last word.
function sortHeadHtml(label, dir) {
  if (!dir) return label;
  // On a phone a "Win % …" heading keeps its arrow on the first line, so the column is only as wide as its words.
  const head = isPhone() && label.startsWith("Win % ");
  const at = head ? 4 : label.lastIndexOf(" ") + 1, end = head ? 5 : label.length;
  return `${label.slice(0, at)}<span class="sort-mark">${label.slice(at, end)}<span class="sort-arrow">${dir < 0 ? "▾" : "▴"}</span></span>${label.slice(end)}`;
}
// A pick table's columns by key, which dashboard.css sizes on phones; `widths` pins them on wider screens.
function pickColgroup(table, keys, widths = []) {
  let colgroup = table.querySelector("colgroup");
  if (!colgroup) {
    colgroup = document.createElement("colgroup");
    table.insertBefore(colgroup, table.firstChild);
  }
  colgroup.innerHTML = keys.map((key, i) => `<col class="col-${key}"${widths[i] ? ` style="width:${widths[i]}"` : ""}>`).join("");
}
// "Win % skipped": offers none of which were skipped read "never".
const pickSkipPct = (v, offers, wait = "—") => pickPct(v, offers ? "never" : wait);

// Marks the pressed button of a segmented control (.roster-seg).
const markSeg = (buttons, isOn) => buttons.forEach(b => b.setAttribute("aria-pressed", String(isOn(b))));

// The You / All players switch above a pick table (#<id>, its buttons #<id>-you and #<id>-all), shown where one
// block of figures is on screen at a time. A sort by a figure moves to the same figure of the block now shown.
function setTableWho(id, table, showAll) {
  table.classList.toggle("show-all", showAll);
  ["you", "all"].forEach(w =>
    document.getElementById(`${id}-${w}`).setAttribute("aria-pressed", String((w === "all") === showAll)));
}
function bindTableWho(id, tableId, figures, getKey, setKey, redraw) {
  ["you", "all"].forEach(w => document.getElementById(`${id}-${w}`).addEventListener("click", () => {
    setTableWho(id, document.getElementById(tableId), w === "all");
    const key = sortKeyFor(getKey(), w === "all", figures);
    if (key === getKey()) return;
    setKey(key);
    redraw();
  }));
}
// Before a draw: the switch exists only when there is an All players block. Returns the sort key to draw with,
// which is always a column on screen.
function syncTableWho(id, table, hasAll, oneBlock, key, figures) {
  document.getElementById(id).hidden = !hasAll;
  if (!hasAll) setTableWho(id, table, false);
  if (hasAll && !oneBlock) return key;
  return sortKeyFor(key, hasAll && table.classList.contains("show-all"), figures);
}

// The same switch over the favorites, where only one of the two fits (dashboard.css).
const favWhoHtml = showAll => `<div class="roster-seg fav-who" role="group" aria-label="Favorites population">${["you", "all"].map(w =>
  `<button type="button" class="roster-seg-btn" aria-pressed="${(w === "all") === showAll}" data-fav-who="${w}">${w === "all" ? "All players" : "You"}</button>`).join("")}</div>`;
function bindFavWho(box, pick) {
  box.querySelectorAll("[data-fav-who]").forEach(btn => btn.addEventListener("click", () => {
    const showAll = btn.dataset.favWho === "all";
    pick(showAll);
    box.querySelector(".fav-card-table").classList.toggle("show-all", showAll);
    markSeg(box.querySelectorAll("[data-fav-who]"), control => control === btn);
  }));
}

// A row of filter chips, their ids "<prefix>-<value>", "all" first.
const markChips = (prefix, value) => document.querySelectorAll(`[id^="${prefix}-"]`).forEach(b =>
  b.classList.toggle("active", b.id === `${prefix}-${value}`));
function bindChips(prefix, values, pick) {
  values.forEach(v => document.getElementById(`${prefix}-${v}`).addEventListener("click", () => {
    markChips(prefix, v);
    pick(v);
  }));
}
// The shared bar's pill for a picked chip; removing it goes back to "all".
const chipPill = (prefix, value, set) => ({ label: document.getElementById(`${prefix}-${value}`).textContent,
  remove: () => { set("all"); markChips(prefix, "all"); } });

// ---- The Cards page itself ----

let cardsIncludeColorless   = true;
let cardsIncludeOtherChars = false;
let cardsActiveType   = "all";
let cardsActiveRarity = "all";
let cardsNameFilter   = "";
let cardsSinceChange  = true; // count each card only from the build of its last change
let cardsSortKey      = PICK_SORT.key;
let cardsSortDir      = PICK_SORT.dir; // -1 = descending
// The oldest handler.py SINCE_VERSION whose cardsSince tallies count runs the way runCountsSince does.
const CARDS_SINCE_MIN_VERSION = 2;
// Which offers the table counts, "rewards" or "shops". A view, not a filter: no pill, and clearing filters keeps it.
let cardsView = "rewards";
const CARDS_VIEW_TEXT = {
  rewards: "Card rewards from fights, events and Ancients. Shop cards are under Shops.",
  shops: "Shop cards you could afford. Gold also goes to relics, potions and removals, so buy rates run low.",
};

(function initCardsFilters() {
  // A choice the shared bar names on phones (cardsPagePills): redraw the page, then the bar.
  const redrawChoice = () => { renderCardsPage(); updateFilterSummary(); };

  // Colorless checkbox (always relevant, regardless of character selection)
  document.getElementById("cards-include-colorless").addEventListener("change", (e) => {
    cardsIncludeColorless = e.target.checked;
    redrawChoice();
  });

  // Card name filter
  document.getElementById("cards-name-filter").addEventListener("input", (e) => {
    cardsNameFilter = e.target.value.trim().toLowerCase();
    renderCardsTable();
  });

  // Only runs since a card's last change (DATA.cardLastChange): older runs played a different card.
  document.getElementById("cards-since-change").addEventListener("change", (e) => {
    cardsSinceChange = e.target.checked;
    redrawChoice();
  });

  // "Include other characters' cards" checkbox (only relevant when one character is selected)
  document.getElementById("cards-include-other-chars").addEventListener("change", (e) => {
    cardsIncludeOtherChars = e.target.checked;
    redrawChoice();
  });

  // Rewards / Shops.
  ["rewards","shops"].forEach(v => {
    document.getElementById(`cards-view-${v}`).addEventListener("click", () => {
      cardsView = v;
      ["rewards","shops"].forEach(x =>
        document.getElementById(`cards-view-${x}`).setAttribute("aria-pressed", String(x === v)));
      renderCardsTable();
    });
  });

  // You / All players: phones have room for four of the eight figure columns,
  // so this swaps which four the table shows (the CSS does the rest).
  bindTableWho("cards-who", "cards-table-main", PICK_FIGURES.map(([key]) => key),
    () => cardsSortKey, key => { cardsSortKey = key; }, renderCardsTable);

  bindChips("cards-type", ["all","attack","skill","power"], t => { cardsActiveType = t; redrawChoice(); });
  bindChips("cards-rarity", ["all","common","uncommon","rare"], r => { cardsActiveRarity = r; redrawChoice(); });
})();

function cardsPageFiltered() {
  return !!(cardsNameFilter || cardsActiveType !== "all" || cardsActiveRarity !== "all" || activeAct());
}

function clearCardsPageFilters() {
  cardsNameFilter = "";
  document.getElementById("cards-name-filter").value = "";
  clearCardsPageChoices();
}

// The same without the name search.
function clearCardsPageChoices() {
  cardsActiveType = cardsActiveRarity = "all";
  sharedActiveAct = 0;
  ["type", "rarity"].forEach(kind => markChips(`cards-${kind}`, "all"));
}

// The two ticks on by default and the one off by default, as [checkbox id, default, name when changed, setter].
const CARDS_TOGGLES = [
  ["cards-include-colorless", true, "No colorless", on => { cardsIncludeColorless = on; }, () => cardsIncludeColorless],
  ["cards-since-change", true, "All card versions", on => { cardsSinceChange = on; }, () => cardsSinceChange],
  ["cards-include-other-chars", false, "Other characters' cards", on => { cardsIncludeOtherChars = on; }, () => cardsIncludeOtherChars],
];

function setCardsToggle(id, on, set) {
  set(on);
  document.getElementById(id).checked = on;
}

function resetCardsPageToggles() {
  CARDS_TOGGLES.forEach(([id, def, , set]) => setCardsToggle(id, def, set));
}

// This page's rows as pills for the shared bar (activeFilterPills, js/page-nav.js).
function cardsPagePills() {
  const pills = [];
  if (activeAct()) pills.push({ label: `Act ${activeAct()}`, remove: () => { sharedActiveAct = 0; } });
  [["type", cardsActiveType, v => { cardsActiveType = v; }], ["rarity", cardsActiveRarity, v => { cardsActiveRarity = v; }]]
    .forEach(([kind, value, set]) => { if (value !== "all") pills.push(chipPill(`cards-${kind}`, value, set)); });
  CARDS_TOGGLES.forEach(([id, def, label, set, get]) => {
    // "Other characters' cards" does nothing, and is not offered, with every character showing.
    if (get() === def || (id === "cards-include-other-chars" && sharedActiveChar === "ALL")) return;
    pills.push({ label, remove: () => setCardsToggle(id, def, set) });
  });
  return pills;
}

const RARITY_COLOR = { Common: "#ccc", Uncommon: "#aad4ff", Rare: "#ffd700" };
const TYPE_COLOR   = { Attack: "#e05c5c", Skill: "#5b9bd5", Power: "#c49fe8" };

// A build name as comparable numbers: "v0.113.1" -> [0, 113, 1]; [] when it has none (UNKNOWN).
const buildNums = b => (String(b || "").match(/\d+/g) || []).map(Number);
function buildBefore(a, b) {
  const x = buildNums(a), y = buildNums(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) < (y[i] || 0);
  }
  return false;
}

// Whether a run of `build` counts toward a card last changed in `since` (none: every run does): it has a
// version, is not older than the change and its build has game data of its own (a build with no snapshot
// can't be placed against the card's history yet). The same rule as handler.py counts_since(),
// which counts the all-players totals; a test (tools/test_game_builds.py) pins them together.
function runCountsSince(build, since) {
  if (!since) return true;
  return buildNums(build).length > 0 && !buildBefore(build, since) && buildHasGameData(build);
}

// "v0.113.0 – v0.114.0 · 42 runs": the builds a card's counted runs span and how many runs there are.
function cardSinceText(b) {
  const range = b.first === b.last ? b.first : `${b.first} – ${b.last}`;
  return `${range} · ${fmtInt(b.runs)} run${b.runs === 1 ? "" : "s"}`;
}

// With an act picked (the Act filter), only offers made in that act (offerAct,
// render-helpers.js); cards never offered in it get no row.
function aggregateCards() {
  const act = activeAct();
  const byCard = {};
  const shops = cardsView === "shops";
  filterRuns().forEach(run => {
    Object.entries(countedCardRows(run.cardsOffered)).forEach(([id, rows]) => {
      const locs = rows.filter(loc => isShopRow(loc, run) === shops);
      if (!locs.length) return;
      if (act && !locs.some(loc => offerAct(run, loc.floor) === act)) return;
      // Runs of a build before the card's last change played another card, so they are left out.
      const since = DATA.cardLastChange?.[id];
      if (cardsSinceChange && !runCountsSince(run.build, since)) return;
      if (!byCard[id]) byCard[id] = { offered: 0, picked: 0, wonWhenPicked: 0, wonWhenSkipped: 0, skippedRuns: 0,
        runs: 0, first: run.build, last: run.build };
      const b = byCard[id];
      b.runs++;
      if (buildBefore(run.build, b.first)) b.first = run.build;
      if (buildBefore(b.last, run.build)) b.last = run.build;
      // Each entry in locs is one time the card was a choice in this run (a reward screen or a shop shelf).
      // A card can appear multiple times in a run (e.g. offered twice). Count each appearance.
      locs.forEach(loc => {
        if (act && offerAct(run, loc.floor) !== act) return;
        b.offered++;
        if (loc.picked) {
          b.picked++;
          if (run.won) b.wonWhenPicked++;
        } else {
          b.skippedRuns++;  // incremented per skip appearance, not per run — use carefully
          if (run.won) b.wonWhenSkipped++;
        }
      });
    });
  });
  return byCard;
}

// Everybody's tally of each card under the same filters as the player's own:
// { id: [offers, picks, pickWins, skipWins] } of the chosen view, or null while the
// site totals load, when the filters have none (Daily, Blitz, Custom), or when they
// were counted before offers or the shop split were kept. With an act picked, the
// offers made in that act.
function globalCardTallies() {
  if (!siteStatsForFavs || siteStatsForFavs.pickSlots !== 7) return null;
  if (actPending()) return {};   // the columns stay, their cells read "…"
  const all = favTalliesAll(activeAct());
  if (!all) return null;
  const doc = activeAct() ? actStatsFor(activeAct()) : siteStatsForFavs;
  if (!(doc && doc.shopVersion >= 1)) return null;   // without it, shop offers can't be told from rewards
  // Since each card's last change: its "cardsSince" tally (handler.py), absent when no run of that range
  // exists; a total counted before those tallies, or by an older rule, hides the columns rather than mislead.
  if (cardsSinceChange && !(siteStatsForFavs.sinceVersion >= CARDS_SINCE_MIN_VERSION)) return null;
  const last = DATA.cardLastChange || {};
  const byId = {};
  const chars = sharedActiveChar === "ALL" ? Object.keys(all.picks) : [sharedActiveChar];
  chars.forEach(char => {
    const add = (id, q) => {
      // The slots are handler.py's: the shop's share is 8 (offers), 2 and 3 (buys and their wins)
      // and 9 (wins not bought); rewards are what is left of the total, granted ones left out.
      const [picks = 0, wins = 0, buys = 0, buyWins = 0, offers = 0, skipWins = 0,
        granted = 0, grantedWins = 0, shopOffers = 0, shopSkipWins = 0] = q;
      const side = cardsView === "shops" ? [shopOffers, buys, buyWins, shopSkipWins]
        : [offers - shopOffers, picks - granted - buys, wins - grantedWins - buyWins, skipWins - shopSkipWins];
      const b = byId[id] || (byId[id] = [0, 0, 0, 0]);
      side.forEach((n, i) => { b[i] += n; });
    };
    Object.entries(all.picks[char]?.cards || {}).forEach(([id, q]) => { if (!cardsSinceChange || !last[id]) add(id, q); });
    if (cardsSinceChange) Object.entries(all.picks[char]?.cardsSince || {}).forEach(([id, q]) => add(id, q));
  });
  return byId;
}

function sortCardRows(rows) {
  return sortPickRows(rows, cardsSortKey, cardsSortDir);
}

function renderCardsPage() {
  renderCardFavorites();
  renderCardsTable();
}

// The table alone: the view, the sort and the name filter change nothing in the favorites.
function renderCardsTable() {
  const explainer = document.getElementById("cards-explainer");   // aria-live: written only on a change
  if (explainer.textContent !== CARDS_VIEW_TEXT[cardsView]) explainer.textContent = CARDS_VIEW_TEXT[cardsView];
  renderActFilter("cards-act-group", renderCardsPage);
  const raw  = aggregateCards();
  const global = globalCardTallies();
  const wait = global && actPending() ? "…" : "—";
  if (pickSortHidden(cardsSortKey)) ({ key: cardsSortKey, dir: cardsSortDir } = PICK_SORT);
  cardsSortKey = syncTableWho("cards-who", document.getElementById("cards-table-main"), !!global, PICK_ONE_BLOCK_MQ.matches,
    cardsSortKey, PICK_FIGURES.map(([key]) => key));
  const cardData = DATA.cardData || {};
  const cardChar = DATA.cardChar || {};

  // The "include other characters' cards" checkbox only makes sense when one
  // character is selected (it reveals the rare case of a card from a
  // different character's pool showing up in that character's offers).
  const otherCharGroup = document.getElementById("cards-other-char-group");
  otherCharGroup.style.display = sharedActiveChar === "ALL" ? "none" : "";

  // Build rows, filtering by type/rarity
  const rows = Object.entries(raw).map(([id, b]) => {
    const meta = cardData[id] || {};
    const pool = cardChar[id] || "other";
    const g = global && global[id];
    const [gOffered, gPicked, gPickWins, gSkipWins] = g || [];
    return {
      gOffered:    g ? gOffered : null,
      gPickRate:   g ? winPctNum(gPicked, gOffered) : null,
      gWinPicked:  g ? winPctNum(gPickWins, gPicked) : null,
      gWinSkipped: g ? winPctNum(gSkipWins, gOffered - gPicked) : null,
      id,
      title:    DATA.cardLabels[id] || id,
      type:     meta.type    || "—",
      rarity:   meta.rarity  || "—",
      pool,
      owner:    pool === "colorless" ? "Colorless" : fmtCharName(pool),
      since:    cardSinceText(b),
      offered:  b.offered,
      picked:   b.picked,
      pickRate: winPctNum(b.picked, b.offered) ?? 0,
      skipped:  b.skippedRuns,
      winPicked:  winPctNum(b.wonWhenPicked, b.picked),
      winSkipped: winPctNum(b.wonWhenSkipped, b.skippedRuns),
    };
  }).filter(r => {
    // The game hides a couple of cards from its own library because they have no
    // canonical form before something else rolls them: Mad Science is type None
    // with a ?????? description until the Tinker Time event assigns its type and
    // rider, and DeprecatedCard is an internal placeholder. Both can still show up
    // in a deck, so their metadata stays -- only this reference table skips them.
    if (cardData[r.id]?.showInCardLibrary === false) return false;
    if (r.pool === "colorless" && !cardsIncludeColorless) return false;
    if (sharedActiveChar !== "ALL" && !cardsIncludeOtherChars) {
      if (r.pool !== sharedActiveChar && r.pool !== "colorless") return false;
    }
    if (cardsActiveType   !== "all" && r.type.toLowerCase()   !== cardsActiveType)   return false;
    if (cardsActiveRarity !== "all" && r.rarity.toLowerCase() !== cardsActiveRarity) return false;
    if (cardsNameFilter && !r.title.toLowerCase().includes(cardsNameFilter)) return false;
    return true;
  });

  sortCardRows(rows);

  // Visible caption rather than a heading tooltip, which phones never show.
  const scopeLabel = sharedActiveChar === "ALL"
    ? "all characters"
    : fmtCharName(sharedActiveChar);
  const cardsCaption = document.getElementById("cards-caption");
  if (cardsCaption) cardsCaption.textContent =
    `${fmtInt(rows.length)} card${rows.length !== 1 ? "s" : ""} offered under the current filters (${scopeLabel}).`;
  setEmptyClearSlot("cards-empty-action", "cards", !rows.length);

  // Header
  // Widths are shares of the table; the figure columns are even, the name column leads.
  const shopLabels = { pickRate: "Buy rate", winPicked: "Win % bought", winSkipped: "Win % unbought" };
  const figures = PICK_FIGURES.map(([key, label]) => [key, (cardsView === "shops" && shopLabels[key]) || label]);
  const cols = [
    { key: "title",      label: "Card",            align: "left",  width: "20%" },
    { key: "owner",      label: "Pool",            align: "left",  width: "9%"  },
    { key: "type",       label: "Type",            align: "left",  width: "7%"  },
    { key: "rarity",     label: "Rarity",          align: "left",  width: "8%"  },
    ...figures.map(([key, label]) => ({ key, label, align: "right", width: "7%" })),
    // Everybody's, when the site totals have them: the same four figures, under
    // their own heading, to compare against.
    ...(global ? figures.map(([key, label], i) => (
      { key: allKey(key), label, align: "right", width: "7%", all: true, groupStart: !i })) : []),
  ];

  // A fixed-layout table takes its column widths from the first row, which is
  // now the colspan group heading, so pin them in a colgroup. Phones hide the
  // group row and the Pool, Type and Rarity columns, and size the rest in dashboard.css.
  const table = document.getElementById("cards-table-main");
  table.classList.toggle("shops", cardsView === "shops");
  if (isPhone()) {
    pickColgroup(table, ["title", ...figures.map(([key]) => key)]);
  } else {
    // With one block on show its columns line up with the first cols either way.
    const shown = PICK_ONE_BLOCK_MQ.matches ? cols.slice(0, cols.length - (global ? figures.length : 0)) : cols;
    // One block alone: the name takes the share that fits the longest card word beside its picture at 701px.
    pickColgroup(table, shown.map(c => c.key), shown.map(c => PICK_ONE_BLOCK_MQ.matches ? CARDS_ONE_BLOCK_WIDTHS[c.key] : c.width));
  }
  const thClass = (col) => [col.align === "right" && "cards-num", col.all && "cards-all-col", col.groupStart && "cards-all-start",
    cardsSortKey === col.key && "cards-sorted"].filter(Boolean).join(" ");
  // One heading over each block of four: the columns below share their names,
  // so which set is yours is told by the block, not by an "All " prefix that
  // read as part of the figure's name.
  const groupRow = global ? `<tr class="cards-groups">
    <th class="cards-group-you" colspan="8">Your runs</th>
    <th class="cards-group-all" colspan="4">All players</th>
  </tr>` : "";
  document.getElementById("cards-thead").innerHTML = groupRow + `<tr>
    ${cols.map(c => {
      const cls = thClass(c);
      return `<th${cls ? ` class="${cls}"` : ""} data-sort="${c.key}" tabindex="0">${sortHeadHtml(c.label, cardsSortKey === c.key && cardsSortDir)}</th>`;
    }).join("")}
  </tr>`;

  // Attach sort listeners
  document.getElementById("cards-thead").querySelectorAll("th[data-sort]").forEach(th => {
    th.addEventListener("click", () => {
      const k = th.dataset.sort;
      if (cardsSortKey === k) cardsSortDir *= -1;
      else { cardsSortKey = k; cardsSortDir = -1; }
      renderCardsTable();
    });
    bindEnterSpace(th);
  });

  // Body. Win rates carry no low-sample marking: a thin rate is an outlier that
  // resolves itself as more runs are uploaded, and flagging it made this page
  // disagree with the rest of the app about what a sample size was worth
  // warning about.
  // Several hundred card rows, each with a baked card face: built a chunk at a
  // time (fillTableProgressively) so opening or re-sorting the page lays out
  // only what is on screen. The preview pane follows the pointer over the whole
  // row, so each chunk binds its own rows, and starts on the top card.
  const cardRowHtml = r => {
    // Same real-card thumbnail + hover popup as every other small card image
    // in the app: the shared card pop (cardPopAttrs, js/item-tips.js), which sits
    // on <body> so this table's scrolling .pivot-wrap cannot clip it.
    // The baked card face (name, type and cost tell similar cards apart), from
    // the larger thumbnail so it stays sharp at 112px; rows are taller than
    // relic rows for it. A checkout without the bake falls back to the portrait.
    const src = cardImgSrc(r.id);
    const art = (cardFaceAvailable()
      ? renderCardFace(r.id, 0, "m", { thumb: "lg" })
      : "") || (src ? `<img loading="lazy" src="${thumbSrc(src)}" alt="" class="cards-thumb">`
      : `<span class="cards-thumb-missing"></span>`);
    // The thumbnail and the name are one trigger, so hovering, tapping or
    // tabbing to either opens the card.
    const icon = `<span class="cards-thumb-wrap">${art}</span>`;
    return `<tr>
    <td class="cards-name-cell"><span class="fav-item relics-name" data-card-id="${r.id}" ${cardPopAttrs(r.id)} data-card-since="${r.since}" tabindex="0">${icon}<span class="cards-title-block">${r.title}</span></span></td>
    <td class="cards-pool">${r.pool === "colorless" ? `${charIconHtml(r.pool)}${r.owner}` : charLabelHtml(r.pool)}</td>
    <td style="color:${TYPE_COLOR[r.type] || "var(--text-dim)"}">${r.type}</td>
    <td style="color:${RARITY_COLOR[r.rarity] || "var(--text-dim)"}">${r.rarity}${isCoopCard(r.id) ? `<span class="cards-coop-tag">Multi</span>` : ""}</td>
    <td class="relics-num cards-count">${fmtInt(r.offered)}</td>
    <td class="relics-num cards-key">${pickPct(r.pickRate)}</td>
    <td class="relics-num cards-key">${pickPct(r.winPicked)}</td>
    <td class="relics-num cards-count">${pickSkipPct(r.winSkipped, r.offered)}</td>${global ? `
    <td class="relics-num cards-count cards-all cards-all-start">${r.gOffered == null ? wait : fmtInt(r.gOffered)}</td>
    <td class="relics-num cards-key cards-all">${pickPct(r.gPickRate, wait)}</td>
    <td class="relics-num cards-key cards-all">${pickPct(r.gWinPicked, wait)}</td>
    <td class="relics-num cards-count cards-all">${pickSkipPct(r.gWinSkipped, r.gOffered, wait)}</td>` : ""}
  </tr>`;
  };
  const tbody = document.getElementById("cards-tbody");
  fillTableProgressively(tbody, rows, cardRowHtml);
}

// Both pick tables' columns, colgroups and sort follow these widths. The tab on screen redraws now, the
// other on its next visit.
[PHONE_MQ, PICK_ONE_BLOCK_MQ].forEach(mq => mq.addEventListener("change", () => ["cards", "relics"].forEach(page => {
  if (currentPage !== page) pageDirty[page] = true;
  else if (page === "cards") renderCardsPage();
  else renderRelicsTable();
})));

// =========================================================================
// Favourites: the player's most picked, best win % and most bought card of
// each rarity and relic, beside the same for all players.
// =========================================================================

// Site-wide totals (/users/_stats.json.gz, the ingest Lambda's picks[char]
// [kind][id] = [obtained, wins, buys, wins when bought, offers, skip wins, granted, granted wins, shop offers,
// shop skip wins]), fetched once. null
// until asked for; false while loading or when there are none (a page built
// from files has no site).
let siteStatsForFavs = null;
function loadSiteStatsForFavs() {
  if (siteStatsForFavs !== null) return;
  siteStatsForFavs = false;
  fetch("/users/_stats.json.gz", { cache: "no-cache" })
    .then(r => r.ok ? r.json() : null)
    .then(stats => {
      if (!stats) return;
      siteStatsForFavs = stats;
      // Cards can already have been rendered once while the totals were still
      // loading (the idle pre-render of the page does exactly that), so keep it
      // dirty when it is not on screen: the next visit then draws the "All"
      // columns instead of the stale table without them.
      ["cards", "relics", "events"].forEach(page => {
        if (currentPage === page) PAGE_RENDERERS[page]();
        else pageDirty[page] = true;
      });
    })
    .catch(() => {});
}

// Cards that only turn up in multiplayer runs (DATA.cardCoop, run.py's
// build_card_coop()). They get a bucket of their own, so a co-op card doesn't
// take a rarity's spot from the cards a solo run can offer.
let favCoopIds = null;
const isCoopCard = id => (favCoopIds || (favCoopIds = new Set(DATA.cardCoop || []))).has(id);
const favRarity = r => id => (DATA.cardData[id] || {}).rarity === r && !isCoopCard(id);
const FAV_SLOTS = [
  { label: "Common",   kind: "cards", test: favRarity("Common") },
  { label: "Uncommon", kind: "cards", test: favRarity("Uncommon") },
  { label: "Rare",     kind: "cards", test: favRarity("Rare") },
  { label: "Multi",    kind: "cards", coop: true, test: isCoopCard },
];
// The Co-op bucket only while multiplayer runs are in view (and the build
// knew which cards those are). Relics have a page of their own (relics-page.js).
function favSlots() {
  return FAV_SLOTS.filter(s => !s.coop || ((DATA.cardCoop || []).length && sharedActivePlayers !== "solo"));
}
// A win rate needs the item picked in at least this share of the runs, so a
// card taken twice and won twice doesn't top the list.
const FAV_MIN_SHARE = 0.10;

// A card bought counts only from the character's own pool or colorless: a
// card from another pool in the shop is an oddity, not a choice.
const favBuyCounts = (id, char) => {
  const pool = (DATA.cardChar || {})[id] || "";
  return pool === char || pool === "colorless";
};

// { picks: { char: { cards: {id: [obtained, wins, buys, buyWins, -, -, granted, grantedWins]}, relics } },
//   runs: { char: n } } from the player's filtered runs.
function favTalliesYou(act = 0) {
  const picks = {}, runs = {};
  filterRuns().forEach(run => {
    runs[run.char] = (runs[run.char] || 0) + 1;
    const byKind = picks[run.char] || (picks[run.char] = { cards: {}, relics: {} });
    [["cards", countedCardRows(run.cardsOffered)], ["relics", countedRelicRows(run.relicsOffered)]].forEach(([kind, offered]) => {
      Object.entries(offered || {}).forEach(([id, locs]) => locs.forEach(loc => {
        if (!loc.picked || (act && offerAct(run, loc.floor) !== act)) return;
        const q = byKind[kind][id] || (byKind[kind][id] = [0, 0, 0, 0, 0, 0, 0, 0]);
        q[0]++; q[1] += run.won ? 1 : 0;
        if (loc.granted) { q[6]++; q[7] += run.won ? 1 : 0; }
        else if (isShopRow(loc)) {
          q[2]++; q[3] += run.won ? 1 : 0;
          // Of those buys, the Blitz picks [count, wins]: a property, since the site totals use the later slots.
          if (!isShopRow(loc, run)) { const b = q.blitz || (q.blitz = [0, 0]); b[0]++; b[1] += run.won ? 1 : 0; }
        }
      }));
    });
  });
  return act ? favActScale({ picks, runs }, favTalliesYou(0)) : { picks, runs };
}

// Whether the totals in use (the acts file's with an act picked, else the main one) have a complete slot 7.
function siteTotalsGiven(act) {
  const doc = act ? actStatsFor(act) : siteStatsForFavs;
  return !!doc && doc.givenVersion === 1;
}

// The public cohorts track Standard by exact ascension and Dread separately.
// Compare only when the remaining filters match the population counted.
// `act` (1-3) swaps each lane's picks for its actPicks[act] tallies from the
// per-act file (siteActStats, render-helpers.js; same
// slots, same cohort keys); 0 is every act, as the favorites use it.
function favTalliesAll(act = 0) {
  if (!siteStatsForFavs || !sharedActiveModes.size
      || [...sharedActiveModes].some(mode => !["standard", "dread"].includes(mode))
      || sharedActiveBuilds.size !== DATA.builds.length || sharedActiveMods !== "all"
      || sharedTsFrom !== 0 || sharedTsTo !== TS_NO_UPPER_BOUND) return null;
  // With granular view on, the ticked levels are the population even when every
  // box is ticked: the public cohorts include levels this profile has no checkbox
  // for, and "all ticked" must not switch to counting those.
  const allAscs = !sharedAscGranular && sharedActiveAscs.size === DATA.ascensions.length;
  const exact = siteStatsForFavs.ascPickVersion === 1;
  if (!exact && (!allAscs || sharedActiveModes.size !== 2)) return null;
  const parties = sharedActivePlayers === "all" ? ["solo", "multi"] : [sharedActivePlayers];
  const picks = {}, runs = {};
  parties.flatMap(party => {
    const mode = siteStatsForFavs[party] || {};
    const byAct = actStatsFor(act) ? ((siteActStats[party] || {}).actPicks || {})[act] || {} : null;
    if (!exact) return [byAct ? { chars: mode.chars, picks: byAct.picks } : mode];
    const cohorts = Object.entries(mode.ascPicks || {});
    return cohorts.filter(([key]) => key === "dread"
      ? sharedActiveModes.has("dread") && (allAscs || sharedActiveAscs.has(DREAD_ASC))
      : sharedActiveModes.has("standard") && (allAscs || sharedActiveAscs.has(Number(key))))
      .map(([key, cohort]) => byAct ? { chars: cohort.chars, picks: (byAct.asc || {})[key] } : cohort);
  }).forEach(m => {
    Object.entries(m.chars || {}).forEach(([char, pair]) => { runs[char] = (runs[char] || 0) + pair[0]; });
    Object.entries(m.picks || {}).forEach(([char, kinds]) => {
      const into = picks[char] || (picks[char] = { cards: {}, cardsSince: {}, relics: {}, events: {} });
      ["cards", "cardsSince", "relics"].forEach(kind => Object.entries(kinds[kind] || {}).forEach(([id, q]) => {
        const have = into[kind][id] || (into[kind][id] = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
        q.forEach((n, i) => { have[i] += n; });
      }));
      // Event choices are objects, not slot lists (see events-page.js).
      Object.entries(kinds.events || {}).forEach(([id, ev]) => {
        mergeEventTally(into.events, id, ev);
      });
    });
  });
  if (!Object.keys(runs).length) return null;
  // Without givenVersion slot 7 (granted wins) is not complete, so real-pick win rates of relics are unknown.
  const tallies = { picks, runs, given: siteTotalsGiven(act) };
  return act ? favActScale(tallies, favTalliesAll(0)) : tallies;
}

// One act sees only part of a run's picking, so an act's picks rarely reach the
// win-rate bar (FAV_MIN_SHARE of the runs). Each character's bar is scaled by
// the share of its picks of that kind made in the act: the same bar, relative
// to how much picking the act sees.
function favActScale(actTallies, allTallies) {
  const sum = (t, char, kind) => Object.values(((t.picks[char] || {})[kind]) || {}).reduce((n, q) => n + q[0], 0);
  actTallies.share = {};
  Object.keys(actTallies.runs).forEach(char => {
    actTallies.share[char] = {};
    ["cards", "relics"].forEach(kind => {
      const total = allTallies ? sum(allTallies, char, kind) : 0;
      actTallies.share[char][kind] = total ? sum(actTallies, char, kind) / total : 1;
    });
  });
  return actTallies;
}

// The three picks for one slot, over the characters in view. Each item's
// win rate bar is a share of the runs of the characters that took it, so
// with every character in view a character's own card is held to that
// character's runs, not everybody's.
function favPicksFor(tallies, slot, chars) {
  const byId = {};
  chars.forEach(char => {
    const runs = (tallies.runs[char] || 0) * (((tallies.share || {})[char] || {})[slot.kind] ?? 1);
    Object.entries(((tallies.picks[char] || {})[slot.kind]) || {}).forEach(([id, q]) => {
      if (!slot.test(id)) return;
      const b = byId[id] || (byId[id] = [0, 0, 0, 0, 0, 0, 0, 0, 0]);
      b[0] += q[0]; b[1] += q[1]; b[4] += runs;
      b[5] += q[6] || 0; b[6] += q[7] || 0;
      // A card's "Most picked" is about rewards: every shop buy is left out, those of another pool too.
      // A Blitz shop pick is a reward, so it stays in.
      if (slot.kind === "cards") { b[7] += q[2] - (q.blitz?.[0] || 0); b[8] += q[3] - (q.blitz?.[1] || 0); }
      if (slot.kind === "relics" || favBuyCounts(id, char)) { b[2] += q[2]; b[3] += q[3]; }
    });
  });
  // The site totals also count offers, so an item offered but never taken is
  // in there with no picks: it can't be anyone's favorite.
  // picks and wins count every time it was obtained; real and realWins only the choices (not granted, and for
  // cards not bought).
  const unknownReal = slot.kind === "relics" && tallies.given === false;
  const items = Object.entries(byId).map(([id, q]) => ({ id, picks: q[0], wins: q[1], buys: q[2], buyWins: q[3], runs: q[4],
    real: q[0] - q[5] - q[7], realWins: unknownReal ? null : q[1] - q[6] - q[8] }))
    .filter(it => it.picks > 0);
  const top = (list, key) => list.reduce((best, it) => !best || it[key] > best[key] ? it : best, null);
  const rated = items.filter(it => it.picks >= Math.max(1, Math.ceil(it.runs * FAV_MIN_SHARE))).map(it => ({ ...it, winPct: it.wins / it.picks * 100 }));
  return {
    picked: top(items.filter(it => it.real > 0), "real"),
    win: top(rated, "winPct"),
    bought: top(items.filter(it => it.buys), "buys"),
  };
}

// One item: picture, name, and the card's win rate. The count behind the pick
// is the small print, so all three columns read the same way: the rate is
// what you compare, whichever way the slot chose its card. The card or relic
// opens on hover or tap as a floating tooltip (bound in renderCardFavorites),
// like the card table below: one hidden inside the cell would still widen a
// phone's page.
function favItemHtml(kind, item, winPct, detail, { cohort = "", comparison = null } = {}) {
  const isCard = kind === "cards";
  const label = isCard ? fmtCardLabel(item.id) : fmtRelicLabel(item.id);
  const src = isCard ? cardImgSrc(item.id) : relicImgSrc(item.id);
  const face = isCard && cardFaceAvailable()
    ? renderCardFace(item.id, 0, "l") : "";
  const pic = face
    ? `<span class="fav-item-face" ${cardPopAttrs(item.id)}>${face}</span>`
    : src ? `<img loading="lazy" src="${thumbSrc(src)}" alt="" class="fav-pic">` : "";
  const figures = [{ cohort, winPct, detail }];
  if (comparison) figures.push(comparison);
  const rateText = pct => pct == null ? "—" : `${Math.round(pct)}%`;
  const accessible = figures.map(f => [f.cohort, f.detail, `${rateText(f.winPct)} won`].filter(Boolean).join(", "));
  return `<span class="fav-item" role="group" tabindex="0" data-fav-kind="${kind}" data-fav-id="${item.id}" aria-label="${escapeHtml([label, ...accessible].join(", "))}">
    <span class="fav-icon">${pic}</span>
    <span class="fav-text">
      <span class="fav-name">${escapeHtml(label)}</span>
      <span class="fav-figs">${figures.map(f => `<span class="fav-figures">
        <span class="fav-detail">${f.cohort ? `<span class="fav-cohort${f.cohort === "All players" ? " fav-cohort-all" : ""}">${f.cohort}</span> ` : ""}<span class="fav-rate${f.winPct >= 50 ? " fav-hi" : ""}">${rateText(f.winPct)}</span><span class="fav-won"> won</span></span>
        <span class="fav-count">${f.detail}</span>
      </span>`).join("")}</span>
    </span>
  </span>`;
}

// The favorites grid: the columns are the slots (the rarities, and Multi) and each cell compares the two
// favorites. With every character in view there is one row per character and a switch picks which of the
// three choices (most picked, best win %, most bought) fills them; with one character there is one row per
// choice.
let favByCharMetric = "picked";
const FAV_METRICS = [
  { key: "picked", label: "Most picked" },
  { key: "win",    label: "Best win %" },
  { key: "bought", label: "Most bought" },
];

// The figures one metric shows for its item: the win rate and the count
// behind it.
function favMetricFigures(metric, it) {
  if (!it) return [null, null];
  const picks = n => `${fmtInt(n)} pick${n !== 1 ? "s" : ""}`;
  if (metric === "win")    return [it.winPct, `${fmtInt(it.wins)} of ${fmtInt(it.picks)}`];
  if (metric === "bought") return [it.buyWins / it.buys * 100, `${fmtInt(it.buys)} bought`];
  return [it.realWins == null ? null : it.realWins / it.real * 100, picks(it.real)];
}

// One character's row of the favorites grid (Cards and Relics): the character, then per column a
// cell with You above All players. cellsFor("you" | "all") gives each column's item markup ("" for none).
// A `title` heads the row in place of the character and their run count.
function favCharRowHtml(char, n, hasAll, cellsFor, title = "") {
  const head = `<th scope="row" class="fav-char">${title ? `<span class="char-label">${title}</span>` : `${charLabelHtml(char)}<span class="fav-runs">${fmtInt(n)} run${n !== 1 ? "s" : ""}</span>`}</th>`;
  const label = hasAll ? `<th scope="row" class="fav-who-label"><span class="fav-who-you">You</span><span class="fav-who-all">All players</span></th>` : "";
  // A character with no runs of yours keeps its You row, showing a dash rather than a blank band.
  const half = (who, item) => `<div class="fav-half fav-half-${who}${item ? "" : " fav-empty"}">${item || (who === "you" && !n ? "—" : "")}</div>`;
  const you = cellsFor("you"), all = hasAll ? cellsFor("all") : null;
  const cells = you.map((item, i) => `<td class="fav-cell">${half("you", item)}${all ? half("all", all[i]) : ""}</td>`).join("");
  return `<tr class="fav-row">${head}${label}${cells}</tr>`;
}

function favGridHtml(you, all) {
  const single = sharedActiveChar !== "ALL";
  // Characters with runs in either set, in the site's roster order.
  const chars = single ? [sharedActiveChar] : DATA.characters.filter(c => you.runs[c] || (all && all.runs[c]));
  const slots = favSlots();
  // Each cell holds You above All players, the same figures for each, and a rarity nobody has a favorite for
  // stays blank.
  const rowsFor = (char, metrics) => {
    const picksFor = tallies => slots.map(slot => favPicksFor(tallies, slot, [char]));
    const picks = { you: picksFor(you), all: all && picksFor(all) };
    return metrics.map(m => favCharRowHtml(char, you.runs[char] || 0, !!all, who => picks[who].map((f, i) => {
      const it = f[m.key];
      return it ? favItemHtml(slots[i].kind, it, ...favMetricFigures(m.key, it)) : "";
    }), single ? m.label : "")).join("");
  };
  const metrics = single ? FAV_METRICS : FAV_METRICS.filter(m => m.key === favByCharMetric);
  const rows = chars.map(char => rowsFor(char, metrics)).join("");
  const switcher = single ? "" : `<div class="roster-seg fav-metric" role="group" aria-label="Favorites">${FAV_METRICS.map(m =>
    `<button type="button" class="roster-seg-btn" aria-pressed="${m.key === favByCharMetric}" data-fav-metric="${m.key}">${m.label}</button>`).join("")}</div>`;
  const who = all ? favWhoHtml(favByCharShowAll) : "";
  const bar = switcher || who ? `<div class="fav-bychar-bar${single ? " fav-bar-who" : ""}">${switcher}${who}</div>` : "";
  return `<div class="fav-bychar">
    ${bar}
    <div class="pivot-wrap fav-bychar-wrap"><table class="pivot fav-table fav-bychar-table fav-card-table${favByCharShowAll && all ? " show-all" : ""}">
      <thead><tr><th class="fav-char-head"></th>${all ? `<th class="fav-who-head"></th>` : ""}${slots.map(slot => `<th scope="col">${slot.label}</th>`).join("")}</tr></thead><tbody>${rows}</tbody>
    </table></div>
  </div>`;
}
let favByCharShowAll = false; // which distinct pick to show when both cannot fit

const favCoopNote = () => favSlots().some(s => s.coop) ? ", and of the cards only multiplayer runs offer (Multi)" : "";

function renderCardFavorites() {
  loadSiteStatsForFavs();
  const act = activeAct();
  // While an act's totals load, All players is left out rather than shown for every act.
  const all = actPending() ? null : favTalliesAll(act);
  const box = document.getElementById("cards-favorites");
  const caption = document.getElementById("cards-fav-caption");
  box.innerHTML = favGridHtml(favTalliesYou(act), all);
  if (caption) caption.textContent = sharedActiveChar === "ALL"
    ? `Each character's ${FAV_METRICS.find(m => m.key === favByCharMetric).label.toLowerCase()} card of each rarity${favCoopNote()}${all ? ", yours beside all players'" : ""}. Every card shows its win rate, with the count behind it underneath.`
    : `Your most-picked, best win rate and most-bought card of each rarity${favCoopNote()}${all ? ", beside the same for all players" : ""}. Every card shows its win rate, with the count behind it underneath.`;
  box.querySelectorAll("[data-fav-metric]").forEach(btn => btn.addEventListener("click", () => {
    favByCharMetric = btn.dataset.favMetric;
    renderCardFavorites();
  }));
  bindFavWho(box, showAll => { favByCharShowAll = showAll; });
  box.querySelectorAll(".fav-item[data-fav-id]").forEach(el => {
    // A card with a baked face opens the shared card pop from its art (the
    // markup carries it); a relic, or a card without the bake, opens the tooltip.
    if (el.querySelector(CARD_POP_SEL)) return;
    const show = () => showFloatingHtmlTooltip(el, el.dataset.favKind === "cards"
      ? buildCardTooltip(el.dataset.favId, 0) : buildRelicTooltip(el.dataset.favId));
    // Hover opens it from the card art only, not from the name or figures beside it.
    const target = el.querySelector(".fav-item-face, .fav-pic") || el;
    target.addEventListener("mouseenter", show);
    target.addEventListener("mouseleave", hideFloatingHtmlTooltip);
    bindFocusTip(el, show);
  });
}
