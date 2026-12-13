// Suggestions asked for during a run: each card pick, shop and map move where the player clicked the
// mod's yellow question-mark button in the top bar. The mod sends them with the run ("slay_my_stats_mod"."help") and the
// parser keeps them as run.help (run.py, _help_used): the floor, everything on offer with the mark
// each option carried (green, yellow, red or none), what was taken, and whether that followed a
// suggestion. Marks are drawn as colour (the site's --win, --warn, --loss), never worded.
//
// Each card, shop and grid entry has "asked": true when the player clicked the button on that screen,
// false when the mod only logged the call it would have made (a missing "asked" means true: older mods;
// map entries are always asked). Not-asked screens are listed too, muted with a dashed edge and a dimmed
// icon, and counted apart; the counts and "followed x of y" are about asked screens only. The section
// starts open on desktop and closed on a phone; each floor starts closed: a closed floor shows what was
// taken, an open one everything on offer.
//
// A card, shop or grid entry may carry "call" (run.py, _help_call): the model's suggestion, with "pick"
// (an index into the entry's options, -1 for Skip) and "bars" (1-3). Its confidence is drawn as bars
// right after the suggested option's pill: green at 3 bars (sure), gold at 1-2 (best guess), never worded.
// Entries without a valid call (older mods, map moves) show none.
//
// This is a count of help asked for, not a score. Card (card rewards and choose-a-card events), Shop and Path are tallied apart. A
// run without run.help shows nothing: an older mod, a run uploaded from files, or no calls.

const HELP_STYLE = `
.run-help { margin: 1.25rem 0; }
.run-help h2 { margin: 0 0 0.75rem; }
.run-help-counts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.75rem; margin-bottom: 1rem; max-width: 42rem; }
.run-help-count { background: var(--panel-2); border: 1px solid var(--hairline); border-radius: 8px; padding: 0.7rem 0.9rem; }
.run-help-count b { display: block; font-size: var(--fs-xl); line-height: 1.1; color: var(--gold); font-family: var(--font-head); }
.run-help-count span, .run-help-count small { font-size: var(--fs-sm); color: var(--text-dim); }
.run-help-count small { display: block; }
.run-help-count img { height: 1.1em; width: auto; vertical-align: -0.2em; margin-right: 0.3em; }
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
.run-help-tools { display: flex; justify-content: flex-end; margin-bottom: 0.4rem; }
.run-help-tools .run-tag-btn { margin: 0; }
.run-help-yes { color: var(--win); }
.run-help-no { color: var(--text-dim); }
.run-help-none { color: var(--text-faint); font-style: italic; }
.run-help-unasked-n { display: inline-block; margin-top: 0.25rem; padding: 0 0.45rem; border: 1px dashed var(--text-faint); border-radius: 999px; color: var(--text-faint); }
.run-help-ico { height: 1.1em; width: auto; vertical-align: -0.2em; margin-right: 0.3em; }
.run-help > summary { cursor: pointer; list-style: none; }
.run-help > summary::-webkit-details-marker { display: none; }
.run-help > summary h2 { margin: 0; display: flex; align-items: baseline; gap: 0.5rem; }
.run-help > summary h2::after { content: "+"; margin-left: auto; color: var(--text-dim); }
.run-help[open] > summary h2::after { content: "−"; }
.run-help[open] > summary { margin-bottom: 0.75rem; }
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
.run-help-for { color: var(--text-dim); font-size: var(--fs-sm); }
.run-help-floor-body { padding: 0 0.2rem 0.6rem 4.8em; }
.run-help-entry + .run-help-entry { margin-top: 0.5rem; }
.run-help-entry-top { display: flex; align-items: baseline; gap: 0.5rem; margin-bottom: 0.2rem; }
.run-help-unasked, .run-help-floor-unasked .run-help-floor-n { color: var(--text-dim); }
.run-help-unasked .run-help-ico { opacity: 0.4; }
.run-help-unasked .run-help-opt { border-style: dashed; opacity: 0.7; }
@media (max-width: 640px) { .run-help-floor-body { padding-left: 0.2rem; } }
`;

// The only new visible words (DRAFT): the section title, the two labels and the expand/collapse control.
const HELP_WORDS = { title: "Suggestions", asked: "Asked", notAsked: "Not asked", expandAll: "Expand all", collapseAll: "Collapse all" };
const helpAsked = e => e.asked !== false;

const HELP_KINDS = [[["card", "grid"], "Card"], [["shop"], "Shop"], [["map"], "Path"]];
const HELP_FOR = { card: "Card", grid: "Card", shop: "Shop", map: "Path" };

function helpTally(entries, kinds) {
  const rows = entries.filter(e => kinds.includes(e.kind));
  const asked = rows.filter(helpAsked);
  const judged = asked.filter(e => e.followed != null);
  return { asked: asked.length, notAsked: rows.length - asked.length, judged: judged.length,
    followed: judged.filter(e => e.followed).length };
}

// What a map option is called: its node type from the act's map, and where it sits on the map
// (left, middle, right; "2nd from left" past three) when another option on the same screen has
// the same type.
function helpMapNames(run, entry) {
  const nodes = (run.maps || []).find(m => m.act === entry.act)?.nodes || [];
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

const HELP_MAP_MARKS = [["elites", "green"], ["safe", "green"], ["shop", "yellow"]];

// One option as a pill whose colour is its mark (green / yellow / red / none); bold and filled when taken.
// `bars` (the call's confidence image) sits inside the pill, after the label.
// `card` ({id, upgrade}) makes it open the shared card pop on hover, focus or tap (item-tips.js).
function helpPill(label, mark, taken, card, bars = "") {
  const cls = `run-help-opt-${mark}${taken ? " run-help-opt-taken" : ""}`;
  const pop = card ? ` tabindex="0" ${cardPopAttrs(card.id, card.upgrade)}` : "";
  return `<span class="run-help-opt ${cls}"${pop}>${escapeHtml(label)}${bars}</span>`;
}

// One screen inside a floor: what it was for, everything on offer, and whether the pick followed the
// suggestion. `head` is the short form for the floor's closed line: what it was for and what was taken.
function helpEntryParts(run, entry) {
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const card = entry.kind !== "map";
  let options, name, takenList;
  if (card) {
    name = id => id === "SKIP" ? "Skip" : fmtCardLabel(id);
    options = entry.options.map(o => ({ key: o.id, mark: o.mark || "none", card: { id: o.id, upgrade: o.upgrade || 0 },
      label: name(o.id) + (o.upgrade ? "+" + (o.upgrade > 1 ? o.upgrade : "") : "") }));
    if (entry.skip) options.push({ key: "SKIP", mark: "green", label: "Skip" });
    else if (entry.call?.pick === -1) options.push({ key: "SKIP", mark: "none", label: "Skip" });  // a call of Skip carries no mark
    takenList = entry.taken;
  } else {
    const mapName = helpMapNames(run, entry);
    name = mapName;
    options = entry.options.map(o => ({ key: o, label: mapName(o),
      mark: (HELP_MAP_MARKS.find(([k]) => entry[k] && same(entry[k], o)) || [0, "none"])[1] }));
    takenList = entry.taken ? [entry.taken] : undefined;
  }
  // The call's confidence, drawn inside the pill of the option it suggested (Skip when pick is -1); the other pills get 0 lit.
  const call = entry.kind === "card" || entry.kind === "grid" ? entry.call : null;
  const callKey = call ? (call.pick < 0 ? "SKIP" : entry.options[call.pick]?.id) : null;
  const barsFor = o => {
    if (!call) return "";
    const bars = o.key === callKey ? call.bars : 0;  // every other pill on the screen shows empty bars
    const label = `Confidence ${bars} of 3`;
    return keepBarsHtml(bars === 3 ? "ahead" : "meeting", 3, label, ` title="${label}"`, bars);
  };
  const isTaken = o => (takenList || []).some(t => same(t, o.key));
  const offer = options.map(o => helpPill(o.label, o.mark, isTaken(o), o.card, barsFor(o))).join("");
  let taken;
  if (takenList == null) taken = `<span class="run-help-none">Not recorded</span>`;
  else taken = takenList.map(t => {
    const o = options.find(x => same(x.key, t));
    return helpPill(o ? o.label : name(t), entry.tookRed ? "red" : (o ? o.mark : "none"), true,
      o ? o.card : (card && t !== "SKIP" ? { id: t, upgrade: 0 } : undefined), barsFor(o || { key: t }));
  }).join("");
  const recommended = entry.skip || options.some(o => o.mark === "green" || o.mark === "yellow");
  const asked = helpAsked(entry);
  const followed = !asked ? "" : entry.followed == null
    ? `<span class="run-help-none">${recommended ? "" : "Nothing suggested"}</span>`
    : entry.followed ? `<span class="run-help-yes">Followed</span>` : `<span class="run-help-no">Went another way</span>`;
  const forWhat = HELP_FOR[entry.kind] || "";
  const label = asked ? HELP_WORDS.asked : HELP_WORDS.notAsked;
  const icon = `<img class="run-help-ico" src="/advice_help.png" alt="${label}" title="${label}">`;
  const cls = asked ? "" : " run-help-unasked";
  return {
    asked,
    head: `<span class="run-help-head-item${cls}">${icon}<span class="run-help-for">${forWhat}</span>${taken}</span>`,
    body: `<div class="run-help-entry${cls}"><div class="run-help-entry-top">${icon}<span class="run-help-for">${forWhat}</span>${followed}</div>
      <div class="run-help-offer">${offer}</div></div>`,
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
const HELP_DRAWN = ["card", "shop", "grid", "map"];
const helpDrawn = run => (run.help || []).filter(e => HELP_DRAWN.includes(e.kind));

function helpPanelHtml(run) {
  const entries = helpDrawn(run);
  const counts = HELP_KINDS.map(([kind, label]) => {
    const t = helpTally(entries, kind);
    return `<div class="run-help-count"><span><img src="/advice_help.png" alt="">${label}</span><b>${t.asked}</b>
      <small>${t.judged ? `followed ${t.followed} of ${t.judged}` : "&nbsp;"}</small>
      ${t.notAsked ? `<small><span class="run-help-unasked-n">${HELP_WORDS.notAsked} ${t.notAsked}</span></small>` : ""}</div>`;
  }).join("");
  const floors = [];
  for (const e of entries) {
    const last = floors[floors.length - 1];
    if (last && last.floor === e.floor) last.entries.push(e);
    else floors.push({ floor: e.floor, entries: [e] });
  }
  const asked = entries.filter(helpAsked).length;
  return `<details class="run-help chart-box"${isPhone() ? "" : " open"}><summary><h2>${HELP_WORDS.title}
      <span class="deck-group-count">${asked}${asked < entries.length ? ` · ${HELP_WORDS.notAsked} ${entries.length - asked}` : ""}</span></h2></summary>
    <div class="run-help-counts">${counts}</div>
    <div class="run-help-tools"><button type="button" class="run-tag run-tag-btn" data-help-toggle aria-expanded="false">${HELP_WORDS.expandAll}</button></div>
    <div class="run-help-floors">${floors.map(f => helpFloorHtml(run, f.floor, f.entries)).join("")}</div></details>`;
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
function helpWireToggle(host) {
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
