// =========================================================================
// Boot script — builds window.DATA for a /u/<slug> profile, then loads
// the dashboard bundle (/app.js). On the root page it shows the player
// finder instead.
//
// The dashboard JS (js/*.js in the repo, concatenated to /app.js at deploy
// time, bar the few in build_site.py's SHARED_JS, which every page loads
// ahead of this file) is a classic script whose top-level code reads a global DATA the
// instant it loads — see js/data.js's header comment. run.py used to build
// that object in Python (build_html()) and inline it straight into the
// page; now that the site is static, this file rebuilds the exact same
// shape in the browser from these fetches:
//   - /builds.json         — which catalog draws a run of each game build (tools/game_builds.py)
//   - /catalog.json        — the game-data catalog (cards/relics/encounters/
//                             images), the same for every profile.
//   - /users/<slug>.json.gz — this profile's summary: display name and the
//                             ts of every run, by month ("YYYY-MM").
//   - /users/<slug>/<YYYY-MM>.json.gz — one per month, fetched in parallel:
//                             that month's parsed runs (parse_run() output,
//                             sorted by ts).
// All served gzip-encoded — fetch()/Response decode that transparently.
// Slugs are the player's Steam name reduced to a-z0-9, plus "-2", "-3", ...
// when a name is already taken (the ingest Lambda hands them out).
//
// Classic script (no type=module) wrapped in an IIFE so the only thing it
// leaves behind on window is DATA itself, exactly like the code it's
// replacing.
// =========================================================================
(function () {
  // A marked test visit (?test=a|b|c, site/speed.js reports it). b: no shadows (dashboard.css). c: the run
  // page without its maps and floor charts (js/run-detail.js).
  const test = new URLSearchParams(location.search).getAll("test");
  if (test.length === 1 && /^[abc]$/.test(test[0])) document.documentElement.dataset.test = test[0];

  // ---- Porting run.py's string helpers -----------------------------------
  //
  // strip_prefix/fmt_card/fmt_relic/fmt_encounter and Python's str.title()
  // have to match run.py byte-for-byte, since encLabels/cardLabels/
  // relicLabels are the fallback shown whenever the catalog has no title
  // for an id (see the precedence loop below).

  // value.removeprefix(prefix) if value else "" — only strips the prefix
  // when it's actually there; an empty/falsy value becomes "".
  function stripPrefix(value, prefix) {
    if (!value) return "";
    return value.startsWith(prefix) ? value.slice(prefix.length) : value;
  }

  function fmtCard(cardId) {
    return titleCaseId(stripPrefix(cardId, "CARD."));
  }
  function fmtRelic(relicId) {
    return titleCaseId(stripPrefix(relicId, "RELIC."));
  }
  function fmtEncounter(encId) {
    return titleCaseId(stripPrefix(encId, "ENCOUNTER."));
  }

  // ---- Porting run.py's build_sort_key ------------------------------------
  //
  // build_sort_key(build) -> (1, nums) if any dot-part is all-digit, else
  // (0,). sorted(..., key=build_sort_key, reverse=True): numeric builds
  // first (highest version first), non-numeric builds (e.g. "UNKNOWN")
  // last, in original relative order — reverse=True in Python sorts
  // stably, it doesn't literally reverse the whole list, so ties keep
  // their original order rather than swapping.

  // "".lstrip("v") strips every leading 'v', not just one.
  function lstripV(s) {
    let i = 0;
    while (i < s.length && s[i] === "v") i++;
    return s.slice(i);
  }

  function buildSortKey(build) {
    const parts = lstripV(build).split(".");
    const nums = [];
    for (const p of parts) {
      if (/^[0-9]+$/.test(p)) nums.push(parseInt(p, 10));
    }
    return nums.length ? { flag: 1, nums } : { flag: 0, nums: [] };
  }

  // Ascending comparison of two build_sort_key() results, matching Python
  // tuple comparison: compare flag first, then the nums list element by
  // element (a shorter list that's a prefix of the other is "less").
  function cmpBuildKeyAsc(ka, kb) {
    if (ka.flag !== kb.flag) return ka.flag - kb.flag;
    if (ka.flag === 0) return 0; // both (0,) — equal, tuple has no 2nd element
    const len = Math.max(ka.nums.length, kb.nums.length);
    for (let i = 0; i < len; i++) {
      const x = ka.nums[i], y = kb.nums[i];
      if (x === undefined || y === undefined) return ka.nums.length - kb.nums.length;
      if (x !== y) return x - y;
    }
    return 0;
  }

  // Descending order (reverse=True), built by swapping the comparator's
  // arguments rather than negating the result — that keeps ties returning
  // exactly 0, so JS's stable sort leaves tied builds in their original
  // relative order, same as Python's reverse=True.
  function cmpBuildDesc(a, b) {
    return cmpBuildKeyAsc(buildSortKey(b), buildSortKey(a));
  }

  function deriveBuilds(runs) {
    const seen = new Set();
    const order = [];
    for (const run of runs) {
      if (!seen.has(run.build)) {
        seen.add(run.build);
        order.push(run.build);
      }
    }
    return order.sort(cmpBuildDesc);
  }

  // ---- Rebuilding the rest of build_html()'s derived fields ---------------

  // Every character the game has, with or without runs, so a new one (or one the
  // player hasn't tried) shows with zero history; a modded character appears by its runs.
  function deriveCharacters(catalog, runs) {
    // A run with no character (an empty or missing `char`) belongs to no one's tracker card or chart:
    // it stays in the run list, but must not add a nameless character or break the Overview.
    return [...new Set([...Object.keys(catalog.charColorMap), ...runs.map(r => r.char)])].filter(Boolean).sort();
  }

  function deriveAscensions(runs) {
    return [...new Set(runs.map(r => r.asc))].sort((a, b) => a - b);
  }

  // Same precedence as build_html(): per-run encounter/card/relic ids seen
  // in fights/cardsOffered/relicsOffered get labelled first (catalog title
  // if there is one, else the fmt_* fallback); then every catalog entry
  // that has a title gets set as a fallback default too, so tooltips can
  // name cards/relics this player was never offered (e.g. ones skipped or
  // removed, which never show up in cardsOffered).
  function deriveLabels(runs, cardData, relicData) {
    const encLabels = {};
    const cardLabels = {};
    const relicLabels = {};

    for (const run of runs) {
      for (const fight of run.fights || []) {
        const enc = fight.enc;
        if (enc && !(enc in encLabels)) encLabels[enc] = fmtEncounter(enc);
      }
      for (const cid of Object.keys(run.cardsOffered || {})) {
        if (cid && !(cid in cardLabels)) {
          const meta = cardData[cid];
          cardLabels[cid] = (meta && meta.title) || fmtCard(cid);
        }
      }
      for (const rid of Object.keys(run.relicsOffered || {})) {
        if (rid && !(rid in relicLabels)) {
          const meta = relicData[rid];
          relicLabels[rid] = (meta && meta.title) || fmtRelic(rid);
        }
      }
    }

    for (const [cid, meta] of Object.entries(cardData)) {
      if (meta.title && !(cid in cardLabels)) cardLabels[cid] = meta.title;
    }
    for (const [rid, meta] of Object.entries(relicData)) {
      if (meta.title && !(rid in relicLabels)) relicLabels[rid] = meta.title;
    }

    return { encLabels, cardLabels, relicLabels };
  }

  // Builds the exact DATA shape build_html() embeds, key order included
  // (it has no functional effect, but matches the Python dict literal so
  // the two are easy to diff against each other).
  function buildData(catalog, runs) {
    const characters = deriveCharacters(catalog, runs);
    const ascensions = deriveAscensions(runs);
    const builds = deriveBuilds(runs);
    const charColors = characters.map(c => catalog.charColorMap[c] || CHAR_FALLBACK_COLOR);
    const { encLabels, cardLabels, relicLabels } =
      deriveLabels(runs, catalog.cardData, catalog.relicData);

    return {
      characters,
      charColors,
      ascensions,
      builds,
      encLabels,
      encGroups: catalog.encGroups,
      cardLabels,
      relicLabels,
      cardImages: catalog.cardImages,
      cardImageOverrides: catalog.cardImageOverrides,
      cardData: catalog.cardData,
      gameBuild: catalog.gameBuild,
      cardChar: catalog.cardChar,
      cardCoop: catalog.cardCoop || [],
      cardVariants: catalog.cardVariants,
      cardLastChange: catalog.cardLastChange || {},
      measuredRuns: catalog.measuredRuns,
      runRecords: catalog.runRecords,
      badgeCatalog: catalog.badgeCatalog || {},
      fightDemand: catalog.fightDemand,
      synergy: catalog.synergy,
      archetypes: catalog.archetypes,
      relicData: catalog.relicData,
      shopPrices: catalog.shopPrices,
      potionData: catalog.potionData,
      enchantmentData: catalog.enchantmentData,
      eventCatalog: catalog.eventCatalog || {},
      nodeIcons: catalog.nodeIcons,
      encounterArt: catalog.encounterArt,
      monsterLabels: catalog.monsterLabels || {},
      encMonsters: catalog.encMonsters || {},
      encSlots: catalog.encSlots || {},
      cardFinal: catalog.cardFinal,
      energyIcons: catalog.energyIcons,
      statIcons: catalog.statIcons,
      charIcons: catalog.charIcons,
      mapArt: catalog.mapArt,
      thumbRoots: catalog.thumbRoots,
      runsData: runs,
    };
  }

  // ---- No-profile / error fallback ----------------------------------------
  //
  // Whenever we're not going to load /app.js (no user in the URL, or a
  // fetch didn't work out), the filter bar and page tabs are dead UI —
  // they're wired up by app.js, which never runs in these cases — so they
  // get hidden along with swapping in a short explanation. textContent
  // only: nothing here is ever built from interpolated HTML.
  function showFallback(message) {
    releaseProfileLayout();
    const main = document.getElementById("main-content");
    if (main) {
      main.textContent = "";
      const p = document.createElement("p");
      p.textContent = message;
      main.appendChild(p);
    }
    const filterBar = document.getElementById("shared-filter-bar");
    if (filterBar) filterBar.style.display = "none";
    document.querySelectorAll(".page-tabs").forEach(el => { el.style.display = "none"; });
  }

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const c of children || []) node.append(c);
    return node;
  }

  // ---- The player list -------------------------------------------------------
  //
  // /users/_index.json.gz lists every profile as {slug, name, runs, updated, ...}
  // (no Steam IDs), small enough to search in the browser: the Players page and
  // the OP runs page search it, and the root page's recent uploads read it.
  // Search ignores case and accents.
  const fold = t => String(t).toLowerCase().normalize("NFKD").replace(/\p{M}/gu, "");

  // "updated" is epoch seconds, stamped by the ingest Lambda when it takes an
  // upload (infra/lambda/ingest/handler.py), so it dates the upload, not the
  // run. The short form keeps a search row to one line on a phone, where it
  // shares that line with the name and the run count.
  const whenLabel = (ts, long) => !ts ? "" : new Date(ts * 1000).toLocaleDateString(undefined,
    long ? { day: "numeric", month: "short", year: "numeric" }
         : { day: "numeric", month: "short" });

  // One fetch per page load. The Players page wants this list, the root page's
  // "Players" card wants it, and a profile's run count comes from it -- sharing
  // one request is what keeps their numbers from disagreeing.
  let indexPromise = null;
  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch("/users/_index.json.gz", { cache: "no-cache" })
        .then(resp => (resp.ok ? resp.json() : null))
        .catch(() => null);
    }
    return indexPromise;
  }

  // One request each per page load, started as early as a page knows it will want them (the head preloads the
  // catalog; the root page starts its other files together). Each caller gets its own copy of the response, so
  // several can read the body.
  let catalogPromise = null;
  const fetchCatalog = () => (catalogPromise ||= fetch("/catalog.json")).then(r => r.clone());
  // The per-build game data index (tools/game_builds.py): which catalog draws a run of each build, and which
  // builds are beta. null when it would not load, and the page then draws every run with the catalog above.
  let buildsPromise = null;
  const fetchBuildsIndex = () => (buildsPromise ||= fetch("/builds.json").then(r => (r.ok ? r.json() : null)).catch(() => null));
  // The game versions confirmed so far (users/_versions.json.gz, written by the ingest Lambda): a run stored
  // before its version was confirmed drops its Unverified tag by it. null when it would not load, and a run then keeps
  // the status it was stored with.
  let confirmedPromise = null;
  const fetchConfirmedVersions = () => (confirmedPromise ||= fetch("/users/_versions.json.gz", { cache: "no-cache" })
    .then(r => (r.ok ? r.json() : null)).then(d => (d && Array.isArray(d.confirmed) ? d.confirmed : null)).catch(() => null));
  let statsPromise = null;
  const fetchStats = () => (statsPromise ||= fetch("/users/_stats.json.gz", { cache: "no-cache" })).then(r => r.clone());
  let showcasePromise = null;
  const fetchShowcase = () => (showcasePromise ||= fetch("/users/_showcase.json.gz", { cache: "no-cache" })).then(r => r.clone());
  let opRunsPromise = null;
  const fetchOpRuns = () => (opRunsPromise ||= fetch("/users/_op-runs.json.gz", { cache: "no-cache" })).then(r => r.clone());
  // The root page's files, requested together; the page then draws them in its own order.
  function startHomeFetches() {
    for (const start of [loadIndex, fetchCatalog, fetchStats, fetchShowcase, fetchOpRuns]) start().catch(() => {});
  }

  // The players, most recently active first, or null when the index wouldn't load.
  async function loadPlayers() {
    const index = await loadIndex();
    if (index === null) return null;
    return (index.players || []).sort((a, b) => (b.updated || 0) - (a.updated || 0));
  }

  // The bar's menu (About, Feedback and What's new behind the Menu button on narrow screens; on wide ones its
  // links are plain bar links and the button is hidden). Closes on a press outside, on Escape
  // (focus back to the button) and when a link in it is followed.
  function wireMoreMenu() {
    const wrap = document.querySelector(".site-more");
    const btn = wrap?.querySelector(".site-more-btn");
    if (!btn) return;
    const setOpen = open => { wrap.classList.toggle("open", open); btn.setAttribute("aria-expanded", String(open)); };
    btn.addEventListener("click", () => setOpen(!wrap.classList.contains("open")));
    document.addEventListener("pointerdown", e => { if (!wrap.contains(e.target)) setOpen(false); });
    wrap.addEventListener("keydown", e => {
      if (e.key === "Escape" && wrap.classList.contains("open")) { setOpen(false); btn.focus(); }
    });
    wrap.addEventListener("click", e => { if (e.target.closest("a")) setOpen(false); });
  }



  // ---- Players roster (/players) ---------------------------------------------
  //
  // Every figure comes from the public player list (users/_index.json.gz): the
  // ingest Lambda keeps wins, a10, low, dread, last and chars on each entry (see
  // the storage notes in infra/lambda/ingest/handler.py). The OP tile counts a
  // player's rows in users/_op-runs.json.gz, fetched once.
  // The six characters, in the order every card shows them.
  const ROSTER_CHARS = ["IRONCLAD", "SILENT", "DEFECT", "NECROBINDER", "REGENT", "FOOL"];

  // The index entry as the card and filters read it: chars is {character: [highest
  // ascension won in standard mode or null, 1 if a Dread run was won]}.
  function rosterEntry(p) {
    const out = { slug: p.slug, name: p.name || p.slug, runs: p.runs || 0, wins: p.wins || 0, a10: p.a10 || 0,
                  low: p.low,  // Standard-mode wins below A10; undefined on an entry the ingest Lambda hasn't refilled yet
                  dreadWins: p.dread || 0, newest: p.last || 0, bestAsc: {}, dread: {}, played: {}, op: null };
    for (const [id, cell] of Object.entries(p.chars || {})) {
      const c = stripPrefix(id, "CHARACTER.");
      out.played[c] = true;
      if (cell && cell[0] !== null && cell[0] !== undefined) out.bestAsc[c] = cell[0];
      if (cell && cell[1]) out.dread[c] = true;
    }
    return out;
  }

  // The modes the OP runs page shows, and the Players OP tile counts, unless another mode is
  // picked there: the same two a profile opens on (js/update.js).
  const OP_DEFAULT_MODES = ["standard", "dread"];
  const opModeOf = r => r.mode || "standard";

  // OP wins per player in those modes, or null if the file isn't there.
  async function loadOpCounts() {
    try {
      const resp = await fetch("/users/_op-runs.json.gz", { cache: "no-cache" });
      if (!resp.ok) return null;
      const counts = {};
      for (const r of (await resp.json()).runs || []) {
        if (OP_DEFAULT_MODES.includes(opModeOf(r))) counts[r.slug] = (counts[r.slug] || 0) + 1;
      }
      return counts;
    } catch (e) {
      return null;
    }
  }

  // The four lit rungs of an OP rating (the markup keepBarsHtml draws on profile pages).
  const opBars = () => `<span class="keep-bars op" role="img" aria-label="OP">${
    [1, 2, 3, 4].map(n => `<i style="--rung:${n / 4}" class="lit"></i>`).join("")}</span>`;

  // A row of buttons, one pressed at a time: [value, children, tip?] each. Returns the group
  // element and mark(value), which presses one. Used by the Players roster and the OP runs page.
  // A row too wide for its box scrolls sideways: data-more names the edges with more behind them
  // (players.css fades those), and the pressed button is kept in view.
  function segmented(options, current, onPick) {
    const group = el("div", { className: "roster-seg", role: "group" });
    const buttons = options.map(([value, kids, tip]) => {
      const b = el("button", { type: "button", className: "roster-seg-btn" }, kids);
      if (tip) { b.setAttribute("data-tip", tip); b.setAttribute("aria-label", tip); }
      b.addEventListener("click", () => onPick(value));
      group.append(b);
      return [value, b];
    });
    // input: the visitor has touched the row; scrolled: and it moved, so a resize leaves it where they put it.
    let pressed, input = false, scrolled = false, placed = 0;
    const cue = () => {
      const more = [];
      if (group.scrollLeft > 1) more.push("start");
      if (group.scrollLeft + group.clientWidth < group.scrollWidth - 1) more.push("end");
      const value = more.join(" ");
      if (group.dataset.more !== value) group.dataset.more = value;
      // A row that fits has no position of the visitor's to keep: the next overflow shows the pressed button again.
      if (group.clientWidth && group.scrollWidth <= group.clientWidth) input = scrolled = false;
    };
    // Centres the pressed button when an edge or its fade cuts it off. Sets scrollLeft only, so the page never moves.
    const reveal = () => {
      const b = group.querySelector("[aria-pressed='true']");
      if (b && group.clientWidth && group.scrollWidth > group.clientWidth) {
        const box = group.getBoundingClientRect(), r = b.getBoundingClientRect();
        const left = r.left - box.left - group.clientLeft, right = left + r.width;
        const max = group.scrollWidth - group.clientWidth;
        if (left < (group.scrollLeft > 1 ? 40 : 0) - 1 || right > group.clientWidth - (group.scrollLeft < max - 1 ? 40 : 0) + 1) {
          group.scrollLeft += left - (group.clientWidth - r.width) / 2;
          placed = group.scrollLeft;
        }
      }
      cue();
    };
    const settle = () => (scrolled ? cue() : reveal());
    for (const type of ["pointerdown", "touchstart", "wheel"]) {
      group.addEventListener(type, () => { input = true; }, { passive: true });
    }
    group.addEventListener("scroll", () => {
      if (input && Math.abs(group.scrollLeft - placed) > 1) scrolled = true;
      cue();
    }, { passive: true });
    // Both die with the group, so a rebuilt control leaves nothing behind.
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(settle).observe(group);
    if (document.fonts) document.fonts.ready.then(settle);
    const mark = value => {
      buttons.forEach(([v, b]) => b.setAttribute("aria-pressed", String(v === value)));
      if (value !== pressed) input = scrolled = false;
      pressed = value;
      settle();
    };
    mark(current);
    return { group, mark };
  }

  // The "Clear filters" button of a filtered list, hidden until a filter is set.
  function clearButton(onClick) {
    const button = el("button", { type: "button", className: "toggle-btn", textContent: "Clear filters", hidden: true });
    button.addEventListener("click", onClick);
    return button;
  }

  const ROSTER_PAGE = 25;  // Players page cards per page
  async function placeRoster(host) {
    if (!host) return;
    const [index, catalog, opCounts] = await Promise.all([
      loadIndex(),
      fetchCatalog().then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      loadOpCounts(),
    ]);
    const players = (index && index.players) || [];
    if (!players.length) return !!index;
    const started = performance.now();
    const charIcons = catalog.charIcons || {};
    const charName = c => titleCaseId(stripPrefix(c || "", "CHARACTER."));

    const entries = players.map(rosterEntry);
    for (const e of entries) e.op = opCounts ? (opCounts[e.slug] || 0) : null;
    window.rosterTiming = { ms: Math.round(performance.now() - started), players: entries.length };

    const cardFor = e => {
      const cells = ROSTER_CHARS.map(c => {
        const icon = (charIcons[c] || {}).icon;
        const best = e.bestAsc[c];
        const cell = el("span", { className: `rs-cell${best === undefined ? " none" : ""}`, title: charName(c) }, [
          el("span", { className: "rs-portrait" }, [
            ...(icon ? [el("img", { className: "rs-face", src: icon, alt: charName(c) })] : []),
          ]),
          el("span", { className: `rs-asc${best === 10 ? " top" : ""}`, textContent: best === undefined ? "–" : `A${best}` }),
          el("img", e.dread[c]
            ? { className: "rs-dreadmark lit", src: "/ui_icons/dread.png", alt: "Dread", title: "Dread" }
            : { className: "rs-dreadmark", src: "/ui_icons/dread.png", alt: "" }),
        ]);
        return cell;
      });
      const op = el("a", { className: "rs-tile rs-op", href: `/op-runs?player=${encodeURIComponent(e.slug)}` });
      op.innerHTML = `<span class="rs-big">${opBars()}<b>${e.op === null ? "–" : e.op}</b></span><span class="rs-label">OP runs</span>`;
      const wins = el("div", { className: "rs-tile" });
      wins.innerHTML = `<span class="rs-big"><b>${fmtInt(e.wins)}</b></span><span class="rs-label">All wins</span>`;
      const a10 = el("div", { className: "rs-tile" });
      a10.innerHTML = `<span class="rs-big"><b>${e.a10}</b></span><span class="rs-label">A10 wins</span>`;
      const dw = el("div", { className: "rs-tile" });
      dw.innerHTML = `<span class="rs-big"><b>${e.dreadWins}</b></span><span class="rs-label">Dread <img class="rs-label-gem detail-run-dread" src="/ui_icons/dread.png" width="64" height="64" alt=""> wins</span>`;
      return el("div", { className: "roster-card" }, [
        el("div", { className: "rs-name" }, [el("a", { className: "rs-cardlink", href: `/u/${e.slug}`, textContent: e.name })]),
        el("div", { className: "rs-strip" }, cells),
        el("div", { className: "rs-tiles" }, [wins, a10, dw, op]),
      ]);
    };

    const input = el("input", { type: "search", className: "finder-input", placeholder: "Search players",
                               autocomplete: "off", spellcheck: false });
    input.setAttribute("aria-label", "Search players");
    // One choice: who's active (Recent) or who's best (most Standard-mode wins below A10, most A10 wins, most Dread wins, most OP runs),
    // kept in the address (?sort=dread). Sorting, not filtering: everyone stays on the page.
    // OP runs is offered only when the OP counts loaded; Wins only when every index entry carries its count.
    const query = new URLSearchParams(location.search);
    const haveLow = entries.every(e => typeof e.low === "number");
    const SORTS = { recent: "Recent", ...(haveLow ? { low: "Wins" } : {}), a10: "A10 wins", dread: "Dread wins", ...(opCounts ? { op: "OP runs" } : {}) };
    let sortBy = SORTS[query.get("sort")] ? query.get("sort") : "recent";
    // Pages of ROSTER_PAGE cards, the page kept in the address (?page=2); a new search or sort goes back to the first.
    let page = Math.max(0, (parseInt(query.get("page"), 10) || 1) - 1);
    const sortSeg = segmented(Object.entries(SORTS).map(([v, label]) => [v, [label]]), sortBy,
                              v => { sortBy = v; page = 0; render(); });
    sortSeg.group.setAttribute("aria-label", "Sort");
    // Phones: the same choices as a select beside the search, in place of the buttons (players.css).
    sortSeg.group.classList.add("roster-sortseg");
    const sortSel = el("select", { className: "roster-sort roster-sortsel" },
      Object.entries(SORTS).map(([value, textContent]) => el("option", { value, textContent })));
    sortSel.setAttribute("aria-label", "Sort");
    sortSel.addEventListener("change", () => { sortBy = sortSel.value; page = 0; render(); });
    // Ties: Wins (Standard-mode wins below A10) go to more A10 wins, A10 wins go to more Dread wins, Dread wins and OP runs to more A10 wins, then the newest run.
    // Recent is the newest run, not the index's "updated": a profile rebuild re-stamps that.
    const order = {
      recent: (a, b) => b.newest - a.newest,
      low: (a, b) => b.low - a.low || b.a10 - a.a10 || b.newest - a.newest,
      a10: (a, b) => b.a10 - a.a10 || b.dreadWins - a.dreadWins || b.newest - a.newest,
      dread: (a, b) => b.dreadWins - a.dreadWins || b.a10 - a.a10 || b.newest - a.newest,
      op: (a, b) => b.op - a.op || b.a10 - a.a10 || b.newest - a.newest,
    };
    const grid = el("div", { className: "roster-grid" });
    const none = el("p", { className: "roster-none", textContent: "No players match.", hidden: true });
    none.setAttribute("role", "status");
    const noneClear = clearButton(() => { input.value = ""; page = 0; render(); });
    // The same pager as the OP runs board (.opb-pager, dashboard.css), and its words.
    const pager = el("nav", { className: "opb-pager list-pager", hidden: true });
    pager.setAttribute("aria-label", "Pages");
    const pagerHtml = (pages, total) => {
      const keep = new Set([0, pages - 1, page - 1, page, page + 1]);
      const nums = [];
      for (let i = 0; i < pages; i++) {
        if (keep.has(i)) nums.push(`<button type="button" class="opb-num" data-goto-page="${i}"${i === page ? ` aria-current="page"` : ""}>${i + 1}</button>`);
        else if (nums[nums.length - 1] !== "gap") nums.push("gap");
      }
      const step = (text, to) => `<button type="button" data-goto-page="${to}"${to < 0 || to >= pages ? " disabled" : ""}>${text}</button>`;
      const from = page * ROSTER_PAGE + 1, to = Math.min(total, (page + 1) * ROSTER_PAGE);
      return `${step("Prev", page - 1)}<span class="opb-nums">${nums.map(n => n === "gap" ? `<span class="opb-gap">…</span>` : n).join("")}</span>`
        + `${step("Next", page + 1)}<span class="opb-range">${from}–${to} of ${total}</span>`;
    };
    pager.addEventListener("click", e => {
      const go = e.target.closest("[data-goto-page]");
      if (!go || !pager.contains(go) || go.disabled) return;
      page = +go.dataset.gotoPage;
      render();
      if (grid.getBoundingClientRect().top < 0) host.scrollIntoView({ block: "start" });
    });
    const cards = new Map(entries.map(e => [e, cardFor(e)]));
    const render = () => {
      const q = fold(input.value.trim());
      const qSlug = q.replace(/[^a-z0-9]/g, "");
      const hits = entries.filter(e => !q || fold(e.name).includes(q) || (qSlug && e.slug.includes(qSlug)));
      hits.sort(order[sortBy]);
      const pages = Math.max(1, Math.ceil(hits.length / ROSTER_PAGE));
      page = Math.min(page, pages - 1);
      grid.textContent = "";
      hits.slice(page * ROSTER_PAGE, (page + 1) * ROSTER_PAGE).forEach(e => grid.append(cards.get(e)));
      none.hidden = hits.length > 0;
      noneClear.hidden = hits.length > 0 || !input.value;
      pager.hidden = pages < 2;
      pager.innerHTML = pages < 2 ? "" : pagerHtml(pages, hits.length);
      sortSeg.mark(sortBy);
      sortSel.value = sortBy;
      const next = new URLSearchParams(location.search);
      next.delete("level");  // the old filters (?level=a10&char=fool): dropped, the page opens on Recent
      next.delete("char");
      sortBy === "recent" ? next.delete("sort") : next.set("sort", sortBy);
      page ? next.set("page", String(page + 1)) : next.delete("page");
      const qs = next.toString();
      history.replaceState(null, "", location.pathname + (qs ? `?${qs}` : "") + location.hash);
    };
    window.rosterFilter = { count: () => grid.children.length };
    input.addEventListener("input", () => { page = 0; render(); });
    host.textContent = "";
    host.append(el("div", { className: "roster-controls" }, [input, sortSel, sortSeg.group]),
      // The pager's parent is the list alone: its sticky bar on a phone stays off the search and sort.
      el("div", {}, [grid, none, noneClear, pager]));
    render();
  }

  // ---- OP runs (/op-runs) ----------------------------------------------------
  //
  // Every OP win of every player: users/_op-runs.json.gz, built nightly by
  // infra/lambda/ingest/benchmark.py. The tiles, pager and sorts are the profile's OP board
  // (opBoardHtml in js/op-board.js), so the page loads the dashboard bundle (/app.js) with an
  // empty profile for its functions; this page adds the search and character controls.
  function loadBoardScript() {
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/app.js";
      script.onload = () => resolve();
      script.onerror = () => reject(new Error("no app"));
      document.body.appendChild(script);
    });
  }

  // The OP runs file's rows as the board's runs, each marked OP with its player attached, or null
  // if the bundle won't load. The dashboard's functions and the popouts (js/item-tips.js) read a
  // global DATA: a profile's with no runs. The bundle wires up the dashboard's elements as it
  // loads, so they have to exist: a hidden copy of the page's markup (dashboard).
  let opBoardRuns = null;
  async function loadOpBoardRuns(catalog, rows, dashboard) {
    if (opBoardRuns) return opBoardRuns;
    if (!window.DATA) window.DATA = buildData(catalog, []);
    document.body.append(el("div", { hidden: true, innerHTML: dashboard || "" }));
    // The bundle reports its Overview as a page view when it loads; this page isn't one.
    const noteView = window.noteView;
    window.noteView = () => {};
    const loaded = await loadBoardScript().then(() => true, () => false);
    window.noteView = noteView;
    if (!loaded) return null;
    const reading = keepRunReadings;
    opBoardRuns = rows.map(r => {
      const run = { char: r.char, asc: r.asc, ts: r.ts, build: r.build, mp: !!r.mp, mode: r.mode, won: true,
        finalDeck: r.deck.map(([id, upgrade, props]) => (props ? { id, upgrade, props } : { id, upgrade })),
        finalRelics: r.relics.map(id => ({ id })), records: r.rec || null, player: { slug: r.slug, name: r.name } };
      reading.set(run, { op: true, verdict: "ahead" });  // the file holds OP wins only
      return run;
    });
    return opBoardRuns;
  }

  // A tile in box acts as a link to its run on the player's profile: click, Enter or Space open it
  // here; with Ctrl, Cmd or Shift, or the middle button, it opens aside. The player's name is its own link.
  function openOpTiles(box) {
    const open = (tile, e) => {
      const href = tile => `/u/${encodeURIComponent(tile.dataset.slug)}#detail/${tile.dataset.ts}`;
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) window.open(href(tile), "_blank", "noopener");
      else location.assign(href(tile));
    };
    const tileOf = e => (e.target.closest("a") ? null : e.target.closest(".opb-tile"));
    box.addEventListener("click", e => { const tile = tileOf(e); if (tile) open(tile, e); });
    box.addEventListener("auxclick", e => { const tile = e.button === 1 && tileOf(e); if (tile) open(tile, e); });
    // Stops the middle button from starting autoscroll on a tile.
    box.addEventListener("mousedown", e => { if (e.button === 1 && tileOf(e)) e.preventDefault(); });
    box.addEventListener("keydown", e => {
      const tile = e.target.closest?.(".opb-tile");
      if (tile && e.target === tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); open(tile, e); }
    });
  }

  // ---- The scroll spot on Back -----------------------------------------------

  // The players and runs a page lists, in order.
  const listShown = () => [...document.querySelectorAll('#main-content a[href^="/u/"], #main-content .opb-tile')]
    .map(n => n.getAttribute("href") || `${n.dataset.slug}/${n.dataset.ts}`).join(" ");

  // Back to a page whose lists are drawn late: once they are in (drawn), return to the spot the
  // visitor left, only if the same list is shown (a search or switch starts over, so then: the top).
  // The spot is kept in the tab's storage, not history.state: WebKit drops an entry's state when the
  // next page rewrites its own address as it loads (/players and /op-runs do). Only Back and Forward
  // read it, so a link or bar click starts at the top.
  function keepScrollSpot(drawn) {
    const key = () => `spot:${location.pathname}${location.search}`;
    const read = () => { try { return JSON.parse(sessionStorage.getItem(key())); } catch { return null; } };
    const spot = performance.getEntriesByType("navigation")[0]?.type === "back_forward" ? read() : null;
    history.scrollRestoration = "manual";  // the browser's own would ignore which list is shown
    document.documentElement.dataset.scrollSpot = "tab";  // read by the intent check, which cannot go Back
    addEventListener("pagehide", () => {
      try { sessionStorage.setItem(key(), JSON.stringify({ y: scrollY, list: listShown() })); } catch { /* storage off: the top */ }
    });
    // A page the browser kept whole comes back with its list as it was.
    addEventListener("pageshow", e => { const kept = e.persisted && read(); if (kept) scrollTo(0, kept.y); });
    drawn.then(() => { if (spot && !scrollY && spot.list === listShown()) scrollTo(0, spot.y); });
  }

  async function placeOpRuns(host, dashboard) {
    if (!host) return;
    const [catalog, doc] = await Promise.all([
      fetchCatalog().then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      fetchOpRuns().then(r => (r.ok ? r.json() : null)).catch(() => null),
    ]);
    const rows = (doc && doc.runs) || [];
    if (!rows.length) return !!doc;
    const runs = await loadOpBoardRuns(catalog, rows, dashboard);
    if (!runs) return false;
    const charIcons = catalog.charIcons || {};
    const charName = c => titleCaseId(stripPrefix(c || "", "CHARACTER."));

    const query = new URLSearchParams(location.search);
    let selected = runs.some(r => r.player.slug === query.get("player")) ? query.get("player") : "";
    const charValues = ["any", ...ROSTER_CHARS.map(c => c.toLowerCase())];
    let char = charValues.includes(query.get("char")) ? query.get("char") : "any";
    const input = el("input", { type: "search", className: "finder-input", placeholder: "Search players",
                               autocomplete: "off", spellcheck: false });
    input.setAttribute("aria-label", "Search players");
    if (selected) input.value = runs.find(r => r.player.slug === selected).player.name;
    const charSeg = segmented([
      ["any", ["Any"]],
      ...ROSTER_CHARS.map(c => [c.toLowerCase(),
        [el("img", { src: (charIcons[c] || {}).icon || "", alt: "" })], charName(c)]),
    ], char, v => { char = v; state.page = 0; render(); });
    charSeg.group.classList.add("roster-chars");
    // Daily, Blitz and Custom runs stay out unless picked from the mode menu (?mode=daily). It
    // lists only the modes the file holds, under the names the profile's mode filter uses.
    const otherModes = ["daily", "blitz", "custom"].filter(m => runs.some(r => r.mode === m));
    let mode = otherModes.includes(query.get("mode")) ? query.get("mode") : "standard";
    const inMode = r => (mode === "standard" ? OP_DEFAULT_MODES.includes(opModeOf(r)) : r.mode === mode);
    // Solo or multiplayer runs (?players=solo), the profile filter's All / Solo / Multi. Shown
    // once the file holds a multiplayer run.
    const hasMulti = runs.some(r => r.mp);
    let party = hasMulti && ["solo", "multi"].includes(query.get("players")) ? query.get("players") : "all";
    const inParty = r => party === "all" || (party === "multi") === r.mp;
    const partySeg = segmented([["all", ["All"]], ["solo", ["Solo"]], ["multi", ["Multi"]]],
      party, v => { party = v; state.page = 0; render(); });
    partySeg.group.setAttribute("aria-label", "Players");

    const state = { char: "all", sort: "newest", page: 0, runs: [] };
    const board = el("div", { className: "chart-box" });
    const none = el("p", { className: "roster-none", textContent: "No players match.", hidden: true });
    none.setAttribute("role", "status");
    const render = () => {
      const q = fold(input.value.trim());
      const qSlug = q.replace(/[^a-z0-9]/g, "");
      const key = char === "any" ? "" : char.toUpperCase();
      const named = runs.filter(inMode).filter(inParty).filter(r => selected ? r.player.slug === selected
        : !q || fold(r.player.name).includes(q) || (qSlug && r.player.slug.includes(qSlug)));
      state.runs = named.filter(r => !key || r.char === key);
      const phone = window.matchMedia("(max-width: 700px)").matches;
      const html = opBoardHtml(state, { tabs: false, heading: false, sort: false,
        size: phone ? OP_BOARD_PAGE_PHONE : OP_BOARD_PAGE });
      board.innerHTML = html;
      board.hidden = !html;
      none.hidden = !!html;
      const filtered = !!(selected || input.value) || char !== "any" || party !== "all" || mode !== "standard";
      clear.hidden = !filtered;
      // Phones: the Filters button counts the choices that differ from the defaults. Its clear button
      // resets these only, never the search.
      setFiltersCount(filtersCtl, [char !== "any", party !== "all", mode !== "standard"].filter(Boolean).length);
      noneClear.hidden = !!html || !filtered;
      charSeg.mark(char);
      partySeg.mark(party);
      // One player named is kept in the address (?player=<slug>), the character too (?char=fool).
      const slugs = new Set(named.map(r => r.player.slug));
      const next = new URLSearchParams(location.search);
      slugs.size === 1 ? next.set("player", [...slugs][0]) : next.delete("player");
      char === "any" ? next.delete("char") : next.set("char", char);
      mode === "standard" ? next.delete("mode") : next.set("mode", mode);
      party === "all" ? next.delete("players") : next.set("players", party);
      const qs = next.toString();
      history.replaceState(null, "", location.pathname + (qs ? `?${qs}` : "") + location.hash);
    };
    input.addEventListener("input", () => { selected = ""; state.page = 0; render(); });
    // The sort sits in the filter bar with the search and character filter, not on the board.
    const sortHost = el("span", { innerHTML: opBoardSortHtml(state.sort, "roster-sort") });
    sortHost.addEventListener("change", () => { state.sort = sortHost.firstElementChild.value; state.page = 0; render(); });
    board.addEventListener("click", e => {
      const go = e.target.closest("[data-goto-page]");
      if (go && board.contains(go) && !go.disabled) {
        state.page = +go.dataset.gotoPage; render();
        if (board.getBoundingClientRect().top < 0) board.scrollIntoView({ block: "start" });
      }
    });
    openOpTiles(board);
    // Back to every filter's default; the sort is not a filter and stays.
    const clearChoices = () => {
      char = "any";
      party = "all";
      mode = "standard";
      if (modeHost.firstElementChild) modeHost.firstElementChild.value = mode;
      state.page = 0;
      render();
    };
    const clearFilters = () => {
      input.value = "";
      selected = "";
      clearChoices();
    };
    const clear = clearButton(clearFilters);
    const noneClear = clearButton(clearFilters);
    clear.classList.add("op-clear");
    // Phones keep the character, Solo / Multi and mode controls behind the shared Filters control
    // (dashboard.css); on a wider window the wrappers add no box. The search and the sort stay on the page.
    const summary = el("button", { type: "button", className: "filter-summary filters-btn" }, [
      el("span", { className: "filter-label", textContent: "Filters" }), " ", el("span", { className: "filters-count" })]);
    summary.setAttribute("aria-expanded", "false");
    const phoneClear = el("button", { type: "button", className: "filters-x", id: "op-filters-clear", textContent: "✕" });
    phoneClear.setAttribute("aria-label", "Clear filters");
    phoneClear.addEventListener("click", () => { clearChoices(); summary.focus({ preventScroll: true }); });
    const filtersCtl = el("div", { className: "filters-ctl" }, [summary, phoneClear]);
    // "Search" where the longer placeholder does not fit the box.
    const measure = document.createElement("canvas").getContext("2d");
    new ResizeObserver(() => {
      const css = getComputedStyle(input);
      measure.font = `${css.fontSize} ${css.fontFamily}`;
      const room = input.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
      input.placeholder = measure.measureText("Search players").width > room ? "Search" : "Search players";
    }).observe(input);
    host.textContent = "";
    const modeHost = el("span", { innerHTML: otherModes.length ? `<select class="roster-sort" aria-label="Mode">${
      ["standard", ...otherModes].map(m => `<option value="${m}"${m === mode ? " selected" : ""}>${MODE_LABELS[m]}</option>`).join("")}</select>` : "" });
    modeHost.addEventListener("change", () => { mode = modeHost.firstElementChild.value; state.page = 0; render(); });
    const panel = el("div", { className: "op-filter-panel" }, [charSeg.group, ...(hasMulti ? [partySeg.group] : []), modeHost]);
    const filters = el("div", { className: "op-filters" }, [filtersCtl, panel]);
    summary.addEventListener("click", () => summary.setAttribute("aria-expanded", String(filters.classList.toggle("expanded"))));
    host.append(el("div", { className: "roster-controls" }, [input, filters, sortHost, clear]), board, none, noneClear);
    render();
  }

  // ---- Hall of Fame (/hall-of-fame) ------------------------------------------
  //
  // users/_hall.json.gz, built nightly by infra/lambda/ingest/hall.py. The headings and table heads
  // are drawn with or without it, in one go once it has answered, so nothing moves.
  // "flawless" is not a record table; placeHallOfFame draws it itself, and the streaks and the A10 list
  // after the groups.
  const HOF_GROUPS = [
    ["Decks", [["deck_big", "Biggest winning deck"], ["deck_small", "Smallest winning deck"]]],
    ["Wins", [["fastest", "Fastest win"], ["flawless", "Flawless final boss"]]],
    ["Fights", [["damage", "Most damage in a turn"], ["hit", "Biggest card hit"],
      ["block", "Most Block in a turn"], ["cards", "Most cards played in a turn"], ["energy", "Most energy in a turn"]]],
  ];
  // The last section: a list of players, not a ranked record.
  const HOF_A10 = "A10 on every character";
  // What a record table's number column is called.
  const HOF_UNITS = { deck_big: "Cards", deck_small: "Cards", fastest: "Time", damage: "Damage", hit: "Damage",
    block: "Block", cards: "Cards", energy: "Energy" };
  const HOF_PAGE = 10;  // flawless rows per view
  // The page's two filters: [value, label] each, the values being the file's "views" keys.
  const HOF_FILTERS = [
    ["Players", [["all", "All runs"], ["solo", "Solo"], ["multi", "Multiplayer"]]],
    ["Game mode", [["all", "All"], ["standard", "Standard"], ["dread", "Dread"]]],
  ];
  // [the file's "streaks" key (also the game mode that hides the other), heading]
  const HOF_STREAKS = [["a10", "Longest A10 win streak"], ["dread", "Longest Dread win streak"]];
  const HOF_STREAK_ROWS = 10;

  // A label's parts with the Dread gem after the word, as dreadLabelHtml (js/data.js) draws it; this
  // page doesn't load the dashboard bundle that holds the helper.
  const withDreadGem = label => {
    const [before, after] = label.split("Dread");
    if (after === undefined) return [label];
    const gem = el("img", { className: "rs-label-gem detail-run-dread", src: "/ui_icons/dread.png", width: 64, height: 64, alt: "" });
    return [`${before}Dread `, gem, after];
  };

  async function placeHallOfFame(host) {
    if (!host) return;
    const [catalog, doc] = await Promise.all([
      fetchCatalog().then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      fetch("/users/_hall.json.gz", { cache: "no-cache" }).then(r => (r.ok ? r.json() : null)).catch(() => null),
    ]);
    const icon = id => ((catalog.charIcons || {})[id] || {}).icon;
    const color = id => (catalog.charColorMap || {})[id] || CHAR_FALLBACK_COLOR;
    const cell = (cls, kids) => el("td", { className: cls }, kids);
    const small = (text, cls) => el("small", { className: (cls ? `${cls} ` : "") + "showcase-run-mode", textContent: text });
    const href = r => `/u/${encodeURIComponent(r.slug)}` + (r.ts ? `#detail/${r.ts}` : "");
    const who = r => el("a", { className: "site-row-name", href: href(r), textContent: r.name });
    // A record or flawless row's ascension: a Dread run shows the gem, as dreadLabelHtml's compact form
    // does. The gem sits above the row's link overlay (for its title), so a click on it follows the row's run.
    const ascCell = r => cell("showcase-asc", [r.mode !== "dread" ? `A${r.asc}` : el("img", { className: "detail-run-dread",
      src: "/ui_icons/dread.png", width: 64, height: 64, alt: "Dread", title: "Dread", onclick: () => { location.href = href(r); } })]);
    // A character's head and name; nothing for a run whose uploader's seat is unknown.
    const charKids = (r, alt, cls) => !r.char ? [] : [
      ...(icon(r.char) ? [el("img", { className: "showcase-char-icon", src: icon(r.char), alt: alt ? titleCaseId(r.char) : "" })] : []),
      el("span", { className: cls || "", style: `color:${color(r.char)}`, textContent: titleCaseId(r.char) }),
    ];
    const clock = seconds => {
      const s = Math.round(seconds), two = n => String(n).padStart(2, "0");
      return `${s >= 3600 ? `${Math.floor(s / 3600)}:` : ""}${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
    };
    const table = (heads, body) => el("table", { className: "showcase-runs" }, [
      el("thead", {}, [el("tr", {}, heads.map(t => el("th", { scope: "col" },
        [t === "Character" ? el("span", { className: "hof-word", textContent: t }) : t])))]),
      body,
    ]);

    // A file from before the filters and streaks has neither key: the page then shows its one view.
    const filtered = !!(doc?.views && doc?.streaks);
    let players = "all", mode = "all";
    const draws = [];  // one per table: fills it for the filters as they stand
    // A table and, once the file has filters, the line that stands in for it when a view has no rows.
    const emptied = heads => {
      const body = el("tbody", {});
      const shown = table(heads, body);
      const none = el("p", { className: "site-note", textContent: "No runs in this category.", hidden: true });
      const fill = rows => {
        body.replaceChildren(...rows);
        shown.hidden = filtered && !rows.length;
        none.hidden = !shown.hidden;
      };
      return { fill, kids: [shown, none] };
    };
    const playerCell = r => cell("showcase-player", [who(r), el("span", { className: "hof-meta" },
      [...(r.mp ? [small("Multiplayer")] : []), small(whenLabel(r.ts, true), "hof-under")])]);

    const item = (cls, label, kids) => el("div", { className: `hof-item ${cls}` }, [el("h3", {}, withDreadGem(label)), ...kids]);
    const feat = (key, label) => {
      const { fill, kids } = emptied(["Player", "Character", "Ascension", HOF_UNITS[key], "When"]);
      draws.push(() => {
        const set = players === "all" && mode === "all" ? doc?.feats : doc.views[players]?.[mode];
        fill((set?.[key] || []).map(r => el("tr", {}, [
          playerCell(r),
          cell("showcase-char", charKids(r, true, "hof-word")),
          ascCell(r),
          cell("showcase-figure", [key === "fastest" ? clock(r.n) : fmtInt(r.n),
            ...(r.card ? [small(catalog.cardData?.[r.card]?.title || fmtCard(r.card))] : [])]),
          cell("recent-meta", [whenLabel(r.ts, true)]),
        ])));
      });
      return item("hof-feat", label, kids);
    };
    const streak = ([kind, label]) => {
      const { fill, kids } = emptied(["Player", "Streak", "When"]);
      const box = item("hof-feat hof-streak", label, kids);
      draws.push(() => {
        box.hidden = mode !== "all" && mode !== (kind === "dread" ? "dread" : "standard");
        const by = doc.streaks[kind] || {};
        // "All runs" is the solo and multiplayer lists merged, each already holding its own top rows.
        const rows = (players === "all" ? [...(by.solo || []), ...(by.multi || [])] : by[players] || [])
          .slice().sort((a, b) => b.n - a.n || a.ts - b.ts).slice(0, HOF_STREAK_ROWS);
        fill(rows.map(r => el("tr", {}, [
          playerCell(r),
          cell("showcase-figure", [fmtInt(r.n)]),
          cell("recent-meta", [whenLabel(r.ts, true)]),
        ])));
      });
      return box;
    };

    const flawless = doc?.flawless || [];
    const body = el("tbody", {});
    const pager = el("div", { className: "showcase-pager list-pager" });
    const flawlessNone = el("p", { className: "site-note", textContent: "No runs in this category.", hidden: true });
    const flawlessTable = table(["Player", "Character", "Ascension", "When"], body);
    const paint = from => {
      const rows = flawless.filter(r => (players === "all" || !!r.mp === (players === "multi"))
        && (mode === "all" || (r.mode || "standard") === mode));
      flawlessTable.hidden = filtered && !rows.length;
      flawlessNone.hidden = !flawlessTable.hidden;
      body.replaceChildren(...rows.slice(from, from + HOF_PAGE).map(r => el("tr", {}, [
        cell("showcase-player", [who(r), el("span", { className: "hof-under showcase-char" }, charKids(r))]),
        cell("showcase-char", charKids(r)),
        ascCell(r),
        cell("recent-meta", [whenLabel(r.ts, true)]),
      ])));
      pager.hidden = rows.length <= HOF_PAGE;
      paintTablePager(pager, from, HOF_PAGE, rows.length, paint, flawlessTable);
    };
    draws.push(() => paint(0));
    const drawAll = () => draws.forEach(draw => draw());
    const control = ([name, options], pick) => {
      const seg = segmented(options.map(([value, label]) => [value, [el("span", {}, withDreadGem(label))]]), "all",
        value => { pick(value); seg.mark(value); drawAll(); });
      seg.group.setAttribute("aria-label", name);
      return el("div", { className: "hof-control" }, [el("span", { textContent: name }), seg.group]);
    };
    const controls = !filtered ? [] : [el("div", { className: "hof-controls" }, [
      control(HOF_FILTERS[0], value => { players = value; }),
      control(HOF_FILTERS[1], value => { mode = value; }),
    ])];

    // The A10 list follows Players only. A file without "a10_by" shows its "a10" list whatever is picked.
    const chips = el("div", { className: "hof-chips" });
    const chipsNone = el("p", { className: "site-note", textContent: "No players yet.", hidden: true });
    draws.push(() => {
      const list = (players !== "all" && doc?.a10_by?.[players]) || doc?.a10 || [];
      chips.replaceChildren(...list.map(p => el("a", { className: "pill", href: href(p) }, [
        el("span", { textContent: p.name }),
        el("span", {}, (doc.chars || []).filter(icon).map(c => el("img", { className: "char-icon", src: icon(c), alt: titleCaseId(c) }))),
      ])));
      chips.hidden = filtered && !list.length;
      chipsNone.hidden = !chips.hidden;
    });

    const own = {
      // The pager's parent is the list alone: its sticky bar on a phone stays off what's above.
      flawless: label => item("hof-flawless", label, [el("div", {}, [flawlessTable, flawlessNone, pager])]),
    };
    // The Jump to bar (setupJumpBar, js/jump-setup.js): a button per section below, in page order.
    const links = [];
    const section = (id, title, body) => {
      links.push(el("button", { type: "button", className: "toggle-btn", textContent: title }));
      links[links.length - 1].dataset.section = id;
      return el("section", { id, tabIndex: -1, className: "site-list showcase hof-top" }, [el("h2", { textContent: title }), body]);
    };
    const sections = [
      ...HOF_GROUPS.map(([title, items]) => section(`hof-${title.toLowerCase()}`, title,
        el("div", { className: "hof-feats" }, items.map(([key, label]) => (own[key] ? own[key](label) : feat(key, label)))))),
      ...(filtered ? [section("hof-streaks", "Win streaks", el("div", { className: "hof-feats" }, HOF_STREAKS.map(streak)))] : []),
      section("hof-a10", HOF_A10, el("div", {}, [chips, chipsNone])),
    ];
    const nav = el("nav", { className: "detail-section-nav" }, [
      el("span", { className: "detail-section-nav-label", textContent: "Jump to" }), ...links]);
    nav.setAttribute("aria-label", "Hall of Fame sections");
    drawAll();
    host.replaceChildren(nav, ...controls, ...sections);
    const { markSection, markEdges } = setupJumpBar(nav);
    markSection();
    markEdges();
    return !!doc;
  }

  // ---- Tips (/tips) -----------------------------------------------------------
  //
  // The tips and their controls: site/tips.js (loaded here, on this page only) draws them from
  // /tips.json, which build_site.tips_site_data() writes.
  function placeTips(host) {
    if (!host) return;
    const script = document.createElement("script");
    script.src = "/tips.js";
    script.onload = () => {
      fetch("/tips.json").then(r => (r.ok ? r.json() : null)).then(doc => {
        if (!doc) return window.SmsSpeed?.failed();
        window.SmsTips.place(host, doc);
        window.SmsSpeed?.shown("tips");
      }).catch(() => window.SmsSpeed?.failed());
    };
    script.onerror = () => window.SmsSpeed?.failed();
    document.body.appendChild(script);
  }

  // ---- The root page: hero, stat tiles, recent uploads, showcase, stat charts ----------------
  async function showFinder() {
    // The dashboard's markup, which the bundle wires up at load (the home page's OP tiles load it).
    const dashboard = document.getElementById("main-content")?.innerHTML || "";
    showFallback("");
    const main = document.getElementById("main-content");
    if (!main) return;
    // site/home-intro.html is the page's band, a tall hero with the map behind it. If the
    // fetch fails the band stays hidden, which costs nothing.
    const heroDrawn = fetchFragment("/home-intro.html").then(html => {
      if (html === null || window.uploadPanelActive) return;
      const hero = fragment(html, "finder-intro");
      offerOwnPage(hero);
      showBand("hero", [...hero.children]);
    });
    main.textContent = "";
    let allDrawn;
    keepScrollSpot(new Promise(resolve => { allDrawn = resolve; }));
    startHomeFetches();
    const players = await loadPlayers();
    // A sign-in that arrived on /#upload has taken #main-content in the meantime.
    // No page is named here or below: /#upload signed out ends on the home page, and a sign-in can land late.
    if (window.uploadPanelActive) { window.SmsSpeed?.shown(); return; }
    if (players && players.length) {
      const charts = await showSiteStats(main, players);
      showRecentUploads(main, players);
      const showcase = await showShowcase(main, dashboard);
      if (charts) main.append(charts);
      Promise.all([heroDrawn, showcase?.tilesDrawn]).then(allDrawn);
    }
    if (players) window.SmsSpeed?.shown(); else window.SmsSpeed?.failed();
  }

  // ---- The band ---------------------------------------------------------------
  //
  // Every page opens with one band (#player-head, players.css) with the map as its art:
  // a tall hero on the root page, the player's name on a profile, and on every other page
  // that page's own title. `kind` is "hero" or "title"; `children` is what goes in it.
  // A title page's <h1> is the band's (#player-name), so the title is on the page once.
  function showBand(kind, children) {
    const head = document.getElementById("player-head");
    if (!head) return;
    head.classList.add(`band-${kind}`);
    if (kind === "hero") {
      head.querySelectorAll("#player-name, #player-meta").forEach(n => { n.hidden = true; });
      head.append(...children);
    } else {
      document.getElementById("player-name").textContent = children;
      document.getElementById("player-meta").hidden = true;
    }
    head.hidden = false;
  }

  // The profile site/upload.js remembered after this browser's last upload,
  // keyed by Steam ID, which this page doesn't know: hence the walk over keys.
  function rememberedProfile() {
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (!key.startsWith("sms-profile-")) continue;
        const p = JSON.parse(localStorage.getItem(key));
        if (p && /^[a-z0-9]{1,32}(-[1-9][0-9]{0,5})?$/.test(p.slug)) return p;
      }
    } catch (e) { /* private mode */ }
    return null;
  }

  // Someone who has uploaded from this browser wants their own page, not the
  // pitch: the hero's two links become that page and another upload.
  function offerOwnPage(hero) {
    const mine = rememberedProfile();
    const [primary, secondary] = hero.querySelectorAll(".hero-actions a");
    if (!mine || !secondary) return;
    primary.textContent = "Go to your page";
    primary.href = `/u/${mine.slug}`;
    primary.removeAttribute("data-upload");
    secondary.textContent = "Upload new runs";
    secondary.href = "/upload";
  }

  // ---- Recent uploads (the root page, under the stats) ----------------------
  //
  // The players, most recently active first: the front door should send someone
  // who just uploaded straight to their own page. Capped, because the block is read on a phone.
  const RECENT_LIMIT = 5;

  function showRecentUploads(main, players) {
    const recent = [...players]
      .sort((a, b) => (b.updated || 0) - (a.updated || 0))
      .slice(0, RECENT_LIMIT);
    if (!recent.length) return;
    main.append(el("section", { className: "site-list recent-uploads" }, [
      el("h2", { textContent: "Recent uploads" }),
      el("p", { className: "site-note", textContent: "Most recent first." }),
      el("ul", {}, recent.map(p => el("li", {}, [
        el("a", { href: `/u/${p.slug}` }, [
          el("span", { className: "site-row-name", textContent: p.name }),
          el("span", { className: "recent-meta", textContent:
            `${fmtInt(p.runs)} run${p.runs === 1 ? "" : "s"} · updated ${whenLabel(p.updated, true)}` }),
        ]),
      ]))),
    ]));
  }

  // ---- The table pager (home page wins, Hall of Fame) --------------------------
  //
  // Prev, the range shown and Next, counted in rows: from is the first row shown (0 based), so Next
  // carries on from the last one shown even when the page size has changed since (a phone turned
  // sideways). go(from) draws the rows from there and calls this again, which replaces the buttons,
  // so focus goes to the new copy of the pressed one (the other one when that is now disabled).
  // top is the list's first element, scrolled back to when it is above the screen or under a sticky
  // bar; not for the keyboard (e.detail 0), where that could leave the focused button off screen.
  // sizeNow is the page size at the time of the tap, which Prev steps back by.
  function paintTablePager(pager, from, size, total, go, top, sizeNow = () => size) {
    const step = (text, off, to, at) => {
      const b = el("button", { type: "button", textContent: text, disabled: off });
      b.addEventListener("click", e => {
        go(to());
        const buttons = pager.querySelectorAll("button");
        (buttons[at].disabled ? buttons[1 - at] : buttons[at]).focus({ preventScroll: true });
        const clear = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) || 0;
        if (e.detail && top.getBoundingClientRect().top < clear) top.scrollIntoView({ block: "start" });
      });
      return b;
    };
    pager.replaceChildren(step("Prev", from <= 0, () => Math.max(0, from - sizeNow()), 0),
      el("span", { textContent: `${fmtInt(from + 1)}–${fmtInt(Math.min(total, from + size))} of ${fmtInt(total)}` }),
      step("Next", from + size >= total, () => from + size, 1));
  }

  // ---- Showcase (the root page, under the hero) -------------------------------
  //
  // Two sections. "Newest OP runs" comes first: the newest OP runs as the OP runs page's tiles
  // (users/_op-runs.json.gz), solo and multiplayer together, in the modes that page opens on,
  // with no 30-day limit; it stays hidden until it has tiles. "Standout wins" is the record
  // tables: /users/_showcase.json.gz holds 30 days of winning runs. Standard (with Dread) is at
  // the top level and each other game mode under `other`; a control above the tabs picks one,
  // shown when the file has `other`. Each game mode, solo and multiplayer has its own
  // top 30 per figure tab and all matches for the other tabs, 10 to a page (5 on a phone). A tab
  // with no runs in any mode is left out. A row leads with its character's head and
  // colour (from /catalog.json, as the stats below use) and ends with the deck's synergy names
  // (r.syn; a row from an older file has none). The file's "op" tab is the OP runs page's job,
  // so it isn't drawn.
  const SHOWCASE_PAGE = 10;  // rows per view; a tab with more gets Prev / Next
  const SHOWCASE_PAGE_PHONE = 5;  // on a phone, so Prev / Next stays in reach
  const SHOWCASE_OP_TILES = 6;  // featured OP runs
  // The game modes of the record tabs, named as the OP runs page's mode menu names them
  // (MODE_LABELS, in the dashboard bundle this page may not have loaded).
  const SHOWCASE_GAME_MODES = { standard: "Standard", daily: "Daily", blitz: "Blitz", custom: "Custom" };
  const SHOWCASE_TABS = [
    ["boss_no_damage", "Flawless final boss", null, "The player shown took 0 damage in the final boss fight."],
    ["held", "Peak Block in a turn", n => `${n} Block`],
    ["hit", "Biggest hit in a turn", n => `${n} damage`],
    ["deck", "Most cards in a deck", n => `${fmtInt(n)} cards`],
  ];

  async function showShowcase(main, dashboard) {
    let data;
    try {
      const resp = await fetchShowcase();
      if (!resp.ok) return;
      data = await resp.json();
    } catch (e) {
      return;  // extra, like the stats
    }
    let catalog = {};
    try {
      const c = await fetchCatalog();
      if (c.ok) catalog = await c.json();
    } catch (e) {
      // the rows still draw, without a head or colour
    }
    // Each game mode's rows; a file from before `other` has only the top level.
    const gameSets = { standard: data };
    for (const mode of Object.keys(SHOWCASE_GAME_MODES)) {
      if (data.other?.[mode]) gameSets[mode] = data.other[mode];
    }
    const tabs = SHOWCASE_TABS.filter(([key]) => Object.values(gameSets).some(set => (set[key] || []).length));
    if (!tabs.length) return;
    const modeLabels = { all: "All runs", solo: "Solo", multiplayer: "Multiplayer" };
    let selectedMode = "all";
    // The same segmented buttons as the Players and OP runs pages' filters.
    const modeSeg = segmented(Object.entries(modeLabels).map(([value, label]) => [value, [label]]), selectedMode, value => {
      if (value === selectedMode) return;
      selectedMode = value;
      modeSeg.mark(value);
      select(current);
    });
    modeSeg.group.setAttribute("aria-label", "Mode");
    const modeFilter = el("div", { className: "showcase-mode-filter", hidden: !data.modes }, [modeSeg.group]);

    // The featured OP runs: their own section, shown once the bundle has drawn the tiles.
    const featured = el("div", { className: "showcase-op" });
    const newest = el("section", { className: "site-list showcase showcase-newest", hidden: true }, [
      el("h2", { textContent: "Newest OP runs" }), featured,
    ]);
    openOpTiles(featured);
    const tilesDrawn = fetchOpRuns().then(r => (r.ok ? r.json() : null)).catch(() => null)
      .then(async doc => {
        const rows = (doc && doc.runs) || [];
        if (!rows.length) return;
        const runs = await loadOpBoardRuns(catalog, rows, dashboard);
        if (!runs) return;
        const shown = runs.filter(r => OP_DEFAULT_MODES.includes(opModeOf(r)))
          .sort((a, b) => b.ts - a.ts).slice(0, SHOWCASE_OP_TILES);
        if (!shown.length) return;
        featured.innerHTML = `<div class="opb-grid">${shown.map(opBoardTileHtml).join("")}</div>`;
        featured.append(el("a", { className: "showcase-op-all", href: "/op-runs",
                                  textContent: "See all OP runs →" }));
        newest.hidden = false;
      });
    // Both switches filter the record tables only.
    let gameMode = "standard";
    const gameSeg = segmented(Object.keys(gameSets).map(mode => [mode, [SHOWCASE_GAME_MODES[mode]]]), gameMode, value => {
      if (value === gameMode) return;
      gameMode = value;
      gameSeg.mark(value);
      select(current);
    });
    gameSeg.group.setAttribute("aria-label", "Game mode");
    const gameFilter = el("div", { className: "showcase-mode-filter showcase-game-mode",
      hidden: Object.keys(gameSets).length < 2 }, [gameSeg.group]);
    const tablist = el("div", { className: "showcase-tabs", role: "tablist" });
    const head = el("tr", {});
    const body = el("tbody", {});
    const panel = el("table", { className: "showcase-runs", role: "tabpanel" }, [el("thead", {}, [head]), body]);
    const categoryNote = el("p", { className: "site-note", hidden: true });
    const empty = el("p", { className: "site-note", hidden: true });
    empty.setAttribute("role", "status");
    const cell = (cls, kids) => el("td", { className: cls }, kids);
    const runRow = (r, label) => {
      const id = stripPrefix(r.char || "", "CHARACTER.");
      const icon = ((catalog.charIcons || {})[id.toUpperCase()] || {}).icon;
      const synergies = (r.syn || []).join(" · ");
      const tr = el("tr", {}, [
        cell("showcase-player", [
          el("a", { href: `/u/${r.slug}#detail/${r.ts}`, className: "site-row-name", textContent: r.name }),
          ...(r.multiplayer && selectedMode === "all"
            ? [el("small", { className: "showcase-run-mode", textContent: "Multiplayer" })]
            : []),
          ...(synergies ? [el("small", { className: "showcase-mobile-syn", textContent: `Synergies: ${synergies}` })] : []),
        ]),
        cell("showcase-char", [
          ...(icon ? [el("img", { className: "showcase-char-icon", src: icon, alt: "" })] : []),
          el("span", { style: `color:${(catalog.charColorMap || {})[id] || CHAR_FALLBACK_COLOR}`, textContent: titleCaseId(id) }),
        ]),
        cell("showcase-asc", [`A${r.asc}`]),
      ]);
      if (label) tr.append(cell("showcase-figure", r.n != null ? [label(r.n)] : []));
      tr.append(cell("showcase-syn", [synergies]));
      tr.append(cell("recent-meta", [whenLabel(r.ts, true)]));
      return tr;
    };
    const pager = el("div", { className: "showcase-pager list-pager", hidden: true });
    let current = null;
    const pageSize = () => window.matchMedia("(max-width: 640px)").matches ? SHOWCASE_PAGE_PHONE : SHOWCASE_PAGE;
    const select = (key, from = 0) => {
      current = key;
      const [, , label, note] = tabs.find(t => t[0] === key);
      const set = gameSets[gameMode];
      const rows = (selectedMode === "all" ? set[key] : set.modes?.[selectedMode]?.[key]) || [];
      // One page size for all the maths below.
      const size = pageSize();
      tablist.querySelectorAll("button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === key)));
      panel.hidden = !rows.length;
      categoryNote.hidden = !note || !rows.length;
      categoryNote.textContent = note || "";
      empty.hidden = !!rows.length;
      const named = selectedMode === "all" ? SHOWCASE_GAME_MODES[gameMode] : modeLabels[selectedMode];
      empty.textContent = rows.length ? "" : `No ${named.toLowerCase()} runs in this category.`;
      head.replaceChildren(...["Player", "Character", "Ascension", ...(label ? ["Figure"] : []), "Deck synergies", "When"]
        .map(t => el("th", { scope: "col", textContent: t, className: t === "Deck synergies" ? "showcase-syn" : "" })));
      body.replaceChildren(...rows.slice(from, from + size).map(r => runRow(r, label)));
      pager.hidden = !from && rows.length <= size;
      paintTablePager(pager, from, size, rows.length, to => select(key, to), tablist, pageSize);
    };
    for (const [key, title] of tabs) {
      const button = el("button", { type: "button", role: "tab", textContent: title });
      button.dataset.tab = key;
      button.addEventListener("click", () => select(key));
      tablist.append(button);
    }
    main.append(newest, el("section", { className: "site-list showcase showcase-wins" }, [
      el("h2", { textContent: "Standout wins from the last 30 days" }),
      el("div", { className: "showcase-filters" }, [modeFilter, gameFilter]),
      tablist, categoryNote,
      // The pager's parent is the list alone: its sticky bar on a phone stays off the heading and switches.
      el("div", { className: "showcase-list" }, [panel, empty, pager]),
    ]));
    // Open on a tab that has Standard rows, the game mode shown first, when any does.
    select((tabs.find(([key]) => (data[key] || []).length) || tabs[0])[0]);
    return { tilesDrawn };  // wrapped: the caller goes on without waiting for the tiles
  }

  // ---- Site-wide stats (the root page, below the finder) --------------------
  //
  // /users/_stats.json.gz holds running totals the ingest Lambda adds each
  // upload's new runs onto, kept apart for solo and multiplayer runs:
  // [runs, wins] pairs per character, card and relic, loss counts per
  // fight, and the fastest win. Solo leaves out daily runs, like the
  // dashboard's Solo filter. Ranking happens here, so the thresholds below
  // can change without recounting anything. The page shows everybody's
  // totals only, never one player's record, so the fastest win isn't shown.
  const TOP_N = 10;
  const MIN_RUNS = 10;  // before a card or relic's win rate is ranked
  // Starter cards, commons, and cards nobody picks say little about a win.
  const DULL_RARITIES = new Set(["Basic", "Common", "Curse", "Status", "Token"]);

  // Adds the solo and multiplayer [runs, wins] pairs (or counts) together.
  function pooled(a, b) {
    const out = {};
    for (const src of [a || {}, b || {}]) {
      for (const [k, v] of Object.entries(src)) {
        if (Array.isArray(v)) {
          const cur = out[k] || [0, 0];
          out[k] = [cur[0] + v[0], cur[1] + v[1]];
        } else {
          out[k] = (out[k] || 0) + v;
        }
      }
    }
    return out;
  }

  async function showSiteStats(main, players) {
    let stats, catalog;
    try {
      const [s, c] = await Promise.all([
        fetchStats(),
        fetchCatalog(),
      ]);
      if (!s.ok || !c.ok) return;
      [stats, catalog] = await Promise.all([s.json(), c.json()]);
    } catch (e) {
      return;  // the finder still works; the stats are extra
    }
    const solo = stats.solo || {}, multi = stats.multi || {};
    if (!solo.runs && !multi.runs) return;
    // The card and relic lists open the dashboard's own popouts
    // (js/item-tips.js), which read a global DATA: here, a profile's with no runs.
    window.DATA = buildData(catalog, []);

    const num = n => fmtInt(n || 0);
    const pct = (w, n) => n ? (100 * w / n).toFixed(1) + "%" : "—";
    const charName = c => titleCaseId(stripPrefix(c || "", "CHARACTER."));
    const cardMeta = id => catalog.cardData[id] || {};
    const cardName = id => cardMeta(id).title || fmtCard(id);
    const relicName = id => (catalog.relicData[id] && catalog.relicData[id].title) || fmtRelic(id);

    const card = (label, value, sub) => el("div", { className: "card" }, [
      el("div", { className: "label", textContent: label }),
      el("div", { className: "value", textContent: value }),
      el("div", { className: "sub" }, sub ? [sub] : []),
    ]);
    // Solo and multiplayer are counted apart and both leave out daily runs
    // (handler.py's tally(), pinned by test_stats_split_multiplayer_and_leave_
    // out_daily), so they deliberately don't sum to allRuns. Name the
    // remainder or the breakdown reads as if the headline total is wrong.
    const daily = Math.max(0, (stats.allRuns || 0) - (solo.runs || 0) - (multi.runs || 0));
    const cards = [
      // Every profile in the finder's list (the Players page), so the tile and that page always agree.
      // The sub counts players with at least one A10 / Dread win, from the same entries (a10 and dread are win counts).
      card("Players", num(players.length),
        `${num(players.filter(p => p.a10 > 0).length)} with an A10 win · ${num(players.filter(p => p.dread > 0).length)} with a Dread win`),
      card("Runs uploaded", num(stats.allRuns),
        `${num(solo.runs)} solo · ${num(multi.runs)} multiplayer${daily ? ` · ${num(daily)} daily, Blitz and Custom` : ""}`),
      card("Hours played", num(Math.round(((solo.minutes || 0) + (multi.minutes || 0)) / 60))),
      card("Solo win %", pct(solo.wins, solo.runs), `${num(solo.wins)} of ${num(solo.runs)}`),
      // "Multi", not "Multiplayer": the same width as "Solo win %", so the two
      // labels line up. See .site-cards in players.css.
      card("Multi win %", pct(multi.wins, multi.runs), `${num(multi.wins)} of ${num(multi.runs)}`),
    ];

    // The lanes the player pages use (dashboard.css .fl-*): a row per item, a bar
    // out to its win rate, the number after it. The colour of a win rate is the
    // fight win tiers' (js/render-helpers.js winPctStyle).
    const tierColor = p => p >= 40 ? "var(--win)" : p >= 20 ? "#e8a930" : "var(--loss)";
    const axis = (max, spare) => el("div", { className: "fl-lane fl-axis" },
      [0, 25, 50, 75, 100].map(f => el("span", { style: `left:${f}%`, textContent: `${+(max * f / 100).toFixed(1)}%` })));
    // value is a share of max (0..max); text follows the bar. The fill's colour
    // is a background-color, so a class can stripe it (.site-chars-rows .multi).
    const lane = (value, max, color, text, cls) => {
      const width = max ? +(100 * value / max).toFixed(1) : 0;
      return el("div", { className: "fl-lane" + (cls ? ` ${cls}` : "") }, [
        el("span", { className: "fl-fill", style: `width:${width}%;background-color:${color}` }),
        el("span", { className: "fl-value", style: `left:calc(${width}% + 8px)`, textContent: text }),
      ]);
    };
    const winLane = (n, w, color, max = 100, cls) => n
      ? lane(100 * w / n, max, color || tierColor(100 * w / n), `${pct(w, n)} · ${num(n)}`, cls)
      : el("div", { className: "fl-lane" });

    // Each character's name over a solo lane and a striped multiplayer lane. The
    // axis stops at the best rate rounded up to 10%, so the bars aren't squashed
    // into the left half.
    const allChars = pooled(solo.chars, multi.chars);
    const chars = Object.keys(allChars).sort((a, b) => allChars[b][0] - allChars[a][0]);
    const modes = [["Solo", solo, ""], ["Multi", multi, "multi"]];
    const charStats = (m, c) => (m.chars || {})[c] || [0, 0];
    const bestRate = Math.max(0, ...chars.flatMap(c => modes.map(([, m]) => {
      const [n, w] = charStats(m, c);
      return n ? 100 * w / n : 0;
    })));
    const charMax = Math.min(100, Math.max(10, Math.ceil(bestRate / 10) * 10));
    const charRows = chars.flatMap((c, i) => {
      const color = catalog.charColorMap[c] || CHAR_FALLBACK_COLOR;
      return [
        ...(i ? [el("div", { className: "site-chars-gap" })] : []),
        el("div", { className: "fl-name", style: `color:${color};font-weight:600`, textContent: charName(c) }),
        ...modes.flatMap(([label, m, cls]) => [
          el("div", { className: "site-chars-mode", textContent: label }),
          winLane(...charStats(m, c), color, charMax, cls),
        ]),
      ];
    });

    const ranked = (pairs, keep) => Object.entries(pairs)
      .filter(([id, [n]]) => n >= MIN_RUNS && (!keep || keep(id)))
      .sort((a, b) => b[1][1] / b[1][0] - a[1][1] / a[1][0] || b[1][0] - a[1][0])
      .slice(0, TOP_N);
    // A row's popout (the card face, or the relic's tooltip) opens on hovering
    // its name or icon, or on tapping or tabbing to the name; the next tap
    // anywhere closes it (js/tooltip.js).
    const withTip = (node, tip, focusable) => {
      if (!tip) return node;
      node.classList.add("site-tip");
      if (focusable) node.tabIndex = 0;
      const show = () => showFloatingHtmlTooltip(node, tip());
      node.addEventListener("mouseenter", show);
      node.addEventListener("mouseleave", hideFloatingHtmlTooltip);
      bindFocusTip(node, show);
      return node;
    };
    // Each list's row is the character card's, item by item: the item's icon and
    // name beside its Solo lane over its striped Multi lane. rows are
    // [icon src or "", name, [[label, lane element], ...], popout maker or null];
    // the axis runs 0..max.
    const list = (title, note, rows, max) => {
      const icons = rows.some(r => r[0]);
      return el("section", { className: "site-list" }, [
      el("h3", { textContent: title }),
      el("p", { className: "site-note", textContent: note }),
      el("div", { className: "site-modes" + (icons ? "" : " no-icons") }, [
        ...rows.flatMap(([icon, name, lanes, tip], i) => [
          ...(i ? [el("div", { className: "site-modes-gap" })] : []),
          ...(icons ? [icon ? withTip(el("img", { src: icon, alt: "" }), tip) : el("span")] : []),
          withTip(el("div", { className: "fl-name", textContent: name }), tip, true),
          ...lanes.flatMap(([label, laneEl]) => [
            el("div", { className: "site-chars-mode", textContent: label }),
            laneEl,
          ]),
        ]),
        ...(icons ? [el("span")] : []), el("span"), axis(max),
      ]),
    ]); };
    // A card's or relic's win rate in each mode. The list is ranked on the two
    // modes together -- one order, with each row showing the two apart.
    // One colour: the character ramp's cutoffs (tierColor) mean nothing for a single card or relic.
    const modeRows = (pairs, name, icon, tip, maps) => pairs.map(([id]) =>
      [icon ? icon(id) : "", name(id), modes.map(([label, m, cls]) => {
        const [n, w] = (m === solo ? maps.solo : maps.multi)[id] || [0, 0];
        return [label, winLane(n, w, "var(--win)", 100, cls)];
      }), tip ? () => tip(id) : null]);
    // The face the dashboard's hover preview shows (buildCardTooltip in
    // js/card-face.js); these are unupgraded cards, so always the base face.
    const cardTip = id => {
      const face = renderCardFace(id, 0, cardFaceWidth(150, 210), { deferred: true });
      return face && `<div class="card-tooltip card-tooltip-face">${face}</div>`;
    };
    // The card's own face at icon size (tools/bake_thumbs.py's small copy),
    // as the dashboard's favourite-card rows show it.
    const cardIcon = id => thumbSrc((catalog.cardFinal || {})[cardFaceKey(id, 0)] || "");
    const relicIcon = id => (catalog.relicData[id] || {}).imagePath || "";
    const fightIcon = enc => catalog.nodeIcons[enc]
      || (/_ELITE$/.test(enc) ? catalog.nodeIcons.elite : catalog.nodeIcons.monster) || "";
    const lossesOf = m => Math.max(0, (m.runs || 0) - (m.wins || 0));
    const killers = Object.entries(pooled(solo.killers, multi.killers)).sort((a, b) => b[1] - a[1]).slice(0, TOP_N);
    // Each mode's own share of its losses, so a fight that only ends multiplayer
    // runs shows as such.
    const killShare = (m, enc) => lossesOf(m) ? 100 * ((m.killers || {})[enc] || 0) / lossesOf(m) : 0;
    const killMax = Math.max(5, Math.ceil(Math.max(0, ...killers.flatMap(([enc]) =>
      modes.map(([, m]) => killShare(m, enc)))) / 5) * 5);

    main.append(el("section", { className: "site-stats" }, [
      el("h2", { textContent: "Across all players" }),
      el("div", { className: "cards site-cards" }, cards),
    ]));
    // The charts go under the showcase, so the caller appends them after it.
    return el("section", { className: "site-stats" }, [
      el("div", { className: "site-lists" }, [
        el("section", { className: "site-list site-chars" }, [
          el("h3", { textContent: "Win rate by character" }),
          el("div", { className: "site-chars-rows" }, [...charRows, axis(charMax)]),
        ]),
        list("Deadliest fights", "The fight that ended the run, as a share of that mode's losses, ranked by the two together.",
          killers.map(([enc]) => [fightIcon(enc), fmtEncounter(enc).replace(/ (Boss|Elite)$/, ""),
            modes.map(([label, m, cls]) => [label,
              lane(killShare(m, enc), killMax, "var(--loss)", pct((m.killers || {})[enc] || 0, lossesOf(m)), cls)]),
            catalog.encounterArt?.[enc] ? () => buildEncounterTooltip(enc, fmtEncounter(enc)) : null]), killMax),
        list("Cards in winning decks",
          `Highest win rate when in the final deck, solo and multiplayer apart. Uncommon and rarer cards in at least ${fmtInt(MIN_RUNS)} runs, ranked by the two modes together.`,
          modeRows(ranked(pooled(solo.cards, multi.cards), id => !DULL_RARITIES.has(cardMeta(id).rarity)),
            cardName, cardIcon, cardTip, { solo: solo.cards || {}, multi: multi.cards || {} }), 100),
        list("Relics in winning runs",
          `Highest win rate when held at the end, solo and multiplayer apart. Relics in at least ${fmtInt(MIN_RUNS)} runs, ranked by the two modes together.`,
          modeRows(ranked(pooled(solo.relics, multi.relics)), relicName, relicIcon, buildRelicTooltip,
            { solo: solo.relics || {}, multi: multi.relics || {} }), 100),
      ]),
    ]);
  }

  // Says the page is still working: on a slow connection it can sit empty for a long while.
  // It goes under the band and takes no space (dashboard.css, .profile-loading-note).
  let loadingNoteTimer;
  const STILL_LOADING = "Still loading runs…";
  function addLoadingNote() {
    const main = document.getElementById("main-content");
    if (!main) return;
    const glyph = el("i", { textContent: "◐" }), text = el("span", { textContent: "Loading runs…" });
    glyph.setAttribute("aria-hidden", "true");
    // The span holds the longer text's width from the start (dashboard.css), so the change moves nothing.
    text.setAttribute("data-later", STILL_LOADING);
    const note = el("p", { id: "profile-loading-note", className: "loading-note profile-loading-note" }, [glyph, text]);
    note.setAttribute("role", "status");
    main.prepend(note);
    loadingNoteTimer = setTimeout(() => { if (note.isConnected) text.textContent = STILL_LOADING; }, 8000);
  }

  function removeLoadingNote() {
    clearTimeout(loadingNoteTimer);
    document.getElementById("profile-loading-note")?.remove();
  }

  // The bundle has drawn the opened page once it has run. Only the Runs tab can still be all spinner then (a run
  // waiting for game data or partner copies): the note stays until the run area is released or the tab is left.
  function removeLoadingNoteWhenDrawn() {
    const runs = document.getElementById("page-detail"), content = document.getElementById("detail-content");
    const waiting = () => !!runs && runs.style.display !== "none" && !!content?.classList.contains("is-opening");
    if (!waiting()) { removeLoadingNote(); return; }
    const watch = new MutationObserver(() => {
      if (waiting()) return;
      watch.disconnect();
      removeLoadingNote();
    });
    watch.observe(content, { attributes: true, attributeFilter: ["class"] });
    watch.observe(runs, { attributes: true, attributeFilter: ["style"] });
  }

  // A profile's band takes its final place before any data arrives, the tab row joins the bar once the
  // partners are known, and the Overview's sections stay undrawn until the data is in (html.profile-loading,
  // dashboard.css), so nothing that is on screen moves when the data lands. updateAll() drops the class
  // once the Overview is drawn.
  function reserveProfileLayout() {
    const head = document.getElementById("player-head");
    if (!head) return;
    // The class is already on <html> (build_site.py's early script); a link to another tab never shows the
    // Overview, so it is taken out of the page until that tab is left.
    const root = document.documentElement.classList;
    root.add("profile-loading");
    if (root.contains("profile-elsewhere")) document.getElementById("page-overview").style.display = "none";
    head.classList.add("band-profile");
    head.hidden = false;
    // The upload summary and total tiles belong in the band from the first paint: moved in later they would
    // leave the gap they held in the page, and everything below would jump up.
    joinBandTotals(head);
    addLoadingNote();
  }

  // The profile has nothing to show after all: the band and tab row go back, the frames stop holding space.
  function releaseProfileLayout() {
    removeLoadingNote();
    document.documentElement.classList.remove("profile-loading", "profile-elsewhere", "tabs-joined");
    const head = document.getElementById("player-head");
    if (head && head.classList.contains("band-profile")) {
      head.hidden = true;
      head.classList.remove("band-profile");
    }
    document.querySelector(".site-nav")?.classList.remove("has-tabs");
  }

  // What site/speed.js is told: a page's content is in, or it could not be had.
  function showNoProfile() {
    window.SmsSpeed?.failed();
    showFallback("There's no player at this address.");
    const main = document.getElementById("main-content");
    if (main) main.append(el("p", {}, [el("a", { href: "/players", textContent: "Find a player" })]));
  }

  function showNoRuns() {
    window.SmsSpeed?.shown();
    showFallback("No runs have been uploaded for this profile yet.");
    const main = document.getElementById("main-content");
    if (main) main.append(el("p", {}, [el("a", { href: "/upload", textContent: "Upload runs" })]));
  }

  // The tab title says whose runs these are, and so does the page heading: the
  // name is the one piece of context every number on these pages depends on,
  // and a shared link otherwise shows five dashboards with no owner on them.
  // It can't be derived from the slug ("MiLwOrkZ"), so it always comes from
  // the profile document.
  //
  // Under it go the run count and last upload, from the index entry the
  // finder uses. Those are lifetime figures, matching the finder's rows, not
  // the filter-scoped counts in the dashboard's own cards below.
  function showPlayerName(name, entry) {
    if (!name) return;
    document.title = `${name} — Slay the Spire 2 Run History`;
    const head = document.getElementById("player-head");
    if (!head) return;
    document.getElementById("player-name").textContent = name;
    const bits = [];
    if (entry && entry.runs) {
      bits.push(`${fmtInt(entry.runs)} run${entry.runs === 1 ? "" : "s"}`);
    }
    if (entry && entry.updated) bits.push(`updated ${whenLabel(entry.updated, true)}`);
    document.getElementById("player-meta").textContent = bits.join(" · ");
    head.classList.add("band-profile");
    head.hidden = false;
    joinBandTotals(head);
  }

  // The Overview's upload summary and four total tiles ride in the profile's band, beside the
  // name (players.css hides them on the other tabs, which set body[data-page]).
  function joinBandTotals(head) {
    const summary = document.getElementById("overview-history-summary");
    const cards = document.getElementById("summary-cards");
    if (!summary || !cards || head.contains(cards)) return;
    head.append(summary, cards);
  }

  // One bar on a profile: the page tabs (Overview, Runs, ...) move into the site nav after the browse
  // links, so the site's pages and this profile's pages read as one menu (players.css .site-nav.has-tabs).
  function joinPageTabs() {
    const nav = document.querySelector(".site-nav");
    const tabs = document.querySelector(".page-tabs");
    if (!nav || !tabs || nav.contains(tabs)) return;
    nav.querySelector(".site-browse").after(tabs);
    nav.classList.add("has-tabs");
    document.documentElement.classList.add("tabs-joined");
    if (typeof syncFilterBarOffset === "function") syncFilterBarOffset();
    if (typeof syncPageTabsCue === "function") syncPageTabsCue();
  }

  function showError() {
    window.SmsSpeed?.failed();
    showFallback("Something went wrong loading this profile. Please try again later.");
  }

  function loadAppScript() {
    const script = document.createElement("script");
    script.src = "/app.js";
    // A link to another tab leaves profile-loading on until the Overview is drawn, so the class alone
    // would keep the note.
    script.onload = removeLoadingNoteWhenDrawn;
    script.onerror = () => { removeLoadingNote(); window.SmsSpeed?.failed(); };
    document.body.appendChild(script);
  }

  // ---- Hand-written pages (/<name>) ------------------------------------------
  //
  // site/pages/<name>.html, published as /page-<name>.html (build_site.py),
  // is plain HTML written by hand, so it's inserted as markup. Its <h1> names
  // the browser tab. Links that open a new tab get rel="noopener".

  async function fetchFragment(url) {
    try {
      const resp = await fetch(url);
      return resp.ok ? await resp.text() : null;
    } catch (e) {
      return null;
    }
  }

  function fragment(html, className) {
    const section = el("section", { className });
    section.innerHTML = html;
    section.querySelectorAll("a[target=_blank]").forEach(a => { a.rel = "noopener"; });
    return section;
  }

  async function showSitePage(name, postId) {
    // The dashboard's markup, which the bundle wires up at load; the OP runs page keeps it hidden.
    const dashboard = name === "op-runs" ? document.getElementById("main-content")?.innerHTML : "";
    showFallback("");
    const html = await fetchFragment(`/page-${name}.html`);
    if (html === null) {
      window.SmsSpeed?.failed();
      showFallback("There's no page at this address.");
      document.getElementById("main-content")?.append(el("p", {}, [el("a", { href: "/players", textContent: "Find a player" })]));
      return;
    }
    // Any bar entry pointing at this page, whether it is a plain .site-link
    // (about) or the Upload page's button (upload.css).
    document.querySelectorAll(`.site-browse a[href='/${name}'], .site-links a[href='/${name}']`)
      .forEach(a => a.setAttribute("aria-current", "page"));
    const main = document.getElementById("main-content");
    if (!main) return;
    const section = fragment(html, "site-page");
    const heading = section.querySelector("h1");
    const title = heading?.textContent.trim();
    if (title) document.title = title.includes("Slay My Stats") ? title : `${title} — Slay My Stats`;
    if (heading) { heading.remove(); showBand("title", title); }
    main.textContent = "";
    main.append(section);
    window.noteView();
    // The Upload page's signed-in panel goes into this page (site/upload.js).
    if (window.placeUploadPanel) window.placeUploadPanel();
    // What's new: reactions, requests, and the post a /whats-new/<id> link names (site/whats-new.js).
    if (name === "whats-new" && window.placeWhatsNew) window.placeWhatsNew(section, postId);
    // Players: the roster of every profile (see placeRoster).
    if (name === "players") {
      const placed = placeRoster(section.querySelector("#players-roster"));
      keepScrollSpot(placed);
      whenPlaced(name, placed);
    }
    // OP runs: every OP win of every player (see placeOpRuns).
    else if (name === "op-runs") {
      const placed = placeOpRuns(section.querySelector("#op-runs"), dashboard);
      keepScrollSpot(placed);
      whenPlaced(name, placed);
    }
    // Hall of Fame: the top runs per record (see placeHallOfFame).
    else if (name === "hall-of-fame") whenPlaced(name, placeHallOfFame(section.querySelector("#hall-of-fame")));
    // Tips: curated advice from videos, filtered by character, topic and creator (see placeTips).
    else if (name === "tips") placeTips(section.querySelector("#tips"));
    // Feedback: the board of every note (site/feedback.js), which reports its own first list.
    else if (name === "feedback") window.placeFeedbackBoard?.(section.querySelector("#feedback-board"));
    else window.SmsSpeed?.shown();
  }

  // A page whose content is drawn once its file is in; false means there was nothing to draw it from.
  function whenPlaced(name, placing) {
    placing.then(ok => (ok === false ? window.SmsSpeed?.failed() : window.SmsSpeed?.shown(name)),
      error => { window.SmsSpeed?.failed(); throw error; });
  }

  // ---- Page views ------------------------------------------------------------
  //
  // One tiny GET of /seen.txt for each page or tab shown, its query naming which:
  // p (the path), t (a player page's tab), r (Run Detail's run). Nothing reads the
  // reply: CloudFront's access logs keep the request, and the morning digest counts
  // them (infra/lambda/ingest/views.py). It sends nothing else and stores nothing in
  // the browser. no-store so a repeat view isn't answered from the browser's cache,
  // which would leave no log line. The one global boot.js adds besides DATA, since
  // app.js calls it on every tab switch (showPage) and run shown (syncRunHash).
  let lastView = "";
  window.noteView = function (tab, run) {
    // Our own browser checks are not visitors, and WebKit's user agent does not give it away to views.py.
    if (navigator.webdriver) return;
    const q = new URLSearchParams({ p: location.pathname.replace(/(.)\/$/, "$1") });
    if (tab) q.set("t", tab);
    if (run != null) q.set("r", String(run));
    const key = q.toString();
    if (key === lastView) return;  // the same view reported twice in a row
    lastView = key;
    fetch(`/seen.txt?${key}`, { cache: "no-store", keepalive: true }).catch(() => {});
  };

  // ---- A linked run's game data ----------------------------------------------

  // Which catalog draws a run of a game build: its own build exactly, else the approved mapping, else the latest
  // (both marked approximate). isDefault: the /catalog.json that loaded says it holds that data (its gameBuild,
  // build_site.py); around a deploy it and the index can be from different releases. The same rule as
  // resolve() in tools/game_builds.py; js/game-builds.js calls it too.
  window.catalogChoice = function (idx, build, defaultBuild) {
    const pick = (name, approximate) => ({ build: name, file: idx.builds[name].catalog, approximate,
      isDefault: name === idx.latest && defaultBuild === name });
    // A data-only build (no saved art) has its own exact data and borrows art from artFrom: no tag.
    if (idx.builds[build]) return pick(build, false);
    const mapped = idx.mappings?.[build];
    if (mapped && idx.builds[mapped]) return pick(mapped, true);
    return pick(idx.latest, true);
  };
  // end catalogChoice

  // A link to a run asks for that run's catalog as soon as the month holding it is in, not after the last one.
  function catalogAsker(index, loaded) {
    const linked = location.hash.match(/^#detail\/(\d+)(?:\/|$)/);
    if (!linked) return () => {};
    let asked = false;
    // Only a head start: whatever goes wrong here, the months still load and the bundle asks again.
    return runs => { try {
      const run = !asked && runs?.find(r => r.ts === +linked[1]);
      if (!run) return;
      asked = true;
      // The header's portrait, held so the <img> drawn after the last month takes this request over.
      const src = loaded.charIcons?.[run.char]?.select;
      if (src) window.earlyPortrait = Object.assign(new Image(), { fetchPriority: "high", src });
      if (!index?.latest) return;
      const want = window.catalogChoice(index, run.build, loaded.gameBuild);
      if (want.isDefault) return;
      const early = window.earlyGameData = { file: want.file, done: false, catalog: null };
      early.promise = fetch("/" + want.file).then(r => (r.ok ? r.json() : null)).catch(() => null)
        .then(catalog => Object.assign(early, { done: true, catalog }).catalog);
    } catch (e) { console.warn("early game data", e); } };
  }

  // ---- Entry point ---------------------------------------------------------

  async function main() {
    wireMoreMenu();
    if (location.pathname === "/" || location.pathname === "/index.html") {
      showFinder();
      window.noteView();
      return;
    }
    // A What's new post's own link, /whats-new/<post id>: the page, at that post.
    const post = location.pathname.match(/^\/whats-new\/([a-z0-9]+(?:-[a-z0-9]+)*)\/?$/);
    if (post) {
      showSitePage("whats-new", post[1]);
      return;
    }
    // Hand-written pages: one path segment, lowercase letters, digits and
    // dashes (build_site.py enforces the same for file names).
    const page = location.pathname.match(/^\/([a-z0-9]+(?:-[a-z0-9]+)*)\/?$/);
    if (page && page[1] !== "u") {
      showSitePage(page[1]);
      return;
    }
    // Strict match: /u/<a-z0-9>[-<n>], optional trailing slash. Any case is
    // accepted for people typing it, and the address bar corrected.
    const match = location.pathname.match(/^\/u\/([a-z0-9]{1,32}(?:-[1-9][0-9]{0,5})?)\/?$/i);
    if (!match) {
      showNoProfile();
      return;
    }
    const slug = match[1].toLowerCase();
    if (match[1] !== slug) history.replaceState(null, "", `/u/${slug}` + location.search + location.hash);
    reserveProfileLayout();
    // Whether the profile has linked multiplayer runs decides if the Partners tab is in the bar, so the tabs
    // join it once that is known (the bar is already laid out for them, site/players.css), and no tab
    // arrives late and pushes the others sideways.
    const coopPromise = loadCoopLinks(slug);
    coopPromise.then(links => {
      if (!document.documentElement.classList.contains("profile-loading")) return;
      const tab = document.getElementById("tab-partners");
      if (tab && Object.values(links).some(link => link && Array.isArray(link.with) && link.with.length)) tab.style.display = "";
      joinPageTabs();
    });

    let catalogResp, userResp, gameBuilds, confirmedVersions;
    try {
      [catalogResp, userResp, gameBuilds, confirmedVersions] = await Promise.all([
        fetchCatalog(),
        fetch(`/users/${slug}.json.gz`, { cache: "no-cache" }),
        fetchBuildsIndex(),
        fetchConfirmedVersions(),
      ]);
    } catch (e) {
      showError();
      return;
    }

    // Check the blob's own status first — a missing/forbidden profile is a
    // known, expected case with its own message, regardless of how the
    // catalog fetch went.
    if (userResp.status === 403 || userResp.status === 404) {
      showNoProfile();
      return;
    }
    if (!catalogResp.ok || !userResp.ok) {
      showError();
      return;
    }

    let catalog, userDoc;
    try {
      [catalog, userDoc] = await Promise.all([catalogResp.json(), userResp.json()]);
    } catch (e) {
      showError();
      return;
    }

    // For the header's run count and last upload, from the same index the bar's
    // search and the root page's "Players" card use -- so all three show the same
    // number. The profile document itself carries only
    // {name, months, no_raw, parser}. Show the name while the history loads.
    showPlayerName(userDoc.name, null);
    const profileIndex = loadIndex().then(index => {
      const entry = index?.players?.find(p => p.slug === slug);
      if (entry) showPlayerName(userDoc.name, entry);
      return index;
    });

    let runs, links, index;
    try {
      const [history, partners, players, benchmark] = await Promise.all([
        loadRuns(slug, userDoc, catalogAsker(gameBuilds, catalog)).then(history => { window.SmsSpeed?.data(); return history; }), coopPromise, profileIndex, loadFightBenchmark(),
      ]);
      [runs, links, index] = [history, partners, players];
      if (benchmark) catalog.fightDemand = benchmark;
    } catch (e) {
      showError();
      return;
    }

    if (!runs.length) {
      showNoRuns();
      return;
    }
    attachCoopLinks(runs, links, index);
    window.DATA = buildData(catalog, runs);
    window.DATA.gameBuilds = gameBuilds;
    window.DATA.confirmedVersions = confirmedVersions;
    window.DATA.profile = { slug, name: userDoc.name };
    loadAppScript();
  }

  async function loadFightBenchmark() {
    if (!["slay-my-stats.com", "gamma.slay-my-stats.com"].includes(location.hostname)) return null;
    const bundled = (why) => {
      console.warn(`Live rating cutoffs unavailable (${why}); using the cutoffs bundled at build time.`);
      return null;
    };
    try {
      const response = await fetch("/users/_fight-demand.json.gz", {
        cache: "no-cache", signal: AbortSignal.timeout(1500),
      });
      if (!response.ok) return bundled(`HTTP ${response.status}`);
      const benchmark = await response.json();
      return benchmark?.encounters && benchmark?.cuts ? benchmark : bundled("unexpected shape");
    } catch (e) {
      return bundled(e?.name || "fetch failed");
    }
  }

  // The other players' copies of this profile's co-op runs:
  // /users/<slug>/_coop.json.gz, {"runs": {"<ts>": {"i", "with": [{"slug", "ts", "i"}]}}},
  // written by the ingest Lambda for games where every linked player shared their party's
  // Steam IDs (which it never publishes). It changes whenever a partner uploads, so it is
  // revalidated on every visit. Missing (no linked runs yet) or unreadable means no links.
  async function loadCoopLinks(slug) {
    try {
      const resp = await fetch(`/users/${slug}/_coop.json.gz`, { cache: "no-cache" });
      return resp.ok ? ((await resp.json()).runs || {}) : {};
    } catch (e) {
      return {};
    }
  }

  // Puts each link on its run as run.coop = {i, with: [{slug, name, ts, i}]}: i is the
  // party slot (the order of run.party) of this profile's player and of each partner,
  // the name the partner's current one from the player list.
  function attachCoopLinks(runs, links, index) {
    const names = Object.fromEntries(((index && index.players) || []).map(p => [p.slug, p.name]));
    for (const run of runs) {
      const link = run.mp && links[run.ts];
      if (!link || !Array.isArray(link.with) || !link.with.length) continue;
      run.coop = { i: link.i, with: link.with.map(w => ({ slug: w.slug, ts: w.ts, i: w.i, name: names[w.slug] || w.slug })) };
    }
  }

  // app.js's readers of month files use it too.
  window.fetchMonth = fetchMonth;

  // Every run on a profile, oldest first. The summary lists its months; each
  // month's runs are in /users/<slug>/<YYYY-MM>.json.gz, fetched all at once.
  // An emptied month is deleted before the summary is rewritten, so for a few
  // seconds a listed month can be missing: wait, read the summary again and load
  // what it now lists, at most twice, then give up. A profile from before month
  // files has its runs in the summary itself.
  async function loadRuns(slug, userDoc, seen = () => {}) {
    let doc = userDoc;
    for (let retries = 0; ; retries++) {
      if (!doc.months) { seen(doc.runs); return doc.runs || []; }
      const names = Object.keys(doc.months).sort();
      const months = await downloadMonths(names.map(m => `/users/${slug}/${m}.json.gz`), seen);
      if (!months.includes(null)) return months.flat();
      if (retries === 2) throw new Error(`month files missing: ${names.filter((m, i) => months[i] === null).join(", ")}`);
      await new Promise(done => setTimeout(done, 2000));
      // The signal covers the body too.
      const resp = await fetch(`/users/${slug}.json.gz`, { cache: "no-cache", signal: AbortSignal.timeout(15000) });
      if (!resp.ok) throw new Error(`summary of ${slug}: ${resp.status}`);
      doc = await resp.json();
      if (!doc.months && !Array.isArray(doc.runs)) throw new Error(`summary of ${slug}: no months and no runs`);
    }
  }

  // The runs in each month file, in the order of urls, null for a missing one.
  // A download can start and then stop sending. A silent one is left running,
  // since it may be about to finish, and a backup is raced against it; the first
  // complete file wins.
  async function downloadMonths(urls, seen = () => {}) {
    const TICK_MS = 500;
    // Until a month byte arrives, a very slow line may still be busy with app.js on
    // the same connection, which the clock can't hear, so both limits are longer.
    const FIRST_BYTE_MS = 15000;      // silence before backups, while nothing has arrived
    const QUIET_MS = 4000;            // silence before backups, once something has
    const FIRST_GIVE_UP_MS = 60000;   // silence before the error page, while nothing has arrived
    const GIVE_UP_MS = 30000;         // silence before the error page, once something has
    const TRIES = [
      // Downloads the file only when the browser holds no copy of this version.
      (url, signal) => fetchMonth(url, { signal }),
      // "reload" skips a half-written cached copy. Without credentials the browser
      // opens a separate connection: every request shares one HTTP/2 connection,
      // and a backup on it could sit behind the same stall.
      (url, signal) => fetch(url, { cache: "reload", credentials: "omit", signal }),
      // For a server that refuses the request without its sign-in cookie.
      (url, signal) => fetch(url, { cache: "reload", signal }),
    ];
    const live = new Set();      // the AbortController of each request in progress
    const unbacked = new Set();  // asks a month still waiting on its first request to back it up
    let ticks = 0, heard = false, unheard = 0, over = false, giveUp;
    const silent = new Promise((_, reject) => { giveUp = reject; });

    // One clock for all months: HTTP/2 may send the files one after another on a
    // slow line, so one file being silent while others move is not a stall. It
    // counts ticks, not wall time, so a page busy parsing or a sleeping laptop is
    // not taken for one.
    const hear = () => { ticks = 0; heard = true; };
    const clock = setInterval(() => {
      // A download read with text() reports no progress, so it never counts as silent.
      if (unheard) return hear();
      const quiet = ++ticks * TICK_MS;
      if (quiet > (heard ? GIVE_UP_MS : FIRST_GIVE_UP_MS)) giveUp(new Error("month files: nothing arriving"));
      else if (quiet > (heard ? QUIET_MS : FIRST_BYTE_MS)) unbacked.forEach(ask => ask());
    }, TICK_MS);

    // Parsed only when complete, so a dropped request leaves nothing behind.
    const readJson = async resp => {
      if (!resp.body) {
        unheard++;
        try { return JSON.parse(await resp.text()); } finally { unheard--; }
      }
      const reader = resp.body.getReader(), decoder = new TextDecoder();
      let text = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) return JSON.parse(text + decoder.decode());
        hear();
        text += decoder.decode(value, { stream: true });
      }
    };

    // The month's runs, or null for a 403/404.
    const get = async (url, send, signal) => {
      const resp = await send(url, signal);
      hear();
      // An unread body would hold its stream open.
      if (!resp.ok) resp.body?.cancel().catch(() => {});
      if (resp.status === 403 || resp.status === 404) return null;
      if (!resp.ok) throw new Error(`${url}: ${resp.status}`);
      return (await readJson(resp)).runs || [];
    };

    const month = url => new Promise((resolve, reject) => {
      const mine = [];  // this month's AbortControllers
      let done = false, asked = false, backedUp = false;
      let firstFailed = false, lastFailed = false, missing = false;

      const finish = (settle, value) => {
        done = true;
        unbacked.delete(ask);
        mine.forEach(abort => abort.abort());
        settle(value);
      };
      const request = n => {
        const abort = new AbortController();
        mine.push(abort);
        live.add(abort);
        get(url, TRIES[n], abort.signal).then(runs => {
          live.delete(abort);
          if (done || over) return;
          if (runs) return finish(resolve, runs);
          // The first request can say a month is missing. Without
          // credentials a 403/404 proves nothing (gamma needs its sign-in cookie).
          if (n === 0) return finish(resolve, null);
          if (n === 2) missing = true;
          failed(n, new Error(`${url}: missing`));
        }, error => {
          live.delete(abort);
          if (!done && !over) failed(n, error);
        });
      };
      const backUp = () => {
        if (done || over || backedUp) return;
        backedUp = true;
        unbacked.delete(ask);
        request(1);
      };
      const ask = () => {
        if (asked) return;
        asked = true;
        // Sent even if bytes arrive meanwhile: they can be another month's backup,
        // on a new connection, while this one stays frozen.
        setTimeout(backUp, 100 + Math.random() * 500);
      };
      const failed = (n, error) => {
        if (n === 0) { firstFailed = true; backUp(); }
        if (n === 1) request(2);
        if (n === 2) lastFailed = true;
        if (firstFailed && lastFailed) finish(missing ? resolve : reject, missing ? null : error);
      };

      unbacked.add(ask);
      request(0);
    });

    try {
      return await Promise.race([Promise.all(urls.map(url => month(url).then(runs => { seen(runs); return runs; }))), silent]);
    } finally {
      // After a failure other requests are still going: stop them too.
      over = true;
      clearInterval(clock);
      live.forEach(abort => abort.abort());
    }
  }

  // A month file, which can be rewritten behind the same address and carries a
  // year of max-age. A HEAD asks which version the server has, and the GET names
  // it in the address, so the address changes exactly when the content does and
  // the browser may keep each one. Asking the browser to revalidate instead
  // ("no-cache") made iPhone Safari download the whole file on every visit.
  // A HEAD that isn't ok is returned as the answer. A file rewritten between the
  // two would be kept under the old version's address, and an undone release can
  // bring that version back, so a GET that answers with another ETag (from the
  // server or the browser's copy) is dropped for a "reload" of the plain address.
  async function fetchMonth(url, { signal } = {}) {
    const head = await fetch(url, { method: "HEAD", cache: "no-store", signal });
    if (!head.ok) return head;
    const version = resp => (resp.headers.get("ETag") || "").replace(/^W\//, "").replace(/"/g, "");
    const etag = version(head);
    if (!etag) return fetch(url, { cache: "no-cache", signal });
    const resp = await fetch(`${url}?v=${encodeURIComponent(etag)}`, { signal });
    const got = version(resp);
    if (!resp.ok || !got || got === etag) return resp;
    resp.body?.cancel().catch(() => {});
    return fetch(url, { cache: "reload", signal });
  }

  main();

})();
