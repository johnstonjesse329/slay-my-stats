"""
Shared by tools/check_partners_sections.py and tools/check_table_clip.py: the local server, the
Partners team pages to open (a 2-, 3- and 4-player team from the local profiles) and the canonical panel
list (PARTNERS_PANELS in js/partners.js, resolved to headings through PARTNERS_TEXT).

Profiles come from local_data/users (or SMS_LOCAL_USERS), the same place tools/check_popups.py reads.
"""
import gzip
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_popups  # noqa: E402  (start_server / stop_server: the local preview on a free port)

start_server, stop_server = check_popups.start_server, check_popups.stop_server


def users_dir() -> Path:
    return Path(os.environ.get("SMS_LOCAL_USERS") or ROOT / "local_data" / "users")


def canonical_panels() -> dict[str, str]:
    """{PARTNERS_TEXT key: heading} for every key in PARTNERS_PANELS, parsed from js/partners.js."""
    src = (ROOT / "js" / "partners.js").read_text(encoding="utf-8")
    m = re.search(r"const PARTNERS_PANELS = \[([^\]]*)\]", src)
    if not m:
        sys.exit("partners_pages: PARTNERS_PANELS is missing from js/partners.js")
    keys = re.findall(r'"(\w+)"', m.group(1))
    text = re.search(r"const PARTNERS_TEXT = \{(.*?)\n\};", src, re.S).group(1)
    out = {}
    for k in keys:
        h = re.search(rf'^  {k}: "([^"]+)"', text, re.M)
        if not h:
            sys.exit(f"partners_pages: PARTNERS_PANELS names {k}, which PARTNERS_TEXT has no plain string for")
        out[k] = h.group(1)
    return out


def team_pages() -> list[dict]:
    """The team with the most linked runs for each size 2, 3 and 4 players: [{size, owner, key, url}]."""
    best = {}
    for d in sorted(users_dir().iterdir()):
        f = d / "_coop.json.gz"
        if not f.exists():
            continue
        try:
            runs = json.load(gzip.open(f))["runs"]
        except Exception:
            continue
        counts = {}
        for r in runs.values():
            key = tuple(sorted(x["slug"] for x in r.get("with", [])))
            counts[key] = counts.get(key, 0) + 1
        for key, n in counts.items():
            size = len(key) + 1
            if size in (2, 3, 4) and (size not in best or n > best[size][0]):
                best[size] = (n, d.name, key)
    missing = [s for s in (2, 3, 4) if s not in best]
    if missing:
        sys.exit(f"partners_pages: no local team of {missing} players in {users_dir()}")
    return [{"size": s, "owner": best[s][1], "key": "+".join(best[s][2]), "runs": best[s][0],
             "url": f"/u/{best[s][1]}#partners/{'+'.join(best[s][2])}"} for s in (2, 3, 4)]


def open_team(page, base: str, team: dict, timeout=90000) -> None:
    """Open a team page and wait until it has drawn its header; raises when it never does (the checks exit 2)."""
    page.goto(base + team["url"].split("#")[0], wait_until="domcontentloaded")
    page.wait_for_function("window.DATA && DATA.runsData && DATA.runsData.length", timeout=timeout)
    page.evaluate("h => { location.hash = h; }", team["url"].split("#")[1])
    wait_drawn(page, "#partners-box .partners-figs", timeout)


def wait_drawn(page, selector: str, timeout=90000) -> None:
    """Wait for the render signal and the fonts; a timeout raises (an infrastructure error, not a page failure)."""
    page.wait_for_selector(selector, timeout=timeout)
    page.wait_for_function("document.fonts.status === \"loaded\"", timeout=timeout)
    page.wait_for_timeout(400)


def text_of(key: str) -> str:
    """A plain string of PARTNERS_TEXT in js/partners.js."""
    src = (ROOT / "js" / "partners.js").read_text(encoding="utf-8")
    m = re.search(rf'^  {key}: "([^"]+)"', src, re.M)
    if not m:
        sys.exit(f"partners_pages: PARTNERS_TEXT has no plain string {key}")
    return m.group(1)
