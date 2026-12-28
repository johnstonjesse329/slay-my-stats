// =========================================================================
// Events page: a visit counts once. Dialogue choices are grouped by the
// prompt they were recorded on, with separate stages for repeat prompts.
// =========================================================================

const EVENT_GRANT_MIN_SHARE = 0.5;   // a grant shows when it came with at least this share of an option's visits

function emptyEventTally() {
  return { v: 0, o: Object.create(null), h: 0, s: Object.create(null) };
}

function eventStageOptions(tally, stage) {
  return tally.s[stage] || (tally.s[stage] = Object.create(null));
}

function addEventCounts(options, choice, n, w, grants) {
  const counts = options[choice] || (options[choice] = [0, 0, Object.create(null)]);
  counts[0] += n;
  counts[1] += w;
  Object.entries(grants).forEach(([g, count]) => { counts[2][g] = (counts[2][g] || 0) + count; });
}

function mergeEventTally(tallies, id, ev) {
  const into = tallies[id] || (tallies[id] = emptyEventTally());
  into.v += ev.v;
  into.h += ev.h || 0;
  Object.entries(ev.o).forEach(([choice, [n, w, grants]]) => {
    addEventCounts(into.o, choice, n, w, grants);
  });
  Object.entries(ev.s || {}).forEach(([stage, choices]) => {
    const options = eventStageOptions(into, stage);
    Object.entries(choices).forEach(([choice, [n, w, grants]]) => addEventCounts(options, choice, n, w, grants));
  });
}

function eventTalliesYou() {
  const out = Object.create(null);
  filterRuns().forEach(run => (run.events || []).forEach(([id, opt, grants, history]) => {
    const ev = out[id] || (out[id] = emptyEventTally());
    ev.v++;
    const grantCounts = Object.fromEntries(grants.map(g => [g, 1]));
    const won = Number(!!run.won);
    addEventCounts(ev.o, opt, 1, won, grantCounts);
    if (history) {
      ev.h++;
      let first = true;
      history.forEach(([, stage, choice]) => {
        if (!stage) return;
        addEventCounts(eventStageOptions(ev, stage), choice, 1, won, first ? grantCounts : {});
        first = false;
      });
    }
  }));
  return out;
}

// What the site totals hold for the characters in view, or null when they have
// no complete event count (a total recounted before events were kept).
function eventTalliesAll() {
  const all = favTalliesAll();
  if (!all || siteStatsForFavs.eventsVersion !== 1) return null;
  const out = Object.create(null);
  const chars = sharedActiveChar === "ALL" ? Object.keys(all.picks) : [sharedActiveChar];
  chars.forEach(char => Object.entries(all.picks[char]?.events || {}).forEach(([id, ev]) => {
    mergeEventTally(out, id, ev);
  }));
  return out;
}

function eventGrantName(token) {
  const [kind, ...rest] = token.split("-");
  const id = rest.join("-");
  if (kind === "card") return fmtCardLabel(id);
  if (kind === "relic") return fmtRelicLabel(id);
  if (kind === "potion") return (DATA.potionData?.[id]?.title) || titleCaseId(id.replace(/^POTION\./, ""));
  if (kind === "maxhp") return `${Number(id) > 0 ? "+" : ""}${id} max HP`;
  return { gold_up: "gold", gold_down: "gold spent", hurt: "damage", upgrade: "upgrade", remove: "card removed",
           transform: "transform", enchant: "enchant" }[token] || token;
}

// What an option handed over, from the grants that came with at least half its visits.
// Card, relic and potion ids that differ from visit to visit read as "random ...".
function eventGrantText(option) {
  const [taken, , grants] = option;
  const bar = taken * EVENT_GRANT_MIN_SHARE;
  const parts = [];
  ["card", "relic", "potion"].forEach(kind => {
    const own = Object.entries(grants).filter(([g]) => g.startsWith(kind + "-"));
    const top = own.reduce((best, e) => !best || e[1] > best[1] ? e : best, null);
    const total = own.reduce((n, e) => n + e[1], 0);
    if (top && top[1] >= bar) parts.push(eventGrantName(top[0]));
    else if (total >= bar) parts.push(`random ${kind}`);
  });
  Object.entries(grants).filter(([g, n]) => !/^(card|relic|potion)-/.test(g) && n >= bar)
    .sort((a, b) => b[1] - a[1]).forEach(([g]) => parts.push(eventGrantName(g)));
  return parts.length ? parts.join(", ") : "not recorded";
}

const EVENT_UNSEEN_LABEL = n => `${n} more step${n !== 1 ? "s" : ""} only other players reached`;

const EVENT_FORCED_INTRO = new Set([
  "EVENT.WATERFALL_OF_OBVIOUS_SECRETS", "EVENT.MUSEUM_OF_TORTURE", "EVENT.TINKER_TIME",
]);

function eventStageName(id, stage) {
  const [page, occurrence] = stage.split(".");
  const names = {
    INITIAL: "First decision", ALL: "Choice", ENTER: "Gremlin", DISPLAY: "Display",
    CHOOSE_CARD_TYPE: "Card type", CHOOSE_RIDER: "Card effect", DOLL: "Doll",
    REJECT: "After rejecting the trial", MERCHANT: "Merchant verdict", NOBLE: "Noble verdict",
    NONDESCRIPT: "Nondescript verdict", RECORDED: "Other recorded choice",
    REACH_DEEPER_1: "After reaching deeper", REACH_DEEPER_2: "At the center",
    HOLD_ON_LOOP: "Keep holding on",
  };
  let name = names[page] || titleCaseId(page);
  if (page === "ALL") {
    if (id === "EVENT.ENDLESS_CONVEYOR") return `Belt choice ${occurrence || 1}`;
    if (id === "EVENT.ABYSSAL_BATHS") return `Bath choice ${occurrence || 1}`;
  }
  if (/^HOLD_ON_\d+$/.test(page)) name = `After holding on (${Number(page.split("_").pop()) + 1})`;
  if (/^DECIPHER_\d+$/.test(page)) name = `Deciphering step ${page.split("_").pop()}`;
  return occurrence ? `${name} (${occurrence})` : name;
}

function eventChoices(tally) {
  const catalog = DATA.eventCatalog || {};
  const out = Object.create(null);
  Object.entries(tally).forEach(([id, ev]) => {
    const cat = catalog[id] || {};
    const label = key => Object.hasOwn(cat.labels || {}, key) ? cat.labels[key]
      : titleCaseId(key.replace(/\.title$/, "").split(".").pop());
    const sortedOptions = (choices, visitOutcome = false) => Object.entries(choices)
      .sort((a, b) => b[1][0] - a[1][0] || a[0].localeCompare(b[0]))
      .map(([key, counts]) => {
        const grant = eventGrantText(counts);
        return { key, label: label(key), taken: counts[0], wins: counts[1],
          grant: visitOutcome ? (grant === "not recorded" ? "" : `Visit outcome · ${grant}`) : grant };
      });
    const options = sortedOptions(ev.o);
    const stages = Object.entries(ev.s).map(([stage, choices]) => ({
      stage, label: eventStageName(id, stage), options: sortedOptions(choices, true),
      visits: Object.values(choices).reduce((sum, [n]) => sum + n, 0),
    })).sort((a, b) => Number(b.stage === "INITIAL") - Number(a.stage === "INITIAL")
      || Number(b.stage === "REJECT") - Number(a.stage === "REJECT")
      || b.visits - a.visits || a.stage.localeCompare(b.stage, undefined, { numeric: true }));
    const fixed = !!cat.initial && !cat.conditional && !cat.random_offer;
    out[id] = {
      visits: ev.v,
      historyVisits: ev.h,
      options,
      stages,
      staged: EVENT_FORCED_INTRO.has(id) || stages.some(s => s.stage !== "INITIAL"),
      not_taken: fixed ? cat.initial.filter(k => !(k in ev.o)).map(label) : [],
      flags: { conditional: !!cat.conditional, random_offer: !!cat.random_offer },
    };
  });
  return out;
}

function eventName(id) {
  return (DATA.eventCatalog?.[id]?.title) || titleCaseId(id.replace(/^EVENT\./, ""));
}

// One neutral tint per option, the same option in the same tint in both columns (see eventAlignPair).
const EVENT_OPTION_COLORS = ["#b9a8ff", "#7f8cff", "#d48fd0", "#8fb7e8"];

// Put the two columns' options in the same order (Your runs leads, extras of All players follow)
// and give each option its tint, so a row reads straight across.
function eventAlignPair(a, b) {
  const names = [];
  [a, b].forEach(c => c?.options.forEach(o => { if (!names.includes(o.label)) names.push(o.label); }));
  [a, b].forEach(c => {
    if (!c) return;
    c.options.forEach(o => { o.color = EVENT_OPTION_COLORS[names.indexOf(o.label) % EVENT_OPTION_COLORS.length]; });
    c.options.sort((x, y) => names.indexOf(x.label) - names.indexOf(y.label));
  });
}

function eventAlignChoices(you, all) {
  eventAlignPair(you, all);
  if (!you || !all) { (you || all)?.stages.forEach(s => eventAlignPair(s, null)); return; }
  const keys = you.stages.map(s => s.stage);
  const rank = s => { const k = keys.indexOf(s.stage); return k < 0 ? keys.length : k; };
  all.stages.sort((x, y) => rank(x) - rank(y));
  you.stages.forEach(s => eventAlignPair(s, all.stages.find(t => t.stage === s.stage)));
  all.stages.filter(t => !keys.includes(t.stage)).forEach(t => eventAlignPair(t, null));
}

// An option's share of the visits as a bar, with the share's wording on hover.
function eventShareBarHtml(o, total) {
  if (!o.taken || !total) return "";
  const share = o.taken / total * 100;
  const pct = share < 0.1 ? "<0.1" : Math.round(share * 10) / 10;
  const label = escapeHtml(`${o.label}: ${fmtInt(o.taken)} of ${fmtInt(total)} choices (${pct}%)`);
  // data-tip takes HTML, so encode the already escaped text for its attribute.
  return `<span class="event-share" role="img" aria-label="${label}" data-tip="${escapeHtml(label)}" tabindex="0"><i style="width:${share.toFixed(1)}%;background:${o.color}"></i></span>`;
}

function eventOptionsHtml(ch) {
  const total = ch.options.reduce((n, o) => n + o.taken, 0);
  const rows = ch.options.map(o => {
    const win = Math.round(o.wins / o.taken * 100);
    return `<div class="event-opt">
      <span class="event-opt-name"><i class="event-dot" style="background:${o.color}"></i>${escapeHtml(o.label)}</span>
      <span class="event-opt-n">${fmtInt(o.taken)}</span>
      <span class="event-opt-win${win >= 50 ? " event-opt-hi" : ""}">${win}%</span>
      <span class="event-opt-wl">${fmtInt(o.wins)}W / ${fmtInt(o.taken - o.wins)}L</span>
      ${eventShareBarHtml(o, total)}
      <span class="event-opt-grant${o.grant === "not recorded" ? " event-opt-none" : ""}">${escapeHtml(o.grant)}</span>
    </div>`;
  }).join("")
    + (ch.not_taken || []).map(l => `<div class="event-opt event-opt-never"><span class="event-opt-name"><i class="event-dot event-dot-none"></i>${escapeHtml(l)}</span><span class="event-opt-n">0</span><span class="event-opt-win"></span><span class="event-opt-wl"></span><span class="event-opt-grant"></span></div>`).join("");
  return `<div class="event-body"><div class="event-opts">${rows}</div></div>`;
}

function eventColumnHtml(who, ch, staged, forcedIntro, openStages, seenStages) {
  const head = who === "you" ? "Your runs" : "All players";
  if (!ch) return `<div class="event-col event-col-${who}"><h4>${head}</h4><p class="event-none">—</p></div>`;
  const notes = [ch.flags.conditional && "Some options are only offered at times", ch.flags.random_offer && "The options on offer vary"]
    .filter(Boolean);
  let body = "";
  if (staged && ch.historyVisits < ch.visits) {
    notes.unshift(`Dialogue history recorded for ${fmtInt(ch.historyVisits)} of ${fmtInt(ch.visits)} visits`);
  }
  if (staged && ch.stages.length) {
    const stageHtml = stage => {
      const title = `${escapeHtml(stage.label)} <span class="event-visits">${fmtInt(stage.visits)} recorded</span>`;
      return `<details class="event-stage" data-stage="${escapeHtml(stage.stage)}"${openStages.has(stage.stage) ? " open" : ""}><summary>${title}</summary>${eventOptionsHtml(stage)}</details>`;
    };
    // Steps the player's own runs never reached have nothing to compare against: fold them into one group.
    const unseen = seenStages ? ch.stages.filter(stage => !seenStages.has(stage.stage)) : [];
    if (unseen.length) {
      body = ch.stages.filter(stage => seenStages.has(stage.stage)).map(stageHtml).join("")
        + `<details class="event-unseen"${unseen.some(stage => openStages.has(stage.stage)) ? " open" : ""}><summary>${escapeHtml(EVENT_UNSEEN_LABEL(unseen.length))}</summary>${unseen.map(stageHtml).join("")}</details>`;
    } else {
      body = ch.stages.map(stageHtml).join("");
    }
  } else if (!staged || (!forcedIntro && !ch.historyVisits)) {
    body = eventOptionsHtml(ch);
  } else {
    body = '<p class="event-none">No decisions recorded.</p>';
  }
  return `<div class="event-col event-col-${who}"><h4>${head} <span class="event-visits">${fmtInt(ch.visits)} visit${ch.visits !== 1 ? "s" : ""}</span></h4>
    ${body}${notes.length ? `<p class="event-note">${notes.join(". ")}</p>` : ""}</div>`;
}

// Filter bar: a text match on the event or any option, and one act (or "Any act", the shared
// events). With no act picked the list is sectioned by act, in the game's order.
const EVENT_ACTS = ["Overgrowth", "Underdocks", "Hive", "Glory"];
let eventsQuery = "";
let eventsAct = "all";   // "all", an EVENT_ACTS name, or "shared"

function eventActsOf(id) {
  const acts = DATA.eventCatalog?.[id]?.acts || [];
  return acts.length ? acts : ["shared"];
}

function eventMatches(id, you, all) {
  const q = eventsQuery.trim().toLowerCase();
  if (!q) return true;
  const hay = [eventName(id), ...[you, all].flatMap(ch => ch
    ? [...ch.options, ...ch.stages.flatMap(stage => stage.options)].map(o => o.label) : [])];
  return hay.some(s => s.toLowerCase().includes(q));
}

function eventsPageFiltered() {
  return !!(eventsQuery.trim() || eventsAct !== "all");
}

// Phones: the act chips sit in the shared filter bar (syncPageFilterRows), which names the picked one.
function eventsPagePills() {
  return eventsAct === "all" ? []
    : [{ label: eventsAct === "shared" ? "Any act" : eventsAct, remove: () => { eventsAct = "all"; } }];
}

function clearEventsPageFilters() {
  eventsQuery = "";
  eventsAct = "all";
  document.getElementById("events-search").value = "";
}

function renderEventActChips(ids) {
  const count = act => ids.filter(id => act === "all" || eventActsOf(id).includes(act)).length;
  const chips = [["all", "All"], ...EVENT_ACTS.map(a => [a, a]), ["shared", "Any act"]]
    .filter(([a]) => a === "all" || count(a) || a === eventsAct);
  document.getElementById("events-act-chips").innerHTML = chips.map(([a, label]) =>
    `<button type="button" class="run-tag run-tag-btn" data-act="${a}" aria-pressed="${a === eventsAct}">${label} <span class="run-tag-n">${count(a)}</span></button>`).join("");
}

// The event's own illustration (event_images/, from tools/downscale_art.py), as a
// tall crop down the left of the card: which event this is, read at a glance. The
// source is a wide banner, so hover (or focus) opens the whole uncropped image.
function eventArtHtml(id) {
  const src = DATA.eventCatalog?.[id]?.imagePath;
  if (!src) return "";
  return `<div class="event-art">
    <img class="event-art-thumbnail" loading="lazy" src="${src}" alt="" tabindex="0">
    <img class="event-art-preview" loading="lazy" src="${src}" alt="">
  </div>`;
}

function placeEventArtPreview(thumbnail) {
  const preview = thumbnail?.nextElementSibling;
  if (!preview || !preview.offsetWidth) return;
  // A picture not loaded yet has no size to place by: fetch it now and wait for its load event (a failed one stays hidden).
  if (!preview.complete || !preview.naturalWidth) { preview.loading = "eager"; return; }
  placePopup(preview, thumbnail, { sides: ["right", "left", "below", "above"], gap: 8 });
  preview.style.visibility = "visible";
}

// Phones fold each card to a short summary (a <details>); the cards left open by hand are kept by
// event id across re-renders. A search opens its matches without remembering them.
const eventsOpen = new Set();

// Draft wording, pending approval.
function eventSummaryHtml(you, all) {
  const visits = n => `${fmtInt(n)} visit${n !== 1 ? "s" : ""}`;
  const visitText = `You ${visits(you?.visits || 0)}${all ? ` · All ${fmtInt(all[1])}` : ""}`;
  const top = you?.options.reduce((best, o) => !best || o.taken > best.taken ? o : best, null);
  return `<span class="event-sum-line">${visitText}</span>` + (top && top.taken
    ? `<span class="event-sum-line">${escapeHtml(top.label)} · ${Math.round(top.wins / top.taken * 100)}% win of ${fmtInt(top.taken)}</span>` : "");
}

function eventCardHtml(id, you, all) {
  const art = eventArtHtml(id);
  const staged = you[id]?.staged || all?.[id]?.staged;
  const forcedIntro = EVENT_FORCED_INTRO.has(id);
  const query = eventsQuery.trim().toLowerCase();
  // The same decision steps open in both columns, so the rows stay level.
  eventAlignChoices(you[id], all?.[id]);
  const openStages = new Set();
  [you[id], all?.[id]].forEach(ch => ch?.stages.forEach((stage, i) => {
    if (i === 0 || (query && stage.options.some(o => o.label.toLowerCase().includes(query)))) openStages.add(stage.stage);
  }));
  // Which steps the player's own runs reached (null when they have none to compare).
  const seenStages = you[id]?.stages.length ? new Set(you[id].stages.map(s => s.stage)) : null;
  const cls = `event-card${art ? " event-card-art" : ""}`;
  const cols = `<div class="event-cols">${eventColumnHtml("you", you[id], staged, forcedIntro, openStages, null)}${all ? eventColumnHtml("all", all[id], staged, forcedIntro, openStages, seenStages) : ""}</div>`;
  if (!isPhone()) return `<section class="${cls}">
        <div class="event-head">${art}<h3>${eventName(id)}</h3></div>
        ${cols}
      </section>`;
  const open = query || eventsOpen.has(id);
  return `<details class="${cls}" data-event="${escapeHtml(id)}"${open ? " open" : ""}>
        <summary class="event-head">${art}<div class="event-sum"><h3>${eventName(id)}</h3>${eventSummaryHtml(you[id], all && [id, all[id]?.visits || 0])}</div></summary>
        ${cols}
      </details>`;
}

function syncEventsFoldAll() {
  const btn = document.getElementById("events-fold-all");
  const cards = [...document.querySelectorAll("#events-list details.event-card")];
  btn.hidden = !cards.length;
  const open = cards.length > 0 && cards.every(d => d.open);
  btn.textContent = open ? HELP_WORDS.collapseAll : HELP_WORDS.expandAll;
  btn.setAttribute("aria-expanded", String(open));
}

function renderEventsPage() {
  if (currentPage === "events") updateFilterSummary();
  loadSiteStatsForFavs();
  const you = eventChoices(eventTalliesYou());
  const allTally = eventTalliesAll();
  const all = allTally ? eventChoices(allTally) : null;
  const every = [...new Set([...Object.keys(you), ...Object.keys(all || {})])]
    .sort((a, b) => ((you[b]?.visits || 0) - (you[a]?.visits || 0)) || ((all?.[b]?.visits || 0) - (all?.[a]?.visits || 0)) || eventName(a).localeCompare(eventName(b)));
  renderEventActChips(every);
  const ids = every.filter(id => eventMatches(id, you[id], all?.[id]));
  const scope = sharedActiveChar === "ALL" ? "all characters" : fmtCharName(sharedActiveChar);
  const n = Object.keys(you).length;
  document.getElementById("events-caption").textContent =
    `${n} event${n !== 1 ? "s" : ""} recorded under the current filters (${scope}).`;
  const sections = [...EVENT_ACTS, "shared"]
    .filter(a => eventsAct === "all" || eventsAct === a)
    .map(a => [a, ids.filter(id => eventActsOf(id).includes(a))]).filter(([, list]) => list.length);
  document.getElementById("events-list").innerHTML = sections.length
    ? sections.map(([a, list]) => `<h3 class="events-act-head">${a === "shared" ? "Any act" : a}</h3>`
        + list.map(id => eventCardHtml(id, you, all)).join("")).join("")
    : `<p class="event-none">${every.length ? "No events match." : "No events recorded under the current filters."} ${emptyClearButtonHtml("events")}</p>`;
  syncEventsFoldAll();
}

document.getElementById("events-search").addEventListener("input", e => { eventsQuery = e.target.value; renderEventsPage(); });
const eventsList = document.getElementById("events-list");
// Opening or closing a decision step does the same to its counterpart in the other column.
eventsList.addEventListener("toggle", e => {
  const d = e.target;
  if (d.matches?.("details.event-card")) {
    if (!eventsQuery.trim()) eventsOpen[d.open ? "add" : "delete"](d.dataset.event);
    syncEventsFoldAll();
    return;
  }
  if (!d.matches?.("details.event-stage")) return;
  d.closest(".event-card").querySelectorAll("details.event-stage").forEach(o => {
    if (o !== d && o.dataset.stage === d.dataset.stage && o.open !== d.open) o.open = d.open;
  });
}, true);
// Tapping the picture opens its preview, not the card around it.
eventsList.addEventListener("click", e => {
  if (e.target.matches(".event-art-thumbnail")) e.preventDefault();
});
document.getElementById("events-fold-all").addEventListener("click", () => {
  const cards = [...eventsList.querySelectorAll("details.event-card")];
  const open = !cards.every(d => d.open);
  cards.forEach(d => { d.open = open; });
});
// The card is a different element on each side of the phone breakpoint.
PHONE_MQ.addEventListener("change", () => {
  if (eventsList.childElementCount) renderEventsPage();
});
eventsList.addEventListener("pointerover", e => {
  if (e.pointerType === "mouse" && e.target.matches(".event-art-thumbnail")) {
    requestAnimationFrame(() => placeEventArtPreview(e.target));
  }
});
eventsList.addEventListener("focusin", e => {
  if (e.target.matches(".event-art-thumbnail")) placeEventArtPreview(e.target);
});
// Shut again, the preview hides until it is placed: the next hover must not show it where it last stood.
const hideEventArtPreview = e => {
  // Still open by the other route (left by the pointer but focused, or the reverse): it stays.
  const stillOpen = e.type === "pointerout" ? ":focus-visible" : ":hover";
  if (e.target.matches?.(".event-art-thumbnail") && !e.target.contains(e.relatedTarget) && !e.target.matches(stillOpen)) e.target.nextElementSibling.style.visibility = "";
};
eventsList.addEventListener("pointerout", hideEventArtPreview);
eventsList.addEventListener("focusout", hideEventArtPreview);
eventsList.addEventListener("load", e => {
  if (e.target.matches(".event-art-preview")) placeEventArtPreview(e.target.previousElementSibling);
}, true);
window.addEventListener("scroll", () => placeEventArtPreview(eventsList.querySelector(".event-art-thumbnail:focus")), { passive: true });
window.addEventListener("resize", () => placeEventArtPreview(eventsList.querySelector(".event-art-thumbnail:focus, .event-art-thumbnail:hover")), { passive: true });
document.getElementById("events-act-chips").addEventListener("click", e => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  eventsAct = b.dataset.act === eventsAct ? "all" : b.dataset.act;
  renderEventsPage();
});
