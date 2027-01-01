"""Rules on the game values the site shows, against the game source.

The C# is read here with its own fixed patterns, apart from the tools that made the data. A class or a
statement the patterns cannot read is unjudged with a reason, never a pass. The data judged is each set
(the top-level files, the newest game_builds/ snapshot) made from the same game version as the source.
"""
import hashlib
import json
import re
from pathlib import Path

from number_checks.base import Rule, Skipped
from pck_root import find_pck_root

ROOT = Path(__file__).resolve().parents[2]
SOURCE = None  # the extraction folder; None looks it up
# The hash of every game_builds snapshot as last verified, written by tools/record_game_builds.py.
VERIFIED = "tools/game_builds_verified.json"

_NUMBER = re.compile(r"(-?\d+(?:\.\d+)?)[mf]?$")
_DERIVED = re.compile(r"Emphasis\d+$")  # a relic text's printed copy of one of its numbers
_NOT_SOLD = 999999999
_TEXT = "text"  # a declared var that holds a name or a flag, not a number


def slug(name):
    """The game's Slugify of a class name."""
    return re.sub(r"(?<=[A-Za-z0-9])(?=[A-Z])", "_", name).upper()


# -- the source ------------------------------------------------------------------

def source_version(pck, root):
    """The game version the extraction was made from, or None when nothing on this machine says."""
    for path, key in ((pck / "release_info.json", "version"),
                      (root / "local_data" / "refresh_state.json", "gameVersion")):
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig")).get(key)
    # The extraction's own log names the .pck it opened; release_info.json beside that .pck still
    # describes it only while the .pck is no newer than the log.
    log = pck / "gdre_export.log"
    if log.is_file():
        opened = re.search(r"^Opening file: (.+\.pck)\s*$", log.read_text(encoding="utf-8", errors="replace"), re.M)
        if opened:
            game = Path(opened[1])
            info = game.parent / "release_info.json"
            if game.is_file() and info.is_file() and game.stat().st_mtime <= log.stat().st_mtime:
                return json.loads(info.read_text(encoding="utf-8-sig")).get("version")
    return None


class Source:
    """One model folder's classes by id, each read when first asked for."""

    def __init__(self, core, folder, base, prefix):
        self.base = base
        self.by_class = {p.stem: p for p in (core / "Models" / folder).glob("*.cs")}
        self.files = {f"{prefix}.{slug(n)}": p for n, p in self.by_class.items()}
        self.text = {}

    def read(self, path):
        if path not in self.text:
            self.text[path] = path.read_text(encoding="utf-8-sig")
        return self.text[path]

    def chain(self, key):
        """[(path, text)] of the class and the classes it inherits from, short of the base model."""
        out, path = [], self.files[key]
        while path:
            text = self.read(path)
            out.append((path, text))
            parent = re.search(r"\bclass \w+ : (\w+)", text)
            if not parent or parent[1] == self.base:
                break
            path = self.by_class.get(parent[1])
            if path is None:
                return None
        return out


def _member(chain, pattern):
    """(match, path, line number) of the first class in the chain that declares it, or None."""
    for path, text in chain:
        found = re.search(pattern, text, re.M)
        if found:
            return found, path, text.count("\n", 0, found.start()) + 1
    return None


def _block(text, start):
    """The text from `start` to the end of the member that begins there."""
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
            # a method's closing brace; a collection's brace inside an expression is followed by ")"
            if depth == 0 and c == "}" and text[i + 1:i + 2] not in (")", ";"):
                return text[start:i + 1]
        elif c == ";" and depth == 0:
            return text[start:i + 1]
    return text[start:]


def _args(text, start):
    """The top-level arguments of the call whose "(" is at `start`."""
    depth, out, last = 0, [], start + 1
    for i in range(start, len(text)):
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return [a.strip() for a in [*out, text[last:i]]]
        elif c == "," and depth == 1:
            out.append(text[last:i])
            last = i + 1
    return []


def _constants(chain):
    out = {}
    for _, text in reversed(chain):
        for name, value in re.findall(r"\bconst \w+ (\w+) = ([^;]+);", text):
            out[name] = value.strip()
    return out


def read_vars(chain):
    """({name: (value or None when unreadable, file, line)}, why the whole list is unreadable or None)."""
    found = _member(chain, r"override IEnumerable<DynamicVar> CanonicalVars\b")
    if not found:
        return {}, None
    match, path, line = found
    body = _block(dict(chain)[path], match.start())
    if not re.match(r"[^\n]*=>", body):
        return {}, "CanonicalVars is built by code"
    const, out, calculated = _constants(chain), {}, []
    calls = list(re.finditer(r"\bnew (\w*Var)(?:<(\w+)>)?\(", body))
    declared = re.search(r"new DynamicVar\[(\d+)\]", body)
    if not calls or declared and int(declared[1]) != len(calls):
        return {}, "CanonicalVars holds an entry that is not a plain `new ...Var(...)`"
    for call in calls:
        kind, power = call[1], call[2]
        args = [const.get(a, a) for a in _args(body, call.end() - 1)]
        where = (path, line + body.count("\n", 0, call.start()))
        name = args[0][1:-1] if args and re.match(r'"\w*"$', args[0]) else None
        if name is not None:
            args = args[1:]
        elif kind == "PowerVar":
            name = power
        elif kind in ("DynamicVar", "IntVar", "BoolVar", "StringVar", "CalculatedVar", "CalculatedHitCountVar"):
            return {}, f"a {kind} without a readable name"
        else:
            name = kind[:-3]
        if kind.startswith("Calculated"):
            calculated.append((name, where))
        elif kind in ("StringVar", "BoolVar", "IfUpgradedVar"):
            out[name] = (_TEXT, *where)
        else:
            number = _NUMBER.match(args[0]) if args else None
            out[name] = (float(number[1]) if number else None, *where)
    for name, where in calculated:  # outside a fight a calculated number is its base
        out[name] = (out.get("CalculationBase", (None,))[0], *where)
    return out, None


def read_upgrade(chain, base_vars):
    """(upgraded vars, cost change, keywords added, removed, why unreadable or None) from OnUpgrade."""
    def unread(why):
        return None, 0, set(), set(), why

    values = {n: v[0] for n, v in base_vars.items()}
    cost, added, removed = 0, set(), set()
    found = _member(chain, r"override void OnUpgrade\(\)")
    if found:
        match, path, _ = found
        body = _block(dict(chain)[path], match.start())
        for statement in body[body.index("{") + 1:body.rindex("}")].split(";"):
            statement = statement.strip()
            if not statement:
                continue
            var = re.fullmatch(r'base\.DynamicVars(?:\.(\w+)|\["(\w+)"\])\.UpgradeValueBy\((.+)\)', statement)
            energy = re.fullmatch(r"base\.EnergyCost\.UpgradeBy\((-?\d+)\)", statement)
            keyword = re.fullmatch(r"(Add|Remove)Keyword\(CardKeyword\.(\w+)\)", statement)
            if var:
                name = var[2] or var[1]
                if name not in values and f"{name}Power" in values:
                    name = f"{name}Power"
                # the printed upgrade is the first one, so the level is 1
                terms = [_NUMBER.match("1" if t == "base.CurrentUpgradeLevel" else t)
                         for t in (t.strip() for t in var[3].split("+"))]
                if values.get(name) is None or not all(terms):
                    return unread("OnUpgrade changes a number the patterns cannot follow")
                values[name] += sum(float(t[1]) for t in terms)
            elif energy:
                cost += int(energy[1])
            elif keyword:
                (added if keyword[1] == "Add" else removed).add(keyword[2])
            else:
                return unread("OnUpgrade holds a statement the patterns cannot read")
        for name in values:
            if name.startswith("Calculated") and "CalculationBase" in values:
                values[name] = values["CalculationBase"]
    return values, cost, added, removed, None


def _read_card(source, key):
    """Everything the source says about one card, or the reason it says nothing."""
    chain = source.chain(key)
    if not chain:
        return "the class inherits from one that is not there"
    ctor = _member(chain, r":\s*base\((-?\d+), CardType\.(\w+), CardRarity\.(\w+), TargetType\.\w+")
    if not ctor:
        return "no constructor the patterns can read"
    match, path, line = ctor
    card = {"at": (path, line), "cost": int(match[1]), "type": match[2], "rarity": match[3]}
    for field, member in (("type", r"override CardType Type\b"), ("rarity", r"override CardRarity Rarity\b")):
        if _member(chain, member):
            card[field] = None
    for field, member, default in (("max", "int MaxUpgradeLevel", 1), ("stars", "int CanonicalStarCost", -1),
                                   ("costsX", "bool HasEnergyCostX", False), ("starsX", "bool HasStarCostX", False),
                                   ("coop", "CardMultiplayerConstraint MultiplayerConstraint", "None")):
        found = _member(chain, rf"override {member}\b[ \t]*(.*)$")
        if not found:
            card[field] = default
            continue
        value = re.match(r"=>\s*(?:CardMultiplayerConstraint\.)?(true|false|-?\d+|[A-Z]\w+);", found[0][1])
        value = value and value[1]
        if value in ("true", "false"):
            value = value == "true"
        elif value and re.fullmatch(r"-?\d+", value):
            value = int(value)
        card[field] = value
    words = _member(chain, r"override IEnumerable<CardKeyword> CanonicalKeywords\b")
    card["keywords"] = set()
    if words:
        body = _block(dict(chain)[words[1]], words[0].start())
        card["keywords"] = set(re.findall(r"CardKeyword\.(\w+)", body)) if re.match(r"[^\n]*=>", body) else None
    card["vars"], card["why_vars"] = read_vars(chain)
    card["up"] = None if card["why_vars"] else read_upgrade(chain, card["vars"])
    return card


def _read_item(source, key, rarity_type):
    chain = source.chain(key)
    if not chain:
        return "the class inherits from one that is not there"
    found = _member(chain, rf"override {rarity_type} Rarity\b\s*=>\s*{rarity_type}\.(\w+);")
    item = {"rarity": found[0][1] if found else None, "at": found[1:] if found else None, "chain": chain}
    item["vars"], item["why_vars"] = read_vars(chain)
    return item


class Game:
    def __init__(self, pck):
        self.core = pck / "src" / "Core"
        self.cards = Source(self.core, "Cards", "CardModel", "CARD")
        self.relics = Source(self.core, "Relics", "RelicModel", "RELIC")
        self.potions = Source(self.core, "Potions", "PotionModel", "POTION")
        self.read = {}
        self.text = {}
        for kind, name in (("RELIC", "relics"), ("POTION", "potions")):
            path = pck / "localization" / "eng" / f"{name}.json"
            if path.is_file():
                self.text[kind] = json.loads(path.read_text(encoding="utf-8-sig"))

    def wording(self, key):
        kind, entry = key.split(".", 1)
        return self.text.get(kind, {}).get(f"{entry}.description")

    def get(self, key):
        if key not in self.read:
            kind = key.split(".")[0]
            source = {"CARD": self.cards, "RELIC": self.relics, "POTION": self.potions}[kind]
            if key not in source.files:
                self.read[key] = "no class of that name in the source"
            elif kind == "CARD":
                self.read[key] = _read_card(source, key)
            else:
                self.read[key] = _read_item(source, key, f"{kind.title()}Rarity")
        return self.read[key]


# -- the comparison --------------------------------------------------------------

class Tally:
    def __init__(self):
        self.n, self.bad, self.why = 0, [], {}

    def check(self, where, published, expected, at=None):
        self.n += 1
        if published != expected:
            trace = f" [{at[0].parent.name}/{at[0].name}:{at[1]}]" if at else ""
            self.bad.append((where + trace, published, expected))

    def skip(self, reason, item):
        self.why.setdefault(reason, []).append(item)

    def unjudged(self):
        return [f"{reason}: {len(items)} ({', '.join(sorted(set(items))[:3])})"
                for reason, items in sorted(self.why.items())]


def _numbers(published):
    return {k: float(v) if isinstance(v, (int, float)) else v for k, v in (published or {}).items()}


def _vars(tally, where, key, published, expected, declared, at):
    """One side (base or upgraded) of a card's, relic's or potion's numbers."""
    for name in sorted(set(published) | set(expected)):
        if expected.get(name) == _TEXT:
            continue
        if name in expected and expected[name] is None:
            tally.skip("a number that is not a literal in the source", f"{key}.{name}")
        else:
            tally.check(f"{where}.{name}", published.get(name), expected.get(name),
                        declared[name][1:] if name in declared else at)


def _card(tally, where, key, card, pub):
    """pub: the published card, in the names of card_data.json."""
    at, coop = card["at"], card["coop"]
    fixed_cost = card["costsX"] is False  # an X card shows X, so the number stored for its cost is never shown
    for field, published, expected in (
            *([("energy", pub.get("energy"), card["cost"])] if fixed_cost else []), ("type", pub.get("type"), card["type"]),
            ("rarity", pub.get("rarity"), card["rarity"]), ("costsX", bool(pub.get("costsX")), card["costsX"]),
            ("stars", pub.get("stars", -1), card["stars"]), ("starsX", bool(pub.get("starsX")), card["starsX"]),
            ("maxUpgradeLevel", pub.get("maxUpgradeLevel"), card["max"]),
            ("multiplayerOnly", bool(pub.get("multiplayerOnly")),
             None if coop is None else coop == "MultiplayerOnly")):
        if expected is None:
            tally.skip(f"{field} is worked out by code", key)
        else:
            tally.check(f"{where}.{field}", published, expected, at)
    words = card["keywords"]
    if words is None:
        tally.skip("keywords are worked out by code", key)
    else:
        tally.check(f"{where}.keywords", sorted(pub.get("keywords") or []), sorted(words), at)
    if card["why_vars"]:
        tally.skip(card["why_vars"], key)
        return
    base = {n: v[0] for n, v in card["vars"].items()}
    _vars(tally, f"{where}.vars", key, _numbers(pub.get("vars")), base, card["vars"], at)
    if not card["max"]:
        return
    values, cost, added, removed, why = card["up"]
    if why:
        tally.skip(why, key)
        return
    upgraded = pub["varsUpgraded"] if pub.get("varsUpgraded") is not None else pub.get("vars")
    _vars(tally, f"{where}.varsUpgraded", key, _numbers(upgraded), values, card["vars"], at)
    if fixed_cost:
        now = pub.get("energyUpgraded")
        tally.check(f"{where}.energyUpgraded", pub.get("energy") if now is None else now,
                    max(card["cost"] + cost, 0) if cost else card["cost"], at)
    if words is not None:
        now = pub.get("keywordsUpgraded")
        tally.check(f"{where}.keywordsUpgraded", sorted((pub.get("keywords") if now is None else now) or []),
                    sorted((words | added) - removed), at)


def _item(tally, where, key, item, rarity, values, wording):
    """A relic's or potion's rarity and numbers. wording: the game's own English description."""
    if item["rarity"] is None:
        tally.skip("rarity is worked out by code", key)
    else:
        tally.check(f"{where}.rarity", rarity, item["rarity"], item["at"])
    if item["why_vars"]:
        tally.skip(item["why_vars"], key)
        return
    values = _numbers(values)
    printed = {n: values.pop(n) for n in list(values) if _DERIVED.match(n)}
    for glyph in ("EnergyGlyph", "StarGlyph"):  # which icon the text draws, not a number it shows
        values.pop(glyph, None)
    expected = {n: v[0] for n, v in item["vars"].items()}
    _vars(tally, f"{where}.vars", key, values, expected, item["vars"], item["at"])
    # A printed copy carries no name: it is one of the declared numbers or one the wording spells out.
    known = {v for v in expected.values() if isinstance(v, float)}
    for name, text in sorted(printed.items()):
        number = _NUMBER.match(str(text).rstrip("%"))
        value = float(number[1]) if number else str(text)
        if number and value in known:
            tally.check(f"{where}.vars.{name}", value, value)
        elif wording is None:
            tally.skip("a printed value with no wording in the source to hold it", f"{key}.{name}")
        else:
            spelled = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", wording)}
            found = value in spelled if number else value in wording
            if not found and None in expected.values():
                tally.skip("a printed number that may be one the source works out", f"{key}.{name}")
                continue
            tally.check(f"{where}.vars.{name}", value, value if found else sorted(known | spelled), item["at"])


def _data_set(tally, game, label, files):
    """files: {file name: parsed JSON} of one set of data."""
    def each(name, rows):
        for key, row in rows:
            item = game.get(key)
            if isinstance(item, str):
                tally.skip(item, key)
            else:
                yield f"{label}{name} {key}", key, item, row

    for where, key, card, row in each("card_data.json", files.get("card_data.json", {}).items()):
        _card(tally, where, key, card, row)
    for name in ("relic_data.json", "potion_data.json"):
        for where, key, item, row in each(name, files.get(name, {}).items()):
            _item(tally, where, key, item, row.get("rarity"), row.get("vars"), game.wording(key))
    both = files.get("card_game_data.json", {})
    rows = ((f"CARD.{r['Entry']}", r) for r in both.get("Cards", ()))
    for where, key, card, row in each("card_game_data.json", rows):
        upgradable = bool(row.get("MaxUpgradeLevel"))  # an unupgradable card holds placeholders
        _card(tally, where, key, card, {
            "energy": row.get("Cost"), "type": row.get("Type"), "rarity": row.get("Rarity"),
            "costsX": row.get("CostsX"), "stars": row.get("Stars"), "starsX": row.get("StarsX"),
            "maxUpgradeLevel": row.get("MaxUpgradeLevel"),
            "multiplayerOnly": row.get("MultiplayerConstraint") == "MultiplayerOnly",
            "keywords": row.get("Keywords"), "vars": row.get("Vars"),
            "energyUpgraded": row.get("EnergyUpgraded") if upgradable else None,
            "varsUpgraded": row.get("VarsUpgraded"), "keywordsUpgraded": row.get("KeywordsUpgraded")})
    for group, prefix in (("Relics", "RELIC"), ("Potions", "POTION")):
        rows = ((f"{prefix}.{r['Entry']}", r) for r in both.get(group, ()))
        for where, key, item, row in each("card_game_data.json", rows):
            _item(tally, where, key, item, row.get("Rarity"), row.get("Vars"), game.wording(key))


# -- the shop's price rules ------------------------------------------------------

def _line(text, pos):
    return text.count("\n", 0, pos) + 1


def _optional(path):
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def _shop_rules(tally, game, prices):
    path = game.core / "Entities" / "Merchant" / "MerchantCardEntry.cs"
    text = _optional(path)
    body = re.search(r"int GetCost\(CardModel card\).*?card\.Rarity switch\s*\{(.*?)\};", text, re.S)
    colorless = re.search(r"Pool is ColorlessCardPool\)\s*\{[^}]*?\*\s*(\d+(?:\.\d+)?)f", text)
    if not body or not colorless:
        tally.skip("the card price rule cannot be read", "shop_prices.json")
    else:
        at = (path, _line(text, body.start(1)))
        by = {r: int(v) for r, v in re.findall(r"CardRarity\.(\w+) => (\d+)", body[1])}
        other = re.search(r"_ => (\d+)", body[1])
        tally.check("shop_prices.json base", prices.get("base"), by, at)
        tally.check("shop_prices.json default", prices.get("default"), other and int(other[1]), at)
        tally.check("shop_prices.json colorlessMultiplier", prices.get("colorlessMultiplier"),
                    float(colorless[1]), (path, _line(text, colorless.start())))
    published = prices.get("discountRelics") or {}
    discounts, unread = {}, set()
    for key, file in game.relics.files.items():
        text = game.relics.read(file)
        rule = re.search(r"override decimal ModifyMerchantPrice\b", text)
        if not rule:
            continue
        formula = re.search(r'return originalPrice \* \((1m - )?base\.DynamicVars\["(\w+)"\]\.BaseValue / 100m\);',
                            _block(text, rule.start()))
        value = formula and read_vars([(file, text)])[0].get(formula[2], (None,))[0]
        if value is None:
            tally.skip("a shop discount the patterns cannot read", key)
            unread.add(key)
        else:  # "price * (1 - v%)" takes v off; "price * v%" takes the rest off
            discounts[key] = value if formula[1] else 100 - value
    for key in sorted((set(published) | set(discounts)) - unread):
        file = game.relics.files.get(key)
        tally.check(f"shop_prices.json discountRelics.{key}", published.get(key), discounts.get(key),
                    (file, 1) if file else None)


def _relic_prices(tally, game, table):
    path = game.core / "Models" / "RelicModel.cs"
    text = _optional(path)
    body = re.search(r"virtual int MerchantCost => Rarity switch\s*\{(.*?)\};", text, re.S)
    if not body:
        tally.skip("the relic price rule cannot be read", "relic_prices.json")
        return
    at = (path, _line(text, body.start()))
    by = {r: int(v) for r, v in re.findall(r"RelicRarity\.(\w+) => (\d+)", body[1])}
    published = table.get("prices") or {}
    expected, unread = {}, set()
    for key in game.relics.files:
        item = game.get(key)
        readable = not isinstance(item, str)
        own = readable and _member(item["chain"], r"override int MerchantCost\b\s*=>\s*(\d+);")
        if own:
            expected[key] = (int(own[0][1]), own[1:])
        elif not readable or item["rarity"] not in by or _member(item["chain"], r"override int MerchantCost\b"):
            tally.skip("a relic whose price the patterns cannot read", key)
            unread.add(key)
        elif by[item["rarity"]] < _NOT_SOLD and item["rarity"] != "None":
            expected[key] = (by[item["rarity"]], at)
    for key in sorted((set(published) | set(expected)) - unread):
        value, place = expected.get(key, (None, at))
        tally.check(f"relic_prices.json prices.{key}", published.get(key), value, place)
    for name in ("surcharge", "rarityBefore"):
        if table.get(name):
            tally.skip("a price rule of an older build, which the source no longer holds", f"relic_prices.json {name}")


# -- the debuff list -------------------------------------------------------------

def _power_type(classes, name):
    """"Debuff", "Buff" or "None" as a power class types itself, or None when it cannot be read."""
    chain = []
    while name in classes:
        chain.append((None, classes[name]))
        parent = re.search(r"\bclass \w+ : (\w+)", classes[name])
        name = parent and parent[1]
    found = _member(chain, r"override PowerType Type\b")
    if not found:
        return None
    match, _, _ = found
    body = _block(match.string, match.start())
    literal = re.match(r"[^\n]*=>\s*PowerType\.(\w+);", body)
    if literal:
        return literal[1]
    # A temporary power is a debuff when it applies its amount as a loss.
    if re.search(r"if \(!IsPositive\)\s*\{\s*return PowerType\.Debuff;\s*\}\s*return PowerType\.Buff;", body):
        positive = _member(chain, r"bool IsPositive => (true|false);")
        return positive and {"true": "Buff", "false": "Debuff"}[positive[0][1]]
    return None


# Temporary Strength or Focus loss powers the Lambda's list leaves out. Each applies the loss itself, which
# the Lambda counts through its Strength and Focus rule.
UNLISTED_DEBUFFS = frozenset(f"measured.py debuffs.POWER.{name}_POWER" for name in (
    "CRUSH_UNDER", "DARK_SHACKLES", "DYING_STAR", "ENFEEBLING_TOUCH", "HYPERBEAM_FOCUS_DOWN", "MANGLE",
    "MONARCHS_GAZE_STRENGTH_DOWN", "PIERCING_WAIL", "SHACKLING_POTION"))


def _unlisted(run, field, published, expected):
    return field in UNLISTED_DEBUFFS and published is False and expected is True


def _debuffs(tally, game, measured):
    """The debuffs the Lambda counts against the power classes the source types as Debuff."""
    classes = {p.stem: p.read_text(encoding="utf-8-sig") for p in (game.core / "Models" / "Powers").glob("*.cs")}
    block = re.search(r'^_DEBUFFS = frozenset\(.*?"""(.*?)"""', _optional(measured), re.M | re.S)
    if not classes or not block:
        tally.skip("the debuff list or the power classes cannot be read", "measured.py")
        return
    listed = {f"{n}_POWER" for n in block[1].split()}
    typed, unread = set(), set()
    for name, text in classes.items():
        if re.search(r"\babstract class\b", text):
            continue
        kind = _power_type(classes, name)
        if kind is None:
            tally.skip("a power whose type the patterns cannot read", name)
            unread.add(slug(name))
        elif kind == "Debuff":
            typed.add(slug(name))
    for name in sorted((listed | typed) - unread):
        tally.check(f"measured.py debuffs.POWER.{name}", name in listed, name in typed)


# -- the rule ---------------------------------------------------------------------

DATA_FILES = ("card_data.json", "relic_data.json", "potion_data.json", "card_game_data.json")
_CATALOG = (("cardData", "card_data.json"), ("relicData", "relic_data.json"), ("potionData", "potion_data.json"))


def _load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _version_key(path):
    return tuple(int(n) for n in re.findall(r"\d+", path.stem))


def _data_sets():
    """[(label, game version, loader of {file name: parsed JSON})]: the top-level files and the newest build."""
    sets = []
    provenance = ROOT / "data_provenance.json"
    if provenance.is_file():
        sets.append(("", _load(provenance).get("gameVersion"),
                     lambda: {n: _load(ROOT / n) for n in DATA_FILES if (ROOT / n).is_file()}))
    snapshots = sorted((ROOT / "game_builds").glob("v*.json"), key=_version_key)
    if snapshots:
        newest = snapshots[-1]

        def load():
            snap = _load(newest)
            text = (snap.get("toplevel") or {}).get("text") or {}
            files = {n: json.loads(text[n]) for n in DATA_FILES if n in text}
            catalog = snap.get("catalog") or {}
            files.update({name: catalog[key] for key, name in _CATALOG if key in catalog})  # what the site draws
            return files
        sets.append((f"game_builds/{newest.name} ", newest.stem, load))
    return sets


def snapshot_hash(path):
    """A hash of what a snapshot says, whatever its line endings or layout."""
    return hashlib.sha256(json.dumps(_load(path), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _snapshots(tally):
    """Every game_builds snapshot against its verified hash, and every recorded snapshot is still there. The one
    the game source is compared with counts too: the source covers only some of what a snapshot holds."""
    record = ROOT / VERIFIED
    verified = _load(record) if record.is_file() else {}
    for path in sorted((ROOT / "game_builds").glob("v*.json"), key=_version_key):
        now, then = snapshot_hash(path), verified.get(path.stem)
        tally.check(f"game_builds/{path.name} is not the snapshot last verified (if the change is right, check its "
                    f"values, then run: python tools/record_game_builds.py {path.stem})",
                    now[:12], then[:12] if then else "a verified hash, none is recorded")
    for version in sorted(verified):
        there = (ROOT / "game_builds" / f"{version}.json").is_file()
        tally.check(f"game_builds/{version}.json is recorded as verified", "there" if there else "missing", "there")


def game_values(data, partials):
    """The snapshot hashes, then the values against the game source. A changed snapshot fails even where the
    source cannot be read."""
    tally = Tally()
    result = _against_source(tally)
    _snapshots(tally)
    if isinstance(result, Skipped) and not tally.bad:
        return result
    return tally.n, tally.bad, tally.unjudged()


def _against_source(tally):
    """The source's game version, or why the values could not be compared with it."""
    pck = Path(SOURCE) if SOURCE else find_pck_root()
    if not (pck / "src" / "Core" / "Models" / "Cards").is_dir():
        return Skipped("the decompiled game source folder is not on this machine")
    version = source_version(pck, ROOT)
    if not version:
        return Skipped("nothing says which game version the source was decompiled from")
    sets = _data_sets()
    if not any(held == version for _, held, _ in sets):
        held = ", ".join(sorted({str(s[1]) for s in sets})) or "of no known version"
        return Skipped(f"the source is {version} and the data is {held}")
    game = Game(pck)
    for label, held, load in sets:
        if held == version:
            _data_set(tally, game, label, load())
        else:
            tally.skip(f"made from {held}, while the source is {version}", label.strip() or "the top-level data files")
    for name, rules in (("shop_prices.json", _shop_rules), ("relic_prices.json", _relic_prices)):
        if (ROOT / name).is_file():
            rules(tally, game, _load(ROOT / name))
        else:
            tally.skip("the price file is not there", name)
    return version


def debuff_list(data, partials):
    pck = Path(SOURCE) if SOURCE else find_pck_root()
    if not (pck / "src" / "Core" / "Models" / "Powers").is_dir():
        return Skipped("the decompiled game source folder is not on this machine")
    tally = Tally()
    _debuffs(tally, Game(pck), ROOT / "infra" / "lambda" / "ingest" / "measured.py")
    return tally.n, tally.bad, tally.unjudged()


_NEEDS = (*DATA_FILES, "shop_prices.json", "relic_prices.json", "data_provenance.json", "game_builds/*.json",
          # the tools that make those files, and what they import
          "tools/*.py", "tools/number_checks/*.py", "tools/power_curve/*.py",
          "infra/lambda/ingest/*.py", "run.py",
          "build_site.py", "relic_rolls.py", VERIFIED, "shop_prices_seed.py", "shop_balance.py")

RULES = [Rule(
    "game_values", "card, relic and potion hovers", "the decompiled game source", finish=game_values,
    needs=_NEEDS,
    least=17000),
    Rule("debuff_list", "measured[].debuffsBySlot (the powers counted)", "the decompiled game source's power types",
         finish=debuff_list, least=50,
         needs=_NEEDS,
         exceptions=(("a temporary Strength or Focus loss power is left out on purpose: every use also logs the "
                      "loss itself, which is counted, so listing it would count it twice", _unlisted),))]
