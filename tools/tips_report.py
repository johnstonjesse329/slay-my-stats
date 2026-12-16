"""
tools/tips_report.py -- monthly, REPORT-ONLY upkeep check for the Tips page.

    python tools/tips_report.py            # full run (network: YouTube oEmbed, channel RSS, captions)
    python tools/tips_report.py --offline  # no network: only the staleness check runs
    python tools/tips_report.py --decide VIDEO[@T] approved|rejected|pending

It reads site/tips/tips.json and never writes it, never publishes anything and never writes tip wording.
State lives in local_data/tips_report/ (ignored by git): state.json (per-video link and caption status,
candidate decisions, unresolved staleness findings), cache/ (caption transcripts, never committed or
published) and report-YYYY-MM-DD.md. Only the report's path is printed. Exit 0 unless the script crashes.

Checks
  1. Links: YouTube oEmbed per video. A changed title/channel is "metadata changed"; 404/401 is
     "unavailable". A video is listed dead only after failing on two separate runs or three retries.
     oEmbed proves embeddability only: it says nothing about whether the tip's content is still right.
  2. New videos: channel RSS per creator in tools/tips_watchlist.json; uploads since the last run that
     are not in tips.json and have no decision in state. Captions are fetched with youtube-transcript-api
     when it is importable (never installed here). This script lists candidate videos only.
  3. Staleness: for each active tip, game builds after max(reviewedBuild, the video's publicBuild falling
     back to gameBuild, the build current at the video's date when it has neither) whose changed cards/relics/potions/enemies match the tip's mechanics
     tags or a name in its text. A match is a lead, not a verdict.
"""
import argparse
import datetime as dt
import json
import re
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIPS_FILE = ROOT / "site" / "tips" / "tips.json"
WATCHLIST = ROOT / "tools" / "tips_watchlist.json"
CHANGES_FILE = ROOT / "card_versions_changes.json"
NOTES_FILE = ROOT / "tools" / "patch_notes_card_changes.json"
PATCH_DOC = ROOT / "docs" / "game-patch-update.md"
STATE_DIR = ROOT / "local_data" / "tips_report"

BACKLOG_ALERT = 40          # unreviewed tips above this raises the alert line
AGE_FLAG_BUILDS = 3         # builds passed before an untagged, unmatched tip gets a low-priority age flag
TRANSIENT_RETRIES = 3       # attempts per video per run for network / 5xx errors
CAPTION_MAX_PER_RUN = 6     # caption fetches per run; the rest stay pending for the next run
CAPTION_SLEEP_RANGE = (3, 6)  # seconds between caption fetches
CAPTION_MAX_ATTEMPTS = 5    # pending caption tries before it is recorded as "none"
FIRST_RUN_LOOKBACK_DAYS = 31
# Bold names in patch notes that are headings, not game objects a tip would be about.
GENERIC_BOLD = {"ironclad", "silent", "defect", "necrobinder", "regent", "fool", "hotfix", "fixed", "balance",
                "changes", "general", "bug fixes", "known issues"}
UA = "tips-report/1.0 (+report-only)"


# --------------------------------------------------------------------------- small helpers

def vkey(build):
    """Sort key for 'v0.113.1' -> (0, 113, 1)."""
    return tuple(int(x) for x in re.findall(r"\d+", build))


def norm(text):
    """Lowercase, apostrophes dropped, other punctuation to spaces: for name matching."""
    t = (text or "").lower().replace("'", "").replace("’", "")
    return " " + re.sub(r"[^a-z0-9]+", " ", t).strip() + " "


def entity_name(entity_id):
    """'CARD.BANSHEES_CRY' -> 'banshees cry'."""
    return norm(entity_id.split(".", 1)[-1].replace("_", " ")).strip()


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# --------------------------------------------------------------------------- 1. links

def http_get(url, timeout=12):
    """(status, body). HTTP errors come back as their status; network errors raise OSError."""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise OSError(str(e))


def oembed_check(video_id, get=http_get):
    """One video's oEmbed outcome: {ok, status, title, author, author_url, attempts, definitive}."""
    url = ("https://www.youtube.com/oembed?url="
           + urllib.parse.quote("https://www.youtube.com/watch?v=" + video_id, safe="")
           + "&format=json")
    out = {"ok": False, "status": None, "attempts": 0, "definitive": False}
    for _ in range(TRANSIENT_RETRIES):
        out["attempts"] += 1
        try:
            status, body = get(url)
        except OSError as e:
            out["status"] = "network"
            out["error"] = str(e)[:80]
            continue
        out["status"] = status
        if status == 200:
            try:
                data = json.loads(body)
            except ValueError:
                continue
            out.update(ok=True, title=data.get("title", ""), author=data.get("author_name", ""),
                       author_url=data.get("author_url", ""))
            return out
        if status in (401, 403, 404):
            out["definitive"] = True      # unavailable: retrying will not change it
            return out
    return out


def apply_link_result(entry, outcome, run_id):
    """Fold one run's oEmbed outcome into the video's state entry; returns (entry, verdict).

    verdict: 'ok' | 'metadata' | 'failing' | 'dead'. A video is dead only after failing on two
    separate runs, or after TRANSIENT_RETRIES failed attempts in one run (so a single 404 is
    'failing' until the next run confirms it).
    """
    e = dict(entry or {})
    e.setdefault("fail_runs", [])
    if outcome["ok"]:
        e["fail_runs"] = []
        e["last_ok_run"] = run_id
        if "first_title" not in e:
            e.update(first_title=outcome["title"], first_author=outcome["author"],
                     author_url=outcome["author_url"])
            return e, "ok"
        changed = []
        if outcome["title"] != e["first_title"]:
            changed.append("title")
        if outcome["author"] != e["first_author"]:
            changed.append("channel")
        e["changed"] = changed
        e["latest_title"], e["latest_author"] = outcome["title"], outcome["author"]
        return e, "metadata" if changed else "ok"
    e["last_status"] = outcome["status"]
    if run_id not in e["fail_runs"]:
        e["fail_runs"].append(run_id)
    if len(e["fail_runs"]) >= 2 or outcome["attempts"] >= TRANSIENT_RETRIES:
        return e, "dead"
    return e, "failing"


# --------------------------------------------------------------------------- 2. new videos

def channel_id_from_page(html):
    for pat in (r'"channelId":"(UC[\w-]{20,})"', r'"externalId":"(UC[\w-]{20,})"',
                r'youtube\.com/channel/(UC[\w-]{20,})', r'itemprop="channelId" content="(UC[\w-]{20,})"'):
        m = re.search(pat, html)
        if m:
            return m.group(1)
    return None


def resolve_channels(watch, tips, video_state, channels, get=http_get):
    """Fill `channels` {name: id} from the watchlist, else from a credited video's oEmbed author_url.

    Returns the names still unresolved."""
    unresolved = []
    by_creator = {}
    for t in tips:
        by_creator.setdefault(t.get("creator"), []).append(t.get("video"))
    for c in watch.get("creators", []):
        name = c["name"]
        if c.get("channelId"):
            channels[name] = c["channelId"]
        if channels.get(name):
            continue
        urls = Counter(video_state.get(v, {}).get("author_url") for v in by_creator.get(name, [])
                       if video_state.get(v, {}).get("author_url"))
        cid = None
        for url, _ in urls.most_common(2):
            try:
                status, body = get(url)
            except OSError:
                continue
            if status == 200:
                cid = channel_id_from_page(body)
                if cid:
                    break
        if cid:
            channels[name] = cid
        else:
            unresolved.append(name)
    return unresolved


def parse_feed(xml_text):
    """[{id, title, published(YYYY-MM-DD)}] from a YouTube channel Atom feed."""
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    out = []
    for ent in ET.fromstring(xml_text).findall("a:entry", ns):
        vid = ent.findtext("yt:videoId", default="", namespaces=ns)
        if vid:
            out.append({"id": vid, "title": ent.findtext("a:title", default="", namespaces=ns),
                        "published": (ent.findtext("a:published", default="", namespaces=ns) or "")[:10]})
    return out


def decided(decisions, video_id):
    """Decision for a whole video (key 'VIDEO'), or None. Per-timestamp keys 'VIDEO@T' do not hide a video."""
    return decisions.get(video_id)


def new_candidates(feed, creator, known_videos, decisions, candidates, since):
    """Merge uploads newer than `since` (YYYY-MM-DD) into `candidates`; returns the ids first seen now.

    Skipped: videos already in tips.json, and videos with a decision of approved or rejected."""
    fresh = []
    for v in feed:
        vid = v["id"]
        if vid in known_videos or decided(decisions, vid) in ("approved", "rejected"):
            continue
        if vid in candidates:
            continue
        if v["published"] and v["published"] < since:
            continue
        candidates[vid] = {"creator": creator, "title": v["title"], "published": v["published"],
                           "captions": "pending", "caption_attempts": 0}
        fresh.append(vid)
    return fresh


def try_captions(video_id, cache_dir):
    """('ok'|'none'|'pending'|'blocked'|'tool missing', detail). Transcripts are saved to cache_dir only."""
    try:
        import youtube_transcript_api as yta
    except ImportError:
        return "tool missing", ""
    try:
        api = getattr(yta, "YouTubeTranscriptApi")
        if hasattr(api, "get_transcript"):
            parts = api.get_transcript(video_id)
            rows = [{"text": p["text"], "start": p["start"]} for p in parts]
        else:
            rows = [{"text": s.text, "start": s.start} for s in api().fetch(video_id)]
    except Exception as e:                       # the library raises many specific types
        name = type(e).__name__
        if name in ("IpBlocked", "RequestBlocked"):
            return "blocked", name                # YouTube refused this IP: stop fetching this run
        if name in ("TranscriptsDisabled", "NoTranscriptFound", "NoTranscriptAvailable", "VideoUnavailable"):
            return "none", name
        return "pending", name                   # blocked / transient: retry next run
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / (video_id + ".json")).write_text(json.dumps(rows), encoding="utf-8")
    return "ok", ""


# --------------------------------------------------------------------------- 3. staleness

def load_builds(changes=None, notes=None, build_dates=None):
    """(builds sorted, {build: date or None}, {normalized name: {build: display}}, sources_read).

    Build dates come only from tools/game_build_dates.json (`build_dates`, the parsed file): the
    earliest upload of each version on any branch. Patch notes supply the change evidence only."""
    sources = {}
    dates, builds = {}, set()
    ent = {}                                      # normalized name -> {build: label}
    if changes is not None:
        sources["card_versions_changes.json"] = True
        for eid, lst in changes.get("changes", {}).items():
            n = entity_name(eid)
            for ch in lst:
                builds.add(ch["build"])
                ent.setdefault(n, {})[ch["build"]] = n.title()
    if notes is not None:
        sources["tools/patch_notes_card_changes.json"] = True
        for it in notes.get("items", []):
            m = re.search(r"v\d+\.\d+\.\d+", it.get("title", ""))
            if not m:
                continue
            b = m.group(0)
            builds.add(b)
            for name in re.findall(r"\[b\](.+?)\[/b\]", it.get("contents", "")):
                n = norm(name).strip()
                if len(n) >= 4 and n not in GENERIC_BOLD:
                    ent.setdefault(n, {}).setdefault(b, name.strip())
    if build_dates is not None:
        sources["tools/game_build_dates.json"] = True
        for r in build_dates.get("builds", []):
            v = r.get("version")
            if not v:
                continue
            builds.add(v)
            d = r["date"][:10]
            if v not in dates or d < dates[v]:
                dates[v] = d
    return sorted(builds, key=vkey), dates, ent, sources


def beta_only_builds(build_dates):
    """Versions that appear only on the beta branch (no public row) in game_build_dates.json."""
    rows = [r for r in (build_dates or {}).get("builds", []) if r.get("version")]
    public = {r["version"] for r in rows if r.get("public")}
    return {r["version"] for r in rows} - public


def build_current_at(builds, dates, date):
    """Highest-version build whose known date is on or before `date`, or None."""
    ok = [b for b in builds if dates.get(b) and dates[b] <= date]
    return max(ok, key=vkey) if ok else None


def tip_baseline(tip, video, builds, dates):
    """The build after which changes matter: max(reviewedBuild, the video's publicBuild falling back to
    gameBuild, build at video date when the video has neither)."""
    cands = [tip.get("reviewedBuild"), (video or {}).get("publicBuild") or (video or {}).get("gameBuild")]
    if not cands[1] and (video or {}).get("date"):
        cands.append(build_current_at(builds, dates, video["date"]))
    cands = [c for c in cands if c]
    return max(cands, key=vkey) if cands else None


def tip_is_active(tip):
    return not (tip.get("retired") or tip.get("status") in ("retired", "archived", "inactive", "removed"))


def tip_tags(tip):
    for k in ("mechanics", "tags"):
        v = tip.get(k)
        if isinstance(v, list):
            return [str(x) for x in v]
    return []


def match_names(tip, ent_names):
    """Names (normalized) from `ent_names` found in the tip's mechanics tags or text, as whole words."""
    hay = norm(tip.get("text", "")) + " " + " ".join(norm(t) for t in tip_tags(tip))
    return sorted(n for n in ent_names if (" " + n + " ") in hay)


def staleness_findings(tips, videos, builds, dates, ent, beta_only=()):
    """{key: finding} for every active tip. key = 'tipid|build|name' (age flag: 'tipid|latest|age')."""
    out = {}
    for tip in tips:
        if not tip_is_active(tip):
            continue
        base = tip_baseline(tip, videos.get(tip.get("video")), builds, dates)
        later = [b for b in builds if base is None or vkey(b) > vkey(base)]
        if not later:
            continue
        names = match_names(tip, ent.keys())
        found = False
        for n in names:
            for b in sorted(ent[n], key=vkey):
                if b in later:
                    found = True
                    out["%s|%s|%s" % (tip["id"], b, n)] = {
                        "tip": tip["id"], "build": b, "kind": "lead", "name": ent[n][b],
                        "tagged": bool(tip_tags(tip)), "baseline": base,
                        "betaOnly": b in beta_only}
        if not found and not tip_tags(tip) and len(later) >= AGE_FLAG_BUILDS:
            out["%s|%s|age" % (tip["id"], later[-1])] = {
                "tip": tip["id"], "build": later[-1], "kind": "age", "name": "",
                "builds_passed": len(later), "baseline": base}
    return out


def merge_findings(state_findings, current, run_date, tips_by_id):
    """Persist findings per tip+build without duplicating; drop ones now resolved.

    Returns (merged, new_keys). A finding is resolved when its tip is gone/retired, or its
    reviewedBuild has reached the build, or it no longer matches (data fixed). Existing entries keep
    their first_seen date."""
    merged, new = {}, []
    for k, f in current.items():
        old = state_findings.get(k)
        if old:
            merged[k] = dict(f, first_seen=old.get("first_seen", run_date))
        else:
            merged[k] = dict(f, first_seen=run_date)
            new.append(k)
    return merged, new


# --------------------------------------------------------------------------- report

def render_report(ctx):
    L = []
    a = L.append
    a("# Tips report " + ctx["date"])
    a("")
    a("Report only: nothing here edits `site/tips/tips.json` or publishes anything. Any tip wording is "
      "extracted in a Claude session and needs owner approval before it is used.")
    a("oEmbed proves a video is embeddable, nothing more: it does not show the tip is still right.")
    a("")
    a("## Dead or changed links")
    rows = ctx["links"]
    if ctx["offline"]:
        a("Not checked (offline run).")
    elif not rows:
        a("None.")
    for vid, verdict, detail in rows:
        a("- `%s`: %s%s" % (vid, verdict, (" (" + detail + ")") if detail else ""))
    a("")
    a("## New videos per creator")
    if ctx["offline"]:
        a("Not checked (offline run).")
    for creator, vids in sorted(ctx["new_videos"].items()):
        a("### " + creator)
        if not vids:
            a("None.")
        for vid, c, fresh in vids:
            a("- %s `%s` \"%s\" (%s), captions: %s%s" % (
                "NEW" if fresh else "pending decision", vid, c["title"], c["published"],
                c["captions"], " (retry %d)" % c["caption_attempts"] if c["captions"] == "pending" else ""))
    if ctx["needs_channel"]:
        a("")
        a("Needs channel id (add it to tools/tips_watchlist.json): " + ", ".join(ctx["needs_channel"]))
    a("")
    a("## Needs review (leads, not verdicts)")
    f = ctx["findings"]
    leads = sorted((x for x in f.values() if x["kind"] == "lead"),
                   key=lambda x: (not x["tagged"], x["tip"], vkey(x["build"])))
    if not leads:
        a("None.")
    for x in leads:
        a("- %s `%s` build %s: \"%s\" changed (baseline %s)%s" % (
            "tag match" if x["tagged"] else "text match", x["tip"], x["build"], x["name"],
            x.get("baseline") or "unknown",
            (" [beta-only build]" if x.get("betaOnly") else "") + (" [new]" if x["key"] in ctx["new_keys"] else "")))
    ages = sorted((x for x in f.values() if x["kind"] == "age"), key=lambda x: x["tip"])
    a("")
    a("### Low priority: age only (%d tips, untagged, no name match, %d+ builds since baseline)"
      % (len(ages), AGE_FLAG_BUILDS))
    for x in ages:
        a("- `%s` %d builds since %s" % (x["tip"], x["builds_passed"], x.get("baseline") or "unknown"))
    a("")
    a("## Backlog")
    a("Unreviewed tips (no reviewedBuild): %d of %d active." % (ctx["unreviewed"], ctx["active"]))
    if ctx["unreviewed"] > BACKLOG_ALERT:
        a("ALERT: backlog is over %d unreviewed tips." % BACKLOG_ALERT)
    a("")
    a("## Could not be checked")
    for line in ctx["unchecked"] or ["Nothing."]:
        a("- " + line)
    a("")
    return "\n".join(L)


# --------------------------------------------------------------------------- run

def load_state(path):
    s = load_json(path, {}) or {}
    for k, v in (("runs", 0), ("last_run", None), ("videos", {}), ("channels", {}),
                 ("decisions", {}), ("candidates", {}), ("findings", {})):
        s.setdefault(k, v)
    return s


def run(offline=False, today=None, root=ROOT, state_dir=None, get=http_get,
        fetch_captions=try_captions, max_captions=CAPTION_MAX_PER_RUN, sleep=time.sleep):
    today = today or dt.date.today().isoformat()
    state_dir = Path(state_dir or STATE_DIR)
    state_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(state_dir / "state.json")
    state["runs"] += 1
    run_id = "%s#%d" % (dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), state["runs"])
    unchecked = []
    fetched, blocked = 0, False

    data = load_json(root / "site" / "tips" / "tips.json", {}) or {}
    tips, videos = data.get("tips", []), data.get("videos", {})
    watch = load_json(root / "tools" / "tips_watchlist.json", {"creators": []})

    # 1. links
    link_rows = []
    if offline:
        unchecked.append("Links, new videos and captions: offline run, network skipped.")
    else:
        for vid in sorted(videos):
            out = oembed_check(vid, get)
            entry, verdict = apply_link_result(state["videos"].get(vid), out, run_id)
            state["videos"][vid] = entry
            if verdict == "metadata":
                link_rows.append((vid, "metadata changed", "%s differ from first seen" % "/".join(entry["changed"])))
            elif verdict == "failing":
                link_rows.append((vid, "failing, not yet dead (needs a second run)", "status %s" % out["status"]))
            elif verdict == "dead":
                link_rows.append((vid, "DEAD", "unavailable, status %s, %d runs failed"
                                  % (out["status"], len(entry["fail_runs"]))))

    # 2. new videos
    new_videos, needs_channel = {}, []
    if not offline:
        unresolved = resolve_channels(watch, tips, state["videos"], state["channels"], get)
        since = state["last_run"] or (dt.date.fromisoformat(today)
                                      - dt.timedelta(days=FIRST_RUN_LOOKBACK_DAYS)).isoformat()
        names = {c["name"] for c in watch.get("creators", [])}
        for name in sorted(names):
            new_videos[name] = []
            cid = state["channels"].get(name)
            if not cid:
                needs_channel.append(name)
                continue
            try:
                status, body = get("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid)
                if status != 200:
                    raise OSError("feed status %s" % status)
                feed = parse_feed(body)
            except (OSError, ET.ParseError) as e:
                unchecked.append("%s: channel feed unreadable (%s)." % (name, str(e)[:60]))
                continue
            fresh = new_candidates(feed, name, set(videos), state["decisions"], state["candidates"], since)
            for vid, c in sorted(state["candidates"].items(), key=lambda kv: (kv[1]["published"] or "", kv[0])):
                if c["creator"] != name or decided(state["decisions"], vid) in ("approved", "rejected"):
                    continue
                if c["captions"] in ("pending", "tool missing") and not blocked and fetched < max_captions:
                    if fetched:
                        sleep(random.uniform(*CAPTION_SLEEP_RANGE))
                    status_, detail = fetch_captions(vid, state_dir / "cache")
                    if status_ == "blocked":
                        blocked = True               # leave this and the rest pending, no attempt counted
                    else:
                        if status_ != "tool missing":
                            fetched += 1
                        if status_ == "pending":
                            c["caption_attempts"] += 1
                            if c["caption_attempts"] >= CAPTION_MAX_ATTEMPTS:
                                status_ = "none"
                        c["captions"] = status_
                new_videos[name].append((vid, c, vid in fresh))
        if any(c["captions"] == "tool missing" for c in state["candidates"].values()):
            unchecked.append("Captions: tool missing (youtube-transcript-api not importable here; run the report with the system Python 3.14, which has it).")
        if blocked:
            unchecked.append("YouTube blocked this IP for captions; retry later.")
        elif any(c["captions"] == "pending" and c["caption_attempts"] == 0 for c in state["candidates"].values()) \
                and fetched >= max_captions:
            unchecked.append("Captions: capped at %d fetches this run; the rest stay pending for the next run." % max_captions)
        state["last_run"] = today
    else:
        for name in [c["name"] for c in watch.get("creators", [])]:
            new_videos[name] = []

    # 3. staleness
    changes = load_json(root / "card_versions_changes.json")
    notes = load_json(root / "tools" / "patch_notes_card_changes.json")
    bdates = load_json(root / "tools" / "game_build_dates.json")
    builds, dates, ent, sources = load_builds(changes, notes, bdates)
    beta_only = beta_only_builds(bdates)
    for src in ("card_versions_changes.json", "tools/patch_notes_card_changes.json", "tools/game_build_dates.json"):
        if src not in sources:
            unchecked.append("Staleness source not readable: " + src)
    unchecked.append("Build dates come from tools/game_build_dates.json; builds with no date "
                     "(%s) cannot anchor a video's baseline."
                     % (", ".join(b for b in builds if b not in dates) or "none"))
    unchecked.append("Enemy and potion changes are only seen when a patch note names them in bold; "
                     "name matches are whole-word on the tip text and can be coincidental.")
    if not any("mechanics" in t or "tags" in t for t in tips):
        unchecked.append("No tip carries mechanics tags yet: matches use the tip text only.")
    if not any("reviewedBuild" in t for t in tips):
        unchecked.append("No tip carries reviewedBuild yet: every tip counts as unreviewed.")
    current = staleness_findings(tips, videos, builds, dates, ent, beta_only)
    merged, new_keys = merge_findings(state["findings"], current, today, {t["id"]: t for t in tips})
    for k, f in merged.items():
        f["key"] = k
    state["findings"] = {k: {kk: vv for kk, vv in f.items() if kk != "key"} for k, f in merged.items()}

    active = [t for t in tips if tip_is_active(t)]
    ctx = {"date": today, "offline": offline, "links": link_rows, "new_videos": new_videos,
           "needs_channel": needs_channel, "findings": merged, "new_keys": set(new_keys),
           "unreviewed": sum(1 for t in active if not t.get("reviewedBuild")), "active": len(active),
           "unchecked": unchecked}
    report = state_dir / ("report-%s.md" % today)
    report.write_text(render_report(ctx), encoding="utf-8")
    (state_dir / "state.json").write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    return report


def decide(spec, verdict, state_dir=STATE_DIR):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(state_dir / "state.json")
    state["decisions"][spec] = verdict
    (state_dir / "state.json").write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1] if __doc__ else "")
    ap.add_argument("--offline", action="store_true", help="skip every network check")
    ap.add_argument("--decide", nargs=2, metavar=("VIDEO[@T]", "VERDICT"),
                    help="record approved|rejected|pending for a candidate video (or video@t)")
    ap.add_argument("--max-captions", type=int, default=CAPTION_MAX_PER_RUN, metavar="N",
                    help="caption fetches per run (default %d); the rest stay pending" % CAPTION_MAX_PER_RUN)
    args = ap.parse_args(argv)
    if args.decide:
        if args.decide[1] not in ("approved", "rejected", "pending"):
            ap.error("verdict must be approved, rejected or pending")
        decide(*args.decide)
        print("recorded")
        return 0
    print(run(offline=args.offline, max_captions=args.max_captions))
    return 0


if __name__ == "__main__":
    sys.exit(main())
