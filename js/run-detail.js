// =========================================================================
// Run Detail page
// =========================================================================

// A scroll dismisses an explicitly reopened boon tooltip, just as it dismisses
// the other CSS tooltips. Do not clear the page-wide hover suppression here.
window.addEventListener("scroll", () => {
  document.querySelectorAll("#detail-run-header .run-boon-wrap.boon-reopened")
    .forEach(wrap => wrap.classList.remove("boon-reopened"));
}, { passive: true });

const NODE_ICONS = {
  monster:   "⚔",
  elite:     "💀",
  boss:      "👑",
  rest_site: "🔥",
  shop:      "🛒",
  treasure:  "📦",
  unknown:   "❓",
  ancient:   "🗿",
  event:     "❕",
};

// key is what's looked up in DATA.nodeIcons (a node type, or for bosses an
// encounter id like "ENCOUNTER.QUEEN_BOSS"); fallbackType is the plain node
// type used for the emoji/alt-text fallback when no icon URL is found.
function nodeIconHtml(key, size = 18, fallbackType = key) {
  const src = DATA.nodeIcons && DATA.nodeIcons[key];
  if (src) return `<img loading="lazy" class="node-icon-img" src="${src}" width="${size}" height="${size}" alt="${fallbackType}">`;
  return `<span class="node-icon-emoji">${NODE_ICONS[fallbackType] || "❓"}</span>`;
}

// A resolved "?" room's `enc` field says what it turned out to be, except
// when it was a shop or treasure — both leave enc empty, so infer from the
// node's own fields instead. Returns a key into DATA.nodeIcons.
function unknownNodeIconKey(node) {
  const enc = node.enc || "";
  if (enc.startsWith("EVENT.")) return "event";           // a "?" event
  if (/_ELITE$/.test(enc)) return "unknown_elite";         // a "?" elite fight
  if (enc) return "unknown";                               // a "?" normal/weak fight
  // Empty enc: shop or treasure, undistinguished in the save. A shop's own
  // fields (for-sale lists, purchases) win even when relicsRewarded is also
  // set — in the test data, all 27 nodes with both were a shop's for-sale
  // list alongside a bonus relic reward, not a treasure room, so shop wins.
  const isShop = (node.cardsBought && node.cardsBought.length) ||
                 (node.relicsBought && node.relicsBought.length) ||
                 (node.potionsBought && node.potionsBought.length) ||
                 (node.potionsUntold && node.potionsUntold.length) ||
                 (node.relicsForSale && node.relicsForSale.length) ||
                 (node.potionsForSale && node.potionsForSale.length);
  // The game's "?" variants, not the plain shop/treasure icons, so the
  // timeline still shows it was a "?" room.
  if (isShop) return "unknown_shop";
  if (node.relicsRewarded && node.relicsRewarded.length) return "unknown_treasure";
  return "unknown"; // no signal either way — keep the generic "?" icon
}

const ACT_LABELS = { 1: "Act 1", 2: "Act 2", 3: "Act 3" };

// The floor-map icon for a node, as a key into DATA.nodeIcons. Boss nodes show
// the specific boss's portrait (keyed by encounter id) when one exists, falling
// back to the generic crown; Ancient nodes work the same way, falling back to
// the generic Ancient icon; "?" rooms pick theirs from how they resolved (see
// unknownNodeIconKey). Shared by the timeline cards and the chart markers, so
// the two can't disagree about what a node was.
function nodeIconKey(node) {
  if (node.type === "boss" && node.enc) return node.enc;
  if (node.type === "ancient") {
    return (node.enc && DATA.nodeIcons && DATA.nodeIcons[node.enc]) ? node.enc : "ancient";
  }
  if (node.type === "unknown") return unknownNodeIconKey(node);
  return node.type;
}

// ---- Filter state ----

let detailSelectedTs  = null;
let detailHpChart     = null;
// The run on show: this profile's own, or a partner's copy of it (see showRunCopy).
let detailShownRun    = null;
let detailBannerTs    = null;  // the run whose banner is on show, so a new pick can play its entrance
// True while that is a partner's copy: what compares against this profile's own runs is left off.
let detailForeign     = false;

// Run list sort, set by clicking a column header (like the seeds table).
// Ties fall back to newest first.
let detailSortCol = "date";
// Tags picked above the run list (see runTags); a run shows when it has all of them.
const detailTags = new Set();
// Players picked under "Played with" (profile slugs); a run shows when all of them have a
// copy of it linked to this one (run.coop, from boot.js).
const detailPartners = new Set();
// Acts picked under "Act reached"; a run shows when it reached every picked act.
const detailActs = new Set();
const DETAIL_RUNS_PER_PAGE = 100;
const detailRunPagination = document.getElementById("detail-run-pagination");
const detailRunsPrevious = document.getElementById("detail-runs-previous");
const detailRunsNext = document.getElementById("detail-runs-next");
const detailRunsPage = document.getElementById("detail-runs-page");
detailRunsPrevious.addEventListener("click", () => renderDetailRunList(-1));
detailRunsNext.addEventListener("click", () => renderDetailRunList(1));

// A picked tag is an archetype (runTags), or a synergy from Overview's table
// ("synergy:<char>:<name>", see openSynergyRuns), which matches the runs that table counts.
const synergyTag = (char, name) => `synergy:${char}:${name}`;
const parseSynergyTag = t => t.startsWith("synergy:") ? { char: t.split(":")[1], name: t.split(":").slice(2).join(":") } : null;
const tagLabel = t => { const s = parseSynergyTag(t); return s ? `${s.name} synergy` : t; };
function runHasTag(run, t) {
  const s = parseSynergyTag(t);
  if (!s) return runTags(run).includes(t);
  return run.char === s.char && typeof run.won === "boolean" && runSynergies(run).has(s.name);
}
const runHasDetailTags = run => [...detailTags].every(t => runHasTag(run, t));

function matchesDetailAct(run) {
  return [...detailActs].every(act => (run.timeline || []).some(node => node.act === act));
}
let detailSortAsc = false;
const DETAIL_SORT_FNS = {
  char:  (a, b) => fmtCharName(a.char).localeCompare(fmtCharName(b.char)),
  asc:   (a, b) => a.asc - b.asc,
  players: (a, b) => (a.mp ? (a.party?.length || 2) : 1) - (b.mp ? (b.party?.length || 2) : 1),
  won:   (a, b) => a.won - b.won,
  floor: (a, b) => a.floor - b.floor,
  read:  (a, b) => runReadingRank(a) - runReadingRank(b),
  date:  (a, b) => a.ts - b.ts,
};

function getDetailRuns() {
  const fn = DETAIL_SORT_FNS[detailSortCol];
  return filterRuns().filter(matchesDetailAct)
    .sort((a, b) => (detailSortAsc ? fn(a, b) : fn(b, a)) || b.ts - a.ts);
}

// "Modded" tag for a run the game mod reported loaded mods for (run.mods, from
// run.py's _loaded_mods), with the list on hover. A run uploaded from files
// says nothing about mods, so a run without the tag isn't known to be
// unmodded. The ids and versions are cut down to plain characters by the
// parser, which is what makes them safe to drop into data-tip here.
// The run list doesn't show it; the Mods filter and this header do.
function moddedTagHtml(run, focusable = false) {
  const mods = run.mods || [];
  if (mods.length === 0) return "";
  const lines = mods.map(m => `${m.id}${m.version ? ` ${m.version}` : ""}${m.gameplay ? " (changes gameplay)" : ""}`);
  return `<span class="run-modded-tag" data-tip="${["Mods loaded:", ...lines].join("\n")}"${focusable ? ` tabindex="0"` : ""}>Modded</span>`;
}

// A run from a game that loaded a mod that can play for the player (runIsAssisted, js/update.js).
// Shown on the profile that owns the run only; the server keeps it off every site-wide figure.
const ASSISTED_TAG_LABEL = "Play-assisting mod detected";
const ASSISTED_RUN_NOTE = "A mod that can play for you was loaded, so this run stays on this profile and is left out of site-wide stats.";
const ASSISTED_ICON = `<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><circle cx="8" cy="8" r="6.6"/><path d="M8 7.2v4M8 4.6v.1"/></svg>`;
// The popup names the mods, one "id version" a line. A run flagged without a stored mod list has no
// names, so its header tag is plain text. The run list shows the icon alone so rows don't wrap; the
// label leads its popup.
function assistedTagHtml(run, { compact = false, focusable = false } = {}) {
  if (!runIsAssisted(run)) return "";
  const label = escapeHtml(ASSISTED_TAG_LABEL);
  const names = assistedMods(run).map(m => escapeHtml(typeof m === "string" ? m : `${m.id}${m.version ? ` ${m.version}` : ""}`));
  const tip = [label, ...names].join("\n");
  if (compact) return `<span class="run-assisted-mark" data-tip="${tip}" aria-label="${tip}" role="img">${ASSISTED_ICON}</span>`;
  const popup = names.length ? ` data-tip="${names.join("\n")}" aria-label="${tip}"${focusable ? ` tabindex="0"` : ""}` : "";
  return `<span class="run-assisted-tag"${popup}>${ASSISTED_ICON}<span class="run-assisted-label">${label}</span></span>`;
}
const assistedNoteHtml = run => runIsAssisted(run) ? `<p class="rh-assisted-note">${escapeHtml(ASSISTED_RUN_NOTE)}</p>` : "";

// "Custom" on a run set up with the custom run screen, its rule changes (the game's
// modifiers, "MODIFIER.SEALED_DECK" and so on) in the hover text. Custom runs stay out of
// the site-wide stats, since the changes make them unlike a normal run.
function customTagHtml(run, focusable = false) {
  if (run.mode !== "custom") return "";
  const names = (run.modifiers || []).map(id => titleCaseId(id.replace(/^MODIFIER\./, "")));
  const tip = names.length ? ["Custom run:", ...names].join("\n") : "Custom run, no modifiers";
  return `<span class="run-custom-tag" data-tip="${tip}"${focusable ? ` tabindex="0"` : ""}>Custom</span>`;
}

// The other modes with rules of their own get a tag too: Daily and Blitz plainly, Dread (the
// game's pinnacle, past A10) in its own colours so an attempt stands out. The run header shows
// it; the run list leaves it out, to keep its columns narrow.
function modeTagHtml(run) {
  if (run.mode === "daily") return `<span class="run-mode-tag">Daily</span>`;
  if (run.mode === "blitz") return `<span class="run-mode-tag">Blitz</span>`;
  if (run.mode === "dread") return `<span class="run-mode-tag run-dread-tag">Dread</span>`;
  return "";
}

// Keeps the address bar on the run being shown (#detail/<ts>, see
// parsePageHash), so it can be copied or reloaded. Only once the hash is
// already Run Detail's: showPage() sets it on the way in, and replacing it
// before then would overwrite the previous tab's history entry.
function syncRunHash() {
  if (parsePageHash().page !== "detail") return;
  const hash = "#" + pageHash("detail");
  if (location.hash !== hash) history.replaceState(null, "", hash);
  // Each run shown counts as a view of it (site/boot.js); a repeat is dropped there.
  if (window.noteView) noteView("detail", detailSelectedTs);
}

// The header's "Copy link" button: this page's own address with the run in
// the hash, which openRunLink() turns back into this run for whoever opens it.
function copyRunLink(ts, btn) {
  const url = new URL(location.href);
  url.searchParams.delete("test");   // the test mark (site/boot.js) is not passed on
  url.hash = runDetailHash(ts);
  navigator.clipboard.writeText(url.href).then(() => {
    if (btn.classList.contains("run-copy-link-icon")) {
      btn.classList.add("copied");
      setTimeout(() => btn.classList.remove("copied"), 1200);
      return;
    }
    btn.textContent = "Copied!";
    setTimeout(() => { btn.textContent = "Copy link"; }, 1200);
  });
}

// ---- Co-op party ----

// A co-op run's party, slot by slot: each character, and who played it where the site knows.
// run.coop (see boot.js's attachCoopLinks) names this profile's own slot and each partner whose
// copy of the game is on the site. Party damage also allows a roster without linked copies.
function coopParty(run) {
  if (!run.mp || (!run.coop && !hasRecordedParty(run))) return null;
  const party = run.party || [];
  const owner = DATA.profile || {};
  const counts = new Map();
  return party.map((char, i) => {
    const number = (counts.get(char) || 0) + 1;
    counts.set(char, number);
    const label = fmtCharName(char) + (party.indexOf(char) === party.lastIndexOf(char) ? "" : ` ${number}`);
    if (i === (run.coop?.i ?? run.partySlot)) return { char, label, name: owner.name || "", self: true };
    const w = run.coop?.with.find(p => p.i === i);
    return w ? { char, label, name: w.name, slug: w.slug, ts: w.ts }
      : { char, label: `${fmtCharName(char)} · Slot ${i + 1}` };
  });
}

// The address of a partner's copy of a run, on their profile.
const coopRunHref = p => `/u/${encodeURIComponent(p.slug)}#detail/${p.ts}`;

// Which copy of a multiplayer run Run Detail shows: "" for this profile's own, a partner's slug for
// theirs, "all" for the whole party side by side. It belongs to one run: picking another goes back
// to the profile's own copy. In the address as #detail/<ts>/<slug or all> (see parsePageHash).
let detailView = { ts: null, who: "" };
const partyViewOf = ts => detailView.ts === ts ? detailView.who : "";
const defaultPartyView = run => run?.mp && (run.coop?.with.length || hasRecordedParty(run)) ? "all" : "";
function runDetailHash(ts) {
  const run = DATA.runsData.find(r => r.ts === ts);
  const view = detailView.ts === ts ? detailView.who || (defaultPartyView(run) && "self") : "";
  return `detail/${ts}${view ? "/" + view : ""}`;
}

// A partner's copy of a run, from their profile: their summary names the month it is in. A month
// file can be rewritten while its run list stays the same, so it is read with fetchMonth (site/boot.js),
// which downloads it only when it changed. Null when it can't be had; a failure
// isn't kept, so the next click tries again.
const partnerDocs = new Map(), partnerCopies = new Map();
function loadPartnerCopy(slug, ts) {
  const key = `${slug}/${ts}`;
  if (!partnerCopies.has(key)) partnerCopies.set(key, (async () => {
    const base = `/users/${encodeURIComponent(slug)}`;
    if (!partnerDocs.has(slug)) partnerDocs.set(slug, fetch(`${base}.json.gz`, { cache: "no-cache" }).then(r => r.ok ? r.json() : null));
    const doc = await partnerDocs.get(slug);
    if (!doc) return null;
    if (!doc.months) return (doc.runs || []).find(r => r.ts === ts) || null;
    const month = Object.keys(doc.months).find(m => (doc.months[m] || []).includes(ts));
    if (!month) return null;
    const resp = await fetchMonth(`${base}/${month}.json.gz`);
    return resp.ok ? ((await resp.json()).runs || []).find(r => r.ts === ts) || null : null;
  })().catch(() => null).then(run => {
    if (!run) { partnerCopies.delete(key); partnerDocs.delete(slug); }
    return run;
  }));
  return partnerCopies.get(key);
}

// The header's Party line: every slot's head, with the player's name where it is known (the
// character's name otherwise). The profile's own slot and each partner's are tabs that show that
// player's copy of the run here, and "Everyone" shows the party side by side; the partner on show
// also gets a link to the run on their own profile. `note` says when a copy couldn't be loaded.
function partyLineHtml(run, who = "", note = "") {
  const party = coopParty(run);
  if (!party) return "";
  const tab = (key, inner, tip, cls = "") =>
    `<button type="button" class="party-member party-tab${cls}" data-who="${escapeHtml(key)}" aria-pressed="${who === key}" data-tip="${escapeHtml(tip)}">${inner}</button>`;
  const slots = party.map(p => {
    if (!p.self && !p.slug) return `<span class="party-member party-none">${charIconHtml(p.char)}<span>${escapeHtml(p.label)}</span></span>`;
    const inner = `${charIconHtml(p.char)}<span class="party-name">${escapeHtml(p.name || p.label)}</span>`;
    const tip = `${fmtCharName(p.char)}${p.name ? `: ${p.name}` : ""}`;
    if (p.self) return tab("", inner, tip);
    const open = `Open on ${p.name}'s profile`;
    return tab(p.slug, inner, `${tip}'s copy of this run`) + (who === p.slug
      ? `<a class="party-profile-link" href="${coopRunHref(p)}" data-tip="${escapeHtml(open)}" aria-label="${escapeHtml(open)}">` +
        `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg></a>`
      : "");
  }).join("");
  return `<div class="detail-run-party" role="group" aria-label="Party"><span class="party-label">Party</span>${slots}` +
    `${note ? `<span class="party-note" role="status">${escapeHtml(note)}</span>` : ""}</div>`;
}

// The charts' toggle: just the profile's own player, or every player on the same charts.
function partyToggleHtml(owner) {
  const party = partyRoster(owner);
  if (!party.length) return "";
  const who = partyViewOf(owner.ts);
  const button = (id, label) => `<button type="button" data-who="${escapeHtml(id)}" aria-pressed="${who === id}">${label}</button>`;
  return button("all", "Everyone") + party.filter(p => p.self || p.slug)
    .map(p => button(p.slug || "", `<span class="party-color-key" style="--player-color:${p.color}" aria-hidden="true"></span>` +
      charIconHtml(p.char) + `<span class="party-name">${escapeHtml(p.label)}</span>`)).join("");
}

document.addEventListener("click", e => {
  const t = e.target.closest("#detail-party-toggle button");
  if (t) {
    const owner = DATA.runsData.find(r => r.ts === detailSelectedTs);
    if (!owner || t.dataset.who === partyViewOf(owner.ts)) return;
    t.parentElement.querySelectorAll("button").forEach(button =>
      button.setAttribute("aria-pressed", String(button === t)));
    detailView = { ts: owner.ts, who: t.dataset.who };
    syncRunHash();
    renderDetailRun(owner);
    return;
  }
  const b = e.target.closest("#detail-run-header .party-tab");
  if (!b) return;
  const owner = DATA.runsData.find(r => r.ts === detailSelectedTs);
  if (!owner || b.dataset.who === partyViewOf(owner.ts)) return;
  detailView = { ts: owner.ts, who: b.dataset.who };
  syncRunHash();
  renderDetailRun(owner);
});

// Everyone this profile has linked co-op runs with, most runs together first, as toggles
// behind the "Played with" line. A picked player stays listed even when no run left has them.
function renderDetailPartnerFilter(runs) {
  const box = document.getElementById("detail-partner-filter");
  if (!box) return;
  const counts = {}, names = {};
  const all = DATA.runsData.filter(r => r.coop);
  all.forEach(r => r.coop.with.forEach(w => { names[w.slug] = w.name; }));
  runs.forEach(r => (r.coop ? r.coop.with : []).forEach(w => { counts[w.slug] = (counts[w.slug] || 0) + 1; }));
  const slugs = [...new Set([...Object.keys(counts), ...[...detailPartners].filter(s => names[s])])]
    .sort((a, b) => (counts[b] || 0) - (counts[a] || 0) || names[a].localeCompare(names[b]));
  box.style.display = all.length ? "" : "none";
  box.querySelector(".tag-filter-text").textContent = detailPartners.size
    ? [...detailPartners].map(s => names[s] || s).join(" + ") : "Anyone";
  box.querySelector(".tag-filter-clear").hidden = detailPartners.size === 0;
  const chips = box.querySelector(".tag-filter-chips");
  chips.innerHTML = slugs.length
    ? `<div class="tag-filter-tags">` + slugs.map(s => `<button type="button" class="run-tag run-tag-btn" aria-pressed="${detailPartners.has(s)}" data-slug="${escapeHtml(s)}">${escapeHtml(names[s])} <span class="run-tag-n">${counts[s] || 0}</span></button>`).join("") + `</div>`
    : `<span class="partner-filter-none">No linked multiplayer runs match the other filters.</span>`;
  chips.querySelectorAll(".run-tag-btn").forEach(btn => btn.addEventListener("click", () => {
    const s = btn.dataset.slug;
    if (detailPartners.has(s)) detailPartners.delete(s); else detailPartners.add(s);
    renderDetailRunList();
  }));
}

document.querySelector("#detail-partner-filter .tag-filter-summary")?.addEventListener("click", e => {
  const open = document.getElementById("detail-partner-filter").classList.toggle("expanded");
  e.currentTarget.setAttribute("aria-expanded", String(open));
});

document.querySelector("#detail-partner-filter .tag-filter-clear")?.addEventListener("click", () => {
  detailPartners.clear();
  renderDetailRunList();
});

// The acts as toggles behind the "Act reached" line, counted over the runs the other filters leave.
function renderDetailActFilter(runs) {
  const box = document.getElementById("detail-act-filter");
  box.querySelector(".tag-filter-text").textContent = detailActs.size
    ? [...detailActs].sort().map(a => `Act ${a}`).join(" + ") : "Any act";
  box.querySelector(".tag-filter-clear").hidden = detailActs.size === 0;
  // Every run reaches Act 1, so only the later acts are offered.
  box.querySelector(".tag-filter-chips").innerHTML = `<div class="tag-filter-tags">` + [2, 3].map(a =>
    `<button type="button" class="run-tag run-tag-btn" aria-pressed="${detailActs.has(a)}" data-act="${a}">Act ${a} <span class="run-tag-n">${runs.filter(r => (r.timeline || []).some(n => n.act === a)).length}</span></button>`).join("") + `</div>`;
  box.querySelectorAll(".run-tag-btn").forEach(btn => btn.addEventListener("click", () => {
    const a = Number(btn.dataset.act);
    if (detailActs.has(a)) detailActs.delete(a); else detailActs.add(a);
    renderDetailRunList();
  }));
}

document.querySelector("#detail-act-filter .tag-filter-summary")?.addEventListener("click", e => {
  const open = document.getElementById("detail-act-filter").classList.toggle("expanded");
  e.currentTarget.setAttribute("aria-expanded", String(open));
});

document.querySelector("#detail-act-filter .tag-filter-clear")?.addEventListener("click", () => {
  detailActs.clear();
  renderDetailRunList();
});

const playedWithAll = run => !detailPartners.size
  || (run.coop && [...detailPartners].every(s => run.coop.with.some(w => w.slug === s)));

// ---- Repeat attempts on a seed ----

// Every run on this profile by seed, oldest first, so a seed played more than once (a group
// replaying a co-op seed, a custom seed retried) can number its attempts. Counted over all the
// profile's runs, not the filtered list, so a run's number doesn't change with the filters.
const SEED_RUNS = (() => {
  const by = {};
  DATA.runsData.forEach(r => { if (r.seed) (by[r.seed] = by[r.seed] || []).push(r); });
  Object.values(by).forEach(list => list.sort((a, b) => a.ts - b.ts));
  return by;
})();

// {n, of, runs} for a run on a seed this profile played more than once, else null.
function seedAttempt(run) {
  const runs = run.seed && SEED_RUNS[run.seed];
  if (!runs || runs.length < 2) return null;
  return { n: runs.indexOf(run) + 1, of: runs.length, runs };
}

const ordinal = n => n + ([, "st", "nd", "rd"][(n % 100 >> 3 ^ 1) && n % 10] || "th");
const localDay = ts => new Date(ts * 1000).toDateString();
// "8:41p": a start time short enough for the run list's date column.
const fmtShortTime = ts => new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })
  .replace(/\s?([AaPp])\.?[Mm]\.?$/, (_, x) => x.toLowerCase());

// Whether another attempt on the run's seed started the same day, so the date can't tell them apart.
function sharesStartDay(run) {
  const att = seedAttempt(run);
  return Boolean(att && att.runs.some(r => r !== run && localDay(r.ts) === localDay(run.ts)));
}

// The run list's date cell: the date, or for a seed's attempts started on the same day, the
// start time (the date is the same, so it can't tell them apart).
function runDateCellHtml(run, fmtDate) {
  if (!sharesStartDay(run)) return fmtDate(run.ts).replace(/\/\d+$/, `<span class="detail-run-year">$&</span>`);
  const full = new Date(run.ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  return `<span data-tip="${escapeHtml(full)}">${fmtShortTime(run.ts)}</span>`;
}

// The attempt's number, by the character in the run list (the first column takes what it
// needs; the date column has no room to spare).
function seedTryHtml(run) {
  const att = seedAttempt(run);
  return att ? `<span class="seed-try" data-tip="${ordinal(att.n)} of ${fmtInt(att.of)} runs on this seed">#${att.n}</span>` : "";
}


// The run header's "Attempt 2 of 3", the other attempts as links to them.
function attemptLineHtml(run) {
  const att = seedAttempt(run);
  if (!att) return "";
  const others = att.runs.map((r, i) => r === run
    ? `<span class="rh-attempt-here" aria-current="true">#${i + 1}</span>`
    : `<a class="rh-attempt-link" href="#detail/${r.ts}" data-tip="${escapeHtml(`${new Date(r.ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}: ${r.won ? "Victory" : "Defeat"}${r.floor != null ? `, floor ${r.floor}` : ""}`)}">#${i + 1}</a>`).join("");
  return `<span class="rh-attempts"><span class="rh-seed-label">Attempt</span>${att.n} of ${att.of}<span class="rh-attempt-links">${others}</span></span>`;
}

// ---- Run list ----

// The tags of the runs the other filters leave, most used first, as toggles
// behind the "Tags" line.
// A picked tag stays listed even when no run left has it, so it can be unpicked.
function renderDetailTagFilter(runs) {
  const box = document.getElementById("detail-tag-filter");
  // Archetypes belong to a character, so the chips are grouped under their character (the
  // roster's order), each group's chips most used first. counts[char][tag] counts that
  // character's runs; a picked tag stays listed under every character that has it.
  const counts = {};
  runs.forEach(r => runTags(r).forEach(t => {
    const byTag = counts[r.char] = counts[r.char] || {};
    byTag[t] = (byTag[t] || 0) + 1;
  }));
  const roster = [...DATA.characters, ...Object.keys(counts).filter(c => !DATA.characters.includes(c))];
  const groups = roster.map(char => {
    const known = Object.keys((DATA.archetypes && DATA.archetypes[char]) || {});
    const byTag = counts[char] || {};
    const synergies = [...detailTags].filter(t => parseSynergyTag(t)?.char === char);
    synergies.forEach(t => { byTag[t] = runs.filter(r => runHasTag(r, t)).length; });
    const tags = [...new Set([...synergies, ...Object.keys(byTag), ...known.filter(t => detailTags.has(t))])]
      .sort((a, b) => (byTag[b] || 0) - (byTag[a] || 0) || a.localeCompare(b));
    return { char, byTag, tags };
  }).filter(g => g.tags.length);
  box.style.display = groups.length ? "" : "none";
  box.querySelector(".tag-filter-text").textContent = detailTags.size ? [...detailTags].map(tagLabel).join(" + ") : "All";
  box.querySelector(".tag-filter-clear").hidden = detailTags.size === 0;
  const chips = box.querySelector(".tag-filter-chips");
  chips.innerHTML = groups.map(g => `<div class="tag-filter-group"><span class="tag-filter-char">${charLabelHtml(g.char)}</span>`
    + `<div class="tag-filter-tags">`
    + g.tags.map(t => `<button type="button" class="run-tag run-tag-btn" aria-pressed="${detailTags.has(t)}" data-tag="${escapeHtml(t)}">${escapeHtml(tagLabel(t))} <span class="run-tag-n">${g.byTag[t] || 0}</span></button>`).join("")
    + `</div></div>`).join("");
  chips.querySelectorAll(".run-tag-btn").forEach(btn => btn.addEventListener("click", () => {
    const t = btn.dataset.tag;
    if (detailTags.has(t)) detailTags.delete(t); else detailTags.add(t);
    renderDetailRunList();
  }));
}

// The chips fold behind a one-line "Tags" toggle (closed to start), which
// names the picked tags so a narrowed list still says why.
document.querySelector("#detail-tag-filter .tag-filter-summary")?.addEventListener("click", e => {
  const open = document.getElementById("detail-tag-filter").classList.toggle("expanded");
  e.currentTarget.setAttribute("aria-expanded", String(open));
});

document.querySelector("#detail-tag-filter .tag-filter-clear")?.addEventListener("click", () => {
  detailTags.clear();
  renderDetailRunList();
});

// The runs the list holds: the shared filters, then the list's own.
function detailListRuns() {
  return getDetailRuns().filter(r => runHasDetailTags(r) && playedWithAll(r));
}

function clearDetailListFilters() {
  detailTags.clear();
  detailPartners.clear();
  detailActs.clear();
}

// The list's own filters as pills in the filter bar (activeFilterPills, js/page-nav.js).
function detailListPills() {
  const names = {};
  DATA.runsData.forEach(r => r.coop?.with.forEach(w => { names[w.slug] = w.name; }));
  return [
    [detailTags, [...detailTags].map(tagLabel), "archetypes"],
    [detailPartners, [...detailPartners].map(s => names[s] || s), "players"],
    [detailActs, [...detailActs].sort().map(a => `Act ${a}`), "acts"],
  ].filter(([set]) => set.size).map(([set, labels, plural]) => ({ label: pillNames(labels, plural), remove: () => set.clear() }));
}

// The run list's short date; the phone's run line uses it too.
const fmtListDate = ts => { const d = new Date(ts * 1000); return `${d.getMonth()+1}/${d.getDate()}/${String(d.getFullYear()).slice(-2)}`; };

// The line over the Jump to bar naming the open run (phones only, by CSS), built from what its row in
// the list shows so the two agree. It always has the date, with the start time after it when the row
// shows only that.
function renderDetailRunLine(run) {
  document.getElementById("detail-run-line").innerHTML =
    `<b>${escapeHtml(fmtCharName(run.char))} ${ascHtml(runAsc(run), "detail-run-dread", true)}</b> ` +
    `<span style="color:${run.won ? COLORS.win : COLORS.lossText}">${run.won ? "Win" : "Loss"}</span>` +
    ` · ${run.floor != null ? `F${escapeHtml(String(run.floor))}` : "—"} · ${fmtListDate(run.ts)}${sharesStartDay(run) ? ` ${fmtShortTime(run.ts)}` : ""}`;
}

// True while the list is empty, so a run still loading (its build data) is not drawn over an empty list.
let detailListEmpty = false;

function renderDetailRunList(pageStep = 0) {
  const filtered = getDetailRuns();
  renderDetailActFilter(filterRuns());
  renderDetailTagFilter(filtered);
  renderDetailPartnerFilter(filtered.filter(runHasDetailTags));
  const runs = filtered.filter(r => runHasDetailTags(r) && playedWithAll(r));
  const container = document.getElementById("detail-run-list");
  detailRunPagination.hidden = runs.length <= DETAIL_RUNS_PER_PAGE;
  detailListEmpty = !runs.length;
  updateFilterSummary(currentPage === "detail" ? runs.length : undefined);

  if (detailListEmpty) {
    container.innerHTML = `<div style="color:var(--text-dim);padding:1rem;font-size:var(--fs-sm)">No runs match the current filters. ${emptyClearButtonHtml("detail")}</div>`;
    // The open run is one the filters hide: put it and its Jump to bar away until the list has runs again.
    detailRenderToken++;
    if (waitingDraw?.page === "detail") { endWaitingDraw(); pageDirty.detail = false; }
    releaseRunArea();
    cancelRunQueue();
    beginDraw("detail")();   // the empty list is all there is to draw, whatever run was still loading
    document.getElementById("detail-content").style.display = "none";
    document.getElementById("detail-placeholder").style.display = "none";
    return;
  }

  const selectedIndex = Math.max(0, runs.findIndex(r => r.ts === detailSelectedTs));
  const pageCount = Math.ceil(runs.length / DETAIL_RUNS_PER_PAGE);
  const page = Math.max(0, Math.min(pageCount - 1, Math.floor(selectedIndex / DETAIL_RUNS_PER_PAGE) + pageStep));
  const firstIndex = page * DETAIL_RUNS_PER_PAGE;
  const selected = runs[pageStep ? firstIndex : selectedIndex];
  detailSelectedTs = selected.ts;
  detailRunsPrevious.disabled = page === 0;
  detailRunsNext.disabled = page === pageCount - 1;
  detailRunsPage.textContent = `${firstIndex + 1}–${Math.min(firstIndex + DETAIL_RUNS_PER_PAGE, runs.length)} of ${runs.length}`;

  // A first click sorts A-Z for characters and high-to-low (wins first,
  // newest first) for the rest; a second click flips it.
  const sortHead = (col, label, tip) => {
    const on = col === detailSortCol;
    const dir = on ? (detailSortAsc ? " asc" : " desc") : "";
    return `<span class="detail-run-${col} detail-run-sort${dir}" data-col="${col}" tabindex="0" role="button"${tip ? ` data-tip="${tip}"` : ""}><span>${label}</span></span>`;
  };
  container.innerHTML = `<div class="detail-run-header-row">
    ${sortHead("char", "Char")}
    ${sortHead("asc", "Asc")}
    ${sortHead("players", "Party", "Who was in the run: solo, or a party of two to four. Sorting puts solo first.")}
    ${sortHead("won", "W/L")}
    ${sortHead("floor", "Floor")}
    ${sortHead("read", "+/–", `${keepTipBars("ahead", 4, "Hype")} Hype, ${keepTipBars("meeting", 4, "Mid")} Mid or ${keepTipBars("behind", 4, "Rough")} Rough against the average win on this run's fights.\n${keepTipBars("op", 4, "OP")} OP: Acts ${KEEP_OP_ACTS.join(" and ")} each rated Hype on their own.`)}
    ${sortHead("date", "Date")}
  </div><div class="detail-run-rows" role="listbox" aria-label="Runs">` + runs.slice(firstIndex, firstIndex + DETAIL_RUNS_PER_PAGE).map(run => {
    const won    = run.won;
    const active = run.ts === detailSelectedTs;
    // A multiplayer run names its party's characters, so show their heads; a solo run is one head.
    const party = run.mp ? (run.party || []) : [run.char];
    const named = coopParty(run);
    const partyLabel = run.mp ? (party.length ? `Party: ${(named || party.map(char => ({ char }))).map(p => (p.label || fmtCharName(p.char)) + (p.name ? ` (${p.name})` : "")).join(", ")}` : "Multiplayer") : `Solo: ${fmtCharName(run.char)}`;
    const partyHtml = party.length ? party.slice(0, 4).map(c => charIconHtml(c)).join("") : (run.mp ? "Multi" : "Solo");
    return `<div class="detail-run-item${active ? " active" : ""}" data-ts="${run.ts}" role="option" aria-selected="${active}" tabindex="${active ? 0 : -1}">
      <span class="detail-run-char">${charLabelHtml(run.char)}${seedTryHtml(run)}${assistedTagHtml(run, { compact: true })}</span>
      <span class="detail-run-asc" style="color:var(--text-dim)">${ascHtml(runAsc(run), "detail-run-dread", true)}</span>
      <span class="detail-run-players" title="${escapeHtml(partyLabel)}" aria-label="${escapeHtml(partyLabel)}">${partyHtml}</span>
      <span class="detail-run-won" style="color:${won ? COLORS.win : COLORS.lossText}">${won ? "W" : "L"}</span>
      <span class="detail-run-floor" style="color:var(--text-dim)">${run.floor != null ? `F${run.floor}` : "—"}</span>
      <span class="detail-run-read">${runReadingHtml(run, { short: true })}</span>
      <span class="detail-run-date" style="color:var(--text-dim)">${runDateCellHtml(run, fmtListDate)}</span>
    </div>`;
  }).join("") + `</div>`;

  container.querySelectorAll(".detail-run-sort").forEach(el => {
    el.addEventListener("click", () => {
      if (detailSortCol === el.dataset.col) detailSortAsc = !detailSortAsc;
      else { detailSortCol = el.dataset.col; detailSortAsc = detailSortCol === "char"; }
      renderDetailRunList();
    });
    bindEnterSpace(el);
  });

  container.querySelectorAll(".detail-run-item").forEach(el => {
    el.addEventListener("click", () => {
      const ts = +el.dataset.ts;
      const run = DATA.runsData.find(r => r.ts === ts);
      if (!run) return;
      document.getElementById("detail-jump-notice").hidden = true;
      detailSelectedTs = ts;
      syncRunHash();
      // On a phone the list is a short scroller far above the run: bring the run area up at the tap, and its
      // header once it is drawn.
      const phone = window.matchMedia("(max-width: 700px)").matches;
      openRun(run, () => {
        if (phone) document.getElementById("detail-run-header")?.scrollIntoView({ block: "start" });
      });
      container.querySelectorAll(".detail-run-item").forEach(r => {
        const on = +r.dataset.ts === ts;
        r.classList.toggle("active", on);
        r.setAttribute("aria-selected", String(on));
        r.tabIndex = on ? 0 : -1;
      });
      if (phone && waitingDraw) document.getElementById("detail-content").scrollIntoView({ block: "start" });
    });
    bindEnterSpace(el);
    // One Tab stop for the list: arrows move between rows (the open run is the stop), Enter or Space opens.
    el.addEventListener("keydown", e => {
      const rows = [...container.querySelectorAll(".detail-run-item")];
      const i = rows.indexOf(el);
      const to = e.key === "ArrowDown" ? i + 1 : e.key === "ArrowUp" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? rows.length - 1 : null;
      if (to === null || !rows[to]) return;
      e.preventDefault();
      rows.forEach(r => { r.tabIndex = r === rows[to] ? 0 : -1; });
      rows[to].focus();
    });
  });

  if (pageStep) {
    container.scrollTop = 0;
    if (document.activeElement === detailRunsPrevious && detailRunsPrevious.disabled) detailRunsNext.focus();
    if (document.activeElement === detailRunsNext && detailRunsNext.disabled) detailRunsPrevious.focus();
  }
  // The selected run stays in view inside the list (it scrolls on its own, and on a phone is short).
  const activeRow = container.querySelector(".detail-run-item.active");
  if (activeRow && !pageStep) {
    const box = container.getBoundingClientRect(), row = activeRow.getBoundingClientRect();
    if (row.top < box.top || row.bottom > box.bottom) container.scrollTop += row.top - box.top - (box.height - row.height) / 2;
  }
  syncRunHash();
  if (pageStep) openRun(selected); else renderDetailRun(selected);
}

// ---- Run header ----

const detailSectionNav = document.querySelector("#detail-content .detail-section-nav");
const { markSection: markDetailSection, markEdges: markDetailNavEdges } = setupJumpBar(detailSectionNav,
  { reveal: id => drawRunThrough(id) });   // a section not drawn yet is drawn, with those above it, before the scroll

// A rating badge in the header scrolls to its card, as a Jump to button does (the page's scroll padding
// clears the sticky bars above the floor charts; the card clears the charts' own sticky row).
document.getElementById("detail-run-header").addEventListener("click", e => {
  const badge = e.target.closest("[data-keep-jump]");
  if (!badge) return;
  drawRunThrough("detail-floor-charts");
  const card = document.querySelector(`#detail-keep-acts [data-keep-card="${badge.dataset.keepJump}"]`);
  if (!card) return;
  hideSharedTooltip(true);   // a tap's hover and focus events opened the badge's tip
  const row = document.querySelector("#detail-floor-charts .detail-floor-controls");
  card.style.scrollMarginTop = `${row.offsetHeight}px`;
  card.focus({ preventScroll: true });
  card.scrollIntoView({ block: "start" });
});

// Shows `run` (one of this profile's) in the copy its party tabs pick: the profile's own, a
// partner's, or the whole party's (see detailView). A partner's copy is fetched first; the tabs
// say which is coming meanwhile, and a later pick wins over one still loading.
let detailRenderToken = 0;
let detailDrawnTs = null;   // the run #detail-content shows, once all of it is drawn
let runQueue = null;        // the sections of the run on show still to draw (startRunQueue)

// The run area shows a spinner in place of the run it has, which stays laid out (so the page doesn't move)
// but unseen and out of reach, until showRunCopy draws the new one.
function holdRunArea() {
  const content = document.getElementById("detail-content");
  if (content.classList.contains("is-opening")) return;
  stopRunQueue();   // one spinner: the hold's takes over from a half-drawn run's
  // A first visit has no run to keep the height: the section's held height (openDraw) keeps the spinner and list on screen.
  const held = parseFloat(document.getElementById("page-detail").style.minHeight) || 0;
  content.style.minHeight = `${Math.max(content.offsetHeight, held)}px`;
  content.style.display = "";
  document.getElementById("detail-placeholder").style.display = "none";
  for (const child of content.children) child.inert = true;
  content.classList.add("is-opening");
  content.prepend(loadingNote());
}

function releaseRunArea() {
  const content = document.getElementById("detail-content");
  if (!content.classList.contains("is-opening")) return;
  clearOpening(content);
  for (const child of content.children) child.inert = false;
  content.style.minHeight = "";
}

// A draw that threw: the spinner goes, and another run's content is not shown under the newly marked row.
function abandonRunArea(ts) {
  releaseRunArea();
  if (ts === detailDrawnTs) return;
  detailDrawnTs = null;
  document.getElementById("detail-content").style.display = "none";
}

// A frame, then a task, so what was just drawn is painted first. A hidden tab gets no frames: a task there.
function afterFrame(fn) {
  let ran = false;
  const run = () => {
    if (ran) return;
    ran = true;
    document.removeEventListener("visibilitychange", hide);
    fn();
  };
  const hide = () => { if (document.hidden) setTimeout(run, 0); };
  if (document.hidden) { setTimeout(run, 0); return; }
  document.addEventListener("visibilitychange", hide);
  requestAnimationFrame(() => setTimeout(run, 0));
}

// A newly opened run is drawn a section a task, in page order, under its header (fillRunCopy): the spinner sits
// after the last one drawn. The draw belongs to detailRenderToken: whatever takes the run off the page moves it
// on, and the rest is never drawn. `done(true)` once all are in, `done(false)` when one threw.
function startRunQueue(steps, done) {
  const queue = runQueue = { steps, done, token: detailRenderToken, note: loadingNote() };
  queue.note.classList.add("run-queue-note");
  queue.note.removeAttribute("role");   // holdRunArea's spinner already announced it
  document.getElementById("detail-content").append(queue.note);
  const next = () => afterFrame(() => {
    if (runQueue !== queue || queue.token !== detailRenderToken) return;
    if (currentPage !== "detail") { cancelRunQueue(); return; }
    drawRunStep(queue);
    if (runQueue === queue) next();
  });
  next();
}

// `more`, when several steps are drawn in one task: whether another follows this one.
function drawRunStep(queue, more) {
  queue.note.remove();   // taken out and put back, so it is never a box that moved
  let step;
  const speed = window.SmsSpeed, began = performance.now();   // page speed reports (site/speed.js)
  try {
    // A section the run does not have takes no frame of its own: the next one is drawn with it.
    do { step = queue.steps.shift(); step.draw(); } while (step.absent && queue.steps.length);
  } catch (error) {
    stopRunQueue();
    hideUndrawn([step, ...queue.steps]);
    document.getElementById("detail-content").style.minHeight = "";
    queue.done(false);
    throw error;
  }
  if (speed) {
    // The layout the task's last step leaves behind is made now, so it is timed apart from the steps' own code.
    const ran = performance.now();
    if (!more || !queue.steps.length || !more()) void document.getElementById("detail-content").offsetHeight;
    speed.step(ran - began, performance.now() - ran);
  }
  if (queue.steps.length) { document.getElementById("detail-content").append(queue.note); return; }
  runQueue = null;
  document.getElementById("detail-content").style.minHeight = "";
  speed?.queued();
  queue.done(true);
}

// After a step threw: no floor charts (their legends and counts are the run before's), and no Jump to button
// for that section or any below it.
function hideUndrawn(steps) {
  destroyFloorCharts();
  document.getElementById("detail-floor-charts").hidden = true;
  const gone = new Set(["detail-floor-charts", ...steps.flatMap(step => step.ids)]);
  for (const button of detailSectionNav.querySelectorAll("[data-section]")) {
    if (gone.has(button.dataset.section)) button.hidden = true;
  }
  markDetailNavEdges();
}

// Draws at once every section up to and including `id` (all of them without one): a Jump to tap, printing.
function drawRunThrough(id) {
  const queue = runQueue;
  if (!queue || queue.token !== detailRenderToken) return;
  const more = () => !id || queue.steps.some(step => step.ids.includes(id));
  while (runQueue === queue && more()) drawRunStep(queue, more);
}
window.addEventListener("beforeprint", () => {
  drawRunThrough();
  // Paper doesn't scroll: the maps not yet near the screen are drawn too.
  document.querySelectorAll("#detail-maps .act-map").forEach(tryDrawActMap);
});

function stopRunQueue() {
  runQueue?.note.remove();
  runQueue = null;
}

// A half-drawn run is leaving the screen (another tab): it is drawn afresh on the way back.
function cancelRunQueue() {
  if (!runQueue) return;
  detailRenderToken++;
  pageDirty.detail = true;
  stopRunQueue();
  document.getElementById("detail-content").style.minHeight = "";
}

// A run picked in the list: marked at once, drawn a frame later (openDraw in js/page-nav.js). The open run
// picked again is drawn at once. `after` runs when the draw has.
// The header's portrait, asked for ahead of the header that shows it. The <img> takes this request over.
function askPortrait(run) {
  const src = (DATA.charIcons || {})[run?.char]?.select;
  if (src) Object.assign(new Image(), { fetchPriority: "high", src });
}

function openRun(run, after) {
  hideSharedTooltip(true);   // a tap or click that opens a run must not leave its row's tip over it
  if (run.ts === detailDrawnTs && !waitingDraw) { renderDetailRun(run); after?.(); return; }
  detailRenderToken++;   // an older draw or partner reply must not land on this run
  if (DATA.profile) window.SmsSpeed?.begin("run", "run:" + run.ts);
  holdRunArea();
  askPortrait(run);
  openDraw("detail", () => { renderDetailRun(run); after?.(); });
}

function renderDetailRun(run) {
  if (detailListEmpty) return;
  // Drawing now replaces a draw still waiting (a filter or sort during the wait).
  if (waitingDraw?.page === "detail") { endWaitingDraw(); pageDirty.detail = false; }
  const token = ++detailRenderToken;
  if (DATA.profile && currentPage === "detail") window.SmsSpeed?.begin("run", "run:" + run.ts);
  const drawn = beginDraw("detail");   // ready once the run, and any party copies below, have drawn
  const fresh = run.ts !== detailDrawnTs;
  if (fresh) holdRunArea(); else releaseRunArea();
  try { drawDetailRun(run, token, drawn, fresh); }
  catch (error) {
    if (token === detailRenderToken) { abandonRunArea(run.ts); drawn(); }
    throw error;
  }
}

function drawDetailRun(run, token, drawn, fresh) {
  // The run's build data first (js/game-builds.js); by the time it loads, another run may be the selected one.
  if (!withRunGameData(run, () => {
    // A reply after the reader left Runs draws and works out nothing: the other tabs' game data is in place.
    if (currentPage !== "detail") { if (token === detailRenderToken) pageDirty.detail = true; drawn(); return; }
    if (token === detailRenderToken && run.ts === detailSelectedTs) renderDetailRun(run); else drawn();
  })) return;
  renderDetailRunLine(run);   // with the details under it, never ahead of them
  document.getElementById("detail-placeholder").style.display = "none";
  const content = document.getElementById("detail-content");
  content.style.display = "";
  const partners = run.coop ? run.coop.with : [];
  const defaultView = defaultPartyView(run);
  if (detailView.ts !== run.ts) detailView = { ts: run.ts, who: defaultView };
  const who = detailView.who;
  if (who === "all" ? !defaultView : who && !partners.some(p => p.slug === who)) detailView.who = "";
  syncRunHash();
  detailDamageRuns = [];
  content.classList.remove("party-loading");
  if (!detailView.who) {
    const fetched = partners.length && !hasCompletePartyCombat(run)
      ? Promise.all(partners.map(p => loadPartnerCopy(p.slug, p.ts))) : null;
    fetched?.catch(() => {});   // handled below, once the run is drawn
    showRunCopy(run, run, "", null, ok => {
      if (!ok || !fetched) { drawn(); return; }
      window.SmsSpeed?.waiting();
      fetched.then(copies => {
        if (token === detailRenderToken) window.SmsSpeed?.arrived();
        if (currentPage !== "detail") { if (token === detailRenderToken) pageDirty.detail = true; return; }
        if (token !== detailRenderToken || !copies.some(copy => copy?.measured?.length)) return;
        detailDamageRuns = copies;
        if (!noMapsOrCharts()) renderDetailKeepCharts(run);
        renderPartySupport(run, copies);
      }).finally(drawn);
    });
    return;
  }

  document.querySelectorAll("#detail-run-header .party-tab").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.who === who)));
  content.classList.toggle("party-loading", !fresh);   // another run keeps the spinner instead
  const wanted = who === "all" ? partners : partners.filter(p => p.slug === who);
  if (wanted.length) window.SmsSpeed?.waiting();
  Promise.all(wanted.map(p => loadPartnerCopy(p.slug, p.ts))).then(copies => {
    if (token === detailRenderToken) window.SmsSpeed?.arrived();
    if (currentPage !== "detail") { if (token === detailRenderToken) pageDirty.detail = true; drawn(); return; }
    if (token !== detailRenderToken) { drawn(); return; }
    content.classList.remove("party-loading");
    if (who === "all") {
      const byslug = Object.fromEntries(wanted.map((p, i) => [p.slug, copies[i]]));
      const missing = wanted.filter((p, i) => !copies[i]).map(p => p.name);
      showRunCopy(run, run, missing.length ? `Couldn't load ${missing.join(" and ")}'s copy of this run.` : "", partyPlayers(run, byslug), drawn);
    } else if (copies[0]) {
      showRunCopy(copies[0], run, "", null, drawn);
    } else {
      detailView.who = "";
      syncRunHash();
      showRunCopy(run, run, `Couldn't load ${wanted[0].name}'s copy of this run.`, null, drawn);
    }
  }).catch(error => {
    if (token === detailRenderToken) { content.classList.remove("party-loading"); abandonRunArea(run.ts); }
    drawn();
    throw error;
  });
}

// Touch of Orobas swaps the starter relic for its Ancient version. The game's own
// text only says that, so the tooltip says what the new relic does instead.
const OROBAS_UPGRADES = {
  "RELIC.BURNING_BLOOD": "RELIC.BLACK_BLOOD",
  "RELIC.RING_OF_THE_SNAKE": "RELIC.RING_OF_THE_DRAKE",
  "RELIC.CRACKED_CORE": "RELIC.INFUSED_CORE",
  "RELIC.BOUND_PHYLACTERY": "RELIC.PHYLACTERY_UNBOUND",
  "RELIC.DIVINE_RIGHT": "RELIC.DIVINE_DESTINY",
  "RELIC.SONG_BOW": "RELIC.STORYTELLER",
};

function relicLine(id) {
  const p = relicTextParts(id);
  return p ? `<b>${p.name}</b>: ${p.desc}` : "";
}

// Tooltip text for the relics that replace something, or "" to keep the relic's own.
function swapRelicDesc(run, id) {
  if (id === "RELIC.TOUCH_OF_OROBAS") {
    const lost = (run.relicsLost || []).map(l => l[0]).find(r => OROBAS_UPGRADES[r]);
    const pairs = lost ? [[lost, OROBAS_UPGRADES[lost]]] : Object.entries(OROBAS_UPGRADES);
    const lines = pairs.map(([from, to]) => lost ? relicLine(to) : `${relicLine(to)}`);
    if (lost) return `Your starter relic is now ${lines[0]}`;
    return "Your starter relic becomes its stronger version:<br>" + lines.join("<br>");
  }
  if (id === "RELIC.ARCHAIC_TOOTH") {
    const added = (run.finalDeck || []).map((c, i) => ({ id: c.id, f: (run.deckAdded || [])[i] }))
      .filter(c => cardInfo(c.id)?.rarity === "Ancient");
    const lost = (run.cardsLost || []).find(([cid, , r]) => added.some(a => a.f === r) && cardInfo(cid)?.rarity === "Basic");
    const to = lost && added.find(a => a.f === lost[2]);
    const info = to && cardInfo(to.id);
    if (info) return `A starter card (${cardInfo(lost[0]).title}) is now <b>${info.title}</b>: ${substituteDescVars(info.desc, info.vars, { pool: info.pool }).replace(/\n/g, "<br>")}`;
  }
  return "";
}

// What a run adds up to, for its header and the party's side-by-side table.
function runTotals(run) {
  const tl = run.timeline || [];
  const totalRemoves     = tl.reduce((n, node) => n + (node.cardsRemoved || []).length, 0);
  const totalShopRemoves = tl.reduce((n, node) => n + (node.type === "shop" ? (node.cardsRemoved || []).length : 0), 0);
  const totalPotionsBought = tl.reduce((n, node) => n + (node.potionsBought  || []).length, 0);
  // Every potion that entered inventory: reward pickups (potionsRewarded), shop
  // purchases (potionsBought) and shop potions that may be either (potionsUntold),
  // i.e. all potion_choices where was_picked.
  // potion_used / potion_discarded are NOT embedded per node, so consumption
  // isn't surfaced here without a run.py data change.
  const totalPotionsGained = tl.reduce((n, node) => n + (node.potionsRewarded || []).length + (node.potionsBought || []).length + (node.potionsUntold || []).length, 0);
  const totalRelicsBought  = tl.reduce((n, node) => n + (node.relicsBought   || []).length, 0);
  const cardsBoughtIds     = tl.reduce((arr, node) => arr.concat(node.cardsBought || []), []);
  const totalColorlessBought = cardsBoughtIds.filter(id => cardInfo(id)?.pool === "colorless").length;
  const totalOtherCardsBought = cardsBoughtIds.length - totalColorlessBought;
  const totalDmg    = tl.reduce((s, n) => s + (n.dmg       || 0), 0);
  const totalHealed = tl.reduce((s, n) => s + (n.healed    || 0), 0);
  const totalGold   = tl.reduce((s, n) => s + (n.goldGained|| 0), 0);
  // Card rewards where you hit Skip: cards were offered and none taken. The
  // two you leave behind when you do pick one aren't skips, and a shop's shelf
  // is stock, not a reward. The per-node lists still show every card passed up
  // (see nodeTooltipHtml).
  const totalRewardsSkipped = tl.filter(node => node.type !== "shop" && (node.cardsSkipped || []).length && !(node.cardsRewarded || []).length).length;
  const ancientRelics = tl.filter(n => n.type === "ancient" && n.relicPicked).map(n => n.relicPicked);
  const elitesKilled = (run.fights || []).filter(f => f.type === "elite" && f.won).length;
  return { tl, totalRemoves, totalShopRemoves, totalPotionsBought, totalPotionsGained, totalRelicsBought,
    totalColorlessBought, totalOtherCardsBought, totalDmg, totalHealed, totalGold, totalRewardsSkipped,
    ancientRelics, elitesKilled };
}

// The header bar: character, ascension, result, floor, time, date, seed and the copy-link buttons.
// The whole party's view (`party`) leaves out what belongs to one player: the character and the
// run's reading. The date, seed, attempts and link are the profile's own copy's (`owner`).
function runHeaderBarHtml(run, owner, party = false) {
  const won = run.won;
  const fmtDate = ts => new Date(ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  return `<div class="detail-run-header-bar">
      ${navigator.clipboard ? `<button type="button" class="run-copy-link-icon" aria-label="Copy link to this run" title="Copy link"><svg class="rci-share" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"/><path d="M16 6l-4-4-4 4"/><path d="M12 2v13"/></svg><svg class="rci-done" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 13l4 4L19 7"/></svg></button>` : ""}
      ${party ? "" : charLabelHtml(run.char, true)}
      ${run.mode === "dread" ? "" : `<span style="color:var(--text-dim)">A${run.asc}</span>`}
      <span style="color:var(--text-dim)">${run.floor != null ? `Floor ${run.floor}` : "—"}</span>
      <span style="color:var(--text-dim)">${fmtHrsMin(run.mins)}</span>
      ${modeTagHtml(run)}${customTagHtml(run, true)}${moddedTagHtml(run, true)}${approxDataTagHtml(run, true)}${unverifiedTagHtml(run, true)}${party ? "" : assistedTagHtml(owner, { focusable: true })}
      <span class="rh-meta">
        <span class="rh-date">${fmtDate(owner.ts)}</span>
        ${owner.seed ? `<span class="rh-seed"><span class="rh-seed-label">Seed</span>${owner.seed}</span>` : ""}
        ${attemptLineHtml(owner)}
        ${navigator.clipboard ? `<button type="button" class="run-copy-link">Copy link</button>` : ""}
      </span>
      <div class="rh-result"><span class="rh-outcome ${won ? "won" : "lost"}">${won ? "Victory" : "Defeat"}</span>${party ? "" : runActMarksHtml(run, partyRunReading(owner, detailParty), owner)}</div>
    </div>`;
}

const bindRunCopyLinks = owner =>
  document.querySelectorAll("#detail-run-header .run-copy-link, #detail-run-header .run-copy-link-icon").forEach(copyBtn =>
    copyBtn.addEventListener("click", () => copyRunLink(owner.ts, copyBtn)));

// One player's copy of a run, the page as it always was: `run` is the copy on show, `owner` the
// profile's own (the same run unless a partner's tab is picked), which the Party line, attempts
// and link belong to. The run already on the page (another player's copy of it) is redrawn in one go, so
// nothing moves under the party toggle; another run shows its header at once and the sections follow
// (startRunQueue). `done` is called once everything is drawn.
function showRunCopy(run, owner, note = "", players = null, done = () => {}) {
  const inPlace = owner.ts === detailDrawnTs;
  // A won run through all three acts: page speed reports count these apart (site/speed.js).
  const full = !!run.won && new Set((run.timeline || []).map(node => node.act)).size === 3;
  document.getElementById("detail-content").toggleAttribute("data-full-run", full);
  let steps;
  try {
    steps = fillRunCopy(run, owner, note, players);
    if (inPlace) steps.forEach(step => step.draw());
  } catch (error) { abandonRunArea(owner.ts); throw error; }
  if (inPlace) { releaseRunArea(); done(true); return; }
  const content = document.getElementById("detail-content"), height = content.style.minHeight;
  releaseRunArea();
  content.style.minHeight = height;   // the former run's, until the last section is in
  window.SmsSpeed?.summary(full);
  startRunQueue(steps, done);
}

// Test variant c (site/boot.js): the maps and floor charts steps draw nothing.
const noMapsOrCharts = () => document.documentElement.dataset.test === "c";

// The floor charts section holds charts that answer hover and resize: none of the previous run's stay.
function destroyFloorCharts() {
  closeChartExpand();
  closeFloorTip();
  clearPartyFloorPanels();
  floorCharts().forEach(chart => chart.destroy());
  detailHpChart = detailGoldChart = detailDeckChart = detailRelicChart = null;
  detailKeepCharts = [];
}

// Which sections the run has, from its data, so the Jump to bar is final before it is shown.
function runSectionsPresent(run) {
  const deck = run.finalDeck || [], relics = run.finalRelics || [];
  return {
    "detail-deck-relics": deck.length > 0 || relics.length > 0,
    "detail-synergies": deck.length || relics.length ? runDeckLinks(run).length : 0,   // the button's count
    "detail-whatif": whatIfBranches(run).length > 0,
    "detail-maps": (run.maps || []).length > 0,
    "detail-records": Boolean(recordsEntry(run)),
    "detail-help": helpDrawn(run).length > 0,
  };
}

function setJumpButton(button, present) {
  button.hidden = !present;
  if (button.dataset.section === "detail-synergies") {
    button.textContent = Number.isFinite(present) && present ? `Synergies · ${present}` : "Synergies";
  }
}

// Draws the run line's neighbours at the top (the header) and returns the sections under it as steps.
function fillRunCopy(run, owner, note, players) {
  const inPlace = owner.ts === detailDrawnTs;
  if (!inPlace) {
    detailDrawnTs = null;
    destroyFloorCharts();
  }
  clearPartyView();
  detailOwnerRun = owner;
  if (players) detailParty = players;
  document.getElementById("detail-party-toggle").innerHTML = partyToggleHtml(owner);
  detailShownRun = run;
  detailForeign = run !== owner;
  const { tl, totalRemoves, totalShopRemoves, totalPotionsBought, totalPotionsGained, totalRelicsBought,
    totalColorlessBought, totalOtherCardsBought, totalDmg, totalHealed, totalGold, totalRewardsSkipped,
    ancientRelics, elitesKilled } = runTotals(run);
  const countType = type => tl.filter(n => n.type === type).length;

  const finalDeck   = run.finalDeck   || [];
  const finalRelics = run.finalRelics || [];

  let cardsTitle = "";
  if (finalDeck.length > 0) {
    cardsTitle = rarityTitle(finalDeck.map(c => cardInfo(c.id)?.rarity), CARD_RARITY_ORDER);
  }
  let relicsTitle = "";
  if (finalRelics.length > 0) {
    relicsTitle = rarityTitle(finalRelics.map(r => DATA.relicData?.[r?.id || r]?.rarity), RELIC_RARITY_ORDER);
  }

  const headlineStats = [
    { label: "Elites", value: elitesKilled },
    { label: "Cards",  value: finalDeck.length,   title: cardsTitle },
    { label: "Gold", value: fmtInt(totalGold) },
    { label: "Relics", value: finalRelics.length,  title: relicsTitle },
  ];
  const headlineHtml = headlineStats.map(i =>
    `<span class="run-headline-stat"${i.title ? ` data-tip="${i.title}" tabindex="0"` : ""}><span class="run-headline-value">${i.value}</span><span class="run-headline-label">${i.label}</span></span>`
  ).join("");

  // Three groups, each wrapping as a unit: what you bought, what you removed,
  // and what happened in the fights and rooms.
  const purchaseItems = [
    totalColorlessBought  > 0 ? { label: "Colorless bought", value: totalColorlessBought }  : null,
    totalOtherCardsBought > 0 ? { label: "Cards bought",     value: totalOtherCardsBought } : null,
    totalRelicsBought     > 0 ? { label: "Relics bought",    value: totalRelicsBought }     : null,
  ].filter(Boolean);

  const removalItems = [
    totalRemoves      > 0 ? { label: "Total card removes", value: totalRemoves }      : null,
    totalShopRemoves  > 0 ? { label: "Shop removes",       value: totalShopRemoves }  : null,
  ].filter(Boolean);

  // By what the room turned out to be: a "?" that was a fight is a fight.
  const fightItems = [
    { label: "Fights", value: tl.filter(n => roomKind(n) === "monster").length },
    { label: "Damage taken", value: totalDmg },
    { label: "HP healed", value: totalHealed },
    // One potions number: what the run picked up (rewards and shop buys alike), found along with
    // the fights, with the shop part in its tooltip rather than a second near-duplicate stat.
    { label: "Potions", value: totalPotionsGained, title: totalPotionsBought > 0 ? `${totalPotionsBought} bought in shops` : "" },
    totalRewardsSkipped > 0 ? { label: "Card rewards skipped", value: totalRewardsSkipped } : null,
  ].filter(Boolean);

  const roomItems = [
    { label: "Events", value: tl.filter(n => roomKind(n) === "unknown").length },
    { label: "Rest sites", value: countType("rest_site") },
    { label: "Shops", value: countType("shop") },
  ];

  // Same number-over-label pairing as the headline row above, a size down.
  const statHtml = items => items.map(i =>
    `<span class="run-headline-stat"${i.title ? ` data-tip="${i.title}" tabindex="0"` : ""}><span class="run-headline-value">${i.value}</span><span class="run-headline-label">${i.label}</span></span>`
  ).join("");

  // Same rich hover tooltip (portrait, rarity, description) as the Relics
  // grid further down the page, not the old plain-text data-tip bubble --
  // a one-line description doesn't tell you what an ancient boon actually
  // does. .run-boon-wrap left-aligns the popup instead of centering it, since
  // a centered 180px popup runs off the viewport when the boons wrap to the
  // left edge on a phone.
  // The boons are what the run opened with, so they sit with the headline
  // numbers (the icons in the value slot, "Ancient boons" as the label).
  const ancientBoonsHtml = ancientRelics.length > 0
    ? `<span class="run-headline-stat run-boon-stat"><span class="run-boon-icons">${ancientRelics.map(id => {
        const src = relicImgSrc(id);
        const tip = buildRelicTooltip(id, swapRelicDesc(run, id));
        // The id comes from the uploaded run, so its label is escaped before
        // it goes into the markup.
        const safeLabel = String(fmtRelicLabel(id)).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
        const iconHtml = src
          ? `<img loading="lazy" class="run-boon-icon" src="${thumbSrc(src)}" alt="${safeLabel}"><span class="run-boon-name">${safeLabel}</span>`
          : `<span class="run-headline-value">${safeLabel}</span>`;
        // tabindex: same touch/keyboard tooltip-reveal parity as .relic-tile.
        return `<span class="run-boon-wrap" tabindex="0">${iconHtml}${tip ? `<span class="relic-tooltip-wrap">${tip}</span>` : ""}</span>`;
      }).join("")}</span><span class="run-headline-label">Ancient boons</span></span>`
    : "";

  const allGroups = [purchaseItems, removalItems, fightItems, roomItems].filter(g => g.length > 0);
  // Fights/events/shop counts, buys and damage/healing totals sit in their own
  // row as they are, with no disclosure to open first.
  // Each group wraps as a unit, so a group is never split across two lines.
  const summaryHtml = allGroups.map(g => `<div class="run-stat-group">${statHtml(g)}</div>`).join("");

  // The phone's version of the same stats: some neighbouring pairs share a cell,
  // so there are fewer rows of three. Just enough pairs join (never more than
  // two) that the last row isn't left holding one or two stats on their own;
  // when the count already divides by three, none do. Desktop keeps them all
  // separate (both are in the page, CSS shows one).
  const PHONE_PAIRS = [["Damage taken", "HP healed"], ["Fights", "Events"], ["Cards bought", "Card rewards skipped"], ["Events", "Rest sites"], ["Rest sites", "Shops"]];
  const flatStats = allGroups.flat();
  const pairsToJoin = flatStats.length % 3;
  // Pairs are picked in list order, by where the first stat of each sits.
  const joinAt = new Set();
  for (const [x, y] of PHONE_PAIRS) {
    if (joinAt.size >= pairsToJoin) break;
    const i = flatStats.findIndex((s, k) => s.label === x && flatStats[k + 1]?.label === y);
    if (i >= 0) joinAt.add(i);
  }
  const phoneHtml = flatStats.map((s, i) => {
    if (joinAt.has(i - 1)) return "";
    if (joinAt.has(i)) {
      const n = flatStats[i + 1];
      return `<span class="run-headline-stat"><span class="run-headline-value">${s.value} / ${n.value}</span><span class="run-headline-label">${s.label} / ${n.label}</span></span>`;
    }
    return statHtml([s]);
  }).join("");

  // The result banner (portrait, outcome, the big four, ancient boons) over a row of panels
  // with the other stats. The banner's edge says the result; picking a different run than the
  // one on show plays its entrance once (dashboard.css, .rh-new).
  const portrait = (DATA.charIcons || {})[run.char]?.select;
  const picked = detailBannerTs !== owner.ts;
  detailBannerTs = owner.ts;
  document.getElementById("detail-run-header").innerHTML = `
    <h2 class="group-head">Run summary</h2>
    <div class="rh-banner ${run.won ? "rh-victory" : "rh-defeat"}${portrait ? " rh-has-portrait" : ""}${picked ? " rh-new" : ""}">
    ${portrait ? `<img class="rh-portrait" src="${portrait}" alt="">` : ""}
    ${runHeaderBarHtml(run, owner)}
    ${assistedNoteHtml(owner)}
    ${partyLineHtml(owner, partyViewOf(owner.ts), note)}
    <div class="detail-run-headline-stats">
      ${headlineHtml}${ancientBoonsHtml}
    </div>
    </div>
    <div class="detail-run-header-stats">
      <div class="rh-stats-wide">${summaryHtml}</div>
      <div class="rh-stats-phone">${phoneHtml}</div>
    </div>`;

  // The boons' popup is fitted into the window when the icon is entered or focused (fitHoverTip, js/item-tips.js).
  document.querySelectorAll("#detail-run-header .run-boon-wrap").forEach(wrap => {
    const tipEl = wrap.querySelector(".relic-tooltip-wrap");
    if (!tipEl) return;
    // Keyboard focus may reopen just this tooltip after scroll or Escape (a tap does the same through
    // .tip-open, js/tooltip.js); a mouse click does not, the pointer being over it is what opens it.
    // Other hover tooltips stay suppressed until the mouse moves.
    const reveal = e => { if (keyboardFocus(e.target)) wrap.classList.add("boon-reopened"); };
    wrap.addEventListener("focusin", reveal);
    wrap.addEventListener("focusout", () => wrap.classList.remove("boon-reopened"));
  });

  bindRunCopyLinks(owner);

  // The span a drag picks is per run: a new run starts with none, and its own floor-by-floor
  // changes are what the panel adds up. A run whose history doesn't fit the shape leaves the
  // charts alone and only loses the span.
  if (partyBreakdownRun !== owner.ts) {
    partyBreakdownRun = owner.ts;
    partyBreakdownIndex = 0;
  }
  clearPartyFloorPanels();
  clearRange();
  rangeNodes = run.timeline || [];
  rangeChanges = runFloorChanges(run);
  // Everyone: the drag adds up every player's changes, each from their own copy.
  rangeParty = players ? players.map(p => ({ char: p.char, label: p.label, color: p.color, nodes: p.run.timeline || [], changes: runFloorChanges(p.run) })) : null;

  const chartsBox = document.getElementById("detail-floor-charts");
  const step = (ids, draw) => ({ ids: ids.map(id => `detail-${id}`), draw });
  const steps = [
    step(["deck-relics", "synergies"], () => renderDetailDeckRelics(run)),
    step(["whatif"], () => renderDetailWhatIf(run)),
    step(["timeline"], () => renderDetailTimeline(run)),
    step(["maps"], () => { if (!noMapsOrCharts()) renderDetailMaps(run); }),
    step(["records"], () => renderRunRecords(run)),
    step(["help"], () => renderRunHelp(run)),
    // One step: party charts, drag to select and the return values expect every chart to be there.
    step(["floor-charts"], () => {
      if (!noMapsOrCharts()) {
        chartsBox.removeAttribute("hidden");
        renderDetailHpChart(run);
        renderDetailGoldChart(run);
        renderDetailDeckChart(run);
        renderDetailRelicChart(run);
        renderDetailKeepCharts(run, Boolean(players));
        if (players) renderPartyCharts(players);
        document.getElementById("detail-keep-heading").hidden = document.getElementById("detail-keep-box").style.display === "none";
      }
      renderPartySupport(owner, players?.map(p => p.run) || [run]);
      renderDeckActCounts(run, players);
      renderRelicActCounts(run, players);
      // The buttons again, from what was drawn.
      for (const button of detailSectionNav.querySelectorAll("[data-section]")) {
        const target = document.getElementById(button.dataset.section);
        const count = button.dataset.section === "detail-synergies"
          ? parseInt(target?.querySelector(".deck-group-count")?.textContent, 10) : NaN;
        setJumpButton(button, target?.firstElementChild && !target.hidden ? (Number.isFinite(count) ? count : true) : false);
      }
      markDetailNavEdges();
      detailDrawnTs = owner.ts;
    }),
  ];
  if (!inPlace) {
    // Nothing of the run before stays under this header.
    const mapsBox = document.getElementById("detail-maps");
    if (mapsBox) dropMapObserver(mapsBox);
    for (const { ids } of steps.slice(0, -1)) ids.forEach(id => { document.getElementById(id).innerHTML = ""; });
    chartsBox.hidden = true;
    const present = runSectionsPresent(run);
    if (noMapsOrCharts()) present["detail-maps"] = present["detail-floor-charts"] = false;
    for (const each of steps) each.absent = each.ids.every(id => id in present && !present[id]);
    for (const button of detailSectionNav.querySelectorAll("[data-section]")) {
      setJumpButton(button, present[button.dataset.section] ?? true);
    }
    markDetailNavEdges();
  }
  return steps;
}

// A run's floor-by-floor changes, or null when it has no deck history (or one that doesn't fit).
function runFloorChanges(run) {
  if (!run.deckAdded && !run.relicsAdded) return null;
  try {
    return floorChanges(run.timeline || [],
      heldItems(run.finalDeck || [], run.deckAdded || [], run.cardsLost || []),
      heldItems(run.finalRelics || [], run.relicsAdded || [], run.relicsLost || []));
  } catch (err) {
    console.warn("range select: no floor changes for this run", err);
    return null;
  }
}

// ---- The whole party ----

// "Everyone": the run page itself, with every player's copy drawn on its floor charts, one line
// per player in a dedicated colour keyed by seat. A
// drag still adds up what changed, one list per player. `copies` holds each partner's copy by
// slug; one that couldn't be loaded is left out and named.
let detailParty = null, detailOwnerRun = null, detailDamageRuns = [];
const PARTY_CHART_COLORS = ["#c480a0", "#69e0bc", "#ffc478", "#a9b5ff"];
const partySeatColor = slot => Number.isInteger(slot) ? PARTY_CHART_COLORS[slot % PARTY_CHART_COLORS.length] : undefined;
const partyChartSwatch = p => `<span class="fl-swatch" style="border-top:3px solid ${p.color};height:0"></span>`;
const partyPlayerName = p => `${charIconHtml(p.char)}<span class="party-name">${escapeHtml(p.label)}</span>`;
const partyChartLabel = p => `<span class="fl-item party-member">${partyChartSwatch(p)}${partyPlayerName(p)}</span>`;

function chartPartySlot(run, owner = detailOwnerRun || run) {
  if (!run.mp) return undefined;
  return run.partySlot ?? (run === owner ? owner.coop?.i
    : owner.coop?.with.find(p => p.slug === partyViewOf(owner.ts))?.i);
}

function partyRoster(owner) {
  return (coopParty(owner) || []).map((p, slot) => ({
    ...p, slot, color: partySeatColor(slot),
    label: p.name || p.label || fmtCharName(p.char),
  }));
}

function partyPlayers(owner, copies) {
  return partyRoster(owner)
    .map(p => ({ ...p, run: p.self ? owner : copies[p.slug] || observedPartyRun(owner, p) }))
    .filter(p => p.run);
}

function observedPartyRun(owner, player) {
  const slot = player.slot;
  const seat = owner.partySeats?.[slot];
  if (!seat && !hasRecordedParty(owner)) return null;
  return {
    char: player.char, party: owner.party, partySlot: slot, mp: true,
    asc: owner.asc, won: owner.won, mode: owner.mode, build: owner.build,
    timeline: (owner.timeline || []).map((node, i) => {
      const { act, floor, type, enc, fight, turns } = node;
      return seat?.timeline?.[i] || { act, floor, type, enc, fight, turns };
    }),
    ...Object.fromEntries(["finalDeck", "finalRelics", "deckAdded", "relicsAdded", "cardsLost", "relicsLost"]
      .filter(key => seat?.[key]).map(key => [key, seat[key]])),
  };
}

const PARTY_SUPPORT_METRICS = [
  ["damage", "Dmg enabled", "Extra damage your effects add to teammates’ hits, when the log credits you.", ["KNOCKDOWN", "FLANKING", "BASH"]],
  ["damageReduced", "Dmg reduced", "Incoming damage you prevent for teammates before Block.", ["NEUTRALIZE"]],
  ["damageRedirected", "Dmg redirect", "Damage the log shows redirected to another player.", ["INTERCEPT"]],
  ["block", "Block given", "Block you grant to teammates.", ["LIFT"]],
  ["draw", "Teammate draws", "Cards teammates draw because of your effects.", ["HUDDLE_UP"]],
  ["energy", "Energy given", "Energy you grant to teammates.", ["BELIEVE_IN_YOU"]],
  ["generated", "Cards created", "New cards you create for teammates.", ["BLADE_SYMPHONY"]],
  ["transferred", "Cards transferred", "Existing cards you pass to teammates, changing their owner.", ["THE_BALL"]],
  ["freePlays", "Free plays", "Cards teammates play for free because of your effects.", ["ENSEMBLE"]],
  ["energySaved", "Energy saved", "Energy teammates save on card plays because of your effects.", ["ENSEMBLE"]],
  ["extraPlays", "Card replays", "Extra times teammates’ cards resolve because of your effects.", ["TAG_TEAM"]],
];

function partySupportFloors(owner, runs) {
  const sources = partyDamageSources([owner, ...runs]);
  return (owner.timeline || []).flatMap(node => {
    if (!keepFight(node)) return [];
    const available = sources.map(source => source.get(damageFloorKey(node)))
      .filter(sample => Array.isArray(sample?.support));
    if (!available.length) return [];
    const current = available.find(entry => entry.debuffs && entry.support.length);
    const rows = (current || available.find(entry => entry.support.length) || available[0]).support;
    const debuffs = (current || available.find(entry => entry.debuffs))?.debuffs;
    return [{ act: node.act, floor: node.floor + 1, rows, debuffs }];
  });
}

function renderPartySupport(owner, runs) {
  const panel = document.getElementById("detail-party-support");
  const floors = partySupportFloors(owner, runs);
  panel.hidden = !floors.length;
  panel.innerHTML = "";
  if (!floors.length) return;
  const roster = partyRoster(owner);
  const supportLabel = p => `<span class="party-member">${partyPlayerName(p)}</span>`;
  const table = (visible, byRecipient) => {
    const players = roster.map(player => ({ player, counts: {}, recipients: new Map() }));
    const totals = {};
    const add = (counts, metric, value) => { counts[metric] = (counts[metric] || 0) + value; };
    for (const { rows, debuffs } of visible) {
      for (const { player, counts } of players) {
        const count = debuffs?.[player.slot];
        if (!Number.isSafeInteger(count) || count < 0) continue;
        add(counts, "debuffs", count);
        add(totals, "debuffs", count);
      }
      for (const row of rows) {
        const from = players[row.from], to = roster[row.to];
        if (!from || !to || from.player === to) continue;
        const recipient = from.recipients.get(to) || {};
        for (const [metric] of PARTY_SUPPORT_METRICS) {
          const value = row[metric];
          if (!Number.isSafeInteger(value) || value <= 0) continue;
          add(from.counts, metric, value);
          add(recipient, metric, value);
          add(totals, metric, value);
        }
        from.recipients.set(to, recipient);
      }
    }
    const contributors = players.filter(({ counts, recipients }) => counts.debuffs != null || recipients.size);
    if (!contributors.length) return '<p class="chart-caption">No teammate contributions were attributed in this selection.</p>';
    const cells = counts => PARTY_SUPPORT_METRICS.map(([key]) => `<td>${counts[key] ?? "—"}</td>`).join("") +
      `<td>${counts.debuffs ?? "—"}</td>`;
    const heading = (label, description, examples) => {
      const cards = examples.map(key => {
        const id = `CARD.${key}`;
        const name = cardInfo(id)?.name || fmtCardLabel(id);
        return `<button type="button" class="party-support-card" ${cardPopAttrs(id)}>${escapeHtml(name)}</button>`;
      });
      const text = escapeHtml(description);
      return `<th scope="col"><span class="party-support-example" tabindex="0" data-tip="${text}" aria-description="${text}">${label}` +
        `<template><div>${text}</div><div class="party-support-examples">Example ${cards.length === 1 ? "card" : "cards"} ${cards.join(", ")}</div></template></span></th>`;
    };
    return `<table class="ft-party-table"><thead><tr><th scope="col">Player</th>` +
      PARTY_SUPPORT_METRICS.map(([, label, description, examples]) => heading(label, description, examples)).join("") +
      heading("Debuffs applied", "Debuff applications to enemies. Each application counts once, regardless of stacks.", ["BASH"]) +
      `</tr></thead><tbody>${contributors.map(({ player, counts, recipients }) => {
        const summary = `<tr><th scope="row">${supportLabel(player)}</th>${cells(counts)}</tr>`;
        if (!byRecipient) return summary;
        return summary + [...recipients].map(([to, counts]) =>
          `<tr class="party-support-recipient"><th scope="row">To ${supportLabel(to)}</th>${cells(counts)}</tr>`
        ).join("");
      }).join("")}</tbody>` +
      `<tfoot><tr><th scope="row">Team total</th>${cells(totals)}</tr></tfoot></table>`;
  };
  const fights = (owner.timeline || []).filter(keepFight);
  panel.innerHTML = `<h3 class="strength-label">Teammate support</h3>
    <p class="chart-caption">Damage reduced and redirected use pre-block amounts. Debuff totals count applications to enemies.</p>
    <div class="party-support-filters">
      <div role="group" aria-label="Support act">${[1, 2, 3, 0].map(act =>
        `<button type="button" class="toggle-btn" data-act="${act}" aria-pressed="false">${act ? `Act ${act}` : "All"}</button>`
      ).join("")}</div>
      <label>Fight <select></select></label>
      <label class="party-support-breakdown"><input type="checkbox"> Player-to-player breakdown</label>
    </div>
    <p class="chart-caption party-support-coverage"></p>
    <div class="edge-fade"><div class="party-support-table"></div></div>`;
  const selector = panel.querySelector("select");
  const breakdown = panel.querySelector('input[type="checkbox"]');
  const coverage = panel.querySelector(".party-support-coverage");
  const results = panel.querySelector(".party-support-table");
  const actButtons = [...panel.querySelectorAll("button[data-act]")];
  const renderAct = act => {
    const scoped = floors.filter(fight => !act || fight.act === act);
    const available = fights.filter(node => !act || node.act === act).length;
    for (const button of actButtons) {
      const active = Number(button.dataset.act) === act;
      button.setAttribute("aria-pressed", String(active));
      button.classList.toggle("active", active);
    }
    selector.innerHTML = `<option value="">All fights</option>${scoped.map(({ floor }) =>
      `<option value="${floor}">Floor ${floor}</option>`).join("")}`;
    selector.disabled = !scoped.length;
    coverage.textContent = `Attributed effects from ${fmtInt(scoped.length)} of ${fmtInt(available)} fights.`;
    const renderSelection = () => {
      const selected = Number(selector.value);
      const visible = scoped.filter(fight => !selected || fight.floor === selected);
      results.innerHTML = table(visible, breakdown.checked);
    };
    selector.onchange = breakdown.onchange = renderSelection;
    renderSelection();
  };
  for (const button of actButtons) button.onclick = () => renderAct(Number(button.dataset.act));
  renderAct(0);
  fadeMoreRight(results);
}

function clearPartyView() {
  detailParty = null;
  rangeParty = null;
}

// How many of a run's cards (or relics) were held after each node, or null where the run
// doesn't say when they came and went.

function partyFloorTable(players, headings, values, average = null) {
  const cells = data => data.map(value => `<td>${value ?? "—"}</td>`).join("");
  const name = p => p.slug ? `<a href="${coopRunHref(p)}">${escapeHtml(p.label)}</a>` : escapeHtml(p.label);
  return `<table class="ft-party-table"><thead><tr><th>Player</th>${headings.map(h => `<th>${h}</th>`).join("")}</tr></thead>
    <tbody>${players.map(p => `<tr><th scope="row">${partyChartSwatch(p)} ${name(p)}</th>${cells(values(p))}</tr>`).join("")}</tbody>
    ${average ? `<tfoot><tr><th scope="row">Avg win</th>${cells(average)}</tr></tfoot>` : ""}</table>`;
}

const partyFightValue = (total, rate) => total == null ? null : `${Math.round(total)}<small> · ${rate.toFixed(1)}/turn</small>`;

function partyHpComparison(players, i, history) {
  const nodes = players.map(p => p.run.timeline?.[i]);
  const fight = nodes.find(n => n && keepFight(n));
  const marker = fight ? players.flatMap((p, j) => nodes[j]?.dmg != null
    ? [{ value: nodes[j].dmg, color: p.color, title: `${p.label}: ${nodes[j].dmg} HP lost` }] : []) : [];
  const scale = Math.max(1, ...nodes.map(n => n?.maxHp || 0), ...marker.map(m => m.value), history?.heavy_wins_dmg || 0);
  const owner = players.find(p => p.self);
  const lane = marker.length ? `<div class="ft-lanelabel">HP lost</div>${tipLane(scale, {
    mid: history?.avg_dmg, good: history?.light_wins_dmg, bad: history?.heavy_wins_dmg,
    markers: marker, what: marker.map(m => m.title).join(", "),
  })}${history ? `<div class="ft-cap">${escapeHtml(owner.label)}’s wins · median ${history.avg_dmg} HP · worst quarter ${history.heavy_wins_dmg} HP</div>${tipKey(null)}` : ""}` : "";
  return lane + partyFloorTable(players, ["Entered", "HP lost", "Healed", "Left with"], p => {
    const n = p.run.timeline?.[i];
    return [n?.hpBefore, n?.dmg, n?.healed,
      n?.hpAfter == null ? null : `${n.hpAfter}${n.maxHp == null ? "" : `<small>/${n.maxHp}</small>`}`];
  });
}

const COOP_BLOCK_NOTICE = '<div class="ft-cap">This fight has no verified block breakdown for every player.</div>';

function partyIncomingComparison(players, rows, average) {
  const table = partyFloorTable(players, ["Arrived", "Blocked", "Healed", "Damage taken", "Per turn vs. win"], p => {
    const r = rows(p);
    if (!r) return [null, null, null, null, null];
    const damage = [r.grossArrived, r.grossBlocked, r.healedAll, r.grossTaken].map(total => partyFightValue(
      total, total == null ? null : total / r.turns));
    return [...damage, keepRatioLabel(keepWinRatio(r.grossRate, r.winGrossRate))];
  }, average?.winGross ? [null, null, null, partyFightValue(average.winGross.total, average.winGross.rate),
    keepRatioLabel(keepWinRatio(average.winGrossRate, average.winGrossRate))] : null);
  return table + (players.some(p => rows(p) && rows(p).grossBlocked === undefined)
    ? COOP_BLOCK_NOTICE : "");
}

// A zero or missing benchmark has no finite damage multiplier.
const keepWinRatio = (own, average) => Number.isFinite(own) && Number.isFinite(average) && average > 0
  ? own / average : undefined;
const keepRatioLabel = value => value == null ? "—" : `${+value.toFixed(2)}×`;
const keepRatioTick = value => `${value}×`;
const KEEP_FIGHT_SCORE_CAP = 4;
const keepFightDamageScore = row => row?.winTotal === undefined ? undefined
  : Math.min(KEEP_FIGHT_SCORE_CAP, (row.winTotal + 1) / (row.total + 1));
const keepFightTurnScore = row => row?.winTurns === undefined ? undefined
  : Math.min(KEEP_FIGHT_SCORE_CAP, row.winTurns / row.turns);
const keepFightScoreLabel = value => value == null ? "—"
  : value >= KEEP_FIGHT_SCORE_CAP ? `≥${KEEP_FIGHT_SCORE_CAP}×` : `${value.toFixed(2)}×`;

function partyChart(id, nodes, players, series, cell, reverse = false, icon = null, extra = {}) {
  const canvas = document.getElementById(id);
  let chart = null;
  const changes = extra.detail ? players.map(p => floorChangeTip(p.run && runFloorChanges(p.run))) : [];
  const tip = context => showFloorTip(context, i => {
    if (!nodes[i]) return "";
    const n = nodes[i];
    const head = floorTipHead(extra.fightRows ? { ...n, enc: n.fight || n.enc } : n) +
      (extra.fightRows ? fightKind(n, extra.fightRows[i]) : "") + (extra.overview?.(i) || "");
    if (extra.compare && (extra.summaryOnly || (!floorTipTouch && matchMedia("(min-width: 761px)").matches))) {
      const pickups = players.map((p, j) => {
        const chips = changes[j]?.(i);
        return chips ? `<div class="ft-party-picks">${partyChartSwatch(p)} ${escapeHtml(p.label)}${chips}</div>` : "";
      }).join("");
      return `${head}<div class="ft-party-overall">${extra.compare(players, i)}${pickups}</div>`;
    }
    if (!extra.detail) return head + `<table>${players.map((p, j) => series[j]
      ? `<tr><td>${partyChartSwatch(p)} ${escapeHtml(p.label)}</td><td>${cell(p, i, series[j][i])}</td></tr>` : "").join("")}</table>`;
    return head + players.map((p, j) => `<details class="ft-party-player" name="ft-party-player"${j === 0 ? " open" : ""}>
      <summary>${partyChartSwatch(p)} ${escapeHtml(p.label)}</summary>
      ${extra.detail(p, i) || '<div class="ft-cap">Player data unavailable.</div>'}${changes[j](i)}
      </details>`).join("");
  });
  const base = iconAxis({ min: 0 });
  const y = { ...base, stacked: false, reverse, ticks: { ...base.ticks, maxTicksLimit: 5 } };
  if (extra.ratioAxis) {
    y.ticks.callback = keepRatioTick;
    const stretch = y.afterDataLimits;
    y.afterDataLimits = scale => { if (stretch) stretch(scale); scale.min = Math.max(0, scale.min); };
  }
  const iconJ = series.findIndex(Boolean);   // icons ride one player's line: the fights are the same for all
  const datasets = [...(extra.lines || []), ...players.map((p, j) => series[j] ? {
    label: p.label, data: series[j], borderColor: p.color, backgroundColor: p.color, pointBackgroundColor: p.color,
    spanGaps: true,
    ...(icon && j === iconJ ? nodePoints(nodes, () => chart, icon) : {}),
  } : null)].filter(Boolean);
  if (extra.fightMarkers) datasets.push(keepDamageMarkers(nodes, extra.fightMarkers, canvas, () => chart));
  const ranges = extra.ranges || [];
  if (ranges.some(Boolean)) {
    const after = y.afterDataLimits;
    y.afterDataLimits = scale => {
      const window = actView(nodes);
      ranges.forEach((mark, i) => {
        if (mark && (!window || (i >= window.from && i <= window.to))) {
          scale.max = Math.max(scale.max, mark.good, mark.bad);
        }
      });
      after?.(scale);
    };
  }
  const plugins = ranges.some(Boolean) ? [makeWinRangePlugin(ranges)] : [];
  chart = new Chart(canvas.getContext("2d"),
    floorChartConfig(nodes, plugins, tip, y, datasets, actWindow(nodes)));
  bindRangeSelect(chart, nodes);
  return chart;
}

// Swap the page's own floor charts for the party's: one line per player, and on "Keeping up, fight by
// fight" one shared 1x line and fight-turns line, since the fight is the same for everyone.
function renderPartyCharts(players) {
  const nodes = players.map(p => p.run.timeline || []).reduce((a, b) => b.length > a.length ? b : a, []);
  const roster = partyRoster(detailOwnerRun);
  const missingRuns = roster.filter(p => !players.some(loaded => loaded.slot === p.slot));
  const unlinked = missingRuns.filter(p => !p.slug).map(p => p.label);
  const unavailable = missingRuns.filter(p => p.slug).map(p => p.label);
  const missingMessage = [
    unlinked.length ? `No linked run upload for ${unlinked.join(", ")}.` : "",
    unavailable.length ? `Couldn't load the linked run for ${unavailable.join(", ")}.` : "",
  ].filter(Boolean).join(" ");
  showKeepNotice("share", missingMessage);
  showKeepNotice("in", missingMessage);
  const pad = v => v ? nodes.map((_, i) => v[i] ?? null) : null;
  const tl = p => p.run.timeline || [];
  const damageSources = partyDamageSources([detailOwnerRun, ...players.map(p => p.run)]);
  const damageTotals = roster.map(p => partyDamageByFloor(damageSources, nodes, p.slot));
  const readings = new Map(players.map(p => [p.slot,
    fightReadings(p.run, tl(p), measuredStrengthByNode(p.run, tl(p)),
      partyDamageByFloor(damageSources, tl(p), p.slot), damageSources)]));
  const benchmarkPlayer = players.findIndex(p => tl(p) === nodes);
  const benchmarkRows = readings.get(players[benchmarkPlayer]?.slot);
  const readingAt = (p, i) => readings.get(p.slot)?.[i];
  const ranges = benchmarkRows ? keepFightRanges(players[benchmarkPlayer].run, nodes, benchmarkRows) : { done: [], taken: [] };
  const historical = (key, ranges, reverse) => ({
    ranges, reverse,
    lines: [{ ...KEEP_AVERAGE_STYLE, data: nodes.map((_, i) => benchmarkRows?.[i]?.[key] ?? null), spanGaps: true }],
  });
  const perFight = pick => players.map(p => readings.get(p.slot)).map(r => r ? pad(r.map(x => {
    const v = x ? pick(x) : null;
    return v === undefined || Number.isNaN(v) ? null : v;
  })) : null);
  const has = series => series.some(v => v && v.some(x => x != null));
  const count = (p, i, v) => v ?? "–";
  const dropCanvas = id => {
    const old = floorCharts().find(c => c && c.canvas.id === id);
    if (!old) return;
    old.destroy();
    detailKeepCharts = detailKeepCharts.filter(c => c !== old);
    if (old === detailHpChart) detailHpChart = null;
    if (old === detailGoldChart) detailGoldChart = null;
    if (old === detailDeckChart) detailDeckChart = null;
    if (old === detailRelicChart) detailRelicChart = null;
  };
  // Returns the new chart, or null (leaving the page's own) when nobody has figures for it.
  const build = (id, legendId, series, cell, reverse, icon = null, extra = {}, chartPlayers = players) => {
    if (!has(series) && !extra.recordedOnly) return null;
    dropCanvas(id);
    const shared = (extra.lines || []).map(keepLegendEntry).join("");
    const range = extra.ranges?.some(Boolean) ? rangeKey("Best to worst quarter of wins", extra.reverse) : "";
    const legend = chartPlayers.filter((_, i) => series[i]?.some(v => v != null)).map(partyChartLabel).join("");
    document.getElementById(legendId).innerHTML = `<div class="fl-items">${legend}${shared}${range}</div>`;
    return partyChart(id, nodes, chartPlayers, series, cell, reverse, icon, extra);
  };

  const owner = players.find(p => p.self);
  const hpWins = owner ? hpWinsByNode(owner.run, tl(owner)) : [];
  const hp = build("detail-hp-chart", "detail-hp-legend", players.map(p => pad(tl(p).map(n => n.hpAfter ?? null))),
    (p, i, v) => v == null ? "-" : `${v}${tl(p)[i]?.maxHp == null ? "" : `<small>/${tl(p)[i].maxHp}</small>`}`, false,
    (n, key) => n.type === "boss" || HP_ICON_KEYS.has(key) || (key === "unknown" && !!n.enc), {
      compare: (party, i) => partyHpComparison(party, i, hpWins[i]),
      detail: (p, i) => {
        const node = tl(p)[i];
        if (node?.hpAfter == null || node.maxHp == null) return "";
        const history = !p.self && p.slug && keepFight(node)
          ? `<div class="ft-cap"><a href="${coopRunHref(p)}">See personal win history on their profile</a></div>` : "";
        return hpTip(p.run, node, p.self ? hpWins[i] : null, false, p.color) + history;
      },
    });
  if (hp) detailHpChart = hp;
  const gold = build("detail-gold-chart", "detail-gold-legend", players.map(p => pad(tl(p).map(n => n.gold ?? null))), count, false,
    (n, key) => GOLD_ICON_KEYS.has(key));
  if (gold) detailGoldChart = gold;
  // Keeping up, fight by fight: score damage taken per player and fight turns once for the party.
  const fightIcon = (n, key) => n.type === "boss" || n.type === "elite" || key === "monster" || key === "elite" || key === "unknown_elite" || (key === "unknown" && !!n.enc);
  const turnsShare = nodes.map((_, i) => {
    for (const r of readings.values()) {
      const score = keepFightTurnScore(r?.[i]);
      if (score !== undefined) return score;
    }
    return null;
  });
  const share = build("detail-keep-share-chart", "detail-keep-share-legend",
    perFight(keepFightDamageScore),
    (p, i, v) => keepFightScoreLabel(v), false, fightIcon, {
      ratioAxis: true,
      fightRows: benchmarkRows,
      lines: [
        { ...KEEP_AVERAGE_STYLE, data: nodes.map(() => 1) },
        { ...KEEP_TURN_STYLE, data: turnsShare, spanGaps: true },
      ],
      compare: (party, i) => {
        const r = benchmarkRows?.[i];
        const turns = r?.winTurns === undefined ? "" :
          `<div class="ft-cap">Fight turns <b>${r.turns}</b> · Score ${keepFightScoreLabel(turnsShare[i])} · Avg win ${+r.winTurns.toFixed(1)}</div>`;
        return turns + partyFloorTable(party, ["Damage taken", "Score"], p => {
          const row = readingAt(p, i);
          return [row?.total, keepFightScoreLabel(keepFightDamageScore(row))];
        }, r?.winTotal === undefined ? null : [Math.round(r.winTotal), keepFightScoreLabel(1)]);
      },
      detail: (p, i) => { const row = readingAt(p, i); return row && keepShareTip(row, p.color); },
    });
  if (share) document.getElementById("detail-keep-share-picks").style.display = "none";
  const damageReadings = roster.map(p => fightReadings(detailOwnerRun, nodes, null, damageTotals[p.slot]));
  const damageRates = damageTotals.map(data => {
    const rates = data.map((damage, i) => damage == null ? null : damage / nodes[i].turns);
    return rates.some(v => v != null) ? rates : null;
  });
  const partyDamage = partyDamageFallback(players[benchmarkPlayer]?.run || detailOwnerRun, nodes, damageSources, damageTotals);
  document.getElementById("detail-keep-damage-caption").textContent = partyDamageCaption(partyDamage);
  const damageHistory = partyDamageHistory(historical("ask", ranges.done, false), partyDamage);
  showKeepNotice("damage", partyDamage.notice, partyDamage.linkMod);
  const keep = [
    share,
    build("detail-keep-in-chart", "detail-keep-in-legend", perFight(r => keepWinRatio(r.grossRate, r.winGrossRate)),
      (p, i, v) => keepRatioLabel(v), true, fightIcon, {
        lines: [{ ...KEEP_AVERAGE_STYLE, spanGaps: true, data: nodes.map(() => 1) }],
        ratioAxis: true, ranges: ranges.taken, fightRows: benchmarkRows,
        compare: (party, i) => partyIncomingComparison(party, p => readingAt(p, i), benchmarkRows?.[i]),
        detail: (p, i) => { const row = readingAt(p, i); return row && keepIncomingTip(row, true); } }),
    build("detail-keep-damage-chart", "detail-keep-damage-legend", damageRates,
      (p, i, value) => value == null ? "No data" : `${value.toFixed(1)} / turn (${damageTotals[p.slot][i]} HP)`,
      false, null, { ...damageHistory, lines: [...damageHistory.lines, ...partyDamage.chartLines],
        recordedOnly: true, fightRows: benchmarkRows, overview: partyDamage.tip, summaryOnly: partyDamage.partySize > 1,
        fightMarkers: nodes.map((_, i) => damageHistory.lines[0]?.data[i] ??
          (partyDamage.partySize > 1 ? partyDamage.rates[i] : damageRates.find(series => series?.[i] != null)?.[i])),
        compare: (party, i) => {
          const r = benchmarkRows?.[i];
          if (partyDamage.partySize > 1) return partyDamageBenchmarkTip(r, partyDamage.partySize);
          const table = partyFloorTable(party, ["Damage done", "Fight turns"], p => {
            const row = damageReadings[p.slot]?.[i];
            return [partyFightValue(row?.damageDone, row?.doing), row?.turns];
          }, r?.ask === undefined ? null : [partyFightValue(r.pool, r.ask), +r.winTurns.toFixed(1)]);
          return table;
        },
        detail: (p, i) => {
          const row = damageReadings[p.slot]?.[i];
          if (!row) return "";
          const seatOnly = !p.self && !p.slug && row.doing !== undefined
            ? '<div class="ft-cap">Damage attributed to this party seat.</div>' : "";
          return keepDamageTip(row, true, p.color) + seatOnly;
        } },
      roster.map(p => ({ ...p, run: players.find(player => player.slot === p.slot)?.run }))),
  ];
  detailKeepCharts.push(...keep.filter(Boolean));
  const playVisible = renderPartyPlayCharts(roster, nodes, damageSources);
  renderPartyFloorPanels(players);
  // The HP chart lives in the keep box, which the owner's own copy may have hidden.
  if (hp || keep.some(Boolean) || playVisible) document.getElementById("detail-keep-box").style.display = "";
}

// One player's chart in the party breakdown: a button in the player's heading opens it large.
function addPartyChartExpand(panel, section, player) {
  addChartExpand(panel.querySelector("h4"), `${section} · ${player}`,
    () => [panel.querySelector(".floor-legend"), panel.querySelector(".chart-wrap")]);
}

function renderPartyPlayCharts(roster, nodes, sources) {
  closeChartExpand();
  const metrics = [
    ["draw", KEEP_LINES.drawn], ["played", KEEP_LINES.played],
    ["listPrice", { label: "Printed energy cost", color: KEEP_LINES.energy.color }],
    ["spent", KEEP_ENERGY_SPENT],
  ];
  const rows = roster.map(player => {
    const plays = nodes.map(node => partyPlayAt(sources, node, player.slot));
    const gained = nodes.map(node => resourceRate(partyResourcesAt(sources, node, player.slot), "gained"));
    return { plays, gained };
  });
  if (rows.some(({ gained }) => gained.some(Number.isFinite))) metrics.push(["gained", KEEP_RESOURCE_LINES.gained]);
  const series = rows.map(({ plays, gained }) => metrics.map(([key]) => key === "gained" ? gained :
    plays.map(play => Number.isFinite(play?.[key]) ? play[key] : null)));
  const values = series.flat(2).filter(value => value != null);
  const visible = values.length > 0;
  const container = document.getElementById("detail-keep-play-party");
  document.getElementById("detail-keep-play").style.display = visible ? "" : "none";
  document.getElementById("detail-keep-play-none").style.display = visible ? "none" : "";
  if (!visible) return false;

  const lines = metrics.map(([, metric]) => ({
    label: metric.label, borderColor: metric.color, backgroundColor: metric.color,
    spanGaps: true,
    ...metric.style,
  }));
  const legend = `<div class="floor-legend"><div class="fl-items">${lines.map(keepLegendEntry).join("")}</div></div>`;
  container.innerHTML = `<p class="chart-caption">Each point is a fight average per turn. All players use the same scale.</p>
    <div class="party-play-charts"></div>`;
  const charts = container.querySelector(".party-play-charts");
  const max = Math.max(1, Math.ceil(Math.max(...values) * 1.05));
  roster.forEach((player, i) => {
    const panel = document.createElement("section");
    const datasets = lines.map((line, j) => ({ ...line, data: series[i][j] }));
    const recorded = datasets.some(line => line.data.some(value => value != null));
    panel.className = "party-floor-player";
    panel.style.setProperty("--player-color", player.color);
    panel.innerHTML = `<h4 class="party-member">${partyPlayerName(player)}</h4>` + (recorded
      ? `${legend}<div class="chart-wrap"><canvas role="img" aria-label="Energy and cards per turn for ${escapeHtml(player.label)}"></canvas></div>`
      : '<p class="chart-caption">No per-turn log for this player.</p>');
    charts.append(panel);
    if (!recorded) return;
    addPartyChartExpand(panel, "Energy and cards per turn", player.label);
    const tip = context => showFloorTip(context, floor => {
      const values = datasets.map(line => {
        const value = line.data[floor];
        return `<tr><td>${swatch(line.borderColor)}${line.label}</td><td><b>${value?.toFixed(1) ?? "—"}</b></td></tr>`;
      }).join("");
      return floorTipHead({ ...nodes[floor], enc: nodes[floor].fight || nodes[floor].enc }) +
        `<div class="ft-cap">${escapeHtml(player.label)} · Per turn</div><table>${values}</table>`;
    });
    const chart = new Chart(panel.querySelector("canvas"),
      floorChartConfig(nodes, [], tip, { min: 0, max, stacked: false, ticks: { maxTicksLimit: 5 } }, datasets, actWindow(nodes)));
    bindRangeSelect(chart, nodes);
    detailKeepCharts.push(chart);
  });
  return true;
}

// Composition keeps the single-player detail in separate plots, so line and band
// colors retain their meaning. The phone selector is shared by all three charts.
let partyBreakdownRun = null, partyBreakdownIndex = 0, partyFloorPanels = [];

function clearPartyFloorPanels() {
  closeChartExpand();
  partyFloorPanels.forEach(({ chart }) => chart.destroy());
  partyFloorPanels = [];
  document.querySelectorAll(".party-floor-grid, .party-floor-focus").forEach(el => el.remove());
  document.querySelectorAll(".party-floor-active").forEach(el => el.classList.remove("party-floor-active"));
}

function applyPartyPanelAct() {
  partyFloorPanels.forEach(({ chart, nodes }) => {
    const view = actWindow(nodes);
    Object.assign(chart.options.scales.x, { min: view.min, max: view.max, offset: !!view.offset });
    chart.update("none");
  });
}

function floorChangeTip(changes, synergies = []) {
  const name = ([id], relic) => relic ? relicInfo(id)?.title || fmtRelicLabel(id) : cardInfo(id)?.title || fmtCardLabel(id);
  const chips = (list, relic, links) => list.map(c => {
    const src = relic ? relicImgSrc(c[0]) : cardImgSrc(c[0]);
    const labels = !relic && c[2] > 0 ? links?.get(c[0]) : null;
    const synergy = labels ? `<small class="ft-synergy">Synergy · ${[...labels].map(escapeHtml).join(", ")}</small>` : "";
    return `<span class="strength-chip ${c[2] < 0 ? "loss" : "gain"}" data-pick="${relic ? "relic" : "card"}:${c[0]}${relic ? "" : ":" + +c[1]}">` +
      `${src ? `<img src="${src}" alt="" loading="lazy">` : ""}<span>${c[2] > 0 ? "+" : c[2] < 0 ? "−" : "↑"} ${name(c, relic)}${c[1] ? "+" : ""}${synergy}</span></span>`;
  }).join("");
  return i => {
    const s = i ? changes?.[i] : null;
    const cards = s?.cards || [];
    const links = synergies[i];
    const pickups = links ? [...links.keys()].filter(id => !cards.some(c => c[0] === id && c[2] > 0))
      .map(id => [id, false, 1]) : [];
    const html = chips([...cards, ...pickups], false, links) + chips(s?.relics || [], true);
    return html ? `<div class="strength-chips">${html}</div>` : "";
  };
}

function deckSynergyPickups(run, nodes) {
  const deck = run.finalDeck || [];
  const links = deckLinks(deck, run.finalRelics || []);
  const byFloor = new Map();
  const openingPicks = nodes.find(n => n.floor === 0)?.cardsRewarded || [];
  if (links.length) deck.forEach((card, i) => {
    const floor = run.deckAdded[i];
    const row = cardSynergyRow(card, DATA.synergy);
    if (!(floor > 0) || !row) return;
    // The game also timestamps starting Basic cards at floor 1.
    if (floor === 1 && cardInfo(card.id)?.rarity === "Basic" && !openingPicks.includes(card.id)) return;
    const keys = links.filter(({ key, feeders, users }) =>
      (row[0].includes(key) && users.some(user => user.id !== card.id)) ||
      (row[1].includes(key) && feeders.some(feeder => feeder.id !== card.id))).map(({ key }) => synergyLabel(key));
    if (!keys.length) return;
    if (!byFloor.has(floor)) byFloor.set(floor, new Map());
    const cards = byFloor.get(floor);
    cards.set(card.id, new Set([...(cards.get(card.id) || []), ...keys]));
  });
  return nodes.map(n => byFloor.get(n.floor + 1));
}

const DECK_SYNERGY_COLOR = "#c9a2ff";
const deckSynergyLegend = `<div class="fl-items"><span class="fl-item"><span class="fl-diamond" aria-hidden="true"></span>Final deck synergy</span></div>`;
const deckSynergyPoints = (links, counts) => links.some(Boolean) ? [{
  label: "Final deck synergy", showLine: false, pointStyle: "rectRot",
  pointBackgroundColor: DECK_SYNERGY_COLOR, pointBorderColor: "#16142a", pointBorderWidth: 1,
  pointRadius: 6, pointHoverRadius: 7, order: -1,
  data: links.map((cards, i) => cards ? Math.max(...Object.values(counts).map(values => values[i])) : null),
}] : [];

// Types holding the same count would draw on top of each other, hiding all but one, so
// tied lines are nudged apart. Only the drawn points move: tips read the real counts.
function spreadTiedLines(keys, counts) {
  const gap = Math.max(1, ...keys.flatMap(k => counts[k])) / 50;
  return Object.fromEntries(keys.map(key => [key, counts[key].map((value, i) => {
    const tied = keys.filter(k => counts[k][i] === value);
    // A tie at zero spreads upward only, so no line drops below the axis.
    return value + (tied.indexOf(key) - (value ? (tied.length - 1) / 2 : 0)) * gap;
  })]));
}

// Attack and Skill look alike to a red-green colourblind eye and their lines cross, so Skill is dashed.
const DECK_DASH = { Skill: [6, 4] };

function renderPartyComposition(run, panel) {
  const nodes = run.timeline || [];
  if (!nodes.length || !run.deckAdded) return;
  const T = DECK_GROUPS.type;
  const items = heldItems(run.finalDeck || [], run.deckAdded, run.cardsLost || []);
  const counts = countsByFloor(nodes, items, T);
  const totals = floorTotals(nodes, counts, T.order);
  const keys = usedKeys(counts, T.order);
  const synergies = deckSynergyPickups(run, nodes);
  const points = deckSynergyPoints(synergies, counts);
  const changed = floorChangeTip(runFloorChanges(run), synergies);
  const drawn = spreadTiedLines(keys, counts);
  const datasets = keys.map(key => ({
    label: key, data: drawn[key], borderColor: T.color[key], pointBackgroundColor: T.color[key], borderDash: DECK_DASH[key] || [],
  }));
  const tip = context => showFloorTip(context, i => {
    const table = keys.filter(key => counts[key][i] > 0).map(key =>
      `<tr><td style="color:${T.color[key]}">${key}</td><td>${counts[key][i]}</td></tr>`).join("");
    return `${floorTipHead(nodes[i], totals[i], "cards")}<table>${table}</table>${changed(i)}`;
  });
  const chart = new Chart(panel.querySelector("canvas"),
    floorChartConfig(nodes, [floorDotDensity], tip, { min: 0, stacked: false }, [...datasets, ...points]));
  panel.querySelector(".floor-legend").innerHTML = floorLegendRow("Type", keys, T.color) + (points.length ? deckSynergyLegend : "");
  bindRangeSelect(chart, nodes);
  return chart;
}

function renderPartyFloorPanels(players) {
  partyBreakdownIndex = Math.min(partyBreakdownIndex, players.length - 1);
  for (const [id, render] of [
    ["detail-keep-deck", renderPartyComposition],
    ["detail-deck-box", renderDetailDeckChart],
    ["detail-relic-box", renderDetailRelicChart],
  ]) {
    const box = document.getElementById(id);
    const grid = document.createElement("div");
    grid.className = "party-floor-grid";
    const picker = document.createElement("div");
    picker.className = "party-toggle party-floor-focus";
    picker.setAttribute("role", "group");
    picker.setAttribute("aria-label", "Breakdown player");
    picker.innerHTML = `<span>Breakdown</span>${players.map((player, i) =>
      `<button type="button" value="${i}">${escapeHtml(player.label)}</button>`).join("")}`;
    picker.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      partyBreakdownIndex = Number(button.value);
      showPartyBreakdown();
      closeFloorTip();
    });
    box.style.display = "";
    box.classList.add("party-floor-active");
    box.append(picker, grid);
    const charts = [];
    players.forEach((player, i) => {
      const panel = document.createElement("section");
      panel.className = "party-floor-player";
      panel.dataset.player = i;
      panel.style.setProperty("--player-color", player.color);
      panel.innerHTML = `<h4 class="party-member">${charIconHtml(player.char)}<span class="party-name">${escapeHtml(player.label)}</span></h4>
        <div class="floor-legend" data-chart-part="legend"></div>
        <div class="chart-wrap" data-chart-part="box"><canvas data-chart-part="chart"></canvas></div>`;
      grid.append(panel);
      const chart = render(player.run, panel);
      if (chart) {
        addPartyChartExpand(panel, chartExpandTitle(box.querySelector("h2, h3")), player.label);
        charts.push(chart);
        partyFloorPanels.push({ chart, nodes: player.run.timeline });
      } else {
        panel.querySelector(".chart-wrap").hidden = true;
        panel.insertAdjacentHTML("beforeend", "<p>Floor data unavailable for this player.</p>");
      }
    });
    if (charts.length) {
      // Share the full-run Y range before limiting the X axis to the selected act.
      const min = Math.min(...charts.map(chart => chart.scales.y.min));
      const max = Math.max(...charts.map(chart => chart.scales.y.max));
      charts.forEach(chart => {
        Object.assign(chart.options.scales.y, { min, max, afterDataLimits: undefined });
      });
    }
  }
  applyPartyPanelAct();
  showPartyBreakdown();
}

function showPartyBreakdown() {
  document.querySelectorAll(".party-floor-focus button").forEach(button =>
    button.setAttribute("aria-pressed", String(Number(button.value) === partyBreakdownIndex)));
  document.querySelectorAll(".party-floor-grid > .party-floor-player").forEach(panel =>
    panel.toggleAttribute("data-inactive", Number(panel.dataset.player) !== partyBreakdownIndex));
}

// ---- Timeline ----

// Pre-compute avg damage per encounter across all runs (uses fights[] which covers elites/bosses;
// for regular monsters we fall back to scanning timeline arrays).
const _encAvgDmg = (() => {
  const sums = {}, counts = {};
  DATA.runsData.filter(playsLikeNormal).forEach(r => {
    (r.fights || []).forEach(f => {
      if (!f.enc) return;
      sums[f.enc] = (sums[f.enc] || 0) + f.dmg;
      counts[f.enc] = (counts[f.enc] || 0) + 1;
    });
    // Also capture regular monsters from timeline
    (r.timeline || []).forEach(n => {
      if (!n.enc || n.type === "elite" || n.type === "boss") return;
      sums[n.enc] = (sums[n.enc] || 0) + n.dmg;
      counts[n.enc] = (counts[n.enc] || 0) + 1;
    });
  });
  const out = {};
  Object.keys(sums).forEach(k => { out[k] = sums[k] / counts[k]; });
  return out;
})();

function fmtNodeLabel(id) {
  if (!id) return "";
  if (DATA.encLabels && DATA.encLabels[id]) return DATA.encLabels[id];
  return titleCaseId(id.replace(/^[A-Z]+\./, "").replace(/_EVENT(_V\d)?_ENCOUNTER$/, ""));
}

function cardImgSrc(id) {
  if (!id || !DATA.cardImages) return null;
  let stem = id.replace(/^CARD\./, "").toLowerCase();
  if (DATA.cardImageOverrides && DATA.cardImageOverrides[stem]) stem = DATA.cardImageOverrides[stem];
  return DATA.cardImages[stem] || null;
}

const _TYPE_COLORS = {
  Attack: "#a03030",
  Skill:  "#2a5a8a",
  Power:  "#5a3a8a",
  Curse:  "#4a3828",
  Status: "#3a3a28",
};
const _TYPE_DEFAULT = "#3f4147";

function cardTypeColor(id) {
  const info = cardInfo(id);
  return _TYPE_COLORS[info?.type] || _TYPE_DEFAULT;
}

// A card face's height over its width, if one hasn't rendered to measure.
const NT_CARD_ASPECT = 1.37;
const NT_CARD_GAP = 4; // .nt-cardrow's gap, px
// Most cards a row holds. Past this a floor with a long reward/skip list made
// a hover panel that covered most of a wide desktop window.
const NT_MAX_COLS = 5;
// Gap kept to the window's edge, and the least room beside a node (content
// width, px) that is worth anchoring the tooltip there for.
const NT_EDGE = 8;
const NT_MIN_ANCHOR_W = 260;

// Sizes a card-bearing node tooltip to the room the window actually has:
// picks how many cards a row holds (at most NT_MAX_COLS) and how wide each is,
// so the cards are as big as possible -- up to --card-l -- while the whole
// tooltip fits on screen. It can't be scrolled (hovering is all it takes to
// show it), so height matters as much as width. Runs each time a tooltip
// opens and on resize, which is also what browser zoom fires.
function fitNodeTooltip(tip, node = tip.closest(".node-card")) {
  const rows = [...tip.querySelectorAll(".nt-cardrow")];
  if (!rows.length) {
    // A text-only tooltip hangs centred under its node, above it when the window ends below, and
    // is held inside the window (a phone's left or right column would run it off that edge).
    // Fixed to the window while it is open, so the page's own clipping can't cut it.
    tip.style.position = "fixed";
    tip.style.transform = "none";
    tip.classList.add("nt-measuring");
    const res = placePopup(tip, node, { sides: ["below", "above"], gap: 4, margin: NT_EDGE });
    // Above the node it sits flush: the hover bridge strip below it would add a scrollbar to the box.
    if (res.side === "above") placePopup(tip, node, { sides: ["above"], gap: 0, margin: NT_EDGE });
    tip.classList.remove("nt-measuring");
    return;
  }
  // Laid out (unseen) while measuring: on mouseover the browser hasn't
  // applied :hover yet, so the tooltip may still be display:none.
  tip.classList.add("nt-measuring");
  const face = tip.querySelector(".nt-cardface");
  const aspect = face && face.offsetWidth ? face.offsetHeight / face.offsetWidth : NT_CARD_ASPECT;
  // The widest a card gets: the large card-face size (--card-l), resolved to px for this window size.
  const probe = document.createElement("div");
  probe.style.cssText = "position:absolute;visibility:hidden;width:var(--card-l)";
  document.body.appendChild(probe);
  const maxCardW = probe.offsetWidth;
  probe.remove();
  // Everything but the cards: the text lines, padding and border.
  rows.forEach(r => { r.style.display = "none"; });
  const textH = tip.offsetHeight;
  rows.forEach(r => { r.style.display = ""; });
  const cs = getComputedStyle(tip);
  // The window below the sticky bars is all it may use: more than that would sit under them.
  const free = viewportSize().vh - Math.max(NT_EDGE, stickyClearance() + 6) - NT_EDGE;
  const chromeW = tip.offsetWidth - tip.clientWidth + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
  // Beside its node when there's room: the tooltip touches the node, so the
  // pointer can move straight from one into the other (to hover a card) without
  // crossing a gap that would close it. Only the room on the roomier side
  // counts. Too narrow for that (a phone) and it stays centred on the screen.
  const nr = node.getBoundingClientRect();
  const sideRoom = Math.max(document.documentElement.clientWidth - nr.right, nr.left) - NT_EDGE;
  const anchored = sideRoom - chromeW >= NT_MIN_ANCHOR_W;
  const roomW = Math.min(parseFloat(cs.maxWidth), anchored ? sideRoom : Infinity) - chromeW;
  const roomH = Math.min(parseFloat(cs.maxHeight), free) - textH;
  tip.classList.remove("nt-measuring");

  const counts = rows.map(r => r.children.length);
  let best = { cols: 1, w: 0 };
  for (let cols = 1; cols <= Math.min(NT_MAX_COLS, Math.max(...counts)); cols++) {
    const lines = counts.reduce((n, c) => n + Math.ceil(c / cols), 0);
    const w = Math.min(maxCardW,
      (roomW - (cols - 1) * NT_CARD_GAP) / cols,
      (roomH - (lines - rows.length) * NT_CARD_GAP) / lines / aspect);
    // >=: on a tie, more per row -- fewer, wider rows suit a landscape screen.
    if (w >= best.w - 0.5) best = { cols, w };
  }
  tip.style.setProperty("--nt-cols", best.cols);
  tip.style.setProperty("--nt-card-w", `${Math.floor(best.w)}px`);

  tip.classList.toggle("nt-anchored", anchored);
  if (!anchored) {
    tip.style.left = tip.style.top = "";
    return;
  }
  // Sized now, so its real box can be placed: right of the node, else left (overlapping it by a pixel,
  // so the pointer crosses without a gap), vertically centred on it but kept in the window below the
  // sticky bars (it is always tall enough that the node stays alongside it).
  const place = () => {
    tip.classList.add("nt-measuring");
    placePopup(tip, { left: nr.left + 1, right: nr.right - 1, top: nr.top, bottom: nr.bottom },
      { sides: ["right", "left"], gap: 0, margin: NT_EDGE, scrollable: true });
    tip.classList.remove("nt-measuring");
  };
  place();
  // The card faces' art loads after the tooltip opens and can make it taller than the cards were sized for.
  watchPopup(tip, place);
}

// The open tooltip is the hovered or focused node's; fit it as it opens.
let _fittedNode = null;
function fitNodeTooltipOf(nodeCard) {
  _fittedNode = nodeCard;
  const tip = nodeCard?.querySelector(".node-tooltip");
  if (tip) fitNodeTooltip(tip);
}
document.addEventListener("mouseover", e => {
  const nodeCard = e.target.closest?.(".node-card");
  // Entering a node from outside always fits again: the page may have scrolled since the last fit.
  if (nodeCard && (nodeCard !== _fittedNode || !nodeCard.contains(e.relatedTarget))) fitNodeTooltipOf(nodeCard);
  else if (!nodeCard) _fittedNode = null;
});
document.addEventListener("focusin", e => {
  const nodeCard = e.target.closest?.(".node-card");
  if (nodeCard) fitNodeTooltipOf(nodeCard);
});
// A node's box is hoverable (it holds cards) and sits over the neighbouring nodes on its side. Once the
// pointer is inside the box the box is what it is on: it can travel straight on into the box along the
// node row, at any speed, however many nodes lie under it. Nothing is needed for that (the box is part of
// its node's hover), and nothing may take it away: the neighbour on the box's side is reached only from
// outside the box; the one on the other side opens its own box as the pointer slides onto it.
// Anchored tooltips are placed from where the node sat; scrolling moves it.
window.addEventListener("scroll", () => { _fittedNode = null; }, { passive: true });
// The text-only ones are fixed to the window too: after a scroll (of the page or of a map that scrolls
// sideways) the node under the pointer is fitted again. The ones with cards are sized as well as placed,
// which is too much work per scroll frame: they are fitted again when the node is next entered.
let _ntScrollFrame = 0;
document.addEventListener("scroll", () => {
  if (_ntScrollFrame) return;
  _ntScrollFrame = requestAnimationFrame(() => {
    _ntScrollFrame = 0;
    const open = document.querySelector(".node-card:hover, .node-card:focus");
    if (open && !open.querySelector(".node-tooltip .nt-cardrow")) fitNodeTooltipOf(open);
  });
}, { capture: true, passive: true });
window.addEventListener("resize", () => {
  const open = document.querySelector(".node-card:hover, .node-card:focus");
  if (open) fitNodeTooltipOf(open);
});

// The tooltip's cards are small so a floor's whole list fits, which leaves
// their text too small to read. Hovering (or tapping) one pops it at full size
// beside it through the shared card pop (cardPopAttrs on .nt-cardface, see
// js/item-tips.js): it ignores the pointer, so the tooltip stays open.

// A relic or potion in a floor tooltip: the full tooltip (portrait, rarity,
// description) as it shows elsewhere, in the shared floating box on <body> so
// the floor tooltip's own clipping can't cut it.
document.addEventListener("mouseover", e => {
  const chip = e.target.closest?.(".node-tooltip [data-pick]");
  if (!chip) return;
  const [kind, id] = chip.dataset.pick.split(":");
  // Passive: the box opens over the tooltip's lower rows, and one the pointer
  // can land on would take the hover from the floor tooltip and close it.
  showFloatingHtmlTooltip(chip, kind === "potion" ? buildPotionTooltip(id) : buildRelicTooltip(id), true);
});
document.addEventListener("mouseout", e => {
  const chip = e.target.closest?.(".node-tooltip [data-pick]");
  if (chip && !chip.contains(e.relatedTarget)) hideFloatingHtmlTooltip();
});

// Shared by the map and the final-deck choice preview. `stack` shows equal ids
// as one face, at the first one's position, with a copy count.
function nodeCardRow(ids, dim = false, bought = [], selected = null, stack = false) {
  const copies = new Map();
  if (stack) {
    ids.forEach(id => copies.set(id, (copies.get(id) || 0) + 1));
    ids = [...copies.keys()];
  }
  const face = (id, dimmed, purchased, card = {}) => {
    const n = copies.get(id) || 1;
    const { upgrade = 0, props } = card;
    const art = renderCardFace(id, upgrade, "l", { props, deferred: !!selected });
    if (art) {
      return `<div class="nt-cardface${dimmed ? " nt-cardface-dim" : ""}${purchased ? " nt-cardface-bought" : ""}" data-card="${id}" ${cardPopAttrs(id, upgrade, props)}${selected ? ' tabindex="0"' : ""}>${art}${n > 1 ? `<span class="tile-count">×${n}</span>` : ""}</div>`;
    }
    return `<div class="${dimmed ? "nt-skipped" : "nt-reward-card"}"${selected ? ` tabindex="0" ${cardPopAttrs(id, upgrade, props)}` : ""}>${fmtCardLabel(id)}${n > 1 ? ` ×${n}` : ""}${purchased ? ` <span class="nt-bought-tag">bought</span>` : ""}</div>`;
  };
  if (!ids.length && !bought.length) return "";
  return `<div class="nt-cardrow">${bought.map(id => face(id, false, true, selected || undefined)).join("")}${ids.map(id => face(id, dim, false, !dim && selected || undefined)).join("")}</div>`;
}

// What a floor's tooltip lists: the room (HP, gold, fight, rest choice), the
// cards, relics and potions gained, offered, skipped or removed, and the help
// line. `gained` is this floor's list from floorCardsGained: cards that entered
// the deck there without being picked or bought.
function buildNodeTooltip(node, run = {}, gained = []) {
  // Small art beside each named item, so a floor's rewards read at a glance
  // instead of as a wall of text. Cards get the real card face; relics and
  // potions get their own icons.
  const fmtPotion = fmtPotionLabel;
  // `pick` ("relic:ID" / "potion:ID") makes hovering the chip show the item's
  // full tooltip, as it does elsewhere (see the mouseover listener above).
  const iconRow = (cls, src, label, extra = "", pick = "") =>
    `<div class="${cls} nt-item"${pick ? ` data-pick="${pick}"` : ""}>${src ? `<img loading="lazy" class="nt-item-icon" src="${thumbSrc(src)}" alt="">` : ""}<span>${label}</span>${extra}</div>`;
  const relicChip  = (cls, id) => iconRow(cls, relicImgSrc(id),  fmtRelicLabel(id), "", `relic:${id}`);
  const potionChip = (cls, id) => iconRow(cls, potionImgSrc(id), fmtPotion(id),      "", `potion:${id}`);
  // Relics and potions share one wrapping row (it wraps at the width the cards
  // or text set, never widening the tooltip) instead of one line apiece.
  const itemRow = chips => chips.length ? `<div class="nt-itemrow">${chips.join("")}</div>` : "";
  const lines = [];
  lines.push(`<div class="nt-floor">Floor ${node.floor + 1}</div>`);

  const hpStr  = `${node.hpAfter}/${node.maxHp} HP`;
  const goldStr = node.gold != null ? `  ·  ${fmtInt(node.gold)} Gold` : "";
  lines.push(`<div class="nt-hp-gold">${hpStr}${goldStr}</div>`);

  if (node.enc) {
    lines.push(`<div class="nt-enc">${fmtNodeLabel(node.enc)}</div>`);
  }
  // Deferred: this tooltip is built for every node up front and hidden, so its art loads when it opens (item-tips.js loadTooltipArtNear).
  lines.push(encounterArtHtml(node.fight || node.enc, true));
  if (node.dmg > 0) {
    lines.push(`<div class="nt-dmg">${node.dmg} Damage</div>`);
  }
  if (!detailForeign && node.enc && node.enc.startsWith("ENCOUNTER.") && _encAvgDmg[node.enc] != null) {
    lines.push(`<div class="nt-avg-dmg">(${Math.round(_encAvgDmg[node.enc])} dmg taken on avg)</div>`);
  }
  if (node.healed > 0) {
    lines.push(`<div class="nt-heal">Healed for ${node.healed} HP</div>`);
  }
  if (node.turns > 0) {
    lines.push(`<div class="nt-turns">${node.turns} Turn${node.turns !== 1 ? "s" : ""}</div>`);
  }
  if (node.restChoice) {
    const rc = node.restChoice;
    const upgNames = (node.upgradedCards || []).map(id => fmtCardLabel(id)).join(", ");
    const rcLabel = rc === "HEAL" ? "Rest (Heal)"
      : rc === "SMITH" ? (upgNames ? `Smith — ${upgNames}` : "Smith (upgrade a card)")
      : rc.charAt(0) + rc.slice(1).toLowerCase();
    lines.push(`<div class="nt-rest">${rcLabel}</div>`);
  }

  const isShop = node.type === "shop";
  const removed = node.cardsRemoved || [];
  // Not dimmed: a removal really happened (at a shop it is a purchase).
  const pushRemoved = () => {
    if (!removed.length) return;
    lines.push(`<div class="nt-section">${removed.length > 1 ? "Cards" : "Card"} removed:</div>`);
    lines.push(nodeCardRow(removed));
  };

  if (isShop) {
    // Cards: bought (highlighted) + for sale (dimmed)
    const cardsBought  = node.cardsBought  || [];
    const cardsForSale = node.cardsSkipped || [];
    if (cardsBought.length + cardsForSale.length > 0) {
      lines.push(`<div class="nt-section">Cards offered:</div>`);
      lines.push(nodeCardRow(cardsForSale, true, cardsBought));
    }
    const shopRewards = [...(node.cardsRewarded || []), ...gained];
    // Relics and potions handed over in the shop, not paid for. A potion that may have been either is
    // listed with them, unhighlighted.
    const givenChips = [
      ...(node.relicsRewarded  || []).map(id => relicChip("nt-reward-relic", id)),
      ...(node.potionsRewarded || []).map(id => potionChip("nt-reward-card", id)),
      ...(node.potionsUntold   || []).map(id => potionChip("nt-reward-card", id)),
    ];
    if (shopRewards.length || givenChips.length) {
      lines.push(`<div class="nt-section">Rewards:</div>`);
      if (shopRewards.length) lines.push(nodeCardRow(shopRewards, false, [], null, true));
      if (givenChips.length) lines.push(itemRow(givenChips));
    }
    // The removal is the shop's other card purchase, so it sits right under the offers.
    pushRemoved();
    // Relics, then potions: bought + for sale. Same reading as the cards
    // above: purchases glow, what was only on offer is dimmed.
    const relicChips = [
      ...(node.relicsBought  || []).map(id => relicChip("nt-reward-relic nt-item-bought", id)),
      ...(node.relicsForSale || []).map(id => relicChip("nt-skipped nt-item-dim", id)),
    ];
    const potionChips = [
      ...(node.potionsBought  || []).map(id => potionChip("nt-reward-card nt-item-bought", id)),
      ...(node.potionsForSale || []).map(id => potionChip("nt-skipped nt-item-dim", id)),
    ];
    if (relicChips.length) {
      lines.push(`<div class="nt-section">Relics:</div>`);
      lines.push(itemRow(relicChips));
    }
    if (potionChips.length) {
      lines.push(`<div class="nt-section">Potions:</div>`);
      lines.push(itemRow(potionChips));
    }
  } else {
    const cardsRewarded   = node.cardsRewarded   || [];
    const relicsRewarded  = node.relicsRewarded  || [];
    const potionsRewarded = node.potionsRewarded || [];
    const cardsGained = [...cardsRewarded, ...gained];
    const hasRewards = cardsGained.length > 0 || relicsRewarded.length > 0 || potionsRewarded.length > 0;
    const hasSkipped = node.cardsSkipped && node.cardsSkipped.length > 0;
    if (hasRewards) {
      lines.push(`<div class="nt-section">Rewards:</div>`);
      lines.push(nodeCardRow(cardsGained, false, [], null, true));
      lines.push(itemRow([
        ...relicsRewarded.map(id => relicChip("nt-reward-relic", id)),
        ...potionsRewarded.map(id => potionChip("nt-reward-card", id)),
      ]));
    }
    if (hasSkipped) {
      lines.push(`<div class="nt-section">Skipped:</div>`);
      lines.push(nodeCardRow(node.cardsSkipped, true));
    }
  }

  if (!isShop) pushRemoved();
  lines.push(helpTipHtml(run, node));

  return lines.join("");
}

const TYPE_LABEL = {
  monster:   "Fights",
  elite:     "Elites",
  boss:      "Bosses",
  rest_site: "Rest sites",
  shop:      "Shops",
  treasure:  "Treasures",
  unknown:   "Events",
  ancient:   "Ancient Boons",
};
const TYPE_ORDER = ["elite","rest_site","unknown","monster","shop"];

// What a room counts as, for the header and the act pills. A "?" that held a fight is a fight
// ("monster"), one that held an event and no fight is an event ("unknown"), and any other "?"
// (treasure, shop) is neither.
const roomKind = n => n.type !== "unknown" ? n.type
  : keepFight(n) ? "monster" : String(n.enc || "").startsWith("EVENT.") ? "unknown" : null;

// Rarity counts for a hover, known rarities in order and any other after them.
// The card data calls a starting card "Basic"; on screen it reads "Starter".
const CARD_RARITY_ORDER = ["Basic", "Common", "Uncommon", "Rare", "Event", "Ancient", "Curse", "Quest", "Token", "Status"];
const RELIC_RARITY_ORDER = ["Starter", "Common", "Uncommon", "Rare", "Boss", "Shop", "Event", "Ancient"];
function rarityTitle(rarities, order) {
  const counts = {};
  rarities.forEach(r => { const key = !r || r === "None" ? "Unknown" : r; counts[key] = (counts[key] || 0) + 1; });
  return [...order.filter(r => counts[r]), ...Object.keys(counts).filter(r => !order.includes(r))]
    .map(r => `${counts[r]} ${r === "Basic" ? "Starter" : r}`).join(", ");
}

function actCountPills(actNodes) {
  return TYPE_ORDER
    .map(type => ({ type, n: actNodes.filter(n => roomKind(n) === type).length }))
    .filter(r => r.n > 0)
    .map(r => `<span class="act-count-pill">${r.n} ${TYPE_LABEL[r.type]}</span>`)
    .join("");
}

// The map of each act with the route the run took lit up, for runs the game mod
// sent maps for (run.maps; the .run file itself has no map). One collapsible
// block per act, closed so the page doesn't grow. Row 0 is the bottom.
// The game's node types -> its map icons (baked per act by tools/bake_act_map_art.py).
const MAP_NODE_KEYS = { Monster: "monster", Elite: "elite", RestSite: "rest_site", Shop: "shop",
  Unknown: "unknown", Treasure: "treasure" };
const MAP_TYPE_NAMES = { Monster: "Fight", Elite: "Elite", RestSite: "Rest", Shop: "Shop",
  Unknown: "?", Treasure: "Treasure", Boss: "Boss", Ancient: "Ancient" };

// The game's Rng, so a map's nodes sit where they did in the run: XxHash64 of the run's seed plus
// a name, into MegaRandom (splitmix64, then xoshiro256**). Rng(seed, "map_jitter_<act>") is the
// one NMapScreen jitters the nodes with.
const U64 = (1n << 64n) - 1n;
const XXP = [11400714785074694791n, 14029467366897019727n, 1609587929392839161n, 9650029242287828579n, 2870177450012600261n];
const rotl64 = (x, r) => ((x << BigInt(r)) | (x >> BigInt(64 - r))) & U64;
function xxh64(str) {
  const bytes = new TextEncoder().encode(str), n = bytes.length, [P1, P2, P3, P4, P5] = XXP;
  const u64 = j => { let v = 0n; for (let k = 7; k >= 0; k--) v = (v << 8n) | BigInt(bytes[j + k]); return v; };
  const u32 = j => BigInt((bytes[j] | bytes[j + 1] << 8 | bytes[j + 2] << 16 | bytes[j + 3] << 24) >>> 0);
  const round = (acc, inp) => (rotl64((acc + inp * P2) & U64, 31) * P1) & U64;
  const merge = (acc, v) => (((acc ^ round(0n, v)) * P1) + P4) & U64;
  let i = 0, h;
  if (n >= 32) {
    let v1 = (P1 + P2) & U64, v2 = P2, v3 = 0n, v4 = (U64 + 1n - P1) & U64;
    for (; i + 32 <= n; i += 32) { v1 = round(v1, u64(i)); v2 = round(v2, u64(i + 8)); v3 = round(v3, u64(i + 16)); v4 = round(v4, u64(i + 24)); }
    h = (rotl64(v1, 1) + rotl64(v2, 7) + rotl64(v3, 12) + rotl64(v4, 18)) & U64;
    h = merge(merge(merge(merge(h, v1), v2), v3), v4);
  } else h = P5;
  h = (h + BigInt(n)) & U64;
  for (; i + 8 <= n; i += 8) h = ((rotl64(h ^ round(0n, u64(i)), 27) * P1) + P4) & U64;
  for (; i + 4 <= n; i += 4) h = ((rotl64(h ^ ((u32(i) * P1) & U64), 23) * P2) + P3) & U64;
  for (; i < n; i++) h = (rotl64(h ^ ((BigInt(bytes[i]) * P5) & U64), 11) * P1) & U64;
  h ^= h >> 33n; h = (h * P2) & U64; h ^= h >> 29n; h = (h * P3) & U64; h ^= h >> 32n;
  return h;
}
function gameRng(seed, name) {   // -> NextDouble
  let x = (xxh64(seed) + xxh64(name)) & U64;
  const sm = () => { x = (x + 11400714819323198485n) & U64; let z = x;
    z = ((z ^ (z >> 30n)) * 13787848793156543929n) & U64; z = ((z ^ (z >> 27n)) * 10723151780598845931n) & U64; return z ^ (z >> 31n); };
  let s0 = sm(), s1 = sm(), s2 = sm(), s3 = sm();
  return () => { const r = (rotl64((s1 * 5n) & U64, 7) * 9n) & U64, t = (s1 << 17n) & U64;
    s2 ^= s0; s3 ^= s1; s1 ^= s2; s0 ^= s3; s2 ^= t; s3 = rotl64(s3, 45);
    return Number(r >> 11n) * 1.1102230246251565e-16; };
}

// Models/Acts/*.cs: MapBgColor, MapUntraveledColor, MapTraveledColor.
const ACT_MAP_COLORS = {
  overgrowth: ["A78A67", "877256", "28231D"], underdocks: ["9F95A5", "534A62", "180F24"],
  hive: ["9B9562", "6E7750", "27221C"], glory: ["819A97", "60717C", "1D1E2F"] };

// A road dot's outline, traced from dot_<act>_<kind>.png at half alpha, in the map's units.
const MAP_DOT_OUTLINE = [[2, -0.4], [2.4, 2.3], [2.2, 3.3], [1.6, 4.3], [0.8, 4.8], [0, 4.5], [-0.8, 3.7],
  [-2, 0.9], [-2.1, -0.4], [-2.5, -2.8], [-2.4, -3.8], [-0.9, -5.4], [-0.3, -5.5], [0.8, -5], [1.3, -4.3]];

// One dot as a subpath: scaled by (flip * k, k), turned r degrees, moved to x, y. A flipped dot is
// walked backwards, so every dot winds the same way and overlapping dots never cancel out.
function mapDotPath(x, y, r, flip, k) {
  const cos = Math.cos(r * Math.PI / 180), sin = Math.sin(r * Math.PI / 180);
  const pts = MAP_DOT_OUTLINE.map(([px, py]) => {   // in whole tenths, so relative steps don't drift
    const sx = px * flip * k, sy = py * k;
    return [Math.round((x + sx * cos - sy * sin) * 10), Math.round((y + sx * sin + sy * cos) * 10)];
  });
  if (flip < 0) pts.reverse();
  const steps = pts.slice(1).map((p, i) => `${(p[0] - pts[i][0]) / 10} ${(p[1] - pts[i][1]) / 10}`);
  return `M${pts[0][0] / 10} ${pts[0][1] / 10}l${steps.join(" ")}z`;
}

// What a visited "?" turned out to be, from the run's floor there (null: an event, which stays "?").
function unknownRoom(t) {
  if (!t) return null;
  if (t.type === "shop" || t.type === "treasure" || t.type === "elite" || t.type === "monster") return t.type;
  if ((t.enc || "").startsWith("ENCOUNTER.")) return t.enc.endsWith("_ELITE") ? "elite" : "monster";
  return null;
}

// The map's opening tag, also the empty picture that holds its place until it is drawn.
const ACT_MAP_SVG_OPEN = '<svg viewBox="-763.5 -2139 1527 3210" role="img" aria-label="Act map with the route taken">';

// Drawn the way the game's map screen draws it (NMapScreen, NMapBg), in its units, origin at
// the map's centre: the act's whole scroll; the nodes spread 1050 wide and 2325 tall, each
// nudged as the game nudged it that run and tilted a little; a dot every 22 units along each
// road (jittered, turned, sometimes flipped), the roads walked in darker, bigger dots; a
// hand-drawn circle round each node the run visited; the Ancient below and the boss on top.
// `act` is the scroll's name (overgrowth, underdocks, hive, glory); bossKeys the boss's
// encounter id, and the second boss's on an Ascension 10 final act; floors the run's floors
// in this act; seed the run's seed.
function actMapSvg(m, act, bossKeys, floors, seed, coatedPath = new Set()) {
  const art = DATA.mapArt || {};
  const hex = ACT_MAP_COLORS[act] || ACT_MAP_COLORS.overgrowth;
  const [bg, todo, walkedColor] = hex
    .map(h => [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16) / 255));
  const rows = (m.h || Math.max(...m.nodes.map(n => n[0])) + 1) - 1;   // the top row of nodes
  // Two bosses: the game squeezes the rows to 0.9 and stacks both bosses at 0.75 size.
  const two = bossKeys.length > 1 || !!m.boss2, squeeze = two ? 0.9 : 1;
  const dx = 1050 / m.w, dy = 2325 / rows * squeeze;
  // Cosmetic randomness the game rolls afresh each time (Rng.Chaotic); fixed per map here.
  let s = m.act * 1009 + m.nodes.length;
  const rnd = () => { s = (s + 0x6D2B79F5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const gauss = () => Math.sqrt(-2 * Math.log(1 - rnd())) * Math.cos(2 * Math.PI * rnd());
  const jit = seed ? gameRng(String(seed), `map_jitter_${m.act}`) : rnd;
  const pos = new Map();
  for (const n of m.nodes) {   // NMapScreen.SetMap, in the map's own point order
    const jx = jit() * 42 - 21, jy = jit() * 50 - 25;
    pos.set(n[0] + "," + n[1], [n[1] * dx - 500 + jx + 28, 740 - n[0] * dy + jy + 28]);
  }
  // NBossMapPoint sits at (-200, -1980) and scales round its centre, 187 right and 153 down.
  const ANCIENT = [24, 824], BOSS = [-13, -1980 * squeeze + 153], BOSS2 = [-13, -2280 * squeeze + 153];
  const isBoss2 = c => two && (m.boss2 ? c[0] === m.boss2[0] && c[1] === m.boss2[1] : c[0] > rows + 1);
  const at = c => c[0] === 0 ? ANCIENT : isBoss2(c) ? BOSS2 : c[0] > rows ? BOSS : pos.get(c[0] + "," + c[1]);
  const walked = new Set();
  for (let i = 0; i + 1 < m.path.length; i++) walked.add(m.path[i].join(",") + ">" + m.path[i + 1].join(","));
  const visited = new Map(m.path.map((c, i) => [c.join(","), i]));
  const dots = { todo: [], walked: [] };
  const road = (a, b) => {
    const p = at(a), q = at(b);
    if (!p || !q) return;
    const kind = walked.has(a.join(",") + ">" + b.join(",")) ? "walked" : "todo";
    const dist = Math.hypot(q[0] - p[0], q[1] - p[1]), ux = (q[0] - p[0]) / dist, uy = (q[1] - p[1]) / dist;
    const rot = Math.atan2(uy, ux) * 180 / Math.PI + 90, k = kind === "walked" ? 1.2 : 1;
    for (let i = 1; i < Math.floor(dist / 22) + 1; i++) {
      const x = p[0] + ux * i * 22 + (rnd() * 6 - 3), y = p[1] + uy * i * 22 + (rnd() * 6 - 3);
      const flip = rnd() < 0.5 ? -1 : 1, r = rot + gauss() * 0.1 * 180 / Math.PI;
      dots[kind].push(mapDotPath(x, y, r, flip, k));
    }
  };
  // The act's first stop (the Ancient's, row 0) isn't among the nodes the mod sends; the game
  // joins it to every node of row 1, and the run's route starts there.
  const start = m.path.length && m.path[0][0] === 0 ? m.path[0] : null;
  for (const n of m.nodes) if (n[0] === 1) road([0, start ? start[1] : 0], [1, n[1]]);
  for (const n of m.nodes) for (const k of n[3]) road([n[0], n[1]], k);
  // The game joins the first boss to the second (BossMapPoint.AddChildPoint).
  const bossAt = [m.boss || [rows + 1, 0], m.boss2 || [rows + 2, 0]];
  if (two) road(bossAt[0], bossAt[1]);
  // SVG versions of the game's tints: Godot's modulate multiplies; boss_map_point.gdshader
  // mixes a Spine boss's red/green/blue masks into map colour, white and the boss colour.
  const id = `am${m.act}`;
  const f = (name, rgb) => `<filter id="${id}${name}" color-interpolation-filters="sRGB"><feColorMatrix type="matrix" values="${rgb.map(r => r.join(" ")).join(" ")} 0 0 0 1 0"/></filter>`;
  const mul = c => [[c[0], 0, 0, 0, 0], [0, c[1], 0, 0, 0], [0, 0, c[2], 0, 0]];
  const bossColors = bossAt.map(c => visited.has(c.join(",")) ? walkedColor : todo);
  const defs = `<defs>${f("bg", mul(bg))}${f("ink", mul([0x24 / 255, 0x1F / 255, 0x1A / 255]))}` +
    bossColors.map((c, i) => f(`boss${i}`, mul(c)) + f(`spine${i}`, [0, 1, 2].map(j => [bg[j], 1, c[j], 0, 0]))).join("") + `</defs>`;
  const img = (src, x, y, w, h, extra = "") => src ? `<image href="${src}" x="${x}" y="${y}" width="${w}" height="${h}"${extra}/>` : "";
  let body = "", rings = "";
  for (const n of m.nodes) {
    const coord = n[0] + "," + n[1];
    const pathIndex = visited.get(coord) ?? -1;
    const lit = pathIndex >= 0, [x, y] = pos.get(coord);
    const floor = floors?.length === m.path.length ? floors[pathIndex] : null;
    const fight = floor?.fight || floor?.enc;
    const tip = encounterTipAttrs(fight, fmtNodeLabel(fight), false);
    let key = `node_${act}_${MAP_NODE_KEYS[n[2]] || "unknown"}`;
    // The game swaps a visited "?" for the room it was. floors lines up with the route only
    // when the run's floors in this act match its stops one for one.
    if (n[2] === "Unknown" && floor) {
      const room = unknownRoom(floor);
      if (room) key = `node_${act}_unknown_${room}`;
    }
    body += `<g ${tip} transform="translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${(gauss() * 8).toFixed(1)})">${img(art[key], -46, -46, 92, 92, lit ? "" : ' opacity="0.5"')}${tip ? "" : `<title>${MAP_TYPE_NAMES[n[2]] || n[2]}</title>`}</g>`;
    if (coatedPath.has(pathIndex)) {
      // The game's own red X (its quest marker) across the fight's icon.
      rings += `<g transform="translate(${(x + 30).toFixed(1)} ${(y + 30).toFixed(1)})">${img(art.marked_x, -26, -23, 52, 46)}<title>Fur Coat fight: enemies started at 1 HP each, left out of the averages and act ratings</title></g>`;
    }
    if (lit) {
      const size = 200 * (0.85 + rnd() * 0.05);
      rings += img(art.circle, -size / 2, -size / 2, size, size, ` pointer-events="none" opacity="0.95" transform="translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${(rnd() * 360).toFixed(0)})"`);
    }
  }
  // NAncientMapPoint: the Ancient the run met, its outline in the map colour, itself in ink.
  // Act 1 only ever has Neow, so a run whose first floor isn't recorded still gets it.
  const met = floors && floors[0] && (floors[0].enc || "").startsWith("EVENT.") ? floors[0].enc.slice(6).toLowerCase() : null;
  const ancient = start ? met || (act === "overgrowth" ? "neow" : null) : null;
  if (ancient && art[`ancient_${ancient}`]) body += `<g>${img(art[`ancient_${ancient}_outline`], -80, 720, 208, 208, ` filter="url(#${id}bg)"`)}${img(art[`ancient_${ancient}`], -80, 720, 208, 208, ` filter="url(#${id}ink)"`)}<title>Ancient</title></g>`;
  // NBossMapPoint: a Spine boss, or the boss's picture on its outline, drawn round its centre.
  const scale = two ? 0.75 : 1;
  [BOSS, BOSS2].slice(0, two ? 2 : 1).forEach(([cx, cy], i) => {
    const fight = bossKeys[i];
    const boss = fight ? fight.replace(/^ENCOUNTER\./, "").toLowerCase() : null;
    const tip = encounterTipAttrs(fight, fmtNodeLabel(fight), false);
    const g = inner => `<g ${tip} transform="translate(${cx} ${cy}) scale(${scale})">${inner}${tip ? "" : "<title>Boss</title>"}</g>`;
    if (boss && art[`boss_${boss}_spine`]) body += g(img(art[`boss_${boss}_spine`], -187, -153, 399, 342, ` filter="url(#${id}spine${i})"`));
    else if (boss && art[`boss_${boss}`]) body += g(img(art[`boss_${boss}_outline`], -187, -175, 374, 350, ` preserveAspectRatio="xMidYMid meet" filter="url(#${id}bg)"`) +
      img(art[`boss_${boss}`], -187, -175, 374, 350, ` preserveAspectRatio="xMidYMid meet" filter="url(#${id}boss${i})"`));
  });
  // One path per kind, not an element per dot: on an iPhone each inserted picture costs about 1 ms,
  // and a long run's maps have nearly two thousand dots.
  const dotPath = (kind, color) => dots[kind].length ? `<path class="act-map-dots" fill="#${color}" d="${dots[kind].join("")}"/>` : "";
  return ACT_MAP_SVG_OPEN + defs +
    img(art["scroll_" + act], -763.5, -2160, 1527, 3240) +
    dotPath("todo", hex[1]) + dotPath("walked", hex[2]) + body + rings + `</svg>`;
}

// The run's floor types -> the game's node types.
const FLOOR_MAP_TYPES = { monster: "Monster", elite: "Elite", rest_site: "RestSite", shop: "Shop",
  unknown: "Unknown", treasure: "Treasure" };

// Golden Compass, taken at an act's Ancient, swaps that act's map for one straight path. Mods
// before the fix kept the map from before the swap, so the route runs off its nodes. Then the
// route is the map: one node per stop, joined to the next, typed from the run's floor there.
function mapAsWalked(m, floors) {
  const have = new Set(m.nodes.map(n => n[0] + "," + n[1]));
  const last = m.path.length - 1;
  const lost = m.path.some((c, i) => c[0] > 0 && c[0] < m.h && !(i === last && floors[i]?.type === "boss") && !have.has(c.join(",")));
  if (!lost || floors.length !== m.path.length) return m;
  const bossAt = floors[last].type === "boss" ? m.path[last] : null;
  const stops = m.path.map((c, i) => [c, floors[i]]).filter(([c], i) => c[0] > 0 && !(bossAt && i === last));
  const nodes = stops.map(([c, f], i) => [c[0], c[1], FLOOR_MAP_TYPES[f.type] || "Unknown",
    stops[i + 1] ? [stops[i + 1][0]] : bossAt ? [bossAt] : []]);
  const top = Math.max(...nodes.map(n => n[0]));
  return { ...m, nodes, h: bossAt ? bossAt[0] : top + 1, ...(bossAt ? { boss: bossAt } : {}) };
}

// Compare routes at the same depth, so a run that ended mid-act isn't measured
// against a route all the way to the boss.
function actRouteComparison(map) {
  const types = [["Elite", "Elites"], ["Shop", "Shops"], ["RestSite", "Rest sites"],
    ["Unknown", "Unknown rooms"]];
  const taken = map.path.filter(([row]) => row > 0 && row < map.h);
  if (!taken.length) return null;
  const depth = taken.at(-1)[0];
  const key = coords => coords.join(",");
  const toBoss = map.boss && map.path.some(coords => key(coords) === key(map.boss));
  const reachable = new Map();
  const nodes = map.nodes.filter(([row]) => row <= depth).sort((a, b) => b[0] - a[0]);
  for (const [row, col, type, exits] of nodes) {
    const children = exits.filter(([next]) => next > row)
      .map(coords => reachable.get(key(coords))).filter(Boolean);
    if (row === depth ? toBoss && !exits.some(coords => key(coords) === key(map.boss)) : !children.length) continue;
    const counts = types.map(([name]) => Number(name === type));
    const min = counts.map((count, i) => count + (children.length ? Math.min(...children.map(c => c.min[i])) : 0));
    const max = counts.map((count, i) => count + (children.length ? Math.max(...children.map(c => c.max[i])) : 0));
    reachable.set(key([row, col]), { row, children, counts, min, max });
  }
  const starts = [...reachable.values()].filter(node => node.row === 1);
  const visited = taken.map(coords => reachable.get(key(coords)));
  if (!starts.includes(visited[0]) || visited.some((node, i) => !node || (i > 0 && !visited[i - 1].children.includes(node)))) return null;
  const taken_ = types.map((_, i) => visited.reduce((sum, node) => sum + node.counts[i], 0));
  const at = name => taken_[types.findIndex(([n]) => n === name)];
  // Broad route styles, any that fit (a route can earn more than one).
  const styles = [["Restful", at("RestSite") >= 4], ["Ambitious", at("Elite") >= 3],
    ["Fortuitous", at("Shop") >= 2], ["Curious", at("Unknown") >= 4]].filter(([, on]) => on).map(([name]) => name);
  // None of the above: a route that didn't lean into any one thing.
  if (!styles.length) styles.push("Balanced");
  return { styles: `<div class="act-map-styles">Path style: ${styles.join(" · ")}</div>`,
    table: `<dl class="act-map-route">${types.map(([, label], i) => `<div><dt>${label}</dt><dd>${taken_[i]}</dd></div>`).join("")}</dl>` };
}

// Fur Coat's own icon, with the relic's usual hover tooltip, on the act it was picked up in,
// so the red X on the marked fights reads at once.
function furCoatBadge(run, act) {
  const pickup = furCoatPickupFloor(run);
  if (!Number.isFinite(pickup)) return "";
  const at = (run.timeline || []).findLast(n => n.floor + 1 <= pickup);
  if (!at || at.act !== act + 1) return "";
  const id = "RELIC.FUR_COAT", src = relicImgSrc(id), tip = buildRelicTooltip(id);
  if (!src) return "";
  return `<span class="run-boon-wrap act-maps-relic" tabindex="0"><img loading="lazy" class="run-boon-icon" src="${thumbSrc(src)}" alt="Fur Coat">${tip ? `<span class="relic-tooltip-wrap">${tip}</span>` : ""}</span>`;
}

function renderDetailMaps(run) {
  const box = document.getElementById("detail-maps");
  if (!box) return;
  const maps = run.maps || [];
  // A map's picture is costly to insert on a phone, so each is drawn only as its card nears the
  // screen. A party player switch redraws in place: maps already drawn are drawn again at once,
  // so none blinks blank. For another run the box was emptied first.
  const drawn = Array.from(box.querySelectorAll(".act-map"), card => !card.drawMap);
  dropMapObserver(box);
  const draws = [];
  // Each map has a fixed size in CSS pixels, so browser zoom scales them with the rest of the
  // page. Clicking one opens it large.
  box.innerHTML = maps.length ? `<div class="chart-box act-maps"><h2>Act maps</h2><div class="act-maps-row">` + maps.map(sent => {
    const floors = (run.timeline || []).filter(n => n.act === sent.act + 1);
    const m = mapAsWalked(sent, floors);
    const visited = m.path.length;
    draws.push(() => {
      const act = (actName(m.act + 1, run.timeline || []) || "overgrowth").toLowerCase();
      // The mod names the act's bosses (rolled at the start of the run, so known even when the
      // run ended first); older uploads only know the ones fought.
      const fought = floors.filter(n => n.type === "boss").map(n => n.enc);
      const bossKeys = [m.bossEnc || fought[0], m.boss2Enc || fought[1]].filter(Boolean);
      const coated = floors.length === m.path.length ? furCoatNodes(run, run.timeline || [], null) : new Set();
      const coatedPath = new Set(floors.flatMap((n, i) => coated.has(run.timeline.indexOf(n)) ? [i] : []));
      return actMapSvg(m, act, bossKeys, floors, run.seed, coatedPath);
    });
    const route = m === sent ? actRouteComparison(m) : null;
    return `<section class="act-map"><button type="button" class="act-map-head" title="Open this map large">${ACT_LABELS[m.act + 1] || `Act ${m.act + 1}`}${furCoatBadge(run, m.act)}<small>Ascended ${visited} floor${visited === 1 ? "" : "s"}</small><svg class="act-map-zoom" viewBox="0 0 20 20" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5"/><path d="M12.5 12.5 18 18M6 8.5h5M8.5 6v5"/></svg></button>${route ? route.styles + route.table : ""}<div class="act-map-body">${ACT_MAP_SVG_OPEN}</svg></div></section>`;
  }).join("") + `</div></div>` : "";
  const observer = maps.length && window.IntersectionObserver ? new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      observer.unobserve(entry.target);
      tryDrawActMap(entry.target);
    }
  }, { rootMargin: "1000px 0px" }) : null;
  box.mapObserver = observer;
  let i = 0;
  for (const card of box.querySelectorAll(".act-map")) {
    card.drawMap = draws[i];
    card.addEventListener("click", event => {
      if (event.target.closest(".act-map-route")) return;
      // A finger on a fight wants its tip. The click itself can't say it was a finger (WebKit's reads as a
      // mouse's), so ask how the press began (tooltip.js).
      if (pressWasTouch && event.target.closest("[data-encounter-tip]")) return;
      openActMap(card);
    });
    if (!observer || drawn[i]) tryDrawActMap(card);
    else observer.observe(card);
    i++;
  }
}

// The observer holds the cards, and they hold their run.
function dropMapObserver(box) {
  box.mapObserver?.disconnect();
  box.mapObserver = null;
}

// Puts a card's picture in, once. A throw leaves it pending, so opening it large tries again.
function drawActMap(card) {
  const draw = card.drawMap;
  if (!draw) return;
  card.querySelector(".act-map-body").innerHTML = draw();
  card.drawMap = null;
}

// For drawing several: one map that throws is reported and the rest still draw.
function tryDrawActMap(card) {
  try {
    drawActMap(card);
  } catch (err) {
    if (window.reportError) window.reportError(err);
    else setTimeout(() => { throw err; });
  }
}

// One act's map over the page, as tall as the window allows. Click outside it, or Escape, to close.
function openActMap(card) {
  drawActMap(card);
  const ov = document.createElement("div");
  ov.className = "act-map-overlay";
  ov.innerHTML = `<div class="act-map-large"><div class="act-map-large-head">${card.querySelector(".act-map-head").innerHTML.replace(/<svg class="act-map-zoom".*<\/svg>/, "")}<button type="button" aria-label="Close">×</button></div>${card.querySelector(".act-map-styles")?.outerHTML || ""}${card.querySelector(".act-map-body").innerHTML}</div>`;
  const close = () => { ov.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = e => { if (e.key === "Escape") close(); };
  ov.addEventListener("click", e => { if (!e.target.closest("svg")) close(); });
  document.addEventListener("keydown", onKey);
  document.body.appendChild(ov);
}

function renderDetailTimeline(run) {
  const nodes = run.timeline || [];
  if (nodes.length === 0) {
    document.getElementById("detail-timeline").innerHTML = `<section class="chart-box" aria-label="Timeline"><h2>Timeline</h2><div style="color:var(--text-dim);padding:1rem">No timeline data for this run.</div></section>`;
    return;
  }

  const acts = {};
  nodes.forEach(node => {
    if (!acts[node.act]) acts[node.act] = [];
    acts[node.act].push(node);
  });

  const actNums = Object.keys(acts).map(Number).sort();

  const iconLegend = ["monster", "elite", "rest_site", "shop", "treasure", "unknown", "ancient"]
    .map(t => `<span class="timeline-legend-item">${nodeIconHtml(t, 14)} ${TYPE_LABEL[t]}</span>`)
    .join("");
  const gained = floorCardsGained(run);
  const legend = `<div class="timeline-legend">${iconLegend}<span class="timeline-legend-item"><span class="node-ind card-ind">[C]</span> Card picked</span><span class="timeline-legend-item"><span class="node-ind relic-ind">[R]</span> Relic picked</span></div>`;

  const html = `<section class="chart-box" aria-label="Timeline"><h2>Timeline</h2>` + legend + actNums.map(actNum => {
    const actNodes = acts[actNum];
    const nodeCards = actNodes.map(node => {
      const icon    = nodeIconHtml(nodeIconKey(node), 30, node.type);
      // Red for a floor that cost HP, green for one that only gave it back.
      const hpClass = node.dmg > 0 ? "node-hp damaged"
        : node.healed > 0 ? "node-hp healed" : "node-hp";
      const hpText  = `${node.hpAfter} HP`;

      const indicators = [];
      if (node.cardPicked)
        indicators.push(`<span class="node-ind card-ind" data-tip="Card: ${fmtCardLabel(node.cardPicked)}">[C]</span>`);
      if (node.relicPicked) indicators.push(`<span class="node-ind relic-ind" data-tip="Relic: ${fmtRelicLabel(node.relicPicked)}">[R]</span>`);

      const tooltip = buildNodeTooltip(node, run, gained.get(node.floor));

      return `<div class="node-card node-type-${node.type}" tabindex="0">
        <div class="node-floor">F${node.floor + 1}</div>
        <div class="node-icon">${icon}</div>
        <div class="${hpClass}">${hpText}</div>
        <div class="node-indicators">${indicators.join("")}</div>
        ${helpFloorTags(run, node)}
        <div class="node-tooltip">${tooltip}</div>
      </div>`;
    }).join("");

    return `<div class="timeline-act">
      <div class="timeline-act-header">
        <span class="timeline-act-label">${ACT_LABELS[actNum] || `Act ${actNum}`}</span>
        <span class="timeline-act-counts">${actCountPills(actNodes)}</span>
      </div>
      <div class="timeline-row">${nodeCards}</div>
    </div>`;
  }).join("") + `</section>`;

  document.getElementById("detail-timeline").innerHTML = html;
}

// ---- Shared chart pieces ----

const ACT_COLOUR = "#e6e2f2";
// Room reserved above the plot for the act names (see makeActBoundaryPlugin),
// clear of the top half of a point icon. The Canvas legend would otherwise
// take the top of the canvas, which is why every Run Detail chart keeps its
// legend at the bottom.
const ACT_BAND = 34;

// Your run, as a line, on the HP, damage done and damage taken charts, whatever the character:
// the site's gold (the "This run" colour in the hover boxes), so one colour and one style always
// means you. Not red: that is the Attack cards' and a rough act's.
const YOUR_LINE = COLORS.gold;
const HP_LINE = YOUR_LINE;

// The floors behind each chart's big swings get the floor map's own icon as
// their point: every fight (normal, elite, boss), rest sites and events on HP,
// shops and events on Gold. Every other floor has no point, just a small dot
// on hover, so those few stand out.
// Images are shared between charts and redraw the chart once they decode.
const HP_ICON_KEYS   = new Set(["monster", "elite", "unknown_elite", "rest_site", "event"]);  // + any boss, and a "?" fight
const GOLD_ICON_KEYS = new Set(["shop", "unknown_shop", "event"]);
const nodePointImages = new Map();  // "size src" -> Image
// Redraws a chart once the art it draws has loaded, at most once per frame however many images
// arrive. `target` is the chart, or a getter for one that is not built yet. `how` is "draw", or
// "update" where a bare draw() leaves the line's fill running past the plot (the floor charts).
const iconWaits = new WeakMap();  // Image -> Map of target -> how
const iconRedraws = new Map();    // target -> how, for the next frame
function redrawOnLoad(img, target, how = "draw") {
  if (img.complete) return;
  let waiting = iconWaits.get(img);
  if (!waiting) {
    iconWaits.set(img, waiting = new Map());
    img.addEventListener("load", () => {
      if (!iconRedraws.size) requestAnimationFrame(redrawIconCharts);
      for (const [t, h] of waiting) iconRedraws.set(t, h);
      waiting.clear();  // the error listener still holds the map
      iconWaits.delete(img);
    }, { once: true });
    // A broken image never fires load: let go of the charts waiting on it.
    img.addEventListener("error", () => { waiting.clear(); iconWaits.delete(img); }, { once: true });
  }
  waiting.set(target, how);
}
function redrawIconCharts() {
  const due = [...iconRedraws];
  iconRedraws.clear();
  const charts = new Map();
  for (const [t, how] of due) {
    try {
      const chart = typeof t === "function" ? t() : t;
      if (charts.get(chart) !== "update") charts.set(chart, how);
    } catch (e) { console.error(e); }
  }
  // A chart a newer render has destroyed has no canvas; redrawing it throws inside Chart.js.
  for (const [chart, how] of charts) {
    try { if (chart?.canvas) chart[how]("none"); } catch (e) { console.error(e); }
  }
}
// The clip for a chart's floor icons: none, or the plot's sides alone where one act is on show.
const iconClip = () => isPhone() ? { left: 0, right: 0, top: false, bottom: false } : false;
function nodePoints(nodes, getChart, highlight, size = nodePointSize(), keyOf = nodeIconKey) {
  const points = nodes.map((n, i) => {
    const key = keyOf(n);
    const src = highlight(n, key, i) && DATA.nodeIcons?.[key];
    const fight = n.type === "monster" || n.type === "elite" || n.type === "boss" ||
      (n.fight || n.enc || "").startsWith("ENCOUNTER.");
    return { src, size: fight ? Math.min(size, FIGHT_POINT) : size };
  });
  return {
    pointStyle: points.map(({ src, size }) => {
      if (!src) return "circle";
      const sized = `${size} ${src}`;
      let img = nodePointImages.get(sized);
      if (!img) {
        img = new Image(size, size);
        img.src = src;
        nodePointImages.set(sized, img);
      }
      redrawOnLoad(img, getChart, "update");
      return img;
    }),
    // A floor without an icon still gets the charts' small dot, so every floor reads as a point.
    pointHoverRadius: points.map(({ src, size }) => src ? size / 2 : CHART_POINT_HOVER),
    // An icon on the first or last floor overhangs the plot's side edge. Not where the chart shows
    // one act of the run (iconClip), whose neighbouring floors sit past the edge.
    clip: iconClip(),
  };
}
// The floor icon a dataset draws at index i, or null: nodePoints marks an icon floor by an Image
// in pointStyle (every other floor is the plain dot), so that is what icon-aware code reads.
const pointIcon = (ds, i) => {
  const style = Array.isArray(ds.pointStyle) ? ds.pointStyle[i] : null;
  return style instanceof HTMLImageElement ? style : null;
};
const NODE_POINT = 20;
const FIGHT_POINT = 20;
// A phone shows one act at a time, so the floors are close together: the desktop's icons would
// overlap into a smear over the line. Sized to sit just inside the floor spacing instead.
const NODE_POINT_PHONE = 17;
const nodePointSize = () => isPhone() ? NODE_POINT_PHONE : NODE_POINT;

// Every floor chart's y axis is the same width, so the floors line up from one stacked chart to the next.
const floorYFit = scale => { scale.width = isPhone() ? 36 : 48; };

// The y axis for a chart with floor icons: stretched past the data by an
// icon's height, so one on a peak or down at zero isn't cut off by the top or
// bottom of the plot. Always on top, for the same air over every peak; at the
// bottom only when an icon sits near zero. bounds "data" keeps the stretch from
// rounding up to the next tick, and the stretched ends get no label.
function iconAxis(extra = {}) {
  return {
    ...extra,
    bounds: "data",
    ticks: { includeBounds: false },
    afterFit: floorYFit,
    afterDataLimits(scale) {
      // The plot's height isn't laid out yet: the canvas less the act band,
      // floor axis and legend is close enough.
      const pad = (nodePointSize() / 2 + 3) / Math.max(100, scale.chart.height - ACT_BAND - 80);
      const range = (scale.max - scale.min) || 1, grow = range * pad / (1 - pad);
      const icons = scale.chart.data.datasets.flatMap(ds => ds.data.filter((_, i) => pointIcon(ds, i)));
      scale.max += grow;
      if (icons.some(v => v < scale.min + range * pad)) scale.min -= grow;
    },
    // Chart.js counts its steps from the stretched bottom (2, 12, 22...);
    // put them back on round numbers from zero, none below it.
    afterBuildTicks(scale) {
      // With a small maxTicksLimit on a short range Chart.js can hand back repeats (9, 9, 4), so its
      // own spacing isn't trusted: take the step from the range and the tick limit instead.
      const range = scale.max - scale.min;
      if (!(range > 0)) return;
      const step = range / ((scale.options.ticks.maxTicksLimit || 6) - 1);
      const nice = Math.pow(10, Math.floor(Math.log10(step)));
      const s = [1, 2, 2.5, 5, 10].map(m => m * nice).find(m => m >= step - 1e-9);
      scale.ticks = [];
      const first = Math.max(0, Math.ceil(scale.min / s - 1e-9));
      for (let k = first; k * s <= scale.max; k++) scale.ticks.push({ value: +(k * s).toFixed(10) });
    },
  };
}

// Floor numbers on the x axis: 1 and every fifth floor, so the ticks land
// on round numbers rather than wherever Chart.js's auto-skip puts them.
function floorAxis(extra = {}) {
  return {
    ...extra,
    title: { display: true, text: "Floor" },
    // No vertical grid: the act separators (makeActBoundaryPlugin) are the only verticals.
    grid: { display: false },
    ticks: {
      autoSkip: false, maxRotation: 0,
      callback(v) { const f = Number(this.getLabelForValue(v)); return f === 1 || f % 5 === 0 ? f : ""; },
    },
  };
}

// Act 1 comes in two variants with no encounter in common (the game's
// Acts/Overgrowth.cs and Underdocks.cs), so any Act 1 fight names it. Acts 2
// and 3 have one variant each.
const UNDERDOCKS_ENCS = new Set([
  "CORPSE_SLUGS_NORMAL", "CORPSE_SLUGS_WEAK", "CULTISTS_NORMAL", "FOSSIL_STALKER_NORMAL",
  "GREMLIN_MERC_NORMAL", "HAUNTED_SHIP_NORMAL", "LAGAVULIN_MATRIARCH_BOSS", "LIVING_FOG_NORMAL",
  "PHANTASMAL_GARDENERS_ELITE", "PUNCH_CONSTRUCT_NORMAL", "SEAPUNK_NORMAL", "SEAPUNK_WEAK",
  "SEWER_CLAM_NORMAL", "SKULKING_COLONY_ELITE", "SLUDGE_SPINNER_WEAK", "SOUL_FYSH_BOSS",
  "TERROR_EEL_ELITE", "TOADPOLES_WEAK", "TWO_TAILED_RATS_NORMAL", "WATERFALL_GIANT_BOSS",
].map(id => `ENCOUNTER.${id}`));
const OVERGROWTH_ENCS = new Set([
  "BYGONE_EFFIGY_ELITE", "BYRDONIS_ELITE", "CEREMONIAL_BEAST_BOSS", "CUBEX_CONSTRUCT_NORMAL",
  "FLYCONID_NORMAL", "FOGMOG_NORMAL", "FUZZY_WURM_CRAWLER_WEAK", "INKLETS_NORMAL",
  "MAWLER_NORMAL", "NIBBITS_NORMAL", "NIBBITS_WEAK", "OVERGROWTH_CRAWLERS",
  "PHROG_PARASITE_ELITE", "RUBY_RAIDERS_NORMAL", "SHRINKER_BEETLE_WEAK", "SLIMES_NORMAL",
  "SLIMES_WEAK", "SLITHERING_STRANGLER_NORMAL", "SNAPPING_JAXFRUIT_NORMAL", "THE_KIN_BOSS",
  "VANTOM_BOSS", "VINE_SHAMBLER_NORMAL",
].map(id => `ENCOUNTER.${id}`));

function actName(act, nodes) {
  if (act === 2) return "Hive";
  if (act === 3) return "Glory";
  if (act !== 1) return null;
  for (const n of nodes) {
    if (n.act !== 1) continue;
    if (UNDERDOCKS_ENCS.has(n.enc)) return "Underdocks";
    if (OVERGROWTH_ENCS.has(n.enc)) return "Overgrowth";
  }
  return null;
}

// Each act's name centred above its floors, plus a faint dotted line up
// through the plot where one act ends -- mirrors the act grouping of the
// timeline rows.
// The x axis labels: one per floor played, so every floor chart ends at the run's last floor.
// (No gaps in a timeline: node i is floor i + 1.)
const floorLabels = nodes => nodes.map((n, i) => n ? n.floor + 1 : i + 1);

function actSpans(nodes) {
  const spans = [];
  nodes.forEach((n, i) => {
    if (i === 0 || n.act !== nodes[i - 1].act) spans.push({ act: n.act, from: i, to: i });
    else spans[spans.length - 1].to = i;
  });
  spans.forEach(s => { s.name = actName(s.act, nodes); });
  return spans;
}

// On a phone the Keeping Up charts show one act at a time, picked above them: a whole run's floors in a
// phone's width are too cramped to read. `keepAct` is the act on show; a run without it shows its
// first. Returns the x axis's window, or nothing where the whole run fits.
let keepAct = 1, keepActNodes = [];
function keepActSpan(nodes) {
  if (!isPhone()) return null;
  const spans = actSpans(nodes);
  return spans.find(s => s.act === keepAct) || spans[0] || null;
}
// The floors on show, as indexes into the nodes: {from, to}, or null for the whole run.
function actView(nodes) {
  const s = keepActSpan(nodes);
  return s ? { from: s.from, to: s.to } : null;
}
// The same as the x axis's options. A category axis reads a number as a label, not an index, and
// these labels are floor numbers, so the bounds are labels.
function actWindow(nodes) {
  const v = actView(nodes), labels = floorLabels(nodes);
  return v ? { min: labels[v.from], max: labels[v.to], offset: true } : {};
}

function makeActBoundaryPlugin(nodes) {
  const spans = actSpans(nodes);
  return {
    id: "actBounds",
    // Before the datasets, so the line runs behind the data and the hover
    // tooltip draws over it. Only each dataset's own drawing is clipped to the
    // plot, so this hook can still reach the band above it.
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea: { top, bottom }, scales: { x } } = chart;
      // A chart showing one act has no other acts to mark or name.
      const shown = spans.filter(s => !(x.max < s.from || x.min > s.to));
      ctx.save();
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
      ctx.strokeStyle = ACT_COLOUR + "55";
      shown.filter(({ from }) => from > x.min).forEach(({ from }) => {
        const px = x.getPixelForValue(from);
        ctx.beginPath();
        ctx.moveTo(px, top - ACT_BAND + 4);
        ctx.lineTo(px, bottom);
        ctx.stroke();
      });
      ctx.fillStyle = "#cfcbe0";
      ctx.font = "600 15px 'Segoe UI', system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      shown.forEach(({ act, name, from, to }) => {
        const left = x.getPixelForValue(Math.max(from, x.min)), right = x.getPixelForValue(Math.min(to, x.max));
        // Just "Act N" when the name won't fit over the act's floors (a short
        // last act, or a narrow screen).
        const full = name ? `Act ${act} · ${name}` : `Act ${act}`;
        const label = ctx.measureText(full).width <= right - left - 4 ? full : `Act ${act}`;
        ctx.fillText(label, (left + right) / 2, top - ACT_BAND + 2);
      });
      ctx.restore();
    },
  };
}

// ---- HP chart ----

// What this player's wins on each elite and boss began with, as the Overview's HP Entering
// Fight reads it (fight-tables.js hpLane): the median HP of the lowest tenth of wins, and of all
// wins. From the same fights and the same summary, but only the ones tuned the way this run's were
// (A0-7 or A8+), so a floor reads against fights it could have been. Per node: null on every
// floor with no fight this player has won. Every fight floor gets the stats for its tooltip and
// is drawn on the chart.
// Normal fights are not in a run's `fights` (elites and bosses only), so they come from the
// timelines: the same hpBefore and damage, and a fight is won when HP is left after it. That's
// every fight off an elite or boss room, "?" rooms and events included.
let normalFightsCache = null;
function normalFights() {
  return normalFightsCache ||= DATA.runsData.filter(playsLikeNormal).flatMap(run => (run.timeline || [])
    .filter(n => keepFight(n) && n.type !== "elite" && n.type !== "boss")
    .map(n => ({ enc: keepFight(n), asc: run.asc, won: n.hpAfter > 0, hp: n.hpBefore, maxHp: n.maxHp, dmg: n.dmg,
      cards: 0, relics: 0, potions: 0 })));   // unused here; addFight sums them
}
function hpWinsByNode(run, nodes) {
  const tier = keepTier(run.asc), by = {};
  ALL_FIGHTS.filter(playsLikeNormal).concat(normalFights()).forEach(f => { if (keepTier(f.asc) === tier) addFight(by[f.enc] ||= fightBucket(), f); });
  return nodes.map(n => {
    const enc = keepFight(n);
    const s = enc && by[enc] ? summarizeFights(by[enc]) : null;
    return s && s.wins ? s : null;
  });
}

// On each fight floor, a bar from the best quarter of this player's wins to the worst: a green cap at
// the good end, a red cap at the bad one. Drawn before the datasets, so the floor's icon and the
// lines sit over it.
const HP_WIN_COLOUR = "#e6e2f2";
const GOOD_COLOUR = "#5fd08a", BAD_COLOUR = "#e8605d";
// Legend key for the bars: the same bar and dots. `goodDown` for damage taken, where less is better.
const rangeKey = (what, goodDown) => `<span class="fl-item"><span style="position:relative;display:inline-block;width:11px;height:17px"><span style="position:absolute;left:3px;width:5px;height:15px;top:1px;box-sizing:border-box;border-radius:3px;background:${HP_WIN_COLOUR}26;border:1px solid ${HP_WIN_COLOUR}55"></span><span style="position:absolute;left:0;width:11px;height:2.5px;border-radius:2px;top:0;background:${goodDown ? BAD_COLOUR : GOOD_COLOUR}"></span><span style="position:absolute;left:0;width:11px;height:2.5px;border-radius:2px;bottom:0;background:${goodDown ? GOOD_COLOUR : BAD_COLOUR}"></span></span>${what}</span>`;
// marks[i] is {bad, good} for a floor, or null. The same narrow bar and caps on all three charts.
function makeWinRangePlugin(marks, { width = 0.12 } = {}) {
  return {
    id: "winRanges",
    beforeDatasetsDraw(chart) {
      const { ctx, scales: { x, y } } = chart;
      ctx.save();
      marks.forEach((m, i) => {
        if (!m || i < x.min || i > x.max) return;
        const px = x.getPixelForValue(i), bad = y.getPixelForValue(m.bad), good = y.getPixelForValue(m.good);
        const half = Math.abs(x.getPixelForValue(1) - x.getPixelForValue(0)) * width;
        ctx.beginPath();
        ctx.roundRect(px - half, Math.min(bad, good), half * 2, Math.abs(bad - good) || 1, 4);
        ctx.fillStyle = HP_WIN_COLOUR + "26";
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = HP_WIN_COLOUR + "55";
        ctx.stroke();
        // A short cap at each end, rather than a dot: the charts are busy enough.
        ctx.lineWidth = 2.5;
        ctx.lineCap = "round";
        [[good, GOOD_COLOUR], [bad, BAD_COLOUR]].forEach(([py, colour]) => {
          ctx.strokeStyle = colour;
          ctx.beginPath();
          ctx.moveTo(px - half - 2, py);
          ctx.lineTo(px + half + 2, py);
          ctx.stroke();
        });
      });
      ctx.restore();
    },
  };
}

// A floor's deck change as one tick under it: a card added in its type's colour, an upgrade in the
// same colour left hollow, a card removed grey and pointing down, a relic off-white. It puts each
// floor choice under the fights that followed it, so a run's slide can be read against what it had
// just added, removed or upgraded -- not just Powers, and without claiming the next fight is the
// choice's doing (deck order and the fight drawn both move it).
const KEEP_TICK = 9;
function choiceTick(s) {
  const cards = s.cards || [];
  const added = cards.find(([, , dir]) => dir > 0);
  if (added) return { color: DECK_GROUPS.type.color[cardInfo(added[0])?.type] || DECK_GROUPS.type.color.Other };
  const upgraded = cards.find(([, up, dir]) => up && !dir);
  if (upgraded) return { color: DECK_GROUPS.type.color[cardInfo(upgraded[0])?.type] || DECK_GROUPS.type.color.Other, hollow: true };
  if (cards.some(([, , dir]) => dir < 0)) return { color: "#9a9aae", dir: -1 };
  if (s.relics.length) return { color: "#cfcbe0" };
  return null;
}
function makeChoiceTickPlugin(ticks) {
  return {
    id: "choiceTicks",
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea: { bottom }, scales: { x } } = chart;
      ctx.save();
      ticks.forEach((t, i) => {
        if (!t || i < x.min || i > x.max) return;
        const px = x.getPixelForValue(i), y = bottom - 2, up = t.dir !== -1;
        ctx.beginPath();
        ctx.moveTo(px, up ? y - KEEP_TICK : y);
        ctx.lineTo(px - 4, up ? y : y - KEEP_TICK);
        ctx.lineTo(px + 4, up ? y : y - KEEP_TICK);
        ctx.closePath();
        if (t.hollow) { ctx.lineWidth = 1.5; ctx.strokeStyle = t.color; ctx.stroke(); }
        else { ctx.fillStyle = t.color; ctx.fill(); }
      });
      ctx.restore();
    },
  };
}

// The HP chart's hover box. Every floor: the HP left after it. A fight this player has won: first
// what it cost this run beside what their wins lose, a lane each for HP lost and HP left to see
// where this run falls, and a key to their marks; then the HP this run entered it with, beside the
// median and the worst quarter of their wins, and how often they won. `s` is hpWinsByNode's entry,
// or null.
// A hover box's lane: a track from 0 to `top`, a bar where this run's figure is (`you`, in the
// chart's own colour), the zone of the wins from their best quarter to their worst, a green cap at the
// good end, a red one at the bad end, and a thin line at the median or average win. `what` is the
// reading for a screen reader.
function tipLane(top, { you, youColour, mid, good, bad, what, markers = [] }) {
  const at = v => (v / top * 100).toFixed(1) + "%";
  const end = (v, colour) => `<span class="ft-end" style="left:${at(v)};background:${colour}"></span>`;
  return `<div class="ft-lane" role="img" aria-label="${what}">` +
    (good != null && bad != null ? `<span class="ft-zone" style="left:${at(Math.min(good, bad))};width:${at(Math.abs(good - bad))}"></span>` +
      end(good, GOOD_COLOUR) + end(bad, BAD_COLOUR) : "") +
    (mid == null ? "" : `<span class="ft-med" style="left:${at(mid)}"></span>`) +
    (you == null ? "" : `<span class="ft-you" style="left:${at(you)};background:${youColour}"></span>`) +
    markers.map((marker, index) => `<span class="ft-party-marker" title="${escapeHtml(marker.title)}"
      style="left:${at(marker.value)};top:${(index + 0.5) * 100 / markers.length}%;background:${marker.color}"></span>`).join("") +
    `</div>`;
}

// What the marks in a hover box's lanes are. One key, under every lane the box has, since the
// same marks mean the same thing in each.
function tipKey(color) {
  return `<div class="ft-key">${color ? `<span><i class="ft-you" style="background:${color}"></i>This run</span>` : ""}` +
    `<span><i class="ft-med"></i>Median win</span>` +
    `<span><i class="ft-end" style="background:${GOOD_COLOUR}"></i>Best 25% of wins</span>` +
    `<span><i class="ft-end" style="background:${BAD_COLOUR}"></i>Worst 25% of wins</span></div>`;
}

function hpTip(run, n, s, heading = true, color = "var(--gold)") {
  const head = heading ? floorTipHead(n) : "";
  const row = (label, you) => `<tr><td>${label}</td><td><b>${you}</b></td></tr>`;
  const left = row("Left with", `${n.hpAfter}<small>/${n.maxHp}</small>`);
  const healed = n.healed > 0 ? row("Healed", `+${n.healed}`) : "";
  if (!s) {
    const entry = keepFight(n) ? row("Entered with", n.hpBefore) + row("HP lost", n.dmg) : "";
    return `${head}<table>${entry}${healed}${left}</table>`;
  }
  // What the fight cost beside what their wins lose: the damage comparison, which is the signal.
  // HP left isn't compared: it is HP entering minus this, so it carries every earlier floor too.
  const top = Math.max(n.maxHp, n.dmg, s.heavy_wins_dmg);
  const lost = tipLane(top, { you: n.dmg, youColour: color, mid: s.avg_dmg, good: s.light_wins_dmg, bad: s.heavy_wins_dmg,
    what: `Lost ${n.dmg} HP; your wins' median ${s.avg_dmg}, worst quarter ${s.heavy_wins_dmg}, best quarter ${s.light_wins_dmg}` });
  return `${head}<div class="ft-lost"><div class="ft-lost-big">Lost <b${n.dmg > s.avg_dmg ? ` class="ft-worse"` : ""}>${n.dmg} HP</b></div>` +
    `<div class="ft-cap">Wins usually lose ${s.avg_dmg} · the worst quarter lose ${s.heavy_wins_dmg}</div></div>` +
    `<div class="ft-lanelabel">HP lost</div>${lost}${tipKey(color)}` +
    `<table>${row("Entered with", n.hpBefore)}${healed}${left}</table>` +
    `<div class="ft-cap">Won ${fmtInt(s.wins)} of ${fmtInt(s.runs)} (${s.win_pct}%) at ${KEEP_TIER_NAMES[keepTier(run.asc)]}</div>`;
}

function renderDetailHpChart(run) {
  closeChartExpand();
  const nodes = run.timeline || [];
  if (nodes.length === 0) {
    document.getElementById("detail-hp-box").style.display = "none";
    return;
  }
  document.getElementById("detail-hp-box").style.display = "";

  const partyColor = partySeatColor(chartPartySlot(run));
  const color = partyColor || HP_LINE;
  const labels = floorLabels(nodes);
  const hpData = nodes.map(n => n.hpAfter);
  const maxHpData = nodes.map(n => n.maxHp);

  if (detailHpChart) { detailHpChart.destroy(); detailHpChart = null; }

  // Only the hover box reads the wins now: what a fight cost beside what their wins lose. They
  // are this profile's wins, so a partner's copy of the run goes without.
  const wins = detailForeign ? [] : hpWinsByNode(run, nodes);

  // HP's swatch is the area's own fill; Max HP's is its thin line.
  document.getElementById("detail-hp-legend").innerHTML = `<div class="fl-items">` +
    `<span class="fl-item"><span class="fl-swatch" style="background:${color}33;border:2px solid ${color}"></span>HP</span>` +
    keepLegendEntry({ label: "Max HP", ...MAX_HP_STYLE }) + `</div>`;

  const yAxis = iconAxis({ min: 0 });

  const ctx = document.getElementById("detail-hp-chart").getContext("2d");
  detailHpChart = new Chart(ctx, {
    type: "line",
    plugins: [makeRangeBandPlugin(), makeActBoundaryPlugin(nodes), makeManyIconPlugin(nodes), makeHoverDotPlugin()],
    data: {
      labels,
      datasets: [
        {
          label: "HP",
          data: hpData,
          borderColor: color,
          backgroundColor: chartGradient(color),
          pointBackgroundColor: color,
          ...nodePoints(nodes, () => detailHpChart, (n, key) => n.type === "boss" || HP_ICON_KEYS.has(key) || (key === "unknown" && !!n.enc)),
          fill: true,
        },
        {
          label: "Max HP",
          data: maxHpData,
          ...MAX_HP_STYLE,
          stepped: "before",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      // Right: room for an icon on the last floor, and the same plot edge
      // as the deck and relic charts below.
      layout: { padding: { top: ACT_BAND, right: 24 } },
      interaction: { mode: "index", intersect: false },
      plugins: {
        // The key sits under the chart as HTML, like the deck, relic and
        // keeping-up charts, so all of them read the same.
        legend: { display: false },
        // The same hover box as Keeping Up by Floor: the floor, a small table, what it means.
        tooltip: { enabled: false, external: context => showFloorTip(context, i => hpTip(run, nodes[i], wins[i], true, partyColor)) },
      },
      scales: {
        x: floorAxis(actWindow(nodes)),
        y: yAxis,
      },
    },
  });
  bindRangeSelect(detailHpChart, nodes);
}

// ---- Gold chart ----

let detailGoldChart = null;

function renderDetailGoldChart(run) {
  closeChartExpand();
  const nodes = (run.timeline || []).filter(n => n.gold != null);
  if (nodes.length === 0) {
    document.getElementById("detail-gold-box").style.display = "none";
    return;
  }
  document.getElementById("detail-gold-box").style.display = "";

  const labels   = floorLabels(nodes);
  const goldData = nodes.map(n => n.gold);
  const color = partySeatColor(chartPartySlot(run)) || COLORS.gold;

  if (detailGoldChart) { detailGoldChart.destroy(); detailGoldChart = null; }

  const ctx = document.getElementById("detail-gold-chart").getContext("2d");
  detailGoldChart = new Chart(ctx, {
    type: "line",
    plugins: [makeRangeBandPlugin(), makeActBoundaryPlugin(nodes), makeManyIconPlugin(nodes), makeHoverDotPlugin()],
    data: {
      labels,
      datasets: [{
        label: "Gold",
        data: goldData,
        borderColor: color,
        backgroundColor: chartGradient(color),
        pointBackgroundColor: color,
        ...nodePoints(nodes, () => detailGoldChart, (n, key) => GOLD_ICON_KEYS.has(key)),
        fill: true,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      // Right: room for an icon on the last floor, and the same plot edge
      // as the deck and relic charts below.
      layout: { padding: { top: ACT_BAND, right: 24 } },
      interaction: { mode: "index", intersect: false },
      plugins: {
        // One line, named by the heading above, so no key.
        legend: { display: false },
        tooltip: { enabled: false, external: context => showFloorTip(context, i => `${floorTipHead(nodes[i])}<div>Gold: ${goldData[i]}</div>`) },
      },
      scales: {
        x: floorAxis(actWindow(nodes)),
        y: iconAxis({ min: 0 }),
      },
    },
  });
  bindRangeSelect(detailGoldChart, nodes);
}

// ---- Deck and relics by floor ----

// What the deck and relic bar held after each floor, one point per timeline
// node, rebuilt from run.py's extract_deck_history: a card counts at floor F
// if it was added by F and not yet removed or transformed away. Runs parsed
// before PARSER_VERSION 5 have no deckAdded and hide both charts.
//
// The deck chart is a mirror: card type stacked above the zero line, rarity
// below it, both adding up to the deck size. Categories stack outward in
// order, so what the run started with sits at the zero line and the rarer
// picks pile on the outside.
//
// Rarity wears the game's own colours -- grey Common, blue Uncommon, gold
// Rare -- the same in both charts. Type stays off blue and gold so the two
// halves can't be confused, stacked Attack, Power, Skill so red never sits
// next to green. Validated on the dark panel, adjacent pairs only (the greys
// and the gold sit outside the lightness band on purpose: they are the game's).
// The starting cards and relics aren't a colour at all: see isStarter.
const isCurse = info => info?.rarity === "Curse" || info?.type === "Curse";
const DECK_GROUPS = {
  rarity: {
    order: ["Basic", "Common", "Uncommon", "Rare", "Colorless", "Other", "Curse"],
    color: { Basic: "#9a9aae", Common: "#b6b6c4", Uncommon: "#4087de", Rare: "#eab532", Colorless: "#d37db8", Other: "#a76a33", Curse: "#b83b76" },
    // Colorless before rarity: a colorless Rare is a colorless card first.
    // Other is the rest outside the reward pools -- Ancient, Event, Status,
    // Token and Quest cards, each too few to read as its own band.
    of: card => {
      const info = cardInfo(card.id);
      return isCurse(info) ? "Curse"
        : info?.pool === "colorless" ? "Colorless"
        : ["Basic", "Common", "Uncommon", "Rare"].includes(info?.rarity) ? info.rarity : "Other";
    },
  },
  type: {
    order: ["Attack", "Power", "Skill", "Curse", "Other"],
    color: { Attack: "#d25030", Power: "#8459c3", Skill: "#40a35c", Curse: "#b83b76", Other: "#a76a33" },
    // cardTypeOf reads a rolled Mad Science's type from its props, which only
    // the final deck carries; one lost along the way stays Other.
    of: card => {
      if (isCurse(cardInfo(card.id))) return "Curse";
      const type = cardTypeOf(card);
      return ["Attack", "Skill", "Power"].includes(type) ? type : "Other";
    },
  },
};
const RELIC_GROUP = {
  order: ["Starter", "Common", "Uncommon", "Rare", "Shop", "Event", "Ancient"],
  color: { Starter: "#9a9aae", Common: "#b6b6c4", Uncommon: "#4087de", Rare: "#eab532", Shop: "#10a6ad", Event: "#d97230", Ancient: "#915dc5" },
  // The two "None" relics (deprecated ones) fold into Event, the catch-all
  // for relics no pool hands out.
  of: relic => {
    const rarity = relicInfo(relic.id)?.rarity;
    return RELIC_GROUP.order.includes(rarity) ? rarity : "Event";
  },
};

// Cards call it Basic, relics Starter; same meaning, so one name on both charts.
const rarityName = k => k === "Basic" ? "Starter" : k;
// The starting cards and relics are the given baseline: a dashed edge over
// diagonal hatching instead of a fill, so the band can't blur into Common but
// still reads as something being there.
const isStarter = k => k === "Basic" || k === "Starter";
function hatchPattern(color) {
  const tile = document.createElement("canvas");
  tile.width = tile.height = 8;
  const c = tile.getContext("2d");
  c.strokeStyle = color + "99";
  c.lineWidth = 1.5;
  c.beginPath();
  c.moveTo(-2, 10); c.lineTo(10, -2);
  c.moveTo(-2, 2);  c.lineTo(2, -2);
  c.moveTo(6, 10);  c.lineTo(10, 6);
  c.stroke();
  return c.createPattern(tile, "repeat");
}
const hatchCss = color => `repeating-linear-gradient(-45deg, ${color}99 0 1.5px, transparent 1.5px 4px)`;

// Only the notable gains get a marker over their floor: Uncommon and Rare
// cards, and Uncommon, Rare and Ancient relics. All one size; the ring colour says the rarity.
const CARD_MARK  = new Set(["Uncommon", "Rare"]);
const RELIC_MARK = new Set(["Uncommon", "Rare", "Ancient"]);
const MARK_SIZE  = { Uncommon: 38, Rare: 38, Ancient: 38 };
const MARK_RANK  = { Uncommon: 0, Rare: 1, Ancient: 2 };

let detailDeckChart  = null;
let detailRelicChart = null;

// [{id, props, added, removed}] for every card or relic the run ever held: the final
// ones (never removed) plus the ones lost along the way.
function heldItems(finalItems, added, lost) {
  return finalItems.map((x, i) => ({ id: x.id, props: x.props, added: added[i], removed: Infinity }))
    .concat(lost.map(([id, a, r]) => ({ id, added: a, removed: r })));
}

// Each character's starting deck as [id, copies], from the game's
// Models/Characters/*.cs StartingDeck. The game records these on floor 1, as it
// does Ascender's Bane.
const STARTING_DECKS = Object.fromEntries(Object.entries({
  IRONCLAD:    { STRIKE_IRONCLAD: 5, DEFEND_IRONCLAD: 4, BASH: 1 },
  SILENT:      { STRIKE_SILENT: 5, DEFEND_SILENT: 5, NEUTRALIZE: 1, SURVIVOR: 1 },
  DEFECT:      { STRIKE_DEFECT: 4, DEFEND_DEFECT: 4, ZAP: 1, DUALCAST: 1 },
  NECROBINDER: { STRIKE_NECROBINDER: 4, DEFEND_NECROBINDER: 4, BODYGUARD: 1, UNLEASH: 1 },
  REGENT:      { STRIKE_REGENT: 4, DEFEND_REGENT: 4, FALLING_STAR: 1, VENERATE: 1 },
  FOOL:        { STRIKE_FOOL: 5, DEFEND_FOOL: 4, FOOLISH_SHOT: 1 },
}).map(([char, deck]) => [char, Object.entries({ ...deck, ASCENDERS_BANE: 1 })
  .map(([name, n]) => [`CARD.${name}`, n])]));

// node.floor -> the ids of cards that entered the deck on that floor and are not
// already in the node's cardsRewarded or cardsBought (one shown copy cancels one
// gained copy): relic and event cards, curses, transform results, clones. Floor
// 1 also leaves out the starting deck. Empty without a floor for every card.
function floorCardsGained(run) {
  const out = new Map();
  const deck = run.finalDeck || [], added = run.deckAdded;
  if (!Array.isArray(added) || added.length !== deck.length) return out;
  const byFloor = new Map();
  heldItems(deck, added, run.cardsLost || []).forEach(card => {
    if (!byFloor.has(card.added)) byFloor.set(card.added, []);
    byFloor.get(card.added).push(card.id);
  });
  (run.timeline || []).forEach(node => {
    const ids = byFloor.get(node.floor + 1);
    if (!ids) return;
    const shown = new Map();
    const hide = (id, n = 1) => shown.set(id, (shown.get(id) || 0) + n);
    (node.cardsRewarded || []).forEach(id => hide(id));
    (node.cardsBought || []).forEach(id => hide(id));
    if (node.floor === 0) (STARTING_DECKS[run.char] || []).forEach(([id, n]) => hide(id, n));
    const rest = ids.filter(id => {
      if (!shown.get(id)) return true;
      shown.set(id, shown.get(id) - 1);
      return false;
    });
    if (rest.length) out.set(node.floor, rest);
  });
  return out;
}

// Per category, the count held after each node: floor F = node.floor + 1, the
// same 1-based floors floor_added_to_deck uses.
function countsByFloor(nodes, items, group) {
  const counts = {};
  group.order.forEach(k => { counts[k] = nodes.map(() => 0); });
  items.forEach(it => {
    const k = group.of(it);
    nodes.forEach((n, i) => {
      const f = n.floor + 1;
      if (it.added <= f && it.removed > f) counts[k][i]++;
    });
  });
  return counts;
}

const floorTotals = (nodes, counts, order) => nodes.map((_, i) => order.reduce((s, k) => s + counts[k][i], 0));
const usedKeys = (counts, order) => order.filter(k => counts[k].some(v => v > 0));

// Per node, the notable gains made there: [{id, rarity, src, name, count}].
// The same card several times on one floor (a Rare that copies itself) is one
// marker with a count, so it can't build a tower.
function floorMarks(nodes, items, group, marked, imgSrc, name) {
  const lists = nodes.map(() => []);
  items.forEach(it => {
    const rarity = group.of(it);
    const i = nodes.findIndex(n => n.floor + 1 === it.added);
    if (i >= 0 && marked.has(rarity)) lists[i].push({ id: it.id, rarity, src: imgSrc(it.id), name: name(it.id) });
  });
  return lists.map(list => {
    const merged = new Map();
    list.forEach(m => {
      if (merged.has(m.id)) merged.get(m.id).count++;
      else merged.set(m.id, { ...m, count: 1 });
    });
    return [...merged.values()].sort((a, b) => MARK_RANK[a.rarity] - MARK_RANK[b.rarity]);
  });
}

// Draws each floor's markers as round thumbnails ringed in their rarity colour,
// stacked upward from the top of that floor's stack. Images are shared between
// charts and redraw the chart once they decode.
const floorMarkImages = new Map();  // src -> Image
function makeMarkPlugin(marks, totals, colors, sizeScale = 1) {
  const font = "700 13px 'Segoe UI', system-ui, sans-serif";
  return {
    id: "floorMarks",
    afterDatasetsDraw(chart) {
      const { ctx, chartArea, scales: { x, y } } = chart;
      const badges = [];  // the ×N counts, drawn last so the next marker up can't cover them
      // Smaller on a narrow chart (a phone), where full-size markers bury the floors.
      const scale = sizeScale * Math.min(1, Math.max(0.6, chartArea.width / 700));
      marks.forEach((list, i) => {
        if (i < x.min || i > x.max) return;
        let lift = 4;
        list.forEach(m => {
          const size = Math.round(MARK_SIZE[m.rarity] * scale), r = size / 2;
          const cx = x.getPixelForValue(i), cy = y.getPixelForValue(totals[i]) - lift - r;
          lift += size + 2;
          ctx.save();
          ctx.beginPath();
          ctx.arc(cx, cy, r, 0, Math.PI * 2);
          ctx.fillStyle = "#16142a";
          ctx.fill();
          let img = m.src && floorMarkImages.get(m.src);
          if (m.src && !img) {
            img = new Image();
            img.src = m.src;
            floorMarkImages.set(m.src, img);
          }
          if (img && img.complete && img.naturalWidth) {
            ctx.save();
            ctx.beginPath();
            ctx.arc(cx, cy, r - 2, 0, Math.PI * 2);
            ctx.clip();
            const s = Math.max((size - 4) / img.naturalWidth, (size - 4) / img.naturalHeight);
            ctx.drawImage(img, cx - img.naturalWidth * s / 2, cy - img.naturalHeight * s / 2,
              img.naturalWidth * s, img.naturalHeight * s);
            ctx.restore();
          } else if (img) {
            redrawOnLoad(img, chart);
          }
          ctx.beginPath();
          ctx.arc(cx, cy, r - 1.25, 0, Math.PI * 2);
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = colors[m.rarity];
          ctx.stroke();
          ctx.restore();
          if (m.count > 1) badges.push(() => {
            ctx.font = font;
            const text = "×" + m.count, w = ctx.measureText(text).width + 6;
            ctx.fillStyle = "#16142a";
            ctx.beginPath();
            ctx.roundRect(cx + r - 6, cy + r - 10, w, 15, 7);
            ctx.fill();
            ctx.fillStyle = ACT_COLOUR;
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(text, cx + r - 3, cy + r - 2);
          });
        });
      });
      ctx.save();
      badges.forEach(draw => draw());
      ctx.restore();
    },
  };
}

// One stacked band: a 2px edge in the category colour over a 30% fill, or the
// starter hatching. Each band fills down to the band under it in its own stack,
// not to zero, so the translucent fills never pile up on each other.
function floorBands(bands) {
  return bands.map(({ key, data, color, stack }, i) => {
    const below = bands.slice(0, i).map(b => b.stack).lastIndexOf(stack);
    return {
      label: rarityName(key),
      data,
      stack,
      borderColor: color,
      backgroundColor: isStarter(key) ? hatchPattern(color) : color + "1f",
      borderWidth: 2,
      borderDash: isStarter(key) ? [5, 4] : [],
      pointHoverRadius: 5,
      pointBackgroundColor: color,
      fill: below >= 0 ? below : "origin",
    };
  });
}

// The hover box is plain HTML rather than Chart.js's canvas tooltip, so it can
// hold the floor's gains at full size: real card faces and relic text.
// One box serves every floor chart; it is rebuilt only when the floor changes.
//
// It has to be reachable. It opens straight below the pointer (above, near the bottom of
// the window), as wide as it needs and centred on it, so heading for it is a vertical move
// that stays on the same floor instead of sliding to the next one. A transparent strip
// fills the gap, and losing the point only starts a short grace period that entering the
// box cancels. Hover a pickup for its full card or relic. On touch there is no leaving, so
// the box stays until a tap elsewhere, Esc, a scroll or a resize.
let floorTip = null;
let floorTipTimer = 0;
let floorTipOver = false;
let floorTipSide = null;   // the side the open box took (below, above, clear-left ...), kept while the hover lasts
let floorTipTouch = false;
const floorTipPointer = { x: 0, y: 0 };
// Where the pointer was when the box opened, and which side of it the box is on.
const floorTipAnchor = { x: 0, y: 0, below: true, side: 0 };
// Listening from load, not from the box's first showing: the first tap on a chart is what
// opens the box, and its pointerdown has to be seen already to know it was a finger.
document.addEventListener("pointermove", e => {
  floorTipPointer.x = e.clientX; floorTipPointer.y = e.clientY;
  floorTipTouch = e.pointerType === "touch";
}, { passive: true, capture: true });
document.addEventListener("pointerdown", e => {
  floorTipTouch = e.pointerType === "touch";
  floorTipPointer.x = e.clientX; floorTipPointer.y = e.clientY;
  if (floorTipTouch && floorTip && floorTip.style.display === "block" && !floorTip.contains(e.target) && e.target.tagName !== "CANVAS") closeFloorTip();
});
const FLOOR_TIP_GRACE = 450;
// Is p on a straight line from a to some point of the rect r: on its way there?
function onTheWay(a, r, p) {
  const dx = p.x - a.x, dy = p.y - a.y;
  let lo = 0, hi = Infinity;
  for (const [d, from, min, max] of [[dx, a.x, r.left, r.right], [dy, a.y, r.top, r.bottom]]) {
    if (d === 0) { if (from < min || from > max) return false; continue; }
    const t1 = (min - from) / d, t2 = (max - from) / d;
    lo = Math.max(lo, Math.min(t1, t2));
    hi = Math.min(hi, Math.max(t1, t2));
  }
  return hi >= lo && hi >= 1;
}
// The pointer is between where it opened the box and the box, past the first few pixels
// (so scrubbing along the chart is still scrubbing): it is heading for it. The box then
// keeps its floor and stays open, however the pointer wanders on the way.
function floorTipApproached() {
  // A finger has no heading for the box: the docked sheet sits at a screen edge, far from
  // where the last mouse opened one, and holding the floor for it froze the scrub.
  if (floorTipTouch || !floorTip || floorTip.style.display !== "block" || floorTip.classList.contains("passive")) return false;
  const { x, y } = floorTipPointer, a = floorTipAnchor;
  // A box placed to the side lies along the direction the chart is read in: moving that way is
  // scrubbing to the next floor, never a trip to the box.
  if (a.side) return false;
  if (a.below ? y < a.y + 6 : y > a.y - 6) return false;
  return onTheWay(a, floorTip.getBoundingClientRect(), { x, y });
}
function closeFloorTip() {
  clearTimeout(floorTipTimer);
  floorTipOver = false;
  floorTipSide = null;
  if (!floorTip) return;
  floorTip.style.display = "none";
  unwatchPopup(floorTip);
  hideFloatingHtmlTooltip();
}
// Fixed widgets the page floats over its content (the Feedback launcher and panel): a box placed
// next to a chart keeps off them too.
function floatingWidgetRects() {
  const root = document.getElementById("gamma-feedback")?.shadowRoot;
  return ["launcher", "panel"].map(id => root?.getElementById(id))
    .filter(e => e && e.getClientRects().length).map(e => e.getBoundingClientRect());
}
function scheduleFloorTipClose() {
  clearTimeout(floorTipTimer);
  if (floorTipTouch) return;
  floorTipTimer = setTimeout(() => {
    if (floorTipOver) return;
    if (floorTipApproached()) scheduleFloorTipClose();
    else closeFloorTip();
  }, FLOOR_TIP_GRACE);
}
function createFloorTip() {
  floorTip = document.createElement("div");
  floorTip.className = "floor-tip";
  document.body.appendChild(floorTip);
  floorTip.addEventListener("pointerenter", () => { floorTipOver = true; clearTimeout(floorTipTimer); });
  floorTip.addEventListener("pointerleave", () => { floorTipOver = false; scheduleFloorTipClose(); });
  // A pickup chip: the full card or relic, as it shows everywhere else.
  floorTip.addEventListener("pointerover", e => {
    const chip = e.target.closest("[data-pick]");
    if (!chip) return;
    const [kind, id, up] = chip.dataset.pick.split(":");
    const html = kind === "relic" ? buildRelicTooltip(id) : buildCardTooltip(id, up === "1");
    showFloatingHtmlTooltip(chip, html);
  });
  // A finger "leaves" the chip the moment it lifts, which closed the card as the tap ended.
  // On touch it stays until a press elsewhere (tooltip.js dismissTipsOutside).
  floorTip.addEventListener("pointerout", e => {
    if (e.pointerType !== "touch" && e.target.closest("[data-pick]")) hideFloatingHtmlTooltip();
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeFloorTip(); });
  // A phone's address bar sliding away mid-drag fires resize with the same width; only a real
  // change (rotation) closes the sheet.
  let tipWidth = innerWidth;
  window.addEventListener("scroll", () => { if (floorTipTouch) closeFloorTip(); }, { passive: true });
  window.addEventListener("resize", () => {
    if (floorTipTouch && innerWidth !== tipWidth) closeFloorTip();
    tipWidth = innerWidth;
  }, { passive: true });
}
function showFloorTip(context, html) {
  // Picking a span of floors: the box would sit over the band being dragged.
  if (rangeDrag) return;
  if (!floorTip) createFloorTip();
  // Pointer is on the box: the chart can't see it any more, and its updates mean nothing.
  if (floorTipOver) return;
  const t = context.tooltip;
  const seen = t.opacity && t.dataPoints?.length;
  // On its way to the box: the chart's view of the pointer (another floor, or none) doesn't count.
  if (floorTipApproached()) { if (seen) clearTimeout(floorTipTimer); else scheduleFloorTipClose(); return; }
  if (!seen) { scheduleFloorTipClose(); return; }
  clearTimeout(floorTipTimer);
  const key = context.chart.id + ":" + t.dataPoints[0].dataIndex;
  // Placed once per floor, not on every pointer move, so the box doesn't slide away from a
  // pointer that is heading for it.
  if (floorTip.style.display === "block" && floorTip.dataset.key === key) return;
  const keepSide = floorTip.style.display === "block" ? floorTipSide : null;
  floorTip.innerHTML = html(t.dataPoints[0].dataIndex);
  floorTip.dataset.key = key;
  floorTip.style.display = "block";
  floorTip.style.maxHeight = "";
  floorTip.scrollTop = 0;
  unwatchPopup(floorTip);
  const { vw, vh } = viewportSize();
  const r = context.chart.canvas.getBoundingClientRect();
  // A finger covers what it points at, so on touch the box sits beside the touched point: above
  // it (below when the point is near the top of the screen), centred on the floor's column and
  // held inside the screen on both sides.
  floorTip.classList.remove("docked", "docked-top", "beside-r", "beside-l", "clipped");
  const partyDetails = floorTip.querySelector(".ft-party-player summary");
  const interactive = !!partyDetails || !!floorTip.querySelector("[data-pick], .ft-party-table a");
  if (floorTipTouch && partyDetails) {
    floorTip.style.left = floorTip.style.top = "";
    floorTip.scrollTop = 0;
    floorTip.classList.remove("above", "passive");
    floorTip.classList.add("docked");
    floorTip.classList.toggle("docked-top", r.top + t.caretY > vh / 2);
    return;
  }
  if (floorTipTouch) {
    floorTip.style.left = floorTip.style.top = "0px";
    floorTip.scrollTop = 0;
    const w = floorTip.offsetWidth, h = floorTip.offsetHeight;
    const px = r.left + t.caretX, py = floorTipPointer.y || r.top + t.caretY;
    const lift = 44;   // clears the fingertip
    const above = py - lift - h >= 8;
    const top = above ? py - lift - h : clampAxis(py + lift, h, vh);
    floorTip.classList.toggle("above", above);
    floorTip.classList.toggle("passive", !interactive);
    floorTip.style.left = clampAxis(px - w / 2, w, vw) + "px";
    floorTip.style.top = clampAxis(top, h, vh) + "px";
    if (h > vh - 16) { floorTip.style.maxHeight = `${vh - 16}px`; floorTip.classList.add("clipped"); }
    return;
  }
  // Centred on the floor's column, so the pointer is over the box's width however it drifts.
  const px = r.left + t.caretX, py = floorTipPointer.y || r.top + t.caretY;
  floorTip.classList.toggle("passive", !interactive);
  // What the box keeps off: the plot, and the chart's HTML key (the row of swatches beneath the canvas);
  // the Feedback widget that floats over the page's edge is slid clear of. The box goes below the plot,
  // else above it, else clear of the chart to its left or right (the nearer one first), else beside the
  // hovered column over the plot; the column itself, and the pointer, it never covers. A box taller than the free window scrolls.
  const area = context.chart.chartArea;
  const plot = { left: r.left + (area?.left ?? 0), right: r.left + (area?.right ?? r.width),
    top: r.top + (area?.top ?? 0), bottom: r.top + (area?.bottom ?? r.height) };
  const legendRow = context.chart.canvas.closest(".chart-wrap")?.previousElementSibling;
  const avoid = [plot];
  if (legendRow?.matches(".floor-legend")) avoid.push(legendRow.getBoundingClientRect());
  const leftFirst = px < r.left + r.width / 2;
  const defaultSides = ["below", "above", ...(leftFirst ? ["clear-left", "clear-right"] : ["clear-right", "clear-left"]), "right", "left"];
  // The side the box took at the first floor of this hover is tried first on every floor after it, so
  // scrubbing doesn't hop it between places; another side only when this one would clip.
  const sides = keepSide ? [keepSide, ...defaultSides.filter(s => s !== keepSide)] : defaultSides;
  // clear-* stays inside the chart's own panel, never over the run list beside it.
  const panel = context.chart.canvas.closest(".chart-expand-panel, .chart-box")?.getBoundingClientRect() || r;
  // Large, the floors are far apart: the box clears the whole floor, not a hair of its column, so the
  // pointer between two columns is never under it.
  const keepOff = context.chart.canvas.closest(".chart-expand-panel")
    ? Math.max(3, Math.abs(context.chart.scales.x.getPixelForValue(1) - context.chart.scales.x.getPixelForValue(0)) / 2 + 2) : 3;
  // The pointer can sit off the box's floor: on a floor with no point the chart shows the nearest one
  // (index mode). The box keeps clear of the pointer too, or it lands under it, and a press meant to
  // start a drag lands in the box.
  const ptrX = floorTipPointer.x >= plot.left && floorTipPointer.x <= plot.right ? floorTipPointer.x : px;
  const placeBox = first => {
    const res = placePopup(floorTip, { left: Math.min(px, ptrX) - keepOff, right: Math.max(px, ptrX) + keepOff, top: plot.top, bottom: plot.bottom }, {
      center: { y: py },
      sides, gap: { x: 13, y: 12 }, avoid, keepOut: floatingWidgetRects(), clearFrom: panel, within: panel, scrollable: true });
    // The hover's first side is what stays kept: a floor whose box does not fit there takes another side
    // for that floor only, and the next floor goes back to the kept one instead of hopping on from it.
    if (!keepSide) floorTipSide = res.side;
    floorTip.classList.toggle("above", res.side === "above");
    floorTip.classList.toggle("beside-r", res.side === "right");
    floorTip.classList.toggle("beside-l", res.side === "left");
    // A clipped box has to take the wheel to be read to the end.
    if (res.clipped) floorTip.classList.remove("passive");
    const beside = res.side !== "below" && res.side !== "above";
    const info = { below: res.side === "below", side: beside ? (res.side.endsWith("right") ? 1 : -1) : 0 };
    if (first) Object.assign(floorTipAnchor, { x: floorTipPointer.x || px, y: py }, info);
    else Object.assign(floorTipAnchor, info);
  };
  placeBox(true);
  // A card picture that loads late makes the box taller; it is placed again so it can't run out of the window.
  watchPopup(floorTip, () => placeBox(false));
}

const floorTipHead = (node, total, unit) => {
  const enc = node.enc ? fmtNodeLabel(node.enc) : titleCaseId(node.type || "");
  const fight = keepFight(node);
  const kind = node.type === "boss" ? "boss" : keepRank(node) ? "elite" : "monster";
  const key = DATA.nodeIcons?.[fight] ? fight : kind;
  const icon = fight ? nodeIconHtml(key, 24, kind) + " " : "";
  return `<div class="ft-head">${icon}<b>Floor ${node.floor + 1}</b> — ${enc}${total == null ? "" : ` · ${total} ${unit}`}</div>` +
    encounterArtHtml(node.fight || node.enc);
};
const floorTipCaption = (m, colors) =>
  `<div class="ft-cap">Gained${m.count > 1 ? " ×" + m.count : ""} · ` +
  `<span style="color:${colors[m.rarity]}">${m.rarity}</span></div>`;
// A phone's sheet has no room for card faces or relic text, so the floor's marked pickups are
// chips like the ones in Keeping Up by Floor: tap one for the full card or relic.
const floorTipChips = (marks, colors, relic) => `<div class="strength-chips">${marks.map(m =>
  `<span class="strength-chip" style="border-color:${colors[m.rarity]}" data-pick="${relic ? "relic" : "card"}:${m.id}${relic ? "" : ":0"}">` +
  `${m.src ? `<img src="${m.src}" alt="">` : ""}${m.name}${m.count > 1 ? " ×" + m.count : ""}</span>`).join("")}</div>`;

// The y axis's afterDataLimits for a chart with markers: raises the top (in
// steps of `step`) until every floor's stack of markers fits under it, so a
// tall stack near the peak isn't cut off at the top. At most twice the usual
// top: past that the areas would flatten out, so a freak stack clips instead.
// Matches makeMarkPlugin's sizes; the plot isn't laid out yet, so its size is
// the canvas less the act band and the floor axis, close enough.
function markHeadroom(marks, totals, step, sizeScale = 1) {
  return scale => {
    const { width, height } = scale.chart;
    const cap = scale.max * 2;
    const plotH = height - ACT_BAND - 60;
    const k = sizeScale * Math.min(1, Math.max(0.6, (width - 60) / 700));
    marks.forEach((list, i) => {
      if (!list.length) return;
      const h = list.reduce((n, m) => n + Math.round(MARK_SIZE[m.rarity] * k) + 2, 10);
      const need = h < plotH ? (totals[i] * plotH - scale.min * h) / (plotH - h) : Infinity;
      if (need > scale.max) scale.max = Math.min(cap, Math.ceil(need / step) * step);
    });
  };
}

// How many enemies the fight can have on the screen at once: fight_demand.py's `count`, the
// opening line-up the run files list. Encounters read before that field existed only say whether
// there was more than one, and those keep the cluster of three rather than invent a number.
const nodeEnemyCount = n => {
  const enc = n && n.turns ? n.fight || n.enc : "";
  const d = enc && DATA.fightDemand && DATA.fightDemand.encounters && DATA.fightDemand.encounters[enc];
  return d ? d.count || (d.many ? 3 : 1) : 1;
};

// A multi-enemy normal or elite fight wears its icon as a depth stack on every floor chart that
// draws fight icons: the marker in front, full size and opaque, and behind it one copy per extra
// enemy (capped at one copy, so two icons in all), smaller and fainter and stepped up and to the
// right, like an enemy receding into the distance. Drawn under the line. Bosses keep the single icon.
// chart.$manyIconsDrawn lists the floors that got a stack on the last draw, so a test can see
// the stacks are drawn rather than only that the data asks for them.
function makeManyIconPlugin(nodes) {
  return {
    id: "manyIcons",
    beforeDatasetsDraw(chart) {
      const { ctx, scales: { x, y } } = chart;
      const drawn = [];
      ctx.save();
      chart.data.datasets.forEach((ds, di) => {
        if (!Array.isArray(ds.pointStyle)) return;
        const meta = chart.getDatasetMeta(di);
        ds.pointStyle.forEach((_, i) => {
          const img = pointIcon(ds, i);
          if (!img || !img.complete || !img.naturalWidth) return;
          const radius = img.width / 2;
          const node = nodes[i];
          const count = node && node.type !== "boss" ? nodeEnemyCount(node) : 1;
          if (count < 2 || i < x.min || i > x.max) return;
          // The point's own animated position, not its final one: the chart eases the front icon
          // into place on load, and a copy drawn at the final spot would sit still while the
          // icon glides into it.
          const pt = meta.data[i];
          if (!pt || pt.skip) return;
          const cx = pt.x, cy = pt.y;
          const w0 = img.width || radius * 2, h0 = img.height || radius * 2;
          // The copies stay inside their own floor: the farthest one's right edge stops at the
          // midpoint to the next floor, so a stack never spills onto a neighbour's icon. Depth
          // comes more from going up than going sideways.
          // At most two icons, front plus one copy, even for three or more enemies: it always fits
          // its floor, and "more than one enemy" is what the stack says.
          const n = 1;
          // The copy always stays attached to the front icon (its centre within about half a radius
          // of it, so most of it is hidden behind): a copy floating free of its icon reads as a
          // stray enemy, and one stepped far sideways lands on the next floor's icon.
          const spacing = Math.abs(x.getPixelForValue(i + 1) - cx);
          const lastW = w0 * (1 - 0.2 * n);
          const dx = Math.max(radius * 0.1, Math.min(radius * 0.35, (spacing / 2 - lastW / 2) / n));
          const dy = radius * 0.45;
          for (let k = n; k >= 1; k--) {
            const sc = 1 - 0.2 * k, w = w0 * sc, h = h0 * sc;
            ctx.globalAlpha = 1 - 0.25 * k;
            ctx.drawImage(img, cx + k * dx - w / 2, cy - k * dy - h / 2, w, h);
          }
          drawn.push(i);
        });
      });
      ctx.restore();
      chart.$manyIconsDrawn = drawn;
    },
  };
}

// A floor chart draws its points as icons, not as dots, so a hovered floor would otherwise show
// nothing for itself but the hover box beside it. This puts a dot on the point the pointer is
// on: the line's own colour, ringed in the panel's, so it reads over an icon, an area fill or a
// bare line. Datasets that hide their points on hover (the average-win lines) are skipped, so
// the dot always lands on the series the floor is read from; the stacked bands (the deck and
// relic charts) have no points, so there the dot goes on top of the stack instead.
function makeHoverDotPlugin() {
  const points = ds => {
    const r = ds.pointHoverRadius;
    return Array.isArray(r) ? r.some(v => v > 0) : r === undefined || r > 0;
  };
  return {
    id: "hoverDot",
    afterDatasetsDraw(chart) {
      const active = (chart.tooltip?.getActiveElements?.() || [])
        .filter(a => a.element && chart.data.datasets[a.datasetIndex].data[a.index] != null);
      if (!active.length) return;
      const line = active.find(a => points(chart.data.datasets[a.datasetIndex]));
      const hit = line || active.reduce((best, a) => a.element.y < best.element.y ? a : best);
      const ds = chart.data.datasets[hit.datasetIndex];
      const own = Array.isArray(ds.borderColor) ? ds.borderColor[0] : ds.borderColor;
      const color = line ? own : "#e6e6ee";
      if (!color) return;
      const { ctx } = chart;
      ctx.save();
      ctx.beginPath();
      ctx.arc(hit.element.x, hit.element.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#16142a";
      ctx.stroke();
      ctx.restore();
    },
  };
}

// ---- A span of floors ----
// Dragging across any floor chart picks the floors under the pointer, and the page adds up what
// the run changed inside them: cards in, out and upgraded, relics gained and lost, beside what
// the span cost in fights, damage and gold. A stretch that went wrong can then be read as a
// whole instead of floor by floor. One span is live at a time and every floor chart draws it, so
// the HP chart's dip and the deck's growth line up under the same band. A mouse drags as soon as
// it is down; a finger drags once it has moved sideways (a tap is still the hover box, and an
// up-and-down swipe is still the page scrolling: the canvas only claims pan-y). Esc or a click
// clears it.
let rangeSel = null;      // {from, to}: floor numbers, as the axis numbers them (1-based)
let rangeChanges = null;  // the run's floorChanges(), or null when it has no deck history
let rangeNodes = [];      // its timeline
let rangeParty = null;    // Everyone: [{char, label, color, nodes, changes}], one per player, else null
let rangeDrag = null;     // {chart, nodes, host, from, moved} while a pointer is down on a chart
let rangePanels = [];     // one under every floor chart while a span is live
const RANGE_HINT_KEY = "slay-my-stats:range-used:v2";          // the gesture has been used
const rangeUsed = () => { try { return !!localStorage.getItem(RANGE_HINT_KEY); } catch { return false; } };
const RANGE_PILL_KEY = "slay-my-stats:drag-pill-ok:v1";       // the pill's Ok was clicked
const rangePillDone = () => { try { return !!localStorage.getItem(RANGE_PILL_KEY) || rangeUsed(); } catch { return false; } };
// A drag needs a pointer, not a finger, but a laptop with a touchscreen usually has both, and the
// mouse still drags: the pill shows wherever any precise pointer exists.
const hasFinePointer = () => window.matchMedia("(any-pointer: fine)").matches;

const floorOf = n => n.floor + 1;

function makeRangeBandPlugin() {
  const paint = (chart, ctx) => {
    const { chartArea, scales: { x } } = chart;
    const hits = [];
    chart.data.labels.forEach((label, i) => {
      const f = Number(label);
      if (f >= rangeSel.from && f <= rangeSel.to) hits.push(i);
    });
    if (!hits.length) return;
    // A category axis puts each point in the middle of its band, so the band is half a step out
    // either side of the first and last floor in the span.
    const step = Math.abs(x.getPixelForValue(1) - x.getPixelForValue(0)) || 24;
    const left = Math.max(chartArea.left, x.getPixelForValue(hits[0]) - step / 2);
    const right = Math.min(chartArea.right, x.getPixelForValue(hits[hits.length - 1]) + step / 2);
    ctx.save();
    ctx.fillStyle = "rgba(224, 196, 104, 0.13)";
    ctx.fillRect(left, chartArea.top, right - left, chartArea.bottom - chartArea.top);
    ctx.strokeStyle = "rgba(224, 196, 104, 0.6)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(left + 0.5, chartArea.top);
    ctx.lineTo(left + 0.5, chartArea.bottom);
    ctx.moveTo(right - 0.5, chartArea.top);
    ctx.lineTo(right - 0.5, chartArea.bottom);
    ctx.stroke();
    ctx.restore();
  };
  return {
    id: "rangeBand",
    // First, so the band sits under the lines, the icons and the markers.
    beforeDatasetsDraw(chart) { if (rangeSel) paint(chart, chart.ctx); },
  };
}

// The floor under a pointer: the chart's own axis decides, so a span lands on the right floor
// whatever that chart has filtered out of its own points.
function floorAtPointer(chart, nodes, clientX) {
  if (!chart.canvas) return null;   // a replaced chart's listeners are still on the canvas
  const idx = Math.round(chart.scales.x.getValueForPixel(clientX - chart.canvas.getBoundingClientRect().left));
  const node = nodes[Math.max(0, Math.min(nodes.length - 1, idx))];
  return node ? floorOf(node) : null;
}

function floorCharts() {
  return [detailHpChart, detailGoldChart, detailDeckChart, detailRelicChart, ...detailKeepCharts].filter(Boolean);
}

function drawFloorCharts() {
  floorCharts().forEach(c => c.draw("none"));
}

function bindRangeSelect(chart, nodes) {
  const canvas = chart.canvas;
  const host = canvas.closest(".chart-wrap") || canvas.parentElement;
  host.classList.add("range-ready");
  // The advice on the gesture, put where the eye is: a pill over the plot
  // while the pointer is on the chart, until it's acknowledged with Ok or the drag is first used.
  const dropPill = () => host.querySelector(".drag-hint")?.remove();
  const showPill = () => {
    if (!hasFinePointer() || rangePillDone() || host.querySelector(".drag-hint")) return;
    const hint = document.createElement("span"), ok = document.createElement("button");
    hint.className = "drag-hint";
    hint.textContent = "Drag across the chart to add up what changed over these floors";
    ok.type = "button";
    ok.textContent = "Ok";
    ok.onclick = () => {
      try { localStorage.setItem(RANGE_PILL_KEY, "1"); } catch { /* private mode */ }
      document.querySelectorAll(".drag-hint").forEach(p => p.remove());
    };
    hint.append(ok);
    host.appendChild(hint);
  };
  host.addEventListener("pointerenter", showPill);
  host.addEventListener("pointerleave", dropPill);
  canvas.addEventListener("pointerdown", e => {
    if (e.button !== 0 || !rangeChanges) return;
    const from = floorAtPointer(chart, nodes, e.clientX);
    if (from == null) return;
    if (e.pointerType === "touch") {   // armed: becomes a drag once the finger moves sideways
      touchStart = { x: e.clientX, y: e.clientY, from, id: e.pointerId };
      return;
    }
    beginDrag(e, from);
  });
  let touchStart = null;
  const beginDrag = (e, from) => {
    rangeDrag = { chart, nodes, host, from, moved: false };
    try { canvas.setPointerCapture(e.pointerId); } catch { /* pointer already gone */ }
    closeFloorTip();
    dropPill();
    try { localStorage.setItem(RANGE_HINT_KEY, "1"); } catch { /* private mode */ }
  };
  canvas.addEventListener("pointermove", e => {
    if (touchStart && !rangeDrag && e.pointerId === touchStart.id) {
      const dx = Math.abs(e.clientX - touchStart.x), dy = Math.abs(e.clientY - touchStart.y);
      if (dx > 10 && dx > dy) beginDrag(e, touchStart.from);
    }
    if (!rangeDrag || rangeDrag.chart !== chart) return;
    const to = floorAtPointer(chart, nodes, e.clientX);
    if (to == null) return;
    if (to !== rangeDrag.from) rangeDrag.moved = true;
    showRange(Math.min(rangeDrag.from, to), Math.max(rangeDrag.from, to));
  });
  const end = e => {
    // A swipe the page took for scrolling cancels the pointer: nothing was picked.
    if (e.pointerType === "touch") { touchStart = null; if (e.type === "pointercancel" && !rangeDrag) return; }
    if (!rangeDrag || rangeDrag.chart !== chart) return;
    const wasClick = !rangeDrag.moved;
    rangeDrag = null;
    if (canvas.hasPointerCapture?.(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
    if (wasClick) clearRange();
    else chartExpandRangeLayout();   // in the large view the summary docks once the drag is over
  };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
}

function showRange(from, to) {
  rangeSel = { from, to };
  drawFloorCharts();
  // The same list under every floor chart, not only the one dragged: the span is drawn on all of
  // them, so what it changed is read beside whichever one is being looked at.
  const html = rangeSummaryHtml();
  const hosts = floorCharts().map(c => c.canvas.closest(".chart-wrap")).filter(Boolean);
  hosts.forEach((wrap, i) => {
    const panel = rangePanels[i] || makeRangePanel();
    rangePanels[i] = panel;
    // After the chart's key, so the panel reads as that chart's without splitting the key from it.
    let anchor = wrap;
    while (anchor.nextElementSibling?.classList.contains("floor-legend")) anchor = anchor.nextElementSibling;
    if (anchor.nextElementSibling !== panel) anchor.after(panel);
    panel.innerHTML = html;
  });
  rangePanels.slice(hosts.length).forEach(p => p.remove());
  rangePanels.length = hosts.length;
  chartExpandRangeLayout();   // in the large view the summary docks beside or under the chart
}

function makeRangePanel() {
  const panel = document.createElement("div");
  panel.id = rangePanels.length ? "" : "detail-range-panel";
  panel.className = "range-panel";
  panel.addEventListener("click", e => { if (e.target.closest("[data-range-clear]")) clearRange(); });
  // A chip is small; hovering or focusing it opens the full card face or relic, as elsewhere.
  const openTip = e => {
    const chip = e.target.closest?.("[data-range-tip]");
    if (!chip) return;
    const [kind, id, up] = chip.dataset.rangeTip.split(":");
    showFloatingHtmlTooltip(chip, kind === "relic" ? buildRelicTooltip(id) : buildCardTooltip(id, up === "1"));
  };
  const closeTip = e => { if (e.target.closest?.("[data-range-tip]") && e.pointerType !== "touch") hideFloatingHtmlTooltip(); };
  panel.addEventListener("pointerover", openTip);
  panel.addEventListener("pointerout", closeTip);
  panel.addEventListener("focusin", e => { if (keyboardFocus(e.target)) openTip(e); });
  panel.addEventListener("pointerdown", e => { if (e.pointerType !== "mouse") openTip(e); });
  panel.addEventListener("focusout", closeTip);
  return panel;
}

function clearRange() {
  rangeSel = null;
  rangeDrag = null;
  rangePanels.forEach(p => p.remove());
  rangePanels = [];
  drawFloorCharts();
  chartExpandRangeLayout();   // the large view gives the chart its full size back
}

document.addEventListener("keydown", e => { if (e.key === "Escape" && rangeSel) clearRange(); });
// A click anywhere off the panels clears the span; a click on a chart is that chart's own
// business (it clears there, or starts another drag).
document.addEventListener("pointerdown", e => {
  if (!rangeSel || rangeDrag) return;
  if (e.target.closest?.(".range-panel") || e.target.tagName === "CANVAS") return;
  clearRange();
});

// The span added up: what went into the deck and what came out, the relics, and what the floors
// cost. Every list is one entry per card or relic, merged into a count when the same one came in
// twice, and a card that was upgraded wears an arrow instead of counting as one out and one in.
function rangeSummaryHtml() {
  const { from, to } = rangeSel;
  const tally = list => {
    const counts = new Map();
    const ups = new Map();
    list.forEach(({ id, up }) => { counts.set(id, (counts.get(id) || 0) + 1); if (!ups.has(id)) ups.set(id, up); });
    return [...counts].map(([id, n]) => ({ id, n, up: ups.get(id) }));
  };
  const chip = (src, label, n, cls = "", id = "", tip = "") =>
    `<span class="range-chip${cls}"${id ? ` data-id="${escapeHtml(id)}"` : ""}${tip ? ` data-range-tip="${escapeHtml(tip)}" tabindex="0"` : ""}>${src ? `<img src="${src}" alt="">` : ""}${escapeHtml(label)}${n > 1 ? ` ×${n}` : ""}</span>`;
  const cardName = id => cardInfo(id)?.title || fmtCardLabel(id);
  const relicName = id => relicInfo(id)?.title || fmtRelicLabel(id);
  const group = (head, list, kind, name, cls = "") => {
    if (!list.length) return "";
    const src = kind === "card" ? cardImgSrc : relicImgSrc;
    return `<div class="range-group"><span class="range-head">${head}</span>` +
      tally(list).map(({ id, n, up }) => chip(src(id), name(id), n, cls, id, `${kind}:${id}:${up > 0 || cls ? 1 : 0}`)).join("") + `</div>`;
  };
  // One copy of the run over the span: what its floors cost and what changed in its deck.
  const section = (nodes, changes) => {
    const floors = nodes.filter(n => floorOf(n) >= from && floorOf(n) <= to);
    const fights = floors.filter(n => n.turns).length;
    const dmg = floors.reduce((s, n) => s + (n.dmg || 0), 0);
    const gold = floors.reduce((s, n) => s + (n.goldGained || 0), 0);
    const hp = floors.length && floors[0].hpBefore != null && floors[floors.length - 1].hpAfter != null
      ? [floors[0].hpBefore, floors[floors.length - 1].hpAfter] : null;
    const inPlay = { added: [], removed: [], upgraded: [], relicsIn: [], relicsOut: [] };
    (changes || []).forEach((change, i) => {
      const f = floorOf(nodes[i]);
      if (f < from || f > to) return;
      change.cards.forEach(([id, up, dir]) =>
        inPlay[dir > 0 ? "added" : dir < 0 ? "removed" : "upgraded"].push({ id, up }));
      change.relics.forEach(([id, , dir]) => inPlay[dir > 0 ? "relicsIn" : "relicsOut"].push({ id }));
    });
    const groups = group("Cards in", inPlay.added, "card", cardName) +
      group("Upgraded", inPlay.upgraded, "card", cardName, " up") +
      group("Cards out", inPlay.removed, "card", cardName) +
      group("Relics in", inPlay.relicsIn, "relic", relicName) +
      group("Relics out", inPlay.relicsOut, "relic", relicName);
    const meta = [
      floors.length ? `${floors.length} ${floors.length === 1 ? "floor" : "floors"}` : "",
      fights ? `${fights} ${fights === 1 ? "fight" : "fights"}` : "",
      dmg ? `${dmg} damage taken` : "",
      gold ? `${gold} gold gained` : "",
      hp ? `HP ${hp[0]} → ${hp[1]}` : "",
    ].filter(Boolean).join(" · ");
    const empty = changes ? "Nothing changed in these floors." : "This run has no deck history to add up.";
    return { meta, groups: `<div class="range-groups">${groups || `<span class="range-empty">${empty}</span>`}</div>` };
  };
  const title = `<span class="range-title">${from === to ? `Floor ${from}` : `Floors ${from}–${to}`}</span>`;
  const clear = `<button type="button" class="range-clear" data-range-clear aria-label="Clear the selected floors">✕</button>`;
  const hint = `<div class="range-hint">Drag across any floor chart to pick another span; Esc or a click clears it.</div>`;
  if (rangeParty) {
    return `<div class="range-top">${title}${clear}</div>` + rangeParty.map(p => {
      const { meta, groups } = section(p.nodes, p.changes);
      return `<div class="range-player"><div class="range-who" style="border-color:${p.color}">${charIconHtml(p.char)}` +
        `<span class="range-who-name">${escapeHtml(p.label)}</span><span class="range-meta">${meta}</span></div>${groups}</div>`;
    }).join("") + hint;
  }
  const { meta, groups } = section(rangeNodes, rangeChanges);
  return `<div class="range-top">${title}<span class="range-meta">${meta}</span>${clear}</div>${groups}${hint}`;
}

// Read the act picker's floor labels before Chart.js resolves point options.
const floorDotDensity = {
  id: "floorDotDensity",
  beforeUpdate(chart) {
    const { labels } = chart.data;
    const { min, max } = chart.options.scales.x;
    const first = min == null ? 0 : labels.indexOf(min);
    const end = max == null ? labels.length : labels.indexOf(max) + 1;
    for (const dataset of chart.data.datasets) {
      if (dataset.showLine === false) continue;
      const visiblePoints = dataset.data.slice(first, end).filter(Number.isFinite).length;
      // A scriptable radius refreshes the point options on update("none").
      dataset.pointRadius = () => visiblePoints > 15 ? 0 : CHART_POINT;
    }
  },
};

function floorChartConfig(nodes, plugins, tip, y, datasets, view = {}) {
  return {
    type: "line",
    plugins: [makeRangeBandPlugin(), makeActBoundaryPlugin(nodes), makeManyIconPlugin(nodes), makeHoverDotPlugin(), ...plugins],
    data: { labels: floorLabels(nodes), datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      // Right: room for a ×N badge on the last floor.
      layout: { padding: { top: ACT_BAND, right: 24 } },
      interaction: { mode: "index", intersect: false },
      // The HTML legend under the chart (floorLegend) replaces Chart.js's.
      plugins: { legend: { display: false }, tooltip: { enabled: false, external: tip } },
      scales: {
        x: floorAxis({ stacked: true, ...view }),
        // includeBounds off: the top is wherever the markers needed it, not a
        // round number, so it gets no label of its own crowding the last one.
        y: { stacked: true, ...y, afterFit: floorYFit, ticks: { precision: 0, includeBounds: false, ...y.ticks } },
      },
    },
  };
}

// The legend: one row per half (or one for relics), then the marker key.
function floorLegendRow(head, keys, colors) {
  return `<div class="fl-head">${head}</div><div class="fl-items">${keys.map(k => {
    const fill = isStarter(k) ? hatchCss(colors[k]) : colors[k] + "4d";
    return `<span class="fl-item"><span class="fl-swatch" style="background:${fill};border:2px ${isStarter(k) ? "dashed" : "solid"} ${colors[k]}"></span>${rarityName(k)}</span>`;
  }).join("")}</div>`;
}
function floorMarkerRow(keys, colors) {
  return `<div class="fl-head">Markers</div><div class="fl-items">${keys.map(k => {
    const d = MARK_SIZE[k] * 0.6;
    return `<span class="fl-item"><span class="fl-ring" style="border-color:${colors[k]};width:${d}px;height:${d}px"></span>${k} gained</span>`;
  }).join("")}</div>`;
}

function renderDetailDeckChart(run, panel = null) {
  closeChartExpand();
  const get = part => panel ? panel.querySelector(`[data-chart-part="${part}"]`) : document.getElementById(`detail-deck-${part}`);
  const nodes = run.timeline || [];
  const box = get("box");
  if (nodes.length === 0 || !run.deckAdded) { box.style.display = "none"; return; }
  box.style.display = "";
  if (!panel && detailDeckChart) { detailDeckChart.destroy(); detailDeckChart = null; }

  const { rarity: R, type: T } = DECK_GROUPS;
  const items = heldItems(run.finalDeck || [], run.deckAdded, run.cardsLost || []);
  const byR = countsByFloor(nodes, items, R), byT = countsByFloor(nodes, items, T);
  const byTR = countsByFloor(nodes, items, {
    order: T.order.flatMap(t => R.order.map(r => t + "|" + r)),
    of: c => T.of(c) + "|" + R.of(c),
  });
  const totals = floorTotals(nodes, byR, R.order);
  const cardName = id => cardInfo(id)?.title || fmtCardLabel(id);
  const marks = floorMarks(nodes, items, R, CARD_MARK, cardImgSrc, cardName);
  const tKeys = usedKeys(byT, T.order), rKeys = usedKeys(byR, R.order);

  // The breakdown is a type × rarity table; the floor's marked cards follow it
  // as real card faces.
  const tip = context => showFloorTip(context, i => {
    const rows = tKeys.filter(t => byT[t][i] > 0);
    const cols = [...new Set(["Basic", "Common", "Uncommon", "Rare", ...rKeys])];
    const cell = (t, c) => byTR[t + "|" + c][i] || "";
    // A phone's sheet is too narrow for eight rarity columns, so there the rarities run down
    // and only those with cards on this floor are listed.
    const rar = cols.filter(c => rows.some(t => cell(t, c)));
    const table = floorTipTouch
      ? `<table><tr><th></th>${rows.map(t => `<th style="color:${T.color[t]}">${t}</th>`).join("")}<th>All</th></tr>` +
        rar.map(c => `<tr><td style="color:${R.color[c]}">${rarityName(c)}</td>${rows.map(t => `<td>${cell(t, c)}</td>`).join("")}<td><b>${rows.reduce((n, t) => n + (byTR[t + "|" + c][i] || 0), 0)}</b></td></tr>`).join("") +
        `<tr class="ft-through"><td>All</td>${rows.map(t => `<td>${byT[t][i]}</td>`).join("")}<td>${totals[i]}</td></tr></table>`
      : `<table><tr><th></th>${cols.map(c => `<th style="color:${R.color[c]}">${rarityName(c)}</th>`).join("")}<th>All</th></tr>` +
        rows.map(t => `<tr><td style="color:${T.color[t]}">${t}</td>${cols.map(c => `<td>${cell(t, c)}</td>`).join("")}<td><b>${byT[t][i]}</b></td></tr>`).join("") +
        `</table>`;
    if (floorTipTouch) return `${floorTipHead(nodes[i], totals[i], "cards")}${table}${marks[i].length ? floorTipChips(marks[i], R.color, false) : ""}`;
    const big = marks[i].length ? `<div class="ft-big">${marks[i].map(m =>
      `<div class="ft-card">${renderCardFace(m.id, 0, "xl") || `<b>${m.name}</b>`}${floorTipCaption(m, R.color)}</div>`).join("")}</div>` : "";
    return `<div class="ft-row"><div>${floorTipHead(nodes[i], totals[i], "cards")}${table}</div>${big}</div>`;
  });

  // Zero line, with each half named at its left end.
  const halves = {
    id: "deckHalves",
    afterDatasetsDraw(chart) {
      const { ctx, chartArea: { left, right }, scales: { y } } = chart;
      const y0 = y.getPixelForValue(0);
      ctx.save();
      ctx.strokeStyle = ACT_COLOUR;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(left, y0);
      ctx.lineTo(right, y0);
      ctx.stroke();
      ctx.font = "700 14px 'Segoe UI', system-ui, sans-serif";
      ctx.textAlign = "left";
      ctx.fillStyle = ACT_COLOUR;
      ctx.textBaseline = "bottom";
      ctx.fillText("▲ TYPE", left + 6, y0 - 5);
      ctx.textBaseline = "top";
      ctx.fillText("▼ RARITY", left + 6, y0 + 5);
      ctx.restore();
    },
  };

  // Headroom over the peak for the markers, rounded to tens, and more where
  // a floor's stack of markers needs it.
  const peak = Math.max(...totals);
  const y = {
    min: -Math.ceil((peak + 2) / 10) * 10,
    max: Math.ceil(peak * 1.3 / 10) * 10,
    afterDataLimits: markHeadroom(marks, totals, 10, panel ? 0.75 : 1),
    ticks: { callback: v => Math.abs(v) },
  };
  const chart = new Chart(get("chart").getContext("2d"),
    floorChartConfig(nodes, [floorDotDensity, makeMarkPlugin(marks, totals, R.color, panel ? 0.75 : 1), halves], tip, y, floorBands([
      ...tKeys.map(k => ({ key: k, data: byT[k], color: T.color[k], stack: "type" })),
      ...rKeys.map(k => ({ key: k, data: byR[k].map(v => -v), color: R.color[k], stack: "rarity" })),
    ]), actWindow(nodes)));
  bindRangeSelect(chart, nodes);
  if (!panel) detailDeckChart = chart;

  get("legend").innerHTML =
    floorLegendRow("▲ Type", tKeys, T.color) +
    floorLegendRow("▼ Rarity", rKeys, R.color) +
    floorMarkerRow(["Uncommon", "Rare"], R.color);
  return chart;
}

// Each act's label with the count beside it, at that act's last recorded floor. A multiplayer run
// lists every player's count after the label: no table, no row of its own.
function renderActCounts(boxId, players, run, noun, held) {
  const box = document.getElementById(boxId);
  const rows = (players || [{ label: fmtCharName(run.char), run }]).map(player => {
    const { timeline = [] } = player.run;
    const floors = new Map();
    for (const node of timeline) floors.set(node.act, node.floor + 1);
    return { label: player.label, color: player.color, floors, items: held(player.run) };
  });
  const acts = Array.from(new Set(rows.flatMap(row => [...row.floors.keys()]))).sort((a, b) => a - b);
  if (!acts.length || !rows.some(row => row.items)) {
    box.innerHTML = "";
    return;
  }
  const many = rows.length > 1;
  const who = (label, color) => many ? `<span class="act-count-who">${color ? `<span class="fl-swatch" style="border-top:3px solid ${color};height:0"></span>` : ""}${escapeHtml(label)}</span>` : "";
  box.innerHTML = `<p class="chart-caption">${noun[0].toUpperCase() + noun.slice(1)} held at the end of each act</p><div class="act-counts">${acts.map(act => {
    const counts = rows.map(({ label, color, floors, items }) => {
      const floor = floors.get(act);
      if (!floor || !items) return `<span class="act-count" aria-label="Unavailable">${who(label, color)}<b>—</b></span>`;
      const n = items.filter(item => item.added <= floor && item.removed > floor).length;
      return `<span class="act-count" title="Floor ${floor}">${who(label, color)}<span><b>${fmtInt(n)}</b> ${noun}</span></span>`;
    }).join("");
    return `<span class="act-counts-act"><span class="act-counts-label">${ACT_LABELS[act] || `Act ${act}`}</span><span class="act-counts-list">${counts}</span></span>`;
  }).join("")}</div>`;
}

function renderDeckActCounts(run, players) {
  renderActCounts("detail-deck-act-counts", players, run, "cards", r => {
    const { finalDeck = [], deckAdded, cardsLost = [] } = r;
    return Array.isArray(deckAdded) && deckAdded.length === finalDeck.length ? heldItems(finalDeck, deckAdded, cardsLost) : null;
  });
}

function renderRelicActCounts(run, players) {
  renderActCounts("detail-relic-act-counts", players, run, "relics", r =>
    r.relicsAdded ? heldItems(r.finalRelics || [], r.relicsAdded, r.relicsLost || []) : null);
}

function renderDetailRelicChart(run, panel = null) {
  closeChartExpand();
  const get = part => panel ? panel.querySelector(`[data-chart-part="${part}"]`) : document.getElementById(`detail-relic-${part}`);
  const nodes = run.timeline || [];
  const box = get("box");
  if (nodes.length === 0 || !run.relicsAdded) { box.style.display = "none"; return; }
  box.style.display = "";
  if (!panel && detailRelicChart) { detailRelicChart.destroy(); detailRelicChart = null; }

  const G = RELIC_GROUP;
  const items = heldItems(run.finalRelics || [], run.relicsAdded, run.relicsLost || []);
  const counts = countsByFloor(nodes, items, G);
  const totals = floorTotals(nodes, counts, G.order);
  const marks = floorMarks(nodes, items, G, RELIC_MARK, relicImgSrc, id => relicInfo(id)?.title || fmtRelicLabel(id));
  const keys = usedKeys(counts, G.order);

  // The count per rarity; the floor's marked relics follow with their text.
  const tip = context => showFloorTip(context, i => {
    const table = `<table>${keys.filter(k => counts[k][i] > 0).map(k =>
      `<tr><td style="color:${G.color[k]}">${k}</td><td>${counts[k][i]}</td></tr>`).join("")}</table>`;
    if (floorTipTouch) return `${floorTipHead(nodes[i], totals[i], "relics")}${table}${marks[i].length ? floorTipChips(marks[i], G.color, true) : ""}`;
    const big = marks[i].length ? `<div class="ft-big ft-col">${marks[i].map(m => {
      const p = relicTextParts(m.id) || { name: m.name, desc: "" };
      return `<div class="ft-relic" style="border-color:${G.color[m.rarity]}">${m.src ? `<img src="${m.src}" alt="">` : ""}<div>
        <div class="ft-relic-name">${p.name}</div>${floorTipCaption(m, G.color)}<div class="ft-relic-desc">${p.desc}</div></div></div>`;
    }).join("")}</div>` : "";
    return `<div class="ft-row"><div>${floorTipHead(nodes[i], totals[i], "relics")}${table}</div>${big}</div>`;
  });

  const peak = Math.max(...totals);
  const chart = new Chart(get("chart").getContext("2d"),
    floorChartConfig(nodes, [floorDotDensity, makeMarkPlugin(marks, totals, G.color, panel ? 0.75 : 1)], tip,
      { min: 0, max: Math.ceil(peak * 1.3 / 2) * 2, afterDataLimits: markHeadroom(marks, totals, 2, panel ? 0.75 : 1) },
      floorBands(keys.map(k => ({ key: k, data: counts[k], color: G.color[k], stack: "relics" }))), actWindow(nodes)));
  bindRangeSelect(chart, nodes);
  if (!panel) detailRelicChart = chart;

  get("legend").innerHTML =
    floorLegendRow("Rarity", keys, G.color) +
    floorMarkerRow(["Uncommon", "Rare", "Ancient"], G.color);
  return chart;
}

// ---- Keeping up by floor ----

// Charts in the order the box shows them (HP by floor leads, from renderDetailHpChart): damage
// taken, damage done, deck composition, energy and cards. Each has its own hover box, and every point is the fight on that floor:
// nothing is averaged across different monsters. An icon marks what winners did on that
// fight, and shows what kind of fight it was. Above them each act is read the same way,
// its fights summed against what winners did on each. DATA.fightDemand
// (tools/power_curve/fight_demand.py) is the fight's side: its HP, and the average turns
// and damage taken of runs that won it with the monsters tuned the same, whoever played
// them. A run the mod has been in also has what the fight did inside (run.measured on the
// site, DATA.measuredRuns for local logs; tools/power_curve/export_measured.py), and only
// those runs can show energy and cards: a run file doesn't say.
const KEEP_LINES = {
  damage: { label: "Damage done", color: YOUR_LINE },
  taken:  { label: "Damage taken", color: YOUR_LINE },
  drawn:  { label: "Cards drawn", color: "#9b7fe0" },
  played: { label: "Cards played", color: "#2fa384" },
  energy: { label: "Card cost", color: "#b5861a" },
};
// Your run is the same solid gold line (YOUR_LINE) on the HP, damage done and damage taken charts.
// In the tip's split bar the incoming damage is red, next to blocked in blue and healed in green.
const KEEP_DEMAND_COLOR = "#c4c4d4";
const KEEP_ENERGY_SPENT = {
  label: "Energy spent", color: KEEP_DEMAND_COLOR,
  style: { borderDash: [5, 3], order: -1, pointRadius: 2 },
};
const KEEP_RESOURCE_LINES = {
  // Dashed: blue-violet Cards drawn and this blue are close, so one of the pair carries a dash.
  gained: { label: "Energy gained", color: "#5aa0e6", icon: "energy", dash: [3, 3], style: { borderDash: [3, 3] } },
  stars: { label: "Stars gained", color: "#ec86c8", icon: "stars" },
};
const resourceRate = (row, key) => Number.isFinite(row?.[key]) && row.resourceTurns > 0
  ? row[key] / row.resourceTurns : null;
// The benchmark lines are the chart system's dashed lavender reference line.
const KEEP_AVERAGE_STYLE = { label: "Average win", ...chartRefLine(), order: 10 };
const MAX_HP_STYLE = chartRefLine();
const KEEP_TURN_STYLE = { label: "Fight turns", borderColor: "#8fb7e8", order: 5 };

function keepLegendEntry({ label, borderColor, borderDash, borderWidth = CHART_LINE }) {
  const [dash, gap] = borderDash || [];
  const background = dash ? `repeating-linear-gradient(90deg, ${borderColor} 0 ${dash}px, transparent ${dash}px ${dash + gap}px)` : borderColor;
  return `<span class="fl-item"><span class="strength-key" style="background:${background};height:${borderWidth}px${dash ? ";width:24px" : ""}"></span>${label}</span>`;
}
// What arrived on a turn, split: blocked, healed off, and what got through (red). Each has an icon and a label as well, so colour is never the only cue.
const KEEP_SPLIT = { blocked: "#5aa0e6", healed: COLORS.win, through: COLORS.loss };
// How a reading is named on the page. The keys ("ahead", "meeting", "behind") are
// fight_demand.py's and the CSS classes'; OP, above Hype, is a run's alone.
const KEEP_WORDS = { ahead: "Hype", meeting: "Mid", behind: "Rough" };
// 16px glyphs for the metrics, drawn in the colour of their line on the charts.
const KEEP_ICONS = {
  turns: `<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 4.5V8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>`,
  damage: `<path d="M3 13 12.5 3.5M8.5 3h4.5v4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`,
  taken: `<path d="M8 1.5l1.8 4.3 4.5.4-3.4 3 1 4.4L8 11.1l-3.9 2.5 1-4.4-3.4-3 4.5-.4z" fill="currentColor"/>`,
  blocked: `<path d="M8 1.5l5 2v4.2c0 3-2.1 5.1-5 6.8-2.9-1.7-5-3.8-5-6.8V3.5z" fill="currentColor"/>`,
  healed: `<path d="M8 14C3 10.5 1.8 8 1.8 5.8 1.8 4 3.2 2.8 4.8 2.8c1.2 0 2.5.7 3.2 1.9.7-1.2 2-1.9 3.2-1.9 1.6 0 3 1.2 3 3 0 2.2-1.2 4.7-6.2 8.2z" fill="currentColor"/>`,
  energy: `<path d="M9.3 1L3.5 9h4l-.8 6L12.5 7h-4z" fill="currentColor"/>`,
  stars: `<path d="M8 1.5 10 6l4.5.5-3.4 3 1 4.5L8 11.5 3.9 14l1-4.5-3.4-3L6 6z" fill="currentColor"/>`,
  draw: `<rect x="3.5" y="2" width="9" height="12" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.6"/>`,
  // Drawn is the outline, played the same card filled: a card in hand and a card used.
  played: `<rect x="3.5" y="2" width="9" height="12" rx="1.6" fill="currentColor"/>`,
};
const keepIcon = (name, color) =>
  `<svg class="keep-ico" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" style="color:${color}">${KEEP_ICONS[name]}</svg>`;
// Fights an act takes before it gets a reading: fight_demand.py's ACT_MIN.
const KEEP_ACT_MIN = 3;
// The acts a run has to read ahead in to be OP: fight_demand.py's OP_ACTS, counted from 1.
const KEEP_OP_ACTS = [2, 3];
// A reading's mark: the shape says it as well as the colour.
// Fight icons on a chart, in px: up to the HP and gold charts' size, and a floor and a
// half wide when a run has many floors; still readable on a phone.
const KEEP_ICON = { min: 16, max: NODE_POINT };
// How big a fight icon is on those charts. A desktop has room for a floor and a half; a phone
// fits one act into its width, so the icon goes just under the floor spacing there instead of
// piling up on its neighbours.
const keepIconSize = (width, floors) => isPhone()
  ? Math.round(Math.min(NODE_POINT_PHONE, Math.max(12, width / floors)))
  : Math.round(Math.min(KEEP_ICON.max, Math.max(KEEP_ICON.min, 1.7 * width / floors)));
// The kinds of fight, in the order an act card lists them.
const KEEP_KINDS = { monster: "Normal", elite: "Elites", boss: "Boss" };
// How each tier is named on the page: fight_demand.py's TIER_NAMES, for a reader.
const KEEP_TIER_NAMES = ["A0–7", "A8+"];
let detailKeepCharts = [];

// The measured series for this run, aligned to the chart's nodes by floor number. The run
// carries its own when the site read its event log at upload (infra/lambda/ingest/measured.py);
// DATA.measuredRuns is the same read for the owner's logs on this machine. Null when the run
// has no event log, which is most of them.
function measuredStrengthByNode(run, nodes) {
  const rows = run.measured || (DATA.measuredRuns || {})[run.ts];
  if (!rows || !rows.length) return null;
  const byFloor = new Map(rows.map(r => [r.floor, r]));
  return nodes.map(n => byFloor.get(n.floor + 1) || null);
}

const damageFloorKey = n => `${n.floor}:${keepFight(n)}`;
const hasPartyDamage = run => run?.measured?.some(row =>
  Array.isArray(row.damageBySlot) && row.damageBySlot.length === run.party?.length);
const hasRecordedParty = run => hasPartyDamage(run) ||
  run.partySeats?.some(seat => seat?.timeline?.length) ||
  run.measured?.some(row => [row.incomingBySlot, row.playBySlot].some(
    values => Array.isArray(values) && values.length === run.party?.length) || Array.isArray(row.supportBySlot));

const hasCompletePartyCombat = run => {
  const fights = (run.timeline || []).filter(keepFight);
  const measured = measuredStrengthByNode(run, fights);
  return run.party?.length && fights.length && measured?.every(row =>
    row?.damageBySlot?.length === run.party?.length && row?.incomingBySlot?.length === run.party?.length &&
    row?.playBySlot?.length === run.party?.length && Array.isArray(row.supportBySlot));
};

function partyDamageSources(runs) {
  return [...new Set(runs)].filter(r => r?.mp).map(run => {
    const samples = new Map();
    const nodes = run.timeline || [];
    const measured = measuredStrengthByNode(run, nodes);
    nodes.forEach((n, i) => {
      const row = measured?.[i];
      if (!row || !keepFight(n)) return;
      const bySlot = Array.isArray(row.damageBySlot) && row.damageBySlot.length === run.party?.length
        ? row.damageBySlot : null;
      const incoming = Array.isArray(row.incomingBySlot) && row.incomingBySlot.length === run.party?.length
        ? row.incomingBySlot : null;
      const play = Array.isArray(row.playBySlot) && row.playBySlot.length === run.party?.length
        ? row.playBySlot : null;
      const resources = Array.isArray(row.resourcesBySlot) && row.resourcesBySlot.length === run.party?.length
        ? row.resourcesBySlot : null;
      const debuffs = Array.isArray(row.debuffsBySlot) && row.debuffsBySlot.length === run.party?.length
        ? row.debuffsBySlot : null;
      samples.set(damageFloorKey(n), { bySlot, incoming, play, resources, debuffs, support: row.supportBySlot, total: row.removed });
    });
    return samples;
  });
}

function partyDamageByFloor(sources, nodes, slot) {
  return nodes.map(n => {
    if (!keepFight(n)) return null;
    for (const source of sources) {
      const value = source.get(damageFloorKey(n))?.bySlot?.[slot];
      if (Number.isFinite(value) && value >= 0) return value;
    }
    return null;
  });
}

function recordedPartyIncoming(run, node, sample, partySources) {
  if (!run.mp) return null;
  const slot = run.coop?.i ?? run.partySlot;
  const own = Array.isArray(sample?.incomingBySlot) && sample.incomingBySlot.length === run.party?.length
    ? sample.incomingBySlot[slot] : null;
  const valid = value => Number.isSafeInteger(value?.taken) && value.taken >= 0 &&
    (node.dmg == null || value.taken === node.dmg) && Number.isSafeInteger(value.blocked) && value.blocked >= 0;
  if (valid(own)) return own;
  for (const source of partySources) {
    const candidate = source.get(damageFloorKey(node))?.incoming?.[slot];
    if (valid(candidate)) return candidate;
  }
  return null;
}

function partyPlayAt(sources, node, slot) {
  for (const source of sources) {
    const play = source.get(damageFloorKey(node))?.play?.[slot];
    if (play) return play;
  }
  return null;
}

function partyResourcesAt(sources, node, slot) {
  for (const source of sources) {
    const resources = source.get(damageFloorKey(node))?.resources?.[slot];
    if (resources) return resources;
  }
  return null;
}

// What one player's deck did per fight turn over the fights an act is rated on.
function actFlow(copy, slot, nodes, idx, sources) {
  const own = copy.timeline || [];
  const byKey = new Map(own.map((n, j) => [damageFloorKey(n), j]));
  const measured = measuredStrengthByNode(copy, own);
  const damage = partyDamageByFloor(sources, own, slot);
  const sum = { damage: [0, 0], blocked: [0, 0], drawn: [0, 0], played: [0, 0], energy: [0, 0], spent: [0, 0], gained: [0, 0] };
  const add = (k, v, turns) => { if (Number.isFinite(v) && v >= 0) { sum[k][0] += v; sum[k][1] += turns; } };
  for (const i of idx) {
    const j = byKey.get(damageFloorKey(nodes[i]));
    if (j === undefined) continue;
    const n = own[j], m = measured?.[j], turns = n.turns;
    const resources = partyResourcesAt(sources, n, slot);
    add("gained", resources?.gained, resources?.resourceTurns);
    add("damage", damage[j], turns);
    add("blocked", recordedPartyIncoming(copy, n, m, sources)?.blocked, turns);
    const play = partyPlayAt(sources, n, slot);
    if (play) {
      add("drawn", play.draw * turns, turns);
      add("played", play.played * turns, turns);
      add("energy", play.listPrice * turns, turns);
      add("spent", play.spent * turns, turns);
    }
  }
  const out = {};
  for (const k in sum) out[k] = sum[k][1] ? sum[k][0] / sum[k][1] : null;
  return Object.values(out).some(v => v !== null) ? out : null;
}

// The act card's per-turn numbers for a multiplayer run: one player, as a solo run shows
// them, or every player side by side.
function partyActFlowHtml(a, nodes, run, owner, row) {
  const sources = partyDamageSources([run, owner, ...(detailParty || []).map(p => p.run), ...detailDamageRuns]);
  const fmt = v => v === null ? "—" : v.toFixed(1);
  const lines = [["damage", "Damage", KEEP_LINES.damage.color], ["blocked", "Block", KEEP_SPLIT.blocked],
    ["energy", "Card cost", KEEP_LINES.energy.color], ["drawn", "Draw", KEEP_LINES.drawn.color], ["played", "Cards played", KEEP_LINES.played.color]];
  const gained = KEEP_RESOURCE_LINES.gained;
  lines.push(["gained", gained.label, gained.color, gained.icon]);
  if (detailParty?.length > 1) {
    const rows = detailParty.map(p => ({ p, f: actFlow(p.run, p.slot, nodes, a.idx, sources) })).filter(r => r.f);
    if (!rows.length) return "";
    if (!rows.some(({ f }) => f.gained !== null)) lines.pop();
    return `<div class="ka-party-scroll"><table class="ka-party"><caption>Per fight turn</caption><thead><tr><th scope="col">Player</th>` +
      lines.map(([, label]) => `<th scope="col">${label}</th>`).join("") + `</tr></thead><tbody>` +
      rows.map(({ p, f }) => `<tr><th scope="row">${partyChartSwatch(p)} ${escapeHtml(p.label)}</th>` +
        lines.map(([key]) => `<td>${fmt(f[key])}</td>`).join("") + `</tr>`).join("") + `</tbody></table></div>`;
  }
  const f = actFlow(run, chartPartySlot(run, owner), nodes, a.idx, sources);
  if (!f) return "";
  return `<div class="ka-half ka-flow">` + lines.filter(([key]) => f[key] !== null).map(([key, label, color, icon = key]) =>
    row(keepIcon(icon, color), label, `${f[key].toFixed(1)}<small>/turn</small>`, { note: key === "energy" && f.spent !== null ? `paid ${f.spent.toFixed(1)}` : "" })).join("") + `</div>`;
}

function showKeepNotice(chart, message, linkMod = false) {
  const note = document.getElementById(`detail-keep-${chart}-note`);
  note.querySelector("span").textContent = message;
  const link = note.querySelector(".keep-mod-link");
  if (link) link.hidden = !linkMod;
  note.hidden = !message;
}

function partyDamageFallback(run, nodes, sources, totals) {
  const lastFight = nodes.findLastIndex(keepFight);
  let missing = false;
  const fights = nodes.map((n, i) => {
    if (!keepFight(n) || !totals.some(row => row[i] == null)) return null;
    missing = true;
    const key = damageFloorKey(n);
    for (const source of sources) {
      const total = source.get(key)?.total;
      if (Number.isFinite(total) && total >= 0) return { total, estimated: false };
    }
    const pool = DATA.fightDemand?.encounters?.[keepFight(n)]?.pool?.[keepTier(run.asc)];
    if (!pool || !run.party?.length || (!run.won && i === lastFight)) return null;
    return { total: pool * keepShare(run, n) * run.party.length, estimated: true };
  });
  const rates = fights.map((fight, i) => fight ? fight.total / nodes[i].turns : null);
  const hasPlayerDamage = totals.some(row => row.some(value => value != null));
  const partySize = hasPlayerDamage ? 1 : run.party?.length || 1;
  const color = "#c8dd8a";
  const lines = [false, true].flatMap(estimated => {
    const data = rates.map((rate, i) => fights[i]?.estimated === estimated ? rate : null);
    return data.some(rate => rate != null) ? [{
      label: estimated ? "Party total (estimated)" : "Party total", data,
      borderColor: color, borderDash: estimated ? [4, 4] : [],
      pointBackgroundColor: estimated ? "transparent" : color,
      order: 2, spanGaps: true,
    }] : [];
  });
  const tip = i => fights[i]
    ? `<div class="ft-cap">${fights[i].estimated ? "Estimated party total" : "Party total"} <b>${Math.round(fights[i].total)} HP · ${rates[i].toFixed(1)}/turn</b></div>
      <div class="ft-cap">This fight has no verified player breakdown.</div>`
    : "";
  const logged = fights.some(fight => fight && !fight.estimated);
  const hasLog = sources.some(source => source.size);
  const hasMod = [run, detailOwnerRun].some(copy => copy?.mods?.some(mod => mod.id === "SlayMyStats"));
  const linkMod = !hasLog && !hasMod;
  const notice = !missing ? "" : logged
    ? hasPlayerDamage ? "Fight tooltips show party totals where a player breakdown is unavailable."
      : "The combat log gives party totals for fights without a player breakdown."
    : !linkMod ? (lines.length ? "Some party totals are estimated from enemy HP." : "Damage data is missing for some fights.")
    : lines.length ? "Some party totals are estimated. To record combat logs, use the"
      : "Damage data is missing for some fights. To record combat logs, use the";
  return { lines, chartLines: hasPlayerDamage ? [] : lines, rates, tip, notice, linkMod, partySize };
}

function partyDamageHistory(history, fallback) {
  if (!fallback || (fallback.partySize === 1 && !fallback.lines.length)) return history;
  const { partySize } = fallback;
  return {
    ...history,
    lines: history.lines.map(line => ({ ...line,
      label: partySize > 1 ? "Average party win" : "Average win / player",
      data: line.data.map(value => value == null ? null : value * partySize),
    })),
    ranges: history.ranges.map(range => range && { good: range.good * partySize, bad: range.bad * partySize }),
  };
}

const partyDamageCaption = ({ partySize }) => partySize > 1
  ? "Enemy HP lost per fight turn. The white line shows the estimated party total in an average win."
  : "Enemy HP lost per fight turn. The white line shows the estimated damage per player in an average win.";

function partyDamageBenchmarkTip(row, partySize) {
  if (!row) return "";
  const average = row.ask === undefined ? "" : `<div class="ft-cap">Average party win <b>${Math.round(row.pool * partySize)} HP · ${(row.ask * partySize).toFixed(1)}/turn</b></div>`;
  return `${average}<div class="ft-cap">Fight turns <b>${row.turns}</b></div>`;
}

// One player's share of a co-op enemy's HP, over its solo HP: fight_demand.py's hp_share.
const keepShare = (run, node) => !run.mp ? 1 : node.act === 1 ? 1.1 : node.act === 3 && node.type === "boss" ? 1.3 : 1.2;

// How an ascension's monsters are tuned: fight_demand.py's tier.
const keepTier = asc => +(asc >= 8);

// A floor's damage taken with what it healed off it, down to 0: fight_demand.py's net_taken.
const keepTaken = n => Math.max(0, (n.dmg || 0) - (n.healed || 0));

function partyFightCosts(players, nodes) {
  const fights = players.map(({ run }) => new Map((run.timeline || []).filter(keepFight).map(n => [damageFloorKey(n), n])));
  return nodes.map(n => {
    if (!keepFight(n)) return null;
    const key = damageFloorKey(n);
    const matched = fights.map(byFloor => byFloor.get(key)).filter(Boolean);
    if (!matched.length) return null;
    const taken = matched.reduce((sum, match) => sum + keepTaken(match), 0);
    const raw = matched.reduce((sum, match) => sum + (match.dmg || 0), 0);
    return { taken: taken / matched.length, healed: (raw - taken) / matched.length };
  });
}

// Which of an encounter's lines this run reads against, or null if too few have won it
// with the monsters tuned the same: fight_demand.py's winners_of.
const keepWinners = (run, d) => {
  const line = d.tiers[keepTier(run.asc)];
  const how = (run.mp && line.coop) || line;
  return how.turns ? how : null;
};

// What was fought on a node, if anything. An event's fight names the fight apart from
// the event, because the map still shows it as the event.
const keepFight = n => n.turns ? n.fight || n.enc : "";

function furCoatPickupFloor(run) {
  const id = "RELIC.FUR_COAT";
  const finalIndex = run.finalRelics?.findIndex(relic => relic.id === id);
  const added = run.relicsAdded?.[finalIndex];
  const lost = run.relicsLost?.find(([relic]) => relic === id)?.[1];
  const picked = run.timeline?.find(n => n.relicPicked === id);
  return added ?? lost ?? (picked && picked.floor + 1) ?? Infinity;
}

// A completed one-turn fight after pickup with no more than 1 HP removed per enemy
// provides evidence that Fur Coat marked the room. Keep the measured numbers visible.
const furCoatFight = (node, measured, count, pickup, completed) =>
  completed && node.floor + 1 > pickup && node.turns === 1 &&
  count > 0 && measured?.removed > 0 && measured.removed <= count;

// The timeline indexes of every Fur Coat-marked fight in a run, from the log's evidence.
function furCoatNodes(run, nodes, measured) {
  const marked = new Set();
  const pickup = furCoatPickupFloor(run);
  if (!Number.isFinite(pickup) || !DATA.fightDemand) return marked;
  const evidence = measured || measuredStrengthByNode(run, nodes);
  const lastFight = nodes.findLastIndex(keepFight);
  nodes.forEach((n, i) => {
    const d = DATA.fightDemand.encounters[keepFight(n)];
    if (d && (run.won || i !== lastFight) && furCoatFight(n, evidence?.[i], d.count, pickup, true)) marked.add(i);
  });
  return marked;
}

// The timeline index of the fight the player died in, or -1: a lost run's fight on its final floor with no HP
// left and no card or relic offer after it. An abandoned run that gained gold there had won it (abandoning sets
// HP to 0), unless the gold is the 12 Maw Bank pays on entering the room. fight_demand.py's run_fights marks the
// same fight.
const keepEndingFight = (run, nodes) => {
  const i = nodes.length - 1, n = nodes[i];
  const won = run.end?.abandoned && n?.goldGained > 0 &&
    !(n.goldGained === 12 && run.finalRelics?.some(r => r.id === "RELIC.MAW_BANK"));
  return !run.won && n && keepFight(n) && !(n.hpAfter > 0) && !won &&
    !["cardsRewarded", "cardsSkipped", "relicsRewarded", "relicsForSale"].some(k => n[k]?.length) ? i : -1;
};

// Whatever the map called the room: a "?" room or an event can hide a fight of either kind.
const keepRank = n => n.type === "boss" ? "Boss" : /_ELITE$/.test(keepFight(n)) ? "Elite" : "";

// A fight's map icon: fight, elite, or the boss's own portrait.
const keepIconKey = n => n.type === "boss" ? nodeIconKey(n) : keepRank(n) ? "elite" : "monster";

function keepDamageMarkers(nodes, values, canvas, getChart) {
  const view = actView(nodes);
  const size = keepIconSize(canvas.parentElement.clientWidth, view ? view.to - view.from + 1 : nodes.length);
  return {
    label: "Fight markers",
    data: nodes.map((n, i) => keepFight(n) ? values[i] ?? 0 : null),
    showLine: false,
    borderColor: "transparent",
    ...nodePoints(nodes, getChart, n => !!keepFight(n), size, keepIconKey),
  };
}

// fight_demand.py's readings, floor by floor: keep the two together. A logged fight's HP
// is what the log saw come off, respawns and all, because an enemy's HP rolls per run and
// the table only has its middle. Co-op player damage comes from attributed hit events.
// A lost fight has no damage figure without a log: the run file doesn't say how much HP
// came off. That floor gets a row even when the
// data has no HP for the fight. Damage taken is the run file's on every run, because
// winners' is: all of it, whatever its source, with what the floor healed off it.
function fightReadings(run, nodes, measured, partyDamage = null, partySources = []) {
  if (!DATA.fightDemand) return null;
  const demand = DATA.fightDemand.encounters;
  const tough = +(run.asc >= 8);
  const lastFight = nodes.findLastIndex(keepFight);
  const furCoat = furCoatPickupFloor(run);
  const rows = nodes.map((n, i) => {
    if (!keepFight(n)) return null;
    const d = demand[keepFight(n)];
    const table = d ? d.pool[tough] * keepShare(run, n) : 0;
    const lost = !run.won && i === lastFight;
    const dealt = partyDamage?.[i];
    const sample = measured?.[i];
    const furCoatAffected = furCoatFight(n, sample, d?.count, furCoat, !lost);
    const how = d && !furCoatAffected && keepWinners(run, d);
    const m = run.mp ? null : sample;
    // A fight whose undone turns can't be settled lacks the figures its versions disagree on.
    const removed = Number.isFinite(m?.removed) ? m.removed : null;
    const pool = removed === null ? table : lost ? Math.max(table, removed) : removed;
    const row = { pool, lost, turns: n.turns, many: d?.many, count: d?.count, furCoatAffected };
    if (how) { row.winTurns = how.turns; row.winN = how.n; if (pool) row.ask = pool / how.turns; }
    // A row without `removed` leaves the damage done unknown: the table's figure is not what was observed.
    if (run.mp ? dealt != null : removed !== null || (!lost && !m)) {
      row.damageDone = run.mp ? dealt : removed ?? pool;
      row.doing = row.damageDone / n.turns;
    }
    const incoming = recordedPartyIncoming(run, n, sample, partySources);
    const recordedDamage = n.dmg ?? incoming?.taken;
    // The log's damage counts enemy hits, while the run file also records
    // self-inflicted HP loss. A smaller log total cannot replace the run
    // file's damage or supply a block breakdown for that same calculation.
    const damageLog = !Number.isFinite(m?.taken) || (lost && m.taken < recordedDamage) ? null : m;
    if (n.turns && (recordedDamage != null || !run.mp)) {
      const taken = recordedDamage ?? 0;
      row.grossTaken = taken;
      row.grossRate = taken / n.turns;
      row.winGross = how?.gross;
      row.winGrossRate = how?.gross?.rate;
      // The fight that killed you: the run file stops at the HP you had left, the log
      // has the whole blow.
      const gross = lost && damageLog ? damageLog.taken : taken;
      row.total = Math.max(0, gross - (n.healed || 0));
      row.healedAll = n.healed || 0;
      if (how) row.winTotal = how.taken;
      // What the log blocked, and what arrived is that and all of what got through, so
      // the hover box adds up.
      if (incoming) {
        row.grossBlocked = incoming.blocked;
        row.grossArrived = row.grossBlocked + row.grossTaken;
      } else if (Number.isFinite(damageLog?.arrived) && Number.isFinite(damageLog.enemyTurns)) {
        const blocked = damageLog.arrived * damageLog.enemyTurns - damageLog.taken;
        row.grossBlocked = Math.max(0, blocked);
        row.grossArrived = row.grossBlocked + row.grossTaken;
      }
    }
    const play = run.mp ? partyPlayAt(partySources, n, run.coop?.i ?? run.partySlot) : m;
    const resources = run.mp ? partyResourcesAt(partySources, n, run.coop?.i ?? run.partySlot) : m;
    if (play || resources) row.play = { drawn: play?.draw, played: play?.played, energy: play?.listPrice, spent: play?.spent,
      junk: play?.junk, gained: resourceRate(resources, "gained"), stars: resourceRate(resources, "stars") };
    return row;
  });
  return rows.some(r => r) ? rows : null;
}

// Damage done uses HP per turn. Damage taken uses the same win average as the player's ratio.
const KEEP_RANGE_MIN = 10;
function keepFightRanges(run, nodes, rows) {
  const demand = DATA.fightDemand.encounters;
  const done = [], taken = [];
  nodes.forEach((n, i) => {
    const r = rows[i], d = demand[keepFight(n)], how = r && d && keepWinners(run, d);
    const ok = how && !r.furCoatAffected && how.n >= KEEP_RANGE_MIN;
    done.push(ok && r.ask !== undefined && how.slow && how.fast ? { bad: r.pool / how.slow, good: r.pool / how.fast } : null);
    const good = ok ? keepWinRatio(how.gross?.light, r.winGrossRate) : undefined;
    const bad = ok ? keepWinRatio(how.gross?.heavy, r.winGrossRate) : undefined;
    taken.push(good !== undefined && bad !== undefined ? { good, bad } : null);
  });
  return { done, taken };
}

// A pace or guard is rounded to 9 decimals before it is compared with a cut: sums of winners' averages
// differ in the last bit between here and the Python copies, which would put a run exactly on a cut on
// both sides of it. at_cut in fight_demand.py and the other copies is the same expression.
const CUT_SCALE = 1e9;
const atCut = value => Math.floor(value * CUT_SCALE + 0.5) / CUT_SCALE;
const keepMark = (value, [low, high]) => atCut(value) < low ? "behind" : atCut(value) > high ? "ahead" : "meeting";

// Where the worst and best quarter of winning acts start, on guard and pace, for an act
// counted from 1, or of winning runs: fight_demand.py's act_cut and cuts_of.
const keepActCut = act => {
  const cuts = DATA.fightDemand.cuts;
  return cuts.acts[act - 1] || cuts.run;
};

// Where damage taken turns an act Hype or Rough among winners: keepMark's edges on
// guard = (winTaken+1)/(taken+1), solved for taken. Damage taken is a whole number, so
// Hype is the most that still reads Hype and Rough the least that reads Rough. hype is -1
// when winners took so little that no amount reads Hype.
const keepCuts = (winTaken, edges) => {
  const guard = taken => (winTaken + 1) / (taken + 1);
  let hype = Math.ceil((winTaken + 1) / edges[1] - 1) - 1, low = Math.floor((winTaken + 1) / edges[0] - 1) + 1;
  // The division can land a hair either side of a whole number, so settle both on
  // keepMark's own comparison.
  while (hype >= 0 && keepMark(guard(hype), edges) !== "ahead") hype--;
  while (keepMark(guard(hype + 1), edges) === "ahead") hype++;
  while (keepMark(guard(low), edges) !== "behind") low++;
  while (low > 0 && keepMark(guard(low - 1), edges) === "behind") low--;
  return { hype, low };
};
// Turns that lift a Mid on damage to Hype: winners' turns over yours past the best quarter.
const keepFastTurns = (winTurns, edges) => {
  let fast = Math.ceil(winTurns / edges[1]) - 1;
  // As in keepCuts: settled on keepMark's own comparison.
  while (fast > 0 && keepMark(winTurns / fast, edges) !== "ahead") fast--;
  while (keepMark(winTurns / (fast + 1), edges) === "ahead") fast++;
  return fast;
};

// fight_demand.py's verdict.
const keepVerdict = (pace, guard, cut) => {
  const held = keepMark(guard, cut.guard);
  return held === "meeting" && atCut(pace) > cut.pace[1] && atCut(guard) >= 1 ? "ahead" : held;
};

// fight_demand.py's act_readings and lacking: keep them together. Turns and damage taken
// are the run file's on every run, logged or not, because winners' averages are built
// from them. A log adds what a run file can't say. The fight the player died in counts its
// damage and no turns (`died` is its icon).
function actReadings(run, nodes, measured, partyCosts = null) {
  // A fight_demand.json from before the quarters has nothing to read an act against.
  if (!DATA.fightDemand?.cuts) return Object.assign([], { unrated: [] });
  const demand = DATA.fightDemand.encounters;
  const ending = keepEndingFight(run, nodes);
  const furCoat = furCoatPickupFloor(run);
  const evidence = measured || (Number.isFinite(furCoat) && measuredStrengthByNode(run, nodes));
  const omitted = new Map();
  const acts = new Map();
  nodes.forEach((n, i) => {
    const d = demand[keepFight(n)];
    const how = d && keepWinners(run, d);
    if (!how) return;
    if (furCoatFight(n, evidence?.[i], d.count, furCoat, i !== ending)) {
      omitted.set(n.act, (omitted.get(n.act) || 0) + 1);
      return;
    }
    if (!acts.has(n.act)) acts.set(n.act, { act: n.act, fights: 0, kinds: {}, turns: 0, winTurns: 0, taken: 0, healed: 0, winTaken: 0, log: null, idx: [] });
    const a = acts.get(n.act);
    a.fights++;
    const cost = partyCosts?.[i];
    const taken = keepTaken(n);
    a.taken += cost?.taken ?? taken;
    a.healed += cost?.healed ?? (n.dmg || 0) - taken;
    a.winTaken += how.taken;
    const key = keepIconKey(n);
    if (i === ending) { a.died = key; return; }
    a.idx.push(i);
    a.kinds[key] = (a.kinds[key] || 0) + 1;
    a.turns += n.turns;
    a.winTurns += how.turns;
    const m = !run.mp && measured && measured[i];
    if (!Number.isFinite(m?.removed)) return;
    a.log = a.log || { turns: 0, removed: 0 };
    a.log.turns += n.turns;
    a.log.removed += m.removed;
    // A fight can lack any of these (undone turns that can't be settled, a build with no card
    // data), so each is averaged over the fights that have it.
    for (const key of ["draw", "played", "listPrice", "spent"]) {
      if (!Number.isFinite(m[key])) continue;
      const total = a.log[key] ||= { value: 0, turns: 0, removed: 0 };
      total.value += m[key] * n.turns;
      total.turns += n.turns;
      total.removed += m.removed;
    }
    for (const key of Object.keys(KEEP_RESOURCE_LINES)) {
      if (resourceRate(m, key) === null) continue;
      const total = a.log[key] ||= { value: 0, turns: 0 };
      total.value += m[key];
      total.turns += m.resourceTurns;
    }
  });
  const short = (pace, each) => pace < each ? "damage" : "block";
  const rated = [...acts.values()].filter(a => a.fights >= KEEP_ACT_MIN);
  // An act whose marked fights leave too few to rate still says what was left out.
  const unrated = [...omitted].filter(([act]) => !rated.some(a => a.act === act)).map(([act, n]) => ({ act, n }));
  // A party's average damage is read in whole points, so the act cards, their verdicts and the
  // run total are the same integers and the total is the sum of the acts shown.
  if (partyCosts) rated.forEach(a => { a.taken = Math.round(a.taken); a.healed = Math.round(a.healed); });
  const readings = rated.map(a => {
    const pace = a.winTurns / a.turns, guard = (a.winTaken + 1) / (a.taken + 1), each = guard / pace;
    const cut = keepActCut(a.act);
    const speed = keepMark(pace, cut.pace), held = keepMark(guard, cut.guard);
    const verdict = keepVerdict(pace, guard, cut);
    return { ...a, cut, pace, guard, each, speed, held, verdict, furCoatOmitted: omitted.get(a.act) || 0,
      lacking: verdict === "behind" ? short(pace, each) : null };
  });
  readings.unrated = unrated;
  return readings;
}

// fight_demand.py's run_reading: keep them together. A run as a whole, its acts' totals
// through the same verdict against winning runs' quarters, so it follows from the act
// cards. OP is both of the late acts reading ahead, and takes no win.
function runReading(acts) {
  if (!acts.length) return null;
  const sum = key => acts.reduce((total, a) => total + a[key], 0);
  const turns = sum("turns"), winTurns = sum("winTurns"), taken = sum("taken"), winTaken = sum("winTaken");
  const pace = winTurns / turns, guard = (winTaken + 1) / (taken + 1);
  const op = KEEP_OP_ACTS.every(act => acts.some(a => a.act === act && a.verdict === "ahead"));
  const cut = DATA.fightDemand.cuts.run;
  return { turns, winTurns, taken, winTaken, pace, guard, cut, verdict: keepVerdict(pace, guard, cut), op };
}

// The run list reads every run to fill a column and sort by it, so each is read once.
// Only what a run file says: the log's figures make no difference to a verdict.
const keepRunReadings = new WeakMap();
function runReadingOf(run) {
  if (!keepRunReadings.has(run)) keepRunReadings.set(run, runReading(actReadings(run, run.timeline || [], null)));
  return keepRunReadings.get(run);
}

// OP, then ahead down to behind, then runs with no reading.
function runReadingRank(run) {
  const r = runReadingOf(run);
  return !r ? 0 : r.op ? 4 : ["behind", "meeting", "ahead"].indexOf(r.verdict) + 1;
}

// How the rating works, with this reading's two cut points, for a mark's hover.
function keepRule(winTaken, cut) {
  const { hype, low } = keepCuts(winTaken, cut.guard);
  return `The average win took ${+winTaken.toFixed(1)} damage on these fights. ${hype >= 0 ? `Hype: you took ${hype} or less. ` : ""}Mid: ${hype + 1} to ${low - 1}. Rough: ${low} or more. ` +
    `A Mid counts as Hype if you took no more than they did and finished faster than 3 in 4 wins.`;
}

// One measure on a tooltip's meter: Hype, Mid and Rough zones side by side, the figure on a
// pointer, and the two cut points under the zone edges. aheadEnd is where the Hype zone stops
// (0 for none) and behindAt where Rough starts, in the measure's own units.
function keepTipMeter(name, value, vs, aheadEnd, behindAt, cuts) {
  const top = Math.max(behindAt * 1.3, value * 1.1, 1);
  const pct = v => Math.min(100, Math.max(0, v / top * 100));
  const aheadW = aheadEnd > 0 ? pct(aheadEnd) : 0, lowAt = pct(behindAt), at = pct(value);
  const zone = (tone, w) => `<span class='kt-zone ${tone}' style='flex:${w} 1 0'>${keepBarsHtml(tone, 3, KEEP_WORDS[tone], ` aria-hidden="true"`)}</span>`;
  const cut = (w, text, cls = "") => `<span class='kt-cut ${cls}' style='flex:${w} 1 0'>${text}</span>`;
  return `<div class='kt-row'><div class='kt-head'><span>${name}</span><b>${value}</b><span class='kt-vs'>avg win ${vs}</span></div>` +
    `<div class='kt-bar'>${aheadW ? zone("ahead", aheadW) : ""}${zone("meeting", lowAt - aheadW)}${zone("behind", 100 - lowAt)}` +
    `<i class='kt-mark${at > 88 ? " last" : ""}' style='left:${at}%'></i></div>` +
    `<div class='kt-cuts'>${aheadW ? cut(aheadW, cuts[0]) : ""}${cut(lowAt - aheadW, "")}${cut(100 - lowAt, cuts[1], "low")}</div></div>`;
}

// Turns where winners' pace tips into fast or slow, settled on keepMark's own comparison.
function keepTurnCuts(x) {
  const fast = keepFastTurns(x.winTurns, x.cut.pace);
  let slow = Math.floor(x.winTurns / x.cut.pace[0]) + 1;
  while (slow > 1 && keepMark(x.winTurns / (slow - 1), x.cut.pace) === "behind") slow--;
  while (keepMark(x.winTurns / slow, x.cut.pace) !== "behind") slow++;
  return { fast, slow };
}

// The hover for a run's or an act's reading, built to read at a glance: the verdict, then
// damage taken and fight turns each on a Hype/Mid/Rough meter against the average win, then
// the one line that says why. x is a run's or act's totals (turns, winTurns, taken, winTaken,
// cut, verdict); extra are plain lines after it. Lines are joined by a newline for data-tip,
// so the markup has no newlines and quotes are escaped for the attribute.
function keepReadingTip(x, head, why, extra = []) {
  const { damage, turns, held, speed } = keepReadingMeters(x);
  const html = [head, damage, turns, why(held, speed), ...extra].join("\n");
  return html.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

// A run's or act's damage taken and fight turns as two Hype/Mid/Rough meters, and how each
// holds against the average win.
function keepReadingMeters(x) {
  const { hype, low } = keepCuts(x.winTaken, x.cut.guard);
  const held = keepMark((x.winTaken + 1) / (x.taken + 1), x.cut.guard), speed = keepMark(x.winTurns / x.turns, x.cut.pace);
  const { fast, slow } = keepTurnCuts(x);
  return {
    held, speed,
    damage: keepTipMeter("Damage taken", Math.round(x.taken), Math.round(x.winTaken), hype + 1, low, [`≤ ${hype}`, `≥ ${low}`]),
    turns: keepTipMeter("Fight turns", x.turns, +x.winTurns.toFixed(1), fast + 1, slow, [`≤ ${fast}`, `≥ ${slow}`]),
  };
}

// What a reading comes to, in a line: damage taken, and whether the turns back it up.
const keepWhy = x => (held, speed) => {
  const fast = speed === "ahead", slow = speed === "behind";
  if (x.verdict === "ahead") return held === "ahead" ? "Less damage taken than 3 in 4 wins." : "Damage in the middle, but fast with it.";
  if (x.verdict === "behind") return held === "behind" ? `More damage taken than 3 in 4 wins${fast ? ", though fast." : slow ? ", and slower." : ", and no faster."}` : "";
  return "Damage in the middle of wins.";
};

const keepOpLine = () => `${keepBarsHtml("op", 4, "OP", ` aria-hidden="true"`)} OP: Acts ${KEEP_OP_ACTS.join(" and ")} each rated Hype on their own`;

// The header's Run badge hover: the verdict, then this reading's damage beside the average win's.
// `who` is whose damage it is, already HTML-escaped; the whole is escaped again for the data-tip attribute.
function keepBadgeTip(x, who) {
  const damage = `${who} took ${Math.round(x.taken)} after healing on those floors. The average win took ${Math.round(x.winTaken)}.`;
  const tip = x.op
    ? `${keepOpLine()}\nCompared with the average win on the same fights: ${damage}`
    : `${KEEP_WORDS[x.verdict]} compares damage with the average win on the same fights. ${damage}`;
  return tip.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

// A run's reading in the header or rating card, or just its mark in the run list. `reading`
// is another reading of the same run to show instead of the run's own: the party's.
function runReadingHtml(run, { short = false, reading = runReadingOf(run) } = {}) {
  const r = reading;
  if (!r) return "";
  const word = KEEP_WORDS[r.verdict];
  // keepReadingTip and the note below escape their text, so the bars go in unescaped here.
  const opLine = keepOpLine();
  if (short) {
    const tip = keepReadingTip(r, r.op ? opLine : `${keepBarsHtml(r.verdict, 4, word, ` aria-hidden="true"`)} ${word} against the average win on this run's fights`,
      keepWhy(r));
    return keepBarsHtml(r.op ? "op" : r.verdict, 4, r.op ? "OP" : word, ` data-tip="${tip}"`);
  }
  // The rating card already has meters, so its pill only adds context about the run.
  const note = r.op ? opLine : "";
  const attrs = note ? ` data-tip="${note.replace(/&/g, "&amp;").replace(/"/g, "&quot;")}" tabindex="0"` : "";
  if (r.op) return `<span class="run-reading op"${attrs}>${keepBarsHtml("op", 4, "OP", ` aria-hidden="true"`)}OP</span>`;
  return `<span class="run-reading ${r.verdict}"${attrs}>${keepBarsHtml(r.verdict, 4, word, ` aria-hidden="true"`)}${word}</span>`;
}

// A rating as signal bars, after the Overview's ascension staircase: an act has 3 (Rough,
// Mid, Hype) and a run 4, OP the fourth. Lit rungs take the rating's colour; no tone is
// an act with too few fights to rate.
const KEEP_BAR_LEVEL = { behind: 1, meeting: 2, ahead: 3, op: 4 };
// `litOverride` lights that many rungs instead of the tone's own count (the suggestion's confidence).
function keepBarsHtml(tone, rungs, label, attrs = ` title="${label}"`, litOverride) {
  const lit = litOverride ?? (KEEP_BAR_LEVEL[tone] || 0);
  const bars = Array.from({ length: rungs }, (_, i) =>
    `<i style="--rung:${(i + 1) / rungs}"${i < lit ? ` class="lit"` : ""}></i>`).join("");
  return `<span class="keep-bars ${tone || "unrated"}" role="img" aria-label="${label}"${attrs}>${bars}</span>`;
}

// Bars for a rating word inside a data-tip (which renders HTML): the same markup, quotes escaped
// for the attribute. A run has 4 rungs, an act 3.
function keepTipBars(tone, rungs, label) {
  return keepBarsHtml(tone, rungs, label, ` aria-hidden="true"`).replace(/"/g, "&quot;");
}

// The party's reading of a co-op run, or null unless every player with an uploaded copy is
// here: a reading missing someone's damage isn't the party's. The header and the rating
// grid both read it, so they can't disagree. It follows from the profile's own timeline and
// the copies, whichever tab is showing: { acts, reading, roster }.
function partyRunReading(owner, players) {
  if (!owner?.mp || !players?.length) return null;
  const roster = partyRoster(owner);
  const covered = roster.filter(p => p.self || p.slug).every(p => players.some(q => q.slot === p.slot && (q.self || q.run?.ts)));
  if (!covered) return null;
  const nodes = owner.timeline || [];
  const acts = actReadings(owner, nodes, measuredStrengthByNode(owner, nodes), partyFightCosts(players, nodes));
  const reading = runReading(acts);
  return reading ? { acts, reading, roster } : null;
}

// Each act's bars, then the run's, in the header bar, so where the rating comes from shows
// (OP is Acts 2 and 3 both Hype). Every act the run fought in gets bars, rated or not. On the
// Everyone view `party` (partyRunReading) adds the party's pill first, and the profile's own
// are named for their player. A badge whose rating card the page draws (renderKeepActs) is a button that
// scrolls to it (data-keep-jump names the card).
function runActMarksHtml(run, party = null, owner = run) {
  const tl = run.timeline || [];
  const acts = actReadings(run, tl, null);
  const r = runReading(acts);
  if (!r) return "";
  const reached = [...new Set(tl.filter(keepFight).map(n => n.act))].sort((a, b) => a - b);
  const you = party && escapeHtml(party.roster.find(p => p.self)?.label || "You");
  // A partner's copy is theirs, not the reader's: their name as the Party line has it.
  const who = you || (run === owner ? "You" : escapeHtml(partyRoster(owner).find(p => p.slug === partyViewOf(owner.ts))?.label || fmtCharName(run.char)));
  const cards = !noMapsOrCharts();
  const badge = (cls, jump, inner, attrs = "") => jump && cards
    ? `<button type="button" class="${cls}" data-keep-jump="${jump}"${attrs}>${inner}</button>`
    : `<span class="${cls}">${inner}</span>`;
  const actHtml = reached.map(act => {
    const a = acts.find(x => x.act === act);
    const label = `${you ? `${you}, ` : ""}Act ${act}: ${a ? KEEP_WORDS[a.verdict] : "too few fights to rate"}`;
    const card = a || acts.unrated.some(u => u.act === act);
    return badge("ram-act", card && act, `Act ${act}${keepBarsHtml(a?.verdict, 3, label)}`);
  }).join("");
  const mark = (name, x, subject) => {
    const tone = x.op ? "op" : x.verdict, word = x.op ? "OP" : KEEP_WORDS[x.verdict];
    return badge("ram-run", "run", `${name}${keepBarsHtml(tone, 4, `${name}: ${word}`, "")}<b class="ram-word ${tone}">${word}</b>`,
      ` data-tip="${keepBadgeTip(x, subject)}"`);
  };
  if (!party) return `<span class="run-act-marks"><span class="ram-acts">${actHtml}</span>${mark("Run", r, who)}</span>`;
  return `<span class="run-act-marks ram-multi"><span class="ram-acts">${actHtml}</span>${mark("Party", party.reading, "Party average")}${mark(you, r, who)}</span>`;
}

// The Everyone view's grid at the top of the run card: the party's average, then each player,
// by run and act, with the damage taken each had. An act a row has no reading for (not reached,
// too few fights) is a dash, never a default verdict.
function partyRatingGridHtml(full, players) {
  const cell = x => {
    if (!x) return `<td class="pr-none">—</td>`;
    const tone = x.op ? "op" : x.verdict, word = x.op ? "OP" : KEEP_WORDS[x.verdict];
    return `<td><span class="pr-v ${tone}">${keepBarsHtml(tone, x.op || x.act === undefined ? 4 : 3, word, ` aria-hidden="true"`)}<b>${word}</b></span></td>`;
  };
  const row = (name, acts, reading) => `<tr><th scope="row">${name}</th>${cell(reading)}` +
    [1, 2, 3].map(n => cell(acts.find(a => a.act === n))).join("") +
    `<td class="pr-net">${reading ? Math.round(reading.taken) : "—"}</td></tr>`;
  const rows = players.map(p => {
    const acts = actReadings(p.run, p.run.timeline || [], null);
    return row(`${partyChartSwatch(p)}<span class="party-name">${escapeHtml(p.label)}</span>`, acts, runReading(acts));
  });
  return `<table class="party-rating"><thead><tr><th scope="col">Player</th><th scope="col">Run</th><th scope="col">Act 1</th><th scope="col">Act 2</th><th scope="col">Act 3</th><th scope="col">Damage taken</th></tr></thead>` +
    `<tbody>${row("Party average", full.acts, full.reading)}${rows.join("")}</tbody></table>`;
}

// The lines a solo run whose log misses fights gets, each under the first act it applies to.
const logCutNote = floor => `Mod issue encountered: turn stats stop at floor ${floor}.`;
const logLateNote = floor => `Mod issue encountered: turn stats start at floor ${floor}.`;
const LOG_GAP_NOTE = "Mod issue encountered: some floors have no turn stats.";
// A run the mod never reported on (played before it was installed, or uploaded from the game's history) has
// neither mods nor a turn log: its first act says so, in the same caption.
const NO_MOD_DATA_NOTE = "No mod data for this run.";

// The notes about combat floors with no per-turn stats, as { floor, text }; `floor` places the note. A floor has
// none when it has no row or the site withheld it (logCut), but one left out because its figures can't be proven
// (logUnsettled) is not missing. A log that starts late says where it starts; one with a gap before stats resume
// says so; else one that ends early says where it stops.
function logNotes(run) {
  if (run.mp) return [];
  const cut = Number.isInteger(run.logCut?.floor) ? run.logCut.floor : null;
  const stats = new Set((run.measured || []).map(row => row.floor));
  if (!stats.size) return cut === null ? [] : [{ floor: cut, text: logCutNote(cut) }];
  const known = new Set([...stats, ...(run.logUnsettled || [])]);
  const missing = (run.timeline || []).filter(n => keepFight(n) && n.turns && !known.has(n.floor + 1)).map(n => n.floor + 1);
  if (cut !== null && !known.has(cut)) missing.push(cut);
  const first = Math.min(...stats), last = Math.max(...stats);
  const gaps = missing.filter(f => f > first && f < last), after = missing.filter(f => f > last);
  const notes = missing.some(f => f < first) ? [{ floor: first, text: logLateNote(first) }] : [];
  if (gaps.length) notes.push({ floor: Math.min(...gaps), text: LOG_GAP_NOTE });
  else if (after.length) notes.push({ floor: Math.min(...after), text: logCutNote(Math.min(...after)) });
  return notes;
}

function renderKeepActs(run, nodes, measured) {
  const box = document.getElementById("detail-keep-acts");
  const party = detailParty?.length ? detailParty : null;
  // The party's acts and the run card's reading come from the same call as the header's pill.
  const full = party && partyRunReading(detailOwnerRun || run, party);
  const acts = full ? full.acts : actReadings(run, nodes, measured, party && partyFightCosts(party, nodes));
  const coverage = document.getElementById("detail-keep-party-coverage");
  coverage.hidden = !party || !acts.length;
  coverage.textContent = party ? "Party average" : "";
  box.style.display = acts.length || acts.unrated.length ? "" : "none";
  // One metric on one line, as cells of the half-card's grid: icon and label, the figure, then
  // the average win's beside it or (a per-turn figure) its note. A sub line, when there is one,
  // runs the half's width under it.
  const row = (icon, label, figure, { vs, note, sub } = {}) =>
    `<span class="ka-label">${icon}${label}</span><b class="ka-fig">${figure}</b>` +
    (vs || `<span class="ka-note">${note || ""}</span>`) +
    (sub ? `<span class="ka-sub">${sub}</span>` : "");
  // The average win's figure, whole, with the exact average on hover.
  const vs = (v, unit) => `<span class="ka-vs" title="Average win ${+v.toFixed(1)} ${unit}">avg win ${v.toFixed(0)}</span>`;
  // Damage taken on a three-zone meter the card's width: Hype, Mid, Rough, each with its mark
  // and (when it has room) its word, the act's own figure on a pointer, and the two cut points under the zone edges they belong to. The meter runs a
  // little past Rough.
  // aheadEnd is where the Hype zone stops (0 for none), low where Rough starts.
  const meter = (taken, aheadEnd, low, label, hover = true) => {
    const top = Math.max(low * 1.3, taken * 1.1, 1);
    const pct = v => Math.min(100, Math.max(0, v / top * 100));
    const hype = aheadEnd - 1;
    const hypeW = aheadEnd > 0 ? pct(aheadEnd) : 0, lowAt = pct(low);
    const zone = (tone, w, text) => `<span class="ks-zone ${tone}" style="flex:${w} 1 0"><b aria-hidden="true">${keepBarsHtml(tone, 3, KEEP_WORDS[tone], ` aria-hidden="true"`)}</b><span class="ks-word">${text}</span></span>`;
    const cut = (cls, w, text) => `<span class="ks-cut ${cls}" style="flex:${w} 1 0">${text}</span>`;
    const at = pct(taken);
    return `<div class="keep-meter" role="img" aria-label="${label}"${hover ? ` title="${label}"` : ""}>` +
      `<div class="ks-bar">` +
      (hypeW ? zone("ahead", hypeW, KEEP_WORDS.ahead) : "") + zone("meeting", lowAt - hypeW, KEEP_WORDS.meeting) + zone("behind", 100 - lowAt, KEEP_WORDS.behind) +
      `<i class="ks-mark${at < 12 ? " first" : at > 88 ? " last" : ""}" style="left:${at}%"><b>${taken}</b></i></div>` +
      `<div class="ks-cuts">` +
      (hypeW ? cut(hypeW < 16 ? "hype start" : "hype", hypeW, `≤ ${hype}`) : "") + cut("mid", lowAt - hypeW, "") + cut("low", 100 - lowAt, `≥ ${low}`) + `</div></div>`;
  };
  // How near a Mid is to either edge, said only when it is within a fifth of the meter. Hover only.
  const nearNote = a => {
    if (a.held !== "meeting") return "";
    const { hype, low } = keepCuts(a.winTaken, a.cut.guard);
    const taken = Math.round(a.taken);
    const top = Math.max(low * 1.3, taken * 1.1, 1);
    const [gap, edge] = [[low - taken, "Rough"], [hype >= 0 ? taken - hype : Infinity, "Hype"]].sort((x, y) => x[0] - y[0])[0];
    return gap <= top * 0.2 ? `${gap} HP from ${edge}` : "";
  };
  // What would lift a Mid to Hype on speed: finishing in few enough turns while taking no
  // more than the average win did. Said only while it can still matter, and ticked off once
  // it has. Hover only.
  const speedNote = a => {
    const fast = keepFastTurns(a.winTurns, a.cut.pace), cap = Math.floor(a.winTaken);
    if (a.verdict === "ahead" && a.held === "meeting") return `Hype on speed (damage ≤ ${cap})`;
    if (a.verdict !== "meeting" || fast < 1) return "";
    return a.turns <= fast ? `Fast enough; Hype if damage ≤ ${cap}` : `Hype at ${fast} or fewer, with damage ≤ ${cap}`;
  };
  // The fights an act's numbers cover, by kind: normal, elites, boss.
  const kindOf = key => key in KEEP_KINDS ? key : "boss";
  const order = Object.keys(KEEP_KINDS);
  const kinds = a => Object.entries(a.kinds).sort(([x], [y]) => order.indexOf(kindOf(x)) - order.indexOf(kindOf(y))).map(([key, n]) => {
    const label = `${KEEP_KINDS[kindOf(key)]}: ${n}`;
    const attrs = encounterTipAttrs(key, fmtNodeLabel(key)) || `title="${label}"`;
    return `<span class="keep-kind" ${attrs}>${nodeIconHtml(key, 27, kindOf(key))}${n}</span>`;
  }).join("") + diedMark(a.died);
  // The icon of the fight the player died in, marked with a cross.
  const diedMark = key => !key ? "" :
    `<span class="keep-kind keep-lost" tabindex="0" role="img" aria-label="Lost here." data-tip="Lost here.">${nodeIconHtml(key, 27, kindOf(key))}<i aria-hidden="true">×</i></span>`;
  // A total's fight turns and damage taken (two strings), each a line with its meter under it. The run's
  // rating and every act card draw them with this, so their bars match.
  const totals = x => {
    const cuts = keepCuts(x.winTaken, x.cut.guard), { fast, slow } = keepTurnCuts(x);
    const held = keepMark((x.winTaken + 1) / (x.taken + 1), x.cut.guard), speed = keepMark(x.winTurns / x.turns, x.cut.pace);
    const taken = Math.round(x.taken);
    return [row(keepIcon("turns", KEEP_DEMAND_COLOR), "Fight turns", x.turns, { vs: vs(x.winTurns, "turns") }) +
      meter(x.turns, fast >= 1 ? fast + 1 : 0, slow, `Fight turns ${x.turns}: ${KEEP_WORDS[speed]}. Hype at ${fast} or fewer, Rough at ${slow} or more.`, false),
      row(keepIcon("taken", KEEP_LINES.taken.color), "Damage taken", taken, { vs: vs(x.winTaken, "damage") }) +
      meter(taken, cuts.hype >= 0 ? cuts.hype + 1 : 0, cuts.low, `Damage taken ${taken}: ${KEEP_WORDS[held]}. ${keepRule(x.winTaken, x.cut)}`)];
  };
  // The run's rating first, across the grid: its totals on the act cards' meters, and how it is read.
  const whole = runReading(acts);
  const wholeCard = whole ? `<div class="keep-run keep-act" data-keep-card="run" tabindex="-1"><h3><span class="ka-title">Run rating</span>${runReadingHtml(run, { reading: whole })}</h3>` +
    (full ? partyRatingGridHtml(full, party) : "") +
    `<p class="kr-desc">Damage taken and fight turns from every act added up, against the average win on the same fights. OP means Acts ${KEEP_OP_ACTS.join(" and ")} each rated Hype on their own, which signals a consistently strong deck through mid and late game. Damage taken here leaves out damage healed on the same floor.</p>` +
    `<div class="kr-meters">${totals(whole).map(m => `<div class="ka-half ka-main">${m}</div>`).join("")}</div></div>` : "";
  const unratedCards = acts.unrated.map(u => `<div class="keep-act" data-keep-card="${u.act}" tabindex="-1"><h3><span class="ka-title">Act ${u.act}</span></h3>` +
    `<p class="keep-note">Fur Coat: ${u.n} marked ${u.n === 1 ? "fight" : "fights"} left out (enemies started at 1 HP each), too few other fights to rate this act.</p></div>`).join("");
  // A run whose log misses fights (logNotes): its acts without readings show a dash, and each note sits under the
  // first rated act from its floor on. A multiplayer run draws its own halves.
  const notes = logNotes(run).map(note => {
    const act = nodes.find(n => n.floor + 1 === note.floor)?.act ?? acts.find(a => !a.log)?.act ?? null;
    return { text: note.text, act: act === null ? null : acts.find(a => a.act >= act)?.act };
  });
  const noModAct = !notes.length && !(run.mods || []).length && !acts.some(a => a.log) ? acts[0]?.act : null;
  box.innerHTML = wholeCard + acts.map(a => {
    const log = a.log;
    const perTurn = total => (total.value / total.turns).toFixed(1);
    const pill = `<span class="run-reading ${a.verdict}">${keepBarsHtml(a.verdict, 3, KEEP_WORDS[a.verdict], ` aria-hidden="true"`)}${KEEP_WORDS[a.verdict]}</span>`;
    const perTurnRow = (icon, label, total, note) => total ? row(icon, label, `${perTurn(total)}<small>/turn</small>`, { note }) : "";
    // Against the average win on the left, what the deck did per turn on the right; a card
    // too narrow for two columns stacks them.
    return `<div class="keep-act" data-keep-card="${a.act}" tabindex="-1"><h3><span class="ka-title">Act ${a.act}<span class="keep-kinds">${kinds(a)}</span></span>${pill}</h3>` +
      `<div class="ka-body"><div class="ka-half ka-main">${totals(a).join("")}</div>` +
      (run.mp ? partyActFlowHtml(a, nodes, run, detailOwnerRun || run, row) : log ? `<div class="ka-half ka-flow">` + perTurnRow(keepIcon("damage", KEEP_LINES.damage.color), "Damage", { value: log.removed, turns: log.turns }, log.played?.value ? `${(log.played.removed / log.played.value).toFixed(1)}/card` : "") +
        perTurnRow(keepIcon("energy", KEEP_LINES.energy.color), "Card cost", log.listPrice, log.spent ? `paid ${perTurn(log.spent)}` : "") +
        perTurnRow(keepIcon("draw", KEEP_LINES.drawn.color), "Draw", log.draw, "") +
        perTurnRow(keepIcon("played", KEEP_LINES.played.color), "Cards played", log.played, "") +
        Object.entries(KEEP_RESOURCE_LINES).filter(([key]) => log[key]).map(([key, metric]) =>
          row(keepIcon(metric.icon, metric.color), metric.label, `${(log[key].value / log[key].turns).toFixed(1)}<small>/turn</small>`, {})).join("") + `</div>`
        : notes.length ? `<div class="ka-half ka-flow ka-none"><span aria-label="Unavailable" role="img">—</span></div>` : "") +
      `</div>` +
      notes.filter(note => note.act === a.act).map(note => `<p class="ka-sub ka-cut">${note.text}</p>`).join("") +
      (a.act === noModAct ? `<p class="ka-sub ka-cut">${NO_MOD_DATA_NOTE}</p>` : "") +
      (a.furCoatOmitted ? `<p class="keep-note">Fur Coat: ${a.furCoatOmitted} marked ${a.furCoatOmitted === 1 ? "fight" : "fights"} (enemies started at 1 HP each) left out of this act's averages and rating; the other ${a.fights} still count.</p>` : "") +
      `</div>`;
  }).join("") + unratedCards;
}

// What each floor added and removed, per timeline node, as { cards, relics } lists of
// [id, upgraded, +1/-1]. cards and relics are heldItems() lists; a card counts as upgraded
// once a Smith or event has upgraded that many copies of it, as approaches.states does.
function floorChanges(nodes, cards, relics) {
  const order = [...cards].sort((a, b) => a.added - b.added);
  const ups = {};
  let prevCards = {}, prevRelics = new Set();
  return nodes.map(node => {
    const f = node.floor + 1;
    (node.upgradedCards || []).forEach(id => { ups[id] = (ups[id] || 0) + 1; });
    const left = { ...ups }, deck = {};
    order.forEach(c => {
      if (c.added > f || c.removed <= f) return;
      const up = (left[c.id] || 0) > 0;
      left[c.id] = (left[c.id] || 0) - 1;
      const key = c.id + (up ? "+" : "");
      deck[key] = (deck[key] || 0) + 1;
    });
    const held = new Set(relics.filter(r => r.added <= f && r.removed > f).map(r => r.id));
    const change = [];
    new Set([...Object.keys(deck), ...Object.keys(prevCards)]).forEach(key => {
      const d = (deck[key] || 0) - (prevCards[key] || 0);
      for (let i = 0; i < Math.abs(d); i++) change.push([key.replace(/\+$/, ""), key.endsWith("+"), Math.sign(d)]);
    });
    // An upgrade swaps a plain copy for an upgraded one, which reads as one card out and one in.
    // Fold each such pair into a single [id, true, 0] so the floor shows the upgrade, not a removal.
    for (let i = change.length - 1; i >= 0; i--) {
      const up = change[i];
      if (!up[1] || up[2] <= 0) continue;
      const out = change.findIndex(c => c[0] === up[0] && !c[1] && c[2] < 0);
      if (out < 0) continue;
      change[i] = [up[0], true, 0];
      change.splice(out, 1);
      if (out < i) i--;
    }
    const relicChange = [...held].filter(id => !prevRelics.has(id)).map(id => [id, false, 1])
      .concat([...prevRelics].filter(id => !held.has(id)).map(id => [id, false, -1]));
    prevCards = deck; prevRelics = held;
    return { cards: change, relics: relicChange };
  });
}

// The act picker above the Keeping Up charts, for a phone: one button per act the run reached.
// Choosing one moves every chart's window; the charts themselves aren't rebuilt.
function renderKeepActPicker() {
  const box = document.getElementById("detail-keep-actpick");
  const spans = actSpans(keepActNodes);
  const on = (keepActSpan(keepActNodes) || spans[0] || {}).act;
  box.innerHTML = spans.map(s => `<button type="button" data-act="${s.act}" aria-pressed="${s.act === on}"${s.act === on ? ` class="on"` : ""}>Act ${s.act}${s.name ? `<small>${s.name}</small>` : ""}</button>`).join("");
}
function applyKeepAct() {
  [detailHpChart, detailGoldChart, detailDeckChart, detailRelicChart, ...detailKeepCharts].filter(Boolean).forEach(c => {
    const w = actWindow(keepActNodes), x = c.options.scales.x;
    x.min = w.min; x.max = w.max; x.offset = !!w.offset;
    c.data.datasets.forEach(d => { if (d.clip !== undefined) d.clip = iconClip(); });
    c.update("none");
  });
  applyPartyPanelAct();
  renderKeepActPicker();
  closeFloorTip();
}
document.addEventListener("click", e => {
  const b = e.target.closest("#detail-keep-actpick button[data-act]");
  if (b) { keepAct = Number(b.dataset.act); applyKeepAct(); }
});
PHONE_MQ.addEventListener("change", () => {
  // The floor charts size their icons to the screen, so crossing the breakpoint redraws them:
  // full-size faces on a desktop, small ones that fit the floors on a phone.
  const run = detailShownRun;
  const content = document.getElementById("detail-content");
  // Still to be drawn (the last step, which draws at the new size), or not drawn because a step threw.
  if (runQueue || document.getElementById("detail-floor-charts").hidden) return;
  if (run && content.style.display !== "none") {
    clearPartyFloorPanels();
    renderDetailHpChart(run);
    renderDetailGoldChart(run);
    renderDetailDeckChart(run);
    renderDetailRelicChart(run);
    renderDetailKeepCharts(run, Boolean(detailParty));
    if (detailParty) renderPartyCharts(detailParty);
  } else if (keepActNodes.length) applyKeepAct();
});

// The fight table: label | this run: fight, a turn | average win: fight, a turn. A cell with no
// figure is left empty so the columns stay put. `key` is the swatch or icon before the label.
const fightHead = `<thead><tr><th></th><th colspan="2">This run</th><th colspan="2" class="ft-win">Avg win</th></tr>` +
  `<tr class="ft-sub"><th></th><th>Fight</th><th>A turn</th><th class="ft-win">Fight</th><th class="ft-win">A turn</th></tr></thead>`;
const frow = (key, label, you, perTurn, win, winPerTurn, cls = "") =>
  `<tr class="${cls}"><td>${key}${label}</td><td><b>${you ?? ""}</b></td><td>${perTurn ?? ""}</td>` +
  `<td class="ft-win">${win ?? ""}</td><td class="ft-win">${winPerTurn ?? ""}</td></tr>`;
const swatch = color => `<span class="strength-key" style="background:${color}"></span>`;
const one = v => v === undefined ? undefined : v.toFixed(1);
// What sort of fight it was, so a bad one can be read as a lack of damage to many targets.
// The icons already show the group on the chart, so only a fight with more than one enemy is
// named, and with the number the encounter really fields: "Single enemy" was noise.
const fightKind = (n, r) => {
  const count = r?.count;
  const ofMany = count > 1 ? `${count} enemies` : r?.many ? "Multi-enemy" : "";
  const text = r && r.many !== undefined
    ? [keepRank(n), ofMany, r.furCoatAffected ? "Fur Coat fight excluded from win comparison" : ""].filter(Boolean).join(" · ") : "";
  return text ? `<div class="ft-cap">${text}</div>` : "";
};

function keepDamageTip(r, mp, color = KEEP_LINES.damage.color) {
  const missing = r.doing === undefined;
  const hp = r.pool ? `${Math.round(r.pool)}${mp ? "/player" : ""}` : "";
  const wins = r.ask === undefined ? "" : `<div class="ft-cap">Average of ${r.winN} win${r.winN === 1 ? "" : "s"}</div>`;
  const done = missing
    ? frow(swatch(color), "Damage done", "—", "—", hp, one(r.ask))
    : frow(swatch(color), "Damage done", r.damageDone, one(r.doing), r.ask === undefined ? "" : hp, one(r.ask));
  return `<table>${fightHead}${done}` +
    frow(swatch(KEEP_DEMAND_COLOR), "Fight turns", r.turns, "", r.ask === undefined ? "" : +r.winTurns.toFixed(1), "") +
    `</table>${wins}${missing ? `<div class="ft-cap">${mp ? "This fight has no verified player breakdown." : "Damage done wasn’t recorded."}</div>` : ""}`;
}

// Incoming damage splits into blocked damage and HP lost. Healing is reported separately.
function keepIncomingTip(r, mp = false) {
  if (r.grossTaken === undefined) return "";
  const k = KEEP_SPLIT;
  const share = v => r.grossArrived ? `<small>${Math.round(v / r.grossArrived * 100)}%</small>` : "";
  const benchmark = r.winGross && r.winN
    ? `Damage taken benchmark: ${r.winN} recorded fights from winning runs on this encounter and ascension tier. Average incoming damage, block and healing are unavailable.`
    : "No damage taken benchmark for this fight. Average incoming damage, block and healing are unavailable.";
  const ratio = keepWinRatio(r.grossRate, r.winGrossRate);
  const comparison = ratio === undefined
    ? (r.winGrossRate === 0 ? '<div class="ft-cap">Average win took 0 HP per turn, so no multiplier is available.</div>' : "")
    : `<div class="ft-cap"><b>${keepRatioLabel(ratio)}</b> average win damage taken per turn</div>`;
  const coverage = `${comparison}<div class="ft-cap">${benchmark}</div>`;
  const through = frow(keepIcon("taken", k.through), `Damage taken ${share(r.grossTaken)}`, r.grossTaken, one(r.grossRate),
    r.winGross ? one(r.winGross.total) : "—", one(r.winGrossRate) ?? "—", "ft-through");
  const healed = r.healedAll ? frow(keepIcon("healed", k.healed), "Healed", r.healedAll, one(r.healedAll / r.turns), "—", "—") : "";
  if (r.grossArrived === undefined) return `<table>${fightHead}${healed}${through}</table>${coverage}${mp ? COOP_BLOCK_NOTICE : ""}`;
  const seg = (v, color) => v > 0 ? `<span style="flex:${v} 1 0;background:${color}"></span>` : "";
  return `<div class="ft-split" role="img" aria-label="${Math.round(r.grossBlocked)} blocked, ${r.grossTaken} HP lost">` +
    seg(r.grossBlocked, k.blocked) + seg(r.grossTaken, k.through) + `</div>` +
    `<table>${fightHead}` +
    frow(swatch(KEEP_DEMAND_COLOR), "Arrived", Math.round(r.grossArrived), one(r.grossArrived / r.turns), "—", "—") +
    frow(keepIcon("blocked", k.blocked), `Blocked ${share(r.grossBlocked)}`, Math.round(r.grossBlocked), one(r.grossBlocked / r.turns), "—", "—") +
    healed + through + `</table>${coverage}`;
}

function keepShareTip(r, color = KEEP_LINES.taken.color) {
  if (r.winTurns === undefined) return "";
  return `<table><tr><th></th><th>This run</th><th>Score</th><th class="ft-win">Avg win</th></tr>` +
    `<tr><td>${swatch(color)}Damage taken</td><td><b>${Math.round(r.total)}</b></td>` +
    `<td>${keepFightScoreLabel(keepFightDamageScore(r))}</td><td class="ft-win">${Math.round(r.winTotal)}</td></tr>` +
    `<tr><td>${swatch(KEEP_TURN_STYLE.borderColor)}Fight turns</td><td><b>${r.turns}</b></td>` +
    `<td>${keepFightScoreLabel(keepFightTurnScore(r))}</td><td class="ft-win">${+r.winTurns.toFixed(1)}</td></tr></table>` +
    (r.healedAll && r.grossTaken ? `<div class="ft-cap">Took ${r.grossTaken}, healed ${Math.min(r.healedAll, r.grossTaken)} back.</div>` : "") +
    (r.lost ? `<div class="ft-cap">The fight that ended the run.</div>` : "");
}

function renderDetailKeepCharts(run, party = false) {
  closeChartExpand();
  const nodes = run.timeline || [];
  keepActNodes = nodes;
  renderKeepActPicker();
  const box = document.getElementById("detail-keep-box");
  detailKeepCharts.forEach(c => c.destroy());
  detailKeepCharts = [];
  document.getElementById("detail-keep-play-solo").hidden = party;
  const partyPlay = document.getElementById("detail-keep-play-party");
  partyPlay.hidden = !party;
  partyPlay.replaceChildren();
  closeFloorTip();
  const measured = measuredStrengthByNode(run, nodes);
  const owner = detailOwnerRun || run;
  const slot = chartPartySlot(run, owner);
  const partyColor = partySeatColor(slot);
  const damageLine = { ...KEEP_LINES.damage, color: partyColor || KEEP_LINES.damage.color };
  const takenLine = { ...KEEP_LINES.taken, color: partyColor || KEEP_LINES.taken.color };
  const damageSources = run.mp ? partyDamageSources([run, owner, ...detailDamageRuns]) : [];
  const partyDamage = run.mp ? partyDamageByFloor(damageSources, nodes, slot) : null;
  const fallback = run.mp ? partyDamageFallback(run, nodes, damageSources, [partyDamage]) : null;
  const rows = fightReadings(run, nodes, measured, partyDamage, damageSources) || (fallback?.lines.length ? nodes.map(() => null) : null);
  document.getElementById("detail-keep-damage-caption").textContent = run.mp
    ? partyDamageCaption(fallback)
    : "Enemy HP lost per fight turn. The white line shows the average win.";
  showKeepNotice("share", "");
  showKeepNotice("in", "");
  showKeepNotice("damage", run.mp
    ? fallback.notice
    : rows?.some((r, i) => r && !measured?.[i])
      ? "Fights without a log use estimated enemy HP. Damage in an unlogged loss is omitted." : "", fallback?.linkMod);
  if (!rows) { box.style.display = "none"; return; }
  box.style.display = "";
  document.getElementById("detail-keep-tier").textContent = KEEP_TIER_NAMES[keepTier(run.asc)];
  renderKeepActs(run, nodes, measured);

  const changes = nodes.length && run.deckAdded && run.relicsAdded ? floorChanges(nodes,
    heldItems(run.finalDeck || [], run.deckAdded, run.cardsLost || []),
    heldItems(run.finalRelics || [], run.relicsAdded, run.relicsLost || [])) : null;

  // A pickup: its picture, then its name. data-pick says what to show in full on hover:
  // "card:ID:1" (upgraded) or "relic:ID".
  const changed = floorChangeTip(changes);

  // The simple tip table: key, label, figure, note.
  const row = (label, color, value, note) => `<tr><td><span class="strength-key" style="background:${color}"></span>` +
    `${label}</td><td><b>${value}</b></td><td class="strength-measured">${note || ""}</td></tr>`;
  const aTurn = v => `${v.toFixed(1)} a turn`;
  // Each chart's hover box: the floor, that chart's own numbers, what the floor changed.
  // `body` gets the floor's reading and returns HTML (a table, and whatever goes with it).
  const tip = (body, overview) => context => showFloorTip(context, i => {
    const inner = rows[i] ? body(rows[i]) : "";
    const head = floorTipHead({ ...nodes[i], enc: nodes[i].fight || nodes[i].enc });
    return `${head}${fightKind(nodes[i], rows[i])}${overview?.(i) || ""}${inner}${changed(i)}`;
  });
  const simple = lines => r => { const list = lines(r); return list.length ? `<table>${list.join("")}</table>` : ""; };

  const damageTip = tip(r => fallback?.partySize > 1 ? partyDamageBenchmarkTip(r, fallback.partySize)
    : keepDamageTip(r, run.mp, damageLine.color), fallback?.tip);

  const inTip = tip(r => keepIncomingTip(r, run.mp));
  const playTip = tip(simple(r => r.play ? [
    ...(Number.isFinite(r.play.drawn) ? [row("Cards drawn", KEEP_LINES.drawn.color, aTurn(r.play.drawn))] : []),
    ...(Number.isFinite(r.play.played) ? [row("Cards played", KEEP_LINES.played.color, aTurn(r.play.played))] : []),
    ...(Number.isFinite(r.play.energy) ? [row("Card cost", KEEP_LINES.energy.color, aTurn(r.play.energy), "Printed costs of the cards played, added up.")] : []),
    ...(Number.isFinite(r.play.spent) ? [row(KEEP_ENERGY_SPENT.label, KEEP_ENERGY_SPENT.color,
      aTurn(r.play.spent), "What you really spent. Discounts and free plays can make it lower.")] : []),
    ...Object.entries(KEEP_RESOURCE_LINES).filter(([key]) => Number.isFinite(r.play[key])).map(([key, metric]) =>
      row(metric.label, metric.color, aTurn(r.play[key]), key === "gained" ? "Energy each turn started with, plus anything gained during it." : "")),
    ...(r.play.junk ? [row("Junk", KEEP_DEMAND_COLOR, r.play.junk)] : []),
  ] : []));

  const view = actView(nodes);
  const floorsShown = view ? view.to - view.from + 1 : nodes.length;
  const iconSize = keepIconSize(box.clientWidth, floorsShown);
  // `icons` is the chart's id when its floors carry the fight icons: always on your own line,
  // as on the HP chart, so the icon never moves to somewhere else on the chart.
  const line = ({ label, color, dash }, pick, icons) => ({
    label, data: rows.map(r => { const v = r ? pick(r) : null; return v === undefined ? null : v; }),
    borderColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
    borderDash: dash || [], spanGaps: true,
    ...(icons && nodePoints(nodes, () => detailKeepCharts.find(c => c.canvas.id === `detail-keep-${icons}-chart`),
      (n, key, i) => rows[i] && pick(rows[i]) !== undefined, iconSize, keepIconKey)),
  });
  // The average win line has no fight icons.
  const winners = pick => ({
    ...KEEP_AVERAGE_STYLE,
    data: rows.map(r => { const v = r ? pick(r) : null; return v === undefined ? null : v; }),
    spanGaps: true,
  });
  const ranges = keepFightRanges(run, nodes, rows);
  const chart = (id, series, tipFor, marks, plugins = []) => {
    const range = marks?.some(Boolean) ? rangeKey("Best and worst 25% of wins", false) : "";
    document.getElementById(`detail-keep-${id}-legend`).innerHTML = `<div class="fl-items">${series.filter(s => s.showLine !== false).map(keepLegendEntry).join("")}${range}</div>`;
    const base = iconAxis({ min: 0 });
    const ratioAxis = id === "in" || id === "share";
    const yAxis = { ...base, stacked: false, reverse: id === "in", ticks: { ...base.ticks, maxTicksLimit: 5 } };
    if (ratioAxis) yAxis.ticks.callback = keepRatioTick;
    const stretch = yAxis.afterDataLimits;
    yAxis.afterDataLimits = scale => {
      const v = actView(nodes);   // only the bars in view, on a phone showing one act
      (marks || []).forEach((m, i) => { if (m && (!v || (i >= v.from && i <= v.to))) scale.max = Math.max(scale.max, m.bad, m.good); });
      stretch(scale);
      // A ratio axis has no below-zero: the icon stretch must not put one there.
      if (ratioAxis) scale.min = Math.max(0, scale.min);
    };
    detailKeepCharts.push(new Chart(document.getElementById(`detail-keep-${id}-chart`).getContext("2d"),
      floorChartConfig(nodes, [...(marks ? [makeWinRangePlugin(marks)] : []), ...plugins], tipFor, yAxis, series, actWindow(nodes))));
    bindRangeSelect(detailKeepCharts[detailKeepCharts.length - 1], nodes);
  };

  // Cards in the deck after each floor: a line per type (the total is in the hover box, not drawn: it dwarfed the types), so what
  // went in can be read against the HP and damage charts either side of it. Its hover box is
  // the type counts and what the floor added, and works on every floor, fights or not.
  const deckBox = document.getElementById("detail-keep-deck");
  deckBox.style.display = run.deckAdded ? "" : "none";
  if (run.deckAdded) {
    const T = DECK_GROUPS.type;
    const held = heldItems(run.finalDeck || [], run.deckAdded, run.cardsLost || []);
    const byT = countsByFloor(nodes, held, T);
    const tKeys = usedKeys(byT, T.order);
    const sizes = floorTotals(nodes, byT, T.order);
    const synergies = deckSynergyPickups(run, nodes);
    const points = deckSynergyPoints(synergies, byT);
    const deckChanged = floorChangeTip(changes, synergies);
    const deckTip = context => showFloorTip(context, i =>
      `${floorTipHead({ ...nodes[i], enc: nodes[i].fight || nodes[i].enc }, sizes[i], "cards")}` +
      `<table>${tKeys.filter(k => byT[k][i] > 0).map(k => row(k, T.color[k], byT[k][i])).join("")}</table>${deckChanged(i)}`);
    const deckLine = (label, color, data, dash) => ({
      label, data, borderColor: color, pointBackgroundColor: color, pointHoverBackgroundColor: color,
      borderDash: dash || [],
    });
    const drawn = spreadTiedLines(tKeys, byT);
    chart("deck", [...tKeys.map(k => deckLine(k, T.color[k], drawn[k], DECK_DASH[k])), ...points], deckTip, null, [floorDotDensity]);
    if (points.length) document.getElementById("detail-keep-deck-legend").insertAdjacentHTML("beforeend", deckSynergyLegend);
  }

  const damage = run.mp
    ? { ...line(damageLine, r => r.doing) }
    : line(damageLine, r => r.doing, "damage");
  const damageCanvas = document.getElementById("detail-keep-damage-chart");
  const damageHistory = partyDamageHistory({ lines: [winners(r => r.ask)], ranges: ranges.done }, fallback);
  const markers = run.mp ? [keepDamageMarkers(nodes, rows.map((r, i) => damageHistory.lines[0]?.data[i] ??
    (fallback.partySize > 1 ? fallback.rates[i] : r?.doing)), damageCanvas, () => Chart.getChart(damageCanvas))] : [];
  chart("damage", [...(run.mp && partyDamage.every(v => v == null) ? [] : [damage]),
    ...damageHistory.lines, ...(fallback?.chartLines || []), ...markers], damageTip, damageHistory.ranges);
  const average = () => ({ ...KEEP_AVERAGE_STYLE, data: nodes.map(() => 1) });
  chart("in", [line(takenLine, r => keepWinRatio(r.grossRate, r.winGrossRate), "in"), average()], inTip, ranges.taken);

  // Each fight scores turns and damage taken against an average win. Above 1 is ahead, so a slide is the
  // run falling behind. The ticks under the floor mark the deck changes between fights, so the
  // slide can be read against what the run had just added, removed or upgraded. The hover names
  // the fight's shape (single or multi-enemy) and every change, so the choice sits beside its
  // next fights without those fights being read as the choice's doing.
  const ticks = changes ? changes.map((s, i) => i ? choiceTick(s) : null) : null;
  document.getElementById("detail-keep-share-picks").style.display = ticks && ticks.some(Boolean) ? "" : "none";
  const shareTip = tip(r => keepShareTip(r, takenLine.color));
  chart("share", [
    average(),
    line(takenLine, keepFightDamageScore, "share"),
    { ...line({ label: KEEP_TURN_STYLE.label, color: KEEP_TURN_STYLE.borderColor },
      keepFightTurnScore), ...KEEP_TURN_STYLE },
  ], shareTip, null, ticks && ticks.some(Boolean) ? [makeChoiceTickPlugin(ticks)] : []);

  const played = rows.some(r => r && r.play);
  document.getElementById("detail-keep-play").style.display = played ? "" : "none";
  document.getElementById("detail-keep-play-none").style.display = played ? "none" : "";
  if (played && !party) chart("play", [
    line(KEEP_LINES.drawn, r => r.play && r.play.drawn),
    line(KEEP_LINES.played, r => r.play && r.play.played),
    line(KEEP_LINES.energy, r => r.play && r.play.energy),
    ...(rows.some(r => Number.isFinite(r?.play?.spent)) ? [{
      ...line(KEEP_ENERGY_SPENT, r => r.play?.spent), ...KEEP_ENERGY_SPENT.style,
    }] : []),
    ...Object.entries(KEEP_RESOURCE_LINES).filter(([key]) => rows.some(r => Number.isFinite(r?.play?.[key])))
      .map(([key, metric]) => line(metric, r => r.play?.[key])),
  ], playTip);
}

// ---- Final deck + relics ----

// Text tints for the group labels (the swatch colours below are too dark to read on the panel).
const CARD_TYPE_TEXT = {
  Attack: "#e28b8b", Skill: "#7fb0e0", Power: "#c49fe8", Curse: "#e8789f", Quest: "#d6a840",
};
const CARD_TYPE_ORDER  = ["Attack", "Skill", "Power", "Status", "Curse", "Quest", "None"];
const CARD_TYPE_COLOR  = {
  Attack: "#b84040",
  Skill:  "#3a6ea8",
  Power:  "#6a3fa0",
  Status: "#9a9aae",
  Curse:  "#b83b76",
  Quest:  "#7a6020",
  None:   "#9a9aae",
};

function potionInfo(id) {
  return (DATA.potionData && DATA.potionData[id]) || null;
}

function potionImgSrc(id) {
  return artOrPlaceholder(potionInfo(id));
}

// Prefer the game's own localized name. The id-prettifying fallback gets the
// casing wrong wherever a real title contains a small word or punctuation
// ("Potion Of Binding" vs "Potion of Binding").
function fmtPotionLabel(id) {
  if (!id) return id;
  const info = potionInfo(id);
  if (info && info.title) return info.title;
  return titleCaseId(id.replace(/^POTION\./, ""));
}

function buildPotionTooltip(id) {
  const info = potionInfo(id);
  if (!info) return "";
  const name = info.title || fmtPotionLabel(id);
  const src  = potionImgSrc(id);
  const rarColor = { Common: "#ccc", Uncommon: "#aad4ff", Rare: "#ffd700", Event: "#c49fe8" }[info.rarity] || "#bcbcd0";
  const desc = substituteDescVars(info.desc || "", info.vars);
  return `<div class="relic-tooltip">
    ${src ? `<img loading="lazy" class="rt-art" ${imgSrcAttr(src, true)} alt="${name}">` : ""}
    <div class="rt-header">${name}${info.rarity ? `<div class="rt-rarity" style="color:${rarColor}">${info.rarity}</div>` : ""}</div>
    ${desc ? `<div class="rt-desc">${desc.replace(/\n/g, "<br>")}</div>` : ""}
  </div>`;
}
