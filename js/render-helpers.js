// -------------------------------------------------------------------------
// Rendering helpers
// -------------------------------------------------------------------------

// Keyboard parity for mouse-only controls: several interactive elements in
// this dashboard are divs/spans/ths/rows bound with click handlers only.
// Native buttons already fire on Enter/Space, so route those keys to click
// for the ones we make focusable with tabindex.
function bindEnterSpace(el) {
  el.addEventListener("keydown", e => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      el.click();
    }
  });
}

function renderCards(grand) {
  const items = [
    { label: "Time played", detail: grand.runs ? `Median ${grand.median_min}m` : "",
      value: grand.runs ? fmtHrsMin(grand.total_min) : "—" },
    { label: "Gold gained", detail: grand.runs ? `Median ${fmtInt(grand.median_gold)}` : "",
      value: grand.runs ? fmtInt(grand.total_gold) : "—" },
    { label: "Elites defeated", value: grand.runs ? fmtInt(grand.total_elites_defeated) : "—" },
    { label: "Bosses defeated", value: grand.runs ? fmtInt(grand.total_bosses_defeated) : "—" },
  ];
  // `label` is what the stat is, then the value. `detail`, the figure behind
  // the value, is its tooltip, so nothing sits between a stat's name and its
  // number.
  const itemCard = ({ label, detail, value }) =>
    `<div class="card">
      <div class="label"><b class="name">${label}</b></div>
      <div class="value"${detail ? ` data-tip="${detail}" tabindex="0"` : ""}>${value}</div>
    </div>`;
  document.getElementById("summary-cards").innerHTML = items.map(itemCard).join("");
}

function renderPersonalBests() {
  const chars = DATA.characters;
  const allRuns = [...filterRuns()].sort((a, b) => a.ts - b.ts);

  const fresh = () => ({ gamesPlayed: 0, finalBossDeaths: 0, act1BossDeaths: 0, act2BossDeaths: 0, eliteDeaths: 0, currentStreak: 0, longestStreak: 0, _streak: 0, fastestWin: null, fewestElites: null, mostElitesWin: null, mostCards: null, fewestCards: null, mostRelics: null, fewestRelics: null, mostMaxHp: null, fewestMaxHp: null, mostFinalBossTurns: null, fewestFinalBossTurns: null, tiers: {},
    // Every winning run's figure, for the medians the table shows before its ranges.
    won: { elites: [], cards: [], relics: [], maxHp: [], bossTurns: [] } });
  const bests = {};
  chars.forEach(char => { bests[char] = fresh(); });
  // The Total column is the same tally over every run, so its streaks run
  // across characters in play order and its ranges span all of them.
  const total = fresh();

  const tallyTier = (b, key, run) => {
    const tier = b.tiers[key] ||= { runs: 0, wins: 0, solo: { runs: 0, wins: 0 }, multi: { runs: 0, wins: 0 } };
    tier.runs++;
    if (run.won) tier.wins++;
    const side = tier[run.mp ? "multi" : "solo"];
    side.runs++;
    if (run.won) side.wins++;
  };
  const tally = (b, run) => {
    b.gamesPlayed++;
    tallyTier(b, "all", run);
    // Dread has its own tier and stays out of A8+.
    tallyTier(b, run.mode === "dread" ? "dread" : ascColumnKey(run.asc), run);
    // An act's boss death: its last boss fight there was lost.
    ["act1BossDeaths", "act2BossDeaths", "finalBossDeaths"].forEach((key, i) => {
      const last = bossFightsInAct(run, i + 1).at(-1);
      if (last && !last.won) b[key]++;
    });
    const finalBoss = bossFightsInAct(run, 3).at(-1) || null;
    // The last fight in the list is the one the run ended on, so its type and
    // won flag are what the player actually died to.
    const lastFight = (run.fights || []).slice(-1)[0];
    if (lastFight && lastFight.type === "elite" && !lastFight.won) b.eliteDeaths++;
    // Plain counts above keep an assisted run; records and streaks below leave it out (it stays on the
    // profile but earns no personal best, and neither extends nor breaks a win streak).
    if (runIsAssisted(run)) return;
    // Every "best" below is { value, ts } rather than a bare number, so the
    // card can link straight to the specific run that produced it — see
    // statLink below, which opens the run and widens any filters hiding it.
    if (run.won && finalBoss && finalBoss.won && finalBoss.turns != null) {
      if (b.mostFinalBossTurns === null || finalBoss.turns > b.mostFinalBossTurns.value) b.mostFinalBossTurns = { value: finalBoss.turns, ts: run.ts };
      if (b.fewestFinalBossTurns === null || finalBoss.turns < b.fewestFinalBossTurns.value) b.fewestFinalBossTurns = { value: finalBoss.turns, ts: run.ts };
      b.won.bossTurns.push(finalBoss.turns);
    }
    if (run.won) {
      b._streak++;
      if (b._streak > b.longestStreak) b.longestStreak = b._streak;
    } else {
      b._streak = 0;
    }
    if (run.won && run.mins != null && (b.fastestWin === null || run.mins < b.fastestWin.value))
      b.fastestWin = { value: run.mins, ts: run.ts };
    if (run.won && run.timeline && run.timeline.length) {
      const finalMaxHp = run.timeline[run.timeline.length - 1].maxHp;
      if (finalMaxHp != null) {
        if (b.mostMaxHp === null || finalMaxHp > b.mostMaxHp.value) b.mostMaxHp = { value: finalMaxHp, ts: run.ts };
        if (b.fewestMaxHp === null || finalMaxHp < b.fewestMaxHp.value) b.fewestMaxHp = { value: finalMaxHp, ts: run.ts };
        b.won.maxHp.push(finalMaxHp);
      }
    }
    const elites = (run.fights || []).filter(f => f.type === "elite" && f.won).length;
    if (run.won) {
      if (b.fewestElites === null || elites < b.fewestElites.value) b.fewestElites = { value: elites, ts: run.ts };
      if (b.mostElitesWin === null || elites > b.mostElitesWin.value) b.mostElitesWin = { value: elites, ts: run.ts };
      b.won.elites.push(elites);
      if (run.cards != null) {
        if (b.mostCards === null || run.cards > b.mostCards.value) b.mostCards = { value: run.cards, ts: run.ts };
        if (b.fewestCards === null || run.cards < b.fewestCards.value) b.fewestCards = { value: run.cards, ts: run.ts };
        b.won.cards.push(run.cards);
      }
      if (run.relics != null) {
        if (b.mostRelics === null || run.relics > b.mostRelics.value) b.mostRelics = { value: run.relics, ts: run.ts };
        if (b.fewestRelics === null || run.relics < b.fewestRelics.value) b.fewestRelics = { value: run.relics, ts: run.ts };
        b.won.relics.push(run.relics);
      }
    }
  };
  allRuns.forEach(run => {
    if (!bests[run.char]) return;
    tally(bests[run.char], run);
    tally(total, run);
  });
  [...chars.map(char => bests[char]), total].forEach(b => { b.currentStreak = b._streak; });


  // One table: a row per stat, a column per character (every one, played or not), so the
  // same stat reads straight across the characters.
  const shown = chars;
  // A column per character, then the total when there's more than one. The
  // header is the character's head and name; a phone keeps the head.
  const cols = shown.map(char => ({ name: fmtCharName(char), color: charColor(char), text: charTextColor(char), b: bests[char], icon: charIconUrl(char) }));
  if (shown.length > 1) cols.push({ name: "Total", color: "var(--text)", bar: "#c8c4dc", b: total, total: true });

  // A value that links to the specific run that produced it (best is
  // { value, ts } or null — see the tracking above).
  const link = (best, fmt = v => v) => best
    ? `<span class="pb-stat-link" data-ts="${best.ts}" data-tip="Jump to this run">${fmt(best.value)}</span>`
    : "—";
  // Fewest–most in one cell; each end still links to its own run.
  const range = (lo, hi, fmt) => !lo || !hi ? "—"
    : lo.value === hi.value ? link(lo, fmt)
    : `${link(lo, fmt)}<span class="pb-sep">–</span>${link(hi, fmt)}`;
  // A winning-runs stat: a desktop reads its fewest–most; a phone, short of room, shows the
  // median and pops the fewest and most runs out on a tap.
  const medRange = (vals, lo, hi) => !vals.length ? "—"
    : `<span class="pb-rng">${range(lo, hi)}</span><button type="button" class="pb-med pb-pop-trigger" aria-haspopup="dialog" aria-expanded="false">${Math.round(median(vals))}</button>`;
  // One figure per cell: a share of runs, the counts behind it on hover.
  const pct = (n, d) => !d ? "—"
    : `<span data-tip="${fmtInt(n)} of ${fmtInt(d)} run${d !== 1 ? "s" : ""}">${fmtWinPct(n, d)}</span>`;
  // A tier's combined win rate and record, then a line per mode (Solo, Multi) with its own
  // percentage and record, each followed by its own thin bar in the character's colour; Multi's
  // is banded as on the home page. A mode with no runs is left out (Solo too, when only Multi has
  // runs); the headline stays. A phone shows the headline over one solid bar at that win rate.
  const bothKinds = total.tiers.all?.solo.runs && total.tiers.all?.multi.runs;
  const bar = (t, c, cls = "") => `<span class="pb-bar${cls}"><i style="width:${t.runs ? Math.round(t.wins / t.runs * 100) : 0}%;background-color:${c.bar || c.color}"></i></span>`;
  const runsOf = t => !t.runs ? "no runs" : `${fmtInt(t.wins)} of ${fmtInt(t.runs)} run${t.runs !== 1 ? "s" : ""} (${fmtWinPct(t.wins, t.runs)})`;
  const record = t => fmtRecord(t.wins, t.runs - t.wins);
  const tierBar = (t, c) => {
    if (!t) return "—";
    const rate = bothKinds
      ? `<span data-tip="Solo: ${runsOf(t.solo)}\nMulti: ${runsOf(t.multi)}">${fmtWinPct(t.wins, t.runs)}</span>`
      : pct(t.wins, t.runs);
    const showSolo = t.solo.runs || !t.multi.runs;
    const mode = (name, m, cls = "") => `<div class="pb-win-modes"><span>${name} ${fmtWinPct(m.wins, m.runs)} ${record(m)}</span></div>${bar(m, c, cls)}`;
    return `<div class="pb-win-desktop"><div class="pb-win-line"><strong style="color:${c.text || c.color}">${rate}</strong><span>${record(t)}</span></div>
      ${showSolo ? mode("Solo", t.solo) : ""}${t.multi.runs ? mode("Multi", t.multi, " pb-bar-multi") : ""}</div>
      <button type="button" class="pb-win-tap pb-pop-trigger" style="color:${c.text || c.color}" aria-haspopup="dialog" aria-expanded="false"
        data-record="${record(t)}" data-solo="${record(t.solo)}" data-multi="${record(t.multi)}">
        <strong>${fmtWinPct(t.wins, t.runs)}</strong>${bar(t, c)}</button>`;
  };

  // [label, cell, row class]
  const rows = [
    [`All<span class="pb-wide-only"> ascensions</span>`, (b, c) => tierBar(b.tiers.all, c), "pb-tier pb-win-total"],
    // The ascension tiers the other tables split by (ascColumns).
    ...(currentPage === "overview" ? ASC_RANGES : ascColumns())
      .map(col => [col.label, (b, c) => tierBar(b.tiers[col.key], c), "pb-tier"]),
    ...(total.tiers.dread ? [[ascHtml(DREAD_ASC, "detail-run-dread", true), (b, c) => tierBar(b.tiers.dread, c), "pb-tier pb-tier-dread"]] : []),
    ["Runs",              b => b.gamesPlayed, "pb-start"],
    ["Act 1 boss deaths", b => pct(b.act1BossDeaths, b.gamesPlayed)],
    ["Act 2 boss deaths", b => pct(b.act2BossDeaths, b.gamesPlayed)],
    ["Final boss deaths", b => pct(b.finalBossDeaths, b.gamesPlayed)],
    ["Elite deaths",      b => pct(b.eliteDeaths, b.gamesPlayed)],
    ["Current win streak", b => b.currentStreak, "pb-start"],
    ["Best win streak",   b => b.longestStreak],
    ["Fastest win",       b => link(b.fastestWin, fmtHrsMin), "pb-time"],
    ["Most max HP",       b => link(b.mostMaxHp)],
    ["Least max HP",      b => link(b.fewestMaxHp)],
    ["Most relics",       b => link(b.mostRelics)],
    ["Smallest deck",     b => link(b.fewestCards)],
    `Winning runs<span class="pb-phone-only">, median</span>`,
    ["Elites",            b => medRange(b.won.elites, b.fewestElites, b.mostElitesWin), ],
    ["Cards",             b => medRange(b.won.cards, b.fewestCards, b.mostCards), ],
    ["Relics",            b => medRange(b.won.relics, b.fewestRelics, b.mostRelics), ],
    ["Max HP",            b => medRange(b.won.maxHp, b.fewestMaxHp, b.mostMaxHp), ],
    ["Final boss turns",  b => medRange(b.won.bossTurns, b.fewestFinalBossTurns, b.mostFinalBossTurns), ],
  ];

  document.getElementById("personal-bests-cards").innerHTML = !shown.length ? "" :
    `<table class="pb-table">
      <thead><tr><th></th>${cols.map(c =>
        `<th${c.total ? ` class="pb-total"` : ""} style="color:${c.text || c.color};--c:${c.color}">${c.icon
          ? `<img class="pb-char-icon" src="${c.icon}" alt="${c.name}" data-tip="${c.name}"><span class="pb-char-name char-label">${c.name}</span>`
          : c.name}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(r => typeof r === "string"
        ? `<tr class="pb-group"><th colspan="${cols.length + 1}">${r}</th></tr>`
        : `<tr${r[2] ? ` class="${r[2]}"` : ""}><th>${r[0]}</th>${cols.map(c => `<td${c.total ? ` class="pb-total"` : ""} data-col="${c.name}">${r[1](c.b, c)}</td>`).join("")}</tr>`).join("")}
      </tbody>
    </table>`;

  // On a phone, tapping a win rate or median opens the details for that cell.
  const box = document.getElementById("personal-bests-cards");
  const pop = document.createElement("div");
  pop.className = "pb-pop";
  pop.setAttribute("role", "dialog");
  pop.tabIndex = -1;
  pop.hidden = true;
  box.appendChild(pop);
  const openTrigger = () => box.querySelector(".pb-pop-trigger[aria-expanded=true]");
  const closePop = () => { pop.hidden = true; openTrigger()?.setAttribute("aria-expanded", "false"); };
  const popRow = (name, value) => `<div class="pb-pop-row"><span>${name}</span><b>${value}</b></div>`;
  box.querySelectorAll(".pb-pop-trigger").forEach(btn => btn.addEventListener("click", e => {
    e.stopPropagation();
    const wasOpen = btn.getAttribute("aria-expanded") === "true";
    closePop();
    if (wasOpen) return;
    const td = btn.closest("td");
    const label = `${td.dataset.col} · ${td.parentElement.querySelector("th").textContent}`;
    pop.setAttribute("aria-label", label);
    pop.innerHTML = `<div class="pb-pop-title">${label}</div>`;
    if (btn.dataset.record) {
      pop.innerHTML += popRow("Total", btn.dataset.record) + popRow("Solo", btn.dataset.solo) + popRow("Multi", btn.dataset.multi);
    } else {
      const [lo, hi] = td.querySelectorAll(".pb-rng .pb-stat-link");
      pop.innerHTML += popRow("Median", btn.textContent)
        + `<div class="pb-pop-row"><span>Fewest</span>${lo.outerHTML}</div>`
        + `<div class="pb-pop-row"><span>Most</span>${(hi || lo).outerHTML}</div>`;
    }
    pop.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    // Below the cell, above it when the window ends below; the pop-over sits in the (positioned) card box.
    placePopup(pop, td, { sides: ["below", "above"], gap: 4, container: box });
    pop.querySelectorAll(".pb-stat-link").forEach(bindRunLink);
    if (!e.detail) (pop.querySelector(".pb-stat-link") || pop).focus();
  }));
  document.addEventListener("pointerdown", e => {
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".pb-pop-trigger")) closePop();
  });
  box.addEventListener("keydown", e => { if (e.key === "Escape" && !pop.hidden) { const btn = openTrigger(); closePop(); btn?.focus(); } });
  function bindRunLink(el) {
    el.setAttribute("role", "link");
    el.setAttribute("tabindex", "0");
    el.addEventListener("click", () => {
      const ts = +el.dataset.ts;
      if (!DATA.runsData.find(r => r.ts === ts)) return;
      openRunLink(ts);
    });
    bindEnterSpace(el);
  }
  box.querySelectorAll(".pb-stat-link").forEach(bindRunLink);
}

// Ascension Tracker: per character, how far the climb to A10 has got, once for
// solo runs and once for multiplayer.
//
// Reads every run, not the filtered set: it is a record of what has been
// reached, and it has its own solo / multiplayer split. Only standard runs
// count. A daily or custom run sets its own ascension (a daily can be A8 for a
// character whose climb is at A2), so it says nothing about the climb.
//
// One pip per ascension, A1 to A10, so every step of the climb shows. (Pips
// for only the big difficulty jumps, A1 / A8 / A9 / A10, left a character on
// one pip all the way from A1 to its A8 win.) A pip lights on a WON run at
// that ascension or above: ascensions unlock in order, so an A10 win means
// the earlier ones were beaten too. The rung they're on now is outlined.
const ASC_TRACKER_MAX = 10;
const ASC_TRACKER_LEVELS = Array.from({ length: ASC_TRACKER_MAX }, (_, i) => i + 1);
const ASC_TRACKER_MODES = [
  { label: "Solo",        test: run => !run.mp },
  { label: "Multiplayer", test: run => !!run.mp },
];

// { highestWin: {value, ts} | null, top, topWins, topLosses } for one
// character in one mode, or null with no runs. highestWin is the first run
// that won at the highest ascension won; top is the highest ascension played.
function aggregateAscTracker(runs) {
  if (!runs.length) return null;
  let highestWin = null;
  runs.forEach(run => {
    if (run.won && (highestWin === null || run.asc > highestWin.value)) highestWin = { value: run.asc, ts: run.ts };
  });
  const top = Math.max(...runs.map(run => run.asc));
  const atTop = runs.filter(run => run.asc === top);
  const topWins = atTop.filter(run => run.won).length;
  return { highestWin, top, topFirstTs: Math.min(...atTop.map(run => run.ts)), topWins, topLosses: atTop.length - topWins };
}

// Win streaks over runs in play order: { best, current, wins, runs }. A loss
// resets, as the game's own Dread count does. (The game also keeps a rotating-character
// streak apart, but a run file doesn't say which runs were on it.)
function winStreaks(runs) {
  let best = 0, current = 0, wins = 0;
  runs.forEach(run => {
    if (run.won) { wins++; current++; best = Math.max(best, current); }
    else current = 0;
  });
  return { best, current, wins, runs: runs.length };
}

// Phones show each tracker card as one row: the characters whose card is open, kept so a redraw leaves them open.
const ascOpenCards = new Set();

// Run readings by character: which rows to show. Kept here so a filter change, which rebuilds the box, keeps the choice.
let readingsView = "both";
function readingsShowHtml() {
  const views = [["own", "You"], ["pool", "All players"], ["both", "Both"]];
  return `<div class="filter-group asc-readings-show" role="group" aria-label="Show"><span class="filter-label">Show</span>${views.map(([key, label]) =>
    `<button type="button" class="toggle-btn${key === readingsView ? " active" : ""}" aria-pressed="${key === readingsView}" data-readings-view="${key}">${label}</button>`).join("")}</div>`;
}

function renderAscTracker() {
  const fmtDate = ts => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  const maxAsc = ASC_TRACKER_MAX;
  const standard = DATA.runsData
    .filter(run => (run.mode || "standard") === "standard" && run.asc != null)
    .sort((a, b) => a.ts - b.ts);

  const dread = DATA.runsData.filter(run => run.mode === "dread").sort((a, b) => a.ts - b.ts);
  // As in the personal bests, an assisted run stays in the records but neither extends nor breaks a streak.
  const streaksOf = runs => winStreaks(runs.filter(run => !runIsAssisted(run)));
  // An observed Dread run establishes access even if older runs are missing.
  // Otherwise infer it from recorded A10 wins across the core character roster.
  const coreChars = DATA.characters;
  const dreadReached = dread.length > 0 || (coreChars.length > 0 && coreChars.every(char =>
    standard.some(run => run.char === char && run.won && run.asc >= maxAsc)));

  const block = (char, color, mode) => {
    // A phone's row has room for "Multi" only.
    const label = mode.label === "Multiplayer" ? `Multi<span class="asc-label-rest">player</span>` : mode.label;
    const textColor = charTextColor(char);
    const t = aggregateAscTracker(standard.filter(run => run.char === char && mode.test(run)));
    const won = t && t.highestWin ? t.highestWin.value : -1;
    // Past A10 sits Dread: the game's top-bar gem, lit by a Dread win and carrying the
    // best Dread win streak the way the game's top bar carries the current one.
    const dreadRuns = dread.filter(run => run.char === char && mode.test(run));
    const d = winStreaks(dreadRuns), streak = streaksOf(dreadRuns);
    const gemTip = !d.runs ? "Dread · no runs yet"
      : `Dread · ${fmtRecord(d.wins, d.runs - d.wins)}\nBest win streak ${streak.best} · current ${streak.current}`;
    const gem = `<span class="asc-dread${d.wins ? " asc-dread-won" : ""}" data-tip="${gemTip}">${streak.best ? `<b>${streak.best}</b>` : ""}</span>`;
    const recordHtml = (wins, losses) => `<span class="asc-record-win">${fmtInt(wins)}W</span><span class="asc-record-separator"> / </span><span class="asc-record-loss">${fmtInt(losses)}L</span>`;
    const dreadStatus = d.runs ? recordHtml(d.wins, d.runs - d.wins)
      : dreadReached ? "not attempted" : "not yet reached";
    const firstDreadWin = dreadRuns.find(run => run.won);
    const dreadDates = d.runs ? `First attempted ${fmtDate(dreadRuns[0].ts)}${firstDreadWin ? `\nFirst won ${fmtDate(firstDreadWin.ts)}` : ""}` : "";
    const dreadRecord = `<div class="asc-now"${dreadDates ? ` tabindex="0" data-tip="${dreadDates}"` : ""}><span class="asc-current">${dreadLabelHtml("full", "detail-run-dread")}:</span> ${dreadStatus}</div>`;
    const pips = ASC_TRACKER_LEVELS.map(level => {
      return `<span class="asc-pip" data-tip="A${level}" style="--rung:${level}${won >= level ? `;background:${color}` : ""}"></span>`;
    }).join("") + gem;
    if (!t) {
      return `<div class="asc-mode">
        <div class="asc-mode-label">${label}</div>
        <div class="asc-big asc-none">—</div>
        <div class="asc-sub asc-sub-none">No runs</div>
        <div class="asc-pips">${pips}</div>
        <div class="asc-now">No runs yet</div>
        ${dreadRecord}
        <button type="button" class="asc-milestone-open" data-char-index="${DATA.characters.indexOf(char)}" data-mode="${mode.label}">View milestones</button>
      </div>`;
    }
    const record = recordHtml(t.topWins, t.topLosses);
    const big = t.highestWin
      ? `<span class="pb-stat-link" data-ts="${t.highestWin.ts}" data-tip="Jump to this run" style="cursor:pointer">A${won}</span>`
      : "—";
    const topDates = `First attempted ${fmtDate(t.topFirstTs)}` +
      (t.highestWin && t.highestWin.value === t.top ? `\nFirst won ${fmtDate(t.highestWin.ts)}` : "");
    const now = `<span class="asc-current">A${t.top}:</span> ${record}`;
    return `<div class="asc-mode">
      <div class="asc-mode-label">${label}</div>
      <div class="asc-big${t.highestWin ? "" : " asc-none"}" style="color:${textColor}">${big}</div>
      <div class="asc-sub${t.highestWin ? "" : " asc-sub-none"}">${t.highestWin ? `Highest ascension won · ${fmtDate(t.highestWin.ts)}` : "No wins yet"}</div>
      <div class="asc-pips">${pips}</div>
      <div class="asc-now" tabindex="0" data-tip="${topDates}">${now}</div>
      ${dreadRecord}
      <button type="button" class="asc-milestone-open" data-char-index="${DATA.characters.indexOf(char)}" data-mode="${mode.label}">View milestones</button>
    </div>`;
  };

  const milestones = (char, mode) => {
    const runs = standard.filter(run => run.char === char && mode.test(run));
    const dr = dread.filter(run => run.char === char && mode.test(run));
    const groups = [...new Set(runs.map(run => run.asc))].sort((a, b) => a - b)
      .map(asc => [`A${asc}`, runs.filter(run => run.asc === asc)]);
    // Dread's header is the word plus the gem; the gem's alt is empty so a screen reader hears it once.
    if (dr.length) groups.push([dreadLabelHtml("full", "detail-run-dread"), dr]);
    const rows = groups.map(([difficulty, attempts]) => {
      const first = attempts[0], win = attempts.find(run => run.won), record = winStreaks(attempts);
      const calendarDay = ts => { const d = new Date(ts * 1000); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()); };
      const days = win ? Math.round((calendarDay(win.ts) - calendarDay(first.ts)) / 86400000) + 1 : 0;
      // Days alone hide how often they tried: runs up to and including the first win go beside them.
      const tries = win ? attempts.indexOf(win) + 1 : 0;
      const toWin = win ? `${tries} ${tries === 1 ? "run" : "runs"}<br>${days} ${days === 1 ? "day" : "days"}` : "—";
      return `<tr><th scope="row">${difficulty}</th><td class="asc-ms-date">${fmtDate(first.ts)}</td><td class="asc-ms-date">${win ? fmtDate(win.ts) : "—"}</td><td class="asc-ms-tries">${toWin}</td><td><span class="asc-record-win">${record.wins}W</span> / <span class="asc-record-loss">${record.runs - record.wins}L</span></td><td>${streaksOf(attempts).best}</td></tr>`;
    }).join("");
    return rows ? `<p class="asc-dialog-note">Days count calendar dates inclusively.</p><div class="asc-milestone-scroll"><table><thead><tr><th>Difficulty</th><th>First attempt</th><th>First win</th><th>To first win</th><th>W/L</th><th>Best streak</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<p>No runs yet.</p>`;
  };

  // Beside the title: how many characters have an A10 win in each mode.
  const a10 = standard.filter(run => run.won && run.asc >= maxAsc);
  const total = DATA.characters.length;
  // Then the same for Dread, and the back-to-back counts: a single win is the first
  // goal, a streak (any characters, a loss resets) the rarer one after it. A10
  // streaks count the standard runs at A10 or above, in play order.
  const charsWon = (runs, mode) => new Set(runs.filter(run => run.won && mode.test(run)).map(run => run.char)).size;
  const modeName = mode => mode.label.toLowerCase();
  const statsHtml = (cls, html) => `<div${cls ? ` class="${cls}"` : ""}>${html}</div>`;
  // The word sits beside the gem, so the gem's alt is empty and a screen reader hears it once.
  const dreadLabel = dreadLabelHtml("full", "detail-run-dread");
  // Two groups, A10 (gold edge) and Dread (teal edge), each with its character counts first.
  document.getElementById("asc-tracker-stats").innerHTML =
    `<div class="asc-group">` +
    ASC_TRACKER_MODES.map(mode => statsHtml("", `<b>${charsWon(a10, mode)} / ${total}</b>A${maxAsc} ${modeName(mode)}`)).join("") +
    ASC_TRACKER_MODES.map(mode => statsHtml("", `<b>${streaksOf(standard.filter(run => run.asc >= maxAsc && mode.test(run))).best}</b>A${maxAsc} ${modeName(mode)} streak`)).join("") +
    `</div><div class="asc-group asc-group-dread">` +
    ASC_TRACKER_MODES.map(mode => statsHtml("asc-stat-dread", `<b>${charsWon(dread, mode)} / ${total}</b>${dreadLabel} ${modeName(mode)}`)).join("") +
    ASC_TRACKER_MODES.map(mode => statsHtml("asc-stat-dread", `<b>${streaksOf(dread.filter(mode.test)).best}</b>${dreadLabel} ${modeName(mode)} streak`)).join("") +
    `</div>`;

  const el = document.getElementById("asc-tracker-cards");
  el.innerHTML = DATA.characters.map((char, i) => {
    const color = charColor(char);
    // Headed by the character-select portrait; the small head if there's none.
    const portrait = (DATA.charIcons || {})[char]?.select;
    const open = ascOpenCards.has(char);
    return `<div class="asc-card${open ? " asc-open" : ""}" style="--c:${color}">
      ${portrait
        ? `<div class="asc-char"><img class="asc-portrait" src="${portrait}" alt=""><div class="asc-name" id="asc-name-${i}">${charLabelHtml(char, true, false)}</div></div>`
        : `<div class="asc-name" id="asc-name-${i}">${charLabelHtml(char, true)}</div>`}
      <button type="button" class="asc-toggle" data-char-index="${i}" aria-expanded="${open}" aria-labelledby="asc-name-${i}"></button>
      ${ASC_TRACKER_MODES.map(mode => block(char, color, mode)).join("")}
    </div>`;
  }).join("");

  el.querySelectorAll(".asc-card.asc-open").forEach(holdAscHead);
  // A width change (a turned phone) changes the closed row's height.
  el.ascResize ||= new ResizeObserver(() => requestAnimationFrame(() => el.querySelectorAll(".asc-card.asc-open").forEach(holdAscHead)));
  el.ascResize.observe(el);

  el.querySelectorAll(".asc-toggle").forEach(button => button.addEventListener("click", () => {
    const char = DATA.characters[+button.dataset.charIndex];
    const open = !ascOpenCards.has(char);
    if (open) holdAscHead(button.closest(".asc-card"));
    ascOpenCards[open ? "add" : "delete"](char);
    button.closest(".asc-card").classList.toggle("asc-open", open);
    button.setAttribute("aria-expanded", String(open));
  }));

  el.querySelectorAll(".asc-milestone-open").forEach(button => button.addEventListener("click", () => {
    const mode = ASC_TRACKER_MODES.find(m => m.label === button.dataset.mode);
    const char = DATA.characters[+button.dataset.charIndex];
    const dialog = document.createElement("dialog");
    dialog.className = "asc-milestone-dialog";
    dialog.style.setProperty("--milestone-color", charTextColor(char));
    dialog.setAttribute("aria-labelledby", "asc-milestone-title");
    dialog.innerHTML = `<div class="asc-dialog-head"><h2 id="asc-milestone-title"></h2><button type="button" class="toggle-btn asc-dialog-close">Close</button></div>${milestones(char, mode)}`;
    dialog.querySelector("h2").textContent = `${fmtCharName(char)} · ${mode.label} milestones`;
    document.body.appendChild(dialog);
    dialog.querySelector(".asc-dialog-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => { dialog.remove(); button.focus(); });
    dialog.showModal();
  }));

  // The box is in the Overview markup (run.py), full width under Wins and drafting help.
  const chart = document.getElementById("asc-readings-chart");
  chart.className = "chart-box";
  chart.hidden = !sharedActiveModes.has("standard") && !sharedActiveModes.has("dread");
  closeChartExpand();   // the box is rebuilt below
  chart.innerHTML = `<h2>Run readings by character</h2><p class="chart-caption">Selected runs compared with the shared winning-run baseline. Dread and runs without enough data are unrated.</p><div class="asc-readings-legend"><div class="asc-readings-legend-items"></div></div>${readingsShowHtml()}<div class="asc-readings-chart-rows" data-view="${readingsView}"></div>`;
  addChartExpand(chart.querySelector("h2"), "Run readings by character",
    () => [chart.querySelector(".asc-readings-legend"), chart.querySelector(".asc-readings-show"), chart.querySelector(".asc-readings-chart-rows")], chart.querySelector(".chart-caption"));
  // Run reading constants and keepBarsHtml are initialized later in the bundle on first load.
  const readingTones = { Rough: "behind", Mid: "meeting", Hype: "ahead", OP: "op", Unrated: undefined };
  setTimeout(() => {
    if (!chart.isConnected) return;
    chart.querySelector(".asc-readings-legend-items").innerHTML = Object.entries(readingTones).map(([name, tone]) =>
      `<span class="asc-reading-${name.toLowerCase()}">${keepBarsHtml(tone, 4, name, ` aria-hidden="true"`)}${name === "Unrated" ? "N/A" : name}</span>`).join("");
    if (chart.hidden) return;
    const filtered = overviewRuns();
    chart.querySelector(".asc-readings-chart-rows").innerHTML = DATA.characters.map(char => {
      const runs = filtered.filter(run => run.char === char);
      const counts = { Rough: 0, Mid: 0, Hype: 0, OP: 0, Unrated: 0 };
      runs.forEach(run => { const reading = run.mode === "dread" ? null : runReadingOf(run); counts[!reading ? "Unrated" : reading.op ? "OP" : KEEP_WORDS[reading.verdict]]++; });
      const desc = Object.entries(counts).map(([name, n]) => `${name}: ${n}`).join(", ");
      const bars = Object.entries(counts).map(([name, n]) => n ? `<span class="asc-reading-bar-${name.toLowerCase()}" style="width:${n / runs.length * 100}%" data-tip="${keepTipBars(readingTones[name], 4, name)} ${name}: ${n} of ${runs.length}"></span>` : "").join("");
      const own = `<div class="asc-readings-row"><div class="asc-readings-char"></div><div class="asc-readings-bar" role="img" aria-label="${desc}">${bars}</div><span>${runCount(runs.length)}</span></div>`;
      // Every player's solo runs of this character, in the tuning tiers the selected runs were played in.
      const pool = [0, 0, 0, 0];
      new Set(runs.filter(run => run.mode !== "dread").map(run => keepTier(run.asc))).forEach(level => (DATA.fightDemand?.ratings?.[char]?.[level] || []).forEach((n, i) => { pool[i] += n; }));
      const poolTotal = pool.reduce((a, b) => a + b, 0);
      if (!runs.length || !poolTotal) return own;
      const poolNames = ["Rough", "Mid", "Hype", "OP"];
      const poolDesc = poolNames.map((name, i) => `${name}: ${pool[i]}`).join(", ");
      const poolBars = poolNames.map((name, i) => pool[i] ? `<span class="asc-reading-bar-${name.toLowerCase()}" style="width:${pool[i] / poolTotal * 100}%" data-tip="${keepTipBars(readingTones[name], 4, name)} ${name}: ${pool[i]} of ${poolTotal}"></span>` : "").join("");
      return `<div class="asc-readings-group">${own}<div class="asc-readings-row asc-readings-pool"><div class="asc-readings-who"><span class="who-all">All players</span><span class="who-char"></span></div><div class="asc-readings-bar" role="img" aria-label="All players, ${poolDesc}">${poolBars}</div><span>${runCount(poolTotal)}</span></div></div>`;
    }).join("");
    chart.querySelectorAll(".asc-readings-char").forEach((node, i) => { node.innerHTML = charLabelHtml(DATA.characters[i]); });
    chart.querySelectorAll(".asc-readings-who .who-char").forEach(node => {
      const label = node.closest(".asc-readings-group").querySelector(".asc-readings-char");
      node.innerHTML = label.innerHTML;
    });
    const rowsBox = chart.querySelector(".asc-readings-chart-rows");
    chart.querySelectorAll(".asc-readings-show [data-readings-view]").forEach(button => button.addEventListener("click", () => {
      readingsView = button.dataset.readingsView;
      rowsBox.dataset.view = readingsView;
      chart.querySelectorAll(".asc-readings-show [data-readings-view]").forEach(b => {
        const on = b.dataset.readingsView === readingsView;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", String(on));
      });
    }));
  }, 0);

  el.parentElement.querySelectorAll(".pb-stat-link").forEach(link => {
    link.setAttribute("role", "link");
    link.setAttribute("tabindex", "0");
    link.addEventListener("click", () => openRunLink(+link.dataset.ts));
    bindEnterSpace(link);
  });
}

// Phones: an open tracker row's first line keeps the closed row's height, so the portrait does not move. The
// height is the row button's on a closed copy of the card (no button on a desktop, so nothing is set). A copy,
// because WebKit keeps the open row's styles when the class is only taken off to measure.
function holdAscHead(card) {
  const copy = card.cloneNode(true);
  copy.classList.remove("asc-open");
  copy.style.visibility = "hidden";
  card.after(copy);
  const height = copy.querySelector(".asc-toggle").getBoundingClientRect().height;
  copy.remove();
  if (height) card.style.setProperty("--asc-head", `${height}px`);
}

function charNameCell(char) {
  return `<td class="char-name">${charLabelHtml(char)}</td>`;
}

// Shared win-%-to-color mapping for every pivot-table cell in the dashboard.
// tiers is [highCutoff, midCutoff, lowCutoff] -- pass an override for a cell
// whose scale reads differently (e.g. fightWinCell's individual-fight
// thresholds).
//
// The number is coloured from the SAME cutoffs as the cell's fill, so a cell
// can't contradict itself. It used to colour the text from a second, narrower
// pair ([40, 20]), which left two bands disagreeing: 30-39% painted an amber
// number on a green cell, and 15-19% a red number on an amber one.
function winPctStyle(pct, tiers = [50, 30, 15]) {
  const high = pct >= tiers[0];
  const mid  = pct >= tiers[1];
  const low  = pct >= tiers[2];
  const bg = high ? "rgba(92,186,125,0.28)"
           : mid  ? "rgba(92,186,125,0.14)"
           : low  ? "rgba(232,169,48,0.22)"
           :        "rgba(224,92,92,0.22)";
  const color = (high || mid) ? COLORS.win
              : low           ? "#e8a930"
              :                 COLORS.loss;
  return { bg, color };
}

// One cell of the boss win % table: a run counts by its last boss fight in the
// chosen act (bossFightsInAct). For Act 3 that is the "final boss": on Ascension
// 10, Act 3 has two boss nodes and the second one ends the run. Runs that never
// reached the act's boss are excluded from both numerator and denominator (not
// "not won", just not applicable).
function bossWinCell(bucket, isAll) {
  const cls = "cell" + (isAll ? " all-col" : "");
  if (!bucket || !bucket.reached) return `<td class="${cls} empty">—</td>`;

  const pct = winPctNum(bucket.won, bucket.reached);
  const { bg, color } = winPctStyle(pct);

  // Both numbers behind the percentage (wins and the "reached" denominator)
  // are already shown inline below, so no hover is needed to see them.
  return `<td class="${cls}" style="background:${bg}">
    <div class="pct" style="color:${color}">${pct}%</div>
    <div class="meta">${fmtInt(bucket.won)}W / ${fmtInt(bucket.reached)} run${bucket.reached !== 1 ? "s" : ""}</div>
  </td>`;
}

// Ascension 10 splits Act 3 into two separate boss fights; "10-1" and "10-2"
// are pseudo-ascension columns tracking each stage separately (10-2 is the
// true final boss and matches what the granular "10" column reports).
const A10_STAGE_KEYS = ["10-1", "10-2"];

// Boss encounter IDs by act, for a record whose timeline does not give the act.
const BOSS_ACT_BY_ID = new Map(
  (DATA.encGroups || [])
    .filter(g => /^Act \d/.test(g.label) && g.label.includes("Boss"))
    .flatMap(g => g.ids.map(id => [id, +g.label[4]]))
);

// A run's boss fights in one act, in order. The act comes from the run's own
// timeline, whose boss nodes match its boss fights one for one, so a boss the
// name list does not know yet still counts. Worked out once per run object: every
// filter change asks several times per run. The caller must not change the lists.
const bossFightsCache = new WeakMap();
const NO_BOSS_FIGHTS = { 1: [], 2: [], 3: [] };
function bossFightsInAct(run, act) {
  let byAct = bossFightsCache.get(run);
  if (!byAct) {
    byAct = NO_BOSS_FIGHTS;
    const fights = (run.fights || []).filter(f => f.type === "boss");
    if (fights.length) {
      byAct = { 1: [], 2: [], 3: [] };
      const nodes = (run.timeline || []).filter(n => n.type === "boss");
      fights.forEach((f, i) => byAct[nodes[i]?.act ?? BOSS_ACT_BY_ID.get(f.enc)]?.push(f));
    }
    bossFightsCache.set(run, byAct);
  }
  return byAct[act];
}

// The act the boss win % table shows; 3 is the final boss. Kept across filter changes.
let bossWinAct = 3;

function aggregateBossWins(filteredRuns) {
  const chars = DATA.characters;
  const ascs  = ascColumns().map(col => col.key);

  const makeBucket = () => ({ reached: 0, won: 0 });
  const byCA = {};
  [...chars, "ALL"].forEach(char => {
    byCA[char] = {};
    [...ascs, ...A10_STAGE_KEYS, "ALL"].forEach(asc => { byCA[char][asc] = makeBucket(); });
  });

  filteredRuns.forEach(run => {
    const bossFights = bossFightsInAct(run, bossWinAct);
    if (!bossFights.length) return;  // never reached that act's boss

    const finalBoss = bossFights[bossFights.length - 1];
    const won = finalBoss.won;

    const a10Bosses = bossWinAct === 3 && run.asc === 10 ? bossFights : [];
    const mark = (bucket) => { bucket.reached += 1; if (won) bucket.won += 1; };
    // Bucketed, A10's first Act 3 boss stands in its tier's column, as A8 and
    // A9's one Act 3 boss does; its second has a column of its own (10-2).
    const tierWon = !sharedAscGranular && a10Bosses.length ? a10Bosses[0].won : won;
    const markTier = (bucket) => { bucket.reached += 1; if (tierWon) bucket.won += 1; };
    const asc  = ascColumnKey(runAsc(run));
    if (byCA[run.char]?.[asc])     markTier(byCA[run.char][asc]);
    if (byCA[run.char]?.["ALL"])   mark(byCA[run.char]["ALL"]);
    if (byCA["ALL"]?.[asc])        markTier(byCA["ALL"][asc]);
    mark(byCA["ALL"]["ALL"]);

    if (a10Bosses.length) {
      const firstBoss = a10Bosses[0];
      const markFirst = (bucket) => { bucket.reached += 1; if (firstBoss.won) bucket.won += 1; };
      markFirst(byCA[run.char]["10-1"]);
      markFirst(byCA["ALL"]["10-1"]);
      if (a10Bosses.length >= 2) {
        const secondBoss = a10Bosses[1];
        const markSecond = (bucket) => { bucket.reached += 1; if (secondBoss.won) bucket.won += 1; };
        markSecond(byCA[run.char]["10-2"]);
        markSecond(byCA["ALL"]["10-2"]);
      }
    }
  });

  return byCA;
}

function renderBossWinPivot(filteredRuns) {
  const chars = DATA.characters;
  const pivotData = aggregateBossWins(filteredRuns);

  // Ascension 10 has two Act 3 bosses. Granular, its column splits into
  // "1st Boss" / "2nd Boss"; bucketed, the first counts in its tier's column
  // (see aggregateBossWins) and the second follows it in its own.
  const cols = [];
  ascColumns().forEach(col => {
    if (bossWinAct === 3 && col.ascs.length === 1 && col.ascs[0] === 10) {
      cols.push({ key: "10-1", label: "A10<br>1st Boss" }, { key: "10-2", label: "A10<br>2nd Boss" });
    } else {
      cols.push(col);
      if (bossWinAct === 3 && !sharedAscGranular && col.ascs.includes(10)) cols.push({ key: "10-2", label: "A10<br>2nd Boss" });
    }
  });

  let html = `<thead><tr>
    <th class="char-head">Character</th>
    ${cols.map(c => `<th>${c.label}</th>`).join("")}
    <th class="all-col" style="border-left:2px solid #3f4147">All<br>ascensions</th>
  </tr></thead><tbody>`;

  chars.forEach(char => {
    html += `<tr>${charNameCell(char)}`;
    cols.forEach(c => { html += bossWinCell(pivotData[char]?.[c.key], false); });
    html += bossWinCell(pivotData[char]?.["ALL"], true);
    html += `</tr>`;
  });

  html += `<tr class="total-row">
    <td class="char-name" style="color:${COLORS.gold}">All characters</td>`;
  cols.forEach(c => { html += bossWinCell(pivotData["ALL"]?.[c.key], false); });
  html += bossWinCell(pivotData["ALL"]?.["ALL"], true);
  html += `</tr></tbody>`;

  document.getElementById("final-boss-win-table").innerHTML = html;
  // The caption's A10 sentence only while A10's second boss has a column.
  document.getElementById("final-boss-a10-note").hidden = !cols.some(c => c.key === "10-2");
  document.querySelectorAll("#boss-win-act button").forEach(b => {
    b.setAttribute("aria-pressed", String(+b.dataset.act === bossWinAct));
  });
}

document.getElementById("boss-win-act")?.addEventListener("click", e => {
  const button = e.target.closest("button[data-act]");
  if (!button) return;
  bossWinAct = +button.dataset.act;
  renderBossWinPivot(overviewRuns());
});

function valCell(bucket, valueKey, color, isAll) {
  const cls = "cell" + (isAll ? " all-col" : "");
  if (!bucket || !bucket.runs) return `<td class="${cls} empty">—</td>`;
  return `<td class="${cls}">
    <div style="font-size:var(--fs-md);font-weight:700;color:${color}">${bucket[valueKey]}</div>
  </td>`;
}

// ---- Character lanes (Overview): Time Played, Cards & Relics ----
//
// A row per character in its colour, two lanes side by side, each with its
// own scale rounded up to a multiple of 20 so the quarter ticks are whole.

const runCount = n => `${fmtInt(n)} run${n !== 1 ? "s" : ""}`;
const laneMax = vals => Math.max(20, Math.ceil(Math.max(0, ...vals.filter(v => v != null)) / 20) * 20);
const charLaneAxis = (max, fmt = v => v) => `<div class="fl-lane fl-axis">${
  [0, 0.25, 0.5, 0.75, 1].map(f => `<span style="left:${f * 100}%">${fmt(max * f)}</span>`).join("")}</div>`;

// A ring at the median in runs lost, a dot at the median in runs won, and a
// band between. fmt formats a value for the label and the tooltip.
function lostWonLane(s, color, lost, won, max, fmt) {
  const pos = v => +(v / max * 100).toFixed(1);
  const pts = [won, lost].filter(v => v != null);
  if (!pts.length) return `<div class="fl-lane"></div>`;
  const lo = pos(Math.min(...pts)), hi = pos(Math.max(...pts));
  const tip = [
    lost != null ? `Lost: ${fmt(lost)}, ${runCount(s.losses)}` : null,
    won  != null ? `Won: ${fmt(won)}, ${runCount(s.wins)}` : null,
  ].filter(Boolean).join("\n");
  return `<div class="fl-lane" data-tip="${tip}">` +
    `<span class="fl-band" style="left:${lo}%;width:${(hi - lo).toFixed(1)}%;background:${color}"></span>` +
    (lost != null ? `<span class="fl-dot" style="left:${pos(lost)}%;background:var(--panel);box-shadow:inset 0 0 0 2px ${color}"></span>` : "") +
    (won  != null ? `<span class="fl-dot" style="left:${pos(won)}%;background:${color}"></span>` : "") +
    `<span class="fl-value">${lost != null ? fmt(lost) : "—"} · ${won != null ? fmt(won) : "—"}</span></div>`;
}

const LOST_WON_KEY = `<i class="re-ring"></i>runs lost<i class="re-dot"></i>runs won`;
const LOST_WON_LEGEND = `<div class="fl-legend">${LOST_WON_KEY}</div>`;

// headers: the two lane titles; lanes(s, color): the two lanes of a row;
// axes: the two axis rows; legend: shown above both lanes, for a section
// where the ring and dot are in both.
// Each lane is its own chart (a header over a grid of the characters' rows), side by side, with its own expand button.
function renderCharLanes(elId, pivotData, headers, lanes, axes, legend = "") {
  const stats = DATA.characters.map(char => [char, charAllStat(pivotData, char)]);
  const rows = stats.map(([char, s]) => { const color = charColor(char); return lanes(s, color); });
  const host = document.getElementById(elId);
  host.innerHTML = `${legend}<div class="re-pair">${headers.map((h, i) =>
    `<div class="re-block"><div class="fl-section">${h}</div><div class="re-rows">${
      stats.map(([char], r) => `<div>${charLabelHtml(char)}</div>${rows[r][i]}`).join("")}<span></span>${axes[i]}</div></div>`).join("")}</div>`;
  const heading = host.closest(".chart-box")?.querySelector(":scope > h2, :scope > h3");
  if (!heading) return;
  const group = chartExpandTitle(heading);
  host.querySelectorAll(".re-block").forEach(block => {
    const label = block.querySelector(".fl-section");
    addChartExpand(label, `${group} — ${chartExpandTitle(label)}`, () => [block.querySelector(".re-rows")], () => block.querySelector(".fl-legend"));   // the key goes with the chart
  });
}

// Every character in the roster, played or not: a character with no runs still gets its row.
const charAllStat = (pivotData, char) => pivotData[char]?.["ALL"] ?? summarize(emptyBucket());
const charAllStats = pivotData => DATA.characters.map(char => charAllStat(pivotData, char));

// Time Played: a bar of hours on the character with its share of the total,
// beside the median run length in runs lost and runs won. The ring and dot
// are only in the run length lane, so its header carries the key.
function renderTimeLanes(pivotData) {
  const stats = charAllStats(pivotData);
  const totalHrs = stats.reduce((sum, s) => sum + (s.total_hrs ?? 0), 0);
  const hrsMax = laneMax(stats.map(s => s.total_hrs));
  const minMax = laneMax(stats.flatMap(s => [s.median_win_min, s.median_loss_min]));
  const hoursLane = (s, color) => {
    const hrs = s.total_hrs ?? 0;
    const share = totalHrs > 0 ? (hrs / totalHrs * 100).toFixed(1) : "0.0";
    const width = +(hrs / hrsMax * 100).toFixed(1);
    return `<div class="fl-lane" data-tip="${hrs}h, ${share}% of time played\n${runCount(s.runs)} (${fmtRecord(s.wins, s.losses)})">` +
      `<span class="fl-fill" style="width:${width}%;background:${color}"></span>` +
      `<span class="fl-value">${hrs}h · ${Math.round(share)}%</span></div>`;
  };
  renderCharLanes("time-lanes", pivotData, ["Hours", `Median run length<span class="fl-legend">${LOST_WON_KEY}</span>`],
    (s, color) => [hoursLane(s, color), lostWonLane(s, color, s.median_loss_min, s.median_win_min, minMax, fmtHrsMin)],
    [charLaneAxis(hrsMax, v => `${v}h`), charLaneAxis(minMax, v => `${v}m`)]);
}

// Cards & Relics: median cards beside median relics.
function renderRunEndLanes(pivotData) {
  const stats = charAllStats(pivotData);
  const cardsMax  = laneMax(stats.flatMap(s => [s.median_win_cards,  s.median_loss_cards]));
  const relicsMax = laneMax(stats.flatMap(s => [s.median_win_relics, s.median_loss_relics]));
  renderCharLanes("run-end-lanes", pivotData, ["Cards", "Relics"],
    (s, color) => [
      lostWonLane(s, color, s.median_loss_cards,  s.median_win_cards,  cardsMax,  v => `${v}`),
      lostWonLane(s, color, s.median_loss_relics, s.median_win_relics, relicsMax, v => `${v}`),
    ],
    [charLaneAxis(cardsMax), charLaneAxis(relicsMax)], LOST_WON_LEGEND);
}

// Marks the .edge-fade wrapper of a sideways-scrolling box while more columns remain, for the fade on
// its right edge. The wrapper does not scroll, so popups inside the box are never masked. Safe to call
// on every render. Scrolling only toggles the class; the table watch and the fade's offsets are redone
// when the box or its table changes size or is replaced.
function fadeMoreRight(scroller) {
  if (scroller._markMore) return scroller._markMore();
  const wrap = scroller.parentElement;
  let table = null;
  const toggle = () =>
    wrap.classList.toggle("more-right", scroller.scrollLeft + scroller.clientWidth < scroller.scrollWidth - 2);
  const refresh = () => {
    const now = scroller.querySelector("table");
    if (now !== table) {
      if (table) sizes.unobserve(table);
      table = now;
      if (table) sizes.observe(table);
    }
    // Keeps the fade off the box's own scrollbars.
    wrap.style.setProperty("--fade-right", `${scroller.offsetWidth - scroller.clientWidth}px`);
    wrap.style.setProperty("--fade-bottom", `${scroller.offsetHeight - scroller.clientHeight}px`);
    toggle();
  };
  const sizes = new ResizeObserver(refresh);
  scroller._markMore = refresh;
  scroller.addEventListener("scroll", toggle, { passive: true });
  sizes.observe(scroller);
  new MutationObserver(refresh).observe(scroller, { childList: true });
  refresh();
}

// =========================================================================
// Progressive table bodies
// =========================================================================
// The Cards and Relics tables list every card or relic recorded, which is
// several hundred rows of art and figures. Building them all up front made the
// page slow to open and slow to re-sort, for rows nobody had scrolled to yet.
// fillTableProgressively() lays out the first chunk and then one more chunk at
// a time as the "more" row comes into view, with a button for anyone who would
// rather click (and for a browser with no IntersectionObserver).
const TABLE_CHUNK_ROWS = 60;

// tbody   the <tbody> to fill (emptied first)
// rows    the row data, already filtered and sorted
// rowHtml (row) => "<tr>…</tr>"
// onChunk (scope, trs) after each chunk, for binding tooltips and listeners to
//         the new rows only. `scope` answers querySelectorAll over them, so a
//         binder written against a container works unchanged.
function fillTableProgressively(tbody, rows, rowHtml, onChunk, chunk = TABLE_CHUNK_ROWS) {
  // A re-render (sort, filter, character switch) invalidates a load in flight.
  const token = (tbody._fillToken = (tbody._fillToken || 0) + 1);
  tbody._fillObserver?.disconnect();
  tbody._fillObserver = null;
  tbody.innerHTML = "";
  let at = 0;

  const more = document.createElement("tr");
  more.className = "table-more";
  more.addEventListener("click", e => { if (e.target.closest("button")) step(); });

  // Only the columns on show: a colspan reaching past them adds empty columns to a fixed-layout table.
  // Counted for every chunk: a resize across a breakpoint changes them during a fill.
  const colCount = () => [...(tbody.closest("table")?.querySelector("thead tr:last-child")?.children || [])]
    .filter(th => getComputedStyle(th).display !== "none").length || 1;

  function step() {
    if (tbody._fillToken !== token) return;
    const slice = rows.slice(at, at + chunk);
    at += slice.length;
    const holder = document.createElement("tbody");
    holder.innerHTML = slice.map(rowHtml).join("");
    const trs = [...holder.children];
    trs.forEach(tr => tbody.insertBefore(tr, more.parentNode === tbody ? more : null));
    onChunk?.({ querySelectorAll: sel => trs.flatMap(tr => [...tr.querySelectorAll(sel)]) }, trs);
    const left = rows.length - at;
    if (left > 0) {
      more.innerHTML = `<td colspan="${colCount()}"><button type="button" class="table-more-btn">`
        + `Show ${Math.min(chunk, left)} more<span class="table-more-left">${left} left</span></button></td>`;
      if (more.parentNode !== tbody) tbody.appendChild(more);
    } else {
      more.remove();
    }
  }

  step();
  if (window.IntersectionObserver) {
    const io = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting) && more.parentNode) step();
    }, { rootMargin: "500px" });
    io.observe(more);
    tbody._fillObserver = io;
  }
}

// -------------------------------------------------------------------------
// Act filter (Cards and Relics pages)
// -------------------------------------------------------------------------

// 0 = all acts (today's tables), else 1..3: offers made in that act.
let sharedActiveAct = 0;

// The act an offer counts toward, or null when it is left out of the per-act
// numbers (it still counts under All). Mirrors run_decisions() in
// _act_offers() in infra/lambda/ingest/handler.py (the server's per-act tally): the act is
// run.timeline[floor].act (floor is 0-based, the act 1-based); a reward on a
// boss floor is the next act's; one after the last boss (no next act, past
// act 3) and one with no timeline entry are null.
function offerAct(run, floor) {
  const node = (run.timeline || [])[floor];
  if (!node) return null;
  const act = node.type === "boss" ? node.act + 1 : node.act;
  return act >= 1 && act <= 3 ? act : null;
}

// Everybody's per-act offers live in a file of their own, fetched once, the
// first time an act is picked (never on the home page): null = not asked yet,
// "loading", false = missing or failed, else { solo: {actPicks}, multi: {actPicks} }.
let siteActStats = null;
function loadSiteActStats() {
  if (siteActStats !== null) return;
  siteActStats = "loading";
  fetch("/users/_stats_acts.json.gz", { cache: "no-cache" })
    .then(r => r.ok ? r.json() : null)
    .then(stats => { siteActStats = stats && stats.actPickVersion === 1 ? stats : false; })
    .catch(() => { siteActStats = false; })
    .then(() => {
      // Both pages follow the act, so whichever is not on screen is redrawn on
      // its next visit (as loadSiteStatsForFavs does).
      ["cards", "relics"].forEach(page => {
        // A missing per-act file drops the pick, so the bar follows the page.
        if (currentPage === page) { PAGE_RENDERERS[page](); updateFilterSummary(); }
        else pageDirty[page] = true;
      });
    });
}

// The act in force: the pick, or All once the per-act file proved missing.
function activeAct() {
  return siteActStats === false ? 0 : sharedActiveAct;
}

// The per-act totals to read, or null when no act is picked or they are not
// here yet (see actPending).
function actStatsFor(act) {
  return act && siteActStats && siteActStats !== "loading" ? siteActStats : null;
}

// An act is picked but everybody's numbers for it are still loading: the All
// players figures show "…" (tables) or are left out (favorites), never the
// all-acts numbers under an act's name.
function actPending() {
  return !!activeAct() && !actStatsFor(activeAct());
}

// Fills one page's Act filter group (All / Act 1-3). It is always there, and
// goes away only when the per-act file turns out to be missing. `rerender`
// redraws the page on a pick.
function renderActFilter(groupId, rerender) {
  const group = document.getElementById(groupId);
  const gone = siteActStats === false;
  group.hidden = gone;
  if (gone) return;
  const now = activeAct();
  group.innerHTML = `<span class="filter-label">Act</span>` + [0, 1, 2, 3].map(a =>
    `<button type="button" class="toggle-btn${a === now ? " active" : ""}" aria-pressed="${a === now}" data-act="${a}">${a ? "Act " + a : "All"}</button>`).join("");
  group.querySelectorAll("[data-act]").forEach(btn => btn.addEventListener("click", () => {
    sharedActiveAct = Number(btn.dataset.act);
    if (sharedActiveAct) loadSiteActStats();
    // Cards and Relics share the pick: the one not on screen redraws on its next visit.
    ["cards", "relics"].forEach(page => { if (page !== currentPage) pageDirty[page] = true; });
    rerender();
    updateFilterSummary();
  }));
}
