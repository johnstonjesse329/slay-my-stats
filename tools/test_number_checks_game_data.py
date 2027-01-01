"""The game_values rule on a tiny made-up game source and made-up data: a pass, then one planted mistake
per kind of value."""
import copy
import json
import os

import pytest

import check_published  # noqa: F401  (puts the folders the rules import from on the path)

from number_checks import game_data as gd
from number_checks import registry
from number_checks.base import Skipped

STRIKE = '''public sealed class BigStrike : CardModel
{
	public override IEnumerable<CardKeyword> CanonicalKeywords => new ReadOnly<CardKeyword>(CardKeyword.Exhaust);
	protected override IEnumerable<DynamicVar> CanonicalVars => new ReadOnly<DynamicVar>(new DynamicVar[5]
	{
		new DamageVar(6m, ValueProp.Move),
		new BlockVar(5m, ValueProp.Move),
		new PowerVar<WeakPower>(1m),
		new CalculationBaseVar(4m),
		new CalculatedDamageVar(ValueProp.Move).WithMultiplier((CardModel c, Creature? _) => 1m)
	});
	public override CardMultiplayerConstraint MultiplayerConstraint => CardMultiplayerConstraint.MultiplayerOnly;
	public override int CanonicalStarCost => 2;
	public BigStrike()
		: base(2, CardType.Attack, CardRarity.Common, TargetType.AnyEnemy)
	{
	}
	protected override void OnUpgrade()
	{
		base.DynamicVars.Damage.UpgradeValueBy(3m);
		base.DynamicVars.Weak.UpgradeValueBy(1m);
		base.EnergyCost.UpgradeBy(-1);
		RemoveKeyword(CardKeyword.Exhaust);
	}
}
'''
# one number that is not a literal and one upgrade statement the patterns do not know
ODD = '''public sealed class Odd : CardModel
{
	protected override IEnumerable<DynamicVar> CanonicalVars => new ReadOnly<DynamicVar>(new DamageVar(Now, ValueProp.Move));
	public Odd()
		: base(1, CardType.Skill, CardRarity.Rare, TargetType.Self)
	{
	}
	protected override void OnUpgrade()
	{
		Recount();
	}
}
'''
RELIC = '''public sealed class Coin : RelicModel
{
	public override RelicRarity Rarity => RelicRarity.Common;
	protected override IEnumerable<DynamicVar> CanonicalVars => new ReadOnly<DynamicVar>(new GoldVar(15));
}
'''
CARD_OF_MEMBERS = '''public sealed class MembershipCard : RelicModel
{
	protected override IEnumerable<DynamicVar> CanonicalVars => new ReadOnly<DynamicVar>(new DynamicVar("Discount", 50m));
	public override RelicRarity Rarity => RelicRarity.Shop;
	public override decimal ModifyMerchantPrice(Player player, MerchantEntry entry, decimal originalPrice)
	{
		return originalPrice * (base.DynamicVars["Discount"].BaseValue / 100m);
	}
}
'''
POTION = '''public sealed class Tonic : PotionModel
{
	public override PotionRarity Rarity => PotionRarity.Rare;
	protected override IEnumerable<DynamicVar> CanonicalVars => new ReadOnly<DynamicVar>(new HealVar(20m));
}
'''
RELIC_MODEL = '''	public virtual int MerchantCost => Rarity switch
	{
		RelicRarity.Common => 175,
		RelicRarity.Shop => 200,
	};
'''
SHOP = '''	private static int GetCost(CardModel card)
	{
		int num = card.Rarity switch
		{
			CardRarity.Rare => 150,
			_ => 50,
		};
		if (card.Pool is ColorlessCardPool)
		{
			num = Mathf.RoundToInt((float)num * 1.15f);
		}
		return num;
	}
'''

VARS = {"Damage": 6, "Block": 5, "WeakPower": 1, "CalculationBase": 4, "CalculatedDamage": 4}
UP = {"Damage": 9.0, "Block": 5.0, "WeakPower": 2.0, "CalculationBase": 4.0, "CalculatedDamage": 4.0}


MEASURED = "infra/lambda/ingest/measured.py"
_TEMPORARY = """public abstract class TemporaryPower : PowerModel
{
	public override PowerType Type
	{
		get
		{
			if (!IsPositive)
			{
				return PowerType.Debuff;
			}
			return PowerType.Buff;
		}
	}
	protected virtual bool IsPositive => true;
}
"""
POWERS = (
    ("Models/Powers/TemporaryPower.cs", _TEMPORARY),
    ("Models/Powers/WeakPower.cs",
     "public sealed class WeakPower : PowerModel\n{\n\tpublic override PowerType Type => PowerType.Debuff;\n}\n"),
    ("Models/Powers/ShriekingDownPower.cs",
     "public class ShriekingDownPower : TemporaryPower\n{\n\tprotected override bool IsPositive => false;\n}\n"),
    ("Models/Powers/FlexPower.cs", "public class FlexPower : TemporaryPower\n{\n}\n"),
)


def debuff_list(names):
    return f'_DEBUFFS = frozenset(f"POWER.{{name}}_POWER" for name in """\n    {names}\n""".split())\n'


def made_up():
    card = {"energy": 2, "energyUpgraded": 1, "type": "Attack", "rarity": "Common", "costsX": False, "stars": 2,
            "starsX": False, "maxUpgradeLevel": 1, "multiplayerOnly": True, "keywords": ["Exhaust"],
            "keywordsUpgraded": [], "vars": dict(VARS), "varsUpgraded": dict(UP)}
    return {
        "card_data.json": {"CARD.BIG_STRIKE": card},
        "relic_data.json": {"RELIC.COIN": {"rarity": "Common",
                                           "vars": {"Gold": 15.0, "Emphasis0": "15", "Emphasis1": "3"}}},
        "potion_data.json": {"POTION.TONIC": {"rarity": "Rare", "vars": {"Heal": 20}}},
        "card_game_data.json": {"Cards": [{
            "Entry": "BIG_STRIKE", "Cost": 2, "Type": "Attack", "Rarity": "Common", "CostsX": False, "Stars": 2,
            "StarsX": False, "MaxUpgradeLevel": 1, "MultiplayerConstraint": "MultiplayerOnly",
            "Keywords": ["Exhaust"], "Vars": dict(VARS),
            "EnergyUpgraded": 1, "KeywordsUpgraded": [],
            "VarsUpgraded": dict(UP)}]},
        "shop_prices.json": {"base": {"Rare": 150}, "default": 50, "colorlessMultiplier": 1.15,
                             "discountRelics": {"RELIC.MEMBERSHIP_CARD": 50}},
        "relic_prices.json": {"prices": {"RELIC.COIN": 175, "RELIC.MEMBERSHIP_CARD": 200}},
        "data_provenance.json": {"gameVersion": "v1.0.0"},
    }


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def run(tmp_path, monkeypatch):
    """run(files, snapshot=None, **source) -> what the rule returns."""
    pck, root = tmp_path / "pck", tmp_path / "repo"
    core = pck / "src" / "Core"
    for name, text in (("Models/Cards/BigStrike.cs", STRIKE), ("Models/Cards/Odd.cs", ODD),
                       ("Models/Relics/Coin.cs", RELIC), ("Models/Relics/MembershipCard.cs", CARD_OF_MEMBERS),
                       ("Models/Potions/Tonic.cs", POTION), ("Models/RelicModel.cs", RELIC_MODEL),
                       ("Entities/Merchant/MerchantCardEntry.cs", SHOP), *POWERS):
        write(core / name, text)
    write(pck / "release_info.json", json.dumps({"version": "v1.0.0"}))
    write(pck / "localization" / "eng" / "relics.json",
          json.dumps({"COIN.description": "Gain {Gold} Gold [blue]3[/blue] times."}))
    monkeypatch.setattr(gd, "SOURCE", pck)
    monkeypatch.setattr(gd, "ROOT", root)

    def call(files, snapshot=None):
        for name, content in files.items():
            write(root / name, json.dumps(content))
        if not (root / MEASURED).is_file():
            write(root / MEASURED, debuff_list("WEAK SHRIEKING_DOWN"))
        if snapshot is not None:
            write(root / "game_builds" / "v1.0.0.json", json.dumps(
                {"catalog": {"cardData": snapshot}, "toplevel": {"text": {}}}))
            write(root / gd.VERIFIED, json.dumps({"v1.0.0": gd.snapshot_hash(root / "game_builds" / "v1.0.0.json")}))
        return gd.game_values(None, {})
    call.debuffs = lambda: gd.debuff_list(None, {})
    return call


def test_passes(run):
    files = made_up()
    n, bad, unjudged = run(files, snapshot=files["card_data.json"])
    assert bad == []
    assert n > 60
    assert unjudged == []


def test_unreadable_is_unjudged(run):
    files = made_up()
    files["card_data.json"]["CARD.ODD"] = {"energy": 1, "type": "Skill", "rarity": "Rare", "maxUpgradeLevel": 1,
                                           "vars": {"Damage": 4}}
    files["card_data.json"]["CARD.GONE"] = {}
    n, bad, unjudged = run(files)
    assert bad == []
    assert [u.split(":")[0] for u in unjudged] == [
        "OnUpgrade holds a statement the patterns cannot read",
        "a number that is not a literal in the source",
        "no class of that name in the source"]


def card(files):
    return files["card_data.json"]["CARD.BIG_STRIKE"]


def relic(files):
    return files["relic_data.json"]["RELIC.COIN"]


def game_card(files):
    return files["card_game_data.json"]["Cards"][0]


MISTAKES = {
    "cost": lambda f: card(f).update(energy=1),
    "upgraded cost": lambda f: card(f).update(energyUpgraded=0),
    "damage": lambda f: card(f)["vars"].update(Damage=7),
    "upgraded damage": lambda f: card(f)["varsUpgraded"].update(Damage=10.0),
    "block": lambda f: card(f)["vars"].update(Block=4),
    "other value": lambda f: card(f)["vars"].update(WeakPower=2),
    "value missing": lambda f: card(f)["vars"].pop("Block"),
    "value too many": lambda f: card(f)["vars"].update(Cards=1),
    "calculated value": lambda f: card(f)["vars"].update(CalculatedDamage=6),
    "rarity": lambda f: card(f).update(rarity="Rare"),
    "type": lambda f: card(f).update(type="Skill"),
    "x cost": lambda f: card(f).update(costsX=True),
    "stars": lambda f: card(f).update(stars=1),
    "max upgrades": lambda f: card(f).update(maxUpgradeLevel=2),
    "multiplayer": lambda f: card(f).update(multiplayerOnly=False),
    "keywords": lambda f: card(f).update(keywords=[], keywordsUpgraded=[]),
    "upgraded keywords": lambda f: card(f).update(keywordsUpgraded=["Exhaust"]),
    "game data value": lambda f: game_card(f)["Vars"].update(Damage=8),
    "game data upgraded cost": lambda f: game_card(f).update(EnergyUpgraded=2),
    "relic rarity": lambda f: relic(f).update(rarity="Rare"),
    "relic value": lambda f: relic(f)["vars"].update(Gold=16.0),
    "relic printed value": lambda f: relic(f)["vars"].update(Emphasis0="16"),
    "relic printed literal": lambda f: relic(f)["vars"].update(Emphasis1="4"),
    "potion rarity": lambda f: f["potion_data.json"]["POTION.TONIC"].update(rarity="Common"),
    "potion value": lambda f: f["potion_data.json"]["POTION.TONIC"]["vars"].update(Heal=25),
    "card price": lambda f: f["shop_prices.json"]["base"].update(Rare=140),
    "default price": lambda f: f["shop_prices.json"].update(default=40),
    "colorless price": lambda f: f["shop_prices.json"].update(colorlessMultiplier=1.2),
    "discount": lambda f: f["shop_prices.json"]["discountRelics"].update({"RELIC.MEMBERSHIP_CARD": 30}),
    "relic price": lambda f: f["relic_prices.json"]["prices"].update({"RELIC.COIN": 150}),
    "relic price missing": lambda f: f["relic_prices.json"]["prices"].pop("RELIC.COIN"),
}


@pytest.mark.parametrize("kind", MISTAKES)
def test_planted_mistake_fails(run, kind):
    files = copy.deepcopy(made_up())
    MISTAKES[kind](files)
    _, bad, _ = run(files)
    assert len(bad) >= 1
    assert len({field.split(" [")[0] for field, _, _ in bad}) <= 2  # the value, and what is read off it


@pytest.mark.parametrize("listed, wrong", [("WEAK", "SHRIEKING_DOWN"), ("WEAK SHRIEKING_DOWN FLEX", "FLEX"),
                                           ("SHRIEKING_DOWN", "WEAK")])
def test_a_debuff_list_that_differs_from_the_source_fails(run, tmp_path, listed, wrong):
    write(tmp_path / "repo" / MEASURED, debuff_list(listed))
    n, bad, unjudged = run.debuffs()
    assert [field for field, _, _ in bad] == [f"measured.py debuffs.POWER.{wrong}_POWER"]
    assert not unjudged
    assert run(made_up())[1] == []  # game_values does not judge the list


def test_a_matching_debuff_list_passes(run, tmp_path):
    write(tmp_path / "repo" / MEASURED, debuff_list("WEAK SHRIEKING_DOWN"))
    n, bad, unjudged = run.debuffs()
    assert n == 2 and bad == [] and unjudged == []


def test_only_the_nine_named_debuffs_are_excepted():
    (rule,) = [r for r in gd.RULES if r.name == "debuff_list"]
    ((_, known),) = rule.exceptions
    assert not rule.faults
    assert len(gd.UNLISTED_DEBUFFS) == 9
    assert all(known(None, field, False, True) for field in gd.UNLISTED_DEBUFFS)
    assert not known(None, "measured.py debuffs.POWER.TENTH_POWER", False, True)
    assert not known(None, "measured.py debuffs.POWER.MANGLE_POWER", True, False)


def test_newest_build_is_judged_and_traced(run):
    files = made_up()
    built = copy.deepcopy(files["card_data.json"])
    built["CARD.BIG_STRIKE"]["vars"]["Damage"] = 7
    _, bad, _ = run(files, snapshot=built)
    assert bad == [("game_builds/v1.0.0.json card_data.json CARD.BIG_STRIKE.vars.Damage [Cards/BigStrike.cs:6]",
                    7.0, 6.0)]


def test_skipped_without_source(run, monkeypatch, tmp_path):
    monkeypatch.setattr(gd, "SOURCE", tmp_path / "nothing")
    assert isinstance(run(made_up()), Skipped)


def test_skipped_on_another_version(run):
    files = made_up()
    files["data_provenance.json"]["gameVersion"] = "v0.9.0"
    result = run(files)
    assert isinstance(result, Skipped) and "v1.0.0" in result.reason


def test_version_from_the_extraction_log(tmp_path):
    pck, game = tmp_path / "pck", tmp_path / "game"
    write(game / "a.pck", "x")
    write(game / "release_info.json", json.dumps({"version": "v2.0.0"}))
    write(pck / "gdre_export.log", f"Opening file: {(game / 'a.pck').as_posix()}\n")
    assert gd.source_version(pck, tmp_path) == "v2.0.0"
    later = (pck / "gdre_export.log").stat().st_mtime + 60
    os.utime(game / "a.pck", (later, later))  # the game has been updated since
    assert gd.source_version(pck, tmp_path) is None


def test_needs_covers_the_imports():
    assert registry.missing_imports(gd.RULES[0], gd.Path(__file__).resolve().parents[1]) == []


def test_a_wrong_cost_in_an_old_snapshot_fails(run, tmp_path, monkeypatch):
    """Only the source's own version is compared with the source: every other snapshot goes by its hash."""
    old = tmp_path / "repo" / "game_builds" / "v0.9.0.json"
    write(old, json.dumps({"catalog": {"cardData": {"BigStrike": {"cost": 2}}}}))
    write(tmp_path / "repo" / gd.VERIFIED, json.dumps({"v0.9.0": gd.snapshot_hash(old)}))
    assert run(made_up())[1] == []
    write(old, json.dumps({"catalog": {"cardData": {"BigStrike": {"cost": 3}}}}))
    (bad,) = run(made_up())[1]
    assert bad[0].startswith("game_builds/v0.9.0.json is not the snapshot last verified")
    monkeypatch.setattr(gd, "SOURCE", tmp_path / "no-source")  # it fails without the source too
    assert len(run(made_up())[1]) == 1


def test_a_snapshot_nobody_verified_fails(run, tmp_path):
    write(tmp_path / "repo" / "game_builds" / "v0.9.0.json", "{}")
    ((_, _, expected),) = run(made_up())[1]
    assert expected == "a verified hash, none is recorded"


def test_the_compared_snapshot_has_its_hash_checked_and_a_recorded_one_must_exist(run, tmp_path):
    files = made_up()
    assert run(files, snapshot=files["card_data.json"])[1] == []
    new = tmp_path / "repo" / "game_builds" / "v1.0.0.json"
    write(new, json.dumps({**json.loads(new.read_text(encoding="utf-8")), "extra": 1}))
    (bad,) = run(files)[1]
    assert bad[0].startswith("game_builds/v1.0.0.json is not the snapshot last verified")
    new.unlink()
    assert run(files)[1] == [("game_builds/v1.0.0.json is recorded as verified", "missing", "there")]


def test_recording_says_when_the_source_was_not_compared(run, tmp_path, monkeypatch, capsys):
    import record_game_builds
    write(tmp_path / "repo" / "game_builds" / "v0.9.0.json", "{}")
    (tmp_path / "repo" / "tools").mkdir(parents=True)
    monkeypatch.setattr(gd, "SOURCE", tmp_path / "no-source")
    assert record_game_builds.main(["v0.9.0"]) == 0
    assert "NOT compared with the game source: the decompiled" in capsys.readouterr().out
