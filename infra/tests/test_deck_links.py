"""deckLinks (js/card-face.js): starter items don't count toward the 2-source threshold."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parents[2] / "js" / "card-face.js").read_text(encoding="utf-8")

CARDS = {"BODYGUARD": "Common", "UNLEASH": "Common", "OTHER_SUMMON": "Common", "STRIKE": "Basic",
         "BASIC_SUMMON": "Basic", "STARTER_MAKER": "Basic"}
RELICS = {"BOUND_PHYLACTERY": "Starter"}
TABLE = {"cards": {"BODYGUARD": [["osty"], []], "UNLEASH": [[], ["osty"]], "OTHER_SUMMON": [["osty"], []],
                   "BASIC_SUMMON": [["osty"], []]},
         "relics": {"BOUND_PHYLACTERY": [["osty"], []]}}


def run_links(deck, relics):
    body = re.search(r"const MIN_LINK_SOURCES.*?^}\n", SRC, re.S | re.M)[0]
    script = f"""
const DATA = {{ synergy: {json.dumps(TABLE)} }};
const C = {json.dumps(CARDS)}, R = {json.dumps(RELICS)};
const cardInfo = id => ({{ rarity: C[id], title: id }}), relicInfo = id => ({{ rarity: R[id], title: id }});
const fmtCardLabel = x => x, fmtRelicLabel = x => x;
function cardVariantSuffix() {{ return ""; }}
function cardSynergyRow(c, table) {{ return table.cards[c.id]; }}
{body}
const out = deckLinks({json.dumps([{"id": d} for d in deck])}, {json.dumps([{"id": r} for r in relics])});
console.log(JSON.stringify(out.map(l => [l.key, l.feeders.map(f => f.id), l.users.map(u => u.id)])));
"""
    return json.loads(subprocess.check_output([shutil.which("node"), "-e", script]))


@unittest.skipUnless(shutil.which("node"), "Node required")
class DeckLinksStarter(unittest.TestCase):
    def test_starter_relic_does_not_make_the_threshold(self):
        self.assertEqual(run_links(["BODYGUARD", "UNLEASH"], ["BOUND_PHYLACTERY"]), [])

    def test_two_real_sources_still_list_the_starter_relic(self):
        out = run_links(["BODYGUARD", "OTHER_SUMMON", "UNLEASH"], ["BOUND_PHYLACTERY"])
        self.assertEqual(len(out), 1)
        self.assertIn("BOUND_PHYLACTERY", out[0][1])
        self.assertEqual(out[0][2], ["UNLEASH"])

    def test_two_copies_of_one_real_source_count(self):
        out = run_links(["BODYGUARD", "BODYGUARD", "UNLEASH"], [])
        self.assertEqual(len(out), 1)

    def test_basic_card_does_not_make_the_threshold(self):
        self.assertEqual(run_links(["BODYGUARD", "BASIC_SUMMON", "UNLEASH"], []), [])

    def test_basic_card_listed_when_real_sources_qualify(self):
        out = run_links(["BODYGUARD", "OTHER_SUMMON", "BASIC_SUMMON", "UNLEASH"], [])
        self.assertIn("BASIC_SUMMON", out[0][1])


if __name__ == "__main__":
    unittest.main()
