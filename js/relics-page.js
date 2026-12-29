// =========================================================================
// Relics page: each character's favorite relics, yours above all players',
// and every relic's offer and pick rates. Shares the Cards page's tallies and
// markup (favTalliesYou, favTalliesAll, favPicksFor, favItemHtml and
// FAV_METRICS in cards-page.js), so a relic reads the same in both places.
// =========================================================================

const RELIC_SLOT = { label: "Relic", kind: "relics", test: id => id in (DATA.relicData || {}) };
let relicsNameFilter = "";
let relicsSortKey    = "offered";
let relicsSortDir    = -1; // -1 = descending
let relicsShowAll    = false; // phones: which block of the favorites shows

// Phones: the switch as a select by the heading. It only exists when there is something to switch to.
function syncRelicsWhoSelect() {
  mirrorFavSelects(document.getElementById("relics-fav-selects"),
    [["Favorites population", document.getElementById("relics-who").hidden ? [] : document.querySelectorAll("#relics-who button")]]);
}

// You / All players: phones have room for one block of the favorites.
["you", "all"].forEach(w => {
  document.getElementById(`relics-who-${w}`).addEventListener("click", () => {
    relicsShowAll = w === "all";
    document.querySelector(".relics-fav-table")?.classList.toggle("show-all", relicsShowAll);
    ["you", "all"].forEach(x =>
      document.getElementById(`relics-who-${x}`).classList.toggle("active", (x === "all") === relicsShowAll));
    syncRelicsWhoSelect();
  });
});

document.getElementById("relics-name-filter").addEventListener("input", (e) => {
  relicsNameFilter = e.target.value.trim().toLowerCase();
  renderRelicsTable();
});

// One row per character in view, and the three picks as columns: yours as one
// block, all players' as another beside it, as in the offer table below. A
// relic is one slot, so where the Cards page needs a switch between the three,
// here they all fit. Phones show one block at a time (#relics-who).
function relicFavoritesHtml(you, all) {
  const chars = (sharedActiveChar === "ALL" ? DATA.characters : [sharedActiveChar])
    .filter(c => you.runs[c] || (all && all.runs[c]));
  // One row per character, You above All players in each cell, as on the Cards page.
  const cellsFor = (char, tallies) => {
    const picks = favPicksFor(tallies, RELIC_SLOT, [char]);
    return FAV_METRICS.map(m => {
      const it = picks[m.key];
      if (!it) return "";
      const [rate, detail] = favMetricFigures(m.key, it);
      return favItemHtml("relics", it, rate, detail);
    });
  };
  const rows = chars.map(char => favCharRowHtml(char, you.runs[char] || 0, !!all, who => cellsFor(char, who === "you" ? you : all))).join("");
  return `<div class="pivot-wrap fav-bychar-wrap"><table class="pivot fav-table fav-bychar-table fav-card-table relics-fav-table${relicsShowAll && all ? " show-all" : ""}">
    <thead><tr><th class="fav-char-head"></th>${all ? `<th class="fav-who-head"></th>` : ""}${FAV_METRICS.map(m => `<th scope="col">${m.label}</th>`).join("")}</tr></thead>
    <tbody>${rows}</tbody>
  </table></div>`;
}

// { id: {obtained, wonObtained, offered, picked, wonWhenPicked, skipped, wonWhenSkipped} } over the
// player's filtered runs, counted as handler.py counts the site totals (countedRelicRows, data.js).
// picked is a choice taken; obtained also counts what was never one.
// With an act picked (the Act filter), only rows made in that act (offerAct,
// render-helpers.js).
function aggregateRelics() {
  const act = activeAct();
  const byRelic = {};
  filterRuns().forEach(run => {
    Object.entries(countedRelicRows(run.relicsOffered)).forEach(([id, allLocs]) => {
      const locs = allLocs.filter(loc => !act || offerAct(run, loc.floor) === act);
      if (!locs.length) return;
      const b = byRelic[id] || (byRelic[id] = { obtained: 0, wonObtained: 0, offered: 0, picked: 0, wonWhenPicked: 0, skipped: 0, wonWhenSkipped: 0 });
      const won = run.won ? 1 : 0;
      locs.forEach(loc => {
        if (loc.picked) { b.obtained++; b.wonObtained += won; }
        if (loc.granted) return;   // no recorded choice: no offer, pick or skip
        b.offered++;
        if (loc.picked) { b.picked++; b.wonWhenPicked += won; }
        else { b.skipped++; b.wonWhenSkipped += won; }
      });
    });
  });
  return byRelic;
}

// Everybody's tally of each relic under the same filters (see
// globalCardTallies()): { id: [obtained, wins, buys, buyWins, offers, skipWins, granted, grantedWins] },
// or null when the site totals have none for them. With an act picked, the
// offers made in that act.
function globalRelicTallies() {
  if (!siteStatsForFavs || siteStatsForFavs.pickSlots !== 7) return null;
  if (actPending()) return {};   // the columns stay, their cells read "…"
  const all = favTalliesAll(activeAct());
  if (!all) return null;
  const byId = {};
  const chars = sharedActiveChar === "ALL" ? Object.keys(all.picks) : [sharedActiveChar];
  chars.forEach(char => Object.entries(all.picks[char]?.relics || {}).forEach(([id, q]) => {
    const b = byId[id] || (byId[id] = [0, 0, 0, 0, 0, 0, 0, 0]);
    q.forEach((n, i) => { b[i] += n; });
  }));
  return byId;
}

// Phones and tablets show one block of figure columns (yours or all players'); the CSS does the rest.
const RELICS_ONE_BLOCK_MQ = window.matchMedia("(max-width: 900px)");
// Phones also leave out the Rarity column, as the Cards table does (dashboard.css).
const RELICS_NO_RARITY_MQ = window.matchMedia("(max-width: 700px)");
[RELICS_ONE_BLOCK_MQ, RELICS_NO_RARITY_MQ].forEach(mq => mq.addEventListener("change", () => {
  if (currentPage === "relics") renderRelicsTable();
}));
["you", "all"].forEach(w => {
  document.getElementById(`relics-table-who-${w}`).addEventListener("click", () => {
    document.getElementById("relics-table").classList.toggle("show-all", w === "all");
    ["you", "all"].forEach(x =>
      document.getElementById(`relics-table-who-${x}`).classList.toggle("active", x === w));
  });
});

const RELIC_RARITY_COLOR = { Common: "#ccc", Uncommon: "#aad4ff", Rare: "#ffd700", Shop: "#9fe0a8", Ancient: "#e0a8ff" };

function relicsPageFiltered() {
  return !!(relicsNameFilter || activeAct());
}

function clearRelicsPageFilters() {
  relicsNameFilter = "";
  sharedActiveAct = 0;
  document.getElementById("relics-name-filter").value = "";
}

function relicsPagePills() {
  return activeAct() ? [{ label: `Act ${activeAct()}`, remove: () => { sharedActiveAct = 0; } }] : [];
}

function renderRelicsTable() {
  const raw = aggregateRelics();
  const global = globalRelicTallies();
  const wait = global && actPending() ? "…" : "—";
  const relicData = DATA.relicData || {};
  // Totals without givenVersion can't tell granted wins apart.
  const given = siteTotalsGiven(activeAct());
  const rows = Object.entries(raw).map(([id, b]) => {
    const g = global && global[id];
    const rarity = relicData[id]?.rarity || "—";
    // Never a choice (offered 0): the choice columns read a dash.
    const gPicked = g ? g[0] - g[6] : 0;
    const gChoice = !!(g && g[4]);
    return {
      id,
      title:      fmtRelicLabel(id),
      rarity,
      obtained:    b.obtained,
      winObtained: winPctNum(b.wonObtained, b.obtained),
      offered:     b.offered || null,
      picked:      b.offered ? b.picked : null,
      pickRate:    b.offered ? winPctNum(b.picked, b.offered) : null,
      winPicked:   winPctNum(b.wonWhenPicked, b.picked),
      winSkipped:  b.offered ? winPctNum(b.wonWhenSkipped, b.skipped) : null,
      gObtained:    g ? g[0] : null,
      gWinObtained: g ? winPctNum(g[1], g[0]) : null,
      gOffered:     gChoice ? g[4] : null,
      gPicked:      gChoice ? gPicked : null,
      gPickRate:    gChoice ? winPctNum(gPicked, g[4]) : null,
      gWinPicked:   gChoice && given ? winPctNum(g[1] - g[7], gPicked) : null,
      gWinSkipped:  gChoice ? winPctNum(g[5], g[4] - gPicked) : null,
    };
  }).filter(r => !relicsNameFilter || r.title.toLowerCase().includes(relicsNameFilter));

  const STRING_COLS = new Set(["title", "rarity"]);
  rows.sort((a, b) => {
    const av = a[relicsSortKey], bv = b[relicsSortKey];
    const cmp = STRING_COLS.has(relicsSortKey)
      ? String(av ?? "").localeCompare(String(bv ?? ""))
      : (av ?? -Infinity) - (bv ?? -Infinity);
    return relicsSortDir * (cmp || a.title.localeCompare(b.title));
  });

  const scope = sharedActiveChar === "ALL" ? "all characters" : fmtCharName(sharedActiveChar);
  document.getElementById("relics-caption").textContent =
    `${fmtInt(rows.length)} relic${rows.length !== 1 ? "s" : ""} recorded under the current filters (${scope}). ` +
    "Picked counts real choices only: shop relics the player could afford (estimated from their gold), events, ancients and multiplayer chest votes our mod logged.";
  setEmptyClearSlot("relics-empty-action", "relics", !rows.length);

  const figures = [
    ["obtained",    "Obtained"],
    ["winObtained", "Win % obtained"],
    ["offered",     "Offered"],
    ["picked",      "Picked"],
    ["pickRate",    "Pick rate"],
    ["winPicked",   "Win % picked"],
    ["winSkipped",  "Win % skipped"],
  ];
  const cols = [
    { key: "title",  label: "Relic",  align: "left" },
    { key: "rarity", label: "Rarity", align: "left" },
    ...figures.map(([key, label]) => ({ key, label, align: "right", you: true })),
    ...(global ? figures.map(([key, label], i) => ({
      key: "g" + key[0].toUpperCase() + key.slice(1), label, align: "right", all: true, groupStart: !i })) : []),
  ];
  const groupRow = global ? `<tr class="cards-groups">
    <th class="cards-group-you" colspan="${figures.length + 2}">Your runs</th>
    <th class="cards-group-all" colspan="${figures.length}">All players</th>
  </tr>` : "";
  // The You / All players switch only exists when there is something to switch to.
  document.getElementById("relics-table-who").hidden = !global;
  if (!global) {
    document.getElementById("relics-table").classList.remove("show-all");
    document.getElementById("relics-table-who-you").classList.add("active");
    document.getElementById("relics-table-who-all").classList.remove("active");
  }
  // A fixed-layout table takes its column widths from its first row, the colspan group heading,
  // so they are pinned in a colgroup: the name and rarity lead, the figure columns share the rest.
  const table = document.getElementById("relics-table");
  let colgroup = table.querySelector("colgroup");
  if (!colgroup) {
    colgroup = document.createElement("colgroup");
    table.insertBefore(colgroup, table.firstChild);
  }
  // With one block on show (phones), its columns line up with the first nine cols either way.
  const shown = RELICS_ONE_BLOCK_MQ.matches ? cols.slice(0, figures.length + 2) : cols;
  const [nameWidth, rarityWidth] = shown.length > figures.length + 2 ? [15, 8] : [20, 8];
  const figureWidth = (100 - nameWidth - rarityWidth) / (shown.length - 2);
  // The classes carry the widths dashboard.css sets on phones and tablets.
  colgroup.innerHTML = shown.map((c, k) =>
    `<col class="${k === 0 ? "relics-col-name" : k === 1 ? "relics-col-rarity" : "relics-col-figure"}" style="width:${k === 0 ? nameWidth : k === 1 ? rarityWidth : figureWidth.toFixed(2)}%">`)
    .filter((col, k) => !(k === 1 && RELICS_NO_RARITY_MQ.matches)).join("");
  const thead = document.getElementById("relics-thead");
  thead.innerHTML = groupRow + `<tr>${cols.map(c => {
    const cls = [c.align === "right" && "cards-num", c.you && "cards-you", c.all && "cards-all-col", c.key === "rarity" && "relics-rarity", c.groupStart && "cards-all-start",
      relicsSortKey === c.key && "cards-sorted"].filter(Boolean).join(" ");
    return `<th${cls ? ` class="${cls}"` : ""} data-sort="${c.key}" tabindex="0">${c.label}${relicsSortKey === c.key ? (relicsSortDir < 0 ? " ▾" : " ▴") : ""}</th>`;
  }).join("")}</tr>`;
  thead.querySelectorAll("th[data-sort]").forEach(th => {
    th.addEventListener("click", () => {
      const k = th.dataset.sort;
      if (relicsSortKey === k) relicsSortDir *= -1;
      else { relicsSortKey = k; relicsSortDir = -1; }
      renderRelicsTable();
    });
    bindEnterSpace(th);
  });

  const pct = (v, none = "—") => v == null ? `<span class="cards-none">${none}</span>` : `<span>${v}%</span>`;
  // "…" while an act's totals load; a dash for what was never a choice or isn't counted.
  const count = (v, none = "—") => v == null ? none : fmtInt(v);
  // A few hundred relics, built a chunk at a time (fillTableProgressively).
  const relicRowHtml = r => {
    const src = relicImgSrc(r.id);
    const pic = src ? `<img loading="lazy" src="${thumbSrc(src)}" alt="" class="fav-pic">` : "";
    return `<tr>
      <td><span class="fav-item relics-name" data-relic-id="${r.id}" tabindex="0">${pic}${r.title}</span></td>
      <td class="relics-rarity" style="color:${RELIC_RARITY_COLOR[r.rarity] || "var(--text-dim)"}">${r.rarity}</td>
      <td class="relics-num cards-count cards-you">${fmtInt(r.obtained)}</td>
      <td class="relics-num cards-key cards-you">${pct(r.winObtained)}</td>
      <td class="relics-num cards-count cards-you">${count(r.offered)}</td>
      <td class="relics-num cards-count cards-you">${count(r.picked)}</td>
      <td class="relics-num cards-key cards-you">${pct(r.pickRate)}</td>
      <td class="relics-num cards-key cards-you">${pct(r.winPicked)}</td>
      <td class="relics-num cards-count cards-you">${pct(r.winSkipped, r.offered ? "never" : "—")}</td>${global ? `
      <td class="relics-num cards-count cards-all cards-all-start">${count(r.gObtained, wait)}</td>
      <td class="relics-num cards-key cards-all">${pct(r.gWinObtained, wait)}</td>
      <td class="relics-num cards-count cards-all">${count(r.gOffered, wait)}</td>
      <td class="relics-num cards-count cards-all">${count(r.gPicked, wait)}</td>
      <td class="relics-num cards-key cards-all">${pct(r.gPickRate, wait)}</td>
      <td class="relics-num cards-key cards-all">${pct(r.gWinPicked, wait)}</td>
      <td class="relics-num cards-count cards-all">${pct(r.gWinSkipped, r.gOffered ? "never" : wait)}</td>` : ""}
    </tr>`;
  };
  fillTableProgressively(document.getElementById("relics-tbody"), rows, relicRowHtml,
    scope => bindRelicTips(scope, "[data-relic-id]", el => el.dataset.relicId));
  fadeMoreRight(table.parentElement);
}

// The relic opens on hover, tap or focus as a floating tooltip, as on the
// Cards page (a popup inside the scrolling table would be clipped).
function bindRelicTips(root, selector, idOf, picOnly = false) {
  root.querySelectorAll(selector).forEach(el => {
    const show = () => showFloatingHtmlTooltip(el, buildRelicTooltip(idOf(el)));
    // Favorites open it from the relic art only, not the name and figures beside it.
    const target = (picOnly && el.querySelector(".fav-pic")) || el;
    target.addEventListener("mouseenter", show);
    target.addEventListener("mouseleave", hideFloatingHtmlTooltip);
    bindFocusTip(el, show);
  });
}

function renderRelicsPage() {
  loadSiteStatsForFavs();
  renderActFilter("relics-act-group", renderRelicsPage);
  const act = activeAct();
  const all = actPending() ? null : favTalliesAll(act);
  const box = document.getElementById("relics-favorites");
  box.innerHTML = relicFavoritesHtml(favTalliesYou(act), all);
  bindRelicTips(box, ".fav-item[data-fav-id]", el => el.dataset.favId, true);
  // The switch only exists when there is something to switch to.
  document.getElementById("relics-who").hidden = !all;
  syncRelicsWhoSelect();
  document.getElementById("relics-fav-caption").textContent =
    `Each character's most-picked, best win rate and most-bought relic${all ? ", yours beside all players'" : ""}. Every relic shows its win rate, with the count behind it underneath.`;
  renderRelicsTable();
}
