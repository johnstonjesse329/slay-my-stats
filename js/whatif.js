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
  let gold = null;
  for (const node of run.timeline || []) {
    const bought = node.cardsBought || [];
    const passed = node.cardsSkipped || [];
    const isShop = bought.length > 0 || (node.relicsForSale || []).length > 0;
    if (isShop && bought.length + passed.length > 0) {
      points.push({ floor: node.floor, kind: "shop", options: [...new Set([...bought, ...passed])],
                    bought, goldBefore: gold, goldAfter: node.gold ?? gold });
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
  const shopBought = points.filter(p => p.kind === "shop").flatMap(p => p.bought);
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
    for (;;) {
      const base = whatIfScore(deck, relics, char, name);
      let best = null, bestScore = base, bestPrice = 0;
      for (const id of point.options) {
        if (buys.includes(id)) continue;
        const price = whatIfPrice(id, relics)?.price;
        if (price == null || price > budget) continue;
        const score = whatIfScore([...deck, { id, upgrade: 0 }], relics, char, name);
        if (whatIfBetter(score, bestScore) > 0) { best = id; bestScore = score; bestPrice = price; }
      }
      if (!best) break;
      buys.push(best);
      deck = [...deck, { id: best, upgrade: 0 }];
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

// run copy -> chosen branch, so a re-render keeps it (made on first use, like whatIfCache)
function whatIfSelected() { return (whatIfSelected.map ||= new WeakMap()); }
function whatIfCardName(id) { return cardInfo(id)?.title || fmtCardLabel(id); }

function whatIfFaceHtml(id, opts = {}) {
  const name = whatIfCardName(id);
  const face = renderCardFace(id, opts.upgrade || 0, "var(--whatif-card-w)");
  const price = opts.price == null ? "" :
    `<div class="deck-shop-price${opts.over ? " deck-shop-price-over" : ""}"${opts.why ? ` title="${escapeHtml(opts.why)}"` : ""}>${opts.price}</div>`;
  return `<div class="whatif-face${opts.chosen ? " whatif-face-chosen" : ""}${opts.planned ? " whatif-face-plan" : ""}${opts.dim ? " whatif-face-dim" : ""}" ${cardPopAttrs(id, opts.upgrade || 0)}>`
    + `<div class="nt-cardface">${face}</div>${price}`
    + `<div class="whatif-face-name">${escapeHtml(name)}</div></div>`;
}

function whatIfOfferRowHtml(entry) {
  const isShop = entry.kind === "shop";
  const actual = new Set(isShop ? entry.out : entry.point.picked);
  const planned = new Set(entry.in);
  const faces = entry.point.options.map(id => {
    const priced = isShop ? whatIfPrice(id, entry.relics) : null;
    const over = priced && entry.budget != null && priced.price > entry.budget;
    return whatIfFaceHtml(id, {
      price: priced?.price,
      over,
      why: over ? `More than the ${entry.budget} gold this path had here`
        : priced?.pct ? `${priced.list} before ${priced.title}'s ${priced.pct}% off` : "",
      chosen: planned.has(id) || actual.has(id),
      planned: planned.has(id),
      dim: !planned.has(id) && !actual.has(id),
    });
  }).join("");
  const list = ids => ids.length ? ids.map(id => `${whatIfCardName(id)}${isShop ? ` ${whatIfPrice(id, entry.relics)?.price ?? "?"}` : ""}`).join(", ") : "nothing";
  const where = isShop ? "Shop" : "Reward";
  const gold = isShop && entry.gold != null ? ` <span class="whatif-gold">${entry.gold} gold in</span>` : "";
  const yours = isShop ? "You bought" : "You took";
  const theirs = entry.in.length ? list(entry.in) : (isShop ? "nothing" : "skipped");
  return `<div class="whatif-row">
    <div class="whatif-where">Floor ${entry.floor + 1} <span class="whatif-kind">${where}</span>${gold}</div>
    <div class="whatif-offer">${faces}</div>
    <div class="whatif-took"><span>${yours}</span> <b>${escapeHtml(list(entry.out))}</b>
      <span class="whatif-arrow" aria-hidden="true">→</span> <span>this path</span> <b>${escapeHtml(theirs)}</b></div>
  </div>`;
}

function whatIfDeckDiffHtml(planDeck, playedDeck) {
  const key = c => `${c.id}|${c.upgrade || 0}`;
  const counts = deck => deck.reduce((m, c) => m.set(key(c), (m.get(key(c)) || 0) + 1), new Map());
  const have = counts(planDeck), want = counts(playedDeck);
  const out = [], into = [];
  for (const k of new Set([...have.keys(), ...want.keys()])) {
    const delta = (have.get(k) || 0) - (want.get(k) || 0);
    const [id, upgrade] = k.split("|");
    for (let i = 0; i < Math.abs(delta); i++) (delta > 0 ? into : out).push({ id, upgrade: Number(upgrade) });
  }
  const lane = (label, cards) => cards.length
    ? `<div class="whatif-lane"><div class="synergy-lane-label">${label} · ${cards.length}</div>`
      + `<div class="whatif-lane-cards">${cards.map(c => whatIfFaceHtml(c.id, { upgrade: c.upgrade, dim: true })).join("")}</div></div>`
    : "";
  return out.length || into.length ? `<div class="whatif-diff">${lane("Out", out)}${lane("In", into)}</div>` : "";
}

function renderDetailWhatIf(run) {
  const box = document.getElementById("detail-whatif");
  if (!box) return;
  const branches = whatIfBranches(run);
  if (!branches.length) { box.innerHTML = ""; return; }
  let selected = whatIfSelected().get(run);
  if (!branches.some(b => b.name === selected)) selected = branches[0].name;
  whatIfSelected().set(run, selected);
  const branch = branches.find(b => b.name === selected);
  const chip = b => `<button type="button" class="toggle-btn whatif-chip" data-whatif="${escapeHtml(b.name)}" aria-pressed="${b.name === selected}">`
    + `${escapeHtml(b.name)}<span class="whatif-chip-n" title="${b.score.links} connection${b.score.links === 1 ? "" : "s"}">${b.score.links}</span></button>`;
  const top = branches.slice(0, 3);   // three chips; the rest sit under "more"
  if (!top.includes(branch)) top.push(branch);
  const rest = branches.filter(b => !top.includes(b));
  const more = rest.length
    ? `<details class="whatif-more"><summary>${rest.length} more path${rest.length === 1 ? "" : "s"}</summary>`
      + `<div class="whatif-chips">${rest.map(chip).join("")}</div></details>`
    : "";
  const rewardEdits = branch.log.filter(e => e.kind === "reward" && e.in.length).length;
  const skips = branch.log.filter(e => !e.in.length).length;
  const shopEdits = branch.log.filter(e => e.kind === "shop").length;
  const parts = [
    rewardEdits ? `${rewardEdits} reward${rewardEdits === 1 ? "" : "s"} taken differently` : "",
    skips ? `${skips} skipped` : "",
    shopEdits ? `${shopEdits} shop${shopEdits === 1 ? "" : "s"} bought differently` : "",
  ].filter(Boolean);
  const cards = n => `${n} card${n === 1 ? "" : "s"}`;
  const conns = n => `${n} connection${n === 1 ? "" : "s"}`;
  const playedLine = `Against ${conns(branch.played.links)} and ${cards(branch.played.count)} in the deck as played.`;

  box.innerHTML = `<section class="chart-box whatif-box" aria-label="What if">
    <h2>What if <span class="deck-group-count">${branches.length} path${branches.length === 1 ? "" : "s"}</span></h2>
    <p class="chart-caption">The other decks this run's offers supported. Every card below was on the table on that floor, so these are shapes the run could have taken, not openings missed. Sorted by how connected the deck gets.</p>
    <div class="whatif-pathbar" role="group" aria-label="Paths">${top.map(chip).join("")}${more}</div>
    <h3 class="whatif-head">${escapeHtml(branch.name)} <span class="whatif-head-score">${conns(branch.score.links)}, ${cards(branch.score.count)}</span></h3>
    <p class="whatif-summary">${escapeHtml(playedLine + " " + parts.join(" · "))}</p>
    <div class="whatif-rows">${branch.log.map(whatIfOfferRowHtml).join("")}</div>
    ${whatIfDeckDiffHtml(branch.deck, run.finalDeck || [])}
    <h3 class="strength-label">Deck from this path</h3>
    ${renderDeckLinksHtml(branch.deck, (run.finalRelics || []).map(r => ({ id: r.id })), run.char)}
    <details class="whatif-fulldeck"><summary>Full deck <span class="deck-group-count">${branch.deck.length}</span></summary>${renderCardGroupsHtml(dedupeCardCounts(branch.deck))}</details>
  </section>`;
  loadDeferredImages(box);
}

document.getElementById("detail-whatif")?.addEventListener("click", event => {
  const button = event.target.closest("[data-whatif]");
  // The copy on screen, which is a teammate's when the party toggle is on.
  const run = detailShownRun;
  if (!button || !run) return;
  whatIfSelected().set(run, button.dataset.whatif);
  renderDetailWhatIf(run);
  document.querySelector(`#detail-whatif [data-whatif="${CSS.escape(button.dataset.whatif)}"]`)?.focus();
});
