"""
tools/rebuild.py — Rebuild profiles and recount the site stats inside AWS.

Runs the stage's rebuild Lambda (RebuildFunction), which re-parses each player's
raw uploads through worker Lambdas next to the data, then a second pass that only
refreshes every player's multiplayer links (nothing is re-parsed; the links of
ambiguous games use the clock gaps the first pass linked), then recounts users/_stats.json.gz and every
seed index. The biggest profile took 28 s from a laptop, mostly S3 round trips;
there it is a fraction of that. Waits for the result and prints it.

Usage:
    python tools/rebuild.py --env gamma
        Rebuild every profile (a full pass, then a links-only pass) and recount the stats.
    python tools/rebuild.py --env prod --steam-id 76561198000000001
        Rebuild only that player (repeat the flag for more), then recount.
    python tools/rebuild.py --env gamma --stats-only
        Only recount the stats.

    --passes <n>         One full rebuild plus n-1 links-only passes (default 2).
    --allow-drop ts,ts   Start times of published runs a rebuild may remove (needs --steam-id).
                         A rebuild that would remove any other published run refuses for that
                         player and writes nothing; a dry run lists the runs it would remove.
    --dry-run            Report what would change without writing (no recount;
                         full pass only).

Uses the active AWS profile ($env:AWS_PROFILE). It needs lambda:InvokeFunction on
the coordinator, which the owner-managed profile has. The offline fallbacks are
tools/rebuild_profiles.py and tools/rebuild_stats.py.
"""

import argparse
import json
import os
import sys

STACKS = {"prod": "SlayMyStatsStack", "gamma": "SlayMyStatsGammaStack"}
REGION = "us-west-2"


def function_name(session, stack: str) -> str:
    """The coordinator's name, from the stack's RebuildFunctionName output."""
    cfn = session.client("cloudformation")
    outputs = cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    for o in outputs:
        if o["OutputKey"] == "RebuildFunctionName":
            return o["OutputValue"]
    sys.exit(f"{stack} has no RebuildFunctionName output: deploy this change to it first.")


def show(summary: dict) -> None:
    for i, p in enumerate(summary.get("passes", []), 1):
        if p.get("links"):
            print(f"Pass {i} (links only): {p['rebuilt']} refreshed, {len(p['failed'])} failed")
        else:
            print(f"Pass {i}: {p['rebuilt']} rebuilt, {len(p['failed'])} failed, "
                  f"{p['held']} held ({p.get('heldKept', 0)} already published, kept), {p['dropped']} dropped"
                  + (f", {p['noProfile']} with nothing to build a profile from" if p.get("noProfile") else ""))
            if p.get("skipReasons"):
                print("  left out of those, by reason: "
                      + ", ".join(f"{why} {n}" for why, n in sorted(p["skipReasons"].items())))
        for slug, ts in (p.get("proposedDrops") or {}).items():
            print(f"  {slug}: would remove published run(s) {', '.join(str(t) for t in ts)}")
        for f in p["failed"]:
            print(f"  {f['slug']}: {f['message']}")
        for w in p.get("slowest", []):
            steps = ", ".join(f"{k} {v}" for k, v in w["timings"].items() if k != "total")
            print(f"  slowest {w['steamId']}: {w['seconds']} s ({steps})")
    s = summary.get("stats")
    if s:
        print(f"Stats: {s['players']} players, {s['allRuns']} runs ({s['solo']} solo, {s['multi']} multiplayer)")
    print(f"{summary.get('elapsedSeconds')} s")


def main(argv=None):
    p = argparse.ArgumentParser(description="Rebuild profiles and stats in AWS.")
    p.add_argument("--env", choices=sorted(STACKS), required=True)
    p.add_argument("--steam-id", action="append", default=[])
    p.add_argument("--stats-only", action="store_true")
    p.add_argument("--passes", type=int, default=2)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-drop", default="", help="comma-separated start times of runs a rebuild may remove")
    a = p.parse_args(argv)
    try:
        allow_drop = [int(t) for t in a.allow_drop.split(",") if t.strip()]
    except ValueError:
        sys.exit("--allow-drop takes start times (integers) separated by commas.")
    if allow_drop and not a.steam_id:
        sys.exit("--allow-drop needs --steam-id: name the player whose runs may go.")

    import boto3
    from botocore.config import Config
    session = boto3.Session(profile_name=os.environ.get("AWS_PROFILE"), region_name=REGION)
    name = function_name(session, STACKS[a.env])
    event = {"passes": a.passes, "dryRun": a.dry_run}
    if allow_drop:
        event["allowDrop"] = allow_drop
    if a.stats_only:
        event["statsOnly"] = True
    elif a.steam_id:
        event["steamIds"] = a.steam_id
    else:
        event["all"] = True
    print(f"Invoking {name} ({a.env}) with {json.dumps(event)}", flush=True)
    client = session.client("lambda", config=Config(read_timeout=900, retries={"max_attempts": 1}))
    resp = client.invoke(FunctionName=name, InvocationType="RequestResponse", Payload=json.dumps(event).encode())
    out = json.loads(resp["Payload"].read() or b"null")
    if resp.get("FunctionError"):
        sys.exit(f"The rebuild failed: {(out or {}).get('errorMessage', out)}")
    show(out)


if __name__ == "__main__":
    main()
