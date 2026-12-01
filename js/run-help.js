// Suggestions asked for during a run: each card pick and map move where the player clicked the
// mod's hot sauce bottle. The mod sends them with the run ("slay_my_stats_mod"."help") and the
// parser keeps them as run.help (run.py, _help_used): the floor, everything on offer, what the mod
// suggested, what was taken, and whether that followed a suggestion.
//
// This is a count of help asked for, not a score. Card picks and map moves are tallied apart. A
// run without run.help shows nothing: an older mod, a run uploaded from files, or no clicks.

const HELP_STYLE = `
.run-help { margin: 1.25rem 0; }
.run-help h2 { margin: 0 0 0.75rem; }
.run-help-counts { display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-bottom: 1rem; max-width: 34rem; }
.run-help-count { background: var(--panel-2); border: 1px solid var(--hairline); border-radius: 8px; padding: 0.7rem 0.9rem; }
.run-help-count b { display: block; font-size: 1.9rem; line-height: 1.1; color: var(--gold); font-family: var(--font-head); }
.run-help-count span, .run-help-count small { font-size: var(--fs-sm); color: var(--text-dim); }
.run-help-count small { display: block; }
.run-help-scroll { overflow-x: auto; }
.run-help-table { width: 100%; border-collapse: collapse; }
.run-help-table th { text-align: left; font-size: var(--fs-sm); color: var(--text-dim); font-weight: 600; padding: 0.3rem 0.4rem; }
.run-help-table td { padding: 0.45rem 0.4rem; border-top: 1px solid var(--hairline); vertical-align: top; }
.run-help-table td:first-child { white-space: nowrap; }
.run-help-suggested { color: var(--win); font-weight: 600; }
.run-help-yes { color: var(--win); }
.run-help-no { color: var(--text-dim); }
.run-help-none { color: var(--text-faint); font-style: italic; }
`;

const HELP_KINDS = [["card", "Card picks"], ["map", "Map moves"]];

function helpTally(entries, kind) {
  const rows = entries.filter(e => e.kind === kind);
  const judged = rows.filter(e => e.followed != null);
  return { asked: rows.length, judged: judged.length, followed: judged.filter(e => e.followed).length };
}

// What a map option is called: its node type from the act's map, and its column when another
// option on the same screen has the same type.
function helpMapNames(run, entry) {
  const nodes = (run.maps || []).find(m => m.act === entry.act)?.nodes || [];
  const type = ([r, c]) => MAP_TYPE_NAMES[nodes.find(n => n[0] === r && n[1] === c)?.[2]] || "Node";
  const types = entry.options.map(type);
  return at => {
    const name = type(at);
    return types.filter(t => t === name).length > 1 ? `${name} (column ${at[1] + 1})` : name;
  };
}

function helpRowHtml(run, entry) {
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const suggested = o => entry.suggested.some(s => same(s, o));
  let options, name;
  if (entry.kind === "card") {
    name = id => id === "SKIP" ? "Skip" : fmtCardLabel(id);
    options = entry.options.map(o => ({ key: o.id, label: name(o.id) + (o.upgrade ? "+" + (o.upgrade > 1 ? o.upgrade : "") : "") }));
    if (suggested("SKIP")) options.push({ key: "SKIP", label: "Skip" });
  } else {
    name = helpMapNames(run, entry);
    options = entry.options.map(o => ({ key: o, label: name(o) }));
  }
  const offer = options.map(o => suggested(o.key)
    ? `<span class="run-help-suggested" title="Suggested">${escapeHtml(o.label)}</span>` : escapeHtml(o.label)).join(", ");
  const taken = entry.taken == null ? `<span class="run-help-none">Not recorded</span>` : escapeHtml(name(entry.taken));
  const followed = entry.followed == null
    ? `<span class="run-help-none">${entry.suggested.length ? "" : "Nothing suggested"}</span>`
    : entry.followed ? `<span class="run-help-yes">Followed</span>` : `<span class="run-help-no">Went another way</span>`;
  return `<tr><td>Floor ${entry.floor}</td><td>${entry.kind === "card" ? "Card pick" : "Map move"}</td>
    <td>${offer}</td><td>${taken}</td><td>${followed}</td></tr>`;
}

function helpPanelHtml(run) {
  const entries = run.help;
  const counts = HELP_KINDS.map(([kind, label]) => {
    const t = helpTally(entries, kind);
    return `<div class="run-help-count"><span>${label}</span><b>${t.asked}</b>
      <small>${t.judged ? `followed ${t.followed} of ${t.judged}` : "&nbsp;"}</small></div>`;
  }).join("");
  return `<section class="run-help chart-box" aria-label="Suggestions asked for">
    <h2>Suggestions asked for</h2>
    <div class="run-help-counts">${counts}</div>
    <div class="run-help-scroll"><table class="run-help-table">
      <thead><tr><th>Where</th><th>For</th><th>On offer (suggested in green)</th><th>Taken</th><th></th></tr></thead>
      <tbody>${entries.map(e => helpRowHtml(run, e)).join("")}</tbody>
    </table></div></section>`;
}

function renderRunHelp(run) {
  const host = document.getElementById("detail-help");
  if (!host) return;
  if (!run.help?.length) { host.innerHTML = ""; return; }
  if (!document.getElementById("run-help-style")) {
    const style = document.createElement("style");
    style.id = "run-help-style";
    style.textContent = HELP_STYLE;
    document.head.appendChild(style);
  }
  host.innerHTML = helpPanelHtml(run);
}
