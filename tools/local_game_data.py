"""Which ignored local inputs the power curve tools need, and whether this checkout has them.

power_curve.py reads these when it is imported, so a checkout without them cannot even import it:
  - game_builds/v*.json  the game-build snapshots (the newest stable one supplies the card and relic data)
  - power_data.json      the per-encounter HP and attack data

Stdlib only and no import of power_curve, so tools/conftest.py (and a test runner) can load it by path before
anything is collected: `status()` returns ("present", []), ("absent", [names]) or ("partial", [missing names]).
"""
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
