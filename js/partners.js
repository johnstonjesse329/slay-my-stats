// =========================================================================
// Partners page: /u/<slug>#partners lists the players this profile has saved as partners
// (and, for the signed-in owner, who they can add); /u/<slug>#partners/<other> is the pair
// view: the runs the two played together, as each of them recorded it.
//
// Data (all public files, see infra/lambda/ingest/partners.py):
//   users/<slug>/_partners.json.gz   {"v":1,"slugs":[...]}      the saved list (missing = empty)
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
  add: "Add",
  remove: "Remove",
  loading: "Loading",
  failed: "Could not load",
  runsTogether: "Runs together",
  wins: "Wins",
  hype: "Hype",
  op: "OP",
  characters: "Characters",
  records: "Records",
  favorites: "Favorite multiplayer cards",
  notMatched: "Not matched",
  disagree: "Copies disagree",
  covered: (n, m) => `covered ${n} of ${m} runs`,
  record: {
    damageTurn: "Biggest damage turn",
    blockTurn: "Biggest block turn",
    enabledDamage: "Biggest enabled damage turn",
    enabledBlock: "Biggest enabled block turn",
    debuffs: "Most debuffs in a turn",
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

// The most one seat has in a per-seat list (debuffTurnPeak, cardsGivenBySlot) over the fights.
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
  { key: "debuffs", get: (r, s) => { const n = partnersSeatPeak(r, s, "debuffTurnPeak"); return n === null ? null : { n }; } },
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

// W/L by the two players' characters (the owner's first, other seats ignored), from the owner's
// copy: [{combo: [mine, theirs], wins, losses}], most played first.
function partnersCombos(matched) {
  const map = new Map();
  matched.forEach(m => {
    const party = m.me.run.party;
    if (!Array.isArray(party) || m.me.seat === null || m.them.seat === null) return;
    const combo = [party[m.me.seat], party[m.them.seat]];
    if (!combo[0] || !combo[1]) return;
    const key = combo.join("|");
    const row = map.get(key) || { combo, wins: 0, losses: 0 };
    if (m.me.run.won === true) row.wins++; else row.losses++;
    map.set(key, row);
  });
  return [...map.values()].sort((a, b) => b.wins + b.losses - a.wins - a.losses || (a.combo.join() < b.combo.join() ? -1 : 1));
}

// Multiplayer-only cards by the shared runs whose final deck holds them: [{id, n}], top `limit`.
function partnersFavoriteCards(matched, who, coopIds, limit = 5) {
  const counts = new Map();
  matched.forEach(m => {
    const deck = m[who].run.finalDeck;
    if (!Array.isArray(deck)) return;
    new Set(deck.map(c => c.id)).forEach(id => { if (coopIds.has(id)) counts.set(id, (counts.get(id) || 0) + 1); });
  });
  return [...counts].map(([id, n]) => ({ id, n })).sort((a, b) => b.n - a.n || (a.id < b.id ? -1 : 1)).slice(0, limit);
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

// The signed-in owner of this profile: /auth/me names the Steam ID, the browser remembers which
// profile that ID has (site/upload.js). Anyone else, or nobody signed in, gets false.
let partnersOwnerAnswer = null;
function partnersIsOwner() {
  if (!partnersOwnerAnswer) partnersOwnerAnswer = (async () => {
    try {
      const resp = await fetch("/auth/me", { cache: "no-store" });
      const steamId = resp.ok ? (await resp.json()).steamId : null;
      if (!steamId) return false;
      return JSON.parse(localStorage.getItem(`sms-profile-${steamId}`) || "null")?.slug === DATA.profile.slug;
    } catch { return false; }
  })();
  return partnersOwnerAnswer;
}

async function partnersPost(body) {
  const resp = await fetch("/auth/partners", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!resp.ok) return null;
  const slugs = (await resp.json()).slugs;
  return Array.isArray(slugs) ? slugs : null;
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
.partners-side { display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; }
.partners-side b { font-size: var(--fs-xl); font-family: var(--font-head); color: var(--gold); line-height: 1.1; }
.partners-names { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 0.75rem; margin: 0 0 0.75rem; }
.partners-names a { color: var(--text); font-weight: 600; overflow-wrap: anywhere; }
.partners-combos { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 8.5rem), 1fr)); gap: 0.5rem; margin-bottom: 1rem; }
.partners-combo { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; padding: 0.4rem 0.7rem; }
.partners-combo .partners-chars { display: flex; align-items: center; gap: 0.3rem; }
.partners-combo .char-icon { width: 1.6rem; height: 1.6rem; }
.partners-combo b { font-size: var(--fs-md); color: var(--gold); white-space: nowrap; }
.partners-recs { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr)); gap: 0.75rem; margin-bottom: 1rem; }
.partners-rec-sides { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; margin-top: 0.3rem; }
.partners-rec-sides b { font-size: var(--fs-xl); }
.partners-rec-sides > div > .run-records-where:first-child { font-weight: 600; color: var(--text); overflow-wrap: anywhere; }
.partners-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 8rem), 1fr)); gap: 0.5rem; margin-bottom: 1rem; }
.partners-cards figure { margin: 0; min-width: 0; text-align: center; }
.partners-cards figcaption { color: var(--text); font-size: var(--fs-md); font-weight: 600; }
.partners-fav { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
.partners-flag { color: var(--text-dim); font-size: var(--fs-sm); }
@media (max-width: 700px) { .partners-fav, .partners-sides { grid-template-columns: 1fr; } .partners-cards { grid-template-columns: repeat(auto-fill, minmax(min(100%, 5.5rem), 1fr)); } }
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

async function renderPartnersList(box, token) {
  box.innerHTML = `<div class="partners-head"><h2>${PARTNERS_TEXT.heading}</h2></div><p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  const [doc, owner] = await Promise.all([
    partnersJson(`/users/${encodeURIComponent(DATA.profile.slug)}/_partners.json.gz`, { cache: "no-cache" }), partnersIsOwner()]);
  if (token !== partnersRenderToken) return;
  let saved = Array.isArray(doc?.slugs) ? doc.slugs : [];
  const linked = partnersLinked();
  const paint = () => {
    const tile = slug => {
      const e = linked.get(slug) || { slug, name: slug, runs: 0 };
      return `<div class="run-records-peak partners-tile"><a href="#partners/${encodeURIComponent(slug)}"><b>${escapeHtml(e.name)}</b></a>` +
        `<span class="partners-count">${e.runs}</span>` +
        (owner ? `<button type="button" class="pill pill-sm" data-remove="${escapeHtml(slug)}">${PARTNERS_TEXT.remove}</button>` : "") + `</div>`;
    };
    const candidates = !owner ? [] : [...linked.values()].filter(e => !saved.includes(e.slug)).sort((a, b) => b.runs - a.runs || (a.slug < b.slug ? -1 : 1));
    box.innerHTML = `<div class="partners-head"><h2>${PARTNERS_TEXT.heading}</h2></div>` +
      `<div class="partners-grid">${saved.map(tile).join("")}</div>` +
      (candidates.length ? `<div class="partners-grid">${candidates.map(e => `<div class="run-records-peak partners-tile"><b>${escapeHtml(e.name)}</b>` +
        `<span class="partners-count">${e.runs}</span><button type="button" class="pill pill-sm" data-add="${escapeHtml(e.slug)}"${saved.length >= 50 ? " disabled" : ""}>${PARTNERS_TEXT.add}</button></div>`).join("")}</div>` : "");
  };
  paint();
  box.onclick = async e => {
    const btn = e.target.closest("[data-add], [data-remove]");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const slugs = await partnersPost(btn.dataset.add ? { add: btn.dataset.add } : { remove: btn.dataset.remove });
    if (token !== partnersRenderToken) return;
    if (slugs) saved = slugs;
    paint();
  };
}

const partnersBarsHtml = (key, n) => `<span class="partners-side">${keepBarsHtml(key === "op" ? "op" : "ahead", 4, key === "op" ? "OP" : "Hype")}<b>${n === null ? "-" : n}</b></span>`;

function partnersReading(run) {
  try {
    if (run.mode === "dread" || !DATA.fightDemand?.cuts) return null;
    return runReadingOf(run);
  } catch { return null; }
}

function partnersCardsHtml(list) {
  return `<div class="partners-cards">${list.map(c => `<figure>${opBoardCardHtml({ id: c.id, upgrade: 0 }) || `<span class="opb-card" ${cardPopAttrs(c.id, 0)} tabindex="0">${escapeHtml(cardInfo(c.id)?.title || fmtCardLabel(c.id))}</span>`}<figcaption>${c.n}</figcaption></figure>`).join("")}</div>`;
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
  const mins = f.n;
  const text = `${Math.floor(mins / 60)}:${String(Math.round(mins % 60)).padStart(2, "0")}`;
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
  const tiles = `<div class="run-records-peaks">
    ${tile(PARTNERS_TEXT.runsTogether, `<b>${matched.length}</b>`)}
    ${tile(PARTNERS_TEXT.wins, `<b>${wins}</b>`)}
    ${tile(PARTNERS_TEXT.hype, `<div class="partners-sides">${partnersBarsHtml("hype", count("me", r => r.verdict === "ahead"))}${partnersBarsHtml("hype", count("them", r => r.verdict === "ahead"))}</div>`)}
    ${tile(PARTNERS_TEXT.op, `<div class="partners-sides">${partnersBarsHtml("op", count("me", r => r.op))}${partnersBarsHtml("op", count("them", r => r.op))}</div>`)}
    ${unmatched ? tile(PARTNERS_TEXT.notMatched, `<b>${unmatched}</b>`) : ""}
    ${disagree ? tile(PARTNERS_TEXT.disagree, `<b>${disagree}</b>`) : ""}
  </div>`;
  const combos = `<div class="partners-combos">${partnersCombos(matched).map(c =>
    `<div class="run-records-peak partners-combo"><span class="partners-chars">${c.combo.map(ch => `<span data-tip="${escapeHtml(fmtCharName(ch))}">${charIconHtml(ch)}</span>`).join("")}</span>` +
    `<b>${c.wins}–${c.losses}</b></div>`).join("")}</div>`;
  const recSide = (n, cell) => `<div><div class="run-records-where">${escapeHtml(n)}</div>${cell}</div>`;
  const rows = partnersRecords(matched).map(row => {
    const cells = row.key === "fastest" ? [partnersFastestCell(row, "me"), partnersFastestCell(row, "them")] : [partnersRecordCell(row, "me"), partnersRecordCell(row, "them")];
    return `<div class="run-records-peak"><span>${PARTNERS_TEXT.record[row.key]}</span><div class="run-records-where">${PARTNERS_TEXT.covered(row.covered, row.of)}</div>` +
      `<div class="partners-rec-sides">${recSide(myName, cells[0])}${recSide(name, cells[1])}</div></div>`;
  }).join("");
  const coopIds = new Set(DATA.cardCoop || []);
  const fav = who => partnersCardsHtml(partnersFavoriteCards(matched, who, coopIds));
  box.innerHTML = `${head}
    <div class="partners-names"><a href="${partnersHref(DATA.profile.slug)}">${escapeHtml(myName)}</a><a href="${partnersHref(slug)}">${escapeHtml(name)}</a></div>
    ${tiles}
    <h3>${PARTNERS_TEXT.characters}</h3>${combos}
    <div class="partners-records"><h3>${PARTNERS_TEXT.records}</h3><div class="partners-recs">${rows}</div></div>
    <h3>${PARTNERS_TEXT.favorites}</h3><div class="partners-fav"><div>${fav("me")}</div><div>${fav("them")}</div></div>`;
}

// The tab appears for a profile that has played multiplayer; the address #partners works
// either way. A tab click always lands on the list.
function partnersOpen() {
  partnersOther = null;
  pageDirty.partners = true;
  showPage("partners");
}

(function showPartnersTab() {
  const tab = document.getElementById("tab-partners");
  if (tab && DATA.profile && DATA.runsData.some(run => run.mp)) tab.style.display = "";
})();
