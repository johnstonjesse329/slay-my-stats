"""
tools/refresh_fight_demand.py: pull the live rating cutoffs into the main checkout's fight_demand.json.

    python tools/refresh_fight_demand.py          fetch, validate, replace fight_demand.json, print one line
    python tools/refresh_fight_demand.py --help   this text; no AWS, nothing written

The ingest Lambda rebuilds the cutoffs nightly into s3://slay-my-stats-data/users/_fight-demand.json.gz and
live pages read them from there. The copy the site build embeds (fight_demand.json, the fallback when that
fetch fails) is gitignored and lives in the main checkout, so it ages silently. This tool makes one S3
get_object (profile sms-claude unless AWS_PROFILE or AWS_ACCESS_KEY_ID is set), checks the shape, adds
  "fetched": {"s3_last_modified": <ISO UTC, from the same response>, "at": <ISO UTC>}
and replaces the file atomically (temp file + os.replace): a bad download leaves the old file alone.

The freshness rule lives here too, shared by tools/preview.py, tools/deploy.py and build_site.py: fresh means
fetched.s3_last_modified is within 3 days and not in the future. build_site.py refuses to build otherwise;
SMS_ALLOW_STALE_CUTOFFS=1 overrides it (emergency deploys), with a loud warning naming the age.
"""
import sys

if __name__ == "__main__" and any(a in ("-h", "--help") for a in sys.argv[1:]):
    print(__doc__.strip())
    sys.exit(0)

import datetime
import gzip
import json
import os
import tempfile
from pathlib import Path

BUCKET = "slay-my-stats-data"
KEY = "users/_fight-demand.json.gz"
DEFAULT_PROFILE = "sms-claude"
MAX_AGE = datetime.timedelta(days=3)
COMMAND = "python tools/refresh_fight_demand.py"


class RefreshError(Exception):
    pass


def main_checkout_file() -> Path:
    """fight_demand.json in the main checkout (where every worktree borrows it from)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import deploy
    return deploy.main_checkout() / "fight_demand.json"


def _utc(text) -> datetime.datetime:
    """An ISO timestamp with a zone, as UTC. ValueError when it is not one."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("no time zone")
    return when.astimezone(datetime.timezone.utc)


def _age_text(age: datetime.timedelta) -> str:
    hours = age.total_seconds() / 3600
    return f"{hours / 24:.1f} days" if hours >= 48 else f"{hours:.1f} hours"


def freshness(path: Path, now: datetime.datetime | None = None) -> tuple[bool, str]:
    """(fresh, message) for the cutoffs file. The message always names the age when it is known and the
    refresh command when the file is not fresh."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    fix = f"Refresh with: {COMMAND}"
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, f"{path} is missing (no cutoffs to grade runs with). {fix}"
    except (OSError, ValueError) as e:
        return False, f"{path} is unreadable ({e}). {fix}"
    fetched = doc.get("fetched") if isinstance(doc, dict) else None
    try:
        if not isinstance(fetched, dict):
            raise ValueError("no fetched block")
        stamp = _utc(fetched.get("s3_last_modified"))
    except ValueError as e:
        return False, (f"{path} has a missing or malformed 'fetched.s3_last_modified' ({e}), so its age is "
                       f"unknown. {fix}")
    age = now - stamp
    if age < datetime.timedelta(0):
        return False, (f"{path} says the cutoffs were made {_age_text(-age)} in the future "
                       f"({stamp.isoformat()}); its age cannot be trusted. {fix}")
    if age > MAX_AGE:
        return False, f"the rating cutoffs in {path} are {_age_text(age)} old (limit 3 days). {fix}"
    return True, f"cutoffs are {_age_text(age)} old"


def _two_numbers(value) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in value))


def _valid_cuts_block(block) -> bool:
    return isinstance(block, dict) and _two_numbers(block.get("guard")) and _two_numbers(block.get("pace"))


def validate(doc) -> None:
    """RefreshError unless doc has the shape the site reads."""
    if not isinstance(doc, dict):
        raise RefreshError("the download is not a JSON object")
    enc = doc.get("encounters")
    if not isinstance(enc, dict) or not enc:
        raise RefreshError("'encounters' is missing, empty or not an object")
    bad = [k for k, v in enc.items() if not isinstance(v, dict) or not isinstance(v.get("tiers"), list)]
    if bad:
        raise RefreshError(f"{len(bad)} encounter(s) have no 'tiers' list (first: {bad[0]})")
    cuts = doc.get("cuts")
    if not isinstance(cuts, dict):
        raise RefreshError("'cuts' is missing or not an object")
    acts = cuts.get("acts")
    if not (isinstance(acts, list) and len(acts) == 3 and all(_valid_cuts_block(a) for a in acts)):
        raise RefreshError("'cuts.acts' is not 3 entries each with 'guard' and 'pace' as 2 numbers")
    if not _valid_cuts_block(cuts.get("run")):
        raise RefreshError("'cuts.run' lacks 'guard' and 'pace' as 2 numbers")


def write_atomic(path: Path, doc: dict) -> None:
    """Temp file next to path, then os.replace; any failure leaves the old file as it was."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def refresh(path: Path | None = None, client=None, now: datetime.datetime | None = None) -> str:
    """Fetch, validate and replace `path`; returns the one-line summary. RefreshError on any failure."""
    path = Path(path) if path else main_checkout_file()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        if client is None:
            import boto3
            profile = None if (os.environ.get("AWS_PROFILE") or os.environ.get("AWS_ACCESS_KEY_ID")) else DEFAULT_PROFILE
            client = boto3.Session(profile_name=profile).client("s3")
        resp = client.get_object(Bucket=BUCKET, Key=KEY)
        modified = resp["LastModified"]
        body = resp["Body"].read()
    except Exception as e:
        raise RefreshError(f"could not fetch s3://{BUCKET}/{KEY} ({type(e).__name__}: {e})") from e
    try:
        doc = json.loads(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)
    except (OSError, ValueError) as e:
        raise RefreshError(f"the download is not readable JSON ({e})") from e
    validate(doc)
    modified = modified.astimezone(datetime.timezone.utc)
    doc["fetched"] = {"s3_last_modified": modified.isoformat(), "at": now.isoformat()}
    write_atomic(path, doc)
    return f"fight_demand: source LastModified {modified.isoformat()} ({_age_text(now - modified)} old), wrote {path}"


def refresh_or_keep(path: Path | None = None) -> None:
    """The preview/deploy step: refresh; if that fails but the file is still fresh, warn and go on; else
    exit 1 with the message."""
    path = Path(path) if path else main_checkout_file()
    try:
        print(refresh(path), flush=True)
    except RefreshError as e:
        fresh, message = freshness(path)
        if fresh:
            print(f"warning: cutoff refresh failed ({e}); keeping the existing file: {message}", file=sys.stderr)
        else:
            sys.exit(f"ERROR: cutoff refresh failed ({e}); {message}")


def main() -> int:
    try:
        print(refresh())
    except RefreshError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
