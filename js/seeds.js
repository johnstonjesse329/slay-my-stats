// =========================================================================
// Seeds page
// =========================================================================

// ---- Node type color + label helpers (used by legend and results) ----

const NODE_COLORS = {
  monster:   "#5cba7d",
  elite:     "#e8a930",
  boss:      "#e05c5c",
  shop:      "#bcbcd0",
  rest_site: "#5b9bd5",
  treasure:  "#c49fe8",
  unknown:   "#555",
  ancient:   "#e0c468",
};

function nodeColor(type) { return NODE_COLORS[type] || "#555"; }

function nodeTypeLabel(type) {
  const map = { monster: "Monster", elite: "Elite", boss: "Boss", shop: "Shop",
                rest_site: "Rest", treasure: "Treasure", unknown: "Event", ancient: "Ancient" };
  return map[type] || type;
}

function encLabel(l) {
  if (!l.enc) return nodeTypeLabel(l.type);
  if (DATA.encLabels[l.enc]) return DATA.encLabels[l.enc];
  return titleCaseId(l.enc.replace(/^(ENCOUNTER|EVENT)\./, "")
                          .replace(/_(WEAK|NORMAL|ELITE|BOSS)$/, ""));
}

function locBadge(l) {
  const color   = nodeColor(l.type);
  // A "void" row was no known choice (not affordable, price unknown, or a chest vote for a relic not got), so it carries no "Not picked".
  const tip     = (l.granted ? "✓ Obtained — " : l.picked ? "✓ Picked — " : l.void ? "" : "Not picked — ") + encLabel(l);
  const attrs   = encounterTipAttrs(l.enc, tip) || `data-tip="${escapeHtml(tip)}"`;
  const label   = nodeTypeLabel(l.type);
  const flColor = l.picked ? "#e0e0e0" : "#555";
  const picked  = l.picked ? `<span style="color:${COLORS.win};font-size:var(--fs-xs);margin-left:1px">✓</span>` : "";
  return `<span class="seed-loc-badge" style="border-color:${color};opacity:${l.picked ? 1 : 0.5}" ${attrs}><span style="color:${color};font-size:var(--fs-sm)">${label}</span><span style="color:${flColor}">${l.floor + 1}</span>${picked}</span>`;
}

// Deduplicate runs to one entry per seed+character (most recent play wins),
// applied after filtering so date/build/ascension filters see the right runs.
function dedupSeedRuns(runs) {
  const map = new Map();
  runs.forEach(run => {
    if (!run.seed) return;
    const key = run.seed + "|" + run.char + "|" + (run.slug || "");
    const existing = map.get(key);
    if (!existing || run.ts > existing.ts) map.set(key, run);
  });
  return [...map.values()].sort((a, b) => b.ts - a.ts);
}

let seedCardFilters  = [];  // [{id, label, min}]
let seedRelicFilters = [];  // [{id, label}]
let seedSortCol      = "date";
let seedSortAsc      = false;
const SEED_PAGE_SIZE = 100; // rows rendered before the "show more" control
let seedRowLimit     = SEED_PAGE_SIZE;

// ---- All players ----
// Every other player's seeded runs, from the seed file the ingest Lambda keeps
// for each of them (users/<slug>/_seeds.json.gz: seed, character, result and
// what was offered, where). Fetched the first time the toggle is switched on.
// null until asked for; false while loading.
const seedOwnSlug = (location.pathname.match(/^\/u\/([^/]+)/) || [])[1] || null;
let seedScope  = "you";   // "you" | "all"
let seedOthers = null;    // [{slug, name, seed, char, won, ts, asc, build, mp, mode, mods, cardsOffered, relicsOffered}]

function expandSeedLocs(locs) {
  const out = {};
  for (const [id, list] of Object.entries(locs || {})) {
    out[id] = list.map(([floor, type, enc, picked, granted, voided]) => ({ floor, type, enc, picked: !!picked,
      ...(granted ? { granted: true } : {}), ...(voided ? { void: true } : {}) }));
  }
  return out;
}

function loadSeedOthers() {
  if (seedOthers !== null) return;
  seedOthers = false;
  const getJson = url => fetch(url, { cache: "no-cache" }).then(r => r.ok ? r.json() : null).catch(() => null);
  getJson("/users/_index.json.gz").then(index => {
    const players = ((index && index.players) || []).filter(p => p.slug !== seedOwnSlug);
    return Promise.all(players.map(p => getJson(`/users/${p.slug}/_seeds.json.gz`).then(doc =>
      ((doc && doc.runs) || []).map(e => ({
        slug: p.slug, name: p.name, seed: e.s, char: e.c, won: !!e.w, ts: e.t, asc: e.a, build: e.b,
        mp: e.p, mode: e.m, mods: e.x,
        cardsOffered: expandSeedLocs(e.o), relicsOffered: ancientHandedOver(expandSeedLocs(e.r), e.c),
        eventCardsGained: expandSeedLocs(e.g),
      })))));
  }).then(lists => {
    seedOthers = lists.flat();
    if (currentPage === "seeds") renderSeeds();
  });
}

// The month file holding a run carries its final deck and relics, which the
// seed file leaves out: fetched when someone opens another player's seed, with
// fetchMonth (site/boot.js) since the file can be rewritten.
const seedMonthDocs = new Map();
function loadOtherRunDeck(run) {
  const month = new Date(run.ts * 1000).toISOString().slice(0, 7);
  const url = `/users/${run.slug}/${month}.json.gz`;
  if (!seedMonthDocs.has(url)) {
    seedMonthDocs.set(url, fetchMonth(url).then(r => r.ok ? r.json() : null).catch(() => null));
  }
  return seedMonthDocs.get(url).then(doc => {
    const full = ((doc && doc.runs) || []).find(r => r.ts === run.ts);
    if (full) { run.finalDeck = full.finalDeck || []; run.finalRelics = full.finalRelics || []; }
    return !!full;
  });
}

// ---- Typeahead helpers ----

function buildTypeahead(inputId, dropdownId, shortHint, labelMap, getActive, onPick) {
  const input    = document.getElementById(inputId);
  const dropdown = document.getElementById(dropdownId);

  const allEntries = Object.entries(labelMap).map(([id, label]) => ({ id, label }))
    .sort((a, b) => a.label.localeCompare(b.label));

  // Phones: the two searches share a row, so each shows a short placeholder and, while empty and in use,
  // the full one in its dropdown.
  const fullHint = input.placeholder;
  const fitHint = () => { input.placeholder = isPhone() ? shortHint : fullHint; };
  fitHint();
  PHONE_MQ.addEventListener("change", fitHint);

  function showDropdown(query) {
    const q = query.trim().toLowerCase();
    if (!q) {
      dropdown.innerHTML = isPhone() ? `<div class="seeds-dropdown-hint">${fullHint}</div>` : "";
      dropdown.style.display = isPhone() && document.activeElement === input ? "" : "none";
      return;
    }
    const active = getActive();
    const matches = allEntries.filter(e =>
      !active.some(f => f.id === e.id) &&
      e.label.toLowerCase().includes(q)
    ).slice(0, 12);

    if (!matches.length) { dropdown.style.display = "none"; return; }

    dropdown.innerHTML = matches.map(e =>
      `<div class="seeds-dropdown-item" data-id="${e.id}">${e.label}</div>`
    ).join("");
    dropdown.style.display = "";

    dropdown.querySelectorAll(".seeds-dropdown-item").forEach(item => {
      item.addEventListener("mousedown", e => {
        e.preventDefault();
        onPick(item.dataset.id, labelMap[item.dataset.id]);
        input.value = "";
        dropdown.style.display = "none";
      });
    });
  }

  input.addEventListener("input", () => showDropdown(input.value));
  input.addEventListener("focus", () => showDropdown(input.value));
  input.addEventListener("blur",  () => setTimeout(() => { dropdown.style.display = "none"; }, 150));
}

// ---- Card filter chips ----

function renderCardChips() {
  const container = document.getElementById("seeds-card-filters");
  container.innerHTML = seedCardFilters.map((f, i) =>
    `<div class="seeds-chip">
      <span class="seeds-chip-label">${f.label}</span>
      <span class="seeds-chip-qty">
        <span class="seeds-chip-qty-label" title="Offers and direct event pickups">found</span>
        <button class="seeds-chip-adj" data-idx="${i}" data-field="minFound" data-delta="-1" ${f.minFound <= 1 ? "disabled" : ""}>−</button>
        <span class="seeds-chip-min">≥${f.minFound}</span>
        <button class="seeds-chip-adj" data-idx="${i}" data-field="minFound" data-delta="1">+</button>
      </span>
      <span class="seeds-chip-qty">
        <span class="seeds-chip-qty-label">took</span>
        <button class="seeds-chip-adj" data-idx="${i}" data-field="minTook" data-delta="-1" ${f.minTook <= 0 ? "disabled" : ""}>−</button>
        <span class="seeds-chip-min">${f.minTook > 0 ? "≥" + f.minTook : "any"}</span>
        <button class="seeds-chip-adj" data-idx="${i}" data-field="minTook" data-delta="1">+</button>
      </span>
      <button class="seeds-chip-remove" data-idx="${i}">×</button>
    </div>`
  ).join("");

  container.querySelectorAll(".seeds-chip-adj").forEach(btn => {
    btn.addEventListener("click", e => {
      const idx   = +e.target.dataset.idx;
      const field = e.target.dataset.field;
      const floor = field === "minFound" ? 1 : 0;
      seedCardFilters[idx][field] = Math.max(floor, seedCardFilters[idx][field] + +e.target.dataset.delta);
      renderCardChips();
      renderSeeds();
    });
  });
  container.querySelectorAll(".seeds-chip-remove").forEach(btn => {
    btn.addEventListener("click", e => {
      seedCardFilters.splice(+e.target.dataset.idx, 1);
      renderCardChips();
      renderSeeds();
    });
  });
}

function renderRelicChips() {
  const container = document.getElementById("seeds-relic-filters");
  container.innerHTML = seedRelicFilters.map((f, i) =>
    `<div class="seeds-chip">
      <span class="seeds-chip-label">${f.label}</span>
      <button class="seeds-chip-remove" data-idx="${i}">×</button>
    </div>`
  ).join("");

  container.querySelectorAll(".seeds-chip-remove").forEach(btn => {
    btn.addEventListener("click", e => {
      seedRelicFilters.splice(+e.target.dataset.idx, 1);
      renderRelicChips();
      renderSeeds();
    });
  });
}

// ---- Wire up typeaheads ----

buildTypeahead(
  "seeds-card-input", "seeds-card-dropdown", "Search cards…",
  DATA.cardLabels,
  () => seedCardFilters,
  (id, label) => {
    seedCardFilters.push({ id, label, minFound: 1, minTook: 0 });
    renderCardChips();
    renderSeeds();
  }
);

buildTypeahead(
  "seeds-relic-input", "seeds-relic-dropdown", "Search relics…",
  DATA.relicLabels,
  () => seedRelicFilters,
  (id, label) => {
    seedRelicFilters.push({ id, label });
    renderRelicChips();
    renderSeeds();
  }
);

["you", "all"].forEach(scope => {
  document.getElementById(`seeds-scope-${scope}`).addEventListener("click", () => {
    seedScope = scope;
    seedRowLimit = SEED_PAGE_SIZE;
    renderSeeds();
  });
});

function seedsPageFiltered() {
  return seedCardFilters.length + seedRelicFilters.length > 0;
}

function clearSeedsPageFilters() {
  seedCardFilters  = [];
  seedRelicFilters = [];
  renderCardChips();
  renderRelicChips();
}

document.getElementById("seeds-clear-btn").addEventListener("click", () => {
  clearSeedsPageFilters();
  renderSeeds();
});

// ---- Results table ----

function seedCardLocs(run, id) {
  const offers = run.cardsOffered?.[id] || [];
  const gains = run.eventCardsGained?.[id] || [];
  return [...offers, ...gains.map(loc => ({ ...loc, granted: true }))].sort((a, b) => a.floor - b.floor);
}

function renderSeeds() {
  // Deduplicate after filtering so date/build/ascension filters are respected
  // before picking the representative run for each seed+character pair.
  const everyone = seedScope === "all";
  if (everyone) loadSeedOthers();
  const pool = everyone && seedOthers
    ? [...filterRuns(), ...seedOthers.filter(r => runPassesFilters(r, true))]
    : filterRuns();
  const seedRuns = dedupSeedRuns(pool.filter(r => r.seed));
  const filtered = seedRuns.filter(run => {
    const relics  = run.relicsOffered || {};
    if (!seedCardFilters.every(f => {
      const locs = seedCardLocs(run, f.id);
      if (locs.length < f.minFound) return false;
      if (f.minTook > 0 && locs.filter(l => l.picked).length < f.minTook) return false;
      return true;
    })) return false;
    if (!seedRelicFilters.every(f => (relics[f.id]  || []).length >= 1))     return false;
    return true;
  });

  // Sort
  const sortFns = {
    seed:  (a, b) => a.seed.localeCompare(b.seed),
    char:  (a, b) => a.char.localeCompare(b.char),
    player: (a, b) => (a.name || "").localeCompare(b.name || ""),
    won:   (a, b) => (a.won === b.won ? 0 : a.won ? -1 : 1),
    date:  (a, b) => a.ts - b.ts,
  };
  const sortFn = sortFns[seedSortCol] || sortFns.date;
  filtered.sort((a, b) => seedSortAsc ? sortFn(a, b) : sortFn(b, a));

  const hasFilters = seedCardFilters.length > 0 || seedRelicFilters.length > 0;

  // The matched items column can only say something once
  // something has been searched for. Until then it was a blank ~40% of the
  // table while the four columns with data were squeezed into the left half.
  const seedsTable = document.getElementById("seeds-table");
  if (seedsTable) seedsTable.classList.toggle("no-search", !hasFilters);

  // Live count moves off the heading into its hover tooltip so the h2 reads
  // as a clean noun phrase like every other page heading.
  const seedsCaption = document.getElementById("seeds-caption");
  if (seedsCaption) {
    const n = filtered.length;
    const seeds = `${n} seed${n === 1 ? "" : "s"}`;
    // With nothing searched for there is no match to describe, so say what the
    // list actually is instead of describing a search that never happened.
    const whose = everyone ? "any player's run" : "run";
    seedsCaption.textContent = (hasFilters
      ? `${seeds} whose ${whose} matches every card and relic you searched for.`
      : `All ${seeds} in the current date, build and ascension filters — search for a card or relic above to narrow them.`)
      + (everyone && seedOthers === false ? " Loading other players' seeds…" : "");
  }
  document.getElementById("seeds-scope").hidden = !seedOwnSlug;
  document.getElementById("seeds-scope-you").classList.toggle("active", !everyone);
  document.getElementById("seeds-scope-all").classList.toggle("active", everyone);
  mirrorFavSelects(document.getElementById("seeds-scope-select"),
    [["Seeds population", seedOwnSlug ? document.querySelectorAll("#seeds-scope button") : []]]);
  const cols = 6;

  // Render sortable headers
  const arrow = col => col === seedSortCol ? (seedSortAsc ? " ▲" : " ▼") : "";
  const thStyle = col => `cursor:pointer;user-select:none;white-space:nowrap`;
  const sortAttr = col => col === seedSortCol ? ` aria-sort="${seedSortAsc ? "ascending" : "descending"}"` : "";
  document.getElementById("seeds-thead-row").innerHTML = `
    <th style="text-align:left;${thStyle("seed")}"    data-col="seed"${sortAttr("seed")} tabindex="0">Seed${arrow("seed")}</th>
    <th style="text-align:left;${thStyle("char")}"    data-col="char"${sortAttr("char")} tabindex="0">Character${arrow("char")}</th>
    <th style="text-align:center;${thStyle("won")}"   data-col="won"${sortAttr("won")} tabindex="0">Win${arrow("won")}</th>
    <th style="text-align:left;${thStyle("date")}"    data-col="date"${sortAttr("date")} tabindex="0">Date${arrow("date")}</th>
    <th class="seed-player" style="text-align:left;${thStyle("player")}" data-col="player"${sortAttr("player")} tabindex="0">Player${arrow("player")}</th>
    <th style="text-align:left">Matched Cards / Relics</th>
  `;
  document.getElementById("seeds-thead-row").querySelectorAll("th[data-col]").forEach(th => {
    th.addEventListener("click", () => {
      if (seedSortCol === th.dataset.col) seedSortAsc = !seedSortAsc;
      else { seedSortCol = th.dataset.col; seedSortAsc = false; }
      renderSeeds();
    });
    bindEnterSpace(th);
  });

  const tbody = document.getElementById("seeds-tbody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="${cols}" style="text-align:center;color:var(--text-dim);padding:1.5rem">No matching seeds ${emptyClearButtonHtml("seeds")}</td></tr>`;
    return;
  }

  const charColor = run => charColor(run.char);
  const fmt = ts => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });

  _seedDetailRuns = filtered;

  tbody.onclick = e => {
    if (e.target.closest("a")) return;
    const seedEl = e.target.closest(".seed-id");
    if (seedEl) { copySeed(seedEl.dataset.seed, seedEl); return; }
    const row = e.target.closest("tr.seed-row");
    if (row) toggleSeedDetail(row);
  };
  // Keyboard parity: the expandable rows and copyable seed ids are click-only;
  // make Enter/Space on the focused row/seed activate the same action.
  tbody.onkeydown = e => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const seedEl = e.target.closest(".seed-id");
    const row = e.target.closest("tr.seed-row");
    if (!seedEl && !row) return;
    e.preventDefault();
    if (seedEl) { copySeed(seedEl.dataset.seed, seedEl); return; }
    toggleSeedDetail(row);
  };

  const visibleRows = filtered.slice(0, seedRowLimit);
  const moreRow = filtered.length > seedRowLimit
    ? `<tr><td colspan="${cols}" style="text-align:center;padding:0.6rem">
        <button class="seed-show-more" id="seeds-show-more">Show ${Math.min(SEED_PAGE_SIZE, filtered.length - seedRowLimit)} more</button>
        <button class="seed-show-more" id="seeds-show-all">Show all ${filtered.length}</button>
       </td></tr>`
    : "";

  tbody.innerHTML = visibleRows.map((run, i) => {
    const wonDot = `<span style="color:${run.won ? "#e0e0e0" : "var(--text-dim)"}">${run.won ? "Win" : "Loss"}</span>`;

    let matchSummary = "";
    if (hasFilters) {
      const cardParts = seedCardFilters.map(f => {
        const locs    = seedCardLocs(run, f.id);
        const badges  = locs.map(locBadge).join("");
        return `<div class="seed-match-row"><span style="color:#9ecfff;font-weight:600">${f.label}</span><span class="seed-loc-badges">${badges}</span></div>`;
      });
      const relicParts = seedRelicFilters.map(f => {
        const locs    = (run.relicsOffered || {})[f.id] || [];
        const badges  = locs.map(locBadge).join("");
        return `<div class="seed-match-row"><span style="color:#c49fe8;font-weight:600">${f.label}</span><span class="seed-loc-badges">${badges}</span></div>`;
      });
      matchSummary = [...cardParts, ...relicParts].join("");
    }

    return `<tr class="seed-row" data-idx="${i}" style="cursor:pointer" tabindex="0">
      <td style="padding:0.4rem 0.75rem;font-family:monospace;white-space:nowrap">
        <span class="seed-expand-arrow" style="color:var(--text-dim);font-size:var(--fs-xs);margin-right:0.4rem">▶</span><span class="seed-id" role="button" tabindex="0" aria-label="Copy seed ${run.seed}" style="cursor:pointer" data-tip="Click to copy" data-seed="${run.seed}">${run.seed}</span>
      </td>
      <td style="padding:0.4rem 0.75rem;white-space:nowrap">
        ${charLabelHtml(run.char)}
      </td>
      <td style="padding:0.4rem 0.75rem;text-align:center">${wonDot}</td>
      <td style="padding:0.4rem 0.75rem;white-space:nowrap;font-size:var(--fs-sm)"><a class="seed-run-link" href="${seedRunHref(run)}" data-tip="Open this run" style="color:var(--text-dim)">${fmt(run.ts)}</a></td>
      <td class="seed-player${run.slug ? "" : " seed-player-you"}" style="padding:0.4rem 0.75rem;white-space:nowrap;font-size:var(--fs-sm)">${run.slug
        ? `<a href="/u/${encodeURIComponent(run.slug)}" style="color:var(--text)">${escapeHtml(run.name || run.slug)}</a>`
        : `<span style="color:var(--text-dim)">You</span>`}</td>
      <td style="padding:0.4rem 0.75rem;font-size:var(--fs-sm)">${matchSummary}</td>
    </tr>`;
  }).join("") + moreRow;

  const moreBtn = document.getElementById("seeds-show-more");
  if (moreBtn) moreBtn.addEventListener("click", () => { seedRowLimit += SEED_PAGE_SIZE; renderSeeds(); });
  const allBtn = document.getElementById("seeds-show-all");
  if (allBtn) allBtn.addEventListener("click", () => { seedRowLimit = Infinity; renderSeeds(); });

  // Wide screens: the pane beside the table starts on the top seed.
  document.getElementById("seeds-preview").innerHTML = "";
  previewSeed(tbody.querySelector("tr.seed-row"));
}

let _seedDetailRuns = [];

// The run's own detail view: the same #detail/<ts> link the run list copies,
// followed by the hashchange handler; another player's run opens on their page.
function seedRunHref(run) {
  return run.slug
    ? `/u/${encodeURIComponent(run.slug)}#detail/${run.ts}`
    : `#detail/${run.ts}`;
}

// The deck and relics of the picked seed beside the table, on screens wide
// enough to have the room (the same width as .seeds-preview in
// dashboard.css). Returns false when the pane is not showing, so a click falls
// back to opening the detail under the row.
const SEEDS_PREVIEW_MQ = "(min-width: 1100px)";
function previewSeed(row) {
  if (!row || !window.matchMedia(SEEDS_PREVIEW_MQ).matches) return false;
  const run = _seedDetailRuns[+row.dataset.idx];
  if (!run) return false;
  document.querySelectorAll(".seed-detail-row").forEach(r => r.remove());
  document.querySelectorAll("#seeds-tbody tr.seed-current").forEach(r => r.classList.remove("seed-current"));
  row.classList.add("seed-current");
  document.getElementById("seeds-preview").innerHTML = renderSeedDetail(run);
  return true;
}

function toggleSeedDetail(row) {
  if (previewSeed(row)) return;
  const next = row.nextElementSibling;
  if (next && next.classList.contains("seed-detail-row")) {
    next.remove();
    row.querySelector(".seed-expand-arrow").textContent = "▶";
    return;
  }
  // Close any other open detail rows
  document.querySelectorAll(".seed-detail-row").forEach(r => r.remove());
  document.querySelectorAll(".seed-expand-arrow").forEach(a => a.textContent = "▶");

  const idx  = +row.dataset.idx;
  const run  = _seedDetailRuns[idx];
  if (!run) return;

  row.querySelector(".seed-expand-arrow").textContent = "▼";

  const detail = document.createElement("tr");
  detail.className = "seed-detail-row";
  detail.innerHTML = `<td colspan="${row.children.length}" style="padding:0;background:#1b1c1f;border-bottom:2px solid #3f4147">${renderSeedDetail(run)}</td>`;
  row.after(detail);
}

// Another player's run has no deck until its month file is fetched; the panel
// says so and fills itself in when it arrives.
function renderSeedDetail(run) {
  if (!run.slug || run.finalDeck) return renderSeedDetailBody(run);
  const marker = `${run.slug}|${run.ts}`;
  loadOtherRunDeck(run).then(() => {
    document.querySelectorAll(".seed-detail-loading").forEach(el => {
      if (el.dataset.run === marker) el.outerHTML = renderSeedDetailBody(run);
    });
  });
  return `<div class="seed-detail-panel seed-detail-loading" data-run="${marker}" style="color:var(--text-dim)">Loading…</div>`;
}

function renderSeedDetailBody(run) {
  const cards  = dedupeCardCounts(run.finalDeck || []);
  const relics = run.finalRelics || [];

  const groupsHtml = renderCardGroupsHtml(cards);
  const relicHtml  = renderRelicTiles(relics);

  return `<div class="seed-detail-panel">
    <div class="seed-detail-section">
      <div class="seed-detail-label">Final deck — ${cards.length} unique, ${(run.finalDeck||[]).length} total</div>
      <div class="seed-detail-cards">${groupsHtml || "<span style='color:var(--text-dim)'>—</span>"}</div>
    </div>
    <div class="seed-detail-section">
      <div class="seed-detail-label">Relics — ${relics.length}</div>
      <div class="deck-relic-list">${relicHtml || "<span style='color:var(--text-dim)'>—</span>"}</div>
    </div>
  </div>`;
}

function copySeed(seed, el) {
  navigator.clipboard.writeText(seed).then(() => {
    const orig = el.textContent;
    el.textContent = "Copied!";
    el.style.color = COLORS.win;
    setTimeout(() => { el.textContent = orig; el.style.color = ""; }, 1200);
  });
}


