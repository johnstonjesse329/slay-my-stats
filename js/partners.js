// =========================================================================
// Partners page: /u/<slug>#partners lists every player this profile shares a matched run with;
// /u/<slug>#partners/<other> is the pair
// view: the runs the two played together, as each of them recorded it.
//
// Data (all public files):
//   users/<slug>/_coop.json.gz       the multiplayer links (boot.js attachCoopLinks -> run.coop)
//   users/<slug>/<month>.json.gz     the runs, one copy per player
// A run counts for a pair only when the partner's copy exists at the linked ts and the
// partner's own _coop links back to the owner's run; the rest are "not matched". Each player's
// numbers come from their own copy. Where the copies disagree on won/party the owner's copy
// is used and the run is marked.
//
// The matching and the record math are plain functions at the top (tools/test_partners.py
// drives them under node); the loading and drawing follow.
// =========================================================================

// Every word this page adds lives here (drafts until the owner approves them).
const PARTNERS_TEXT = {
  tab: "Partners",
  heading: "Partners",
  loading: "Loading",
  failed: "Could not load",
  runsTogether: "Runs together",
  wins: "Wins",
  hype: "Hype",
  op: "OP",
  characters: "Characters",
  charactersNote: "Shared runs. Every player in a run counts toward its result. Tap a pair for its full parties.",
  bySize: "By party size",
  justYouTwo: "Just you two",
  unknownChar: "Unknown",
  records: "Records",
  favorites: "Favorite multiplayer cards",
  pick: "Pick",
  win: "Win",
  synergies: "Synergies",
  synergy: "Synergy",
  record_: "W–L",
  winPct: "Win %",
  notMatched: "Not matched",
  disagree: "Copies disagree",
  covered: (n, m) => `covered ${n} of ${m} runs`,
  record: {
    damageTurn: "Biggest damage turn",
    blockTurn: "Biggest block turn",
    enabledDamage: "Biggest enabled damage turn",
    enabledBlock: "Biggest enabled block turn",
    debuffs: "Most debuffs in a fight",
    cardsGiven: "Most cards given in a fight",
    relics: "Most relics",
    elites: "Most elites killed",
    deck: "Biggest deck",
    copies: "Most copies of one card",
    fastest: "Fastest win together",
    flawless: "Flawless boss kills",
  },
};

const PARTNERS_MAX_FETCHES = 4;
let partnersOther = null;   // the partner the pair view shows, null for the list

// ---- Matching ------------------------------------------------------------

// The owner's linked runs with `slug`, one per owner ts, oldest first: [{run, w}] where w is
// the link entry {slug, ts, i}. A 3 or 4 player run counts once for each pair.
function partnersLinks(ownerRuns, slug) {
  const seen = new Set(), out = [];
  [...ownerRuns].sort((a, b) => a.ts - b.ts).forEach(run => {
    if (!run.coop || !Array.isArray(run.coop.with) || seen.has(run.ts)) return;
    const w = run.coop.with.find(x => x.slug === slug);
    if (!w) return;
    seen.add(run.ts);
    out.push({ run, w });
  });
  return out;
}

const partnersSeat = n => Number.isInteger(n) && n >= 0 ? n : null;

// Pairs the links with the partner's copies. theirCoop is the partner's _coop "runs" object,
// theirRuns a Map ts -> the partner's run. Returns {matched, unmatched, total}; each matched
// entry is {me, them, disagree} with me/them = {run, slug, seat}.
function partnersMatch(links, ownerSlug, slug, theirCoop, theirRuns) {
  const matched = [];
  links.forEach(({ run, w }) => {
    const back = theirCoop?.[w.ts];
    const linked = back && Array.isArray(back.with) && back.with.some(x => x.slug === ownerSlug && x.ts === run.ts);
    const copy = theirRuns.get(w.ts);
    if (!linked || !copy) return;
    matched.push({
      me: { run, slug: ownerSlug, seat: partnersSeat(run.coop.i) },
      them: { run: copy, slug, seat: partnersSeat(w.i) },
      disagree: copy.won !== run.won || JSON.stringify(copy.party || null) !== JSON.stringify(run.party || null),
    });
  });
  return { matched, unmatched: links.length - matched.length, total: links.length };
}

// ---- Record math ---------------------------------------------------------

// A copy's per-fight rows that carry `key` (absent = not recorded).
const partnersFights = (run, key) => (run.measured || []).filter(row => Array.isArray(row[key]));

// The most one seat added to the other in one turn: key "damage" or "block". Null when no fight
// of the copy recorded it; 0 when recorded and nothing was added.
function partnersEnabled(run, seat, other, key) {
  const rows = partnersFights(run, "turnPeakBySlot");
  if (!rows.length || seat === null || other === null) return null;
  let best = 0;
  rows.forEach(row => row.turnPeakBySlot.forEach(p => {
    if (p.from === seat && p.to === other && Number.isInteger(p[key])) best = Math.max(best, p[key]);
  }));
  return best;
}

// The most one seat has in a per-seat list (debuffsBySlot, cardsGivenBySlot) over the fights.
function partnersSeatPeak(run, seat, key) {
  const rows = partnersFights(run, key);
  if (!rows.length || seat === null) return null;
  let best = 0, seen = false;
  rows.forEach(row => { if (Number.isInteger(row[key][seat])) { seen = true; best = Math.max(best, row[key][seat]); } });
  return seen ? best : null;
}

// The most copies of one card in the final deck: {n, id}.
function partnersMostCopies(deck) {
  if (!Array.isArray(deck)) return null;
  const counts = new Map();
  // The starter Strikes and Defends (Basic rarity) are in every deck, so they are left out.
  deck.forEach(c => { if (DATA.cardData?.[c.id]?.rarity !== "Basic") counts.set(c.id, (counts.get(c.id) || 0) + 1); });
  let best = null;
  counts.forEach((n, id) => { if (!best || n > best.n) best = { n, id }; });
  return best || { n: 0, id: null };
}

const partnersFightList = run => Array.isArray(run.fights) ? run.fights : null;

// One definition per record: get(copy, seat, otherSeat) -> {n, id?} or null when the copy
// does not say. sum records add up over the runs instead of taking the best one.
const PARTNERS_RECORDS = [
  { key: "damageTurn", get: r => r.records?.damageInTurn ? { n: r.records.damageInTurn.n } : null },
  { key: "blockTurn", get: r => r.records?.blockInTurn ? { n: r.records.blockInTurn.n } : null },
  { key: "enabledDamage", get: (r, s, o) => { const n = partnersEnabled(r, s, o, "damage"); return n === null ? null : { n }; } },
  { key: "enabledBlock", get: (r, s, o) => { const n = partnersEnabled(r, s, o, "block"); return n === null ? null : { n }; } },
  { key: "debuffs", get: (r, s) => { const n = partnersSeatPeak(r, s, "debuffsBySlot"); return n === null ? null : { n }; } },
  { key: "cardsGiven", get: (r, s) => { const n = partnersSeatPeak(r, s, "cardsGivenBySlot"); return n === null ? null : { n }; } },
  { key: "relics", get: r => Array.isArray(r.finalRelics) ? { n: r.finalRelics.length } : null },
  { key: "elites", get: r => { const f = partnersFightList(r); return f ? { n: f.filter(x => x.type === "elite" && x.won).length } : null; } },
  { key: "deck", get: r => Array.isArray(r.finalDeck) ? { n: r.finalDeck.length } : null },
  { key: "copies", get: r => { const c = partnersMostCopies(r.finalDeck); return c ? { n: c.n, id: c.id } : null; } },
  { key: "flawless", sum: true, get: r => { const f = partnersFightList(r); return f ? { n: f.filter(x => x.type === "boss" && x.won && x.dmg === 0).length } : null; } },
];

// Each record for both players: {key, me, them, covered, of}. me/them are {n, id, ts, slug}
// (the run holding the best, in that player's own copy) or null; a sum record has no run.
function partnersRecords(matched) {
  const rows = PARTNERS_RECORDS.map(def => {
    const side = (who, other) => {
      let best = null, total = 0, any = false;
      matched.forEach(m => {
        const v = def.get(m[who].run, m[who].seat, m[other].seat);
        if (!v) return;
        any = true;
        total += v.n;
        if (!best || v.n > best.n) best = { n: v.n, id: v.id, ts: m[who].run.ts, slug: m[who].slug };
      });
      return !any ? null : def.sum ? { n: total } : best;
    };
    const covered = matched.filter(m => def.get(m.me.run, m.me.seat, m.them.seat) || def.get(m.them.run, m.them.seat, m.me.seat)).length;
    return { key: def.key, me: side("me", "them"), them: side("them", "me"), covered, of: matched.length };
  });
  // The quickest win, from the owner's copy (the run's result is the owner's where they differ).
  const wins = matched.filter(m => m.me.run.won === true && typeof m.me.run.mins === "number");
  let fast = null;
  wins.forEach(m => { if (!fast || m.me.run.mins < fast.me.run.mins) fast = m; });
  rows.splice(10, 0, { key: "fastest", fastest: fast && { n: fast.me.run.mins, me: { ts: fast.me.run.ts, slug: fast.me.slug }, them: { ts: fast.them.run.ts, slug: fast.them.slug } },
    covered: wins.length, of: matched.filter(m => m.me.run.won === true).length });
  return rows;
}

// W/L by the two players' characters (the owner's first), from the owner's copy, most played first:
// [{combo: [mine, theirs], wins, losses, sizes: [{size, wins, losses}], parties: [{others, wins, losses}]}].
// The whole party counts toward a result, so each pair also splits by party size and lists the
// full parties behind it: others = the other seats' characters sorted by name, repeats kept, an
// empty seat as null (shown as unknown). A run whose two seats are unknown is left out.
function partnersCombos(matched) {
  const map = new Map();
  const bump = (list, find, make, won) => {
    let row = list.find(find);
    if (!row) list.push(row = { ...make, wins: 0, losses: 0 });
    if (won) row.wins++; else row.losses++;
  };
  matched.forEach(m => {
    const party = m.me.run.party;
    if (!Array.isArray(party) || m.me.seat === null || m.them.seat === null) return;
    const combo = [party[m.me.seat], party[m.them.seat]];
    if (!combo[0] || !combo[1]) return;
    const others = party.filter((_, i) => i !== m.me.seat && i !== m.them.seat).map(ch => ch || null)
      .sort((x, y) => x === y ? 0 : x === null ? 1 : y === null ? -1 : x < y ? -1 : 1);
    const won = m.me.run.won === true;
    const key = combo.join("|");
    const row = map.get(key) || { combo, wins: 0, losses: 0, sizes: [], parties: [] };
    if (won) row.wins++; else row.losses++;
    bump(row.sizes, x => x.size === party.length, { size: party.length }, won);
    const pk = JSON.stringify(others);
    bump(row.parties, x => JSON.stringify(x.others) === pk, { others }, won);
    map.set(key, row);
  });
  const games = r => r.wins + r.losses;
  const rows = [...map.values()];
  rows.forEach(r => {
    r.sizes.sort((x, y) => x.size - y.size);
    r.parties.sort((x, y) => games(y) - games(x) || x.others.length - y.others.length || (x.others.join() < y.others.join() ? -1 : 1));
  });
  return rows.sort((a, b) => games(b) - games(a) || (a.combo.join() < b.combo.join() ? -1 : 1));
}

// Multiplayer-only cards by the shared runs whose final deck holds them, most-held first:
// [{id, n, wins, offered, picked}]. n = shared runs whose final deck has the card, wins = those the
// pair won (the owner's copy decides), offered/picked = how many times the card appeared in this
// player's own reward screens (copy.cardsOffered[id] = [{floor, picked}], as the Cards page counts
// them) over all the shared runs.
function partnersFavoriteCards(matched, who, coopIds, limit = 5) {
  const cards = new Map();
  matched.forEach(m => {
    const copy = m[who].run;
    if (!Array.isArray(copy.finalDeck)) return;
    new Set(copy.finalDeck.map(c => c.id)).forEach(id => {
      if (!coopIds.has(id)) return;
      const c = cards.get(id) || { id, n: 0, wins: 0, offered: 0, picked: 0 };
      c.n++;
      if (m.me.run.won === true) c.wins++;
      cards.set(id, c);
    });
  });
  cards.forEach(c => matched.forEach(m => {
    const locs = m[who].run.cardsOffered?.[c.id];
    if (Array.isArray(locs)) locs.forEach(loc => { c.offered++; if (loc.picked) c.picked++; });
  }));
  return [...cards.values()].sort((a, b) => b.n - a.n || (a.id < b.id ? -1 : 1)).slice(0, limit);
}

// The synergies a player's final decks had in the shared runs: [{name, wins, losses}], most
// runs first. namesOf(copy) is the Overview's runSynergies (js/card-face.js).
function partnersSynergies(matched, who, namesOf, limit = 10) {
  const rows = new Map();
  matched.forEach(m => {
    if (typeof m.me.run.won !== "boolean") return;
    namesOf(m[who].run).forEach(name => {
      const r = rows.get(name) || { name, wins: 0, losses: 0 };
      if (m.me.run.won) r.wins++; else r.losses++;
      rows.set(name, r);
    });
  });
  return [...rows.values()].sort((a, b) => b.wins + b.losses - a.wins - a.losses || a.name.localeCompare(b.name)).slice(0, limit);
}

// ---- Loading -------------------------------------------------------------

const partnersCache = { docs: new Map(), coops: new Map(), months: new Map() };

const partnersJson = (url, opts) => fetch(url, opts).then(r => r.ok ? r.json() : null).catch(() => null);

// Run `worker` over `items`, at most `limit` at a time.
async function partnersPool(items, worker, limit = PARTNERS_MAX_FETCHES) {
  const queue = [...items];
  await Promise.all(Array.from({ length: Math.min(limit, queue.length) }, async () => {
    while (queue.length) await worker(queue.shift());
  }));
}

// Once per user or month; a failure is not kept.
function partnersOnce(map, key, make) {
  if (!map.has(key)) map.set(key, make().then(v => { if (v === null) map.delete(key); return v; }));
  return map.get(key);
}

const partnersDoc = slug => partnersOnce(partnersCache.docs, slug,
  () => partnersJson(`/users/${encodeURIComponent(slug)}.json.gz`, { cache: "no-cache" }));
const partnersCoop = slug => partnersOnce(partnersCache.coops, slug,
  () => partnersJson(`/users/${encodeURIComponent(slug)}/_coop.json.gz`, { cache: "no-cache" }).then(d => d ? (d.runs || {}) : {}));

function partnersMonth(slug, doc, month) {
  const list = doc.months[month] || [];
  const key = `${list.length}-${list[list.length - 1] || 0}-${doc.v || 0}-p${doc.parser || 0}`;
  return partnersOnce(partnersCache.months, `${slug}/${month}`,
    () => partnersJson(`/users/${encodeURIComponent(slug)}/${month}.json.gz?v=${key}`).then(d => d ? (d.runs || []) : null));
}

// The partner's copies of the linked runs: Map ts -> run, loading each month once.
async function partnersCopies(slug, wanted) {
  const copies = new Map();
  const doc = await partnersDoc(slug);
  if (!doc) return copies;
  if (!doc.months) { (doc.runs || []).forEach(r => copies.set(r.ts, r)); return copies; }
  const byMonth = new Map();
  wanted.forEach(ts => {
    const month = Object.keys(doc.months).find(m => (doc.months[m] || []).includes(ts));
    if (month) byMonth.set(month, true);
  });
  await partnersPool([...byMonth.keys()], async month => {
    ((await partnersMonth(slug, doc, month)) || []).forEach(r => copies.set(r.ts, r));
  });
  return copies;
}

async function partnersLoadPair(slug) {
  const me = DATA.profile.slug;
  const links = partnersLinks(DATA.runsData, slug);
  const [theirCoop, copies] = await Promise.all([partnersCoop(slug), partnersCopies(slug, links.map(l => l.w.ts))]);
  return { links, ...partnersMatch(links, me, slug, theirCoop, copies) };
}

// ---- Drawing -------------------------------------------------------------

const PARTNERS_STYLE = `
.partners-head { display: flex; align-items: baseline; gap: 0.75rem; flex-wrap: wrap; margin-bottom: 0.75rem; }
.partners-head h2 { margin: 0; }
.partners-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 16rem), 1fr)); gap: 0.75rem; margin-bottom: 1rem; }
.partners-tile { display: flex; align-items: center; justify-content: space-between; gap: 0.6rem; min-width: 0; color: var(--text); text-decoration: none; }
.partners-tile a { color: inherit; text-decoration: none; min-width: 0; overflow-wrap: anywhere; }
.partners-tile b { font-size: var(--fs-md); }
.partners-tile .partners-count { color: var(--gold); font-family: var(--font-head); font-size: var(--fs-lg); }
.partners-sides { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; }
.partners-side { display: flex; align-items: center; gap: 0.4rem; flex-wrap: nowrap; }
.partners-side b { font-size: var(--fs-xl); font-family: var(--font-head); color: var(--gold); line-height: 1.1; }
.partners-note { color: var(--text-dim); font-size: var(--fs-sm); margin: -0.3rem 0 0.5rem; }
.partners-combos { position: relative; display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 9.5rem), 1fr)); gap: 0.5rem; margin-bottom: 1rem; }
.partners-combo { display: flex; flex-direction: column; align-items: stretch; gap: 0.2rem; padding: 0.4rem 0.7rem; font: inherit; color: inherit; text-align: left; cursor: pointer; }
.partners-combo:focus-visible { outline: 2px solid var(--gold); outline-offset: 2px; }
.partners-combo[aria-expanded=true] { border-color: var(--gold); }
.partners-combo-top { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; }
.partners-combo .partners-chars { display: flex; align-items: center; gap: 0.3rem; }
.partners-combo .char-icon { width: 1.6rem; height: 1.6rem; }
.partners-combo b { font-size: var(--fs-md); color: var(--gold); white-space: nowrap; }
.partners-sizes { color: var(--text-dim); font-size: var(--fs-xs, 0.75rem); }
.partners-sizes span { white-space: nowrap; }
.partners-pop { min-width: 13rem; }
.partners-pop .pb-pop-row > span { display: flex; align-items: center; gap: 0.3rem; color: var(--text); }
.partners-pop-icons { display: inline-flex; gap: 0.15rem; width: 2.55rem; flex: none; }
.partners-pop-icons .char-icon { width: 1.2rem; height: 1.2rem; }
.partners-recs { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr)); gap: 0.75rem; margin-bottom: 1rem; }
.partners-rec-sides { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; margin-top: 0.3rem; }
.partners-rec-sides b { font-size: var(--fs-xl); }
.partners-rec-sides > div { min-width: 0; }
.partners-rec-sides > div > .run-records-where:first-child { font-weight: 600; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.partners-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 8rem), 1fr)); gap: 0.5rem; margin-bottom: 1rem; }
.partners-cards figure { margin: 0; min-width: 0; text-align: center; }
.partners-cards figcaption { color: var(--text); font-size: var(--fs-md); font-weight: 600; }
.partners-cards figcaption small { display: block; color: var(--text-dim); font-size: var(--fs-sm); font-weight: 400; }
.partners-fav > div > a { display: block; color: var(--text); font-weight: 600; margin-bottom: 0.5rem; overflow-wrap: anywhere; }
.partners-fav { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
.partners-flag { color: var(--text-dim); font-size: var(--fs-sm); }
@media (max-width: 700px) { .partners-rate { grid-column: 1 / -1; } .partners-fav, .partners-sides { grid-template-columns: 1fr; } .partners-cards { grid-template-columns: repeat(auto-fill, minmax(min(100%, 5.5rem), 1fr)); } }
`;

function partnersEnsureStyles() {
  [["run-records-style", typeof RECORDS_STYLE === "string" ? RECORDS_STYLE : ""], ["partners-style", PARTNERS_STYLE]].forEach(([id, css]) => {
    if (document.getElementById(id) || !css) return;
    const style = document.createElement("style");
    style.id = id;
    style.textContent = css;
    document.head.appendChild(style);
  });
}

const partnersBox = () => document.getElementById("partners-box");
const partnersHref = slug => `/u/${encodeURIComponent(slug)}`;
const partnersNone = `<span class="run-records-none">-</span>`;
const partnersDate = ts => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });

// The names the owner's links carry, and how many runs each linked player shared.
function partnersLinked() {
  const out = new Map();
  DATA.runsData.forEach(run => (run.coop?.with || []).forEach(w => {
    const e = out.get(w.slug) || { slug: w.slug, name: w.name || w.slug, runs: 0, wins: 0 };
    e.runs++;
    if (run.won === true) e.wins++;
    out.set(w.slug, e);
  }));
  return out;
}

async function renderPartnersPage() {
  partnersEnsureStyles();
  const box = partnersBox();
  if (!DATA.profile) { box.innerHTML = ""; return; }
  const token = ++partnersRenderToken;
  if (partnersOther) await renderPartnersPair(box, partnersOther, token);
  else await renderPartnersList(box, token);
}
let partnersRenderToken = 0;

// Every player this profile shares a matched run with (the same rule as the pair view), most
// runs together first. Partners load one at a time (each loads its months, four at a time) and
// the list repaints as they come in.
async function renderPartnersList(box, token) {
  const head = `<div class="partners-head"><h2>${PARTNERS_TEXT.heading}</h2></div>`;
  box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  const linked = [...partnersLinked().values()];
  const found = [];
  const paint = () => {
    const rows = [...found].sort((a, b) => b.runs - a.runs || (a.slug < b.slug ? -1 : 1));
    box.innerHTML = `${head}<div class="partners-grid">${rows.map(e =>
      `<a class="run-records-peak partners-tile" href="#partners/${encodeURIComponent(e.slug)}"><b>${escapeHtml(e.name)}</b><span class="partners-count">${e.runs}</span></a>`).join("")}</div>`;
  };
  for (const e of linked) {
    let pair = null;
    try { pair = await partnersLoadPair(e.slug); } catch { pair = null; }
    if (token !== partnersRenderToken) return;
    if (pair?.matched.length) { found.push({ ...e, runs: pair.matched.length }); paint(); }
  }
  if (!found.length) box.innerHTML = head;
}

const partnersBarsHtml = (key, n) => `<span class="partners-side">${keepBarsHtml(key === "op" ? "op" : "ahead", 4, key === "op" ? "OP" : "Hype")}<b>${n === null ? "-" : n}</b></span>`;

function partnersReading(run) {
  try {
    if (run.mode === "dread" || !DATA.fightDemand?.cuts) return null;
    return runReadingOf(run);
  } catch { return null; }
}

const partnersPct = (a, b) => b ? `${Math.round(a / b * 100)}%` : "—";

function partnersCardsHtml(list) {
  return `<div class="partners-cards">${list.map(c => `<figure>${opBoardCardHtml({ id: c.id, upgrade: 0 }) || `<span class="opb-card" ${cardPopAttrs(c.id, 0)} tabindex="0">${escapeHtml(cardInfo(c.id)?.title || fmtCardLabel(c.id))}</span>`}` +
    `<figcaption>${c.n}<small>${PARTNERS_TEXT.pick} ${partnersPct(c.picked, c.offered)}</small><small>${PARTNERS_TEXT.win} ${partnersPct(c.wins, c.n)}</small></figcaption></figure>`).join("")}</div>`;
}

// One player's synergy table, in the Overview's "Win % by synergy" markup.
function partnersSynergyHtml(rows) {
  return `<table class="pivot overview-synergy-table"><thead><tr><th scope="col">${PARTNERS_TEXT.synergy}</th><th scope="col">${PARTNERS_TEXT.record_}</th><th scope="col">${PARTNERS_TEXT.winPct}</th></tr></thead><tbody>${rows.map(({ name, wins, losses }) => {
    const pct = Math.round(wins / (wins + losses) * 100);
    return `<tr><th scope="row">${escapeHtml(name)}</th><td class="osyn-record"><b class="osyn-w">${wins}</b>–<b class="osyn-l">${losses}</b></td>` +
      `<td class="osyn-pct"><span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%</td></tr>`;
  }).join("")}</tbody></table>`;
}

function partnersRecordCell(row, who) {
  const v = row[who];
  if (!v) return partnersNone;
  const card = v.id ? `<div class="run-records-where">${escapeHtml(fmtCardLabel(v.id))}</div>` : "";
  const link = v.ts != null ? `<div class="run-records-where"><a href="${partnersHref(v.slug)}#detail/${v.ts}">${partnersDate(v.ts)}</a></div>` : "";
  return `<b>${v.n}</b>${card}${link}`;
}

function partnersFastestCell(row, who) {
  const f = row.fastest;
  if (!f) return partnersNone;
  const text = fmtHrsMin(f.n);
  const at = f[who];
  return `<b>${text}</b><div class="run-records-where"><a href="${partnersHref(at.slug)}#detail/${at.ts}">${partnersDate(at.ts)}</a></div>`;
}

async function renderPartnersPair(box, slug, token) {
  const name = partnersLinked().get(slug)?.name || slug;
  const myName = DATA.profile.name || DATA.profile.slug;
  const head = `<div class="partners-head"><h2><a href="#partners">${PARTNERS_TEXT.heading}</a></h2></div>`;
  box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  let pair;
  try { pair = await partnersLoadPair(slug); } catch { pair = null; }
  if (token !== partnersRenderToken) return;
  if (!pair) { box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.failed}</p>`; return; }
  const { matched, unmatched } = pair;
  const wins = matched.filter(m => m.me.run.won === true).length;
  const disagree = matched.filter(m => m.disagree).length;
  const reads = who => matched.map(m => partnersReading(m[who].run));
  const rated = who => reads(who).some(r => r);
  const count = (who, test) => rated(who) ? reads(who).filter(r => r && test(r)).length : null;
  const tile = (label, inner) => `<div class="run-records-peak"><span>${label}</span>${inner}</div>`;
  const recSide = (n, cell) => `<div><div class="run-records-where" title="${escapeHtml(n)}">${escapeHtml(n)}</div>${cell}</div>`;
  const rate = key => {
    const test = key === "op" ? r => r.op : r => r.verdict === "ahead";
    return `<div class="run-records-peak partners-rate"><span>${PARTNERS_TEXT[key]}</span><div class="partners-rec-sides">` +
      `${recSide(myName, partnersBarsHtml(key, count("me", test)))}${recSide(name, partnersBarsHtml(key, count("them", test)))}</div></div>`;
  };
  const tiles = `<div class="run-records-peaks">
    ${tile(PARTNERS_TEXT.runsTogether, `<b>${matched.length}</b>`)}
    ${tile(PARTNERS_TEXT.wins, `<b>${wins}</b>`)}
    ${rate("hype")}
    ${rate("op")}
    ${unmatched ? tile(PARTNERS_TEXT.notMatched, `<b>${unmatched}</b>`) : ""}
    ${disagree ? tile(PARTNERS_TEXT.disagree, `<b>${disagree}</b>`) : ""}
  </div>`;
  const comboList = partnersCombos(matched);
  const combos = `<p class="partners-note">${PARTNERS_TEXT.charactersNote}</p><div class="partners-combos">${comboList.map((c, i) => {
    const names = c.combo.map(fmtCharName).join(" and ");
    return `<button type="button" class="run-records-peak partners-combo" data-combo="${i}" aria-haspopup="dialog" aria-expanded="false"` +
      ` aria-label="${escapeHtml(`${names}: ${c.wins} wins, ${c.losses} losses. Show full parties`)}">` +
      `<span class="partners-combo-top"><span class="partners-chars">${c.combo.map(charIconHtml).join("")}</span><b>${c.wins}–${c.losses}</b></span>` +
      `<span class="partners-sizes" title="${PARTNERS_TEXT.bySize}">${c.sizes.map(z => `<span>${z.size}p ${z.wins}–${z.losses}</span>`).join(" · ")}</span></button>`;
  }).join("")}</div>`;
  const rows = partnersRecords(matched).map(row => {
    const cells = row.key === "fastest" ? [partnersFastestCell(row, "me"), partnersFastestCell(row, "them")] : [partnersRecordCell(row, "me"), partnersRecordCell(row, "them")];
    return `<div class="run-records-peak"><span>${PARTNERS_TEXT.record[row.key]}</span><div class="run-records-where">${PARTNERS_TEXT.covered(row.covered, row.of)}</div>` +
      `<div class="partners-rec-sides">${recSide(myName, cells[0])}${recSide(name, cells[1])}</div></div>`;
  }).join("");
  const coopIds = new Set(DATA.cardCoop || []);
  const fav = who => partnersCardsHtml(partnersFavoriteCards(matched, who, coopIds));
  const syn = who => partnersSynergyHtml(partnersSynergies(matched, who, runSynergies));
  const names = [[myName, DATA.profile.slug], [name, slug]];
  const sides = f => `<div class="partners-fav">${[["me", 0], ["them", 1]].map(([who, i]) => `<div><a href="${partnersHref(names[i][1])}">${escapeHtml(names[i][0])}</a>${f(who)}</div>`).join("")}</div>`;
  box.innerHTML = `${head}
    ${tiles}
    <h3>${PARTNERS_TEXT.characters}</h3>${combos}
    <div class="partners-records"><h3>${PARTNERS_TEXT.records}</h3><div class="partners-recs">${rows}</div></div>
    <h3>${PARTNERS_TEXT.favorites}</h3>${sides(fav)}
    <h3>${PARTNERS_TEXT.synergies}</h3>${sides(syn)}`;
  partnersBindCombos(box, comboList);
}

// Tapping (or Enter/Space on) a pair opens the full parties behind it below the tile.
function partnersBindCombos(box, list) {
  const grid = box.querySelector(".partners-combos");
  if (!grid) return;
  const pop = document.createElement("div");
  pop.className = "pb-pop partners-pop";
  pop.setAttribute("role", "dialog");
  pop.tabIndex = -1;
  pop.hidden = true;
  grid.appendChild(pop);
  const openBtn = () => grid.querySelector(".partners-combo[aria-expanded=true]");
  const close = () => { pop.hidden = true; openBtn()?.setAttribute("aria-expanded", "false"); };
  const charName = ch => ch ? fmtCharName(ch) : PARTNERS_TEXT.unknownChar;
  const partyLabel = others => {
    if (!others.length) return PARTNERS_TEXT.justYouTwo;
    const counts = [];
    others.forEach(ch => { const last = counts[counts.length - 1]; if (last && last.ch === ch) last.n++; else counts.push({ ch, n: 1 }); });
    return "+ " + counts.map(({ ch, n }) => charName(ch) + (n > 1 ? ` ×${n}` : "")).join(", ");
  };
  grid.querySelectorAll(".partners-combo").forEach(btn => btn.addEventListener("click", e => {
    e.stopPropagation();
    const wasOpen = btn.getAttribute("aria-expanded") === "true";
    close();
    if (wasOpen) return;
    const c = list[+btn.dataset.combo];
    const title = c.combo.map(fmtCharName).join(" + ");
    pop.setAttribute("aria-label", title);
    pop.innerHTML = `<div class="pb-pop-title">${escapeHtml(title)}</div>` + c.parties.map(p =>
      `<div class="pb-pop-row"><span><span class="partners-pop-icons">${p.others.map(ch => ch ? charIconHtml(ch) : "").join("")}</span>${escapeHtml(partyLabel(p.others))}</span><b>${p.wins}–${p.losses}</b></div>`).join("");
    pop.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    placePopup(pop, btn, { sides: ["below", "above"], gap: 4, container: grid });
    if (!e.detail) pop.focus();
  }));
  document.addEventListener("pointerdown", e => {
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".partners-combo")) close();
  });
  grid.addEventListener("keydown", e => { if (e.key === "Escape" && !pop.hidden) { const b = openBtn(); close(); b?.focus(); } });
}

// The tab appears for a profile with a linked multiplayer run; the address #partners works
// either way. A tab click always lands on the list.
function partnersOpen() {
  partnersOther = null;
  pageDirty.partners = true;
  showPage("partners");
}

(function showPartnersTab() {
  const tab = document.getElementById("tab-partners");
  if (tab && DATA.profile && DATA.runsData.some(run => run.coop)) tab.style.display = "";
})();
