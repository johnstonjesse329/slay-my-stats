// Run records (FB-44, FB-51, FB-64): the largest numbers of a run and the win badges the game
// posted. Both come with the run: the upload reads the mod's event log and the .run file once
// (infra/lambda/ingest/records.py) and stores run.records and run.badges. Badge names and art
// are the game's, in DATA.badgeCatalog and /ui_icons/badges/. Only runs from a mod that sent
// its event log have records; a run without them says so.
//
// Nothing here is worked out from other stats: a number the log cannot give, or a badge list the
// run file does not carry, says "Not recorded".

const RECORDS_STYLE = `
.run-records { margin: 0; }
.run-records-head { display: flex; align-items: baseline; gap: 0.75rem; flex-wrap: wrap; margin-bottom: 0.75rem; }
.run-records-head h2 { margin: 0; }
.run-records-grid { display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr); gap: 1rem; align-items: start; }
.run-records-peaks { display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-bottom: 1rem; }
.run-records-peak { background: var(--panel-2); border: 1px solid var(--hairline); border-radius: 8px; padding: 0.7rem 0.9rem; }
.run-records-peak b { display: block; font-size: var(--fs-xl); line-height: 1.1; color: var(--gold); font-family: var(--font-head); }
.run-records-peak span, .run-records-where { font-size: var(--fs-sm); color: var(--text-dim); }
.run-records-table { width: 100%; border-collapse: collapse; }
.run-records-table td { padding: 0.45rem 0.4rem; border-top: 1px solid var(--hairline); vertical-align: top; }
.run-records-table td:first-child { color: var(--text-dim); width: 46%; }
.run-records-table td b { color: var(--text); font-size: var(--fs-md); }
.run-records-none { color: var(--text-faint); font-style: italic; }
.run-records-badges { display: grid; grid-template-columns: repeat(auto-fill, minmax(11rem, 1fr)); gap: 0.6rem; }
.run-records-badge { display: flex; gap: 0.55rem; align-items: center; background: var(--panel-2); border: 1px solid var(--hairline); border-radius: 8px; padding: 0.4rem 0.6rem; }
.run-records-badge img { width: 44px; height: 44px; flex: none; }
.run-records-badge strong { display: block; font-size: var(--fs-sm); }
.run-records-badge small { display: block; color: var(--text-dim); font-size: var(--fs-xs); line-height: 1.25; }
.run-records h3 { font-size: var(--fs-sm); color: var(--text-dim); margin: 0 0 0.5rem; font-weight: 600; }
@media (max-width: 900px) { .run-records-grid { grid-template-columns: 1fr; } }
`;

function recordsPlace(row) {
  if (!row) return "";
  if (!row.enc) return `turn ${row.turn}`;
  const id = `ENCOUNTER.${row.enc}`;
  const name = encLabel({ enc: id });
  return `<span ${encounterTipAttrs(id, name)}>${escapeHtml(name)}</span>, turn ${row.turn}`;
}

// The log names an enemy by its slot id when the game gave it no title ("wriggler3", "first", "queen").
// A Title Case or non-Latin name is already the game's; a raw id becomes the monster's name from the encounter's slot table
// (DATA.encSlots, tools/derive_encounter_slots.py; a slot that can hold several kinds names none), else when the id
// (digits dropped) is a monster, when the fight has only one kind of monster, or when exactly one of its monsters starts with the id. Else "" (the place line
// already names the encounter). tools/check_run_data.py mirrors this to count the ids it cannot map.
function recordsEnemyName(hit) {
  const raw = String(hit.enemy || "");
  if (!/^[a-z][a-z0-9_]*$/.test(raw)) return raw;
  const labels = DATA.monsterLabels || {};
  const slot = ((DATA.encSlots || {})[`ENCOUNTER.${hit.enc}`] || {})[raw];   // the game's own slot table comes first
  if (slot) return slot.length === 1 && labels[slot[0]] ? labels[slot[0]] : "";
  const own = `MONSTER.${raw.replace(/\d+$/, "").toUpperCase()}`;
  if (labels[own]) return labels[own];
  const kinds = (DATA.encMonsters || {})[`ENCOUNTER.${hit.enc}`] || [];
  if (kinds.length === 1 && labels[kinds[0]]) return labels[kinds[0]];
  const word = raw.replace(/\d+$/, "").toUpperCase();      // "phrog" -> the one monster of the fight that starts with it
  const named = kinds.filter(m => labels[m] && m.startsWith(`MONSTER.${word}`));
  return named.length === 1 ? labels[named[0]] : "";
}

function recordsOn(hit) {
  const name = recordsEnemyName(hit);
  return `${name ? `on ${escapeHtml(name)}, ` : ""}${recordsPlace(hit)}`;
}

const recordsNone = text => `<span class="run-records-none">${text || "Not recorded"}</span>`;

function recordsBadgeText(text) {
  return escapeHtml(text || "").replace(/\[(?:blue|gold|red|green)\](.*?)\[\/(?:blue|gold|red|green)\]/g, "<b>$1</b>");
}

const RECORDS_FIGURES = ["cardsInTurn", "damageInTurn", "blockInTurn", "blockTotal", "largestHit",
  "mostOverkill", "overkillTotal", "energyInTurn"];

// True when the run's own event log missed a fight: a fight on the timeline with no row in
// run.measured, while the box has a figure that could be too low. A fight cut off midway has
// no row either but still feeds the figures, so rows say nothing about how many were recorded.
function recordsPartial(run) {
  const r = run.records;
  if (!r || !RECORDS_FIGURES.some(key => r[key] != null)) return false;
  // A fight left without a row because its undone turns can't be settled is not a fight the log missed.
  const floors = new Set([...(run.measured || []).map(row => row.floor), ...(run.logUnsettled || [])]);
  return (run.timeline || []).some(n => keepFight(n) && !floors.has(n.floor + 1));
}

// What the peak damage turn was made of, as a second line under its place. Nothing when it was all
// the player's own hits.
function recordsParts(peak, pet) {
  const parts = peak?.parts || {};
  const names = { own: "own hits", pet, doom: "Doom", poison: "Poison", other: "other" };
  const found = Object.keys(names).filter(key => parts[key]);
  if (!found.some(key => key !== "own")) return "";
  const only = found.length === 1 ? found[0] : null;
  const text = only ? `${fmtInt(parts[only])} from ${only === "other" ? "other damage" : names[only]}`
    : found.map(key => `${names[key][0].toUpperCase()}${names[key].slice(1)} ${fmtInt(parts[key])}`).join(", ");
  return `<div class="run-records-where run-records-parts">${text}</div>`;
}

function recordsPanelHtml(entry, partial, pet) {
  const catalog = DATA.badgeCatalog || {};
  const r = entry.records;
  const parts = recordsParts(r?.damageInTurn, pet);
  const peaks = !r ? "" : `
    <div class="run-records-peaks">
      <div class="run-records-peak"><span>Peak damage in a turn</span><b>${r.damageInTurn ? fmtInt(r.damageInTurn.n) : "-"}</b>
        <div class="run-records-where">${r.damageInTurn ? recordsPlace(r.damageInTurn) : recordsNone()}</div>${parts}</div>
      <div class="run-records-peak"><span>Peak Block in a turn</span><b>${r.blockInTurn ? fmtInt(r.blockInTurn.n) : "-"}</b>
        <div class="run-records-where">${r.blockInTurn ? recordsPlace(r.blockInTurn) : recordsNone()}</div></div>
    </div>`;
  const row = (label, value, where, more = "") =>
    `<tr><td>${label}</td><td>${value}${where ? `<div class="run-records-where">${where}</div>` : ""}${more}</td></tr>`;
  let table;
  if (!r) {
    table = `<p>${recordsNone("Not recorded: this run has no event log")}</p>`;
  } else {
    const hit = r.largestHit;
    const en = r.energyInTurn;
    const over = r.mostOverkill;
    table = `<table class="run-records-table"><tbody>
      ${row("Most cards played in a turn", r.cardsInTurn ? `<b>${fmtInt(r.cardsInTurn.n)}</b>` : recordsNone(), recordsPlace(r.cardsInTurn))}
      ${row("Peak damage in a turn", r.damageInTurn ? `<b>${fmtInt(r.damageInTurn.n)}</b>` : recordsNone(), recordsPlace(r.damageInTurn), parts)}
      ${row("Largest single card hit, overkill included", hit ? `<b>${fmtInt(hit.n)}</b> ${escapeHtml(fmtCardLabel(hit.card))}` : recordsNone(),
            hit ? `${hit.overkill ? `${fmtInt(hit.dealt)} dealt + ${fmtInt(hit.overkill)} overkill, ` : ""}${recordsOn(hit)}` : "")}
      ${row("Most overkill on a single hit", over ? `<b>${fmtInt(over.n)}</b> ${escapeHtml(fmtCardLabel(over.card))}`
              : r.overkillTotal != null ? `<b>0</b>` : recordsNone(),
            over ? recordsOn(over) : "")}
      ${row(partial ? "Overkill, recorded turns" : "Overkill, whole run", r.overkillTotal != null ? `<b>${fmtInt(r.overkillTotal)}</b>` : recordsNone())}
      ${row("Peak Block in a turn", r.blockInTurn ? `<b>${fmtInt(r.blockInTurn.n)}</b>` : recordsNone(), recordsPlace(r.blockInTurn))}
      ${row(partial ? "Block gained, recorded turns" : "Block gained, whole run", r.blockTotal != null ? `<b>${fmtInt(r.blockTotal)}</b>` : recordsNone())}
      ${row("Highest energy in a single turn", en ? `<b>${fmtInt(en.n)}</b>` : recordsNone(),
            en ? `${en.start} opened the turn + ${en.fromCards} gained from cards, ${recordsPlace(en)}` : "")}
    </tbody></table>`;
  }
  let badges;
  if (entry.badges == null) badges = `<p>${recordsNone()}</p>`;
  else if (!entry.badges.length) badges = `<p>${recordsNone("No badges earned this run")}</p>`;
  else badges = `<div class="run-records-badges">${entry.badges.map(b => {
    const info = catalog[b.id]?.[b.rarity];
    if (!info) return "";
    return `
      <div class="run-records-badge">
        <img src="/ui_icons/badges/${escapeHtml(b.id.toLowerCase())}_${escapeHtml(b.rarity)}.png" alt="" width="44" height="44">
        <div><strong>${escapeHtml(info.title || b.id)}</strong><small>${recordsBadgeText(info.desc)}</small></div>
      </div>`;
  }).join("")}</div>`;
  const note = partial ? `<p class="chart-caption">Some fights weren't fully recorded, so these numbers may be too low.</p>` : "";
  return `<section class="run-records chart-box" aria-label="Run records">
    <div class="run-records-head"><h2>Run records</h2></div>
    <div class="run-records-grid">
      <div>${note}${peaks}<h3>${partial ? "Largest recorded" : "Largest of the run"}</h3>${table}</div>
      <div><h3>Win badges, as the game awarded them</h3>${badges}</div>
    </div></section>`;
}

// The run's own, or (local preview) one exported from this machine's files.
function recordsEntry(run) {
  return (run.records || run.badges != null) ? { records: run.records || null, badges: run.badges ?? null }
    : DATA.runRecords?.runs?.[run.ts];
}

function renderRunRecords(run) {
  const host = document.getElementById("detail-records");
  if (!host) return;
  const entry = recordsEntry(run);
  if (!entry) { host.innerHTML = ""; return; }
  if (!document.getElementById("run-records-style")) {
    const style = document.createElement("style");
    style.id = "run-records-style";
    style.textContent = RECORDS_STYLE;
    document.head.appendChild(style);
  }
  host.innerHTML = recordsPanelHtml(entry, recordsPartial(run), run.char === "NECROBINDER" ? "Osty" : "pet");
}
