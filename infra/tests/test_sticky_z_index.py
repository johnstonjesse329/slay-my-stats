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


def selectors(css):
    """(one selector of a comma list, declarations) of every innermost block."""
    for selector, body in rules(css):
        for one in selector.split(","):
            yield one.strip(), body


def has(body, prop, value):
    return re.search(rf"(?<![\w-]){prop}\s*:\s*{re.escape(value)}\s*(;|$)", body.strip()) is not None


def leaky_heads(css):
    """Sticky table heads that rows can show above or through, with the reason."""
    found = list(selectors(css))

    def rule(selector, *needs):
        """Some rule of exactly this selector declares all of needs, each a (property, value pattern)."""
        return any(sel == selector and all(re.search(rf"(?<![\w-]){prop}\s*:\s*{value}\s*(;|$)", body.strip())
                                           for prop, value in needs) for sel, body in found)

    underlay = [("content", '""'), ("position", "absolute"), ("z-index", "-1")]
    # WebKit does not make a thead the containing block: an underlay there fills the whole table.
    bad = [f"{sel}: an absolute underlay on a thead covers the whole table in WebKit" for sel, body in found
           if re.search(r"thead::?(before|after)$", sel) and has(body, "position", "absolute")]
    heads = dict.fromkeys(sel for sel, body in found
                          if has(body, "position", "sticky") and re.search(r"(thead( th)?|\.detail-run-header-row)$", sel))
    for sel in heads:
        if sel.endswith("thead th"):
            bad.append(f"{sel}: stick the thead, not its cells")
        elif sel.endswith("thead"):
            if not rule(sel, ("background", r"var\(--panel\)")):
                bad.append(f"{sel}: no background: var(--panel)")
            if not (rule(f"{sel} th", ("position", "relative"))
                    and rule(f"{sel} th::before", *underlay, ("background", r"var\(--panel\)"), ("inset", r"0 0 0 -1px"))
                    and rule(f"{sel} tr:first-child th::before", ("top", r"-[1-9]\d*px"))):
                bad.append(f"{sel}: its cells are missing the shared underlay rules")
        elif not rule(f"{sel}::before", *underlay, ("background", "inherit"), ("inset", r"-[1-9]\d*px 0 0")):
            bad.append(f"{sel}: missing from the underlay rule")
    return bad


def see_through(css):
    """Sticky bars over scrolling rows whose background lets them show."""
    return [sel for sel, body in selectors(css)
            if sel in ("#shared-filter-bar", ".roster-controls") and re.search(r"background[\w-]*\s*:[^;]*rgba\(", body)]


def test_sticky_table_heads_hide_the_rows_under_them():
    assert leaky_heads((ROOT / "dashboard.css").read_text(encoding="utf-8")) == []


def test_sticky_bars_are_opaque():
    files = [ROOT / "dashboard.css", *sorted((ROOT / "site").glob("*.css"))]
    assert [(f.name, sel) for f in files for sel in see_through(f.read_text(encoding="utf-8"))] == []


def test_leaky_heads_catches_bad_css():
    css = """#a thead { position: sticky; z-index: 1 }
    #a thead::before { content: ""; position: absolute; inset: -4px 0 0 }
    .b thead th { position: sticky }
    .detail-run-header-row { position: sticky }"""
    assert [line.split(": ")[0] for line in leaky_heads(css)] == [
        "#a thead::before", "#a thead", "#a thead", ".b thead th", ".detail-run-header-row"]
    assert "WebKit" in leaky_heads(css)[0]


def test_see_through_catches_bad_css():
    css = "#shared-filter-bar { background: rgba(0, 0, 0, 0.9) } @media (x) { a, .roster-controls { background-color: rgba(0,0,0,.5); } }"
    assert see_through(css) == ["#shared-filter-bar", ".roster-controls"]


def test_parser_sees_single_line_multi_line_and_nested_rules():
    css = ".a { position: sticky; }\n.b {\n  position: sticky;\n}\n@media (x) { .c { position:sticky } .d { position: sticky; z-index: 1 } }"
    assert unstacked(css) == [".a", ".b", ".c"]


def test_every_sticky_rule_has_a_z_index():
    files = [ROOT / "dashboard.css", *sorted((ROOT / "site").glob("*.css"))]
    found = [(f.name, sel) for f in files for sel in unstacked(f.read_text(encoding="utf-8"))]
    assert [x for x in found if x[1] not in ALLOWED] == []
    assert sorted(set(ALLOWED) - {sel for _, sel in found}) == [], "stale allowlist entry"
