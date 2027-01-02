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
  ratedCaption: "Hype and OP only count rated runs.",
  modCaption: "Turn, teammate and debuff records only count runs the mod tracked.",
  inRuns: (k, n) => `in ${fmtInt(k)} of ${fmtInt(n)} runs`,
  elitesLabel: "Elites killed",
  unknownChar: "Unknown",
  favorites: "Favorite multiplayer cards",
  noFavorites: "No multiplayer card in more than one run yet",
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
  ascension: "Ascension",
  ascShort: "Asc",
  ascTo: (a, b) => `${a} to ${b}`,
  finalBosses: "Final bosses",
  boss: "Boss",
  fought: "Fought",
  wonCol: "Won",
  winRate: "Win rate",
  notCounted: n => `Not counted: ${n} ${n === 1 ? "fight" : "fights"} where the result isn't recorded.`,
  lethal: "Most lethal fights",
  lethalLine: "Fights that ended the group's runs.",
  noFightEnded: "No fight ended a run yet",
  fight: "Fight",
  endedRun: "Ended the run",
  notKnown: "Not known",
  rate: "Death rate",
  showAllFights: n => `Show all ${fmtInt(n)} fights`,   // draft: the Show all pill's wording for this table
  hype: "Hype runs",
  op: "OP runs",
  rolls: "Rock paper scissors",
  rollsNote: "won–lost",
  rollsAria: (won, lost) => `${won} won, ${lost} lost`,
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

// The panels every team page shows, as keys of PARTNERS_TEXT, in the order they are drawn. A panel is
// never left out for lack of data (it shows a one-line reason). tools/check_partners_sections.py reads
// this list and fails when a team page lacks one of them, or draws a panel that is not listed.
const PARTNERS_PANELS = ["playerRecords", "lineups", "finalBosses", "lethal", "favorites", "synergies"];

const PARTNERS_MAX_FETCHES = 4;
const PARTNERS_TOP_LINEUPS = 8;
const PARTNERS_TOP_FIGHTS = 5;
const PARTNERS_NONE = "—";  // the one mark for a value that is not there
let partnersOther = null;        // the team key the team view shows ("a+b+c"), null for the list
let partnersShownTeam = null;    // the team key the state below belongs to; a different team resets it
let partnersAllLineups = false;  // team view: every lineup instead of the top few
let partnersAllFights = false;   // team view: every lethal fight instead of the top few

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
    if (partnersAsc(m.run) !== partnersAsc(owner.run)) return true;  // the owner's copy is used; the run is listed in the note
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

// Linked runs that did not match, among the games with exactly this group.
const partnersUnmatched = (links, slugs, matched) =>
  links.filter(l => partnersExactLink(l.run, slugs)).length - matched.length;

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
  { key: "enabledDamage", mod: true, get: (r, s, o) => { const n = partnersEnabled(r, s, o, "damage"); return n === null ? null : { n }; } },
  { key: "enabledBlock", mod: true, get: (r, s, o) => { const n = partnersEnabled(r, s, o, "block"); return n === null ? null : { n }; } },
  { key: "debuffs", mod: true, get: (r, s) => { const n = partnersSeatPeak(r, s, "debuffsBySlot"); return n === null ? null : { n }; } },
  { key: "cardsGiven", mod: true, get: (r, s) => { const n = partnersSeatPeak(r, s, "cardsGivenBySlot"); return n === null ? null : { n }; } },
  { key: "relics", get: r => Array.isArray(r.finalRelics) ? { n: r.finalRelics.length } : null },
  { key: "deck", get: r => Array.isArray(r.finalDeck) ? { n: r.finalDeck.length } : null },
  { key: "copies", get: r => { const c = partnersMostCopies(r.finalDeck); return c ? { n: c.n, id: c.id } : null; } },
  { key: "flawless", sum: true, totals: true, get: r => { const f = partnersFightList(r); return f ? { n: f.filter(x => x.type === "boss" && x.won && x.dmg === 0).length } : null; } },
];

// Each record for every player: [{key, mod, sum, totals, of, cells}], cells[i] = null (the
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
    return { key: def.key, mod: !!def.mod, sum: !!def.sum, totals: !!def.totals, of: matched.length, cells };
  });
}

// Rock paper scissors rolls on multiplayer chest relics (run.relicRolls, from the mod's log), one cell per
// player: {won, lost} over every roll that player was in, against anyone in the party. Each chest of a run
// is taken once (floor + round), from the owner's copy first, then the members'. A copy that cannot place
// every team member's seat is left out. null = no matched run has a readable log.
function partnersRolls(matched, count) {
  const cells = Array.from({ length: count }, () => null);
  matched.forEach(m => {
    let seen = null;  // made at the first readable copy: most runs have no log
    m.players.forEach(p => {
      if (!Array.isArray(p.run.relicRolls)) return;
      const seats = m.players.map(x => x === p || x.slug === p.slug ? p.seat : (p.frame.get(x.slug) ?? null));
      if (seats.some(s => s === null)) return;
      seen = seen || new Set();
      seats.forEach((_, i) => { cells[i] = cells[i] || { won: 0, lost: 0 }; });
      p.run.relicRolls.forEach(chest => {
        const key = `${chest.floor}:${chest.round || 0}`;
        if (seen.has(key)) return;
        seen.add(key);
        chest.rolls.forEach(roll => seats.forEach((s, i) => {
          if (roll.who.includes(s)) cells[i][chest.got[roll.relic] === s ? "won" : "lost"]++;
        }));
      });
    });
  });
  return cells;
}

// The row under Totals, or nothing when no player has a log. No player is marked as ahead.
function partnersRollsRow(cells) {
  if (cells.every(c => !c)) return "";
  return partnersRowHtml(PARTNERS_TEXT.rolls, PARTNERS_TEXT.rollsNote, cells.map(c => c &&
    { n: c.won, html: `<b role="img" aria-label="${PARTNERS_TEXT.rollsAria(c.won, c.lost)}">${fmtInt(c.won)}–${fmtInt(c.lost)}</b>` }));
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
    const row = map.get(key) || { chars, extras, extraWho, wins: 0, losses: 0, ascRuns: [] };
    row.ascRuns.push(m.owner.run);
    if (m.owner.run.won === true) row.wins++; else row.losses++;
    map.set(key, row);
  });
  const games = r => r.wins + r.losses;
  map.forEach(row => { row.asc = partnersAscRange(row.ascRuns); delete row.ascRuns; });
  return [...map.entries()].sort((a, b) => games(b[1]) - games(a[1]) || (a[0] < b[0] ? -1 : 1)).map(e => e[1]);
}

// Multiplayer-only cards by the shared runs whose final deck holds them, most-held first:
// [{id, n, wins, offered, picked}]. n = shared runs whose final deck has the card, wins = those the
// team won (the owner's copy decides), offered/picked = how many times the card appeared in this
// player's own reward screens (copy.cardsOffered[id] = [{floor, picked}], as the Cards page's Rewards
// view counts them, shop rows left out) over all the shared runs. idx = the player's column.
// Few shared runs rarely repeat a card, so a team with under 10 runs together counts a card held in even one run.
const partnersFavMinRuns = runs => (runs < 10 ? 1 : 2);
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
    // A "void" row (a card that was no choice) is neither offered nor picked; shop rows are not rewards.
    if (Array.isArray(locs)) locs.forEach(loc => { if (loc.void || isShopRow(loc, m.players[idx].run)) return; c.offered++; if (loc.picked) c.picked++; });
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

// ---- Ascension ------------------------------------------------------------

// A run's ascension as the site reads it (Dread is its own rung); null when the record has none.
const partnersAsc = run => { const a = runAsc(run); return Number.isInteger(a) ? a : null; };

// The ascensions a set of runs covers, from the runs' own copy: {min, max, dread} or null when none is known.
// Dread is kept apart so it is never part of the number range.
function partnersAscRange(runs) {
  let min = null, max = null, dread = false;
  runs.forEach(r => {
    const a = partnersAsc(r);
    if (a === null) return;
    if (a === DREAD_ASC) { dread = true; return; }
    min = min === null ? a : Math.min(min, a);
    max = max === null ? a : Math.max(max, a);
  });
  return min === null && !dread ? null : { min, max, dread };
}

// "A3 to A10", one value when all match, plus the site's Dread mark when Dread runs are covered; null when unknown.
function partnersAscHtml(range) {
  if (!range) return null;
  const parts = [];
  if (range.min !== null) parts.push(range.min === range.max ? ascHtml(range.min) : PARTNERS_TEXT.ascTo(ascHtml(range.min), ascHtml(range.max)));
  if (range.dread) parts.push(ascHtml(DREAD_ASC));
  return parts.join(" ");
}

// ---- Combat outcomes -------------------------------------------------------

const PARTNERS_COMBAT_TYPES = new Set(["monster", "elite", "boss"]);
const partnersNodeKey = n => `${n.act}:${n.floor}`;
const partnersNodeOrder = n => n.act * 100000 + n.floor;
const partnersTimeline = r => Array.isArray(r?.timeline) ? r.timeline.filter(n => n && Number.isFinite(n.act) && Number.isFinite(n.floor)) : [];

// Every timeline of the run, each with the seat it belongs to in the OWNER's party order: the owner's own,
// the other seats' timelines the owner's copy keeps (partySeats), and each other player's own copy.
function partnersSources(m) {
  const out = [{ seat: m.owner.seat, nodes: partnersTimeline(m.owner.run) }];
  (Array.isArray(m.owner.run.partySeats) ? m.owner.run.partySeats : []).forEach((s, slot) => {
    if (s && Array.isArray(s.timeline)) out.push({ seat: slot, nodes: partnersTimeline(s) });
  });
  const seats = partnersOwnerSeats(m);
  m.players.forEach((p, i) => { if (i > 0) out.push({ seat: seats[i], nodes: partnersTimeline(p.run) }); });
  return out;
}

// One seat's HP after a node, from every source for that seat: "zero", "alive", "unknown" (no explicit
// HP: a missing value is never read as 0) or "conflict" (sources disagree).
function partnersSeatHp(sources, seat, key) {
  const vals = [];
  sources.forEach(s => {
    if (s.seat !== seat) return;
    const n = s.nodes.find(x => partnersNodeKey(x) === key);
    // hpKnown:false is a 0 the parser filled in, not a recorded one: it is never evidence of a death.
    if (n && n.hpKnown !== false && typeof n.hpAfter === "number" && Number.isFinite(n.hpAfter)) vals.push(n.hpAfter);
  });
  if (!vals.length) return "unknown";
  if (vals.every(v => v <= 0)) return "zero";
  return vals.every(v => v > 0) ? "alive" : "conflict";
}

// What the copies say about how the run ended: the one `end` block, null when no copy has one (older
// records), or "conflict" when the copies' blocks differ.
function partnersEnd(m) {
  const ends = m.players.map(p => p.run.end).filter(e => e && typeof e === "object");
  if (!ends.length) return null;
  const sig = e => JSON.stringify([e.abandoned ?? null, e.room_type ?? null, e.room_id ?? null, e.killed_by_encounter ?? null, e.killed_by_event ?? null]);
  return ends.every(e => sig(e) === sig(ends[0])) ? ends[0] : "conflict";
}

// The fights of one run, once each, aligned across the copies by act and floor:
// {fights: [{key, act, floor, type, enc, outcome}], conflict}.
// outcome: "passed" (the run went on past it, or was won), "ended" (it ended the run: the run's last room is this
// combat, not abandoned, every seat explicitly at 0), "abandoned" (the run was abandoned there), "other" (known not
// to have ended the run: ended in another room, or a seat still alive) or "unknown". A fight where the copies name different encounters, or
// show both progress and an ending there, is a conflict (listed in the disagreement note; shown as unknown, or
// left out when the encounter itself is in dispute).
function partnersFightOutcomes(m) {
  const sources = partnersSources(m);
  const union = new Map();
  sources.forEach(s => s.nodes.forEach(n => {
    const e = union.get(partnersNodeKey(n)) || { key: partnersNodeKey(n), act: n.act, floor: n.floor, types: new Set(), encs: new Set(), fights: new Set() };
    if (n.type) e.types.add(n.type);
    if (n.enc) e.encs.add(n.enc);
    if (n.fight) e.fights.add(n.fight);
    union.set(e.key, e);
  }));
  const nodes = [...union.values()];
  const last = nodes.reduce((a, n) => Math.max(a, partnersNodeOrder(n)), -Infinity);
  const end = partnersEnd(m);
  const partyLen = Array.isArray(m.owner.run.party) ? m.owner.run.party.length : 0;
  const won = m.owner.run.won === true;
  let conflict = end === "conflict";
  const fights = [];
  // An end block's room is the last node of its own copy's timeline: that act and floor is the occurrence it
  // describes (the same encounter can be fought more than once in a run).
  const lastKeyOf = p => { const t = partnersTimeline(p.run); return t.length ? partnersNodeKey(t.reduce((a, x) => partnersNodeOrder(x) > partnersNodeOrder(a) ? x : a)) : null; };
  const endKeys = new Set(m.players.filter(p => p.run.end && typeof p.run.end === "object").map(lastKeyOf).filter(Boolean));
  nodes.forEach(n => {
    // A "?" room that turned out to be a fight keeps the map type "unknown" and has no `fight`: its encounter says so.
    const isFight = [...n.types].some(t => PARTNERS_COMBAT_TYPES.has(t)) || n.fights.size > 0 ||
      [...n.encs].some(e => e.startsWith("ENCOUNTER."));
    if (!isFight) return;
    if (n.types.size > 1 || n.encs.size > 1 || n.fights.size > 1) { conflict = true; return; }  // the encounter itself is in dispute
    const enc = [...n.fights][0] || [...n.encs][0] || null;
    let type = [...n.types][0] || "monster";
    if (type === "unknown") type = /_ELITE$/.test(enc || "") ? "elite" : "monster";
    const ids = [...n.encs, ...n.fights];
    const passed = won || partnersNodeOrder(n) < last;
    const terminal = partnersNodeOrder(n) === last;
    let ended = false, other = false, abandoned = false;
    if (end && end !== "conflict" && endKeys.has(n.key)) {
      // The end block names this fight and every seat is explicitly at 0 there. A copy that shows the run
      // going on past it (passed) makes that a conflict below.
      const here = [end.room_id, end.killed_by_encounter, end.killed_by_event].some(x => x && ids.includes(x));
      const roomOk = PARTNERS_COMBAT_TYPES.has(end.room_type) || end.room_type === "event";
      if (here && roomOk && end.abandoned === false) {
        const seatsHp = partyLen ? Array.from({ length: partyLen }, (_, s) => partnersSeatHp(sources, s, n.key)) : ["unknown"];
        if (seatsHp.every(x => x === "zero")) ended = true;
        else if (terminal && seatsHp.includes("alive")) other = true;
      } else if (terminal) {
        if (end.abandoned === true) abandoned = true;
        else if (end.abandoned === false && end.room_id && !here) other = true;  // the run ended in another room
      }
    }
    // Per-copy terminal evidence: a copy whose own run was lost and whose end block names this fight as the
    // room it ended in. Kept per copy so differing end blocks never hide it; against later progress it is a conflict.
    const claimed = m.players.some(p => {
      const e = p.run.end;
      return e && typeof e === "object" && lastKeyOf(p) === n.key && p.run.won !== true && e.abandoned === false &&
        [e.room_id, e.killed_by_encounter, e.killed_by_event].some(x => x && ids.includes(x)) &&
        (PARTNERS_COMBAT_TYPES.has(e.room_type) || e.room_type === "event");
    });
    // An end block that names an encounter its own copy's timeline has, but not at that timeline's last node,
    // does not match its own copy (the game never writes this): that encounter is unknown, never a confirmed win.
    const mismatched = m.players.some(p => {
      const e = p.run.end, t = partnersTimeline(p.run);
      if (!e || typeof e !== "object" || p.run.won === true || e.abandoned !== false || !t.length) return false;
      const lastNode = t.reduce((a, x) => partnersNodeOrder(x) > partnersNodeOrder(a) ? x : a);
      const idsOf = x => [x.enc, x.fight].filter(Boolean);
      return [e.room_id, e.killed_by_encounter, e.killed_by_event].some(x => x && ids.includes(x) && t.some(y => idsOf(y).includes(x)) && !idsOf(lastNode).includes(x));
    });
    let outcome = "unknown";
    if (mismatched) { conflict = true; outcome = "unknown"; }
    else if (passed && (ended || claimed)) { conflict = true; outcome = "unknown"; }
    else if (passed) outcome = "passed";
    else if (ended) outcome = "ended";
    else if (other) outcome = "other";
    else if (abandoned) outcome = "abandoned";
    if (end === "conflict" && terminal && !passed) outcome = "unknown";
    fights.push({ key: n.key, act: n.act, floor: n.floor, type, enc, outcome });
  });
  return { fights, conflict };
}

const partnersCombatCache = new WeakMap();
const partnersCombat = m => { if (!partnersCombatCache.has(m)) partnersCombatCache.set(m, partnersFightOutcomes(m)); return partnersCombatCache.get(m); };

// Final bosses: every act 3 boss encounter the group reached (A10's two stages are separate rows).
// {rows: [{enc, fought, won, unknown}], unknown}. fought = every time the group reached it (a run abandoned
// there is left out), won = confirmed wins, unknown = results not recorded (also in the `unknown` total).
// The win rate is won / (fought - unknown). Most fought first, then by encounter id.
function partnersBosses(matched) {
  const rows = new Map();
  let unknown = 0;
  matched.forEach(m => partnersCombat(m).fights.forEach(f => {
    if (f.type !== "boss" || f.act !== 3 || !f.enc || f.outcome === "abandoned") return;
    const r = rows.get(f.enc) || { enc: f.enc, fought: 0, won: 0, unknown: 0 };
    r.fought++;
    if (f.outcome === "passed") r.won++;
    else if (f.outcome !== "ended") { r.unknown++; unknown++; }
    rows.set(f.enc, r);
  }));
  return { rows: [...rows.values()].sort((a, b) => b.fought - a.fought || (a.enc < b.enc ? -1 : 1)), unknown };
}

// Every run of the group finished as a win (at least one run): then no fight ended a run.
function partnersAllWon(matched) { return matched.length > 0 && matched.every(m => m.owner.run.won === true); }

// Most lethal fights: each fight counted once per game, the final bosses (Final bosses table) left out. {enc, type, fought, ended, unknown, rate} with
// rate = ended / (fought - unknown), null when nothing is known. Most run-ending first, then highest rate, then most not known, then most fought.
function partnersLethal(matched) {
  const rows = new Map();
  matched.forEach(m => partnersCombat(m).fights.forEach(f => {
    if (!f.enc || f.outcome === "abandoned") return;  // a visit in a run abandoned there is left out, as in Final bosses
    if (f.type === "boss" && f.act === 3) return;  // the final bosses have their own table
    const r = rows.get(f.enc) || { enc: f.enc, type: f.type, fought: 0, ended: 0, unknown: 0 };
    r.fought++;
    if (f.outcome === "ended") r.ended++;
    else if (f.outcome === "unknown") r.unknown++;
    rows.set(f.enc, r);
  }));
  return [...rows.values()].map(r => ({ ...r, rate: r.fought - r.unknown > 0 ? r.ended / (r.fought - r.unknown) : null }))
    .sort((a, b) => b.ended - a.ended || (b.rate ?? -1) - (a.rate ?? -1) || b.unknown - a.unknown || b.fought - a.fought || (a.enc < b.enc ? -1 : 1));
}

// ---- Loading -------------------------------------------------------------

const partnersCache = { docs: new Map(), coops: new Map(), months: new Map() };

const partnersRead = response => response.then(r => r.ok ? r.json() : null).catch(() => null);
const partnersJson = (url, opts) => partnersRead(fetch(url, opts));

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

// fetchMonth (site/boot.js): a month file can be rewritten while its run list stays the same.
function partnersMonth(slug, month) {
  return partnersOnce(partnersCache.months, `${slug}/${month}`,
    () => partnersRead(fetchMonth(`/users/${encodeURIComponent(slug)}/${month}.json.gz`)).then(d => d ? (d.runs || []) : null));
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
    ((await partnersMonth(slug, month)) || []).forEach(r => copies.set(r.ts, r));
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
.partners-cols { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 1.5rem; align-items: start; margin-bottom: 2rem; }
.partners-cols > div { display: flex; flex-direction: column; gap: 1.5rem; min-width: 0; }
.partners-asc-short { display: none; }
.osyn-bar.osyn-bar-loss { background: var(--hairline); }
.osyn-bar-loss i { background: var(--loss); }
@media (max-width: 900px) { .partners-cols { grid-template-columns: minmax(0, 1fr); gap: 1rem; } .partners-cols > div { gap: 1rem; } }
.partners-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr)); }
.partners-grid .roster-card { background: var(--panel-2); }
.partners-names { display: flex; flex-direction: column; min-width: 0; }
.partners-names .rs-name { min-width: 0; overflow-wrap: anywhere; }
.partners-chips { display: flex; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 1rem; }
/* The summary figures use the Overview summary card's scale: the name at --fs-md, the figure at --fs-lg, a bar of label and value on wide screens. */
.partners-figs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr)); gap: 1rem; margin: 0 0 1rem; }
.partners-figs .card { background: var(--panel-2); min-width: 0; }
.partners-figs .card .label { font-size: var(--fs-md); color: var(--text-dim); }
.partners-figs .card .value { color: var(--text); white-space: nowrap; font-size: var(--fs-lg); }
.partners-figs .card .value a { color: inherit; text-decoration: none; }
@media (min-width: 1251px) {
  .partners-figs .card { display: flex; align-items: baseline; justify-content: space-between; gap: 0.75rem; padding: 0.55rem 0.9rem; }
  .partners-figs .card .label { margin: 0; }
  .partners-figs .card .value { line-height: 1; }
}
.partners-wrap { overflow-x: auto; }
.partners-table { width: 100%; min-width: 0; }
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
.partners-lineups .partners-lu-wl, .partners-lineups .partners-lu-asc { white-space: nowrap; }
.partners-lineups .partners-lu-asc .asc-filter-dread { --dread: 1.2em; }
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
  .partners-figs { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.6rem; }
  .partners-figs .card { padding: 0.6rem 0.7rem; }
  .partners-figs .card .label { font-size: var(--fs-sm); }
  /* A tile is one short row: the names side by side on the left, runs and record on the right. */
  .partners-grid { gap: 8px; }
  .partners-grid .roster-card { flex-direction: row; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 12px; }
  .partners-grid .partners-names { flex: 1; flex-direction: row; flex-wrap: wrap; column-gap: 10px; }
  .partners-grid .partners-names .rs-name { font-size: var(--fs-md); }
  /* Fixed columns, so the figures and their divider line up from row to row. */
  .partners-grid .rs-tiles { display: grid; grid-template-columns: 3rem 5rem; flex-shrink: 0; gap: 8px; margin: 0; }
  .partners-grid .rs-tile .rs-big { font-size: var(--fs-md); }
  .partners-asc-long { display: none; }
  .partners-asc-short { display: inline; }
  .partners-lineups .osyn-bar { display: none; }
  .partners-lineups .partners-lu-pct { display: table-cell; }
  .partners-lineups.partners-table { width: 100%; min-width: 0; }
  .partners-lineups th, .partners-lineups td { padding: 0.3rem 0.1rem; }
  .partners-lineups thead th { white-space: normal; vertical-align: bottom; }
  .partners-lineups thead .partners-lu-wl, .partners-lineups thead .partners-lu-pct { white-space: nowrap; }
  .partners-lineups thead .partners-lu-name { writing-mode: vertical-rl; transform: rotate(180deg); text-align: left; }
  .partners-lineups .char-icon { width: 1.25rem; height: 1.25rem; }
  .partners-lineups td b { font-size: var(--fs-md); }
  .partners-cards { grid-template-columns: repeat(auto-fill, minmax(min(100%, 5rem), 1fr)); }
  .partners-lblrow { display: table-row; }
  .partners-lblrow th { padding: 0.6rem 0.3rem 0.1rem; border-bottom: 0; font-weight: 600; text-align: left; }
  .partners-lblrow th small { display: inline; margin-left: 0.4rem; font-weight: 400; color: var(--text-dim); font-size: var(--fs-xs); }
  .partners-lblrow + tr > th, .partners-corner { display: none; }
  .partners-table th, .partners-table td { padding: 0.3rem; min-width: 0; }
  .partners-table thead th { font-size: var(--fs-xs); }
  .partners-table td b { font-size: var(--fs-lg); }
  .partners-records td small { overflow-wrap: anywhere; }
  .partners-records.partners-4 th, .partners-records.partners-4 td { padding: 0.3rem 0.2rem; }
  .partners-records.partners-4 td b { font-size: var(--fs-md); }
  .partners-table .partners-group th { position: static; }
  .partners-table .char-icon { width: 1.6rem; height: 1.6rem; }
  .partners-table { width: max-content; min-width: 100%; }
  .partners-table.partners-fit, .partners-table.partners-records { width: 100%; min-width: 0; }
  .partners-fit th, .partners-fit td { overflow-wrap: anywhere; }
  .partners-fit thead th { white-space: normal; }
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
    `<span class="rs-tiles"><span class="rs-tile"><span class="rs-big"><b>${fmtInt(e.runs)}</b></span><span class="rs-label">${PARTNERS_TEXT.runsShort(e.runs)}</span></span>` +
    `<span class="rs-tile"><span class="rs-big">${partnersWL(e.wins, e.losses)}</span><span class="rs-label">${PARTNERS_TEXT.record_}</span></span></span></a>`;
  const section = (title, rows) => rows.length ? `<section class="chart-box grid-1"><h2>${title}</h2><div class="roster-grid partners-grid">${rows.map(tile).join("")}</div></section>` : "";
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

const partnersBarsHtml = (key, n) => `<span class="partners-side">${keepBarsHtml(key === "op" ? "op" : "ahead", 4, key === "op" ? "OP" : "Hype", "")}<b>${fmtInt(n)}</b></span>`;

function partnersReading(run) {
  try {
    if (run.mode === "dread" || !DATA.fightDemand?.cuts) return null;
    return runReadingOf(run);
  } catch { return null; }
}

const partnersPct = (a, b) => b ? `${Math.round(a / b * 100)}%` : PARTNERS_NONE;

function partnersCardsHtml(list, of) {
  return `<div class="partners-cards">${list.map(c => `<figure>${opBoardCardHtml({ id: c.id, upgrade: 0 }) || `<span class="opb-card" ${cardPopAttrs(c.id, 0)} tabindex="0">${escapeHtml(cardInfo(c.id)?.title || fmtCardLabel(c.id))}</span>`}` +
    `<figcaption>${of ? PARTNERS_TEXT.inRuns(c.n, of) : c.n}${c.offered ? `<small>${PARTNERS_TEXT.pick} ${partnersPct(c.picked, c.offered)}</small>` : ""}<small>${PARTNERS_TEXT.win} ${partnersPct(c.wins, c.n)}</small></figcaption></figure>`).join("")}</div>`;
}

// One player's synergy table, in the Overview's "Win % by synergy" markup.
function partnersSynergyHtml(rows) {
  return `<table class="pivot overview-synergy-table"><thead><tr><th scope="col">${PARTNERS_TEXT.synergy}</th><th scope="col">${PARTNERS_TEXT.record_}</th><th scope="col">${PARTNERS_TEXT.winPct}</th></tr></thead><tbody>${rows.map(({ name, wins, losses }) => {
    const pct = Math.round(wins / (wins + losses) * 100);
    return `<tr><th scope="row">${escapeHtml(name)}</th><td class="osyn-record"><b class="osyn-w">${fmtInt(wins)}</b>–<b class="osyn-l">${fmtInt(losses)}</b></td>` +
      `<td class="osyn-pct"><span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%</td></tr>`;
  }).join("")}</tbody></table>`;
}

// One table row: label cell (with an optional muted note) and one cell per player.
// cells[i] = null (not recorded) or {n, html}. Nobody is marked as ahead of anyone else. A row where
// only some players have data shows the site's muted dash for the others; a row with no data at all
// shows one "Not recorded".
function partnersRowHtml(label, note, cells) {
  const have = cells.filter(c => c);
  const tds = !have.length ? `<td colspan="${cells.length}">${partnersNone}</td>` : cells.map(c => `<td>${c ? c.html : PARTNERS_NONE}</td>`).join("");
  const lbl = `${label}${note ? `<small>${note}</small>` : ""}`;
  return `<tr class="partners-lblrow" aria-hidden="true"><th colspan="${cells.length}">${lbl}</th></tr>` +
    `<tr><th scope="row">${lbl}</th>${tds}</tr>`;
}

// A record cell: the number linking to that player's run, and a muted card name.
function partnersRecordCell(c) {
  if (!c) return null;  // null is "no data"; a recorded 0 is shown as 0
  const big = c.ts != null ? `<a href="${partnersHref(c.slug)}#detail/${c.ts}"><b>${fmtInt(c.n)}</b></a>` : `<b>${fmtInt(c.n)}</b>`;
  const card = c.id ? `<small>${escapeHtml(fmtCardLabel(c.id))}</small>` : "";
  return { n: c.n, html: big + card };
}

function partnersLineupsHtml(lineups, names) {
  const showExtras = lineups.some(l => l.extras.length);
  const showAsc = lineups.some(l => l.asc);
  const shown = partnersAllLineups ? lineups : lineups.slice(0, PARTNERS_TOP_LINEUPS);
  const icon = ch => ch ? charIconHtml(ch) : `<span class="chart-caption">${PARTNERS_TEXT.unknownChar}</span>`;
  // A known character is its icon (the team's size); the word is only for an unknown character. A player on the site gets a name pill.
  const extra = (ch, who) => `<span class="partners-side">${icon(ch)}` +
    (who ? `<a class="pill pill-sm" href="${partnersHref(who.slug)}">${escapeHtml(who.name)}</a>` : "") + `</span>`;
  const rows = shown.map(l => {
    const pct = Math.round(l.wins / (l.wins + l.losses) * 100);
    return `<tr>${l.chars.map(ch => `<td>${icon(ch)}</td>`).join("")}` +
      (showExtras ? `<td><span class="partners-chars">${l.extras.map((ch, i) => extra(ch, l.extraWho?.[i])).join("")}</span></td>` : "") +
      (showAsc ? `<td class="partners-lu-asc">${partnersAscHtml(l.asc) || PARTNERS_NONE}</td>` : "") +
      `<td class="partners-lu-wl">${partnersWL(l.wins, l.losses)}</td>` +
      `<td class="osyn-pct partners-lu-pct"><span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%</td></tr>`;
  }).join("");
  const more = lineups.length > PARTNERS_TOP_LINEUPS
    ? `<div class="partners-lineups-more"><button type="button" class="pill" data-partners-lineups>${partnersAllLineups ? PARTNERS_TEXT.showFewer : PARTNERS_TEXT.showAll(lineups.length)}</button></div>` : "";
  return `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table partners-lineups"><thead><tr>${names.map(n => `<th scope="col" class="partners-lu-name">${escapeHtml(n)}</th>`).join("")}` +
    `${showExtras ? `<th scope="col">${PARTNERS_TEXT.others}</th>` : ""}${showAsc ? `<th scope="col" aria-label="${PARTNERS_TEXT.ascension}"><span class="partners-asc-long">${PARTNERS_TEXT.ascension}</span><span class="partners-asc-short" aria-hidden="true">${PARTNERS_TEXT.ascShort}</span></th>` : ""}<th scope="col" class="partners-lu-wl">${PARTNERS_TEXT.record_}</th><th scope="col" class="partners-lu-pct">${PARTNERS_TEXT.winPct}</th></tr></thead><tbody>${rows}</tbody></table></div>${more}`;
}

async function renderPartnersTeam(box, slugs, token) {
  const head = partnersHead(`<a href="#partners">${PARTNERS_TEXT.heading}</a>`);
  box.innerHTML = `${head}<p class="run-records-none">${PARTNERS_TEXT.loading}</p>`;
  const teamKey = slugs.join("+");
  if (partnersShownTeam !== teamKey) { partnersShownTeam = teamKey; partnersAllLineups = false; partnersAllFights = false; }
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
    const matched = partnersExact(all);
    const sum = partnersSummary(matched);
    const fast = partnersFastest(matched);
    const elites = partnersElites(matched);
    const disagree = matched.filter(m => m.disagree || partnersCombat(m).conflict).length;
    const asc = partnersAscHtml(partnersAscRange(matched.map(m => m.owner.run)));
    const unmatched = partnersUnmatched(team.links, slugs, matched);
    const chips = order.map(s => `<a class="pill pill-sm" href="${partnersHref(s)}">${escapeHtml(nameOf.get(s))}</a>`).join("");
    const figure = (big, label) => `<div class="card"><div class="label">${label}</div><div class="value">${big}</div></div>`;
    const figures = [figure(sum.runs, PARTNERS_TEXT.runsLabel(sum.runs)), figure(partnersWL(sum.wins, sum.losses), PARTNERS_TEXT.record_),
      figure(`${sum.runs ? Math.round(sum.wins / sum.runs * 100) : 0}%`, PARTNERS_TEXT.wonLabel)];
    if (fast) figures.push(figure(`<a href="${partnersHref(fast.slug)}#detail/${fast.ts}">${fmtHrsMin(fast.n)}</a>`, PARTNERS_TEXT.fastestWin));
    if (elites !== null) figures.push(figure(elites, PARTNERS_TEXT.elitesLabel));
    if (asc) figures.push(figure(asc, PARTNERS_TEXT.ascension));
    const muted = [unmatched ? `${PARTNERS_TEXT.notMatched}: ${unmatched}` : "", disagree ? `${PARTNERS_TEXT.disagree}: ${disagree}` : ""].filter(Boolean);
    const empty = matched.length ? "" : `<p class="chart-caption">${PARTNERS_TEXT.noRuns}</p>`;
    const header = `<section class="chart-box grid-1"><div class="partners-chips">${chips}</div><div class="partners-figs">${figures.join("")}</div>` +
      `${muted.length ? `<p class="chart-caption">${muted.join(" · ")}</p>` : ""}${empty}</section>`;

    // Player records
    const reads = i => matched.map(m => partnersReading(m.players[i].run));
    const rateCells = key => order.map((_, i) => {
      const n = partnersRateCount(reads(i), key);
      if (n === null) return null;
      return { n, html: partnersBarsHtml(key, n) };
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
      const html = partnersRowHtml(label, "", row.cells.map(c => partnersRecordCell(c)));
      if (row.totals) totals += html; else body += html;
    });
    totals += partnersRollsRow(partnersRolls(matched, size));
    const caption = `<p class="chart-caption">${PARTNERS_TEXT.ratedCaption}${modShown ? ` ${PARTNERS_TEXT.modCaption}` : ""}</p>`;
    const records = partnersPanel(PARTNERS_TEXT.playerRecords, `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table partners-records partners-${size}"><thead><tr><td class="partners-corner"></td>${th}</tr></thead><tbody>${body}` +
      `<tr class="partners-group"><th scope="rowgroup" colspan="${size + 1}">${PARTNERS_TEXT.totals}</th></tr>${totals}</tbody></table></div>${caption}`, true);

    // Lineups
    const lineups = partnersLineups(matched);
    const lineupHtml = partnersPanel(PARTNERS_TEXT.lineups, lineups.length ? partnersLineupsHtml(lineups, names) : `<p class="chart-caption">${PARTNERS_TEXT.noLineups}</p>`, true);

    // Final bosses and the most lethal fights, group-level (an encounter, never a player)
    const bosses = partnersBosses(matched);
    const bossBody = bosses.rows.map(r => {
      const known = r.fought - r.unknown;
      const pct = known > 0 ? Math.round(r.won / known * 100) : null;
      return `<tr><th scope="row">${escapeHtml(encLabel({ enc: r.enc, type: "boss" }))}</th><td>${fmtInt(r.fought)}</td><td>${fmtInt(r.won)}</td>` +
        `<td class="osyn-pct">${pct === null ? PARTNERS_NONE : `<span class="osyn-bar" role="img" aria-label="${pct}% won"><i style="width:${pct}%"></i></span>${pct}%`}</td></tr>`;
    }).join("");
    // A panel is never left out for lack of data: it shows a one-line reason (tools/check_partners_sections.py).
    const bossHtml = partnersPanel(PARTNERS_TEXT.finalBosses, !(bosses.rows.length || bosses.unknown) ? `<p class="chart-caption">${PARTNERS_TEXT.notRecorded}</p>` :
      (bosses.rows.length ? `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table partners-fit"><thead><tr><th scope="col">${PARTNERS_TEXT.boss}</th><th scope="col">${PARTNERS_TEXT.fought}</th>` +
        `<th scope="col">${PARTNERS_TEXT.wonCol}</th><th scope="col">${PARTNERS_TEXT.winRate}</th></tr></thead><tbody>${bossBody}</tbody></table></div>` : "") +
      (bosses.unknown ? `<p class="chart-caption">${PARTNERS_TEXT.notCounted(bosses.unknown)}</p>` : ""), true);
    const lethal = partnersLethal(matched);
    const lethalShown = partnersAllFights ? lethal : lethal.slice(0, PARTNERS_TOP_FIGHTS);
    const lethalBody = lethalShown.map(r => {
      const pct = r.rate === null ? null : Math.round(r.rate * 100);
      return `<tr><th scope="row">${escapeHtml(encLabel({ enc: r.enc, type: r.type }))}</th><td>${fmtInt(r.fought)}</td><td>${fmtInt(r.ended)}</td><td>${fmtInt(r.unknown)}</td>` +
        `<td class="osyn-pct">${pct === null ? PARTNERS_NONE : `<span class="osyn-bar osyn-bar-loss" role="img" aria-label="${pct}% ended the run"><i style="width:${pct}%"></i></span>${pct}%`}</td></tr>`;
    }).join("");
    const lethalMore = lethal.length > PARTNERS_TOP_FIGHTS
      ? `<div class="partners-lineups-more"><button type="button" class="pill" data-partners-fights>${partnersAllFights ? PARTNERS_TEXT.showFewer : PARTNERS_TEXT.showAllFights(lethal.length)}</button></div>` : "";
    const lethalHtml = partnersPanel(PARTNERS_TEXT.lethal, partnersAllWon(matched) && !lethal.some(r => r.ended) ? `<p class="chart-caption">${PARTNERS_TEXT.noFightEnded}</p>` : !lethal.length ? `<p class="chart-caption">${PARTNERS_TEXT.notRecorded}</p>` : `<p class="chart-caption">${PARTNERS_TEXT.lethalLine}</p>` +
      `<div class="partners-wrap pivot-wrap"><table class="pivot partners-table partners-fit"><thead><tr><th scope="col">${PARTNERS_TEXT.fight}</th><th scope="col">${PARTNERS_TEXT.fought}</th>` +
      `<th scope="col">${PARTNERS_TEXT.endedRun}</th><th scope="col">${PARTNERS_TEXT.notKnown}</th><th scope="col">${PARTNERS_TEXT.rate}</th></tr></thead><tbody>${lethalBody}</tbody></table></div>${lethalMore}`, true);
    const rightCol = lineupHtml + bossHtml + lethalHtml;

    // Cards and synergies, one block per player
    const coopIds = new Set(DATA.cardCoop || []);
    const perPlayer = (f, empty) => `<div class="partners-players">${order.map((s, i) => {
      const inner = f(i);
      return `<div><h4><a href="${partnersHref(s)}">${escapeHtml(names[i])}</a></h4>${inner || `<p class="chart-caption">${empty}</p>`}</div>`;
    }).join("")}</div>`;
    const favMin = partnersFavMinRuns(matched.length);
    const favs = order.map((_, i) => partnersFavoriteCards(matched, i, coopIds, 5, favMin));
    const fav = i => favs[i].length ? partnersCardsHtml(favs[i], matched.length) : "";
    const syn = i => { const l = partnersSynergies(matched, i, runSynergies); return l.length ? partnersSynergyHtml(l) : ""; };

    // The favourites panel always shows; with no qualifying card it says so.
    box.innerHTML = head + header + `<div class="partners-cols"><div>${records}</div><div>${rightCol}</div></div>` +
      partnersPanel(PARTNERS_TEXT.favorites, favs.some(l => l.length) ? perPlayer(fav, PARTNERS_TEXT.notEnoughRuns) : `<p class="chart-caption">${PARTNERS_TEXT.noFavorites}</p>`) +
      partnersPanel(PARTNERS_TEXT.synergies, perPlayer(syn, PARTNERS_TEXT.noSynergies));
    box.querySelector("[data-partners-lineups]")?.addEventListener("click", () => { partnersAllLineups = !partnersAllLineups; paint(); });
    box.querySelector("[data-partners-fights]")?.addEventListener("click", () => { partnersAllFights = !partnersAllFights; paint(); });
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
