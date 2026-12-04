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
    return [...new Set([...Object.keys(catalog.charColorMap), ...runs.map(r => r.char)])].sort();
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
      cardChar: catalog.cardChar,
      cardCoop: catalog.cardCoop || [],
      cardVariants: catalog.cardVariants,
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

  // ---- Player search (in the site bar, on every page) -----------------------
  //
  // /users/_index.json.gz lists every profile as {slug, name, runs, updated}
  // (no Steam IDs), small enough to search in the browser. The field sits in the
  // site bar with its matches dropping down under it, so it is in the same place
  // on every page, and the root page can open on the stats instead of on a panel
  // of intro copy.
  const FINDER_LIMIT = 50;
  // Search ignores case and accents (the bar's search and the Players page).
  const fold = t => String(t).toLowerCase().normalize("NFKD").replace(/\p{M}/gu, "");
  const DAY = 86400;  // seconds; an empty search lists the players who uploaded within one

  // "updated" is epoch seconds, stamped by the ingest Lambda when it takes an
  // upload (infra/lambda/ingest/handler.py), so it dates the upload, not the
  // run. The short form keeps a search row to one line on a phone, where it
  // shares that line with the name and the run count.
  const whenLabel = (ts, long) => !ts ? "" : new Date(ts * 1000).toLocaleDateString(undefined,
    long ? { day: "numeric", month: "short", year: "numeric" }
         : { day: "numeric", month: "short" });

  // One fetch per page load. The bar's search wants this list, the root page's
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

  // Built once however many times it is asked for: main() wants it on every
  // route, and the root page asks again for the list its stats need.
  let navSearch = null;
  function showNavSearch() {
    if (!navSearch) navSearch = buildNavSearch();
    return navSearch;  // the player list, or null when the index wouldn't load
  }

  async function buildNavSearch() {
    const brand = document.querySelector(".site-nav .site-brand");
    if (!brand) return null;
    const input = el("input", { type: "search", className: "finder-input", id: "finder-input",
                               placeholder: "Search players", autocomplete: "off", spellcheck: false });
    const list = el("ul", { className: "finder-list", id: "finder-list" });
    const count = el("p", { className: "finder-count", role: "status" });
    const search = el("div", { className: "nav-search" }, [
      el("label", { htmlFor: "finder-input", className: "finder-label", textContent: "Search players" }),
      input,
      el("div", { className: "finder-drop" }, [count, list]),
    ]);
    brand.after(search);

    // The matches are a dropdown, so they take up room only while they are being
    // read. Closing on blur would race the click on a result -- the field loses
    // focus before the link's click lands -- so close on a press outside the
    // search, or on Escape. Wired before the fetch so the field answers at once.
    const setOpen = open => search.classList.toggle("open", open);
    input.addEventListener("focus", () => setOpen(true));
    input.addEventListener("input", () => setOpen(true));
    input.addEventListener("keydown", e => { if (e.key === "Escape") { setOpen(false); input.blur(); } });
    document.addEventListener("pointerdown", e => { if (!search.contains(e.target)) setOpen(false); });

    const index = await loadIndex();
    if (index === null) {
      // The field is the only thing that can report this now -- the count line
      // is inside the dropdown, which never opens without a list to show.
      count.textContent = "Couldn't load the player list. Please try again later.";
      input.disabled = true;
      input.placeholder = "Player list unavailable";
      return null;
    }
    const players = index.players || [];
    if (!players.length) {
      count.textContent = "No one has uploaded yet — be the first.";
      input.disabled = true;
      input.placeholder = "No players yet";
      return players;
    }
    // Most recently active first.
    players.sort((a, b) => (b.updated || 0) - (a.updated || 0));

    const render = () => {
      const q = fold(input.value.trim());
      const qSlug = q.replace(/[^a-z0-9]/g, "");
      // Nothing typed: only whoever uploaded in the last day. Typed: everyone.
      const since = Date.now() / 1000 - DAY;
      const hits = !q ? players.filter(p => (p.updated || 0) >= since)
        : players.filter(p => fold(p.name).includes(q) || (qSlug && p.slug.includes(qSlug)));
      list.textContent = "";
      for (const p of hits.slice(0, FINDER_LIMIT)) {
        const runs = `${p.runs} run${p.runs === 1 ? "" : "s"}`;
        const updated = whenLabel(p.updated);
        list.append(el("li", {}, [
          el("a", { href: `/u/${p.slug}` }, [
            el("span", { className: "finder-name", textContent: p.name }),
            el("span", { className: "finder-runs", textContent: updated ? `${runs} · ${updated}` : runs }),
          ]),
        ]));
      }
      count.textContent = q && !hits.length ? "No players match." : "";
      list.append(el("li", { className: "finder-all" }, [el("a", { href: "/players", textContent: "All players →" })]));
    };
    input.addEventListener("input", render);
    render();
    return players;
  }

  // ---- Players roster (/players) ---------------------------------------------
  //
  // MOCK: the browser fetches every player's month files and counts them here.
  // rosterEntry() is the one place the numbers are worked out, from a run list
  // and a reader for a run's rating, returning plain numbers, so it can move
  // server-side (next to the index) without the page changing.
  // The six characters, in the order every card shows them.
  const ROSTER_CHARS = ["IRONCLAD", "SILENT", "DEFECT", "NECROBINDER", "REGENT", "FOOL"];

  // Plain numbers from one player's runs: wins (all modes), OP runs, the newest
  // run's start (ts), and per character the highest ascension won in standard
  // mode (bestAsc) and whether a Dread run was won (dread). Dread gets no rating.
  function rosterEntry(runs, readingOf) {
    const out = { runs: runs.length, wins: 0, a10: 0, dreadWins: 0, op: 0, newest: 0, bestAsc: {}, dread: {}, played: {} };
    for (const run of runs) {
      out.newest = Math.max(out.newest, run.ts || 0);
      out.played[run.char] = true;
      if (run.won) out.wins++;
      if (run.won && run.asc === 10 && (run.mode === "standard" || run.mode === "dread")) out.a10++;
      if (run.won && run.mode === "dread") { out.dread[run.char] = true; out.dreadWins++; }
      if (run.mode === "dread") continue;
      if (run.won && run.mode === "standard" && !(out.bestAsc[run.char] >= run.asc)) out.bestAsc[run.char] = run.asc;
      const reading = readingOf(run);
      if (reading && reading.op) out.op++;
    }
    return out;
  }

  // The profile app (/app.js) is what knows how to rate a run, and it only
  // starts on a profile page. For the mock, one profile loads in a hidden frame
  // and its runReadingOf / keepBarsHtml do the work, so the ratings are the
  // profile pages' own.
  // The fight benchmark the profile page reads (loadFightBenchmark) is put into
  // the frame's DATA, whichever host this is, since the ratings need it.
  function loadRater(slug, benchmark) {
    return new Promise((resolve, reject) => {
      const frame = el("iframe", { src: `/u/${slug}`, hidden: true, tabIndex: -1 });
      frame.setAttribute("aria-hidden", "true");
      document.body.append(frame);
      const started = Date.now();
      const tick = setInterval(() => {
        let w = null;
        try { w = frame.contentWindow; } catch (e) { /* not ready */ }
        if (w && w.eval && w.DATA) {
          try {
            if (benchmark) w.DATA.fightDemand = benchmark;
            const readingOf = w.eval("runReadingOf"), bars = w.eval("keepBarsHtml");
            clearInterval(tick);
            resolve({ readingOf, bars });
            return;
          } catch (e) { /* the script is still loading */ }
        }
        if (Date.now() - started > 60000) { clearInterval(tick); reject(new Error("no rater")); }
      }, 100);
    });
  }

  // The same month list a profile uses: /users/<slug>.json.gz names the months,
  // /users/<slug>/<month>.json.gz holds each month's runs.
  async function loadPlayerRuns(slug) {
    try {
      const resp = await fetch(`/users/${slug}.json.gz`, { cache: "no-cache" });
      if (!resp.ok) return [];
      const doc = await resp.json();
      if (!doc.months) return doc.runs || [];
      const parts = await Promise.all(Object.keys(doc.months).sort().map(async m => {
        const r = await fetch(`/users/${slug}/${m}.json.gz`);
        return r.ok ? ((await r.json()).runs || []) : [];
      }));
      return parts.flat();
    } catch (e) {
      return [];
    }
  }

  // A row of buttons, one pressed at a time: [value, children, tip?] each. Returns the group
  // element and mark(value), which presses one. Used by the Players roster and the OP runs page.
  function segmented(options, current, onPick) {
    const group = el("div", { className: "roster-seg", role: "group" });
    const buttons = options.map(([value, kids, tip]) => {
      const b = el("button", { type: "button", className: "roster-seg-btn" }, kids);
      if (tip) { b.setAttribute("data-tip", tip); b.setAttribute("aria-label", tip); }
      b.addEventListener("click", () => onPick(value));
      group.append(b);
      return [value, b];
    });
    const mark = value => buttons.forEach(([v, b]) => b.setAttribute("aria-pressed", String(v === value)));
    mark(current);
    return { group, mark };
  }

  async function placeRoster(host) {
    if (!host) return;
    const [index, catalog] = await Promise.all([
      loadIndex(),
      fetch("/catalog.json").then(r => (r.ok ? r.json() : {})).catch(() => ({})),
    ]);
    const players = (index && index.players) || [];
    if (!players.length) return;
    const started = performance.now();
    const biggest = players.reduce((a, b) => ((b.runs || 0) > (a.runs || 0) ? b : a));
    const benchmark = await fetch("/users/_fight-demand.json.gz", { cache: "no-cache" })
      .then(r => (r.ok ? r.json() : null)).catch(() => null);
    const rater = await loadRater(biggest.slug, benchmark && benchmark.cuts ? benchmark : null).catch(() => null);
    const readingOf = rater ? rater.readingOf : () => null;
    const bars = rater ? rater.bars : () => "";
    const charIcons = catalog.charIcons || {};
    const charName = c => titleCaseId(stripPrefix(c || "", "CHARACTER."));

    const entries = await Promise.all(players.map(async p => {
      const e = rosterEntry(await loadPlayerRuns(p.slug), readingOf);
      return Object.assign(e, { slug: p.slug, name: p.name, updated: p.updated || 0 });
    }));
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
      const op = el("div", { className: "rs-tile" });
      op.innerHTML = `<span class="rs-big">${bars("op", 4, "OP")}<b>${e.op}</b></span><span class="rs-label">OP runs</span>`;
      const wins = el("div", { className: "rs-tile" });
      wins.innerHTML = `<span class="rs-big"><b>${e.wins}</b></span><span class="rs-label">All wins</span>`;
      const a10 = el("div", { className: "rs-tile" });
      a10.innerHTML = `<span class="rs-big"><b>${e.a10}</b></span><span class="rs-label">A10 wins</span>`;
      const dw = el("div", { className: "rs-tile" });
      dw.innerHTML = `<span class="rs-big"><b>${e.dreadWins}</b></span><span class="rs-label">Dread wins</span>`;
      return el("a", { className: "roster-card", href: `/u/${e.slug}` }, [
        el("div", { className: "rs-name", textContent: e.name }),
        el("div", { className: "rs-strip" }, cells),
        el("div", { className: "rs-tiles" }, [a10, dw, wins, op]),
      ]);
    };

    const input = el("input", { type: "search", className: "finder-input", placeholder: "Search players",
                               autocomplete: "off", spellcheck: false });
    input.setAttribute("aria-label", "Search players");
    const sort = el("select", { className: "roster-sort" }, [
      el("option", { value: "recent", textContent: "Recent" }),
      el("option", { value: "name", textContent: "Name" }),
    ]);
    sort.setAttribute("aria-label", "Sort");

    // Level and character: one choice each, kept in the address (?level=a10&char=fool).
    const query = new URLSearchParams(location.search);
    let level = ["a10", "dread"].includes(query.get("level")) ? query.get("level") : "everyone";
    const charValues = ["any", ...ROSTER_CHARS.map(c => c.toLowerCase()), "all"];
    let char = charValues.includes(query.get("char")) ? query.get("char") : "any";
    const levelSeg = segmented([["everyone", ["Everyone"]], ["a10", ["A10"]], ["dread", ["Dread"]]], level, v => { level = v; render(); });
    const charSeg = segmented([
      ["any", ["Any"]],
      ...ROSTER_CHARS.map(c => [c.toLowerCase(),
        [el("img", { src: (charIcons[c] || {}).icon || "", alt: "" })], charName(c)]),
      ["all", ["All 6"]],
    ], char, v => { char = v; render(); });
    charSeg.group.classList.add("roster-chars");

    const cleared = (e, c) => level === "dread" ? !!e.dread[c] : (e.bestAsc[c] === 10 || !!e.dread[c]);
    const passes = e => {
      const key = ROSTER_CHARS.find(c => c.toLowerCase() === char);
      if (level === "everyone") return !key || !!e.played[key];
      if (char === "any") return ROSTER_CHARS.some(c => cleared(e, c));
      if (char === "all") return ROSTER_CHARS.every(c => cleared(e, c));
      return cleared(e, key);
    };
    const grid = el("div", { className: "roster-grid" });
    const none = el("p", { className: "roster-none", textContent: "No players match.", hidden: true });
    none.setAttribute("role", "status");
    const cards = new Map(entries.map(e => [e, cardFor(e)]));
    const render = () => {
      const q = fold(input.value.trim());
      const qSlug = q.replace(/[^a-z0-9]/g, "");
      const hits = entries.filter(e => (!q || fold(e.name).includes(q) || (qSlug && e.slug.includes(qSlug))) && passes(e));
      // Recent is the newest run, not the index's "updated": a profile rebuild re-stamps that.
      const by = { recent: (a, b) => b.newest - a.newest,
                   name: (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) }[sort.value];
      hits.sort(by);
      grid.textContent = "";
      hits.forEach(e => grid.append(cards.get(e)));
      none.hidden = hits.length > 0;
      levelSeg.mark(level);
      charSeg.mark(char);
      const next = new URLSearchParams(location.search);
      level === "everyone" ? next.delete("level") : next.set("level", level);
      char === "any" ? next.delete("char") : next.set("char", char);
      const qs = next.toString();
      history.replaceState(null, "", location.pathname + (qs ? `?${qs}` : "") + location.hash);
    };
    window.rosterFilter = { count: () => grid.children.length };
    input.addEventListener("input", render);
    sort.addEventListener("change", render);
    host.textContent = "";
    host.append(el("div", { className: "roster-controls" }, [input, sort, levelSeg.group, charSeg.group]), grid, none);
    render();
  }

  // ---- OP runs (/op-runs) ----------------------------------------------------
  //
  // Every OP win of every player: users/_op-runs.json.gz, built nightly by
  // infra/lambda/ingest/benchmark.py. The tiles, pager and sorts are the profile's OP board
  // (opBoardHtml in js/op-board.js), drawn by the functions of a hidden profile frame as the
  // roster does for ratings; this page adds the search and character controls.
  function loadBoardFrame(slug) {
    return new Promise((resolve, reject) => {
      const frame = el("iframe", { src: `/u/${slug}`, hidden: true, tabIndex: -1 });
      frame.setAttribute("aria-hidden", "true");
      document.body.append(frame);
      const started = Date.now();
      const tick = setInterval(() => {
        try {
          const w = frame.contentWindow;
          if (w && w.eval && w.DATA && w.eval("typeof opBoardHtml") === "function") { clearInterval(tick); resolve(w); return; }
        } catch (e) { /* the script is still loading */ }
        if (Date.now() - started > 60000) { clearInterval(tick); reject(new Error("no board")); }
      }, 100);
    });
  }

  async function placeOpRuns(host) {
    if (!host) return;
    const [index, catalog, doc] = await Promise.all([
      loadIndex(),
      fetch("/catalog.json").then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      fetch("/users/_op-runs.json.gz", { cache: "no-cache" }).then(r => (r.ok ? r.json() : null)).catch(() => null),
    ]);
    const rows = (doc && doc.runs) || [];
    const withRuns = ((index && index.players) || []).filter(p => p.runs > 0);
    if (!rows.length || !withRuns.length) return;
    // The card and relic popouts (js/item-tips.js) read a global DATA, as on the root page.
    window.DATA = buildData(catalog, []);
    // Any profile will do to draw tiles; the smallest loads fastest.
    const w = await loadBoardFrame(withRuns.reduce((a, b) => (b.runs < a.runs ? b : a)).slug).catch(() => null);
    if (!w) return;
    const reading = w.eval("keepRunReadings");
    const runs = rows.map(r => {
      const run = { char: r.char, asc: r.asc, ts: r.ts, mp: !!r.mp, mode: r.mode, won: true,
        finalDeck: r.deck.map(([id, upgrade, props]) => (props ? { id, upgrade, props } : { id, upgrade })),
        finalRelics: r.relics.map(id => ({ id })), records: r.rec || null, player: { slug: r.slug, name: r.name } };
      reading.set(run, { op: true, verdict: "ahead" });  // the file holds OP wins only
      return run;
    });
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

    const state = { char: "all", sort: "newest", page: 0, runs: [] };
    const board = el("div", { className: "chart-box" });
    const none = el("p", { className: "roster-none", textContent: "No players match.", hidden: true });
    none.setAttribute("role", "status");
    const render = () => {
      const q = fold(input.value.trim());
      const qSlug = q.replace(/[^a-z0-9]/g, "");
      const key = char === "any" ? "" : char.toUpperCase();
      const named = runs.filter(r => selected ? r.player.slug === selected
        : !q || fold(r.player.name).includes(q) || (qSlug && r.player.slug.includes(qSlug)));
      state.runs = named.filter(r => !key || r.char === key);
      const phone = window.matchMedia("(max-width: 700px)").matches;
      const html = w.opBoardHtml(state, { tabs: false, heading: false,
        size: w.eval(phone ? "OP_BOARD_PAGE_PHONE" : "OP_BOARD_PAGE") });
      board.innerHTML = html;
      board.hidden = !html;
      none.hidden = !!html;
      charSeg.mark(char);
      // One player named is kept in the address (?player=<slug>), the character too (?char=fool).
      const slugs = new Set(named.map(r => r.player.slug));
      const next = new URLSearchParams(location.search);
      slugs.size === 1 ? next.set("player", [...slugs][0]) : next.delete("player");
      char === "any" ? next.delete("char") : next.set("char", char);
      const qs = next.toString();
      history.replaceState(null, "", location.pathname + (qs ? `?${qs}` : "") + location.hash);
    };
    input.addEventListener("input", () => { selected = ""; state.page = 0; render(); });
    board.addEventListener("change", e => {
      if (e.target.closest(".opb-sort")) { state.sort = e.target.value; state.page = 0; render(); }
    });
    // A tile opens its run on the player's profile; the player's name is its own link.
    const open = tile => { location.href = `/u/${encodeURIComponent(tile.dataset.slug)}#detail/${tile.dataset.ts}`; };
    board.addEventListener("click", e => {
      const go = e.target.closest("[data-page]");
      if (go && !go.disabled) {
        state.page = +go.dataset.page; render();
        if (board.getBoundingClientRect().top < 0) board.scrollIntoView({ block: "start" });
        return;
      }
      const tile = e.target.closest(".opb-tile");
      if (tile && !e.target.closest("a")) open(tile);
    });
    board.addEventListener("keydown", e => {
      const tile = e.target.closest?.(".opb-tile");
      if (tile && e.target === tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); open(tile); }
    });
    host.textContent = "";
    host.append(el("div", { className: "roster-controls" }, [input, charSeg.group]), board, none);
    render();
  }

  // ---- The root page: the hero, then the stats -------------------------------
  async function showFinder() {
    showFallback("");
    const main = document.getElementById("main-content");
    if (!main) return;
    // site/home-intro.html. It sits above the stats; if the fetch fails this
    // stays an empty div, which costs nothing.
    const intro = el("div", { className: "finder-intro" });
    fetchFragment("/home-intro.html").then(html => {
      if (html === null) return;
      const hero = fragment(html, "finder-intro");
      offerOwnPage(hero);
      intro.replaceWith(hero);
    });
    main.textContent = "";
    main.append(intro);
    // The same list the bar's search just loaded.
    const players = await showNavSearch();
    // A sign-in that arrived on /#upload has taken #main-content in the meantime.
    if (window.uploadPanelActive) return;
    if (players && players.length) {
      await showShowcase(main);
      await showSiteStats(main);
      showRecentUploads(main, players);
    }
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
  // The same list the bar's search sorts, shown without having to open its
  // dropdown: the front door should send someone who just uploaded straight to
  // their own page. Capped, because the block is read on a phone.
  const RECENT_LIMIT = 5;

  function showRecentUploads(main, players) {
    const recent = [...players]
      .sort((a, b) => (b.updated || 0) - (a.updated || 0))
      .slice(0, RECENT_LIMIT);
    if (!recent.length) return;
    main.append(el("section", { className: "site-list recent-uploads" }, [
      el("h3", { textContent: "Recent uploads" }),
      el("p", { className: "site-note", textContent: "Most recent first." }),
      el("ul", {}, recent.map(p => el("li", {}, [
        el("a", { href: `/u/${p.slug}` }, [
          el("span", { className: "site-row-name", textContent: p.name }),
          el("span", { className: "recent-meta", textContent:
            `${p.runs} run${p.runs === 1 ? "" : "s"} · updated ${whenLabel(p.updated, true)}` }),
        ]),
      ]))),
    ]));
  }

  // ---- Showcase (the root page, under the hero) -------------------------------
  //
  // /users/_showcase.json.gz holds 30 days of winning runs. Each mode has its own
  // top 30 per figure tab and all matches for the other tabs, 10 to a page. A tab with no runs
  // in any mode is left out. A row leads with its character's head and
  // colour (from /catalog.json, as the stats below use) and ends with the deck's synergy names
  // (r.syn; a row from an older file has none).
  const SHOWCASE_PAGE = 10;  // rows per view; a tab with more gets Prev / Next
  const SHOWCASE_TABS = [
    ["op", "OP runs", null],
    ["boss_no_damage", "Flawless final boss", null, "The player shown took 0 damage in the final boss fight."],
    ["held", "Peak Block in a turn", n => `${n} Block`],
    ["hit", "Biggest hit in a turn", n => `${n} damage`],
    ["deck", "Most cards in a deck", n => `${n} cards`],
  ];

  async function showShowcase(main) {
    let data;
    try {
      const resp = await fetch("/users/_showcase.json.gz", { cache: "no-cache" });
      if (!resp.ok) return;
      data = await resp.json();
    } catch (e) {
      return;  // extra, like the stats
    }
    let catalog = {};
    try {
      const c = await fetch("/catalog.json");
      if (c.ok) catalog = await c.json();
    } catch (e) {
      // the rows still draw, without a head or colour
    }
    const tabs = SHOWCASE_TABS.filter(([key]) => (data[key] || []).length);
    if (!tabs.length) return;
    const modeLabels = { all: "All runs", solo: "Solo", multiplayer: "Multiplayer" };
    let selectedMode = "all";
    const modeFilter = el("div", { className: "showcase-mode-filter", hidden: !data.modes, role: "group" }, [
      el("span", { textContent: "Mode" }),
    ]);
    modeFilter.setAttribute("aria-label", "Mode");
    for (const [value, textContent] of Object.entries(modeLabels)) {
      const button = el("button", { type: "button", value, textContent });
      button.setAttribute("aria-pressed", String(value === selectedMode));
      button.addEventListener("click", () => {
        if (value === selectedMode) return;
        selectedMode = value;
        modeFilter.querySelectorAll("button").forEach(choice =>
          choice.setAttribute("aria-pressed", String(choice === button)));
        select(current);
      });
      modeFilter.append(button);
    }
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
    const pager = el("div", { className: "showcase-pager", hidden: true });
    let current = null;
    const select = (key, page = 0) => {
      current = key;
      const [, , label, note] = tabs.find(t => t[0] === key);
      const rows = (selectedMode === "all" ? data[key] : data.modes?.[selectedMode]?.[key]) || [];
      const pages = Math.ceil(rows.length / SHOWCASE_PAGE);
      tablist.querySelectorAll("button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === key)));
      panel.hidden = !rows.length;
      categoryNote.hidden = !note || !rows.length;
      categoryNote.textContent = note || "";
      empty.hidden = !!rows.length;
      empty.textContent = rows.length ? "" : `No ${modeLabels[selectedMode].toLowerCase()} runs in this category.`;
      head.replaceChildren(...["Player", "Character", "Ascension", ...(label ? ["Figure"] : []), "Deck synergies", "When"]
        .map(t => el("th", { scope: "col", textContent: t, className: t === "Deck synergies" ? "showcase-syn" : "" })));
      body.replaceChildren(...rows.slice(page * SHOWCASE_PAGE, (page + 1) * SHOWCASE_PAGE).map(r => runRow(r, label)));
      pager.hidden = pages < 2;
      const step = (text, to) => {
        const b = el("button", { type: "button", textContent: text, disabled: to < 0 || to >= pages });
        b.addEventListener("click", () => select(key, to));
        return b;
      };
      pager.replaceChildren(step("Prev", page - 1),
        el("span", { textContent: `${page * SHOWCASE_PAGE + 1}–${Math.min(rows.length, (page + 1) * SHOWCASE_PAGE)} of ${rows.length}` }),
        step("Next", page + 1));
    };
    for (const [key, title] of tabs) {
      const button = el("button", { type: "button", role: "tab", textContent: title });
      button.dataset.tab = key;
      button.addEventListener("click", () => select(key));
      tablist.append(button);
    }
    main.append(el("section", { className: "site-list showcase" }, [
      el("h3", { textContent: "Runs worth a look" }),
      el("p", { className: "site-note", textContent: "Wins from the last 30 days." }),
      modeFilter, tablist, categoryNote, panel, empty, pager,
    ]));
    select(tabs[0][0]);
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

  async function showSiteStats(main) {
    let stats, catalog;
    try {
      const [s, c] = await Promise.all([
        fetch("/users/_stats.json.gz", { cache: "no-cache" }),
        fetch("/catalog.json"),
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

    const num = n => (n || 0).toLocaleString();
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
      card("Runs uploaded", num(stats.allRuns),
        `${num(solo.runs)} solo · ${num(multi.runs)} multiplayer${daily ? ` · ${num(daily)} daily` : ""}`),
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
      node.addEventListener("focus", show);
      node.addEventListener("blur", hideFloatingHtmlTooltip);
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
          `Highest win rate when in the final deck, solo and multiplayer apart. Uncommon and rarer cards in at least ${MIN_RUNS} runs, ranked by the two modes together.`,
          modeRows(ranked(pooled(solo.cards, multi.cards), id => !DULL_RARITIES.has(cardMeta(id).rarity)),
            cardName, cardIcon, cardTip, { solo: solo.cards || {}, multi: multi.cards || {} }), 100),
        list("Relics in winning runs",
          `Highest win rate when held at the end, solo and multiplayer apart. Relics in at least ${MIN_RUNS} runs, ranked by the two modes together.`,
          modeRows(ranked(pooled(solo.relics, multi.relics)), relicName, relicIcon, buildRelicTooltip,
            { solo: solo.relics || {}, multi: multi.relics || {} }), 100),
      ]),
    ]));
  }

  function showNoProfile() {
    showFallback("There's no player at this address.");
    const main = document.getElementById("main-content");
    if (main) main.append(el("p", {}, [el("a", { href: "/", textContent: "Find a player" })]));
  }

  function showNoRuns() {
    showFallback("No runs have been uploaded for this profile yet.");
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
      bits.push(`${entry.runs} run${entry.runs === 1 ? "" : "s"}`);
    }
    if (entry && entry.updated) bits.push(`updated ${whenLabel(entry.updated, true)}`);
    document.getElementById("player-meta").textContent = bits.join(" · ");
    head.hidden = false;
  }

  function showError() {
    showFallback("Something went wrong loading this profile. Please try again later.");
  }

  function loadAppScript() {
    const script = document.createElement("script");
    script.src = "/app.js";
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
    showFallback("");
    const html = await fetchFragment(`/page-${name}.html`);
    if (html === null) {
      showFallback("There's no page at this address.");
      document.getElementById("main-content")?.append(el("p", {}, [el("a", { href: "/", textContent: "Find a player" })]));
      return;
    }
    // Any bar entry pointing at this page, whether it is a plain .site-link
    // (about) or the Upload page's button (upload.css).
    document.querySelectorAll(`.site-links a[href='/${name}']`)
      .forEach(a => a.setAttribute("aria-current", "page"));
    const main = document.getElementById("main-content");
    if (!main) return;
    const section = fragment(html, "site-page");
    const title = section.querySelector("h1")?.textContent.trim();
    if (title) document.title = title.includes("Slay My Stats") ? title : `${title} — Slay My Stats`;
    main.textContent = "";
    main.append(section);
    window.noteView();
    // The Upload page's signed-in panel goes into this page (site/upload.js).
    if (window.placeUploadPanel) window.placeUploadPanel();
    // What's new: reactions, requests, and the post a /whats-new/<id> link names (site/whats-new.js).
    if (name === "whats-new" && window.placeWhatsNew) window.placeWhatsNew(section, postId);
    // Players: the roster of every profile (mock; see placeRoster).
    if (name === "players") placeRoster(section.querySelector("#players-roster"));
    // OP runs: every OP win of every player (see placeOpRuns).
    if (name === "op-runs") placeOpRuns(section.querySelector("#op-runs"));
    // Feedback: the board of every note (site/feedback.js).
    if (name === "feedback" && window.placeFeedbackBoard) window.placeFeedbackBoard(section.querySelector("#feedback-board"));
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
    const q = new URLSearchParams({ p: location.pathname.replace(/(.)\/$/, "$1") });
    if (tab) q.set("t", tab);
    if (run != null) q.set("r", String(run));
    const key = q.toString();
    if (key === lastView) return;  // the same view reported twice in a row
    lastView = key;
    fetch(`/seen.txt?${key}`, { cache: "no-store", keepalive: true }).catch(() => {});
  };

  // ---- Entry point ---------------------------------------------------------

  async function main() {
    // The bar's search is on every page, so it belongs to no one renderer in
    // particular -- start it before the route picks one.
    showNavSearch();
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

    let catalogResp, userResp;
    try {
      [catalogResp, userResp] = await Promise.all([
        fetch("/catalog.json"),
        fetch(`/users/${slug}.json.gz`, { cache: "no-cache" }),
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
        loadRuns(slug, userDoc), loadCoopLinks(slug), profileIndex, loadFightBenchmark(),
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
    window.DATA.profile = { slug, name: userDoc.name };
    loadAppScript();
  }

  async function loadFightBenchmark() {
    if (!["slay-my-stats.com", "gamma.slay-my-stats.com"].includes(location.hostname)) return null;
    try {
      const response = await fetch("/users/_fight-demand.json.gz", {
        cache: "no-cache", signal: AbortSignal.timeout(1500),
      });
      if (!response.ok) return null;
      const benchmark = await response.json();
      return benchmark?.encounters && benchmark?.cuts ? benchmark : null;
    } catch {
      return null;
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

  // Every run on a profile, oldest first. The summary lists its months; each
  // month's runs are in /users/<slug>/<YYYY-MM>.json.gz, fetched all at once.
  // A month that's missing (403/404) counts as empty: a rebuild can be
  // between removing it and rewriting the summary. A profile from before
  // month files has its runs in the summary itself.
  async function loadRuns(slug, userDoc) {
    if (!userDoc.months) return userDoc.runs || [];
    const months = Object.keys(userDoc.months).sort();
    const parts = await Promise.all(months.map(async m => {
      // The URL carries a key built from the month's run list (how many runs and
      // the newest start time), so the browser reuses its copy until a run is
      // added to or removed from that month, instead of revalidating every visit.
      const runsInMonth = userDoc.months[m] || [];
      // The parser version is in the key too: a rebuild under a new parser rewrites
      // every month without changing its run list, and without it a returning
      // browser would keep the old month (old ancient offers) for a year.
      const key = `${runsInMonth.length}-${runsInMonth[runsInMonth.length - 1] || 0}-${userDoc.v || 0}-p${userDoc.parser || 0}`;
      const resp = await fetch(`/users/${slug}/${m}.json.gz?v=${key}`);
      if (resp.status === 403 || resp.status === 404) return [];
      if (!resp.ok) throw new Error(`${m}: ${resp.status}`);
      return (await resp.json()).runs || [];
    }));
    return parts.flat();
  }

  main();

})();
