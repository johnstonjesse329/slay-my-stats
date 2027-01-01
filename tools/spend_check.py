"""This month's AWS spend against the kill-switch budget, read before a release builds or ships anything.

release.py calls `check` at the start of `run` and `merge` (`undo`, `run --continue` and `run` with no branches on an
active or deployed release only warn). The spend is the
`slay-my-stats-kill-switch` budget's actual spend (budgets DescribeBudget, free; never Cost Explorer). The release's
cost is an estimate, per stage, as if the free 100 GB of transfer were used up.
"""
import datetime
import json
import os
import subprocess
from pathlib import Path, PurePosixPath

import ship

BUDGET = "slay-my-stats-kill-switch"
LIMIT = 3.00
STOP_AT = 2.10   # 70% of LIMIT
STAGES = ("gamma", "prod")
BACKUP_GETS, REBUILD_GETS = 5_500, 10_000
USD_PER_1000_GETS = 0.0004
BACKUP_GB, REBUILD_GB = 0.7, 1.4
USD_PER_GB = 0.09


def _aws(args: list) -> str:
    """The stdout of one AWS CLI call. RuntimeError when it fails; its message never holds the account id."""
    env = dict(os.environ)
    ship.default_aws_profile(env)
    try:
        r = subprocess.run(["aws", *args], capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"aws {args[0]} {args[1]}: {type(e).__name__}") from None
    if r.returncode:
        raise RuntimeError(f"aws {args[0]} {args[1]} exit {r.returncode}")
    return r.stdout.strip()


def read_spend(aws=_aws) -> float:
    """The budget's actual spend this month, in dollars. RuntimeError when it cannot be read."""
    account = aws(["sts", "get-caller-identity", "--query", "Account", "--output", "text"])
    out = aws(["budgets", "describe-budget", "--region", "us-east-1", "--account-id", account,
               "--budget-name", BUDGET, "--output", "json"])
    try:
        spend = json.loads(out)["Budget"]["CalculatedSpend"]["ActualSpend"]
        if spend["Unit"] != "USD":
            raise ValueError
        return float(spend["Amount"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("the budget's answer held no actual spend in USD") from None


def stage_cost() -> tuple[float, float]:
    """(requests, transfer) in dollars for one stage."""
    return ((BACKUP_GETS + REBUILD_GETS) * USD_PER_1000_GETS / 1000, (BACKUP_GB + REBUILD_GB) * USD_PER_GB)


# What can make a deploy rebuild every stored run: deploy.profile_rebuild_inputs() reads these (and the known game IDs,
# which change with the data files and their builder).
REBUILD_FROM = ("run.py", "infra/lambda/ingest/*", "tools/power_curve/derive_telemetry.py", "tools/build_known_ids.py",
                "tools/deploy.py", "tools/rebuild_*", "*.json", "tools/*.json", "tools/game_builds_policy.json")


def may_rebuild(changed) -> bool:
    """Whether a release changing these files can rebuild runs. None (unknown) counts as yes."""
    return changed is None or any(PurePosixPath(f).full_match(p) for f in changed for p in REBUILD_FROM)


def check(say, log: Path, spend_ok: str = "", warn_only: bool = False, changed=None) -> bool:
    """Prints the spend lines. False when the release must stop. `log` gets a line each time `spend_ok` overrides."""
    rebuild = may_rebuild(changed)
    requests, transfer = stage_cost() if rebuild else (0.0, 0.0)
    expected = (requests + transfer) * len(STAGES)
    try:
        actual, why = read_spend(), ""
    except RuntimeError as e:
        actual, why = None, str(e)
    say(f"spend: this month (budget {BUDGET}): " + (f"${actual:.2f}" if actual is not None else f"UNREADABLE ({why})"))
    say(f"spend: limit ${LIMIT:.2f}, a release stops above ${STOP_AT:.2f} (70%)")
    if not rebuild:
        say("spend: nothing in this release can rebuild runs, so no rebuild or backup is counted")
    for stage in STAGES if rebuild else ():
        say(f"spend: ESTIMATE {stage}: {BACKUP_GETS:,} backup + {REBUILD_GETS:,} rebuild GETs ${requests:.4f}, "
            f"{BACKUP_GB} GB backup + {REBUILD_GB} GB rebuild transfer ${transfer:.3f}")
    say(f"spend: ESTIMATE this release: ${expected:.2f}")
    if actual is None:
        problem = "the month's spend could not be read"
    elif actual + expected > STOP_AT:
        problem = f"${actual:.2f} spent + ${expected:.2f} estimated is over ${STOP_AT:.2f}"
    else:
        return True
    if warn_only:
        say(f"spend: WARNING: {problem}. Going on.")
        return True
    if spend_ok.strip():
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {problem}; --spend-ok: {spend_ok.strip()}\n")
        say(f"spend: {problem}. Going on: --spend-ok \"{spend_ok.strip()}\" (logged in {log}).")
        return True
    say(f"spend: STOP: {problem}. To go on anyway: --spend-ok \"<reason>\"")
    return False
