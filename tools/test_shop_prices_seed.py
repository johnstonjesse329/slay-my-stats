"""shop_prices_seed.py: the game's hashes and generators, one synthetic run per era, and what run.py makes of the
prices. The expected figures were worked out with a separate implementation of the same rules.

Run with: infra/.venv/Scripts/python -m unittest tools.test_shop_prices_seed  (from the repo root)
"""
import hashlib
import itertools
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import run  # noqa: E402
import shop_prices_seed as sps  # noqa: E402

SEED = "SYNTHETIC1"
# Parser version -> digest of the replay's eras, newest build and constants it shipped with. Stored runs are only
# re-read on a parser bump.
REPLAY_DIGESTS = {34: "4da97531ef3c4921"}
RARITY = {"C": "Common", "U": "Uncommon", "R": "Rare", "S": "Shop"}


def rarity_of(relic):
    return RARITY.get(relic.removeprefix("RELIC.")[:1])


def shop(left=("C1", "U1", "S1"), got=(), **ps):
    choices = [{"choice": f"RELIC.{r}", "was_picked": True} for r in got] + \
              [{"choice": f"RELIC.{r}", "was_picked": False} for r in left]
    return {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
            "player_stats": [{"relic_choices": choices, **ps}] * 2}


def held(*relics):
    choices = [{"choice": f"RELIC.{r}", "was_picked": True} for r in relics]
    return {"map_point_type": "elite", "rooms": [{"room_type": "elite"}],
            "player_stats": [{"relic_choices": choices}] * 2}


FAKE = {"map_point_type": "unknown", "rooms": [{"room_type": "event", "model_id": "EVENT.FAKE_MERCHANT"}],
        "player_stats": [{}, {}]}


def a_run(build, *nodes, players=1, **extra):
    return {"seed": SEED, "build_id": build, "players": [{"id": 1}, {"id": 2}][:players],
            "map_point_history": [list(nodes)], **extra}


def prices(data, seat=0):
    """{node index: the one price per row} (each row's set must hold one price)."""
    out = {}
    for n, rows in sps.replay_shops(data, seat, rarity_of).items():
        out[n] = [min(r) if r and len(r) == 1 else r for r in rows]
    return out


class Vectors(unittest.TestCase):
    def test_hashes(self):
        self.assertEqual(sps.xxh64(b""), 0xEF46DB3751D8E999)
        self.assertEqual(sps.xxh64(b"a"), 0xD24EC4F1A98C6E5B)
        self.assertEqual(sps.xxh64(b"0123456789" * 5), 5727635727632709941)
        self.assertEqual((sps.old_hash("shops"), sps.old_hash(SEED)), (2419795419, 1898667472))

    def test_generators(self):
        g = sps.xoshiro(0)
        self.assertEqual([next(g), next(g)], [0.6012629994179048, 0.7477740925472398])
        self.assertEqual([round(next(sps.system_random(s)) * 2147483647) for s in (0, 1, 42)],
                         [1559595546, 534011718, 1434747710])

    def test_a_price_on_the_half_rounds_to_even(self):
        self.assertEqual(sps.bounds(50), (42, 58))       # 42.5 and 57.5 in float32
        self.assertEqual(sps.bounds(250), (212, 288))    # 212.5 and 287.5


class Eras(unittest.TestCase):
    def check(self, build, first, second, seat=0, players=1):
        data = a_run(build, shop(), shop(), players=players)
        self.assertEqual(prices(data, seat), {0: first, 1: second})

    def test_first_builds_use_dot_net_random_and_the_old_bases(self):
        self.check("v0.99.1", [215, 265, 228], [196, 284, 216])

    def test_dot_net_random_after_the_price_cut(self):
        self.check("v0.103.2", [188, 239, 202], [172, 256, 192])

    def test_xoshiro_with_the_old_hash(self):
        self.check("v0.107.1", [174, 212, 207], [176, 203, 230])

    def test_xxh64_seeding(self):
        self.check("v0.111.0", [190, 255, 227], [150, 220, 220])

    def test_rarities_are_rolled_from_the_shops_stream(self):
        data = a_run("v0.114.0", shop(), shop(["C1", "C2", "S1"]))
        self.assertEqual(prices(data), {0: [200, 240, 226], 1: [150, 171, 220]})

    def test_a_shelf_with_other_rarities_is_not_replayed_and_the_next_one_is(self):
        # The first shop rolled Common then Uncommon: a Common cannot have fallen into the second slot.
        data = a_run("v0.114.0", shop(["U1", "C1", "S1"]), shop(["C1", "C2", "S1"]))
        self.assertEqual(prices(data), {1: [150, 171, 220]})

    def test_an_empty_rarity_pool_falls_through_to_the_next(self):
        self.assertIn(0, prices(a_run("v0.114.0", shop(["R1", "R2", "S1"]))))

    def test_the_second_seat_has_its_own_stream(self):
        data = a_run("v0.107.1", shop(), players=2)
        self.assertEqual(prices(data, 1), {0: [155, 211, 200]})

    def test_what_cannot_be_replayed(self):
        for name, data in (("co-op before v0.107.1", a_run("v0.107.0", shop(), players=2)),
                           ("newer build", a_run("v0.116.0", shop())),
                           ("older build", a_run("v0.97.0", shop())),
                           ("no seed", a_run("v0.114.0", shop(), seed="")),
                           ("converted save", a_run("v0.114.0", shop(), seed="old" + SEED)),
                           ("blitz", a_run("v0.114.0", shop(), game_mode="blitz")),
                           ("gameplay mod", a_run("v0.114.0", shop(), slay_my_stats_mod={
                               "mods": [{"id": "x", "affects_gameplay": True}]})),
                           ("two relics", a_run("v0.114.0", shop(["C1", "S1"])))):
            with self.subTest(name):
                self.assertEqual(prices(data), {})


class Walk(unittest.TestCase):
    def test_membership_card_halves_the_price(self):
        self.assertEqual(prices(a_run("v0.114.0", held("MEMBERSHIP_CARD"), shop())), {1: [100, 120, 113]})

    def test_the_fake_merchant_takes_six_draws(self):
        data = a_run("v0.114.0", FAKE, shop(["U1", "C1", "S1"]))
        self.assertEqual(prices(data), {1: [255, 171, 228]})

    def test_gold_that_fits_no_price_ends_the_replay_there(self):
        bought = dict(left=["C2", "S1"], got=["C1"], bought_relics=["RELIC.C1"])
        data = a_run("v0.111.0", shop(), shop(**bought, gold_spent=999), shop())
        self.assertEqual(sorted(prices(data)), [0])

    def test_the_courier_adds_the_restock_draws_to_later_shops(self):
        first = shop(got=["C9"], bought_relics=["RELIC.C9"], cards_gained=[{"id": "CARD.A"}],
                     bought_potions=["POTION.A"])
        self.assertEqual(prices(a_run("v0.114.0", held("THE_COURIER"), first, shop(["C1", "C2", "S1"])))[2],
                         [132, 145, 164])
        self.assertEqual(prices(a_run("v0.111.0", held("THE_COURIER"), first, shop()))[2], [137, 178, 146])

    def test_a_shelf_relic_may_be_a_restock(self):
        node = shop(["C1", "C2", "S1"], got=["C9"], bought_relics=["RELIC.C9"])
        rows = sps.replay_shops(a_run("v0.114.0", held("THE_COURIER"), node), 0, rarity_of)[1]
        # Slot 1 rolled Common and can still hold its first relic; slot 2 rolled Uncommon, so only a restock.
        self.assertEqual(rows, [None, {160, 124}, {124}, {180}])

    def test_the_courier_with_the_membership_card(self):
        self.assertEqual(prices(a_run("v0.114.0", held("THE_COURIER", "MEMBERSHIP_CARD"), shop())),
                         {1: [80, 96, 90]})

    def test_cards_a_relic_added_leave_later_shops_unknown(self):
        for relics, got in (((("BING_BONG",)), []), ((), ["DOLLYS_MIRROR"]), ((), ["ORRERY"])):
            with self.subTest(relics=relics, got=got):
                first = shop(got=got, cards_gained=[{"id": "CARD.A"}])
                data = a_run("v0.114.0", held("THE_COURIER", *relics), first, shop(["C1", "C2", "S1"]))
                self.assertNotIn(2, prices(data))


class Verdicts(unittest.TestCase):
    """run.py's void flag for the Common left in the first v0.114.0 shop, priced 200."""

    def left(self, *nodes, build="v0.114.0", row="ANCHOR", **extra):
        raw = {"start_time": 1, "ascension": 0, "seed": SEED, "build_id": build,
               "players": [{"character": "CHARACTER.IRONCLAD"}], "map_point_history": [list(nodes)], **extra}
        [loc] = run.parse_run_data(raw)["relicsOffered"]["RELIC." + row]
        return loc.get("void") or ("picked" if loc["picked"] else "skipped")

    @staticmethod
    def shelf(**ps):
        return shop(["ANCHOR", "AKABEKO", "BREAD"], **ps)   # Common, Uncommon, Shop

    @staticmethod
    def gold(amount, *relics):
        node = held(*relics)
        node["player_stats"][0] = {**node["player_stats"][0], "current_gold": amount}
        return node

    def test_the_replayed_price_decides(self):
        self.assertEqual(self.left(self.gold(200), self.shelf()), "skipped")
        self.assertEqual(self.left(self.gold(199), self.shelf()), "gold")

    def test_a_converted_save_is_judged_on_the_price_range(self):
        for gold, want in ((201, "skipped"), (200, "price_unknown"), (148, "gold")):
            with self.subTest(gold=gold):
                self.assertEqual(self.left(self.gold(gold), self.shelf(), seed="old" + SEED), want)

    def test_without_a_replay_only_the_price_range_decides(self):
        for gold, want in ((201, "skipped"), (200, "price_unknown"), (149, "price_unknown"), (148, "gold")):
            with self.subTest(gold=gold):
                self.assertEqual(self.left(self.gold(gold), self.shelf(), build="v0.116.0"), want)

    def test_gold_gained_in_the_room_is_of_unknown_timing(self):
        self.assertEqual(self.left(self.gold(150), self.shelf(gold_gained=50)), "price_unknown")
        self.assertEqual(self.left(self.gold(150), self.shelf(gold_gained=49)), "gold")

    def test_lucky_fysh_pays_after_a_card_is_bought(self):
        ps = {"gold_gained": 30, "cards_gained": [{"id": "CARD.A"}, {"id": "CARD.B"}]}
        self.assertEqual(self.left(self.gold(180, "LUCKY_FYSH"), self.shelf(**ps)), "gold")
        self.assertEqual(self.left(self.gold(180), self.shelf(**ps)), "price_unknown")

    def test_maw_bank_pays_on_walking_in_until_something_is_bought(self):
        arrived = self.shelf(gold_gained=12)
        self.assertEqual(self.left(self.gold(189, "MAW_BANK"), arrived, build="v0.116.0"), "skipped")
        bought = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
                  "player_stats": [{"gold_spent": 50, "current_gold": 189}]}
        self.assertEqual(self.left(self.gold(239, "MAW_BANK"), bought, arrived, build="v0.116.0"), "price_unknown")

    def test_the_fake_merchant_ignores_the_membership_card(self):
        fakes = [f"FAKE_{n}" for n in ("ANCHOR", "MANGO", "BLOOD_VIAL", "HAPPY_FLOWER", "LEES_WAFFLE", "ORICHALCUM")]
        event = {**FAKE, "map_point_type": "unknown", "player_stats": [
            {"relic_choices": [{"choice": f"RELIC.{f}", "was_picked": False} for f in fakes]}]}
        for gold, want in ((58, "skipped"), (57, "price_unknown"), (42, "price_unknown"), (41, "gold")):
            with self.subTest(gold=gold):
                self.assertEqual(self.left(self.gold(gold, "MEMBERSHIP_CARD"), event, row="FAKE_MANGO"), want)


class OldRarities(unittest.TestCase):
    MOVED = {"BAG_OF_MARBLES": ("Uncommon", "Common"), "BELLOWS": ("Uncommon", "Rare"),
             "LASTING_CANDY": ("Rare", "Uncommon"), "PERMAFROST": ("Common", "Uncommon"),
             "RED_MASK": ("Uncommon", "Common")}

    def test_rarity_and_list_price_before_the_boundary(self):
        for name, (before, now) in self.MOVED.items():
            rid = f"RELIC.{name}"
            with self.subTest(name):
                self.assertEqual(run.relic_shop_rarity(rid, "v0.99.1"), before)
                self.assertEqual(run.relic_shop_rarity(rid, "v0.100.0"), before)
                self.assertEqual(run.relic_shop_rarity(rid, "v0.101.0"), now)
                self.assertEqual(run.relic_list_price(rid, "v0.99.1"), sps.OLD_BASES[before])
                self.assertEqual(run.relic_list_price(rid, "v0.100.0"), sps.BASES[before])
                self.assertEqual(run.relic_list_price(rid, "v0.101.0"), sps.BASES[now])

    def test_the_replay_prices_the_old_rarity(self):
        raw = {"start_time": 1, "ascension": 0, "seed": SEED, "build_id": "v0.99.1",
               "players": [{"character": "CHARACTER.IRONCLAD", "id": 1}],
               "map_point_history": [[shop(["BAG_OF_MARBLES", "AKABEKO", "BREAD"])]]}
        seen = []
        real = sps.replay_shops

        def spy(*args):
            seen.append(real(*args))
            return seen[-1]

        with patch.object(sps, "replay_shops", spy):
            run.parse_run_data(raw)
        # The first row is priced from the Uncommon base of 250, not the Common base of 200.
        roll = next(itertools.islice(sps.shop_stream(sps.era_of((0, 99, 1)), SEED, 0, 1), 16, None))
        self.assertIn(sps.price(250, roll), seen[0][0][0])
        self.assertNotIn(sps.price(200, roll), seen[0][0][0])

    def test_the_price_range_uses_the_old_rarity(self):
        # No replay (a converted save): 250 rolls between 212 and 288, 200 between 170 and 230.
        for gold, want in ((288, "skipped"), (287, "price_unknown"), (212, "price_unknown"), (211, "gold")):
            node = held()
            node["player_stats"][0] = {"current_gold": gold}
            raw = {"start_time": 1, "ascension": 0, "seed": "old" + SEED, "build_id": "v0.99.1",
                   "players": [{"character": "CHARACTER.IRONCLAD"}],
                   "map_point_history": [[node, shop(["BAG_OF_MARBLES"])]]}
            [loc] = run.parse_run_data(raw)["relicsOffered"]["RELIC.BAG_OF_MARBLES"]
            with self.subTest(gold=gold):
                self.assertEqual(loc.get("void") or "skipped", want)


class Rows(unittest.TestCase):
    def test_null_and_odd_rows_neither_raise_nor_shift_the_prices(self):
        odd = [None, "x", {"choice": 7, "was_picked": False}, {"choice": None}, {}]
        node = shop(["ANCHOR", "AKABEKO", "BREAD"])
        node["player_stats"] = [{"current_gold": 500, "relic_choices": odd + node["player_stats"][0]["relic_choices"]}]
        raw = {"start_time": 1, "ascension": 0, "seed": SEED, "build_id": "v0.114.0",
               "players": [{"character": "CHARACTER.IRONCLAD"}], "map_point_history": [[node]]}
        offered = run.parse_run_data(raw)["relicsOffered"]
        self.assertEqual(sorted(offered), ["RELIC.AKABEKO", "RELIC.ANCHOR", "RELIC.BREAD"])
        self.assertEqual([len(v) for v in offered.values()], [1, 1, 1])


class CourierCounts(unittest.TestCase):
    def reason(self, ps, got=(), **data):
        return sps.courier_draws_unknown(data, ps, {sps.COURIER}, set(got))

    def test_when_the_draws_cannot_be_counted(self):
        self.assertIsNone(self.reason({}))
        self.assertIsNone(self.reason({"gold_spent": 50, "bought_relics": ["RELIC.C9"]}, ["RELIC.C9"]))
        self.assertTrue(self.reason({}, modifiers=[{"id": "MODIFIER.HOARDER"}]))
        self.assertTrue(self.reason({}, ["RELIC.C9"]))
        self.assertIsNone(self.reason({"gold_spent": 50, "cards_gained": [{"id": "CARD.A"}]}))
        self.assertIsNone(self.reason({"gold_spent": 50, "cards_removed": [{"id": "CARD.A"}]}))
        self.assertTrue(self.reason({"gold_spent": 50}))
        self.assertTrue(self.reason({"gold_lost": 50}))
        self.assertTrue(self.reason({"gold_lost": 50, "gold_spent": 0, "cards_gained": [{"id": "CARD.A"}]}))

    def test_such_a_visit_has_no_prices_and_ends_the_replay(self):
        data = a_run("v0.114.0", held("THE_COURIER"), shop(), shop(gold_spent=50), shop())
        self.assertEqual(sorted(prices(data)), [1])
        data = a_run("v0.114.0", held("THE_COURIER"), shop(), modifiers=[{"id": "MODIFIER.HOARDER"}])
        self.assertEqual(prices(data), {})


class PlayerId(unittest.TestCase):
    def test_no_replay_without_a_numeric_id_where_it_seeds_the_shops(self):
        for player in ({}, {"id": None}, {"id": "x"}):
            with self.subTest(player=player):
                self.assertEqual(prices(a_run("v0.99.1", shop(), players=1) | {"players": [player]}), {})
                self.assertIn(0, prices(a_run("v0.107.1", shop()) | {"players": [player]}))


class Versions(unittest.TestCase):
    def test_a_missing_patch_number_is_zero(self):
        self.assertFalse(run._older_than("v0.100", "v0.100.0"))
        self.assertFalse(run._older_than("v0.100.0", "v0.100"))
        self.assertTrue(run._older_than("v0.99.1", "v0.100"))
        self.assertFalse(run._older_than(None, "v0.100.0"))


class Digest(unittest.TestCase):
    def test_a_changed_era_or_constant_comes_with_a_parser_bump(self):
        constants = {k: sorted(v) if isinstance(v, set) else v for k, v in vars(sps).items() if k.lstrip("_").isupper()}
        digest = hashlib.sha256(repr(sorted(constants.items())).encode()).hexdigest()[:16]
        pinned = REPLAY_DIGESTS[max(v for v in REPLAY_DIGESTS if v <= run.PARSER_VERSION)]
        self.assertEqual(digest, pinned, "shop_prices_seed.py's eras or constants changed. Stored runs are only re-read "
                         "on a parser bump: raise run.PARSER_VERSION and add that version with this digest to "
                         "REPLAY_DIGESTS")


class Bundle(unittest.TestCase):
    def test_run_imports_from_a_folder_holding_only_the_bundled_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("run.py", "relic_rolls.py", "shop_prices_seed.py"):
                shutil.copy(ROOT / name, tmp)
            out = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import run",
                                  tmp], capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
