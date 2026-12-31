"""Links within the site open in the same tab: nothing in the page sources may ask for a new one.

A new tab stays for links that leave the site. Each match below must point outward in the same tag, or be one
of the named lines in ALLOWED. The rendered pages are checked by tools/browser_checks/test_players_same_tab.py.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "run.py", ROOT / "build_site.py", *(p for d in ("js", "site") for p in (ROOT / d).rglob("*")
                                                      if p.suffix in (".js", ".html"))]
ASKS = re.compile(r"""(?<!\[)\btarget\s*[=:]\s*\\?["'`]?_blank|setAttribute\(\s*["']target["']|window\.open\(""")
OUTWARD = re.compile(r"""href=\\?["'](?:https?://|\{REPO_URL\}|\$\{videoUrl\()""")
# (file, text on the line): why it may.
ALLOWED = {
    ("site/feedback.js", "link.target = '_blank';"): "the commit link, always on github.com",
    ("site/boot.js", "window.open(href(tile)"): "an OP tile's Ctrl, Cmd, Shift or middle click",
}


def offenders(name, text):
    out = []
    for match in ASKS.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        line = text[start:end if end >= 0 else len(text)]
        if any(name == file and part in line for file, part in ALLOWED):
            continue
        tag_start = text.rfind("<a ", 0, match.start())
        tag_end = text.find(">", match.end())
        tag = text[tag_start:tag_end] if tag_start >= 0 and ">" not in text[tag_start:match.start()] else ""
        if not OUTWARD.search(tag):
            out.append(f"{name}: {line.strip()[:160]}")
    return out


def test_no_in_site_link_asks_for_a_new_tab():
    found = [o for p in SOURCES for o in offenders(p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8"))]
    assert not found, "\n".join(found)


@pytest.mark.parametrize("planted", [
    '<a href="/players" target="_blank">x</a>',
    '<a class="x" href="/u/${slug}" target="_blank" rel="noopener">x</a>',
    'el("a", { href: `/u/${e.slug}`, target: "_blank" })',
    'window.open(`/u/${slug}`, "_blank");',
    'a.setAttribute("target", "_blank");',
])
def test_the_scan_sees_a_planted_one(planted):
    assert offenders("js/planted.js", planted)


def test_the_scan_passes_outward_links():
    assert not offenders("site/pages/x.html", '<a href="https://github.com/x" target="_blank">x</a>')
    assert not offenders("site/boot.js", 'section.querySelectorAll("a[target=_blank]")')
