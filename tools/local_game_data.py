"""Which ignored local inputs the power curve tools need, and whether this checkout has them.

power_curve.py reads these when it is imported, so a checkout without them cannot even import it:
  - game_builds/v*.json  the game-build snapshots (the newest stable one supplies the card and relic data)
  - power_data.json      the per-encounter HP and attack data

Stdlib only and no import of power_curve, so tools/conftest.py (and a test runner) can load it by path before
anything is collected: `status()` returns ("present", []), ("absent", [names]) or ("partial", [missing names]).
"""
import filecmp
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Test modules whose import crashes without the inputs above (found by collecting without them).
# tools/test_local_game_data.py checks this list against what really happens.
DATA_DEPENDENT = tuple("tools/power_curve/" + n for n in (
    "test_ablate_boss_development.py",
    "test_act_readiness.py",
    "test_act_targets.py",
    "test_aligned_measured_readiness.py",
    "test_boss_development.py",
    "test_boss_healing_sensitivity.py",
    "test_boss_player_history.py",
    "test_boss_readiness.py",
    "test_bounded_readiness_goal.py",
    "test_checkpoint_interactions.py",
    "test_confirm_future_boss_runs.py",
    "test_data_coverage.py",
    "test_explain_boss_outcomes.py",
    "test_fight_demand.py",
    "test_freeze_boss_experiment.py",
    "test_measured_boss_readiness.py",
    "test_path_to_boss.py",
    "test_real_runs.py",
    "test_shadow_explanatory_grades.py",
    "test_six_character_boss_study.py",
    "test_validate_existing_readings.py",
))

# Single tests in an otherwise data-free module that import power_curve (through telemetry_report) inside
# the test body: "Class::test" within test_derive_telemetry.py.
DATA_DEPENDENT_TESTS = {
    "tools/power_curve/test_derive_telemetry.py": (
        "Throughput::test_a_card_played_for_free_still_costs_at_list_price",
        "Throughput::test_list_price_counts_what_the_plays_would_have_cost",
        "Joining::test_a_combat_the_log_missed_is_skipped_too",
        "Joining::test_a_fight_only_one_side_has_is_skipped_not_fatal",
        "Joining::test_an_event_fight_pairs_by_the_fight_not_the_event",
        "Joining::test_fights_are_paired_by_encounter_not_by_position",
    ),
}

SNAPSHOTS = "game_builds/v*.json"
POWER_DATA = "power_data.json"
# The format of power_data.json's monsters section, written by extract_power_data.py as "monstersFormat" (a file
# without it is format 1). Raise it when readers need something an older file lacks: they refuse an older one.
MONSTERS_FORMAT = 2
# Synced event logs and their runs, which some tests read (tools/power_curve/README.md). A release and the daily run
# mirror them from the repo folder (copy_run_logs), up to RUN_LOG_LIMIT bytes in all.
RUN_LOG_DIRS = ("tools/power_curve/telemetry_raw", "tools/power_curve/gamma_raw")
RUN_LOG_LIMIT = 300 * 1024 * 1024


class RunLogError(Exception):
    """copy_run_logs refused; nothing was written or deleted."""


def _is_link(p):
    """A symlink or (Windows) a junction."""
    return os.path.islink(p) or bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)


def _tree(folder):
    """(files, folders) below `folder`, deepest folders first. Refuses any link, so none is ever entered."""
    files, folders = [], []
    with os.scandir(folder) as entries:
        for entry in list(entries):
            path = Path(entry.path)
            if _is_link(path):
                raise RunLogError(f"{path} is a link; the run logs need plain folders and files.")
            if entry.is_dir():
                below = _tree(path)
                files += below[0]
                folders += [*below[1], path]
            else:
                files.append(path)
    return files, folders


def copy_run_logs(src_root, dst_root):
    """Make RUN_LOG_DIRS in `dst_root` hold exactly the files they hold in `src_root`: changed files are written
    beside their target and renamed over it, files the source lacks are deleted. Everything is checked first."""
    src_root, dst_root = Path(src_root), Path(dst_root)
    if os.path.samefile(src_root, dst_root):
        raise RunLogError(f"the run logs would be copied from {src_root} onto itself.")
    wanted = []
    for folder in RUN_LOG_DIRS:
        found = sorted(p for p in (src_root / folder).rglob("*") if p.is_file())
        if not found:
            raise RunLogError(f"{folder} in {src_root} holds no files. Sync it first (tools/power_curve/README.md).")
        wanted += found
    if sum(p.stat().st_size for p in wanted) > RUN_LOG_LIMIT:
        raise RunLogError(f"the run logs in {src_root} are over {RUN_LOG_LIMIT >> 20} MB; remove old logs from the "
                          "folders, or raise RUN_LOG_LIMIT in tools/local_game_data.py.")
    have, folders = [], []
    for folder in RUN_LOG_DIRS:
        path = dst_root
        for part in Path(folder).parts:
            path /= part
            if os.path.lexists(path) and _is_link(path):
                raise RunLogError(f"{path} is a link; it has to be a plain folder.")
        if path.is_dir():
            files, below = _tree(path)
            have += files
            folders += below
    pairs = [(p, dst_root / p.relative_to(src_root)) for p in wanted]
    keep = {os.path.normcase(to) for _, to in pairs}
    for old in have:
        if os.path.normcase(old) not in keep:
            old.unlink()
    for folder in folders:
        if not any(folder.iterdir()):
            folder.rmdir()
    for src, to in pairs:
        if to.is_file() and (os.path.samefile(src, to) or filecmp.cmp(src, to, shallow=False)):
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        tmp = to.with_name(to.name + ".copy-tmp")
        shutil.copy2(src, tmp)
        os.replace(tmp, to)


def status(root=None):
    """("present", []) when every input exists, ("absent", [all names]) when none does,
    ("partial", [the missing names]) otherwise."""
    root = Path(root) if root is not None else ROOT
    have = {
        SNAPSHOTS: any((root / "game_builds").glob("v*.json")) if (root / "game_builds").is_dir() else False,
        POWER_DATA: (root / POWER_DATA).is_file(),
    }
    missing = [name for name, ok in have.items() if not ok]
    if not missing:
        return "present", []
    return ("absent" if len(missing) == len(have) else "partial"), missing
