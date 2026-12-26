"""Every sticky CSS rule declares a z-index, or positioned children of later content paint over it."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# selector -> why it needs no z-index of its own
ALLOWED = {
    ".seeds-list": "a side column; nothing scrolls underneath it",
    "#detail-side": "a side column; nothing scrolls underneath it",
    "#detail-content .detail-floor-controls": "override; z-index comes from the base .detail-floor-controls rule",
    ".site-nav.has-tabs": "its stacking is set by the .site-nav rules it modifies",
}


def rules(css):
    """(selector, declarations) of every innermost block, including those nested in @media."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for selector, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css):
        yield " ".join(selector.split()), body


def unstacked(css):
    return [sel for sel, body in rules(css)
            if re.search(r"(?<![\w-])position\s*:\s*(-webkit-)?sticky", body)
            and not re.search(r"(?<![\w-])z-index\s*:", body)]


def test_parser_sees_single_line_multi_line_and_nested_rules():
    css = ".a { position: sticky; }\n.b {\n  position: sticky;\n}\n@media (x) { .c { position:sticky } .d { position: sticky; z-index: 1 } }"
    assert unstacked(css) == [".a", ".b", ".c"]


def test_every_sticky_rule_has_a_z_index():
    files = [ROOT / "dashboard.css", *sorted((ROOT / "site").glob("*.css"))]
    found = [(f.name, sel) for f in files for sel in unstacked(f.read_text(encoding="utf-8"))]
    assert [x for x in found if x[1] not in ALLOWED] == []
    assert sorted(set(ALLOWED) - {sel for _, sel in found}) == [], "stale allowlist entry"
