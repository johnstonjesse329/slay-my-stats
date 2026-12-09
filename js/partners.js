// =========================================================================
// Partners page: /u/<slug>#partners lists the groups (2 or 3 other players) and the single
// partners this profile shares a matched run with; /u/<slug>#partners/<a>+<b>+<c> is the team
// view: the runs the owner and 1 to 3 other uploaders played together, as each of them recorded
// it, in tables with one column per player.
//
// Data (all public files):
//   users/<slug>/_coop.json.gz       the multiplayer links (boot.js attachCoopLinks -> run.coop)
//   users/<slug>/<month>.json.gz     the runs, one copy per player
// A run counts for a team only when every member's copy exists at the linked ts and that
// member's own _coop links back to the owner's run; the rest are "not matched". Each player's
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
  groups: "Groups",
  partners: "Partners",
  loading: "Loading",
  failed: "Could not load",
  playedTogether: "Played together",
  onlyThisGroup: "Only this group",
  includesOthers: "Includes games with other players.",
  runsLabel: n => n === 1 ? "Run together" : "Runs together",
  runsShort: n => n === 1 ? "Run" : "Runs",
  wonLabel: "Won",
  fastestWin: "Fastest win",
  playerRecords: "Player records",
  totals: "Totals",
  lineups: "Lineups",
  others: "Also in the run",
  showAll: n => `Show all ${n} lineups`,
  showFewer: "Show fewer",
  noLineups: "No lineups in these runs",
  noRuns: "No runs with exactly this group yet",
  notEnoughRuns: "Not enough runs yet",
  modCaption: "Mod stats are from runs played with the mod.",
  inRuns: (k, n) => `in ${k} of ${n} runs`,
  elitesLabel: "Elites killed",
  unknownChar: "Unknown",
  favorites: "Favorite multiplayer cards",
  noSynergies: "No synergies in these runs",
  pick: "Pick",
  win: "Win",
  synergies: "Synergies",
  synergy: "Synergy",
  record_: "W–L",
  winPct: "Win %",
  notMatched: "Not matched",
  disagree: "Copies disagree",
  notRecorded: "Not recorded",
  toPlayersOnPage: "To the players on this page",
  inOf: (k, n) => `in ${k} of ${n}`,
  hype: "Hype runs",
  op: "OP runs",
  record: {
    damageTurn: "Biggest damage turn",
    blockTurn: "Biggest block turn",
    enabledDamage: "Most damage given to teammates in a turn",
    enabledBlock: "Most block given to teammates in a turn",
    debuffs: "Most debuffs in a fight",
    cardsGiven: "Most cards given in a fight",
    relics: "Most relics",
    deck: "Biggest deck",
    copies: "Most copies of one card",
    flawless: "Flawless boss kills",
  },
};

const PARTNERS_MAX_FETCHES = 4;
const PARTNERS_TOP_LINEUPS = 8;
let partnersOther = null;        // the team key the team view shows ("a+b+c"), null for the list
let partnersExactOnly = true;    // team view: only games with exactly this group (the default)
let partnersShownTeam = null;    // the team key the state below belongs to; a different team resets it
let partnersAllLineups = false;  // team view: every lineup instead of the top few

// ---- Team key ------------------------------------------------------------

// The slugs of a team key, other players only: lower case, deduped, the owner removed, sorted.
function partnersTeamSlugs(ownerSlug, key) {
  const list = Array.isArray(key) ? key : String(key || "").split("+");
  const owner = String(ownerSlug || "").toLowerCase();
  return [...new Set(list.map(s => String(s).trim().toLowerCase()).filter(s => s && s !== owner))].sort();
}

const partnersTeamKey = (ownerSlug, key) => partnersTeamSlugs(ownerSlug, key).join("+");

// ---- Matching ------------------------------------------------------------

// The owner's runs linked with EVERY slug, one per owner ts, oldest first:
// [{run, ws}] where ws is the link entry {slug, ts, i, name?} of each slug, in slug order.
function partnersTeamLinks(ownerRuns, slugs) {
  const seen = new Set(), out = [];
  if (!slugs.length) return out;
  [...ownerRuns].sort((a, b) => a.ts - b.ts).forEach(run => {
    if (!run.coop || !Array.isArray(run.coop.with) || seen.has(run.ts)) return;
    const ws = slugs.map(s => run.coop.with.find(x => x.slug === s));
    if (ws.some(w => !w)) return;
    seen.add(run.ts);
    out.push({ run, ws });
  });
  return out;
}

const partnersSeat = n => Number.isInteger(n) && n >= 0 ? n : null;

// A copy's own view of who sat where: slug -> that player's seat in THIS copy's party order
// (from the copy's own links), so seat numbers are never carried from one copy to another.
const partnersFrame = list => new Map((Array.isArray(list) ? list : []).map(x => [x.slug, partnersSeat(x.i)]));

// Pairs the links with every member's copy. coops: Map slug -> that member's _coop "runs" object;
// copies: Map slug -> Map ts -> that member's run. Returns {matched, unmatched, total}; each
// matched entry is {owner, members, players, disagree} with owner/members[i] = {run, slug, seat, name?}
// and players = [owner, ...members] (the fixed column order). One member failing drops the run.
function partnersTeamMatch(links, ownerSlug, slugs, coops, copies) {
  const matched = [];
  links.forEach(({ run, ws }) => {
    const members = [];
    for (let i = 0; i < slugs.length; i++) {
      const w = ws[i], slug = slugs[i];
      const back = coops.get(slug)?.[w.ts];
      const linked = back && Array.isArray(back.with) && back.with.some(x => x.slug === ownerSlug && x.ts === run.ts);
      const copy = copies.get(slug)?.get(w.ts);
      if (!linked || !copy) return;
      members.push({ run: copy, slug, seat: partnersSeat(back.i), frame: partnersFrame(back.with), name: w.name || slug });
    }
    const owner = { run, slug: ownerSlug, seat: partnersSeat(run.coop.i), frame: partnersFrame(run.coop.with) };
    matched.push({
      owner, members, players: [owner, ...members],
      disagree: partnersDisagree(owner, members),
    });
  });
  return { matched, unmatched: links.length - matched.length, total: links.length };
}

// Whether the copies of one run disagree: on who won, or on who played what. Parties are compared by
// player (each copy's own seat map), so the same game listed in another seat order is not a disagreement.
function partnersDisagree(owner, members) {
  const ids = [owner, ...members].map(p => p.slug);
  const view = p => {
    const party = Array.isArray(p.run.party) ? p.run.party : null;
    if (!party) return null;
    const seats = ids.map(id => id === p.slug ? p.seat : (p.frame.get(id) ?? null));
    const known = seats.every(x => x !== null);
    return { chars: seats.map(x => x === null ? null : (party[x] ?? null)), rest: known ? party.filter((_, i) => !seats.includes(i)).sort() : null, all: [...party].sort() };
  };
  const mine = view(owner);
  return members.some(m => {
    if (m.run.won !== owner.run.won) return true;
    const theirs = view(m);
    if (!mine || !theirs) return false;  // a copy with no party list is not a disagreement
    if (JSON.stringify(mine.all) !== JSON.stringify(theirs.all)) return true;
    if (mine.chars.some((c, i) => c !== null && theirs.chars[i] !== null && c !== theirs.chars[i])) return true;
    return !!mine.rest && !!theirs.rest && JSON.stringify(mine.rest) !== JSON.stringify(theirs.rest);
  });
}

// Only the games with exactly this group: no other uploader linked to the owner's run. A game with
// a fourth player who is not on the site counts as the group's own game, since every uploader in it is
// the group (the site cannot see anyone else).
const partnersExactLink = (run, slugs) => Array.isArray(run.coop?.with) && run.coop.with.every(w => slugs.includes(w.slug));
const partnersExact = matched => matched.filter(m => partnersExactLink(m.owner.run, m.members.map(x => x.slug)));

// Linked runs that did not match, among the games the toggle shows.
const partnersUnmatched = (links, slugs, matched, exactOnly) =>
  (exactOnly ? links.filter(l => partnersExactLink(l.run, slugs)) : links).length - matched.length;

// Where each player sat in the OWNER's party order (the frame the lineups read): null when unknown.
const partnersOwnerSeats = m => m.players.map((p, i) => i === 0 ? m.owner.seat : (m.owner.frame.get(p.slug) ?? null));

// Runs, wins and losses (the owner's copy decides).
function partnersSummary(matched) {
  const wins = matched.filter(m => m.owner.run.won === true).length;
  return { runs: matched.length, wins, losses: matched.length - wins };
}

// The quickest win, from the owner's copy: {n, ts, slug} or null.
function partnersFastest(matched) {
  let fast = null;
  matched.forEach(m => {
    const r = m.owner.run;
    if (r.won === true && typeof r.mins === "number" && (!fast || r.mins < fast.n)) fast = { n: r.mins, ts: r.ts, slug: m.owner.slug };
  });
  return fast;
}

// Elite fights the party killed, each elite counted once. fights[].won is "that player survived"
// (run.py), so it can't be read from the selected players alone: an elite counts as killed when any
// copy marks it won, OR the run goes on past it (any copy's timeline has a later floor of any kind,
// or a later elite or boss fight is listed), OR the run was won (the owner's copy decides). That
// covers an elite only a player outside the group finished, even when the party died in a normal
// fight afterwards. Copies are lined up by position in their own elite-and-boss list (the same map
// for everyone). null when no copy lists fights, so it is never shown as a 0 it can't back.
function partnersElites(matched) {
  let n = 0, seen = false;
  matched.forEach(m => {
    const copies = m.players.filter(p => Array.isArray(p.run.fights));
    if (!copies.length) return;
    seen = true;
    const lists = copies.map(p => p.run.fights.filter(f => f.type === "elite" || f.type === "boss"));
    // The floors of each copy's elite/boss nodes (the same order as its fights) and the last floor any copy reached.
    const floors = m.players.map(p => (Array.isArray(p.run.timeline) ? p.run.timeline : []).filter(x => x.type === "elite" || x.type === "boss").map(x => x.floor));
    const lastFloor = Math.max(-1, ...m.players.flatMap(p => (Array.isArray(p.run.timeline) ? p.run.timeline : []).map(x => x.floor)).filter(Number.isFinite));
    const longest = Math.max(...lists.map(l => l.length));
    for (let k = 0; k < longest; k++) {
      if (!lists.some(l => l[k]?.type === "elite")) continue;
      const floor = floors.map(f => f[k]).find(Number.isFinite);
      const later = k < longest - 1 || (floor !== undefined && floor < lastFloor);
      if (m.owner.run.won === true || later || lists.some(l => l[k]?.type === "elite" && l[k].won)) n++;
    }
  });
  return seen ? n : null;
}

// How many of a player's readings count as `key` ("op" or "hype"); null when none was read. A reading
// that is OP counts as OP only (the Overview's run readings do the same).
function partnersRateCount(reads, key) {
  if (!reads.some(r => r)) return null;
  return reads.filter(r => r && (key === "op" ? r.op : (!r.op && r.verdict === "ahead"))).length;
}

// A record row is shown unless it needs the mod and nobody has data for it (with no runs at all every
// row stays, so the player columns still show).
const partnersShowRow = (row, runs) => !(row.mod && runs && row.cells.every(c => !c));

// ---- Record math ---------------------------------------------------------

// A copy's per-fight rows that carry `key` (absent = not recorded).
const partnersFights = (run, key) => (run.measured || []).filter(row => Array.isArray(row[key]));

// The most one seat added to any of the `others` seats in one turn: key "damage" or "block".
// Null when no fight of the copy recorded it; 0 when recorded and nothing was added.
function partnersEnabled(run, seat, others, key) {
  const to = (Array.isArray(others) ? others : [others]).filter(s => s !== null && s !== undefined);
  const rows = partnersFights(run, "turnPeakBySlot");
  if (!rows.length || seat === null || !to.length) return null;
  let best = 0;
  rows.forEach(row => row.turnPeakBySlot.forEach(p => {
    if (p.from === seat && to.includes(p.to) && Number.isInteger(p[key])) best = Math.max(best, p[key]);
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

// One definition per record: get(copy, seat, otherSeats) -> {n, id?} or null when the copy
// does not say. sum records add up over the runs instead of taking the best one. mod = needs the mod.
const PARTNERS_RECORDS = [
  { key: "damageTurn", mod: true, get: r => r.records?.damageInTurn ? { n: r.records.damageInTurn.n } : null },
  { key: "blockTurn", mod: true, get: r => r.records?.blockInTurn ? { n: r.records.blockInTurn.n } : null },
  { key: "enabledDamage", mod: true, teammates: true, get: (r, s, o) => { const n = partnersEnabled(r, s, o, "damage"); return n === null ? null : { n }; } },
  { key: "enabledBlock", mod: true, teammates: true, get: (r, s, o) => { const n = partnersEnabled(r, s, o, "block"); return n === null ? null : { n }; } },
  { key: "debuffs", mod: true, get: (r, s) => { const n = partnersSeatPeak(r, s, "debuffsBySlot"); return n === null ? null : { n }; } },
  { key: "cardsGiven", mod: true, get: (r, s) => { const n = partnersSeatPeak(r, s, "cardsGivenBySlot"); return n === null ? null : { n }; } },
  { key: "relics", get: r => Array.isArray(r.finalRelics) ? { n: r.finalRelics.length } : null },
  { key: "deck", get: r => Array.isArray(r.finalDeck) ? { n: r.finalDeck.length } : null },
  { key: "copies", get: r => { const c = partnersMostCopies(r.finalDeck); return c ? { n: c.n, id: c.id } : null; } },
  { key: "flawless", sum: true, totals: true, get: r => { const f = partnersFightList(r); return f ? { n: f.filter(x => x.type === "boss" && x.won && x.dmg === 0).length } : null; } },
];

// Each record for every player: [{key, mod, teammates, sum, totals, of, cells}], cells[i] = null (the
// player's copies do not say) or {n, id, ts, slug, k}: the best in that player's own copy and the run
// holding it (a sum record has no run), k = in how many of the `of` runs it was recorded.
function partnersRecords(matched, players) {
  const count = players ?? (matched.length ? matched[0].players.length : 0);
  return PARTNERS_RECORDS.map(def => {
    const cells = Array.from({ length: count }, (_, i) => {
      let best = null, total = 0, k = 0;
      matched.forEach(m => {
        const p = m.players[i];
        const others = m.players.filter((_, j) => j !== i).map(x => p.frame.get(x.slug) ?? null);
        const v = def.get(p.run, p.seat, others);
        if (!v) return;
        k++;
        total += v.n;
        if (!best || v.n > best.n) best = { n: v.n, id: v.id, ts: p.run.ts, slug: p.slug };
      });
      if (!k) return null;
      return def.sum ? { n: total, k } : { ...best, k };
    });
    return { key: def.key, mod: !!def.mod, teammates: !!def.teammates, sum: !!def.sum, totals: !!def.totals, of: matched.length, cells };
  });
}

// The lineups of the shared runs, from the owner's copy, most played first:
// [{chars, extras, wins, losses}]. chars[i] = player i's character (null when the seat is unknown),
// extras = the characters of the party members who are not on the team, sorted, an empty seat as null
// (none at all when a team member's seat is unknown);
// extraWho[i] = {slug, name} of the uploader behind extras[i] (from the owner's links), null when that
// player is not linked on the site. A lineup splits when the same character is played by different people.
function partnersLineups(matched) {
  const map = new Map();
  matched.forEach(m => {
    const party = Array.isArray(m.owner.run.party) ? m.owner.run.party : [];
    const seats = partnersOwnerSeats(m);
    const chars = seats.map(s => (s !== null && party[s]) || null);
    const link = Array.isArray(m.owner.run.coop?.with) ? m.owner.run.coop.with : [];
    // With a team member's seat unknown, a left-over party member could be that member: no extras then.
    const pairs = seats.some(s => s === null) ? [] : party.map((ch, i) => ({ ch: ch || null, w: link.find(x => x.i === i) || null, i }))
      .filter(x => !seats.includes(x.i))
      .map(x => ({ ch: x.ch, who: x.w ? { slug: x.w.slug, name: x.w.name || x.w.slug } : null }));
    const cmp = (x, y) => x === y ? 0 : x === null ? 1 : y === null ? -1 : x < y ? -1 : 1;
    pairs.sort((x, y) => cmp(x.ch, y.ch) || cmp(x.who?.slug ?? null, y.who?.slug ?? null));
    const extras = pairs.map(x => x.ch), extraWho = pairs.map(x => x.who);
    const key = JSON.stringify([chars, extras, extraWho.map(w => w?.slug ?? null)]);
    const row = map.get(key) || { chars, extras, extraWho, wins: 0, losses: 0 };
    if (m.owner.run.won === true) row.wins++; else row.losses++;
    map.set(key, row);
  });
  const games = r => r.wins + r.losses;
  return [...map.entries()].sort((a, b) => games(b[1]) - games(a[1]) || (a[0] < b[0] ? -1 : 1)).map(e => e[1]);
}

// Multiplayer-only cards by the shared runs whose final deck holds them, most-held first:
// [{id, n, wins, offered, picked}]. n = shared runs whose final deck has the card, wins = those the
// team won (the owner's copy decides), offered/picked = how many times the card appeared in this
// player's own reward screens (copy.cardsOffered[id] = [{floor, picked}], as the Cards page counts
// them) over all the shared runs. idx = the player's column.
function partnersFavoriteCards(matched, idx, coopIds, limit = 5, minRuns = 2) {
  const cards = new Map();
  matched.forEach(m => {
    const copy = m.players[idx].run;
    if (!Array.isArray(copy.finalDeck)) return;
    new Set(copy.finalDeck.map(c => c.id)).forEach(id => {
      if (!coopIds.has(id)) return;
      const c = cards.get(id) || { id, n: 0, wins: 0, offered: 0, picked: 0 };
      c.n++;
      if (m.owner.run.won === true) c.wins++;
      cards.set(id, c);
    });
  });
  cards.forEach(c => matched.forEach(m => {
    const locs = m.players[idx].run.cardsOffered?.[c.id];
    if (Array.isArray(locs)) locs.forEach(loc => { c.offered++; if (loc.picked) c.picked++; });
  }));
  // Most runs first, then most won; equal cards keep the order they first appeared in (oldest run first).
  return [...cards.values()].filter(c => c.n >= minRuns).sort((a, b) => b.n - a.n || b.wins - a.wins).slice(0, limit);
}

// The synergies a player's final decks had in the shared runs: [{name, wins, losses}], most
// runs first. namesOf(copy) is the Overview's runSynergies (js/card-face.js).
function partnersSynergies(matched, idx, namesOf, limit = 5) {
  const rows = new Map();
  matched.forEach(m => {
    if (typeof m.owner.run.won !== "boolean") return;
    namesOf(m.players[idx].run).forEach(name => {
      const r = rows.get(name) || { name, wins: 0, losses: 0 };
      if (m.owner.run.won) r.wins++; else r.losses++;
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

// The team's matched runs. slugs = the other players, sorted (partnersTeamSlugs).
async function partnersLoadTeam(slugs) {
  const me = DATA.profile.slug;
  const links = partnersTeamLinks(DATA.runsData, slugs);
  const coops = new Map(), copies = new Map();
  await Promise.all(slugs.map(async (slug, i) => {
    const [coop, mine] = await Promise.all([partnersCoop(slug), partnersCopies(slug, links.map(l => l.ws[i].ts))]);
    coops.set(slug, coop);
    copies.set(slug, mine);
  }));
  return { links, slugs, ...partnersTeamMatch(links, me, slugs, coops, copies) };
}

// ---- Drawing -------------------------------------------------------------

const PARTNERS_STYLE = `
/* Surfaces, type and controls are the site's own (AGENTS.md "Styling"): .chart-box panels as on the
   Overview, .roster-card tiles and .rs-* figures as on the Players page, .pill, .roster-seg,
   .pivot tables, .chart-caption. The rules here only place them. */
#partners-box h2 a { color: inherit; text-decoration: none; }
#partners-box .partners-head { margin: 0 0 0.75rem; }
.partners-list-section { margin: 0 0 2rem; }
.partners-list-section > h2 { margin: 0 0 0.75rem; font-size: var(--fs-sec); color: #fff; }
.partners-names { display: flex; flex-direction: column; min-width: 0; }
.partners-chips { display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 1rem; }
.partners-summary { flex-wrap: wrap; justify-content: flex-start; align-items: flex-end; gap: 0.75rem 2rem; margin: 0 0 1rem; }
.partners-summary .rs-tile { border-left: 0; padding-left: 0; }
.partners-summary .rs-big a { color: inherit; text-decoration: none; white-space: nowrap; }
.partners-seg-row { margin: 0 0 0.6rem; }
.partners-wrap { overflow-x: auto; }
.partners-table { width: auto; min-width: 0; max-width: 100%; }
.partners-table th, .partners-table td { padding: 0.4rem 0.9rem; vertical-align: top; text-align: left; border-bottom: 1px solid var(--hairline); }
.partners-table thead th { white-space: normal; overflow-wrap: normal; word-break: normal; }
.partners-table tbody th { max-width: 16rem; font-weight: 600; color: var(--text); white-space: normal; position: sticky; left: 0; background: var(--panel); z-index: 1; }
.partners-table tbody th small { display: block; font-weight: 400; color: var(--text-dim); font-size: var(--fs-xs); }
.partners-table td > a, .partners-table td > b, .partners-table .partners-side { white-space: nowrap; }
.partners-table td b { font-size: var(--fs-xl); font-family: var(--font-head); line-height: 1.1; }
.partners-table td a { color: inherit; text-decoration: none; }
.partners-table td small { display: block; color: var(--text-dim); font-size: var(--fs-xs); }
.partners-table .partners-group th { background: transparent; color: var(--text-dim); font-size: var(--fs-xs); text-transform: uppercase; }
.partners-lblrow { display: none; }
.partners-table .char-icon { width: 2rem; height: 2rem; }
.partners-table .partners-chars { display: inline-flex; gap: 0.4rem; flex-wrap: wrap; }
.partners-side { display: inline-flex; align-items: center; gap: 0.4rem; flex-wrap: nowrap; }
.partners-lineups .partners-lu-wl { white-space: nowrap; }
.partners-lineups .partners-side { flex-wrap: wrap; white-space: normal; }
.partners-lineups .pill { min-width: 0; overflow-wrap: anywhere; }
.partners-lineups-more { margin: 0.75rem 0 0; }
.partners-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 8rem), 1fr)); gap: 0.5rem; }
.partners-cards figure { margin: 0; min-width: 0; text-align: center; }
.partners-cards figcaption { color: var(--text); font-size: var(--fs-md); font-weight: 600; }
.partners-cards figcaption small { display: block; color: var(--text-dim); font-size: var(--fs-xs); font-weight: 400; }
.partners-players { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr)); gap: 1rem; }
.partners-players > div { min-width: 0; }
.partners-players h4 { margin: 0 0 0.5rem; font-size: var(--fs-md); overflow-wrap: anywhere; }
.partners-players h4 a { color: var(--text); text-decoration: none; }
@media (max-width: 700px) {
  .partners-cards { grid-template-columns: repeat(auto-fill, minmax(min(100%, 5rem), 1fr)); }
  .partners-lblrow { display: table-row; }
  .partners-lblrow th { padding: 0.6rem 0.3rem 0.1rem; border-bottom: 0; font-weight: 600; text-align: left; }
  .partners-lblrow th small { display: inline; margin-left: 0.4rem; font-weight: 400; color: var(--text-dim); font-size: var(--fs-xs); }
  .partners-lblrow + tr > th, .partners-corner { display: none; }
  .partners-table th, .partners-table td { padding: 0.3rem; min-width: 0; }
  .partners-table thead th { font-size: var(--fs-xs); }
  .partners-table td b { font-size: var(--fs-lg); }
  .partners-table .partners-group th { position: static; }
  .partners-table .char-icon { width: 1.6rem; height: 1.6rem; }
  .partners-lineups .partners-lu-pct { display: none; }
}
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
const partnersNone = `<span class="chart-caption">${PARTNERS_TEXT.notRecorded}</span>`;
// A panel as the Overview builds one: .chart-box with its heading, spaced by .grid-1.
const partnersPanel = (title, inner, inGrid = false) => `<section class="chart-box${inGrid ? "" : " grid-1"}"><h2>${title}</h2>${inner}</section>`;
const partnersHead = inner => `<h2 class="group-head partners-head">${inner}</h2>`;
const partnersWL = (w, l) => `${w}–${l}`;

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

// Every distinct set of 2 or more other players that played one of the owner's runs:
// [{slugs (sorted), names, key}].
function partnersGroupSets() {
  const out = new Map();
  DATA.runsData.forEach(run => {
    const w = run.coop?.with;
    if (!Array.isArray(w) || w.length < 2) return;
    const slugs = partnersTeamSlugs(DATA.profile.slug, w.map(x => x.slug));
    if (slugs.length < 2 || slugs.length > 3) return;
    const key = slugs.join("+");
    if (!out.has(key)) out.set(key, { key, slugs, names: slugs.map(s => w.find(x => x.slug === s)?.name || s) });
  });
  return [...out.values()];
}

async function renderPartnersPage() {
  partnersEnsureStyles();
  const box = partnersBox();
  if (!DATA.profile) { box.innerHTML = ""; return; }
  const token = ++partnersRenderToken;
  const slugs = partnersOther ? partnersTeamSlugs(DATA.profile.slug, partnersOther) : [];
  if (slugs.length) await renderPartnersTeam(box, slugs, token);
  else await renderPartnersList(box, token);
}
let partnersRenderToken = 0;

// The groups (2 or 3 other players seen together) and the single partners, each most runs together
// first. Everything loads one team at a time (each loads its months, four at a time, the
// copies are cached) and the list repaints as they come in.
async function renderPartnersList(box, token) {
  partnersShownTeam = null;
  const head = "";  // the tab names the page; the sections below are the headings
  box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  const groups = partnersGroupSets().map(g => ({ ...g, solo: false }));
  const singles = [...partnersLinked().values()].map(e => ({ key: e.slug, slugs: [e.slug], names: [e.name], solo: true }));
  const found = [];
  // A tile is the Players page's card (.roster-card) with its figures (.rs-tiles): runs first, then W-L.
  const tile = e => `<a class="roster-card" href="#partners/${e.slugs.map(encodeURIComponent).join("+")}"><span class="partners-names">${e.names.map(n => `<span class="rs-name">${escapeHtml(n)}</span>`).join("")}</span>` +
    `<span class="rs-tiles"><span class="rs-tile"><span class="rs-big"><b>${e.runs}</b></span><span class="rs-label">${PARTNERS_TEXT.runsShort(e.runs)}</span></span>` +
    `<span class="rs-tile"><span class="rs-big">${partnersWL(e.wins, e.losses)}</span><span class="rs-label">${PARTNERS_TEXT.record_}</span></span></span></a>`;
  const section = (title, rows) => rows.length ? `<div class="partners-list-section"><h2>${title}</h2><div class="roster-grid">${rows.map(tile).join("")}</div></div>` : "";
  const paint = () => {
    const rows = [...found].sort((a, b) => b.runs - a.runs || (a.key < b.key ? -1 : 1));
    box.innerHTML = head + section(PARTNERS_TEXT.groups, rows.filter(e => !e.solo)) + section(PARTNERS_TEXT.partners, rows.filter(e => e.solo));
  };
  for (const e of [...groups, ...singles]) {
    let team = null;
    try { team = await partnersLoadTeam(e.slugs); } catch { team = null; }
    if (token !== partnersRenderToken) return;
    // A tile counts only the games with exactly this group (what the team page opens on).
    const exact = team ? partnersExact(team.matched) : [];
    if (exact.length) { found.push({ ...e, runs: exact.length, ...partnersSummary(exact) }); paint(); }
  }
  if (!found.length) box.innerHTML = head;
}

const partnersBarsHtml = (key, n) => `<span class="partners-side">${keepBarsHtml(key === "op" ? "op" : "ahead", 4, key === "op" ? "OP" : "Hype")}<b>${n}</b></span>`;

function partnersReading(run) {
  try {
    if (run.mode === "dread" || !DATA.fightDemand?.cuts) return null;
    return runReadingOf(run);
  } catch { return null; }
}

const partnersPct = (a, b) => b ? `${Math.round(a / b * 100)}%` : "-";

function partnersCardsHtml(list, of) {
  return `<div class="partners-cards">${list.map(c => `<figure>${opBoardCardHtml({ id: c.id, upgrade: 0 }) || `<span class="opb-card" ${cardPopAttrs(c.id, 0)} tabindex="0">${escapeHtml(cardInfo(c.id)?.title || fmtCardLabel(c.id))}</span>`}` +
    `<figcaption>${of ? PARTNERS_TEXT.inRuns(c.n, of) : c.n}${c.offered ? `<small>${PARTNERS_TEXT.pick} ${partnersPct(c.picked, c.offered)}</small>` : ""}<small>${PARTNERS_TEXT.win} ${partnersPct(c.wins, c.n)}</small></figcaption></figure>`).join("")}</div>`;
}

// One player's synergy table, in the Overview's "Win % by synergy" markup.
function partnersSynergyHtml(rows) {
  return `<table class="pivot overview-synergy-table"><thead><tr><th scope="col">${PARTNERS_TEXT.synergy}</th><th scope="col">${PARTNERS_TEXT.record_}</th><th scope="col">${PARTNERS_TEXT.winPct}</th></tr></thead><tbody>${rows.map(({ name, wins, losses }) => {
    const pct = Math.round(wins / (wins + losses) * 100);
    return `<tr><th scope="row">${escapeHtml(name)}</th><td class="osyn-record"><b class="osyn-w">${wins}</b>–<b class="osyn-l">${losses}</b></td>` +
      `<td class="osyn-pct"><span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%</td></tr>`;
  }).join("")}</tbody></table>`;
}

// One table row: label cell (with an optional muted note) and one cell per player.
// cells[i] = null (not recorded) or {n, html}. Nobody is marked as ahead of anyone else. A row where
// only some players have data shows the site's muted dash for the others; a row with no data at all
// shows one "Not recorded".
function partnersRowHtml(label, note, cells, title = "") {
  const have = cells.filter(c => c);
  const tds = !have.length ? `<td colspan="${cells.length}">${partnersNone}</td>` : cells.map(c => `<td>${c ? c.html : "—"}</td>`).join("");
  const lbl = `${label}${note ? `<small>${note}</small>` : ""}`;
  return `<tr class="partners-lblrow" aria-hidden="true"><th colspan="${cells.length}">${lbl}</th></tr>` +
    `<tr><th scope="row"${title ? ` title="${escapeHtml(title)}"` : ""}>${lbl}</th>${tds}</tr>`;
}

// A record cell: the number linking to that player's run, a muted card name, "in k of N" when short.
function partnersRecordCell(c, of) {
  if (!c) return null;  // null is "no data"; a recorded 0 is shown as 0
  const big = c.ts != null ? `<a href="${partnersHref(c.slug)}#detail/${c.ts}"><b>${c.n}</b></a>` : `<b>${c.n}</b>`;
  const card = c.id ? `<small>${escapeHtml(fmtCardLabel(c.id))}</small>` : "";
  const part = c.k < of ? `<small>${PARTNERS_TEXT.inOf(c.k, of)}</small>` : "";
  return { n: c.n, html: big + card + part };
}

function partnersLineupsHtml(lineups, names) {
  const showExtras = lineups.some(l => l.extras.length);
  const shown = partnersAllLineups ? lineups : lineups.slice(0, PARTNERS_TOP_LINEUPS);
  const icon = ch => ch ? charIconHtml(ch) : `<span class="chart-caption">${PARTNERS_TEXT.unknownChar}</span>`;
  // A known character is its icon (the team's size); the word is only for an unknown character. A player on the site gets a name pill.
  const extra = (ch, who) => `<span class="partners-side">${icon(ch)}` +
    (who ? `<a class="pill pill-sm" href="${partnersHref(who.slug)}">${escapeHtml(who.name)}</a>` : "") + `</span>`;
  const rows = shown.map(l => {
    const pct = Math.round(l.wins / (l.wins + l.losses) * 100);
    return `<tr>${l.chars.map(ch => `<td>${icon(ch)}</td>`).join("")}` +
      (showExtras ? `<td><span class="partners-chars">${l.extras.map((ch, i) => extra(ch, l.extraWho?.[i])).join("")}</span></td>` : "") +
      `<td class="partners-lu-wl">${partnersWL(l.wins, l.losses)}</td>` +
      `<td class="osyn-pct partners-lu-pct"><span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%</td></tr>`;
  }).join("");
  const more = lineups.length > PARTNERS_TOP_LINEUPS
    ? `<div class="partners-lineups-more"><button type="button" class="pill" data-partners-lineups>${partnersAllLineups ? PARTNERS_TEXT.showFewer : PARTNERS_TEXT.showAll(lineups.length)}</button></div>` : "";
  return `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table partners-lineups"><thead><tr>${names.map(n => `<th scope="col">${escapeHtml(n)}</th>`).join("")}` +
    `${showExtras ? `<th scope="col">${PARTNERS_TEXT.others}</th>` : ""}<th scope="col" class="partners-lu-wl">${PARTNERS_TEXT.record_}</th><th scope="col" class="partners-lu-pct">${PARTNERS_TEXT.winPct}</th></tr></thead><tbody>${rows}</tbody></table></div>${more}`;
}

async function renderPartnersTeam(box, slugs, token) {
  const head = partnersHead(`<a href="#partners">${PARTNERS_TEXT.heading}</a>`);
  box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  const teamKey = slugs.join("+");
  if (partnersShownTeam !== teamKey) { partnersShownTeam = teamKey; partnersExactOnly = true; partnersAllLineups = false; }
  let team;
  try { team = await partnersLoadTeam(slugs); } catch { team = null; }
  if (token !== partnersRenderToken) return;
  if (!team) { box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.failed}</p>`; return; }
  const linked = partnersLinked();
  const nameOf = new Map([[DATA.profile.slug, DATA.profile.name || DATA.profile.slug]]);
  slugs.forEach(s => nameOf.set(s, linked.get(s)?.name || s));
  const order = [DATA.profile.slug, ...slugs];
  const names = order.map(s => nameOf.get(s));
  const size = order.length;
  const paint = () => {
    const all = team.matched;
    const matched = partnersExactOnly ? partnersExact(all) : all;
    const sum = partnersSummary(matched);
    const fast = partnersFastest(matched);
    const elites = partnersElites(matched);
    const disagree = matched.filter(m => m.disagree).length;
    const unmatched = partnersUnmatched(team.links, slugs, matched, partnersExactOnly);
    const chips = order.map(s => `<a class="pill pill-sm" href="${partnersHref(s)}">${escapeHtml(nameOf.get(s))}</a>`).join("");
    const figure = (big, label) => `<span class="rs-tile"><span class="rs-big">${big}</span><span class="rs-label">${label}</span></span>`;
    const figures = [figure(sum.runs, PARTNERS_TEXT.runsLabel(sum.runs)), figure(partnersWL(sum.wins, sum.losses), PARTNERS_TEXT.record_),
      figure(`${sum.runs ? Math.round(sum.wins / sum.runs * 100) : 0}%`, PARTNERS_TEXT.wonLabel)];
    if (fast) figures.push(figure(`<a href="${partnersHref(fast.slug)}#detail/${fast.ts}">${fmtHrsMin(fast.n)}</a>`, PARTNERS_TEXT.fastestWin));
    if (elites !== null) figures.push(figure(elites, PARTNERS_TEXT.elitesLabel));
    const muted = [unmatched ? `${PARTNERS_TEXT.notMatched}: ${unmatched}` : "", disagree ? `${PARTNERS_TEXT.disagree}: ${disagree}` : ""].filter(Boolean);
    const seg = `<div class="roster-seg partners-seg-row" role="group">` +
      [[false, PARTNERS_TEXT.playedTogether], [true, PARTNERS_TEXT.onlyThisGroup]].map(([exact, label]) =>
        `<button type="button" class="roster-seg-btn" data-partners-exact="${exact}" aria-pressed="${exact === partnersExactOnly}">${label}</button>`).join("") + `</div>`;
    // Said only when "Played together" really holds more games than "Only this group".
    const note = !partnersExactOnly && all.length > partnersExact(all).length ? `<p class="chart-caption">${PARTNERS_TEXT.includesOthers}</p>` : "";
    const empty = matched.length ? "" : `<p class="chart-caption">${PARTNERS_TEXT.noRuns}</p>`;
    const header = `<section class="chart-box grid-1"><div class="partners-chips">${chips}</div><div class="rs-tiles partners-summary">${figures.join("")}</div>` +
      `${muted.length ? `<p class="chart-caption">${muted.join(" · ")}</p>` : ""}${seg}${note}${empty}</section>`;

    // Player records
    const reads = i => matched.map(m => partnersReading(m.players[i].run));
    const rateCells = key => order.map((_, i) => {
      const n = partnersRateCount(reads(i), key);
      if (n === null) return null;
      const rated = reads(i).filter(r => r).length;  // runs the benchmark could rate
      return { n, html: partnersBarsHtml(key, n) + (rated < matched.length ? `<small>${PARTNERS_TEXT.inOf(rated, matched.length)}</small>` : "") };
    });
    const th = names.map(n => `<th scope="col">${escapeHtml(n)}</th>`).join("");
    const recs = partnersRecords(matched, size);
    let body = partnersRowHtml(PARTNERS_TEXT.hype, "", rateCells("hype")) + partnersRowHtml(PARTNERS_TEXT.op, "", rateCells("op"));
    let totals = "", modShown = false;
    recs.forEach(row => {
      // A mod row nobody has data for is left out; every other row stays, with a dash for a player without data.
      if (!partnersShowRow(row, matched.length)) return;
      if (row.mod) modShown = true;
      const label = PARTNERS_TEXT.record[row.key];
      const html = partnersRowHtml(label, "", row.cells.map(c => partnersRecordCell(c, row.of)), row.teammates ? PARTNERS_TEXT.toPlayersOnPage : "");
      if (row.totals) totals += html; else body += html;
    });
    const modLine = modShown ? `<p class="chart-caption">${PARTNERS_TEXT.modCaption}</p>` : "";
    const records = partnersPanel(PARTNERS_TEXT.playerRecords, `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table"><thead><tr><td class="partners-corner"></td>${th}</tr></thead><tbody>${body}` +
      `<tr class="partners-group"><th scope="rowgroup" colspan="${size + 1}">${PARTNERS_TEXT.totals}</th></tr>${totals}</tbody></table></div>${modLine}`, true);

    // Lineups
    const lineups = partnersLineups(matched);
    const lineupHtml = partnersPanel(PARTNERS_TEXT.lineups, lineups.length ? partnersLineupsHtml(lineups, names) : `<p class="chart-caption">${PARTNERS_TEXT.noLineups}</p>`, true);

    // Cards and synergies, one block per player
    const coopIds = new Set(DATA.cardCoop || []);
    const perPlayer = (f, empty) => `<div class="partners-players">${order.map((s, i) => {
      const inner = f(i);
      return `<div><h4><a href="${partnersHref(s)}">${escapeHtml(names[i])}</a></h4>${inner || `<p class="chart-caption">${empty}</p>`}</div>`;
    }).join("")}</div>`;
    const favs = order.map((_, i) => partnersFavoriteCards(matched, i, coopIds));
    const fav = i => favs[i].length ? partnersCardsHtml(favs[i], matched.length) : "";
    const syn = i => { const l = partnersSynergies(matched, i, runSynergies); return l.length ? partnersSynergyHtml(l) : ""; };

    // The favourites panel is left out when nobody has a card in 2 or more runs.
    box.innerHTML = head + header + `<div class="grid-2">${records}${lineupHtml}</div>` +
      (favs.some(l => l.length) ? partnersPanel(PARTNERS_TEXT.favorites, perPlayer(fav, PARTNERS_TEXT.notEnoughRuns)) : "") +
      partnersPanel(PARTNERS_TEXT.synergies, perPlayer(syn, PARTNERS_TEXT.noSynergies));
    box.querySelectorAll("[data-partners-exact]").forEach(btn => btn.addEventListener("click", () => {
      partnersExactOnly = btn.dataset.partnersExact === "true";
      paint();
    }));
    box.querySelector("[data-partners-lineups]")?.addEventListener("click", () => { partnersAllLineups = !partnersAllLineups; paint(); });
  };
  paint();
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
