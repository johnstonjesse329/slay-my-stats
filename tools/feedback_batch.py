"""Work through site feedback in batches: pull, triage, then resolve approved notes once the fix is live.

    python tools/feedback_batch.py pull              # open production notes -> batch.json (--env gamma|both for old gamma notes)
    python tools/feedback_batch.py queue             # active counts and group checkpoints
    python tools/feedback_batch.py queue --group charts  # IDs and status for one group
    python tools/feedback_batch.py queue --env prod --ids  # scoped IDs without report text
    python tools/feedback_batch.py detail --id FB-42      # selected report details as JSON lines
    python tools/feedback_batch.py record-candidate --help
    python tools/feedback_batch.py record-review --help
    python tools/feedback_batch.py report            # the batch as markdown, grouped by theme
    python tools/feedback_batch.py evidence          # the tl;dr table with screenshots (REPORT.md)
    python tools/feedback_batch.py review            # per-page checklist: where to look, how to answer
    python tools/feedback_batch.py resolve           # dry run: what approved entries would close
    python tools/feedback_batch.py resolve --apply   # write the resolutions to the feedback table
    python tools/feedback_batch.py resolve --env gamma [--apply] # old gamma notes (dry run prints each full close note)
    python tools/feedback_batch.py link              # dry run: the mainline commit each approved note shipped in
    python tools/feedback_batch.py link --apply      # record those commits (resolve then files them as resolved_in)
    python tools/feedback_batch.py link --set FB-42=abc1234 --apply  # name the commit yourself
    python tools/feedback_batch.py backlog --id FB-42 --reason "..."  # dry run: put a note in the backlog
    python tools/feedback_batch.py backlog --id FB-42 --off --apply   # take it back out
    python tools/feedback_batch.py reply --env prod --id FB-42 --text "..."  # dry run; --apply posts as the admin
    python tools/feedback_batch.py replies --env prod --id FB-42             # list a note's replies
    python tools/feedback_batch.py hide --env prod --reply <reply id> [--off] [--apply]   # hiding also clears its reports
    python tools/feedback_batch.py ask --env prod --id FB-42 --text "..." [--apply]       # ask the author for more info (Needs info)
    python tools/feedback_batch.py ask --env prod --id FB-42 --off [--apply]              # take Needs info off, no reply
    python tools/feedback_batch.py reports --env prod                                      # notes with reported replies
    python tools/feedback_batch.py clear-reports --env prod --reply <reply id> [--apply]   # reports dealt with
    python tools/feedback_batch.py follow-backfill --env prod [--apply]       # counts first, then write
    (reply/hide/ask/clear-reports and production resolve act as ownerSteamId from cdk.context.json, or --as <steam id>; --env is always required)

Needs AWS credentials for intake and resolution. Pull and resolve default to production;
the feedback table still holds the old gamma notes, reached with --env gamma. Pull keeps triage
fields when rerun and records each note's source. Check a fix on a local preview
(python build_site.py, then python tools/serve_site.py). Resolve a production note only once the
fix is live and the close note is approved; nothing is written without --apply. Backlog works on
both, like the inbox's Backlog button, since it ships nothing.

Each entry carries triage fields to fill in:
    group      theme the note belongs to ("mobile charts", "fool missing", ...)
    plan       one line on what the fix is
    status     new -> planned -> built -> approved   (or declined / duplicate)
    commit     the commit that shipped it (outcome done, optional)
    close_note what changed, or why not -- visible to everyone who can read the note
    duplicate_of  id of the note it repeats (outcome duplicate)

`resolve` closes only entries whose status is approved/declined/duplicate, through the same
validation, _resolve and conditional write the Lambda uses, so the notes end up as if closed
from the inbox, and a note someone changed meanwhile is skipped, not overwritten. Entries of the other
env, and duplicate links across envs, are skipped.
"""
import argparse
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "infra" / "lambda" / "ingest"))
import feedback  # noqa: E402

TABLE = "slay-my-stats-feedback"
ENV = "prod"  # the default: the live site's notes
OLD_ENV = "gamma"  # the retired test site's notes, still in the table
BATCH = ROOT / "local_data" / "feedback" / "batch.json"
STATUS_OUTCOME = {"approved": "done", "declined": "declined", "duplicate": "duplicate"}
DETAIL_FIELDS = ("comment", "url", "target", "group", "status", "plan", "acceptance")
VALIDATION_FAILURE_LIMIT = 2


def _db():
    import boto3
    return boto3.client("dynamodb")


def _load():
    return json.loads(BATCH.read_text(encoding="utf-8")) if BATCH.exists() else {"entries": []}


def _save(batch):
    BATCH.parent.mkdir(parents=True, exist_ok=True)
    pending = BATCH.with_suffix(".tmp")
    pending.write_text(json.dumps(batch, indent=2, ensure_ascii=False), encoding="utf-8")
    pending.replace(BATCH)


def _target(note):
    t = note.get("target", {})
    return {"kind": t.get("kind"), "selector": t.get("selector", ""), "text": (t.get("text") or "")[:120],
            "viewport": t.get("viewport", {})}


def tag(e):
    """The note's stable id (FB-n, assigned by the feedback Lambda) or, before it had one, the batch's own #n."""
    return f"FB-{e['seq']}" if e.get("seq") else f"#{e['n']}"


def _source(entry):
    # Batch files created before production intake only contained Gamma notes.
    return entry.get("env", OLD_ENV)


def pull(source=ENV):
    batch = _load()
    known = {(_source(e), e["id"]): e for e in batch["entries"]}
    next_number = max((e["n"] for e in batch["entries"]), default=0) + 1
    added = 0
    db = _db()
    sources = (OLD_ENV, ENV) if source == "both" else (source,)
    for env in sources:
        for note in feedback.all_notes(db, TABLE, env):
            inbox_status = "resolved" if note.get("resolved") else "backlog" if note.get("backlog") else "open"
            entry = known.get((env, note["id"]))
            if entry is not None:
                entry["env"] = env
                entry["inbox_status"] = inbox_status
                if note.get("seq"):
                    entry["seq"] = note["seq"]
                continue
            if inbox_status != "open":
                continue
            batch["entries"].append({
                "n": next_number, "seq": note.get("seq"), "id": note["id"], "author": note.get("author"),
                "env": env, "inbox_status": inbox_status, "created": note.get("created"),
                "category": note.get("category", ""),
                "url": note.get("url", ""), "target": _target(note), "comment": note["comment"],
                "group": "", "plan": "", "status": "new", "commit": "", "close_note": "", "duplicate_of": "",
            })
            next_number += 1
            added += 1
    batch["entries"].sort(key=lambda e: e["created"] or 0)
    _save(batch)
    print(f"{added} new, {len(batch['entries'])} in {BATCH}")


def _queue_checkpoint(entry):
    status = entry.get("status")
    if status == "blocked":
        return "blocked"
    if _source(entry) == OLD_ENV and status in STATUS_OUTCOME:
        return "ready to close"
    decision = entry.get("owner_decision")
    # Older batch records may contain an informal owner decision.
    decision = decision if isinstance(decision, dict) else {}
    # "gamma_commit" is what records written before local previews called the reviewed commit.
    deployed = entry.get("preview_commit") or entry.get("gamma_commit")
    if deployed and (decision.get("preview_commit") or decision.get("gamma_commit")) == deployed:
        if decision.get("action") == "change":
            return "reopened"
        if _source(entry) == "prod" and decision.get("action") == "ok":
            return "waiting for production"
    if deployed:
        return "waiting for owner"
    if entry.get("integration_commit"):
        return "integration"
    if entry.get("commit"):
        verdict = entry.get("agent_review")
        if verdict == "pass":
            return "candidate"
        if verdict in ("changes-requested", "inconclusive"):
            return "validation failed"
        return "verification pending"
    if decision.get("action") == "change":
        return "reopened"
    if entry.get("branch") or entry.get("worktree"):
        return "assigned"
    return "queued"


def queue(group=None, source="both", show_ids=False):
    """Summarize active work from the local batch without printing report contents."""
    entries = [
        e for e in _load()["entries"]
        if _is_open(e) and (source == "both" or _source(e) == source)
    ]
    if group is not None:
        entries = [e for e in entries if (e.get("group") or "") == group]

    sources = Counter(_source(e) for e in entries)
    source_counts = ", ".join(f"{source} {count}" for source, count in sorted(sources.items()))
    print(f"{len(entries)} active" + (f" ({source_counts})" if sources else ""))

    if group is not None:
        for e in entries:
            print(f"- {tag(e)} [{_source(e)}] {e.get('status') or 'new'} ({_queue_checkpoint(e)})")
        return

    groups = {}
    for e in entries:
        groups.setdefault(e.get("group") or "", []).append(e)
    for name, group_entries in sorted(groups.items()):
        checkpoints = Counter(map(_queue_checkpoint, group_entries))
        counts = ", ".join(f"{count} {stage}" for stage, count in sorted(checkpoints.items()))
        print(f"- {name or '(untriaged)'}: {counts}")
        if show_ids:
            for stage in sorted(checkpoints):
                ids = ", ".join(f"{tag(e)} [{_source(e)}]" for e in group_entries if _queue_checkpoint(e) == stage)
                print(f"  {stage}: {ids}")


def _is_open(entry):
    return entry.get("status") != "closed" and entry.get("inbox_status", "open") == "open"


def _select_entries(batch, tags):
    entries = {tag(e): e for e in batch["entries"]}
    missing = [report_id for report_id in tags if report_id not in entries]
    if missing:
        sys.exit(f"Unknown report IDs: {', '.join(missing)}")
    return [entries[report_id] for report_id in dict.fromkeys(tags)]


def detail(tags, fields):
    """Print one JSON line per requested report with only the requested fields."""
    for entry in _select_entries(_load(), tags):
        row = {"tag": tag(entry), "env": _source(entry)}
        row.update((field, entry[field]) for field in fields if field in entry and field not in row)
        print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))


def _commit_sha(ref):
    result = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
                            cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        sys.exit(f"Unknown commit: {ref}")
    return result.stdout.strip()


def _handoff_path(path):
    handoff = (ROOT / path).resolve()
    directory = ROOT / "local_data" / "feedback" / "handoffs"
    if not handoff.is_relative_to(directory.resolve()) or not handoff.is_relative_to(ROOT) or not handoff.is_file():
        sys.exit("Use an existing handoff under local_data/feedback/handoffs.")
    return handoff.relative_to(ROOT).as_posix()


def _pending_entries(batch, tags):
    entries = _select_entries(batch, tags)
    for entry in entries:
        if (not _is_open(entry) or entry.get("status") in (*STATUS_OUTCOME, "blocked")
                or entry.get("preview_commit") or entry.get("gamma_commit") or entry.get("integration_commit")):
            sys.exit(f"{tag(entry)} has a later checkpoint or is outside the active fix scope.")
    return entries


def _matches_commit(entry, commit):
    recorded = entry.get("commit")
    return bool(recorded and commit.startswith(recorded))


def record_candidate(tags, base_ref, commit_ref, checks, handoff_path):
    batch = _load()
    entries = _pending_entries(batch, tags)
    base, commit = _commit_sha(base_ref), _commit_sha(commit_ref)
    handoff = _handoff_path(handoff_path)
    ancestry = subprocess.run(["git", "merge-base", "--is-ancestor", base, commit], cwd=ROOT, capture_output=True)
    if base == commit or ancestry.returncode:
        sys.exit("Candidate must add work on top of its recorded base.")
    for entry in entries:
        roles = entry.setdefault("handoffs", {})
        if not _matches_commit(entry, commit):
            entry.pop("agent_review", None)
            roles.pop("review", None)
        entry.update(status="built", base_commit=base, commit=commit, checks=checks)
        roles["implementation"] = handoff
    _save(batch)
    print(f"Candidate {commit[:12]} recorded for {', '.join(map(tag, entries))}")


def record_review(tags, commit_ref, verdict, handoff_path, reason=None):
    if verdict != "pass" and not (reason or "").strip():
        sys.exit("Give a one-line --reason for failed or inconclusive verification.")
    batch = _load()
    entries = _pending_entries(batch, tags)
    commit = _commit_sha(commit_ref)
    handoff = _handoff_path(handoff_path)
    for entry in entries:
        if not _matches_commit(entry, commit):
            sys.exit(f"{tag(entry)} does not have candidate {commit[:12]} recorded.")
        for attempt in entry.get("validation_failures", []):
            if attempt["handoff"] == handoff and (attempt["commit"], attempt["verdict"]) != (commit, verdict):
                sys.exit(f"Use a new handoff for the new verification of {tag(entry)}.")
    for entry in entries:
        entry["agent_review"] = verdict
        entry.setdefault("handoffs", {})["review"] = handoff
        if verdict == "pass":
            continue
        failures = entry.setdefault("validation_failures", [])
        if not any(attempt["handoff"] == handoff for attempt in failures):
            failures.append({"commit": commit, "handoff": handoff, "verdict": verdict, "reason": reason})
        if len(failures) >= VALIDATION_FAILURE_LIMIT:
            entry.update(status="blocked", blocker=reason)
    _save(batch)
    print(f"Review {verdict} for {commit[:12]} recorded for {', '.join(map(tag, entries))}")
    blocked = [tag(e) for e in entries if e.get("status") == "blocked"]
    if blocked:
        print(f"Human decision required after {VALIDATION_FAILURE_LIMIT} failed attempts: {', '.join(blocked)}")


def report():
    groups = {}
    for e in _load()["entries"]:
        groups.setdefault(e["group"] or "(untriaged)", []).append(e)
    for name, entries in sorted(groups.items()):
        print(f"\n## {name} ({len(entries)})")
        for e in entries:
            where = e["target"]["selector"] or "whole page"
            print(f"- {tag(e)} [{_source(e)}, {e['status']}] {e['category'] or '-'} · {e['url']} · {where}")
            print(f"    {e['comment'][:220]}")
            if e["plan"]:
                print(f"    plan: {e['plan']}")


SITE_COMMIT_URL = "https://github.com/johnstonjesse329/slay-my-stats/commit/"


def _commit_exists(sha):
    return subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=ROOT,
                          capture_output=True).returncode == 0


def resolve(apply, tags=(), env=ENV, admin=None):
    """Close approved/declined/duplicate entries of one env (production unless named). Nothing is written
    without apply, and a production note is closed only once its fix is live. Prod closes act as the admin (--as, else ownerSteamId), the same as reply."""
    batch, closed = _load(), 0
    actor = _admin_id(admin) if apply and env == "prod" else None
    db = _db() if apply else None
    ids = {e["id"] for e in batch["entries"] if _source(e) == env}
    for e in batch["entries"]:
        if tags and tag(e) not in tags:
            continue
        outcome = STATUS_OUTCOME.get(e["status"])
        if not outcome:
            continue
        if _source(e) != env:
            print(f"{tag(e)} skipped: a {_source(e)} note, not {env} (use --env {_source(e)})")
            continue
        commit = e["commit"]
        if commit and feedback.COMMIT.fullmatch(commit.strip().lower()):  # batch entries hold a bare site-repo hash
            commit = SITE_COMMIT_URL + commit.strip().lower()
        fields = {"outcome": outcome, "close_note": e["close_note"], "resolved_in": commit,
                  "duplicate_of": e["duplicate_of"]}
        try:
            fields = feedback._outcome(fields)
            feedback.check_done_note(fields, e["category"] or None)
        except feedback.Refused as refused:
            print(f"{tag(e)} skipped: {refused.message}")
            continue
        except ValueError:
            print(f"{tag(e)} skipped: invalid close fields")
            continue
        sha = fields["resolved_in"].removeprefix(SITE_COMMIT_URL)  # mod-repo URLs stay as they are: no local check
        if fields["resolved_in"].startswith(SITE_COMMIT_URL) and not _commit_exists(sha):
            print(f"{tag(e)} skipped: commit {sha} is not in this repo")
            continue
        if fields["duplicate_of"] and fields["duplicate_of"] not in ids:
            print(f"{tag(e)} skipped: duplicate_of is not a {env} note in this batch")
            continue
        print(f"{tag(e)} [{env}] -> {outcome}: {fields['close_note']}")
        if apply:
            try:
                who = actor or e["author"]
                feedback._change(db, TABLE, env, e["id"], who,
                                 lambda note: feedback._changed(note, lambda n: feedback._resolve(n, who, True, fields)))
            except feedback.Refused as refused:
                print(f"{tag(e)} skipped: {refused.message}")
                continue
            e["status"] = "closed"
        closed += 1
    if apply:
        _save(batch)
    rerun = " ".join(["--env", env] + [f"--id {t}" for t in tags] + ["--apply"])
    print(f"{closed} {'closed' if apply else f'would close (rerun with {rerun})'}")


def _on_ref(sha, ref):
    return subprocess.run(["git", "merge-base", "--is-ancestor", sha, ref], cwd=ROOT,
                          capture_output=True).returncode == 0


def _mentions(entry_tag, ref):
    """(sha, subject) of the non-merge commits on ref whose message names the note, oldest first."""
    out = subprocess.run(["git", "log", ref, "--no-merges", "--reverse", "-i", "-E",
                          f"--grep=(^|[^A-Za-z0-9]){entry_tag}([^0-9]|$)", "--format=%H	%s"],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    return [tuple(line.split("	", 1)) for line in out.stdout.splitlines() if "	" in line]


def link(tags, sets, ref, apply):
    """Fill each built or approved note's `commit` with the commit on `ref` (the mainline) that shipped it.

    A commit message naming the note (FB-n) is the evidence; the oldest such commit is taken, as
    the one that landed the fix, and later ones are shown as follow-ups. --set FB-n=sha names one
    by hand, and must be on `ref` too. A note with neither is listed, never guessed."""
    manual = dict(item.split("=", 1) for item in sets)
    batch, changed = _load(), 0
    print(f"Commits on {ref}:")
    for e in batch["entries"]:
        t = tag(e)
        if tags and t not in tags and t not in manual:
            continue
        if e["status"] not in (*STATUS_OUTCOME, "built") and t not in manual:
            continue
        if t in manual:
            sha = _commit_sha(manual[t])
            found, why = ([(sha, "set by hand")], "") if _on_ref(sha, ref) else ([], f"{sha[:9]} is not on {ref}")
        else:
            found, why = _mentions(t, ref), "no commit message names it"
        if not found:
            print(f"- {t}: {why}; name one with --set {t}=<sha>")
            continue
        sha, subject = found[0]
        extra = f" (+{len(found) - 1} follow-up: {', '.join(c[:9] for c, _ in found[1:])})" if len(found) > 1 else ""
        print(f"- {t}: {sha[:9]} {subject[:80]}{extra}")
        if apply:
            e["commit"] = sha
            changed += 1
    if apply:
        _save(batch)
    print(f"{changed} recorded" if apply else "dry run: rerun with --apply to record these")


def backlog(tags, reason="", on=True, apply=False):
    """Put open notes in the backlog (or take them out), as the inbox's Backlog button does.

    Uses the Lambda's own _backlog and conditional write, on either env. The reason is
    optional and shown publicly on the note, like the inbox's. A resolved note is left alone.
    """
    reason = (reason or "").strip()
    if len(reason) > 500:
        sys.exit("Keep the backlog reason to 500 characters.")
    batch = _load()
    entries = _select_entries(batch, tags)
    db, changed = _db() if apply else None, 0
    for e in entries:
        if e.get("status") == "closed" or e.get("inbox_status") == "resolved":
            print(f"{tag(e)} skipped: already resolved")
            continue
        if (e.get("inbox_status", "open") == "backlog") == on:
            print(f"{tag(e)} skipped: already {'in' if on else 'out of'} the backlog")
            continue
        print(f"{tag(e)} [{_source(e)}] -> {'backlog' if on else 'open'}" + (f": {reason[:90]}" if on and reason else ""))
        if apply:
            try:
                feedback._change(db, TABLE, _source(e), e["id"], e["author"],
                                 lambda note: feedback._backlog(note, e["author"], on, reason))
            except feedback.Refused as refused:
                print(f"{tag(e)} skipped: {refused.message}")
                continue
            e["inbox_status"] = "backlog" if on else "open"
        changed += 1
    if apply:
        _save(batch)
    print(f"{changed} {'changed' if apply else 'would change (rerun with --apply)'}")


def _admin_id(override=None):
    """The acting admin's Steam id: --as, else `ownerSteamId` from cdk.context.json (only that key is read)."""
    if override:
        return override
    path = ROOT / "cdk.context.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("ownerSteamId")
    except (OSError, ValueError, AttributeError):
        value = None
    if not value:
        sys.exit(f"No admin id: set ownerSteamId in {path.name} or pass --as <steam id>.")
    return str(value)


def _note_ref(ref, env):
    """(note id, batch entry or None) for an FB-n / #n tag from the pulled batch, else a raw note id."""
    entries = {tag(e): e for e in _load()["entries"] if _source(e) == env}
    if ref in entries:
        return entries[ref]["id"], entries[ref]
    if ref.startswith(("FB-", "#")):
        sys.exit(f"Unknown {env} report ID: {ref} (run pull --env {env} first)")
    return ref, None


def _reply_line(r):
    created = r.get("created")
    when = datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d %H:%M") if created else "-"
    return f"{r.get('id')}  {r.get('author')}  {when}  {'hidden' if r.get('hidden') else 'shown'}  {r.get('comment', '')}"


def reply(env, ref, text, apply=False, admin=None):
    """Post an admin reply on a note (dry run unless apply), through the Lambda's add_reply."""
    note_id, entry = _note_ref(ref, env)
    text = (text or "").strip()
    if not text:
        sys.exit("Give the reply --text.")
    steam = _admin_id(admin)
    print(f"{ref} [{env}] note: {(entry or {}).get('comment', '(not in the pulled batch)')[:120]}")
    print(f"reply: {text}")
    if not apply:
        print("dry run: rerun with --apply to post")
        return
    try:
        posted = feedback.add_reply(_db(), TABLE, env, steam, note_id, text)
    except feedback.Refused as refused:
        sys.exit(f"{ref} refused: {refused.message}")
    print(f"posted {posted.get('id')}")


def replies(env, ref):
    note_id, _ = _note_ref(ref, env)
    rows = feedback.replies(_db(), TABLE, env, note_id)
    for r in rows:
        print(_reply_line(r))
    print(f"{len(rows)} replies")


def hide(env, reply_id, hidden=True, apply=False, admin=None):
    """Hide (or with hidden=False, show again) one reply; dry run unless apply."""
    steam = _admin_id(admin)
    print(f"{reply_id} [{env}] -> {'hidden' if hidden else 'shown'}")
    if not apply:
        print("dry run: rerun with --apply to change")
        return
    try:
        row = feedback.hide_reply(_db(), TABLE, env, steam, reply_id, hidden)
    except feedback.Refused as refused:
        sys.exit(f"{reply_id} refused: {refused.message}")
    print(_reply_line(row))


def ask(env, ref, text="", on=True, apply=False, admin=None):
    """Ask the author for more information: post `text` as an admin reply and mark the note Needs
    info (waiting). With on=False, take the mark off and post nothing. Dry run unless apply."""
    note_id, entry = _note_ref(ref, env)
    text = (text or "").strip()
    if on and not text:
        sys.exit("Give the question with --text (or --off to clear Needs info).")
    steam = _admin_id(admin)
    print(f"{ref} [{env}] note: {(entry or {}).get('comment', '(not in the pulled batch)')[:120]}")
    print(f"needs info: {'on, asking: ' + text if on else 'off'}")
    if not apply:
        print("dry run: rerun with --apply to change")
        return
    try:
        posted = feedback.ask(_db(), TABLE, env, steam, note_id, text, on=on)
    except feedback.Refused as refused:
        sys.exit(f"{ref} refused: {refused.message}")
    print(f"posted {posted.get('id')}" if posted else "cleared")


def reports(env):
    """List the notes with reported replies: FB number, reply id, report count, hidden or shown, text."""
    db, notes = _db(), 0
    for note in feedback.all_notes(db, TABLE, env):
        if (note.get("reports_pending") or 0) <= 0:
            continue
        notes += 1
        print(f"FB-{note.get('seq', '?')}  {note['id']}")
        for r in feedback.replies(db, TABLE, env, note["id"]):
            if r.get("reports_open"):
                print(f"  {r['id']}  x{r.get('report_count', 0)}  {'hidden' if r.get('hidden') else 'shown'}  "
                      f"{r.get('comment', '')}")
    print(f"{notes} notes with reported replies")


def clear_reports(env, reply_id, apply=False, admin=None):
    """Mark one reply's reports dealt with (the reply stays as it is); dry run unless apply."""
    steam = _admin_id(admin)
    print(f"{reply_id} [{env}] -> reports cleared")
    if not apply:
        print("dry run: rerun with --apply to change")
        return
    try:
        row = feedback.clear_reports(_db(), TABLE, env, steam, reply_id)
    except feedback.Refused as refused:
        sys.exit(f"{reply_id} refused: {refused.message}")
    print(_reply_line(row))


def follow_backfill(env, apply=False):
    counts = feedback.backfill_follows(_db(), TABLE, env, apply=apply)
    for key, value in sorted(counts.items()):
        print(f"{key}: {value}")
    print("applied" if apply else "dry run: rerun with --apply to write")


def evidence():
    """One row per entry: status, commit, what is now true, and its screenshot, as markdown."""
    print("# Feedback batch evidence (tl;dr)")
    print()
    print("| # | Status | Commit | What is now true | Screenshot |")
    print("|---|---|---|---|---|")
    for e in _load()["entries"]:
        shot = e.get("evidence") or ""
        shot = f"![]({Path(shot).name})" if shot else "-"
        tldr = (e.get("tldr") or e.get("plan") or "").replace("|", "/").replace("\n", " ")
        print(f"| {tag(e)} | {e['status']} | {e.get('commit') or '-'} | {tldr} | {shot} |")


PREVIEW = "http://localhost:8095/"
PAGES = [  # (title, hash on the preview, matcher on the note's url hash, what to do there)
    ("Run detail", "#detail", "detail", "Open any run, then check each item below."),
    ("Overview", "#overview", "overview", "Scroll the page; use a phone-width window for the phone items."),
    ("Seeds", "#seeds", "seeds", "Check the rows on a phone-width window."),
    ("Profile header / whole site", "#overview", "", "Look at the header, the ascension cards, and the Feedback button."),
]


def review():
    """A checklist per page: where to click, what to look at, and how to answer each item."""
    entries = _load()["entries"]
    print("# Review checklist")
    print()
    print(f"Start the preview first: `python tools/serve_site.py --port 8095` ({PREVIEW}).")
    print("Answer per item with `ok`, `change: <what>` or `decline`. Items you skip stay unapproved.")
    placed = set()
    for title, hash_, key, todo in PAGES:
        rows = [e for e in entries if e["n"] not in placed and e["status"] in ("built", "blocked", "audited")
                and "/u/" in e["url"] and (key == "" or ("#" + key) in e["url"])]
        if not rows:
            continue
        placed.update(e["n"] for e in rows)
        print(f"\n## {title}\n\n**Open:** {PREVIEW}{hash_}  \n**Do:** {todo}\n")
        for e in rows:
            shot = Path(e["evidence"]).name if e.get("evidence") else "none"
            print(f"- [ ] **{tag(e)}** {e.get('tldr') or e['plan']}  \n"
                  f"  Reply: `ok {tag(e)}` / `change {tag(e)}: ...`  · screenshot: `{shot}`")
    print("\n## Not a page\n")
    print("- **#24** digest emails: nothing to click until the schedule is deployed. After deploy, "
          "check Tuesday's email: one message, Steam names. Reply `ok 24` to approve the deploy.")
    print("- **#21** performance: Lambda Cache-Control is not deployed; reply `ok 21` to approve the deploy.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pull":
        parser = argparse.ArgumentParser(prog="feedback_batch.py pull")
        parser.add_argument("--env", choices=(ENV, OLD_ENV, "both"), default=ENV)
        pull(parser.parse_args(sys.argv[2:]).env)
    elif cmd == "queue":
        parser = argparse.ArgumentParser(prog="feedback_batch.py queue")
        parser.add_argument("--group", help="Show report IDs for this group. Use --group= for untriaged.")
        parser.add_argument("--env", choices=(ENV, OLD_ENV, "both"), default="both")
        parser.add_argument("--ids", action="store_true", help="Include report IDs in the grouped summary.")
        options = parser.parse_args(sys.argv[2:])
        queue(options.group, options.env, options.ids)
    elif cmd == "detail":
        parser = argparse.ArgumentParser(prog="feedback_batch.py detail")
        parser.add_argument("--id", action="append", required=True, help="Report ID. Repeat to select more reports.")
        parser.add_argument("--field", action="append", help="Batch field to include. Repeat to select more fields.")
        options = parser.parse_args(sys.argv[2:])
        detail(options.id, options.field or DETAIL_FIELDS)
    elif cmd in ("record-candidate", "record-review"):
        parser = argparse.ArgumentParser(prog=f"feedback_batch.py {cmd}")
        parser.add_argument("--id", action="append", required=True, help="Report ID. Repeat for a shared candidate.")
        parser.add_argument("--commit", required=True, help="Candidate commit SHA.")
        parser.add_argument("--handoff", required=True, help="Existing handoff under local_data/feedback/handoffs.")
        if cmd == "record-candidate":
            parser.add_argument("--base", required=True, help="Base commit SHA.")
            parser.add_argument("--checks", required=True, help="One-line summary of the checks and limitations.")
            options = parser.parse_args(sys.argv[2:])
            record_candidate(options.id, options.base, options.commit, options.checks, options.handoff)
        else:
            parser.add_argument("--verdict", choices=("pass", "changes-requested", "inconclusive"), required=True)
            parser.add_argument("--reason", help="One-line reason for a failed or inconclusive attempt.")
            options = parser.parse_args(sys.argv[2:])
            record_review(options.id, options.commit, options.verdict, options.handoff, options.reason)
    elif cmd == "report":
        report()
    elif cmd == "evidence":
        evidence()
    elif cmd == "review":
        review()
    elif cmd == "resolve":
        parser = argparse.ArgumentParser(prog="feedback_batch.py resolve")
        parser.add_argument("--id", action="append", default=[], help="Limit resolution to this FB-n. Repeat as needed.")
        parser.add_argument("--env", choices=(ENV, OLD_ENV), default=ENV, help="Which notes to close (default prod).")
        parser.add_argument("--as", dest="admin", help="Acting Steam id for prod (default: ownerSteamId in cdk.context.json).")
        parser.add_argument("--apply", action="store_true")
        options = parser.parse_args(sys.argv[2:])
        resolve(options.apply, options.id, options.env, options.admin)
    elif cmd == "link":
        parser = argparse.ArgumentParser(prog="feedback_batch.py link")
        parser.add_argument("--id", action="append", default=[], help="Limit to this FB-n. Repeat as needed.")
        parser.add_argument("--set", action="append", default=[], metavar="FB-n=SHA", help="Name the commit by hand.")
        parser.add_argument("--ref", default="origin/main", help="The mainline the commit must be on.")
        parser.add_argument("--apply", action="store_true")
        options = parser.parse_args(sys.argv[2:])
        link(options.id, options.set, options.ref, options.apply)
    elif cmd == "backlog":
        parser = argparse.ArgumentParser(prog="feedback_batch.py backlog")
        parser.add_argument("--id", action="append", required=True, help="Report ID. Repeat to select more reports.")
        parser.add_argument("--reason", default="", help="Why later (optional, shown publicly on the note).")
        parser.add_argument("--off", action="store_true", help="Take the notes back out of the backlog.")
        parser.add_argument("--apply", action="store_true")
        options = parser.parse_args(sys.argv[2:])
        backlog(options.id, options.reason, not options.off, options.apply)
    elif cmd in ("reply", "replies", "hide", "ask", "reports", "clear-reports", "follow-backfill"):
        parser = argparse.ArgumentParser(prog=f"feedback_batch.py {cmd}")
        parser.add_argument("--env", choices=(ENV, OLD_ENV), required=True)
        if cmd in ("reply", "replies", "ask"):
            parser.add_argument("--id", required=True, help="Note FB-n (from the pulled batch) or raw note id.")
        if cmd == "reply":
            parser.add_argument("--text", required=True)
        if cmd == "ask":
            parser.add_argument("--text", default="", help="The question, posted as an admin reply.")
            parser.add_argument("--off", action="store_true", help="Take Needs info off (no reply).")
        if cmd == "hide":
            parser.add_argument("--reply", required=True, help="Reply id (reply#<note>#<created>-<hex>).")
            parser.add_argument("--off", action="store_true", help="Show the reply again.")
        if cmd == "clear-reports":
            parser.add_argument("--reply", required=True, help="Reply id (reply#<note>#<created>-<hex>).")
        if cmd in ("reply", "hide", "ask", "clear-reports"):
            parser.add_argument("--as", dest="admin", help="Acting Steam id (default: ownerSteamId in cdk.context.json).")
        if cmd not in ("replies", "reports"):
            parser.add_argument("--apply", action="store_true")
        options = parser.parse_args(sys.argv[2:])
        if cmd == "reply":
            reply(options.env, options.id, options.text, options.apply, options.admin)
        elif cmd == "replies":
            replies(options.env, options.id)
        elif cmd == "hide":
            hide(options.env, options.reply, not options.off, options.apply, options.admin)
        elif cmd == "ask":
            ask(options.env, options.id, options.text, not options.off, options.apply, options.admin)
        elif cmd == "reports":
            reports(options.env)
        elif cmd == "clear-reports":
            clear_reports(options.env, options.reply, options.apply, options.admin)
        else:
            follow_backfill(options.env, options.apply)
    else:
        sys.exit(__doc__)
