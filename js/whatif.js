// =========================================================================
// What if -- the other decks this run's offers could have built
// =========================================================================
// A reward is exclusive (take one of the three, or skip) and a shop is
// budgeted (gold spent here is gold not available later). For each of the
// character's archetypes this walks the run's recorded choices in floor order
// and keeps whichever option advances that archetype most, so the result is a
// floor-by-floor plan rather than a card pool. Nothing here says the run was
// misplayed: every card in a plan was on the table at that floor.

// A "?" node that sold cards or relics is a shop; treating it as a reward
// would let its shelf bypass the gold it cost.
function whatIfChoicePoints(run) {
  const points = [];
  const shopRows = shopCardRows(run.cardsOffered);
  let gold = null;
  for (const node of run.timeline || []) {
    const bought = node.cardsBought || [];
    const passed = node.cardsSkipped || [];
    const isShop = bought.length > 0 || (node.relicsForSale || []).length > 0;
    if (isShop && bought.length + passed.length > 0) {
      // A card declined on a reward screen opened here was not for sale.
      const at = shopRows.get(node.floor);
      const shelf = passed.filter(id => !declinedRewardOnly(at?.get(id)));
      points.push({ floor: node.floor, kind: "shop", options: [...new Set([...bought, ...shelf])],
                    bought, copies: whatIfFreeCopies(run, node, at), goldBefore: gold, goldAfter: node.gold ?? gold });
    } else if (!isShop) {
      const picked = node.cardsRewarded || [];
      const options = [...new Set([...picked, ...passed])];
      // More than three options means the floor flattened separate offers, so
      // which of them excluded the others isn't recorded (see buildNodeTooltip).
      if (options.length) points.push({ floor: node.floor, kind: "reward", options, picked, exclusive: options.length === 3 });
    }
    if (node.gold != null) gold = node.gold;
  }
  return points;
}

// The free copies that came with a shop's purchases (Bing Bong, Hoarder), as {id: count}: that card in the
// floor's cardsRewarded, less its reward screen picks, up to the copies each purchase brings. A copy of
// a card that was not bought (Dolly's Mirror) is not one of them.
function whatIfFreeCopies(run, node, rows) {
  const held = relicsHeldBefore(run.timeline || [], run.finalRelics || [], node.floor + 1);
  (node.relicsBought || []).forEach(id => held.add(id));
  const each = (held.has("RELIC.BING_BONG") ? 1 : 0) + ((run.modifiers || []).includes("MODIFIER.HOARDER") ? 2 : 0);
  const copies = {};
  if (!each) return copies;
  const bought = node.cardsBought || [];
  for (const id of new Set(bought)) {
    const picks = (rows?.get(id) || []).filter(l => l.reward && l.picked).length;
    const free = (node.cardsRewarded || []).filter(x => x === id).length - picks;
    const count = Math.min(free, each * bought.filter(x => x === id).length);
    if (count > 0) copies[id] = count;
  }
  return copies;
}

// The deck without the copies a set of purchases put there. Copies are
// interchangeable by id, so the last matching entries go.
function whatIfDrop(deck, ids) {
  const out = deck.slice();
  const counts = {};
  ids.forEach(id => { counts[id] = (counts[id] || 0) + 1; });
  for (let i = out.length - 1; i >= 0; i--) {
    if (counts[out[i].id]) { counts[out[i].id]--; out.splice(i, 1); }
  }
  return out;
}

// What a card costs in a shop, less the best discount the run held by that
// floor: the same table and rounding the by-floor shelf uses (deckShelfRowHtml).
function whatIfPrice(id, relicIds) {
  const list = shopPriceOf(id);
  if (list == null) return null;
  const discount = shopDiscountOf(relicIds);
  const pct = discount?.pct || 0;
  return { list, price: Math.round(list * (100 - pct) / 100), pct, title: discount?.title || "" };
}

function whatIfRelicsAt(run, floor) {
  return [...relicsHeldBefore(run.timeline || [], run.finalRelics || [], floor)];
}

function whatIfLinks(deck, relicIds) {
  return deckLinks(deck, relicIds.map(id => ({ id })));
}

// How much of one archetype a deck holds, in the order branches are ranked:
// connections, their reach, copies, then whether the archetype's payoff is in.
function whatIfScore(deck, relicIds, char, name) {
  const keys = new Set(SYNERGY_FAMILIES[char]?.[name] || []);
  const links = whatIfLinks(deck, relicIds).filter(l => keys.has(l.key));
  const sig = DATA.archetypes[char][name];
  return {
    links: links.length,
    depth: links.reduce((n, l) => n + l.feeders.length + l.users.length, 0),
    count: deck.filter(c => sig.cards.includes(c.id)).length,
    payoff: !sig.needs.length || deck.some(c => sig.needs.includes(c.id)),
  };
}

function whatIfBetter(a, b) { return a.links - b.links || a.depth - b.depth || a.count - b.count || a.payoff - b.payoff; }

// A pick the build can't use: not one of its cards, not its payoff, and in no
// connection the deck already has. Dropping it leaves the build untouched.
function whatIfDead(deck, sig, id, relicIds) {
  if (sig.cards.includes(id) || sig.needs.includes(id) || cardInfo(id)?.rarity === "Basic") return false;
  return !whatIfLinks(deck, relicIds).some(l =>
    l.feeders.some(x => x.id === id) || l.users.some(x => x.id === id));
}

// One archetype's floor-by-floor plan. Divergences from the run as played come
// back in floor order; the deck is the final deck they produce.
function whatIfPlan(run, char, name) {
  const points = whatIfChoicePoints(run);
  const sig = DATA.archetypes[char][name];
  const shopBought = points.filter(p => p.kind === "shop").flatMap(p =>
    [...p.bought, ...Object.entries(p.copies).flatMap(([id, n]) => Array(n).fill(id))]);
  let deck = whatIfDrop(run.finalDeck || [], shopBought);
  let delta = 0;                                  // plan spend less real spend, so far
  const log = [];

  for (const point of points) {
    const relics = whatIfRelicsAt(run, point.floor);
    if (point.kind === "reward") {
      if (!point.exclusive || point.picked.length > 1) continue;
      const kept = whatIfDrop(deck, point.picked);
      const held = whatIfScore(deck, relics, char, name);
      let best = null, bestScore = held;
      for (const id of point.options) {
        if (point.picked.includes(id)) continue;
        const score = whatIfScore([...kept, { id, upgrade: 0 }], relics, char, name);
        // Only a strictly better card replaces the pick; a tie keeps what the run took.
        if (whatIfBetter(score, bestScore) > 0) { best = id; bestScore = score; }
      }
      if (best) {
        deck = [...kept, { id: best, upgrade: 0 }];
        log.push({ floor: point.floor, kind: "reward", point, out: point.picked, in: [best] });
      } else if (point.picked.length && whatIfDead(deck, sig, point.picked[0], relics)) {
        deck = kept;
        log.push({ floor: point.floor, kind: "reward", point, out: point.picked, in: [] });
      }
      continue;
    }

    const actual = point.bought.reduce((n, id) => n + (whatIfPrice(id, relics)?.price || 0), 0);
    // Gold on arrival at this shop, less what the run spent on relics, potions
    // and removals there, less whatever the plan has overspent by so far. That
    // last term is what makes a cheaper early shop pay for a later shelf.
    let budget = (point.goldAfter ?? 0) + actual - delta;
    const startBudget = budget;
    const buys = [];
    // A card the run also bought here comes with its free copies.
    const gained = id => {
      const free = Math.floor((point.copies[id] || 0) / (point.bought.filter(x => x === id).length || 1));
      return Array.from({ length: 1 + free }, () => ({ id, upgrade: 0 }));
    };
    for (;;) {
      const base = whatIfScore(deck, relics, char, name);
      let best = null, bestScore = base, bestPrice = 0;
      for (const id of point.options) {
        if (buys.includes(id)) continue;
        const price = whatIfPrice(id, relics)?.price;
        if (price == null || price > budget) continue;
        const score = whatIfScore([...deck, ...gained(id)], relics, char, name);
        if (whatIfBetter(score, bestScore) > 0) { best = id; bestScore = score; bestPrice = price; }
      }
      if (!best) break;
      buys.push(best);
      deck = [...deck, ...gained(best)];
      budget -= bestPrice;
    }
    const planned = buys.reduce((n, id) => n + (whatIfPrice(id, relics)?.price || 0), 0);
    delta += planned - actual;
    if ([...buys].sort().join() !== [...point.bought].sort().join()) {
      log.push({ floor: point.floor, kind: "shop", point, out: point.bought, in: buys, relics, gold: point.goldBefore, budget: startBudget });
    }
  }
  return { log, deck, score: whatIfScore(deck, whatIfRelicsAt(run, Infinity), char, name) };
}

// Keyed by the run object, not its ts: a co-op run's copies share a ts but not a deck.
// Made on first use: run-detail.js renders a #detail link before this file's top level runs.
function whatIfCache() { return (whatIfCache.map ||= new WeakMap()); }

// Every archetype this run's offers could have reached, deepest first.
function whatIfBranches(run) {
  const char = run.char;
  const sigs = DATA.archetypes?.[char];
  if (!sigs || !run.timeline || !run.finalDeck || !DATA.synergy || !DATA.shopPrices) return [];
  if (whatIfCache().has(run)) return whatIfCache().get(run);
  const relics = whatIfRelicsAt(run, Infinity);
  const branches = [];
  for (const name of Object.keys(sigs)) {
    const plan = whatIfPlan(run, char, name);
    if (!plan.log.length || !plan.score.links || plan.score.count < 3 || !plan.score.payoff) continue;
    branches.push({ name, ...plan, played: whatIfScore(run.finalDeck, relics, char, name) });
  }
  branches.sort((a, b) => whatIfBetter(b.score, a.score));
  whatIfCache().set(run, branches);
  return branches;
}

// ---- Rendering ----

// run copy -> its open paths (made on first use, like whatIfCache)
function whatIfSelected() { return (whatIfSelected.map ||= new WeakMap()); }
function whatIfCardName(id) { return cardInfo(id)?.title || fmtCardLabel(id); }

function whatIfFaceHtml(id, opts = {}) {
  const name = whatIfCardName(id);
  const face = renderCardFace(id, opts.upgrade || 0, "m");
  const price = opts.price == null ? "" :
    `<div class="deck-shop-price${opts.over ? " deck-shop-price-over" : ""}"${opts.why ? ` title="${escapeHtml(opts.why)}"` : ""}>${opts.price}</div>`;
  return `<div class="whatif-face${opts.chosen ? " whatif-face-chosen" : ""}${opts.planned ? " whatif-face-plan" : ""}${opts.dim ? " whatif-face-dim" : ""}" ${cardPopAttrs(id, opts.upgrade || 0)}>`
    + `<div class="nt-cardface">${face}</div>${price}`
    + `<div class="whatif-face-name">${escapeHtml(name)}${opts.count > 1 ? ` <span class="tile-count">×${opts.count}</span>` : ""}</div></div>`;
}

// One line per floor: only the cards that differ, each a hover card pop.
function whatIfLineHtml(entry) {
  const isShop = entry.kind === "shop";
  const name = id => {
    const priced = isShop ? whatIfPrice(id, entry.relics) : null;
    return `<span class="whatif-name" tabindex="0" ${cardPopAttrs(id, 0)}>${escapeHtml(whatIfCardName(id))}</span>`
      + (priced ? ` <span class="whatif-gold">${priced.price}g</span>` : "");
  };
  const side = (ids, none) => ids.length ? ids.map(name).join(", ") : `<span class="whatif-none">${none}</span>`;
  return `<li class="whatif-line"><span class="whatif-floor">F${entry.floor + 1}</span>`
    + `<span class="whatif-kind">${isShop ? "Shop" : "Reward"}</span>`
    + `<span class="whatif-was">${side(entry.out, isShop ? "nothing" : "skipped")}</span>`
    + `<span class="whatif-arrow" aria-hidden="true">→</span>`
    + `<span class="whatif-now">${side(entry.in, isShop ? "nothing" : "skip")}</span></li>`;
}

// Your deck beside the path's: only the cards one has and the other doesn't,
// copies grouped. Yours is dimmed, the path's reads at full strength.
function whatIfDeckDiffHtml(planDeck, playedDeck, pathName) {
  const key = c => `${c.id}|${c.upgrade || 0}`;
  const counts = deck => deck.reduce((m, c) => m.set(key(c), (m.get(key(c)) || 0) + 1), new Map());
  const have = counts(planDeck), want = counts(playedDeck);
  const yours = [], path = [];
  for (const k of new Set([...want.keys(), ...have.keys()])) {
    const delta = (have.get(k) || 0) - (want.get(k) || 0);
    const [id, upgrade] = k.split("|");
    if (delta) (delta > 0 ? path : yours).push({ id, upgrade: Number(upgrade), count: Math.abs(delta) });
  }
  const byName = (a, b) => b.count - a.count || whatIfCardName(a.id).localeCompare(whatIfCardName(b.id));
  const lane = (label, cards, dim) => {
    if (!cards.length) return "";
    const total = cards.reduce((n, c) => n + c.count, 0);
    return `<div class="whatif-lane"><div class="synergy-lane-label">${label} · ${total}</div>`
      + `<div class="whatif-lane-cards">${cards.sort(byName).map(c => whatIfFaceHtml(c.id, { upgrade: c.upgrade, count: c.count, dim })).join("")}</div></div>`;
  };
  return yours.length || path.length
    ? `<div class="whatif-diff">${lane("What you took", yours, true)}${lane(`What you could have taken for ${escapeHtml(pathName)}`, path, false)}</div>`
    : "";
}

function whatIfCards(n) { return `${fmtInt(n)} card${n === 1 ? "" : "s"}`; }
function whatIfConns(n) { return `${n} connection${n === 1 ? "" : "s"}`; }

// A path's body: the deck it ends with first, then how it got there. Built on
// first open, since each one carries a full synergy explorer.
function whatIfPathBodyHtml(run, branch) {
  const rewardEdits = branch.log.filter(e => e.kind === "reward" && e.in.length).length;
  const skips = branch.log.filter(e => !e.in.length).length;
  const shopEdits = branch.log.filter(e => e.kind === "shop").length;
  const parts = [
    rewardEdits ? `${rewardEdits} reward${rewardEdits === 1 ? "" : "s"} taken differently` : "",
    skips ? `${skips} skipped` : "",
    shopEdits ? `${shopEdits} shop${shopEdits === 1 ? "" : "s"} bought differently` : "",
  ].filter(Boolean);
  const playedLine = `Your deck as played: ${whatIfConns(branch.played.links)}, ${whatIfCards(branch.played.count)}.`;
  return `<p class="whatif-summary">${escapeHtml(playedLine + " " + parts.join(" · "))}</p>
    ${whatIfDeckDiffHtml(branch.deck, run.finalDeck || [], branch.name)}
    <h3 class="strength-label">Deck from this path</h3>
    ${renderDeckLinksHtml(branch.deck, (run.finalRelics || []).map(r => ({ id: r.id })), run.char, branch.name)}
    <details class="whatif-how"><summary>How <span class="deck-group-count">${branch.log.length} floor${branch.log.length === 1 ? "" : "s"}</span></summary>
      <ol class="whatif-lines"><li class="whatif-line whatif-line-head"><span class="whatif-head-floor">Floor</span><span>What you took</span><span></span><span>What you could have taken</span></li>${branch.log.map(whatIfLineHtml).join("")}</ol></details>
    <details class="whatif-fulldeck"><summary>Full deck <span class="deck-group-count">${fmtInt(branch.deck.length)}</span></summary>${renderCardGroupsHtml(dedupeCardCounts(branch.deck))}</details>`;
}

// run copy -> names of the paths left open, so a re-render (party toggle) keeps them.
function whatIfOpen(run) {
  const map = whatIfSelected();
  if (!map.has(run)) map.set(run, new Set());
  return map.get(run);
}

function whatIfFillPath(run, el) {
  const body = el.querySelector(":scope > .whatif-path-body");
  if (!el.open || body.childElementCount) return;
  const branch = whatIfBranches(run).find(b => b.name === el.dataset.whatif);
  if (!branch) return;
  body.innerHTML = whatIfPathBodyHtml(run, branch);
  loadDeferredImages(body);
}

function renderDetailWhatIf(run) {
  const box = document.getElementById("detail-whatif");
  if (!box) return;
  const branches = whatIfBranches(run);
  if (!branches.length) { box.innerHTML = ""; return; }
  const open = whatIfOpen(run);
  const path = b => `<details class="whatif-path" data-whatif="${escapeHtml(b.name)}"${open.has(b.name) ? " open" : ""}>`
    + `<summary><span class="whatif-path-name">${escapeHtml(b.name)}</span>`
    + ` <span class="whatif-head-score">${whatIfConns(b.score.links)}, ${whatIfCards(b.score.count)} · ${b.log.length} floor${b.log.length === 1 ? "" : "s"} changed</span></summary>`
    + `<div class="whatif-path-body"></div></details>`;

  box.innerHTML = `<section class="chart-box whatif-box" aria-label="What if">
    <h2>What if <span class="deck-group-count">${branches.length} path${branches.length === 1 ? "" : "s"}</span></h2>
    <p class="chart-caption">The other decks this run's offers supported. Every card below was on the table on that floor, so these are shapes the run could have taken, not openings missed. Sorted by how connected the deck gets.</p>
    <div class="whatif-paths">${branches.map(path).join("")}</div>
  </section>`;
  box.querySelectorAll(".whatif-path[open]").forEach(el => whatIfFillPath(run, el));
}

// toggle doesn't bubble, so listen in the capture phase.
document.getElementById("detail-whatif")?.addEventListener("toggle", event => {
  const el = event.target;
  // The copy on screen, which is a teammate's when the party toggle is on.
  const run = detailShownRun;
  if (!run || !el.matches?.(".whatif-path")) return;
  const open = whatIfOpen(run);
  if (el.open) open.add(el.dataset.whatif); else open.delete(el.dataset.whatif);
  whatIfFillPath(run, el);
}, true);
