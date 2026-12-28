// Suggestions asked for during a run: each card pick, shop and map move where the player clicked the
// mod's yellow question-mark button in the top bar. The mod sends them with the run ("slay_my_stats_mod"."help") and the
// parser keeps them as run.help (run.py, _help_used): the floor, everything on offer with the mark
// each option carried (green, yellow, red or none), what was taken, and whether that followed a
// suggestion. Marks are drawn as colour (the site's --win, --warn, --loss), never worded.
//
// Each card, shop and grid entry has "asked": true when the player clicked the button on that screen,
// false when the mod only logged the call it would have made (a missing "asked" means true: older mods;
// a legacy "map" entry is always asked). A "map_pick" entry is told by "clicks", the mod's count of button clicks on
// that screen: above 0 asked, 0 not asked; with no "clicks" (an older build set "asked" when the screen merely opened)
// it is unknown, and counted as neither (helpState, the one place that decides; the Overview chart uses it too).
// A "map_pick" with clicks and a legacy "map" entry on the same floor are one ask (helpDedupe). Not-asked screens are
// listed too, muted with a dashed edge and a dimmed icon, and counted apart, and an unknown one reads "Not recorded";
// the "followed x of y" is about asked screens (not-asked ones show how many matched the logged pick, as "x of y" in the same column). The section
// starts open on desktop; on a phone only the header and the summary table show until the header is tapped. Each floor
// starts closed: a closed floor shows what was taken, an open one everything on offer.
//
// A card, shop or grid entry may carry "call" (run.py, _help_call): the model's suggestion, with "pick"
// (an index into the entry's options, -1 for Skip) and "bars" (1-3). Its confidence is drawn as bars
// right after the suggested option's pill: green at 3 bars (sure), gold at 1-2 (best guess), never worded.
// Entries without a valid call (older mods, map moves) show none.
//
// A call with a "src" ("bot" or "ours", the bot-pick log) is the pick that was SHOWN: its pill is the suggested-pick green,
// the same whoever made the call (src is kept in the data, never drawn), it draws no bars, and "followedCall" (the parser: the taken item is the call's pick, Skip
// counts) says whether it was followed, for asked and not-asked screens alike. The new kinds (ancient, event, map_pick, rest,
// reward, treasure) are drawn the same way. An entry with no src keeps its bars and its mark-based verdict exactly as before.
//
// This is a count of help asked for, not a score. The top of the panel holds a small table (helpSummaryHtml): screens
// asked, not asked and not recorded with followed x of y for the first two, and their total. A
// run without run.help shows nothing: an older mod, a run uploaded from files, or no calls.

const HELP_STYLE = `
.run-help { margin: 0; }
.run-help h2 { margin: 0 0 0.75rem; }
.run-help-opt { display: inline-flex; align-items: center; gap: 0.35rem; margin: 0 0.3rem 0.2rem 0; padding: 0 0.45rem; border: 1px solid var(--hairline); border-radius: 999px; }
.run-help-opt-green { border-color: var(--win); color: var(--win); }
.run-help-opt-yellow { border-color: var(--warn); color: var(--warn); }
.run-help-opt-red { border-color: var(--loss); color: var(--loss); }
.run-help-opt-taken { font-weight: 700; }
.run-help-opt-taken.run-help-opt-green { background: color-mix(in srgb, var(--win) 22%, transparent); }
.run-help-opt-taken.run-help-opt-yellow { background: color-mix(in srgb, var(--warn) 22%, transparent); }
.run-help-opt-taken.run-help-opt-red { background: color-mix(in srgb, var(--loss) 22%, transparent); }
.run-help-opt-taken.run-help-opt-none { background: var(--panel-2); }
.run-help-opt[data-card-pop] { cursor: help; }
.run-help-opt .keep-bars { height: 1em; margin: 0; flex: none; }

.run-help-sum { border-collapse: collapse; margin: 0 0 0.6rem; max-width: 100%; font-size: var(--fs-md); }
.run-help-sum th, .run-help-sum td { padding: 0.25rem 0.9rem 0.25rem 0; border-bottom: 1px solid var(--hairline); text-align: left; }
.run-help-sum thead th { color: var(--text-dim); font-weight: 500; }
.run-help-sum tbody th { color: var(--text-dim); font-weight: 500; white-space: nowrap; }
.run-help-sum td:nth-child(2) { text-align: right; font-variant-numeric: tabular-nums; }
.run-help-sum td { color: var(--text); font-weight: 600; }
.run-help-sum thead th:nth-child(2) { text-align: right; }
.run-help-sum td:nth-child(3), .run-help-sum thead th:nth-child(3) { padding-left: 0.9rem; padding-right: 0; }
.run-help-sum-total th, .run-help-sum-total td { color: var(--text); font-weight: 700; border-bottom: 0; }
@media (max-width: 640px) { .run-help-sum { width: 100%; font-size: var(--fs-sm); } .run-help-sum th, .run-help-sum td { padding-right: 0.5rem; } }
.run-help-tools { display: flex; justify-content: flex-end; margin-bottom: 0.4rem; }
.run-help-tools .run-tag-btn { margin: 0; }
.run-help-yes { color: var(--win); }
.run-help-no, .run-help-screen { color: var(--text-dim); }
.run-help-none { color: var(--text-faint); font-style: italic; }
.run-help-unasked-n { display: inline-block; margin-top: 0.25rem; padding: 0 0.45rem; border: 1px dashed var(--text-faint); border-radius: 999px; color: var(--text-faint); }
.run-help-ico { height: 1.1em; width: auto; vertical-align: -0.2em; margin-right: 0.3em; }
.run-help > summary { cursor: pointer; list-style: none; }
.run-help > summary::-webkit-details-marker { display: none; }
.run-help > summary h2 { margin: 0; display: flex; align-items: baseline; gap: 0.5rem; }
.run-help > summary .deck-group-count, .run-help-head-btn .deck-group-count { font-family: "Segoe UI", system-ui, sans-serif; font-size: var(--fs-sm); font-weight: 500; color: var(--text-dim); }
.run-help > summary h2::after { content: "+"; margin-left: auto; color: var(--text-dim); }
.run-help[open] > summary h2::after { content: "−"; }
.run-help[open] > summary { margin-bottom: 0.75rem; }
/* Phone: no <details>, so the table stays visible; the header button opens the rest. */
.run-help > h2 { margin: 0 0 0.75rem; }
.run-help-head-btn { display: flex; align-items: baseline; gap: 0.5rem; width: 100%; margin: 0; padding: 0; border: 0; background: none; font: inherit; color: inherit; letter-spacing: inherit; text-transform: inherit; text-align: left; cursor: pointer; }
.run-help-head-btn::after { content: "+"; content: "+" / ""; margin-left: auto; color: var(--text-dim); }
.run-help-head-btn[aria-expanded="true"]::after { content: "−"; content: "−" / ""; }
.run-help [hidden] { display: none; }
.run-help-floors { border-top: 1px solid var(--hairline); }
.run-help-floor { border-bottom: 1px solid var(--hairline); }
.run-help-floor > summary { display: flex; align-items: baseline; gap: 0.6rem; padding: 0.45rem 0.2rem; cursor: pointer; list-style: none; }
.run-help-floor > summary::-webkit-details-marker { display: none; }
.run-help-floor > summary::after { content: "+"; margin-left: auto; padding-left: 0.4rem; color: var(--text-dim); }
.run-help-floor[open] > summary::after { content: "−"; }
.run-help-floor-n { white-space: nowrap; flex: none; min-width: 4.2em; }
.run-help-head { display: flex; flex-wrap: wrap; gap: 0.2rem 0.9rem; min-width: 0; }
.run-help-head-item { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 0 0.3rem; }
.run-help-head-item .run-help-opt { margin: 0; }
.run-help-floor-body { padding: 0 0.2rem 0.6rem 4.8em; }
.run-help-entry + .run-help-entry { margin-top: 0.5rem; }
/* One line per screen: kind, verdict, then the options (wrapping under them on a narrow screen). */
.run-help-entry { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.2rem 0.5rem; }
.run-help-entry-top { display: flex; align-items: baseline; gap: 0.5rem; }
.run-help-offer { display: contents; }
.run-help-opt .node-icon-img { width: 1.3em; height: 1.3em; }
/* An open floor says only its number: its screens are listed below. */
.run-help-floor[open] > summary .run-help-head { display: none; }
.run-help-unasked, .run-help-floor-unasked .run-help-floor-n { color: var(--text-dim); }
.run-help-unasked .run-help-ico { opacity: 0.4; }
.run-help-unasked .run-help-opt { border-style: dashed; opacity: 0.7; }
@media (max-width: 640px) { .run-help-floor-body { padding-left: 0.2rem; } }
`;

// The only new visible words (DRAFT): the section title, the table labels, the collapsed "N asked" count and the expand/collapse control.
const HELP_WORDS = { title: "Suggestions", asked: "Asked", notAsked: "Not asked", notRecorded: "Not recorded", screens: "Screens", followed: "Followed", total: "Total", askedCount: "asked", expandAll: "Expand all", collapseAll: "Collapse all" };
// Whether the player asked for the suggestion on this screen: "asked", "notAsked" or "unknown" (a map_pick from a build
// that did not count clicks: its "asked" only says the screen opened). Every count of asks goes through here.
function helpState(e) {
  if (e.kind === "map_pick") return !Number.isInteger(e.clicks) ? "unknown" : e.clicks > 0 ? "asked" : "notAsked";
  return e.asked !== false ? "asked" : "notAsked";
}
const helpAsked = e => helpState(e) === "asked";

// A run's help entries with each legacy "map" entry dropped when a map_pick with clicks logged the same floor: one ask.
function helpDedupe(entries) {
  const list = entries || [];
  const picked = new Set(list.filter(e => e.kind === "map_pick" && helpState(e) === "asked").map(e => e.floor));
  return list.filter(e => !(e.kind === "map" && picked.has(e.floor)));
}

// The ask counts of a list of entries (already deduped): asked, notAsked, unknown.
function helpAskCounts(entries) {
  const n = { asked: 0, notAsked: 0, unknown: 0 };
  entries.forEach(e => { n[helpState(e)]++; });
  return n;
}
// The Overview chart's tooltip text for a run's dot.
const helpDotText = (no, n) => `Run ${no}: ${n.asked} asked` + (n.unknown ? ` · ${n.unknown} screen${n.unknown === 1 ? "" : "s"} not recorded` : "");

// The panel's summary rows (shown at the top of the panel): Asked, Not asked and Not recorded with their screen
// counts and, for the first two, how many were followed, then a Total. Always all rows, even at 0; "–" for no verdict.
function helpSummaryRows(entries) {
  const n = helpAskCounts(entries);
  const t = helpTally(entries, entries.map(e => e.kind));
  return [
    { label: HELP_WORDS.asked, count: n.asked, followed: t.judged ? `${t.followed} of ${t.judged}` : "–" },
    { label: HELP_WORDS.notAsked, count: n.notAsked, followed: t.unaskedJudged ? `${t.unaskedFollowed} of ${t.unaskedJudged}` : "–" },
    { label: HELP_WORDS.notRecorded, count: n.unknown, followed: "–" },
    { label: HELP_WORDS.total, count: n.asked + n.notAsked + n.unknown, followed: "–", total: true },
  ];
}
function helpSummaryHtml(entries) {
  const rows = helpSummaryRows(entries).map(r => `<tr${r.total ? ' class="run-help-sum-total"' : ""}><th scope="row">${r.label}</th><td>${fmtInt(r.count)}</td><td>${r.followed}</td></tr>`).join("");
  return `<table class="run-help-sum"><thead><tr><th></th><th scope="col">${HELP_WORDS.screens}</th><th scope="col">${HELP_WORDS.followed}</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// What the player did with the shown suggestion: an entry with a call src has the parser's followedCall, every other entry the
// mark-based "followed" it always had.
// A shown call is judged only when it was a real choice: a call with a src, a pick of an option (not -1) and more than one
// option on the screen (run.py _help_call_judged). The one place that says so: the tile, the tooltip and every tally use it.
const helpJudged = e => !!e.call?.src && e.followedCall != null && Array.isArray(e.options) && e.options.length > 1;
const helpFollowed = e => e.call?.src ? (helpJudged(e) ? e.followedCall : null) : e.followed;

// An option or taken item as a plain string: an id, an object's id / key, a map node as "row,col".
function helpItemKey(o) {
  if (typeof o === "string") { const m = /^(\d{1,3})[,_.](\d{1,3})$/.exec(o); return m ? `${m[1]},${m[2]}` : o; }
  if (Array.isArray(o) && o.length === 2 && o.every(Number.isInteger)) return `${o[0]},${o[1]}`;
  if (o && typeof o === "object") return helpItemKey(o.id ?? o.key ?? o.textKey ?? o.text_key ?? o.option ?? "");
  return String(o);
}
function helpTakenKeys(t) {
  if (t == null) return undefined;
  if (Array.isArray(t) && !(t.length === 2 && t.every(Number.isInteger))) return t.map(helpItemKey);
  return [helpItemKey(t)];
}
function helpOtherLabel(o) {
  const key = helpItemKey(o);
  if (key === "SKIP") return "Skip";
  if (key === "CARD_REMOVAL") return "Card Removal Service";  // the game's own name (MERCHANT.cardRemovalService.title)
  if (o && typeof o === "object" && typeof o.text === "string" && o.text) return o.text;
  if (key.startsWith("RELIC.")) return fmtRelicLabel(key);
  if (key.startsWith("CARD.")) return fmtCardLabel(key);
  return titleCaseId(key.split(".").pop());
}

function helpTally(entries, kinds) {
  const rows = entries.filter(e => kinds.includes(e.kind));
  const asked = rows.filter(helpAsked);
  const judged = asked.filter(e => helpFollowed(e) != null);
  // Not-asked screens with a shown call are judged the same way (old not-asked entries never were).
  const unasked = rows.filter(e => helpState(e) === "notAsked");
  const unaskedJudged = unasked.filter(e => helpJudged(e));
  return { asked: asked.length, notAsked: unasked.length, judged: judged.length,
    followed: judged.filter(e => helpFollowed(e)).length, unaskedJudged: unaskedJudged.length,
    unaskedFollowed: unaskedJudged.filter(e => e.followedCall).length };
}

// What a map option is called: its node type from the act's map, and where it sits on the map
// (left, middle, right; "2nd from left" past three) when another option on the same screen has
// the same type.
// A map option as [row, col]: the site's own [row, col], or the mod's "col_row" string (map_pick entries).
function helpCoord(o) {
  const m = typeof o === "string" ? /^(\d{1,3})[,_.](\d{1,3})$/.exec(o) : null;
  return m ? [+m[2], +m[1]] : o;
}

function helpMapNames(run, entry) {
  entry = { ...entry, options: entry.options.map(helpCoord) };
  // The act's map: the entry's act when it names one, else the act whose map holds every option (the mod's map_pick has no act).
  const has = (m, [r, c]) => (m.nodes || []).some(n => n[0] === r && n[1] === c);
  const maps = run.maps || [];
  const nodes = (maps.find(m => m.act === entry.act) || maps.find(m => entry.options.every(o => has(m, o))))?.nodes || [];
  const type = ([r, c]) => MAP_TYPE_NAMES[nodes.find(n => n[0] === r && n[1] === c)?.[2]] || "Node";
  const nth = n => n + ([, "st", "nd", "rd"][(n % 100 >> 3 ^ 1) && n % 10] || "th");
  return at => {
    const name = type(at);
    const cols = entry.options.filter(o => type(o) === name).map(o => o[1]).sort((a, b) => a - b);
    if (cols.length < 2 || !cols.includes(at[1])) return name;
    const i = cols.indexOf(at[1]);
    const side = cols.length === 2 ? ["left", "right"][i]
      : cols.length === 3 ? ["left", "middle", "right"][i]
      : `${nth(i + 1)} from left`;
    return `${name} (${side})`;
  };
}

const HELP_CARD_KINDS = ["card", "shop", "grid"];
const HELP_MAP_KINDS = ["map", "map_pick"];
const HELP_MAP_MARKS = [["elites", "green"], ["safe", "green"], ["shop", "yellow"]];

// One option as a pill whose colour is its mark (green / yellow / red / none); bold and filled when taken.
// `bars` (the call's confidence image) sits inside the pill, after the label.
// `card` ({id, upgrade}) makes it open the shared card pop on hover, focus or tap (item-tips.js).
function helpPill(label, mark, taken, card, bars = "", icon = "") {
  const cls = `run-help-opt-${mark}${taken ? " run-help-opt-taken" : ""}`;
  const pop = card ? ` tabindex="0" ${cardPopAttrs(card.id, card.upgrade)}` : "";
  return `<span class="run-help-opt ${cls}"${pop}>${icon || escapeHtml(label)}${bars}</span>`;
}

// `advised` (html: the option the call picked) follows "Went another way" after a " · "; a followed line never names it.
const helpVerdict = (followed, advised = "") => followed == null ? ""
  : followed ? `<span class="run-help-yes">Followed</span>`
  : `<span class="run-help-no">Went another way${advised ? ` · suggested ${advised}` : ""}</span>`;

// The screen's name, shown dim after the icon on the open floor's rows; other kinds get none.
const HELP_SCREEN_LABELS = { map: "Path", map_pick: "Path", rest: "Rest site", shop: "Shop" };
const HELP_SELECT_LABELS = { DeckUpgrade: "Upgrade", DeckRemoval: "Remove", DeckTransform: "Transform", DeckEnchant: "Enchant" };

// A card_select row is named by what the deck picker was for; any other or missing `select` reads "Deck".
const helpScreenLabel = entry => entry.kind === "card_select" ? (HELP_SELECT_LABELS[entry.select] || "Deck") : HELP_SCREEN_LABELS[entry.kind];

// One screen inside a floor: what it was for, everything on offer, and whether the pick followed the
// suggestion. `head` is the short form for the floor's closed line: what it was for and what was taken.
function helpEntryParts(run, entry) {
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const src = entry.call?.src;
  const card = HELP_CARD_KINDS.includes(entry.kind);
  const other = !card && !HELP_MAP_KINDS.includes(entry.kind);
  const isMap = HELP_MAP_KINDS.includes(entry.kind);
  const mapName = isMap ? helpMapNames(run, entry) : null;
  let options, name, takenList;
  if (other) {
    const raw = Array.isArray(entry.options) ? entry.options : [];
    name = k => helpOtherLabel(k);
    options = raw.map(o => ({ key: helpItemKey(o), mark: "none", label: helpOtherLabel(o) }));
    // -1 is the screen's skip or proceed button (-1 on a card_select is "nothing marked"); "PROCEED" taken is that same button.
    const proceed = entry.kind === "rest" || entry.taken === "PROCEED";
    if (entry.call?.pick === -1 && entry.kind !== "card_select") options.push({ key: "SKIP", mark: "none", label: proceed ? "Proceed" : "Skip" });
    takenList = helpTakenKeys(entry.taken)?.map(k => k === "PROCEED" ? "SKIP" : k);
  } else if (card) {
    name = id => id === "SKIP" ? "Skip" : /^CARD\./.test(id) ? fmtCardLabel(id) : helpOtherLabel(id);
    options = entry.options.map(o => ({ key: o.id, mark: o.mark || "none", card: { id: o.id, upgrade: o.upgrade || 0 },
      label: name(o.id) + (o.upgrade ? "+" + (o.upgrade > 1 ? o.upgrade : "") : "") }));
    if (entry.skip) options.push({ key: "SKIP", mark: "green", label: "Skip" });
    else if (entry.call?.pick === -1) {
      // A shop call of -1 names no card: the bot's own id is its pick (the card removal, a relic, a potion); with none it was leaving.
      const botId = entry.kind === "shop" && src === "bot" ? entry.bot?.id : null;
      options.push(/^(CARD_REMOVAL|RELIC\.|POTION\.)/.test(botId || "")
        ? { key: botId, mark: "none", label: helpOtherLabel(botId) }
        : { key: "SKIP", mark: "none", label: entry.kind === "shop" && src ? "Proceed" : "Skip" });  // a call of Skip carries no mark; leaving a shop is the game's Proceed button (PROCEED_BUTTON)
    }
    // A shop with a shown call lists every purchase (relics, potions, the removal too), not only the cards.
    takenList = entry.kind === "shop" && src && Array.isArray(entry.modTaken) ? entry.modTaken : entry.taken;
    // A taken Skip with no Skip among the options (the player passed on a screen whose call named a card) still draws its pill.
    if (!options.some(o => o.key === "SKIP") && helpTakenKeys(takenList)?.includes("SKIP")) {
      options.push({ key: "SKIP", mark: "none", label: entry.kind === "shop" && src ? "Proceed" : "Skip" });
    }
  } else {
    name = mapName;
    options = entry.options.map(o => ({ key: o, label: mapName(helpCoord(o)),
      mark: (HELP_MAP_MARKS.find(([k]) => entry[k] && same(entry[k], o)) || [0, "none"])[1] }));
    takenList = entry.taken ? [entry.taken] : undefined;
    if (src) {  // the bot-pick log: nodes are compared as "row,col" whatever the mod wrote
      options.forEach(o => { o.raw = o.key; o.key = helpItemKey(o.key); });
      takenList = helpTakenKeys(entry.taken);
      name = k => mapName(helpCoord(options.find(o => o.key === k)?.raw) || [0, 0]);
    }
  }
  // The call's confidence, drawn inside the pill of the option it suggested (Skip when pick is -1); the other pills get 0 lit.
  // A call with a src draws no bars; its pick is drawn as a suggested (green) pick below.
  const call = !src && (entry.kind === "card" || entry.kind === "grid") ? entry.call : null;
  const callKey = src ? (entry.call.pick < 0 ? (entry.kind === "card_select" ? null : options[options.length - 1]?.key) : options[entry.call.pick]?.key)
    : call ? (call.pick < 0 ? "SKIP" : entry.options[call.pick]?.id) : null;
  // A node whose type the act map does not give is drawn as the site's unknown-room ("?") icon, in its place.
  const unknownIcon = o => src && isMap && o && o.label.startsWith("Node") ? nodeIconHtml("unknown", 16) : "";
  const barsFor = o => {
    if (src) return "";
    if (!call) return "";
    const bars = o.key === callKey ? call.bars : 0;  // every other pill on the screen shows empty bars
    const label = `Confidence ${bars} of 3`;
    return keepBarsHtml(bars === 3 ? "ahead" : "meeting", 3, label, ` title="${label}"`, bars);
  };
  const isTaken = o => (takenList || []).some(t => same(t, o.key));  // (src maps: both sides are "row,col")
  // The shown pick of a call with a src looks like any suggested pick (green), whoever made the call.
  if (src) options.forEach(o => { if (o.key === callKey && o.mark === "none") o.mark = "green"; });
  const offer = options.map(o => helpPill(o.label, o.mark, isTaken(o), o.card, barsFor(o), unknownIcon(o))).join("");
  let taken;
  if (takenList == null) taken = `<span class="run-help-none">Not recorded</span>`;
  else taken = takenList.map(t => {
    const o = options.find(x => same(x.key, t));
    return helpPill(o ? o.label : name(t), entry.tookRed ? "red" : (o ? o.mark : "none"), true,
      o ? o.card : (card && /^CARD\./.test(t) ? { id: t, upgrade: 0 } : undefined), barsFor(o || { key: t }), unknownIcon(o));
  }).join("");
  const recommended = entry.skip || options.some(o => o.mark === "green" || o.mark === "yellow");
  const state = helpState(entry);
  const asked = state === "asked";
  const advisedOpt = state !== "unknown" && src && helpJudged(entry) && entry.followedCall === false ? options.find(o => o.key === callKey) : null;
  const advised = advisedOpt ? (unknownIcon(advisedOpt) || escapeHtml(advisedOpt.label)) : "";
  const followed = state === "unknown" ? `<span class="run-help-none">${HELP_WORDS.notRecorded}</span>`
    : src ? helpVerdict(helpJudged(entry) ? entry.followedCall : null, advised)
    : !asked ? "" : entry.followed == null
    ? `<span class="run-help-none">${recommended ? "" : "Nothing suggested"}</span>`
    : entry.followed ? `<span class="run-help-yes">Followed</span>` : `<span class="run-help-no">Went another way</span>`;
  // For the Timeline tile and its tooltip: the shown pick's key and name, and what was taken, as plain names.
  const nameOf = t => { const o = options.find(x => same(x.key, t)); return o ? o.label : name(t); };
  const suggested = src ? options.find(o => o.key === callKey)?.label || "" : "";
  const takenNames = (takenList || []).map(nameOf);
  const label = asked ? HELP_WORDS.asked : state === "unknown" ? HELP_WORDS.notRecorded : HELP_WORDS.notAsked;
  const icon = `<img class="run-help-ico" src="/advice_help.png" alt="${label}" title="${label}">`;
  const cls = asked ? "" : " run-help-unasked";
  const screenName = helpScreenLabel(entry);
  const screen = screenName ? `<span class="run-help-screen">${screenName}</span>` : "";
  // A card_select's logged options are only the first cards of the deck grid, not a choice screen's options: draw the taken cards instead.
  const shown = entry.kind === "card_select" ? taken : offer;
  return {
    asked, state, callKey, suggested, takenNames,
    head: `<span class="run-help-head-item${cls}">${icon}${taken}${advised ? helpVerdict(false, advised) : ""}</span>`,
    body: `<div class="run-help-entry${cls}"><div class="run-help-entry-top">${icon}${screen}${followed}</div>
      <div class="run-help-offer">${shown}</div></div>`,
  };
}

// The screens of one floor, closed by default: the closed line shows the floor and what was taken on each
// screen; opening it shows everything that was on offer.
function helpFloorHtml(run, floor, entries) {
  const parts = entries.map(e => helpEntryParts(run, e));
  const cls = parts.some(p => p.asked) ? "" : " run-help-floor-unasked";
  return `<details class="run-help-floor${cls}"><summary><span class="run-help-floor-n">Floor ${floor}</span>
    <span class="run-help-head">${parts.map(p => p.head).join("")}</span></summary>
    <div class="run-help-floor-body">${parts.map(p => p.body).join("")}</div></details>`;
}

// The parser keeps every entry the mod logged, Neow / Ancient relic screens ("ancient") included, for the owner's study;
// this panel draws the four kinds it knows and leaves the rest out of the list and every count.
const HELP_DRAWN = ["card", "shop", "grid", "map", "ancient", "event", "map_pick", "rest", "reward", "treasure", "card_select"];

// The entries of a run as decisions, shared by the panel, the Timeline tile and its tooltip so all three agree:
//  d) a call with a src on a screen of one option or none (the Proceed after a rest, a single map node) is no choice: not drawn
//     (a shop asked on or bought from is always drawn);
//  c) a screen of a new kind (reward, event, rest, ...) with no call and no verdict is a bare pill: not drawn;
//  b) in a solo run a reward screen is a pickup order, not a decision: it stays only when the call's pick is Skip / Proceed
//     or a potion, and is dropped otherwise (the card screen that follows carries the decision);
//  a) a screen asked again after each pickup (consecutive entries of one kind on one floor, each one's options within the
//     previous one's) is ONE decision: the first ask's options and call, judged followed if its pick was taken during the visit.
//     Shop entries are never folded here (the parser's rows are final: run.py _merge_shop_repeats), nor is one it marked
//     "apart" (folding shop entries had left it next to the one before).
const HELP_PLAIN_KINDS = ["card", "shop", "grid", "map", "ancient"];
const helpKeys = o => (Array.isArray(o) && !(o.length === 2 && o.every(Number.isInteger)) ? o : [o]).filter(x => x != null).map(helpItemKey);
const helpPickKey = e => e.call.pick < 0 ? "SKIP" : helpItemKey((e.options || [])[e.call.pick]);
function helpNormalize(run) {
  // A map move is logged on the floor it was made from; its taken node is the room of the next floor, so it is listed there.
  const moved = e => HELP_MAP_KINDS.includes(e.kind) && Number.isInteger(e.floor) ? { ...e, floor: e.floor + 1 } : e;
  const drawn = e => {
    if (!HELP_DRAWN.includes(e.kind)) return false;
    // a src call with no choice; a shop has relics, potions and the removal too, so an asked screen or a buy stays
    const shopStays = e.kind === "shop" && (e.asked !== false || helpKeys(e.modTaken ?? e.taken ?? []).some(k => k !== "SKIP"));
    if (e.call?.src && !(Array.isArray(e.options) && e.options.length > 1) && !shopStays) return false;
    if (!HELP_PLAIN_KINDS.includes(e.kind) && !e.call?.src && e.followed == null && e.followedCall == null) return false;
    if (e.kind === "reward" && !run.mp && e.call?.src && e.call.pick >= 0 && !/POTION/.test(helpPickKey(e))) return false;
    return true;
  };
  const live = new Set(helpDedupe(run.help)), kept = [];
  let apart = false;  // carried over a dropped entry to the next one drawn
  for (const e of run.help || []) {
    apart ||= !!e.apart;
    if (!live.has(e) || !drawn(e)) continue;
    kept.push(apart ? { ...moved(e), apart } : moved(e));
    apart = false;
  }
  const out = [];
  let group = null;
  const close = () => {
    if (!group || group.length < 2) { group = null; return; }
    const first = group[0], union = f => [...new Set(group.flatMap(e => helpKeys(e[f] ?? [])))];
    const taken = union("taken");
    const merged = { ...first, taken };
    if (group.some(e => Array.isArray(e.modTaken))) merged.modTaken = union("modTaken");
    if (first.call?.src && first.followedCall != null) {
      merged.followedCall = first.call.pick < 0 ? (taken.includes("SKIP") || taken.includes("PROCEED") || !!first.followedCall)
        : taken.includes(helpPickKey(first));
    }
    out.splice(out.length - group.length, group.length, merged);
    group = null;
  };
  for (const e of kept) {
    const prev = group ? group[group.length - 1] : out[out.length - 1];
    const within = prev && e.kind !== "shop" && !e.apart && prev.kind === e.kind && prev.floor === e.floor && Array.isArray(prev.options) && Array.isArray(e.options)
      && e.options.length > 0 && e.options.every(o => prev.options.some(p => helpItemKey(p) === helpItemKey(o)));
    if (within) { if (!group) group = [prev]; group.push(e); out.push(e); }
    else { close(); out.push(e); }
  }
  close();
  return out;
}
const helpNormalized = new WeakMap();
const helpDrawn = run => { if (!helpNormalized.has(run)) helpNormalized.set(run, helpNormalize(run)); return helpNormalized.get(run); };

function helpPanelHtml(run) {
  const entries = helpDrawn(run);
  const floors = [];
  for (const e of entries) {
    const last = floors[floors.length - 1];
    if (last && last.floor === e.floor) last.entries.push(e);
    else floors.push({ floor: e.floor, entries: [e] });
  }
  const count = `<span class="deck-group-count">${helpAskCounts(entries).asked} ${HELP_WORDS.askedCount}</span>`;
  const rest = `<div class="run-help-tools"><button type="button" class="run-tag run-tag-btn" data-help-toggle aria-expanded="false">${HELP_WORDS.expandAll}</button></div>
    <div class="run-help-floors">${floors.map(f => helpFloorHtml(run, f.floor, f.entries)).join("")}</div>`;
  if (isPhone()) {
    return `<div class="run-help chart-box"><h2><button type="button" class="run-help-head-btn" aria-expanded="false" aria-controls="run-help-body">${HELP_WORDS.title} ${count}</button></h2>
    ${helpSummaryHtml(entries)}
    <div id="run-help-body" hidden>${rest}</div></div>`;
  }
  return `<details class="run-help chart-box" open><summary><h2>${HELP_WORDS.title} ${count}</h2></summary>
    ${helpSummaryHtml(entries)}
    ${rest}</details>`;
}

// The Timeline tile's label for each kind of screen (reward is left to the detail panel). A grid is the deck screen
// (remove, upgrade or transform a card), so it reads "Deck".
const HELP_TILE_LABELS = { map: "Route", map_pick: "Route", card: "Card", shop: "Shop", event: "Event", rest: "Rest",
  treasure: "Relic", card_select: "Deck", ancient: "Ancient", grid: "Deck" };
// A tile's label: a deck picker is named by what it does (Upgrade, Remove, ...), the rest by their kind.
const helpTileLabel = e => e.kind === "card_select" ? helpScreenLabel(e) : HELP_TILE_LABELS[e.kind];

// The shown suggestions of one floor (a timeline node of the run page): entries with a call src, on the floor
// the tile sits on (the mod's floor is index + 1; the Ancient screen is floor 0).
function helpFloorEntries(run, node) {
  // An unknown map_pick (no clicks logged) is no shown-pick verdict: whether the suggestion was ever on screen is not recorded.
  return helpDrawn(run).filter(e => HELP_TILE_LABELS[e.kind] && helpJudged(e) && helpState(e) !== "unknown"
    && (e.floor === node.floor + 1 || (e.kind === "ancient" && e.floor === 0 && node.floor === 0)));
}

// The node tooltip's "Suggested by Slay My Stats" section: one row per judged decision of the floor (the tile's set), Route
// first: "<Label> · <suggested>" then "✓ Followed" or "✗ Player took <taken>" (one unit, so it wraps below on a phone).
function helpTipHtml(run, node) {
  const rows = helpFloorEntries(run, node).map(e => ({ e, route: HELP_MAP_KINDS.includes(e.kind) }))
    .sort((a, b) => b.route - a.route)  // stable: the rest keep log order
    .map(({ e }) => {
      const parts = helpEntryParts(run, e);
      // A map pick is named by its room type; the position ("2nd from left") only tells two nodes of one type apart, and
      // stays when an act map is missing (the type reads "Node").
      if (HELP_MAP_KINDS.includes(e.kind) && !parts.suggested.startsWith("Node")) {
        const room = n => n.replace(/ \(.*\)$/, "").replace(/^\?/, "Event");
        const took = parts.takenNames;
        if (e.followedCall) parts.suggested = room(parts.suggested);
        else if (took.length === 1 && !took[0].startsWith("Node")) {
          const same = room(parts.suggested) === room(took[0]);
          parts.suggested = same ? parts.suggested.replace(/^\?/, "Event") : room(parts.suggested);
          parts.takenNames = [same ? took[0].replace(/^\?/, "Event") : room(took[0])];
        }
      }
      const head = [helpTileLabel(e), parts.suggested].filter(Boolean).join(" · ");
      const verdict = e.followedCall ? `<span class="nt-help-verdict run-help-yes">✓ Followed</span>`
        : `<span class="nt-help-verdict run-help-no">✗ Player took ${parts.takenNames.length ? escapeHtml(parts.takenNames.join(", ")) : "nothing"}</span>`;
      return `<div class="nt-help-line">${escapeHtml(head)} ${verdict}</div>`;
    });
  return rows.length ? `<div class="nt-section">${HELP_TIP_TITLE}</div>${rows.join("")}` : "";
}
const HELP_TIP_TITLE = "Suggested by Slay My Stats";

// The shown suggestions of one floor (a timeline node of the run page), for its row: one labelled item per decision,
// in log order (Route first), joined by " · ". Only entries with a call src; the node's floor is the mod's floor (index + 1).
function helpFloorTags(run, node) {
  const here = helpFloorEntries(run, node);
  if (!here.length) return "";
  const item = (text, followed) => `<span class="node-help-item ${followed ? "run-help-yes" : "run-help-no"}">${escapeHtml(text)}</span>`;
  // One item per kind: a lone decision is "<Label> ✓" or "<Label> ✗", several are "<Label> n/m" (followed of judged).
  const groups = [];
  for (const e of here) {
    let g = groups.find(x => x.label === helpTileLabel(e));
    if (!g) groups.push(g = { label: helpTileLabel(e), route: HELP_MAP_KINDS.includes(e.kind), list: [] });
    g.list.push(e);
  }
  groups.sort((a, b) => b.route - a.route);  // Route first, the rest keep log order
  const html = groups.map(g => {
    const n = g.list.filter(e => e.followedCall).length, m = g.list.length;
    return m === 1 ? item(`${g.label} ${n ? "✓" : "✗"}`, !!n) : item(`${g.label} ${n}/${m}`, n === m);
  });
  return `<div class="node-help">${html.join(" · ")}</div>`;
}

function renderRunHelp(run) {
  const host = document.getElementById("detail-help");
  if (!host) return;
  if (!helpDrawn(run).length) { host.innerHTML = ""; return; }
  if (!document.getElementById("run-help-style")) {
    const style = document.createElement("style");
    style.id = "run-help-style";
    style.textContent = HELP_STYLE;
    document.head.appendChild(style);
  }
  host.innerHTML = helpPanelHtml(run);
  helpWireToggle(host);
}

// The expand/collapse-all button: opens every floor, or closes them all once every one is open, and
// follows the floors when one is opened or closed by hand (a details' toggle event does not bubble).
// On a phone the header button also shows and hides everything under the summary table.
function helpWireToggle(host) {
  const head = host.querySelector(".run-help-head-btn");
  head?.addEventListener("click", () => {
    const body = host.querySelector("#run-help-body");
    body.hidden = !body.hidden;
    head.setAttribute("aria-expanded", String(!body.hidden));
  });
  const btn = host.querySelector("[data-help-toggle]");
  const floors = host.querySelector(".run-help-floors");
  if (!btn || !floors) return;
  const all = () => [...floors.querySelectorAll("details.run-help-floor")];
  const sync = () => {
    const open = all().every(d => d.open);
    btn.textContent = open ? HELP_WORDS.collapseAll : HELP_WORDS.expandAll;
    btn.setAttribute("aria-expanded", String(open));
  };
  btn.addEventListener("click", e => {
    e.stopPropagation();
    const open = !all().every(d => d.open);
    all().forEach(d => { d.open = open; });
    sync();
  });
  floors.addEventListener("toggle", sync, true);
  sync();
}
