"""
One-command, re-runnable refresh of every generated game-data artifact.

The game is on the beta branch and updates often, so this has to be trivial to
re-run. It also has to be *safe* to re-run: the previous pipeline read card
stats from the game DLL but text and images from `pck_recover_full/`, with
nothing tying the two to the same build. When the DLL was newer than the
extraction (3 months newer, in practice) it silently emitted cards with stats
but no title, description or art. This script makes that impossible: every
artifact is stamped with the inputs that produced it, and a completeness check
fails loudly rather than shipping blanks.

    python tools/refresh_game_data.py                # full refresh
    python tools/refresh_game_data.py --skip-recovery  # reuse pck_recover_full/
    python tools/refresh_game_data.py --check          # verify only, change nothing
    python tools/refresh_game_data.py --stale          # installed build vs composed assets?

A whole patch, from the repo folder (own worktree, then synced back):

    python tools/refresh_game_data.py --worktree refresh-vNNN       # set up + refresh there
    python tools/refresh_game_data.py --sync-to-repo <worktree>     # dry run: what would be copied
    python tools/refresh_game_data.py --sync-to-repo <worktree> --apply

Test knob: SMS_REFRESH_BASE=<ref> makes --worktree branch from <ref> instead of origin/gamma, so a
change to the tools can be exercised from its local branch before it reaches gamma.

Recovery is skipped automatically when the .pck hash matches what produced the
current extraction, so a re-run costs seconds rather than minutes.

Every refresh also snapshots its build for the site (tools/game_builds.py): the art by content hash in
game_art/ and the catalog in game_builds/<version>.json, so a run keeps drawing with the data of the
build it was played on. The outgoing build is snapshotted first if it has none; the new one replaces
an earlier snapshot of the same version. The top-level files (card_data.json, card_final/, thumbs/ ...) are
always the newest NON-beta build (tools/game_builds_policy.json): a refresh on a beta build writes its
snapshot, then materialises the top level back from the newest stable snapshot
(python tools/game_builds.py --materialise). The refresh's check against the top level is therefore
against the stable build, and --stale compares the installed build with its own snapshot.

Requires: Pillow, numpy, pythonnet (see the individual tools), plus GDRE Tools
for the recovery step: https://github.com/GDRETools/gdsdecomp/releases
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import art_manifest
import diff_game_data
import game_builds
from pck_root import find_pck_root

HERE = Path(__file__).parent
ROOT = HERE.parent

# Card names, arrows and em-dashes all flow through this script's output. On
# Windows the console defaults to cp1252, where printing any of them raises
# UnicodeEncodeError and kills the run — so make our own streams UTF-8 before
# anything prints. (Sub-tools get the same treatment via run_step's env.)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

PCK_DIR       = find_pck_root()
PROVENANCE    = ROOT / "data_provenance.json"
REFRESH_STATE = ROOT / "local_data" / "refresh_state.json"   # the .pck hash the last recovery came from
CARD_DATA     = ROOT / "card_data.json"
RELIC_DATA    = ROOT / "relic_data.json"
PORTRAIT_DIR  = ROOT / "card_portraits"
RELIC_IMG_DIR = ROOT / "relic_images"
POTION_DATA   = ROOT / "potion_data.json"
POTION_IMG_DIR = ROOT / "potion_images"
CHROME_DIR    = ROOT / "card_chrome"
CARD_FINAL_DIR = ROOT / "card_final"

# Cards with no single static description: their text is a nested conditional
# over runtime state, so there is nothing to extract. Mad Science is generated
# at an event — its description branches on the rolled card type and on eight
# possible riders. The dashboard shows the title, which is the useful part;
# inventing prose here would be worse than showing none.
DYNAMIC_TEXT_CARDS = {"CARD.MAD_SCIENCE"}

GAME_DIR_NAME = "Slay the Spire 2"
DLL_RELPATH   = Path("data_sts2_windows_x86_64") / "sts2.dll"
PCK_NAME      = "SlayTheSpire2.pck"
RELEASE_INFO  = "release_info.json"


# ---------------------------------------------------------------------------
# Locating things
# ---------------------------------------------------------------------------
def steam_libraries():
    """Every Steam library root, from libraryfolders.vdf.

    Not a hardcoded C:\\Program Files (x86) path — games are commonly on a
    second drive (this project's own install is on E:).
    """
    roots = []
    for base in (Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
                 Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam",
                 Path.home() / ".steam" / "steam",
                 Path.home() / "Library" / "Application Support" / "Steam"):
        vdf = base / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="ignore")):
                roots.append(Path(m.group(1).replace("\\\\", "\\")))
    return roots


def find_game(explicit=None):
    if explicit:
        p = Path(explicit)
        if not p.exists():
            raise SystemExit(f"--game path does not exist: {p}")
        return p
    for lib in steam_libraries():
        cand = lib / "steamapps" / "common" / GAME_DIR_NAME
        if cand.exists():
            return cand
    raise SystemExit(f"Could not find '{GAME_DIR_NAME}' in any Steam library.\n"
                     f"Searched: {', '.join(str(r) for r in steam_libraries()) or '(none found)'}\n"
                     "Pass --game <path> explicitly.")


def find_gdre(explicit=None):
    if explicit:
        return Path(explicit)
    env = os.environ.get("GDRE_TOOLS")
    if env:
        return Path(env)
    for parent in (Path.home() / "tools", Path.home() / "Downloads", Path.home() / "Desktop"):
        if parent.exists():
            hits = sorted(parent.glob("GDRE_tools-*/gdre_tools.exe"))
            if hits:
                return hits[-1]          # highest version name sorts last
    return None


# ---------------------------------------------------------------------------
def sha256(path, chunk=8 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def load_provenance():
    if PROVENANCE.exists():
        try:
            return json.loads(PROVENANCE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def file_stamp(path):
    """Second-precision local mtime, matching what the provenance records."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(path.stat().st_mtime))


def read_release_info(game):
    """The game's real build identity lives in release_info.json inside the
    install (its exe reports a placeholder 1.0.0.0). Returns version/commit/
    date, or None when the file is absent or unreadable."""
    f = game / RELEASE_INFO
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return {"version": d.get("version"), "commit": d.get("commit"), "date": d.get("date")}


def staleness(explicit_game=None):
    """Is the installed game build the same one the composed assets came from?

    Compares the installed release_info.json against the version recorded in
    data_provenance.json at compose time. release_info.json is tiny, so this is
    instant — no re-hashing of the ~2 GB .pck. Older provenance (or installs
    without release_info.json) falls back to comparing file mtimes.

    Returns an exit code: 0 = up to date, 2 = stale (run the refresh), 1 =
    could not determine (error).
    """
    game = find_game(explicit_game)
    pck, dll = game / PCK_NAME, game / DLL_RELPATH
    missing = [str(p) for p in (pck, dll) if not p.exists()]
    if missing:
        print("Cannot determine the installed build — missing " + ", ".join(missing))
        return 1
    prov = load_provenance()
    rel0 = read_release_info(game)
    if rel0 and rel0.get("version") and rel0["version"] != prov.get("gameVersion"):
        # The top level is the newest stable build, so an installed beta is judged by its own snapshot.
        snap = game_builds.snapshots(ROOT).get(rel0["version"])
        if snap is not None:
            sp = json.loads(snap.read_text(encoding="utf-8")).get("provenance") or {}
            if (sp.get("gameVersion"), sp.get("buildCommit"), sp.get("buildDate")) == (
                    rel0["version"], rel0.get("commit"), rel0.get("date")):
                print(f"UP TO DATE — installed build {rel0['version']} matches its snapshot "
                      f"(the top level is {prov.get('gameVersion', '?')}, the newest stable build).")
                return 0
    if not prov:
        print("No data_provenance.json yet — the assets have never been composed.")
        print("Run: python tools/refresh_game_data.py")
        return 2

    rel = read_release_info(game)
    if rel and prov.get("gameVersion"):
        old = (prov.get("gameVersion"), prov.get("buildCommit"), prov.get("buildDate"))
        new = (rel.get("version"), rel.get("commit"), rel.get("date"))
        if all(v is not None for v in new) and old == new:
            print(f"UP TO DATE — installed build {new[0]} matches the composed assets "
                  f"(composed {prov.get('generatedAt', '?')}).")
            print("No asset refresh needed.")
            return 0
        print(f"STALE — installed build is {new[0] or '?'} (commit {new[1] or '?'}, "
              f"{new[2] or '?'}) but the composed assets are from {old[0] or '?'} "
              f"(commit {old[1] or '?'}).")
        print("Run: python tools/refresh_game_data.py")
        return 2

    # Pre-version provenance or no release_info.json: mtime compare. A content
    # change always updates the file's mtime, so equal stamps prove no change.
    if file_stamp(pck) == prov.get("pckModified") and file_stamp(dll) == prov.get("dllModified"):
        print(f"UP TO DATE — installed .pck/.dll are unchanged since the assets were "
              f"composed ({prov.get('generatedAt', '?')}).")
        print("No asset refresh needed.")
        return 0
    print(f"STALE — installed game files differ from the build the composed assets "
          f"came from ({prov.get('generatedAt', '?')}).")
    print("Run: python tools/refresh_game_data.py")
    return 2


STEPS = ["game ids", "portraits", "relic/potion art + node icons", "card/relic data", "game data export",
         "game data import", "card chrome", "thumbnails", "character portraits"]
RESUME_FROM = None   # --resume-from: the steps before this one are skipped (their output is already there)


def run_step(name, argv):
    """Run a sub-tool, echoing its output and returning it. With --resume-from, a step that comes
    before the named one is skipped (returns "") -- for finishing a run that was interrupted.

    Forces UTF-8 on the child: the tools print arrows, em-dashes and card
    names, and Windows' default cp1252 console encoding makes that a crash
    (UnicodeEncodeError) rather than a display glitch.
    """
    if RESUME_FROM and name in STEPS and STEPS.index(name) < STEPS.index(RESUME_FROM):
        print(f"\n=== {name}: skipped (resuming from {RESUME_FROM}) ===", flush=True)
        return ""
    print(f"\n=== {name} ===", flush=True)
    t0 = time.time()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, *argv], cwd=ROOT, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    print(out.rstrip())
    if r.returncode != 0:
        raise SystemExit(f"{name} failed (exit {r.returncode})")
    print(f"--- {name} ok ({time.time()-t0:.1f}s)")
    return out


# ---------------------------------------------------------------------------
# One-command patch refresh: worktree setup, retired cards, manifest, sync back
# ---------------------------------------------------------------------------
# Art folders this refresh re-bakes; the only prefixes the manifest is re-recorded for.
# (Re-recording every art_manifest.ART_DIRS from a worktree once dropped 177 ui_icons entries.)
REFRESH_PREFIXES = ["card_final", "card_portraits", "relic_images", "potion_images",
                    "enchantment_images", "thumbs"]
# Top-level data files the refresh writes; the only ones --sync-to-repo copies back.
DATA_FILES = ["card_data.json", "relic_data.json", "potion_data.json", "card_variants.json",
              "enchantments_data.json", "card_game_data.json", "data_provenance.json", "game_ids.json"]
# game_art/ and game_builds/ (tools/game_builds.py) only ever grow: a sync adds to them, never removes.
SYNC_DIRS = [*REFRESH_PREFIXES, "local_data/game_data", game_builds.ART_DIR, game_builds.BUILDS_DIR]


def preflight_pythonnet():
    """extract_card_data.py needs pythonnet in this very interpreter; fail early, not mid-run."""
    import importlib.util
    if importlib.util.find_spec("pythonnet") is None:
        raise SystemExit(f"pythonnet is not importable in {sys.executable}.\n"
                         "extract_card_data.py needs it. Install it into infra\\.venv "
                         "(pip install pythonnet) and run this script with that Python.")


def main_checkout(root=ROOT):
    """The checkout holding the ignored inputs, for any worktree (same rule as tools/deploy.py)."""
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       cwd=root, capture_output=True, text=True)
    return Path(r.stdout.strip()).parent if r.returncode == 0 and r.stdout.strip() else root


def ignored_inputs(src):
    """(dirs, files) at the top of `src` that a worktree needs: what tools/deploy.py borrows
    for a build (every ignored top-level entry except deploy.NOT_INPUTS), plus its BAKED_ART_DIRS,
    plus card_chrome/ (a bake input the import reads). Files are limited to .json data."""
    import deploy
    r = subprocess.run(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                        "--directory"], cwd=src, capture_output=True, text=True)
    dirs, files = set(), set()
    for entry in (*r.stdout.split("\0"), *deploy.BAKED_ART_DIRS, "card_chrome"):
        name = entry.rstrip("/")
        if not name or "/" in name or name.startswith(".") or name in deploy.NOT_INPUTS:
            continue
        p = src / name
        if p.is_dir():
            dirs.add(name)
        elif p.is_file() and p.suffix == ".json":
            files.add(name)
    return sorted(dirs), sorted(files)


def refresh_base():
    """Ref the refresh worktree branches from: origin/gamma, or $SMS_REFRESH_BASE (a test knob,
    e.g. a local branch, so a change to the tools can be run before it reaches gamma)."""
    return os.environ.get("SMS_REFRESH_BASE") or "origin/gamma"


def setup_worktree(branch, src=None):
    """Create ../smst-wt-<branch> off a fresh origin/gamma (or $SMS_REFRESH_BASE, see
    refresh_base) and copy the ignored inputs in
    (real copies, never junctions: removing a worktree must not reach the originals)."""
    src = src or main_checkout()
    dst = src.parent / f"smst-wt-{branch}"
    if dst.exists():
        raise SystemExit(f"{dst} already exists.")
    subprocess.run(["git", "fetch", "origin"], cwd=src, check=True)
    subprocess.run(["git", "worktree", "add", "-b", branch, str(dst), refresh_base()],
                   cwd=src, check=True)
    dirs, files = ignored_inputs(src)
    for name in dirs:
        print(f"copying {name}/ ...", flush=True)
        shutil.copytree(src / name, dst / name, dirs_exist_ok=True)
    for name in files:
        shutil.copy2(src / name, dst / name)
    print(f"worktree {dst}: copied {len(dirs)} folder(s) ({', '.join(dirs)}) and "
          f"{len(files)} data file(s)")
    return dst


def retired_cards(old, cur):
    """Card ids the game removed: in the old data, absent from the new."""
    return sorted(set(old) - set(cur))


def retired_art(cid, entry, src):
    """Existing art files (relative posix paths under `src`) that keep a retired card rendering:
    its card_final faces, its portrait (wherever it sits under card_portraits/ -- not every
    entry records imagePath) and the thumbnails of both."""
    stem = cid.split(".", 1)[1].lower()
    rels = set()
    for sub in ("", "thumbs/", "thumbs/lg/"):
        for suffix in ("", "_UP"):
            rels.add(f"{sub}card_final/{cid}{suffix}.webp")
    img = (entry or {}).get("imagePath") or ""
    if img:
        rels.add(img.lstrip("/"))
    for base in ("card_portraits", "thumbs/card_portraits", "thumbs/lg/card_portraits"):
        if (src / base).is_dir():
            rels.update(p.relative_to(src).as_posix() for p in (src / base).rglob("*")
                        if p.is_file() and p.stem.lower() == stem)
    return sorted(r for r in rels if (src / r).is_file())


def carry_retired(old, cur, root, src=None):
    """Keep cards the game removed: put their last entry into `cur` (in place) and make sure their
    art is under `root`, copying from `src` (default root itself) where it differs.
    Returns (ids, art files carried)."""
    src = src or root
    ids, copied = retired_cards(old, cur), []
    for cid in ids:
        cur[cid] = old[cid]
        for rel in retired_art(cid, old[cid], src):
            if src != root:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, root / rel)
            copied.append(rel)
    return ids, copied


def _hash(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def plan_sync(wt, repo):
    """(copies, removes): relative paths. copies = refreshed files that are new or different in
    `repo`; removes = files under the refreshed art folders that the worktree no longer has."""
    copies, removes = [], []
    for name in DATA_FILES:
        s, d = wt / name, repo / name
        if s.is_file() and (not d.exists() or _hash(s) != _hash(d)):
            copies.append(name)
    for top in SYNC_DIRS:
        base = wt / top
        if base.is_dir():
            for s in sorted(base.rglob("*")):
                if s.is_file():
                    rel = s.relative_to(wt).as_posix()
                    d = repo / rel
                    if not d.exists() or _hash(s) != _hash(d):
                        copies.append(rel)
    for top in REFRESH_PREFIXES:
        base = repo / top
        if base.is_dir():
            for d in sorted(base.rglob("*")):
                rel = d.relative_to(repo).as_posix()
                if d.is_file() and not (wt / rel).exists():
                    removes.append(rel)
    return copies, removes


def apply_sync(wt, repo, backup, copies, removes):
    """Back up every file about to be replaced or removed, then copy and delete."""
    for rel in [*copies, *removes]:
        d = repo / rel
        if d.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d, backup / rel)
    for rel in copies:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wt / rel, repo / rel)
    for rel in removes:
        (repo / rel).unlink()


def sync_to_repo(wt, apply=False):
    wt, repo = Path(wt).resolve(), main_checkout()
    if wt == repo.resolve() or not (wt / "tools" / "art_manifest.json").exists():
        raise SystemExit(f"{wt} is not a refreshed worktree.")
    empty = [d for d in REFRESH_PREFIXES if not (wt / d).is_dir()]
    if empty:
        raise SystemExit(f"{wt} has no {', '.join(empty)}: it was not set up/refreshed, and syncing "
                         "it would remove the repo folder's art.")
    copies, removes = plan_sync(wt, repo)
    by = {}
    for rel in copies:
        by.setdefault(rel.split("/")[0], []).append(rel)
    for k, v in sorted(by.items()):
        print(f"copy   {k}: {len(v)}" + (f"  {v}" if len(v) == 1 else ""))
    print(f"remove: {len(removes)}" + (f"  {removes[:5]}" if removes else ""))
    if not apply:
        print("dry run: nothing written. Add --apply to copy.")
        return 0
    backup = repo.parent / f"{repo.name}-sync-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    apply_sync(wt, repo, backup, copies, removes)
    print(f"applied; replaced/removed files saved under {backup}")
    left = art_manifest.problems(repo, wt / "tools" / "art_manifest.json")
    if left:
        print(f"art manifest check FAILED: {len(left)} difference(s), e.g. {left[:5]}")
        return 1
    print("art manifest check ok: the repo folder matches the worktree's manifest")
    return 0


def vanished_gate(old_version, new_version, allow):
    """Stop on fields that vanished from many entries (a tooling regression), via
    diff_game_data.vanished_fields(old, new) on the loaded snapshots. Skipped with a warning
    when that function is absent."""
    fn = getattr(diff_game_data, "vanished_fields", None)
    if fn is None or not hasattr(diff_game_data, "load_all"):
        print("warning: diff_game_data.vanished_fields not available; regression gate skipped")
        return
    found = fn(diff_game_data.load_all(old_version), diff_game_data.load_all(new_version))
    if not found:
        print("regression gate: no vanished fields")
        return
    print("\nFields vanished from many entries (probable tooling regression):")
    for g in found:
        print(f"  {g['kind']}.{g['field']}: {g['before']} before, {g['after']} now")
    if allow:
        print("--allow-vanished given: continuing")
        return
    raise SystemExit("Stopping. Fix the tooling, or re-run with --allow-vanished if the patch "
                     "really removed these.")


# ---------------------------------------------------------------------------
def completeness_report():
    """Every card needs title+desc+portrait; every relic needs title+image.

    Returns (problems, stats). A non-empty `problems` means the generated data
    is internally inconsistent — almost always because the DLL is newer than
    pck_recover_full/ and the fix is to re-run without --skip-recovery.
    """
    problems, stats = [], {}
    cards   = json.loads(CARD_DATA.read_text(encoding="utf-8")) if CARD_DATA.exists() else {}
    relics  = json.loads(RELIC_DATA.read_text(encoding="utf-8")) if RELIC_DATA.exists() else {}
    potions = json.loads(POTION_DATA.read_text(encoding="utf-8")) if POTION_DATA.exists() else {}
    stats["cards"], stats["relics"], stats["potions"] = len(cards), len(relics), len(potions)

    def add(label, ids):
        if ids:
            problems.append(f"{len(ids)} {label}: " + ", ".join(sorted(ids)[:8])
                            + (" ..." if len(ids) > 8 else ""))

    add("card(s) with no title", [k for k, v in cards.items() if not (v.get("title") or "").strip()])
    add("relic(s) with no title", [k for k, v in relics.items() if not (v.get("title") or "").strip()])
    add("potion(s) with no title", [k for k, v in potions.items() if not (v.get("title") or "").strip()])

    # A blank description is only a bug if the game HAS one and we lost it in
    # conversion. Curses and statuses (Dazed, Greed, Ascender's Bane, ...) ship
    # an empty description on purpose — the game draws their "Unplayable." line
    # from a flag, not from this string. So diff against localization rather
    # than treating empty as broken.
    loc_file = PCK_DIR / "localization" / "eng" / "cards.json"
    if loc_file.exists():
        loc = json.loads(loc_file.read_text(encoding="utf-8"))
        lost = [k for k, v in cards.items()
                if k not in DYNAMIC_TEXT_CARDS
                and not (v.get("desc") or "").strip()
                and (loc.get(f"{k.split('.', 1)[1]}.description") or "").strip()]
        add("card(s) whose description was dropped in conversion", lost)

    # Relic images are recorded as repo-relative paths; they must actually exist.
    missing_img = [k for k, v in relics.items()
                   if not v.get("imagePath") or not (ROOT / v["imagePath"]).exists()]
    # RELIC.DEPRECATED_RELIC is a removed placeholder with no art anywhere.
    missing_img = [k for k in missing_img if k != "RELIC.DEPRECATED_RELIC"]
    add("relic(s) with no image", missing_img)

    # DEPRECATED_POTION is a removed placeholder and MOCK_* are test fixtures;
    # neither has art and neither can appear in a real run.
    missing_potion_img = [k for k, v in potions.items()
                          if (not v.get("imagePath") or not (ROOT / v["imagePath"]).exists())
                          and "DEPRECATED" not in k and "MOCK_" not in k]
    add("potion(s) with no image", missing_potion_img)

    portrait_files = list(PORTRAIT_DIR.rglob("*.png")) if PORTRAIT_DIR.exists() else []
    portraits = {p.stem for p in portrait_files}
    stats["portrait_files"] = len(portrait_files)
    stats["portrait_names"] = len(portraits)
    # Mirrors _PORTRAIT_OVERRIDES in run.py — a few cards' art is filed under a
    # different stem (Mad Science has one portrait per resulting card type).
    aliases = {"stack": "smokestack", "mad_science": "mad_science_attack"}
    add("card(s) with no portrait",
        [k for k in cards
         if "DEPRECATED" not in k
         and aliases.get(k.split(".", 1)[1].lower(), k.split(".", 1)[1].lower()) not in portraits])

    stats["relic_images"] = len(list(RELIC_IMG_DIR.rglob("*.webp"))) if RELIC_IMG_DIR.exists() else 0
    stats["potion_images"] = len(list(POTION_IMG_DIR.glob("*.webp"))) if POTION_IMG_DIR.exists() else 0
    stats["chrome"] = len(list(CHROME_DIR.glob("*.png"))) if CHROME_DIR.exists() else 0

    final_files = {p.stem for p in CARD_FINAL_DIR.glob("*.webp")} if CARD_FINAL_DIR.exists() else set()
    stats["card_final"] = len(final_files)
    # Only a card with an upgraded form has a *_UP face. card_data.json's
    # maxUpgradeLevel is the game's own MaxUpgradeLevel, which is 0 for curses,
    # statuses and anything else that cannot be upgraded -- requiring an _UP face
    # for those reported 39 phantom gaps.
    upgradable = {k for k, v in cards.items() if (v.get("maxUpgradeLevel") or 0) > 0}
    add("card(s) with no finished bake",
        [k for k in cards if "DEPRECATED" not in k
         and (k not in final_files or (k in upgradable and f"{k}_UP" not in final_files))])
    return problems, stats


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", help="path to the 'Slay the Spire 2' install dir")
    ap.add_argument("--gdre", help="path to gdre_tools.exe")
    ap.add_argument("--skip-recovery", action="store_true",
                    help="reuse the existing pck_recover_full/ even if the .pck changed")
    ap.add_argument("--force-recovery", action="store_true",
                    help="re-run the recovery even if the .pck hash is unchanged")
    ap.add_argument("--check", action="store_true",
                    help="only run the completeness check; change nothing")
    ap.add_argument("--stale", action="store_true",
                    help="compare the installed game build to the last-composed assets; "
                         "exit 0 = current, 2 = run the refresh")
    ap.add_argument("--worktree", metavar="BRANCH",
                    help="create ../smst-wt-BRANCH off fresh origin/gamma, copy the ignored inputs "
                         "in, and run the refresh there (other flags pass through)")
    ap.add_argument("--setup-only", action="store_true",
                    help="with --worktree: set it up and stop")
    ap.add_argument("--sync-to-repo", metavar="WORKTREE",
                    help="copy a refreshed worktree's ignored assets/data into the repo folder "
                         "(dry run unless --apply)")
    ap.add_argument("--apply", action="store_true", help="with --sync-to-repo: really write")
    ap.add_argument("--resume-from", choices=STEPS, metavar="STEP",
                    help="skip the steps before STEP (one of: " + ", ".join(STEPS) + "); for finishing "
                         "an interrupted refresh without redoing the unchanged steps")
    ap.add_argument("--allow-vanished", action="store_true",
                    help="continue even if the regression gate finds fields that vanished")
    args = ap.parse_args()
    global RESUME_FROM
    RESUME_FROM = args.resume_from

    if args.sync_to_repo:
        raise SystemExit(sync_to_repo(args.sync_to_repo, args.apply))

    if args.worktree:
        pck_root = find_pck_root()
        wt = setup_worktree(args.worktree)
        if args.setup_only:
            raise SystemExit(0)
        passthrough = [a for a in sys.argv[1:] if a != args.worktree and a != "--worktree"]
        env = {**os.environ, "STS2_PCK_ROOT": str(pck_root)}
        raise SystemExit(subprocess.run([sys.executable, "tools/refresh_game_data.py", *passthrough],
                                        cwd=wt, env=env).returncode)

    if args.check:
        problems, stats = completeness_report()
        print("stats:", json.dumps(stats))
        prov = load_provenance()
        if prov:
            print(f"generated {prov.get('generatedAt','?')} "
                  f"from game build dated {prov.get('pckModified','?')}")
        for p in problems:
            print("  !", p)
        raise SystemExit(1 if problems else 0)

    if args.stale:
        raise SystemExit(staleness(args.game))

    preflight_pythonnet()
    game = find_game(args.game)
    dll  = game / DLL_RELPATH
    pck  = game / PCK_NAME
    for p in (dll, pck):
        if not p.exists():
            raise SystemExit(f"Missing {p} — is the game installed and up to date?")
    print(f"game : {game}")

    print("hashing inputs (the .pck is ~2 GB, this takes a moment)...", flush=True)
    pck_hash, dll_hash = sha256(pck), sha256(dll)
    prev = load_provenance()
    # The top-level provenance may belong to a stable build while pck_recover_full/ holds the installed
    # beta, so the recovery's own record decides whether the extraction is current.
    state = REFRESH_STATE.read_text(encoding="utf-8") if REFRESH_STATE.exists() else ""
    pck_unchanged = pck_hash in (prev.get("pckSha256"), (json.loads(state).get("pckSha256") if state else None))         and PCK_DIR.exists()

    if args.skip_recovery or (pck_unchanged and not args.force_recovery):
        why = "--skip-recovery" if args.skip_recovery else "pck unchanged since last recovery"
        print(f"\n=== recovery skipped ({why}) ===")
        if not PCK_DIR.exists():
            raise SystemExit(f"{PCK_DIR} does not exist — a recovery is required at least once.")
    else:
        gdre = find_gdre(args.gdre)
        if not gdre or not gdre.exists():
            raise SystemExit(
                "GDRE Tools not found. Download a release and either pass --gdre <path>,\n"
                "set GDRE_TOOLS, or unpack it as ~/tools/GDRE_tools-<version>/gdre_tools.exe\n"
                "  https://github.com/GDRETools/gdsdecomp/releases")
        staging = PCK_DIR.parent / "pck_recover_new"
        shutil.rmtree(staging, ignore_errors=True)
        print(f"\n=== GDRE recovery ({gdre.name}) ===", flush=True)
        t0 = time.time()
        r = subprocess.run([str(gdre), "--headless", f"--recover={pck}", f"--output={staging}"])
        if r.returncode != 0 or not (staging / "images").exists():
            raise SystemExit(f"Recovery failed (exit {r.returncode}); left {staging} in place.")
        # Swap only once the new extraction looks sane, so a failed run never
        # destroys a working one.
        old = PCK_DIR.parent / "pck_recover_old"
        shutil.rmtree(old, ignore_errors=True)
        if PCK_DIR.exists():
            PCK_DIR.rename(old)
        staging.rename(PCK_DIR)
        shutil.rmtree(old, ignore_errors=True)
        print(f"--- recovery ok ({time.time()-t0:.0f}s)")

    # Warns only: the Concoct credit waits for this version's game code to be checked.
    if subprocess.run([sys.executable, str(ROOT / "tools" / "concoct_fingerprint.py"), "--game", str(game)], cwd=ROOT).returncode:
        print("\n!!! WARNING: the game code behind Concoct's Poison credit changed or could not be read. "
              "See tools/concoct_fingerprint.py. !!!\n")

    # Every content ID the source declares, for the ingest Lambda's off-game check.
    run_step("game ids", ["tools/extract_game_ids.py", "--game", str(game)])

    # Keep the data this refresh is about to overwrite, so the patch can be diffed
    # afterwards (tools/diff_game_data.py). Named by the version it was built from,
    # and never overwritten: after a half-finished refresh the provenance still
    # names the old version while the files are already partly new.
    rel = read_release_info(game)
    if (prev.get("gameVersion") and (ROOT / "card_data.json").exists()
            and not (diff_game_data.SNAPSHOTS / prev["gameVersion"]).exists()):
        diff_game_data.snapshot(prev["gameVersion"])
    # The same for what the site draws: the outgoing build's data and art, as game_art/ blobs and
    # game_builds/<version>.json, so runs of that build keep their own costs, text and art.
    if (prev.get("gameVersion") and (ROOT / "card_data.json").exists()
            and not (ROOT / game_builds.BUILDS_DIR / f"{prev['gameVersion']}.json").exists()):
        print(f"snapshot of the outgoing build {prev['gameVersion']}: "
              f"{game_builds.snapshot_build(prev['gameVersion'])}")

    # Assets before data: extract_card_data.py records relic imagePaths and
    # expects the files to already be there.
    run_step("portraits", ["tools/downscale_portraits.py"])
    run_step("relic/potion art + node icons", ["tools/downscale_art.py"])
    # extract_card_data.py still builds the *structure* -- which relics and
    # potions exist, and their imagePath into this repo's art folders. Its
    # re-derived text and vars are then overwritten from the game below, because
    # it reads DynamicVars as ints and ports the text grammar by hand, and both
    # were measurably wrong (Tank said "Take 0% more damage" where the game says
    # 50%).
    extract_out = run_step("card/relic data", ["tools/extract_card_data.py", str(dll)])
    # The game's own answer: ExportCards.cs formats every description with the
    # game's formatters and renders every card face through the game's card scene,
    # so the faces and the text stop being re-derivations.
    run_step("game data export", ["tools/export_game_data.py"])
    run_step("game data import", ["tools/import_game_data.py"])

    # Cards the game removed keep their last entry and art, so old runs still render.
    # The art comes from the repo folder when this runs in a worktree (the bakes above
    # may have dropped it from the worktree's copy).
    new_version = (rel or {}).get("version")
    old_version = prev.get("gameVersion")
    old_file = diff_game_data.SNAPSHOTS / (old_version or "-") / "card_data.json"
    if old_version and old_file.exists():
        cur = json.loads(CARD_DATA.read_text(encoding="utf-8"))
        ids, copied = carry_retired(json.loads(old_file.read_text(encoding="utf-8")), cur,
                                    ROOT, main_checkout())
        if ids:
            CARD_DATA.write_text(json.dumps(cur, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"retired cards carried forward: {len(ids)} {ids}; {len(copied)} art file(s)")
    else:
        print("retired cards: no previous snapshot, nothing to carry")

    # Regression gate: a field that vanished from many entries means the tooling broke.
    if new_version and old_version and old_version != new_version and old_file.exists():
        diff_game_data.snapshot(new_version)
        vanished_gate(old_version, new_version, args.allow_vanished)
    run_step("card chrome", ["tools/bake_card_chrome.py"])
    run_step("thumbnails", ["tools/bake_thumbs.py"])
    run_step("character portraits", ["tools/bake_char_icons.py"])
    # Only the prefixes this refresh re-baked, never every art folder.
    art_manifest.update(REFRESH_PREFIXES)

    problems, stats = completeness_report()
    # extract_card_data.py drops entries the localization doesn't know about
    # (a blank title renders worse than falling back to the prettified id), and
    # lists them indented under its "! skipped" line. import_game_data.py adds
    # the cards back from the game's own export, so only an ID still missing
    # now is a gap -- otherwise dropping it would hide the very skew this script
    # exists to catch.
    cards_now = json.loads((ROOT / "card_data.json").read_text(encoding="utf-8"))
    relics_now = json.loads((ROOT / "relic_data.json").read_text(encoding="utf-8"))
    still_missing = [ln.strip() for ln in extract_out.splitlines()
                     if ln.strip().startswith(("CARD.", "RELIC.", "POTION."))
                     and ln.strip() not in cards_now and ln.strip() not in relics_now]
    if still_missing:
        problems.append(f"skipped by extract_card_data.py and not in the game export: {still_missing}")
    # release_info.json (read above) is the game's real build identity (version +
    # commit + build date) -- its exe reports a placeholder 1.0.0.0. Record it
    # here so a later --stale check can compare versions instead of re-hashing
    # the 2 GB .pck. The hashes stay as ground truth; mtimes are the fallback
    # for installs without release_info.json.

    PROVENANCE.write_text(json.dumps({
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "gamePath": str(game),
        "gameVersion": (rel or {}).get("version"),
        "buildCommit": (rel or {}).get("commit"),
        "buildDate": (rel or {}).get("date"),
        "pckSha256": pck_hash,
        "pckModified": file_stamp(pck),
        "dllSha256": dll_hash,
        "dllModified": file_stamp(dll),
        "stats": stats,
        "problems": problems,
    }, indent=2), encoding="utf-8")

    if new_version:
        # This build's own snapshot (art by content hash + catalog); replaces one from an earlier refresh
        # of the same version, since a beta can change under its number.
        print(f"snapshot of {new_version}: {game_builds.snapshot_build(new_version, force=True)}")
        REFRESH_STATE.parent.mkdir(parents=True, exist_ok=True)
        REFRESH_STATE.write_text(json.dumps({"pckSha256": pck_hash, "gameVersion": new_version}), encoding="utf-8")
        diff_game_data.snapshot(new_version)
        if old_version and old_version != new_version and (diff_game_data.SNAPSHOTS / old_version).exists():
            print(f"\n=== what {new_version} changed ===")
            text = diff_game_data.report(old_version, new_version)
            out = diff_game_data.SNAPSHOTS / f"changes_{old_version}_to_{new_version}.txt"
            out.write_text(text + "\n", encoding="utf-8")
            print(text.split("\n== ")[0] + "\n" + "\n".join(
                ln for ln in text.splitlines() if ln.startswith("== ")))
            print(f"(full list: {out})")

    print("\n=== summary ===")
    print(json.dumps(stats, indent=2))
    if problems:
        print("\nINCOMPLETE — the generated data has gaps:")
        for p in problems:
            print("  !", p)
        print("\nIf the DLL is newer than pck_recover_full/, re-run without --skip-recovery.")
        raise SystemExit(1)
    print("\nAll cards and relics have text and art. Wrote", PROVENANCE.name)


if __name__ == "__main__":
    main()
