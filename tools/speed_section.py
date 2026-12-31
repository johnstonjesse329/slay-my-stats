"""
The digest's Page speed section, built by hand from downloaded access logs.

    aws s3 sync s3://<prefix>-access-logs/site/ logs/
    python tools/speed_section.py logs/ 2026-11-16 2026-11-17 --out speed.html

Prints the full tables (the digest only logs them) and writes the email's short HTML
section to --out, through the same code as the Lambda (speed.py, digest_html.py). The week shown ends on the latest day given, and
the week before it is compared only for the days given. The Lambda's read limits on
log size, files and time don't apply here; its report limits do.
"""
import argparse
import datetime
import gzip
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "infra" / "lambda" / "ingest"))
import digest_html  # noqa: E402
import speed  # noqa: E402
import views  # noqa: E402


def build(folder: pathlib.Path, days: list[str]) -> tuple[str, str]:
    """(full text, email HTML) of the section for those days' rows in the logs under `folder`."""
    collectors = {day: speed.Collector(day) for day in days}
    for f in sorted(folder.rglob("*.gz")):
        with gzip.open(f, "rt", encoding="utf-8", errors="replace") as lines:
            for row in views.log_rows(lines):
                if row.get("date") in collectors:
                    collectors[row["date"]].add(row)
    for c in collectors.values():
        if c.failed:
            raise SystemExit(f"page speed failed: {c.failed}")
    rejected = sum(c.rejected for c in collectors.values())
    if rejected:
        print(f"{rejected:,} report(s) could not be read", file=sys.stderr)
    report = speed.summary([{"day": d, "speed": c.result()} for d, c in collectors.items()], max(days))
    body = digest_html.speed_section(report)
    html = ('<!doctype html><html><head><meta charset="utf-8"></head><body style="font-family:Segoe UI,'
            'Helvetica,Arial,sans-serif;font-size:14px"><table width="100%" cellpadding="0" cellspacing="0" '
            f'style="max-width:780px">{body}</table></body></html>')
    return speed.format_text(report), html


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=pathlib.Path)
    ap.add_argument("days", nargs="+", type=lambda d: datetime.date.fromisoformat(d).isoformat())
    ap.add_argument("--out", type=pathlib.Path, required=True)
    args = ap.parse_args(argv)
    text, html = build(args.folder, args.days)
    args.out.write_text(html, encoding="utf-8")
    print(f"Page speed\n----------\n{text}")


if __name__ == "__main__":
    main()
