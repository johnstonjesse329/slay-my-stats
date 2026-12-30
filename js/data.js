/*
  All the JavaScript that powers the interactive dashboard.

  DATA is provided as a global before this bundle runs: for the local build,
  run.py's build_html() emits an inline `const DATA = ...;` ahead of the
  concatenated js/*.js; on the live site, boot.js fetches /catalog.json and
  the user's data blob, builds `window.DATA` from them, then loads /app.js.

  Shape of DATA:
    characters      : ["DEFECT", "IRONCLAD", ...]
    charColors      : ["#5b9bd5", "#e05c5c", ...]   (read through charColor(char), not by index)
    ascensions      : [0, 1, 2, ...]
    runsData        : [{char, asc, won, floor, mins, cards, relics, ts, mp, mode}, ...]
*/

// Dread (the game's mode past A10) is its own rung on the ascension filter and in the
// per-ascension tables: A10 is a very different game. Its runs carry asc 10 in the data,
// so everything that groups or filters by ascension asks runAsc(run) instead.
const DREAD_ASC = 11;
const runAsc = run => run.mode === "dread" ? DREAD_ASC : run.asc;
const ascLabel = asc => asc === DREAD_ASC ? "Dread" : `A${asc}`;
// Win rate and record, formatted once. winPctNum is the stored/charted number, one decimal
// (what a chart plots and a table sorts by); fmtWinPct is the whole-percent text a table cell
// or caption shows. Both read an empty bucket as "no data" (null, "—"), never 0%.
const winPctNum = (wins, runs) => runs ? +(wins / runs * 100).toFixed(1) : null;
const fmtWinPct = (wins, runs) => runs ? `${Math.round(wins / runs * 100)}%` : "—";
const fmtRecord = (wins, losses) => `${fmtInt(wins)}W / ${fmtInt(losses)}L`;

// The ascension as a label's html: "A7", or Dread's own icon and name. Takes a runAsc(), never
// run.asc, so a Dread run never reads as A10. `cls` is the icon's class, since each place sizes it.
// Dread's label has two shapes, both through this one helper. "full" is the word then the gem (the
// gem is decorative, alt empty); "compact" is the gem alone standing in for a short A# token, with
// the name as its alt and tip. The 64x64 size attributes reserve the box so it never shifts layout.
const dreadLabelHtml = (variant = "full", cls = "asc-filter-dread") => variant === "compact"
  ? `<img class="${cls}" src="/ui_icons/dread.png" width="64" height="64" alt="Dread" data-tip="Dread">`
  : `Dread <img class="${cls}" src="/ui_icons/dread.png" width="64" height="64" alt="">`;
// `iconTip` picks the compact shape (a value in a row or cell); the default is the full one.
const ascHtml = (asc, cls = "asc-filter-dread", iconTip = false) => asc === DREAD_ASC
  ? dreadLabelHtml(iconTip ? "compact" : "full", cls)
  : ascLabel(asc);
if (DATA.runsData.some(run => run.mode === "dread")) {
  DATA.ascensions = [...new Set(DATA.runsData.map(runAsc))].sort((a, b) => a - b);
}

// Touch of Orobas' starter upgrade is a relic the pick hands over, not one the ancient offers. The
// twin of run.py's ancient_handed_over() (same rule, same TOUCH_UPGRADES: change them together); it
// reads profiles parsed before parser v19, whose upgrade row is an offer of its own, and leaves a
// v19 record unchanged. At the node where Touch was picked the row becomes granted; where it was
// not, the row goes. Returns a new object.
const TOUCH_UPGRADES = {
  IRONCLAD: "RELIC.BLACK_BLOOD", SILENT: "RELIC.RING_OF_THE_DRAKE", DEFECT: "RELIC.INFUSED_CORE",
  REGENT: "RELIC.DIVINE_DESTINY", NECROBINDER: "RELIC.PHYLACTERY_UNBOUND", FOOL: "RELIC.STORYTELLER",
};
function ancientHandedOver(relicsOffered, char) {
  const upgrade = TOUCH_UPGRADES[char];
  const rows = upgrade && relicsOffered ? relicsOffered[upgrade] : null;
  if (!rows || !rows.some(l => l.type === "ancient" && !l.granted)) return relicsOffered || {};
  const touch = new Set((relicsOffered["RELIC.TOUCH_OF_OROBAS"] || [])
    .filter(l => l.type === "ancient" && l.picked).map(l => l.floor + "|" + l.enc));
  const fixed = [];
  rows.forEach(l => {
    if (l.type !== "ancient" || l.granted) fixed.push(l);
    else if (touch.has(l.floor + "|" + l.enc)) fixed.push({ ...l, picked: true, granted: true });
  });
  const out = { ...relicsOffered };
  if (fixed.length) out[upgrade] = fixed; else delete out[upgrade];
  return out;
}
const countedRelicCache = new WeakMap();  // a run's relicsOffered -> its counted rows, worked out once
// A run's relic rows as the tallies count them, by the rules of handler.py's _tally_picks (change them
// together): "void" rows (no choice to be had) are gone, and at an Ancient node recorded as only the
// relic taken (see _partial_ancient_offers) that relic counts as obtained, not as an offer.
function countedRelicRows(relicsOffered) {
  if (!relicsOffered) return {};
  const kept = countedRelicCache.get(relicsOffered);
  if (kept) return kept;
  const seen = {};
  Object.values(relicsOffered || {}).forEach(locs => locs.forEach(l => {
    if (l.type === "ancient" && !l.granted) { const k = l.floor + "|" + l.enc; seen[k] = (seen[k] || 0) + 1; }
  }));
  const out = {};
  Object.entries(relicsOffered || {}).forEach(([id, locs]) => {
    const rows = locs.flatMap(l => {
      if (l.void) return [];
      if (l.type === "ancient" && !l.granted && seen[l.floor + "|" + l.enc] === 1) return l.picked ? [{ ...l, granted: true }] : [];
      return [l];
    });
    if (rows.length) out[id] = rows;
  });
  countedRelicCache.set(relicsOffered, out);
  return out;
}
const countedCardCache = new WeakMap();  // a run's cardsOffered -> its counted rows, worked out once
// The card twin: "void" rows (a shop shelf card there was no telling or no way to buy) are gone, and a
// card with only void rows with them. handler.py's _tally_picks leaves the same rows out.
function countedCardRows(cardsOffered) {
  if (!cardsOffered) return {};
  let out = countedCardCache.get(cardsOffered);
  if (out) return out;
  out = {};
  Object.entries(cardsOffered).forEach(([id, locs]) => {
    const rows = locs.filter(l => !l.void);
    if (rows.length) out[id] = rows;
  });
  countedCardCache.set(cardsOffered, out);
  return out;
}
// A shop row: a shelf card or relic with a price to pay. A reward screen opened in a shop and a thing handed
// over there are not. handler.py's _tally_picks splits slots 8 and 9 by the same rule. A Blitz shop sells card
// reward screens and no shelf, so a Blitz run has no shop rows (the site totals hold no Blitz runs). Called
// without a run it answers for any mode: the favorites' "Most bought" counts Blitz buys too.
const isShopRow = (loc, run) => loc.type === "shop" && !loc.reward && !loc.granted && run?.mode !== "blitz";
DATA.runsData.forEach(run => { if (run.relicsOffered) run.relicsOffered = ancientHandedOver(run.relicsOffered, run.char); });

// The one character roster. Every chart, table and lane iterates DATA.characters, and a
// character found only in the runs (a new one the catalog or colour list lacks) is added
// here, so none can go missing from one chart while shown in another.
{
  const seen = new Set(DATA.characters);
  DATA.runsData.forEach(run => {
    if (run.char && !seen.has(run.char)) {
      seen.add(run.char);
      DATA.characters.push(run.char);
      DATA.charColors.push(CHAR_FALLBACK_COLOR);
    }
  });
}

// A character's colour, by name: the one lookup (DATA.charColors is parallel to the roster
// above and is not read by position anywhere else), with one fallback for a character no colour
// list knows. CHAR_FALLBACK_COLOR lives in tooltip.js so the finder page can use it too.
const CHAR_COLORS = Object.fromEntries(DATA.characters.map((char, i) => [char, DATA.charColors[i]]));
const charColor = char => CHAR_COLORS[char] || CHAR_FALLBACK_COLOR;
// The same colour for TEXT: the red, blue and purple fall under 4.5:1 on the panels, so those three
// get a lighter tint of their own hue (swatches, bars and chart fills keep charColor).
const CHAR_TEXT_TINT = { "#e05c5c": "#e28b8b", "#5b9bd5": "#7fb0e0", "#b07dd4": "#c08ee0" };
const charTextColor = char => CHAR_TEXT_TINT[charColor(char).toLowerCase()] || charColor(char);

// The win/loss/accent colours, read from the tokens in dashboard.css's :root (--win, --loss,
// --gold, --warn) so a script and the stylesheet never hold two copies. The literals are the
// fallback for a page without the stylesheet. Character, card-type and act reds mean something
// else and keep their own values.
const COLORS = (() => {
  const css = getComputedStyle(document.documentElement);
  const read = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
  return {
    win:  read("--win",  "#5cba7d"),
    loss: read("--loss", "#e05c5c"),
    lossText: read("--loss-text", "#e28b8b"),
    gold: read("--gold", "#e0c468"),
    warn: read("--warn", "#e0c468"),
  };
})();

// What "phone" means: the CSS breakpoints, which these must match (dashboard.css @media
// max-width 700px for the layout, 560px for the narrowest tweaks). PHONE_MQ is exposed for the
// places that redraw when the screen crosses the breakpoint.
const PHONE_BP = 700;
const SMALL_PHONE_BP = 560;
const PHONE_MQ = window.matchMedia(`(max-width: ${PHONE_BP}px)`);
const SMALL_PHONE_MQ = window.matchMedia(`(max-width: ${SMALL_PHONE_BP}px)`);
const isPhone = () => PHONE_MQ.matches;
const isSmallPhone = () => SMALL_PHONE_MQ.matches;

// Chart colours and defaults: the chart system at the top of js/charts.js.

