// Runs the site's own JavaScript under node with a stubbed DOM, for tools/number_checks/page.py.
// One JSON request per stdin line, one JSON reply per line. Nothing under js/ or site/ is changed:
// the page functions are wrapped or read after they ran, and a source line this needs that has
// moved makes the request fail.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm"), readline = require("readline");

const ROOT = process.argv[2];
// page.py stops a request that runs too long, but cannot once it has itself been stopped, and a looping
// page never gets as far as reading that its input closed. So a second thread ends this process.
// The counter is odd while a request runs.
const LIMIT_MS = (+process.argv[3] || 120) * 1000;
const beat = new Int32Array(new SharedArrayBuffer(4));
new (require("worker_threads").Worker)(`
  const { beat, ms } = require("worker_threads").workerData;
  for (;;) {
    const at = Atomics.load(beat, 0);
    if (Atomics.wait(beat, 0, at, at % 2 ? ms : Infinity) === "timed-out") process.kill(process.pid, "SIGKILL");
  }`, { eval: true, workerData: { beat, ms: LIMIT_MS } }).unref();
const step = () => { Atomics.add(beat, 0, 1); Atomics.notify(beat, 0); };
const read = p => fs.readFileSync(path.join(ROOT, p), "utf8");

// An object that accepts anything the page does to an element, a canvas or a library.
function stub(depth = 0) {
  const store = new Map(), children = new Map();
  return new Proxy(function () {}, {
    get(target, p) {
      if (store.has(p)) return store.get(p);
      if (p === Symbol.toPrimitive) return () => "";
      if (p === Symbol.iterator) return function* () {};
      if (typeof p === "symbol" || p === "then") return undefined;
      if (p === "length") return 0;
      if (p === "textContent" || p === "innerHTML" || p === "value") return "";
      // Read as a yes or no by the page: an object would always say yes.
      if (p === "hidden" || p === "checked" || p === "disabled" || p === "open" || p === "matches") return false;
      if (p === "contains" || p === "hasAttribute") return () => false;
      // The page walks these until they run out, so they end at once.
      if (/^((next|previous)(Element)?Sibling|(first|last)(Element)?Child)$/.test(p)) return null;
      // Containers are written to, so there are a few, then none.
      if (p === "parentElement" || p === "parentNode") {
        const up = depth < 3 ? stub(depth + 1) : null;
        store.set(p, up);
        return up;
      }
      if (p === "querySelector" || p === "closest") {
        return sel => { if (!children.has(p + sel)) children.set(p + sel, stub()); return children.get(p + sel); };
      }
      const made = stub();
      store.set(p, made);
      return made;
    },
    set(target, p, v) { store.set(p, v); return true; },
    apply: () => stub(),
    construct: () => stub(),
    has: () => true,
  });
}

function sandbox() {
  const byId = new Map(), timers = [];
  const document = stub();
  document.getElementById = id => { if (!byId.has(id)) byId.set(id, stub()); return byId.get(id); };
  document.hidden = true;
  const Chart = function (canvas, config) {
    const chart = stub();
    chart.data = config && config.data;
    chart.options = config && config.options;
    return chart;
  };
  Chart.defaults = stub();
  Chart.register = () => {};
  const box = {
    document, Chart, console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
    location: { hash: "", pathname: "/", search: "", hostname: "localhost", href: "http://localhost/" },
    history: stub(), navigator: stub(), localStorage: stub(), sessionStorage: stub(),
    matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }), getComputedStyle: () => stub(), addEventListener() {}, removeEventListener() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {}, queueMicrotask() {}, clearTimeout() {},
    // A timer seconds away only draws a tab ahead of its click (the Cards page, most of a large
    // player's load). Every page asked about is drawn by its own call.
    setTimeout: (fn, ms) => ms >= 1000 || timers.push(fn),
    setInterval: () => 0, clearInterval() {}, fetch: () => new Promise(() => {}), Image: function () { return stub(); }, Option: function () { return stub(); },
    ResizeObserver: function () { return stub(); }, MutationObserver: function () { return stub(); },
    IntersectionObserver: function () { return stub(); }, CSS: stub(), URL, URLSearchParams,
    innerWidth: 1920, innerHeight: 1080, scrollTo() {}, scrollY: 0, devicePixelRatio: 1,
  };
  box.window = box;
  vm.createContext(box);
  box.flush = () => { for (let n = 0; timers.length && n < 200; n++) { try { timers.shift()(); } catch (e) { /* a drawing step */ } } };
  return box;
}

const order = /_JS_MODULES = \[([\s\S]*?)\]/.exec(read("run.py"));
if (!order) throw new Error("run.py no longer lists _JS_MODULES");
const shared = /SHARED_JS = \(([^)]*)\)/.exec(read("build_site.py"));
if (!shared) throw new Error("build_site.py no longer lists SHARED_JS");
const modules = [...order[1].matchAll(/"([^"]+\.js)"/g)].map(m => m[1]);
const first = [...shared[1].matchAll(/"([^"]+\.js)"/g)].map(m => m[1]);
const join = names => names.map(n => read("js/" + n)).join("");
// Loaded in the site's own order: the shared files, boot.js, then the rest.
const early = new vm.Script(join(first), { filename: "bundle-shared.js" });
let source = join(modules.filter(n => !first.includes(n)));
const patch = (text, anchor, added) => {
  if (!text.includes(anchor)) throw new Error("page source moved: " + anchor.slice(0, 60));
  return text.replace(anchor, () => anchor + added);
};
// The personal bests live in locals of their renderer.
source = patch(source, "[...chars.map(char => bests[char]), total].forEach(b => { b.currentStreak = b._streak; });",
  "\n  globalThis.__bests = { bests, total };\n");
const bundle = new vm.Script(source, { filename: "bundle.js" });

let bootText = read("site/boot.js");
const tail = /\n {2}main\(\);\s*\}\)\(\);\s*$/;
if (!tail.test(bootText)) throw new Error("site/boot.js no longer ends by calling main()");
const boot = new vm.Script(bootText.replace(tail, "\n  globalThis.__boot = { buildData, showSiteStats, attachCoopLinks };\n})();\n"),
  { filename: "boot.js" });

function pageFor(catalog, runs, coop) {
  const box = sandbox();
  early.runInContext(box);
  boot.runInContext(box);
  if (coop) box.__boot.attachCoopLinks(runs, coop, null);
  box.DATA = box.__boot.buildData(catalog, runs);
  bundle.runInContext(box);
  box.flush();
  return box;
}

const run = (box, code) => vm.runInContext(code, box);
const plain = v => JSON.parse(JSON.stringify(v, (k, x) => x instanceof Set || Object.prototype.toString.call(x) === "[object Set]" ? [...x] : x));

// Records what the page's own calls return, under the function's name.
function capture(box, names) {
  box.__got = {};
  for (const name of names) {
    run(box, `{ const own = ${name}; ${name} = (...args) => { const out = own(...args); (__got["${name}"] ||= []).push([args, out]); return out; }; }`);
  }
}
const last = (box, name) => { const calls = box.__got[name]; return calls ? calls[calls.length - 1][1] : null; };

const OVERVIEW = ["aggregateRuns", "aggregateMonthlyWinPct", "aggregateAscBarDatasets", "aggregateRestActs",
  "aggregateEliteCheckpoints", "aggregateBossWins", "aggregateFights"];

function setFilter(box, f) {
  run(box, `sharedActivePlayers = ${JSON.stringify(f.players || "all")};
    sharedActiveModes = new Set(${JSON.stringify(f.modes || ["standard", "dread"])});
    sharedActiveChar = ${JSON.stringify(f.char || "ALL")};
    sharedActiveAscs = new Set(DATA.ascensions.filter(a => a >= ${f.minAsc || 0}));
    sharedActiveAct = ${f.act || 0};`);
}

function overview(box, filters) {
  run(box, `currentPage = "overview";`);
  capture(box, [...OVERVIEW, "aggregateAscTracker", "winStreaks"]);
  const out = { filters: {} };
  for (const [name, f] of Object.entries(filters)) {
    setFilter(box, f);
    box.__got = {};
    run(box, "updateAll()");
    box.flush();
    const boss = { 3: last(box, "aggregateBossWins") };
    for (const act of [1, 2]) { run(box, `bossWinAct = ${act}; renderBossWinPivot(overviewRuns())`); boss[act] = last(box, "aggregateBossWins"); }
    run(box, "bossWinAct = 3");
    const chars = run(box, "DATA.characters");
    const bars = last(box, "aggregateAscBarDatasets");
    const { bests, total } = box.__bests;
    const rows = box.document.getElementById("asc-readings-chart").querySelector(".asc-readings-chart-rows").innerHTML;
    const readings = {}, pool = {};
    String(rows).split('<div class="asc-readings-char"></div>').slice(1).forEach((part, i) => {
      const own = /aria-label="([^"]*)"/.exec(part);
      if (own) readings[chars[i]] = own[1];
      const all = /aria-label="All players, ([^"]*)"/.exec(part);
      if (all) pool[chars[i]] = all[1];
    });
    out.filters[name] = plain({
      pivot: last(box, "aggregateRuns").pivot,
      monthly: last(box, "aggregateMonthlyWinPct").byMonth,
      ascBars: Object.fromEntries(chars.map((c, i) => [c, { ascs: run(box, "DATA.ascensions"), runs: bars[i].runCounts, wins: bars[i].winCounts }])),
      boss, rest: last(box, "aggregateRestActs"), elites: last(box, "aggregateEliteCheckpoints"),
      fights: last(box, "aggregateFights"),
      bests: { ...bests, ALL: total }, readings, pool,
      history: box.document.getElementById("overview-history-summary").textContent,
    });
  }
  // The tracker takes the whole history whatever the filters say.
  box.__got = {};
  setFilter(box, {});
  run(box, "renderAscTracker()");
  out.tracker = plain((box.__got.aggregateAscTracker || []).filter(([, o]) => o)
    .map(([[runs], o]) => ({ ts: runs.map(r => r.ts), got: o })));
  out.streaks = plain((box.__got.winStreaks || []).map(([[runs], o]) => ({ ts: runs.map(r => r.ts), got: o })));
  return out;
}

// Which try on its seed each run was, as the run list names it.
function attempts(box) {
  const out = {};
  for (const r of run(box, "DATA.runsData")) {
    box.__run = r;
    out[r.ts] = plain(run(box, "(() => { const a = seedAttempt(__run); return { attempt: a ? [a.n, a.of] : null }; })()"));
  }
  return { runs: out };
}

function tables(box, filters, drop) {
  box.__drop = new Map();
  // The page outlives this request: what is taken out of its runs here goes back at the end.
  const whole = run(box, "DATA.runsData").map(r => [r, r.cardsOffered]);
  for (const r of run(box, "DATA.runsData")) {
    const gone = drop.cardsOffered[r.ts];
    if (gone && r.cardsOffered) r.cardsOffered = Object.fromEntries(Object.entries(r.cardsOffered).filter(([id]) => !gone.includes(id)));
    if (r.relicsOffered) box.__drop.set(r.relicsOffered, new Set(drop.relicsOffered[r.ts] || []));
  }
  // Relic rows the run file can't judge leave after the page has read the whole floor: __whole keeps them.
  if (!box.__wrapped) run(box, `var __whole = false; var __wrapped = true;
    { const own = buildBefore, seen = new Map(); buildBefore = (a, b) => {
      const key = a + "|" + b;
      let out = seen.get(key);
      if (out === undefined) seen.set(key, out = own(a, b));
      return out;
    }; }
    { const own = countedRelicRows; countedRelicRows = rows => {
      const out = own(rows), gone = !__whole && __drop.get(rows);
      return gone && gone.size ? Object.fromEntries(Object.entries(out).filter(([id]) => !gone.has(id))) : out;
    }; }`);
  // The pages' own aggregations; drawing the tables from them costs far more and is not read back.
  const out = {};
  for (const [name, f] of Object.entries(filters)) {
    setFilter(box, f);
    run(box, `cardsSinceChange = ${!!f.since};`);
    const res = { cards: run(box, "aggregateCards()") };
    res.cardsShops = run(box, `cardsView = "shops"; (() => { try { return aggregateCards(); } finally { cardsView = "rewards"; } })()`);
    if (!f.since) {
      res.relics = run(box, "aggregateRelics()");
      res.relicsAll = run(box, "(() => { __whole = true; const all = aggregateRelics(); __whole = false; return all; })()");
      if (!f.act) res.events = run(box, "eventTalliesYou()");
      // The favorites are recounted over every relic row.
      res.fav = run(box, `(() => {
        __whole = true;
        const t = favTalliesYou(${f.act || 0}), chars = Object.keys(t.runs);
        const views = { ALL: chars };
        chars.forEach(c => { views[c] = [c]; });
        const picks = {};
        for (const [view, list] of Object.entries(views)) {
          for (const kind of ["cards", "relics"]) {
            const got = favPicksFor(t, { kind, test: () => true }, list);
            picks[view + "/" + kind] = { list, picked: got.picked && got.picked.id, win: got.win && got.win.id, bought: got.bought && got.bought.id };
          }
        }
        __whole = false;
        return { tallies: t.picks, picks };
      })()`);
    }
    out[name] = plain(res);
  }
  for (const [r, offered] of whole) if (offered) r.cardsOffered = offered;
  box.__drop = new Map();
  return out;
}

// The page of the player last sent, kept so that each rule's op need not load it again.
let held = null;
function heldPage(q) {
  if (q.runs) {
    held = null;
    const box = pageFor(q.catalog, q.runs, null);
    box.flush();
    held = { key: q.key, box };
  }
  if (!held || held.key !== q.key) throw new Error("no page is held for this player");
  return held.box;
}

function overviewOp(q) {
  const box = heldPage(q);
  return { overview: overview(box, q.filters), runs: attempts(box) };
}

function tablesOp(q) {
  return tables(heldPage(q), q.filters, q.drop);
}

// The run page's header, per-turn line, floor changes and drag panel, for every run and every seat the
// page can draw from the owner's copy. Each run is drawn with its own version's data (gameOf), as the page does.
const gameData = new Map();
function snapshotData(name) {
  if (!gameData.has(name)) gameData.set(name, JSON.parse(read(`game_builds/${name}.json`)).catalog);
  return gameData.get(name);
}

function runpage(q) {
  const box = heldPage(q);
  box.__gameOf = ts => {
    const { cardData, relicData, cardVariants } = snapshotData(q.gameOf[ts]);
    return { cardData, relicData, cardVariants };
  };
  return run(box, `(() => {
    const amp = s => s.replace(/&amp;/g, "&");
    const titled = text => Object.fromEntries(String(text).split(", ").filter(Boolean).map(part => {
      const at = part.indexOf(" ");
      return [part.slice(at + 1), Number(part.slice(0, at))];
    }));
    const panel = html => {
      const meta = (/class="range-meta">([^<]*)</.exec(html) || [])[1] || "";
      const n = re => Number((re.exec(meta) || [0, 0])[1]);
      const hp = /HP (-?[0-9]+) \u2192 (-?[0-9]+)/.exec(meta);
      const groups = {};
      for (const part of html.split('<div class="range-group"><span class="range-head">').slice(1)) {
        const head = part.slice(0, part.indexOf("<"));
        const mine = groups[head] = {};
        for (const m of part.matchAll(/<span class="range-chip[^"]*" data-id="([^"]*)"[^>]*>(?:<img[^>]*>)?([^<]*)</g)) {
          const times = /\u00d7([0-9]+)$/.exec(m[2]);
          mine[amp(m[1])] = times ? Number(times[1]) : 1;
        }
      }
      return { floors: n(/([0-9]+) floors?/), fights: n(/([0-9]+) fights?/), dmg: n(/(-?[0-9]+) damage taken/),
        gold: n(/(-?[0-9]+) gold gained/), hp: hp ? [Number(hp[1]), Number(hp[2])] : null, groups };
    };
    const history = r => {
      if (!r.deckAdded || !r.relicsAdded) return null;
      const tl = r.timeline || [];
      const cards = heldItems(r.finalDeck || [], r.deckAdded, r.cardsLost || []);
      const relics = heldItems(r.finalRelics || [], r.relicsAdded, r.relicsLost || []);
      const held = (items, group) => {
        const counts = countsByFloor(tl, items, group);
        return Object.fromEntries(usedKeys(counts, group.order).map(k => [k, counts[k]]));
      };
      const changes = floorChanges(tl, cards, relics);
      const net = list => list.reduce((m, [id, , d]) => { if (d) m[id] = (m[id] || 0) + d; if (m[id] === 0) delete m[id]; return m; }, {});
      const acts = new Map();
      tl.forEach(node => {
        const f = floorOf(node);
        if (!acts.has(node.act)) acts.set(node.act, [f, f]);
        acts.get(node.act)[1] = f;
      });
      const spans = tl.length ? [[1, tl.length], ...[...acts].sort((a, b) => a[0] - b[0]).map(a => a[1])] : [];
      rangeParty = null; rangeNodes = tl; rangeChanges = changes;
      return { rarity: held(cards, DECK_GROUPS.rarity), type: held(cards, DECK_GROUPS.type),
        relic: held(relics, RELIC_GROUP),
        moves: [changes.map(c => net(c.cards)), changes.map(c => net(c.relics))],
        drag: spans.map(([from, to]) => { rangeSel = { from, to }; return panel(rangeSummaryHtml()); }) };
    };
    const runs = {};
    for (const r of DATA.runsData) {
      setGameData(__gameOf(r.ts));
      const t = runTotals(r), tl = t.tl, deck = r.finalDeck || [], held = r.finalRelics || [];
      const rows = fightReadings(r, tl, null);
      const seats = {};
      (r.partySeats || []).forEach((seat, slot) => {
        if (slot === r.partySlot || !seat?.timeline?.length) return;
        const got = history(observedPartyRun(r, { slot, char: (r.party || [])[slot] }));
        if (got) seats[slot] = got;
      });
      // What the page's own floor charts are given. Skipping the profile's wins leaves the lines as they are.
      detailForeign = true;
      detailHpChart = detailGoldChart = null;
      renderDetailHpChart(r);
      renderDetailGoldChart(r);
      const line = (chart, i) => chart ? chart.data.datasets[i].data : [];
      const rooms = kind => tl.filter(n => roomKind(n) === kind).length;
      runs[r.ts] = {
        header: { elites: t.elitesKilled, cards: deck.length, relics: held.length, gold: t.totalGold,
          colorlessBought: t.totalColorlessBought, otherCardsBought: t.totalOtherCardsBought,
          relicsBought: t.totalRelicsBought, removes: t.totalRemoves, shopRemoves: t.totalShopRemoves,
          fights: rooms("monster"), dmg: t.totalDmg, healed: t.totalHealed, potions: t.totalPotionsGained,
          potionsBought: t.totalPotionsBought, skipped: t.totalRewardsSkipped, events: rooms("unknown"),
          rests: tl.filter(n => n.type === "rest_site").length, shops: tl.filter(n => n.type === "shop").length,
          cardRarity: titled(rarityTitle(deck.map(c => cardInfo(c.id)?.rarity), CARD_RARITY_ORDER)),
          relicRarity: titled(rarityTitle(held.map(x => DATA.relicData?.[x?.id || x]?.rarity), RELIC_RARITY_ORDER)) },
        rate: DATA.fightDemand ? tl.map((n, i) => rows?.[i]?.grossRate ?? null) : null,
        history: history(r), seats,
        lines: { hp: line(detailHpChart, 0), maxHp: line(detailHpChart, 1), gold: line(detailGoldChart, 0) },
      };
    }
    setGameData(null);  // the held page serves the other pages next
    return { runs, average: _encAvgDmg };
  })()`);
}

// The all-player figures: the pick pages' totals and the home page's own lists.
async function site(q) {
  const box = pageFor(q.catalog, [], null);
  box.__stats = q.stats;
  box.__acts = q.acts;
  // No runs of its own, so the levels a profile's filter would offer are given: 0-10 and Dread.
  box.DATA.ascensions = [...Array(12).keys()];
  run(box, "siteStatsForFavs = __stats; siteActStats = __acts; currentPage = 'cards';");
  const out = { views: {} };
  for (const [name, f] of Object.entries(q.filters)) {
    setFilter(box, f);
    run(box, `cardsSinceChange = ${!!f.since};`);
    out.views[name] = plain(run(box, `(() => {
      const res = { cards: globalCardTallies(), relics: globalRelicTallies() };
      cardsView = "shops";
      res.cardsShops = globalCardTallies();
      cardsView = "rewards";
      if (${!!f.since}) return res;
      if (!${f.act || 0}) res.events = eventTalliesAll();
      const t = favTalliesAll(${f.act || 0});
      if (!t) return res;
      const chars = Object.keys(t.runs), views = { ALL: chars }, picks = {};
      chars.forEach(c => { views[c] = [c]; });
      for (const [view, list] of Object.entries(views)) {
        for (const kind of ["cards", "relics"]) {
          const got = favPicksFor(t, { kind, test: () => true }, list);
          picks[view + "/" + kind] = { list, picked: got.picked && got.picked.id, win: got.win && got.win.id, bought: got.bought && got.bought.id };
        }
      }
      res.fav = { picks };
      return res;
    })()`));
  }
  // The home page draws into plain nodes so its text can be read back.
  const node = tag => ({
    tag, className: "", textContent: "", children: [], style: "", dataset: {},
    classList: { add() {}, remove() {}, toggle() {} }, setAttribute() {}, addEventListener() {},
    append(...kids) { this.children.push(...kids.map(k => typeof k === "string" ? { textContent: k, children: [] } : k)); }, appendChild(kid) { this.children.push(kid); return kid; },
  });
  const home = sandbox();
  home.document.createElement = node;
  home.document.createTextNode = text => ({ textContent: text, children: [] });
  const reply = body => { const r = { ok: true, json: () => Promise.resolve(body), clone: () => r }; return Promise.resolve(r); };
  home.fetch = url => String(url).includes("_stats") ? reply(q.stats) : reply(q.catalog);
  early.runInContext(home);
  boot.runInContext(home);
  const main = node("main");
  const lists = await home.__boot.showSiteStats(main, q.players);
  const tree = n => ({ c: n.className || undefined, t: n.textContent || undefined,
    k: n.children && n.children.length ? n.children.map(tree) : undefined });
  out.home = { top: tree(main), lists: lists ? tree(lists) : null };
  return out;
}

// The Partners page as a visitor gets it: the team list, then each team asked for. The page fetches the
// members' files from the request, and what its panels were drawn from is recorded.
async function partners(q) {
  const box = pageFor(q.catalog, q.players[q.owner].runs, q.players[q.owner].coop);
  box.fetch = url => {
    const m = /^\/users\/([^/]+?)(\/_coop)?\.json\.gz$/.exec(String(url));
    const p = m && q.players[decodeURIComponent(m[1])];
    return Promise.resolve({ ok: !!p, json: () => Promise.resolve(m[2] ? { runs: p.coop } : { runs: p.runs }) });
  };
  box.DATA.profile = { slug: q.owner, name: q.owner };
  capture(box, ["partnersSummary", "partnersFastest", "partnersElites", "partnersAscRange", "partnersRecords",
    "partnersRolls", "partnersLineups", "partnersBosses", "partnersLethal", "partnersFavoriteCards", "partnersSynergies"]);
  const drawn = () => String(box.document.getElementById("partners-box").innerHTML);
  run(box, "partnersOther = null");
  await run(box, "renderPartnersPage()");
  const out = { tiles: {}, teams: {}, synergies: {} };
  for (const tile of drawn().split('<a class="roster-card" href="#partners/').slice(1)) {
    const m = /^([^"]*)".*?<span class="rs-big"><b>([\d,]+)<\/b>.*?<span class="rs-big">(\d+)\u2013(\d+)</s.exec(tile);
    if (!m) throw new Error("a team tile no longer reads as games then W-L");
    out.tiles[decodeURIComponent(m[1])] = [+m[2].replace(/,/g, ""), +m[3], +m[4]];
  }
  for (const key of q.teams) {
    box.__team = key;
    run(box, "partnersOther = __team");
    box.__got = {};
    await run(box, "renderPartnersPage()");
    const first = name => { const calls = box.__got[name]; return calls ? calls[0][1] : null; };
    out.teams[key] = plain({
      runs: box.__got.partnersSummary[0][0][0].map(m => m.owner.run.ts),
      summary: first("partnersSummary"), fastest: first("partnersFastest"), elites: first("partnersElites"),
      asc: first("partnersAscRange"), records: first("partnersRecords"), rolls: first("partnersRolls"),
      lineups: first("partnersLineups"), bosses: first("partnersBosses"), lethal: first("partnersLethal"),
      favorites: box.__got.partnersFavoriteCards.map(c => c[1]),
      synergies: box.__got.partnersSynergies.map(c => c[1]),
    });
  }
  // The page's own names for the synergies of each run file's deck.
  for (const [slug, decks] of Object.entries(q.decks)) {
    box.__decks = decks;
    out.synergies[slug] = plain(run(box, `Object.fromEntries(__decks.map(([ts, char, deck, relics]) => [ts,
      [...runSynergies({ char, finalDeck: deck.map(([id, upgrade, props]) => ({ id, upgrade, props })),
        finalRelics: relics.map(id => ({ id })) })]]))`));
  }
  return out;
}

// Run ratings: what each run's reading was built from, the cut points its hover shows, and the
// Overview's runs per rating under each filter.
function ratings(q) {
  const box = heldPage(q);
  run(box, `currentPage = "overview";`);
  const out = { runs: {}, filters: {} };
  for (const r of run(box, "DATA.runsData")) {
    box.__run = r;
    out.runs[r.ts] = plain(run(box, `(() => {
      const acts = actReadings(__run, __run.timeline || [], null), total = runReadingOf(__run);
      const shown = x => { const c = keepCuts(x.winTaken, x.cut.guard), t = keepTurnCuts(x);
        return [x.turns, x.taken, x.winTurns, x.winTaken, x.verdict, c.hype, c.low, t.fast, t.slow]; };
      return { acts: acts.map(a => [a.act, ...shown(a)]), total: total && [...shown(total), total.op] };
    })()`));
  }
  const chars = run(box, "DATA.characters");
  for (const [name, f] of Object.entries(q.filters)) {
    setFilter(box, f);
    run(box, "renderAscTracker()"); // builds the readings chart too
    box.flush();
    const rows = box.document.getElementById("asc-readings-chart").querySelector(".asc-readings-chart-rows").innerHTML;
    const readings = {}, pool = {};
    String(rows).split('<div class="asc-readings-char"></div>').slice(1).forEach((part, i) => {
      const own = /aria-label="([^"]*)"/.exec(part);
      if (own) readings[chars[i]] = own[1];
      const all = /aria-label="All players, ([^"]*)"/.exec(part);
      if (all) pool[chars[i]] = all[1];
    });
    out.filters[name] = { readings, pool };
  }
  return out;
}

const lines = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let chain = Promise.resolve();
lines.on("line", line => {
  chain = chain.then(async () => {
    step();
    let reply;
    try {
      const q = JSON.parse(line);
      reply = { ok: await { overview: overviewOp, tables: tablesOp, site, partners, runpage, ratings }[q.op](q) };
    } catch (e) {
      // No message text: it can quote run data.
      const at = /(?:bundle|bundle-shared|boot|page_harness\.js|evalmachine\.<anonymous>)[^\n)]*:\d+/.exec(String(e && e.stack));
      reply = { error: `${e && e.constructor && e.constructor.name} ${at ? at[0] : ""}` };
    }
    process.stdout.write(JSON.stringify(reply) + "\n");
    step();
  });
});
