"""A card that only makes a thing must not also pay off on it (text-matching misfires)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_site  # noqa: E402


def test_text_roles():
    t = build_site.TEXT_SYNERGY
    makes, uses = t["sadness"]
    mourning = "Deal 10 damage.\nTransform this into Sadness and return it to your Hand."
    assert makes.search(mourning) and not uses.search(mourning)
    growth = "Gain 9 Block.\nTransform 1 random Sadness in your Hand into a copy of this card."
    assert uses.search(growth)
    assert uses.search("Transform 1 random Sadness in your Hand into Joy.")
    bs = t["block scaling"][1]
    assert not bs.search("The first time you gain Strength each combat, double the amount gained.")
    assert bs.search("The first time you gain Block from a card each turn, double the amount gained.")


if __name__ == "__main__":
    test_text_roles()
    print("ok")
