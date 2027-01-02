"""Print the morning digest email that was sent today, from its private copy in S3.

    python tools/read_digest.py [--latest] [--all] [--rebuild]

The digest Lambda keeps one copy per America/Chicago weekday under analytics/health/digest-sent/
(handler._keep_digest_copy). Read only: profile AWS_PROFILE, default sms-claude.

"Accepted by SES" (or SNS) is when that service took the email. It is not proof of delivery.

The first line is the status:
    OK          today's copy is here
    MISSING     no copy is dated today (--latest prints the newest one held)
    INCOMPLETE  today's text has no "Site total:" line or no Health heading, each on lines of its own
    UNREADABLE  AWS or a copy could not be read, so nothing can be said about today's
The last lines are the number check's last result (tools/daily_data_check.py). Exit code 0 only for OK.

--all prints every copy held, newest first, for reading trends. The status line and exit code are
still about today's.

--rebuild also builds the uploads part of the digest again from the stored upload results. That is not
what was sent, and it leaves out the site total, which is only known live.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "infra" / "lambda" / "ingest"), str(ROOT)]

import worktree_setup  # noqa: E402

BUCKET, REGION = "slay-my-stats-data", "us-west-2"
VENV_MARK = "SMST_READ_DIGEST_VENV"  # set on the second start, so it happens once
# Whole lines as the digest writes them, so the same words inside a feedback comment do not count.
SITE_TOTAL = re.compile(r"(?m)^Site total: \d+ runs, \d+ players\.\r?$")
HEALTH_HEADING = re.compile(r"(?m)^Health\r?\n-{6}\r?$")


def use_venv() -> None:
    """Start again under the main checkout's infra/.venv when this Python lacks boto3 or time zone data."""
    try:
        import boto3  # noqa: F401
        from zoneinfo import ZoneInfo
        ZoneInfo("America/Chicago")
        return
    except Exception:  # noqa: BLE001
        venv = worktree_setup.main_checkout(ROOT) / "infra" / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if os.environ.get(VENV_MARK) or not python.is_file():
            raise SystemExit(f"UNREADABLE: needs boto3 and tzdata (infra/requirements-dev.txt) in {venv}")
    done = subprocess.run([str(python), str(Path(__file__).resolve()), *sys.argv[1:]],
                          env={**os.environ, VENV_MARK: "1"})
    raise SystemExit(done.returncode)


def chicago(at: float) -> dt.datetime:
    from zoneinfo import ZoneInfo
    return dt.datetime.fromtimestamp(at, ZoneInfo("America/Chicago"))


def make_store(client=None):
    """The data bucket as handler.py reads it, with every write refused."""
    import handler

    class ReadOnlyStore(handler.S3Store):
        def __init__(self, s3):
            self._s3, self._bucket = s3, BUCKET

        def put(self, *args, **kwargs):
            raise PermissionError("read only")

        delete = presign_post = put

    if client is None:
        import boto3
        client = boto3.Session(profile_name=os.environ.get("AWS_PROFILE") or "sms-claude",
                               region_name=REGION).client("s3")
    return ReadOnlyStore(client)


def read_copies(store) -> tuple[list[dict], list[str]]:
    """(the copies held, what could not be read). An empty weekday slot is neither."""
    import handler
    import health
    copies, errors = [], []
    for weekday in range(7):
        key = f"{health.DIGEST_SENT_PREFIX}{weekday}.json.gz"
        try:
            got = store.get(key)
            if got is None:
                continue
            doc = handler._unpack(got[0])
            chicago(doc["at"])
            if not all(isinstance(doc[k], str) for k in ("transport", "subject", "text")):
                raise ValueError("not a digest copy")
            copies.append(doc)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{key}: {type(e).__name__}: {str(e)[:200]}")
    return copies, errors


def email_lines(copy: dict) -> list[str]:
    return [f"Accepted by {copy['transport'].upper()}: {chicago(copy['at']):%Y-%m-%d %H:%M %Z}",
            f"Subject: {copy['subject']}", ""]


def report(store, now: float, latest: bool = False, every: bool = False) -> tuple[str, list[str]]:
    """(status, the lines to print, status line first)."""
    copies, errors = read_copies(store)
    today = chicago(now).date()
    newest = max(copies, key=lambda d: d["at"], default=None)
    todays = newest if newest and chicago(newest["at"]).date() == today else None
    if todays:
        missing = [what for what, there in (("the Site total line", SITE_TOTAL.search(todays["text"])),
                                            ("the Health heading", HEALTH_HEADING.search(todays["text"])))
                   if not there]
        status = "INCOMPLETE" if missing else "OK"
        lines = [f"{status}: today's digest ({today})" + (f" lacks {' and '.join(missing)}" if missing else "")]
    elif errors:
        status = "UNREADABLE"
        lines = [f"{status}: could not tell whether today's digest ({today}) was kept"]
    else:
        status = "MISSING"
        held = f"the newest held is dated {chicago(newest['at']).date()}" if newest else "no copy is held"
        lines = [f"{status}: no copy dated {today}; {held}"]
    lines += [f"could not read {e}" for e in errors]
    shown = todays or (newest if latest else None)
    if every:
        for copy in sorted(copies, key=lambda d: d["at"], reverse=True):
            day = chicago(copy["at"]).date()
            label = "today's" if day == today else "NOT today's"
            lines += ["", f"=== {label} (dated {day}) ===", *email_lines(copy), copy["text"]]
    elif shown:
        lines += ["", *email_lines(shown)]
        if not todays:
            lines.append(f"=== NOT today's (dated {chicago(shown['at']).date()}) ===")
        lines.append(shown["text"])
    return status, lines


def rebuilt(store) -> list[str]:
    """The uploads part of the digest built again for the time of the last run, under its own label."""
    lines = ["", "=== REBUILT (NOT what was sent) ==="]
    try:
        import handler
        import health
        got = store.get(health.DIGEST_KEY)
        if got is None:
            return lines + [f"nothing to rebuild from: {health.DIGEST_KEY} is not there"]
        at = float(handler._unpack(got[0])["at"])
        subject, body = handler.build_digest(store, at)
        body = "\n".join(line for line in body.splitlines() if not line.startswith("Site total"))
        lines += [f"For the run of {chicago(at):%Y-%m-%d %H:%M %Z}", f"Subject: {subject}", "", body.rstrip()]
    except Exception as e:  # noqa: BLE001
        lines.append(f"could not rebuild: {type(e).__name__}: {str(e)[:200]}")
    return lines


def number_check(home: Path, now: float) -> list[str]:
    """The last result of tools/daily_data_check.py, marked STALE when it did not start today."""
    path = home / "local_data" / "daily_data_check" / "last.json"
    try:
        last = json.loads(path.read_text(encoding="utf-8"))
        started = dt.datetime.fromisoformat(last["started"])
        stale = "" if chicago(started.timestamp()).date() == chicago(now).date() else " STALE (not started today)"
    except Exception as e:  # noqa: BLE001
        return ["", f"Number check: could not read {path}: {type(e).__name__}"]
    return ["", f"Number check:{stale}",
            f"  status: {last.get('status')}" + (f", verdict: {last['verdict']}" if last.get("verdict") else ""),
            f"  started: {last['started']}", f"  commit: {last.get('commit') or 'unknown'}",
            f"  log: {last.get('log')}"]


def main(argv: list | None = None, store=None, now: float | None = None, home: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--latest", action="store_true", help="when today's copy is missing, print the newest held")
    parser.add_argument("--all", action="store_true", help="print every copy held, newest first")
    parser.add_argument("--rebuild", action="store_true", help="also print the uploads part built again")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # player names
    now = dt.datetime.now(dt.timezone.utc).timestamp() if now is None else now
    try:
        store = store or make_store()
        status, lines = report(store, now, args.latest, args.all)
    except Exception as e:  # noqa: BLE001
        status, lines = "UNREADABLE", [f"UNREADABLE: {type(e).__name__}: {str(e)[:200]}"]
    print("\n".join(lines))
    if args.rebuild and store is not None:
        print("\n".join(rebuilt(store)))
    print("\n".join(number_check(home or worktree_setup.main_checkout(ROOT), now)))
    return 0 if status == "OK" else 1


if __name__ == "__main__":
    use_venv()
    sys.exit(main())
