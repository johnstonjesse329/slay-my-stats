/*
  Game data per build.

  A run is drawn with the card, relic, potion and enchantment data (costs, text, art) of the game
  build it was played on. site/boot.js gives DATA.gameBuilds, the index builds.json (see
  tools/game_builds.py): {latest, first, builds: {build: {catalog, beta}}, mappings}. The catalog
  the page started with (DATA.cardData and the rest) stays the default every aggregate page reads;
  opening a run on the Detail tab swaps that run's build catalog into DATA while it is shown, and
  every other page puts the default back.

  The run's catalog is, in order: its own build exactly; the owner-approved mapping for the build
  (tools/game_builds_policy.json), marked "approximate"; else the latest catalog, marked
  "approximate" (a build with no snapshot and no mapping). A data-only build is exact, no tag. Nothing that feeds statistics or advice
  may read an approximate catalog: it is for drawing the run.

  A beta build is a normal build: its runs start ticked in the build filter and count everywhere. The
  beta flag in builds.json is information only (a label); no filter or count may read it to leave runs out
  (tools/check_beta_not_filtering.py enforces this).
*/

const GAME_DATA_FIELDS = ["cardData", "relicData", "potionData", "enchantmentData", "cardVariants", "cardImages",
  "cardImageOverrides", "cardChar", "cardCoop", "cardFinal", "thumbRoots"];
const gameDataDefault = Object.fromEntries(GAME_DATA_FIELDS.map(f => [f, DATA[f]]));
const gameDataLoads = new Map();   // catalog file -> Promise of the catalog (null if it would not load)
const gameDataLoaded = new Map();  // catalog file -> the catalog, once it has loaded (null: it would not)
let gameDataShown = null;          // {build, file, approximate} while a run's catalog is in DATA

// The build filter's starting selection: every build, beta or not.
const defaultBuilds = () => [...DATA.builds];

// {build, file, approximate, isDefault} for a run's build, or null when no per-build data is published.
// The rule is site/boot.js catalogChoice, which asks for a linked run's catalog before this bundle loads.
function gameDataFor(build) {
  const idx = DATA.gameBuilds;
  if (!idx || !idx.latest) return null;
  return window.catalogChoice(idx, build, DATA.gameBuild);
}

// The catalog site/boot.js asked for already (window.earlyGameData): never a second request.
if (window.earlyGameData) {
  const early = window.earlyGameData;
  if (early.done) gameDataLoaded.set(early.file, early.catalog);
  gameDataLoads.set(early.file, early.promise.then(catalog => { gameDataLoaded.set(early.file, catalog); return catalog; }));
}

// Whether a build has game data of its own: a snapshot, an approved mapping, or it is older than the first
// snapshot (the earliest data covers it). With no index published there is nothing to judge by: true.
// The same rule as the ingest Lambda's _no_snapshot().
function buildHasGameData(build) {
  const idx = DATA.gameBuilds;
  if (!idx || !idx.latest) return true;
  if (idx.builds[build] || (idx.mappings?.[build] && idx.builds[idx.mappings[build]])) return true;
  return !idx.first || buildNums(build).length === 0 || buildBefore(build, idx.first);
}

function loadGameData(file) {
  if (!gameDataLoads.has(file)) {
    gameDataLoads.set(file, fetch("/" + file).then(r => (r.ok ? r.json() : null)).catch(() => null)
      .then(catalog => { gameDataLoaded.set(file, catalog); return catalog; }));
  }
  return gameDataLoads.get(file);
}

function setGameData(catalog) {
  for (const f of GAME_DATA_FIELDS) DATA[f] = catalog && catalog[f] !== undefined ? catalog[f] : gameDataDefault[f];
}

// Puts the aggregate pages' data back.
function useDefaultGameData() {
  if (!gameDataShown) return;
  setGameData(null);
  gameDataShown = null;
}

// The game data a run is drawn with, applied before `draw` runs. Returns true when it is already in
// place (the caller draws now); otherwise loads the catalog, then calls draw once if the run is still
// the one asked for, and returns false. A catalog that will not load leaves the default in place.
let gameDataWanted = null;
function withRunGameData(run, draw) {
  const want = gameDataFor(run.build);
  gameDataWanted = run;
  // A catalog that would not load is not asked for again, or draw and this would call each other for ever.
  if (!want || gameDataLoaded.get(want.file) === null) { useDefaultGameData(); return true; }
  // The latest build's data is what the page started with: nothing to load.
  if (want.isDefault) { setGameData(null); gameDataShown = want; return true; }
  if (gameDataShown && gameDataShown.file === want.file) { gameDataShown = want; return true; }
  loadGameData(want.file).then(catalog => {
    if (gameDataWanted !== run) return;
    // Left the Runs tab meanwhile: the other tabs keep the default data, and coming back draws the run.
    if (currentPage !== "detail") { pageDirty.detail = true; draw(); return; }
    if (catalog) { setGameData(catalog); gameDataShown = want; } else useDefaultGameData();
    draw();
  });
  return false;
}

// Back on the Detail tab: the run on show is drawn with its own build's data again (already loaded).
function reapplyRunGameData() {
  const want = gameDataWanted && gameDataFor(gameDataWanted.build);
  const catalog = want && gameDataLoaded.get(want.file);
  if (want?.isDefault) gameDataShown = want;
  else if (catalog) { setGameData(catalog); gameDataShown = want; }
}

// Whether a run's game version is still unconfirmed, decided when the page reads it: confirmed when the build has
// a snapshot or mapping (or is older than the first snapshot), or is in the published list of confirmed versions
// (DATA.confirmedVersions); else the status stored with the run at ingest. A label only: the run counts regardless.
function runIsUnverified(run) {
  if (!run) return false;
  const idx = DATA.gameBuilds;
  if (idx && idx.latest && buildHasGameData(run.build)) return false;
  if (Array.isArray(DATA.confirmedVersions) && DATA.confirmedVersions.includes(run.build)) return false;
  return run.versionStatus === "unverified";  // beta-info-ok: label only, nothing is filtered by it
}

// "Unverified" beside a run whose game version could not be confirmed. The run counts everywhere like any other.
function unverifiedTagHtml(run, focusable = false) {
  if (!runIsUnverified(run)) return "";
  return `<span class="run-mode-tag"${focusable ? ` tabindex="0"` : ""}>Unverified</span>`;
}

// "Approximate" beside a run whose build has no data of its own.
function approxDataTagHtml(run, focusable = false) {
  if (!gameDataShown || !gameDataShown.approximate) return "";
  return `<span class="run-mode-tag" data-tip="${escapeHtml(`This run's game version (${run.build}) has no saved game data, so it is drawn with ${gameDataShown.build}'s.`)}"${focusable ? ` tabindex="0"` : ""}>Approximate</span>`;
}
