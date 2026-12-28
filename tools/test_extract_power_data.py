"""The enemy-move reading in extract_power_data, on source snippets: no decompile needed."""
import unittest

import extract_power_data as ex

ASC = "AscensionHelper.GetValueIfAscension(AscensionLevel.DeadlyEnemies, {}, {})"


def source(*moves, props=""):
    return "class M : MonsterModel {\n" + props + "\n" + "\n".join(moves) + "\n}"


def move(name, *intents, after=";"):
    return f'MoveState s = new MoveState("{name}", Do, {", ".join(intents)}){after}'


def intents(src, name=None):
    moves = ex.scan_monster(src)["moves"]
    return next(m["intents"] for m in moves if name is None or m["id"] == name)


class Moves(unittest.TestCase):
    def test_a_move_followed_by_an_initializer_is_read(self):
        src = source('MoveState b = (MoveState)(a.FollowUpState = new MoveState("SWOOP", Do, new SingleAttackIntent(16))\n'
                     "{\n\tFollowUpState = a\n});")
        self.assertEqual(intents(src, "SWOOP"), [{"type": "SingleAttack", "dmg": 16, "hits": 1}])

    def test_nested_parentheses_in_an_attack(self):
        src = source(move("CLAW", "new MultiAttackIntent(Damage, () => (Count))"),
                     move("HIT", "new SingleAttackIntent(() => Damage)"),
                     props="private int Damage => 4;")
        self.assertEqual(intents(src, "HIT"), [{"type": "SingleAttack", "dmg": 4, "hits": 1}])
        self.assertEqual([i["type"] for i in intents(src, "CLAW")], ["MultiAttack"])

    def test_several_intents_in_one_move(self):
        src = source(move("M", "new SingleAttackIntent(3)", "new MultiAttackIntent(2, 4)", "new DebuffIntent()"))
        self.assertEqual(intents(src), [{"type": "SingleAttack", "dmg": 3, "hits": 1},
                                        {"type": "MultiAttack", "dmg": 2, "hits": 4}, {"type": "Debuff"}])


class Dread(unittest.TestCase):
    CLAW = move("CLAW", "new MultiAttackIntent(Damage, () => ClawTotalCount)")

    def claw(self, getter):
        props = f"private int Damage => {ASC.format(11, 10)};\nprivate int BaseClawCount\n{{ get {{ {getter} }} }}"
        return intents(source(self.CLAW, props=props))[0]

    def test_a_getter_that_picks_by_mode(self):
        for getter in ("if (!AscensionHelper.IsDread()) { return 3; } return 4;",
                       "if (AscensionHelper.IsDread())\n{\nreturn 4;\n}\nreturn 3;"):
            with self.subTest(getter=getter):
                self.assertEqual(self.claw(getter), {"type": "MultiAttack", "dmg": 10, "dmgAsc": 11, "hits": 3,
                                                     "hitsDread": 4})

    def test_the_suffix_adds_to_the_ascension_value(self):
        src = source(move("M", "new SingleAttackIntent(Damage)"),
                     props=f"private int Damage => {ASC.format(35, 31)} + (AscensionHelper.IsDread() ? 5 : 0);")
        self.assertEqual(intents(src), [{"type": "SingleAttack", "dmg": 31, "dmgAsc": 35, "dmgDread": 40, "hits": 1}])

    def test_no_dread_field_when_the_mode_changes_nothing(self):
        src = source(move("M", "new SingleAttackIntent(Damage)"),
                     props="private int Damage => 7 + (AscensionHelper.IsDread() ? 0 : 0);")
        self.assertEqual(intents(src), [{"type": "SingleAttack", "dmg": 7, "hits": 1}])


class Levels(unittest.TestCase):
    def raised_at(self, level, extra=""):
        return source(move("M", "new SingleAttackIntent(Damage)"), props=(
            f"private int Damage => AscensionHelper.GetValueIfAscension(AscensionLevel.{level}, 8, 7){extra};"))

    def test_a_tough_enemies_attack_is_marked_for_its_tier(self):
        self.assertEqual(intents(self.raised_at("ToughEnemies")),
                         [{"type": "SingleAttack", "dmg": 7, "dmgAsc": 8, "dmgTough": 8, "hits": 1}])
        self.assertNotIn("dmgTough", intents(self.raised_at("DeadlyEnemies"))[0])

    def test_a_level_no_tier_reads_fails(self):
        src = self.raised_at("SwarmingElites")
        with self.assertRaises(SystemExit) as caught:
            ex.check_monster("MONSTER.M", ex.scan_monster(src), src)
        self.assertIn("SwarmingElites", str(caught.exception))

    def test_a_number_added_to_the_call_is_not_ignored(self):
        for extra in (" + 2", " * 2", " + Extra + 1"):
            with self.subTest(extra=extra):
                self.assertEqual(intents(self.raised_at("DeadlyEnemies", extra))[0]["dmg"], None)
        self.assertEqual(intents(self.raised_at("DeadlyEnemies", " + base.Creature.GetPowerAmount<P2>()"))[0]["dmg"], 7)


class Guard(unittest.TestCase):
    def check(self, src, monster="MONSTER.M", mon=None):
        ex.check_monster(monster, mon or ex.scan_monster(src), src)

    def fails(self, *words, **kwargs):
        with self.assertRaises(SystemExit) as caught:
            self.check(**kwargs)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_a_clean_monster_passes(self):
        self.check(source(move("M", "new SingleAttackIntent(3)")))

    def test_a_move_the_reading_missed(self):
        self.fails("MONSTER.M", "HIDDEN", "not read", src=source(move("HIDDEN", "new BuffIntent()")), mon={"moves": []})

    def test_a_move_without_a_literal_name(self):
        self.fails("MONSTER.M", "literal", src=source("x = new MoveState(Name, Do, new BuffIntent());"))

    def test_an_attack_the_reading_missed(self):
        src = source(move("M", "new SingleAttackIntent(3)", "new DeathBlowIntent(() => 4)"))
        self.fails("MONSTER.M M", "2 attack intents", src=src,
                   mon={"moves": [{"id": "M", "intents": [{"type": "SingleAttack", "dmg": 3, "hits": 1}]}]})

    def test_an_attack_built_outside_its_move(self):
        src = source("var a = new SingleAttackIntent(3);", move("M", "a"))
        self.fails("outside a move", src=src)

    def test_an_attack_with_no_damage_or_hits(self):
        self.fails("MONSTER.M M", "no dmg", src=source(move("M", "new SingleAttackIntent(Unknown)")))
        self.fails("MONSTER.M M", "no hits", src=source(move("M", "new MultiAttackIntent(3, Unknown)")))

    def test_a_dread_shape_not_read_is_not_dropped(self):
        src = source(move("M", "new SingleAttackIntent(Damage)"),
                     props="private int Damage => 7 + (AscensionHelper.IsDread() ? 2 : 1);")
        self.fails("no dmg", src=src)

    def test_only_the_giants_explosion_may_have_no_damage(self):
        src = source(move("EXPLODE_MOVE", "new DeathBlowIntent(() => Built)"))
        self.check(src, monster="MONSTER.WATERFALL_GIANT")
        self.fails("no dmg", src=src, monster="MONSTER.GAS_BOMB")


if __name__ == "__main__":
    unittest.main()
