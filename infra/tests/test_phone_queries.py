"""The compact phone header and Feedback tab need a touch pointer to apply sideways, so a short desktop window
keeps the desktop ones. Only these two rules are checked."""
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[2] / "site"
RULES = [("players.css", '.site-nav { grid-template-areas: "brand brand right"; row-gap'),
         ("feedback.js", "#launcher:not(.sent){top:auto")]


@pytest.mark.parametrize("name,first_rule", RULES)
def test_landscape_half_needs_a_touch_pointer(name, first_rule):
    text = (SITE / name).read_text(encoding="utf-8")
    assert text.count(first_rule) == 1
    query = re.findall(r"@media([^{]*)\{", text[:text.index(first_rule)])[-1]
    landscape = [part for part in query.split(",") if "landscape" in part]
    assert landscape, query
    for part in landscape:
        assert re.search(r"\(\s*pointer\s*:\s*coarse\s*\)", part), query
