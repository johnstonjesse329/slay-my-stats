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
  "approximate" (a build older than the first snapshot). Nothing that feeds statistics or advice
  may read an approximate catalog: it is for drawing the run.

  Beta builds are their own builds. Their runs start unticked in the build filter, so they stay out
  of the aggregates until someone ticks them.
*/

const GAME_DATA_FIELDS = ["cardData", "relicData", "potionData", "enchantmentData", "cardVariants", "cardImages",
  "cardImageOverrides", "cardChar", "cardCoop", "cardFinal", "thumbRoots"];
const gameDataDefault = Object.fromEntries(GAME_DATA_FIELDS.map(f => [f, DATA[f]]));
const gameDataLoads = new Map();   // catalog file -> Promise of the catalog (null if it would not load)
const gameDataLoaded = new Map();  // catalog file -> the catalog, once it has loaded
let gameDataShown = null;          // {build, file, approximate} while a run's catalog is in DATA

// The build filter's starting selection: every build but the beta ones.
const betaBuilds = new Set(Object.entries(DATA.gameBuilds?.builds || {}).filter(([, b]) => b.beta).map(([k]) => k));
const defaultBuilds = () => DATA.builds.filter(b => !betaBuilds.has(b));

// {build, file, approximate} for a run's build, or null when no per-build data is published.
// The same rule as resolve() in tools/game_builds.py.
function gameDataFor(build) {
  const idx = DATA.gameBuilds;
  if (!idx || !idx.latest) return null;
  const exact = idx.builds[build];
  // A data-only build (no saved art) has its own data and borrows art from artFrom: approximate only
  // when that data differs from the art build's, so the art could differ.
  if (exact) return { build, file: exact.catalog, approximate: !!exact.artApprox, artFrom: exact.artApprox ? exact.artFrom : undefined };
  const mapped = idx.mappings?.[build];
  if (mapped && idx.builds[mapped]) return { build: mapped, file: idx.builds[mapped].catalog, approximate: true };
  return { build: idx.latest, file: idx.builds[idx.latest].catalog, approximate: true };
}

function loadGameData(file) {
  if (!gameDataLoads.has(file)) {
    gameDataLoads.set(file, fetch("/" + file).then(r => (r.ok ? r.json() : null)).catch(() => null)
      .then(catalog => { if (catalog) gameDataLoaded.set(file, catalog); return catalog; }));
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
  if (!want) { useDefaultGameData(); return true; }
  if (gameDataShown && gameDataShown.file === want.file) { gameDataShown = want; return true; }
  loadGameData(want.file).then(catalog => {
    if (gameDataWanted !== run) return;
    if (catalog) { setGameData(catalog); gameDataShown = want; } else useDefaultGameData();
    draw();
  });
  return false;
}

// Back on the Detail tab: the run on show is drawn with its own build's data again (already loaded).
function reapplyRunGameData() {
  const want = gameDataWanted && gameDataFor(gameDataWanted.build);
  const catalog = want && gameDataLoaded.get(want.file);
  if (catalog) { setGameData(catalog); gameDataShown = want; }
}

// "Approximate" beside a run whose build has no data of its own.
function approxDataTagHtml(run, focusable = false) {
  if (!gameDataShown || !gameDataShown.approximate) return "";
  return `<span class="run-mode-tag" data-tip="${escapeHtml(`This run's game version (${run.build}) has no saved game data, so it is drawn with ${gameDataShown.artFrom || gameDataShown.build}'s.`)}"${focusable ? ` tabindex="0"` : ""}>Approximate</span>`;
}
