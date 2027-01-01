"""Check that the published numbers match what the game's run file, or the mod's event log, says.

    python tools/check_published.py --data DIR [--out FILE] [--rule NAME] [--since YYYY-MM-DD]
    python tools/check_published.py --diff OLD NEW [--out FILE]

DIR is read only and holds raw/<account>/*.gz (uploaded run files, one JSON per line),
ids/<account>.json.gz ({"slug": ...}) and users/ (the published month files and _stats.json.gz).
The answer_key rule also compares the published folder with tools/answer_key.json.
The account folder names are private: nothing here prints them or writes them to the output.

Each rule below works a figure out from the source on its own and compares it with the published
one. No page or ingest code is imported (no run.py, handler.py, records.py): a shared definition
would agree with itself. A failure with no written exception or known mistake makes the exit code 1; there is no
percentage threshold. So does a rule that was run and checked nothing.

A run missing from the page is excused only when no uploaded copy of it could be published: each
copy is judged alone (under 3 floors, no integer ascension, or content the site holds a run for).
Where one run was uploaded more than once, the copy compared is the last publishable one in upload
order (files by name, which starts with the upload time, then line order), since a later upload
replaces an earlier parse; a held or refused copy replaces nothing, and neither does an older snapshot
(a copy that stops short of the floors an earlier one holds). The log compared is the one
the site keeps: of the publishable copies' logs the one with the most events, the later on a tie.

copies_kept says a poorer copy removed nothing: where a run's uploaded copies played the same floors the same
way as the published one (not a shorter copy sent after it, nor an equally long one with another win or
abandoned result), the page holds log figures (measured, records, logCut or logUnsettled) when such a copy's log has a
finished fight, help when one lists a suggestion and maps when one lists a map.

A turn is the seat's own turn number (erese, turn0, extra and playerTurn in the log), so extra turns
and a party whose seats differ are told apart. Energy in a turn is what it opened with (turn0) plus
what was gained before the turn ended. energy_balance checks, for every seat, that the opening, the
gains and the payments leave the level the log shows (in co-op the seats' levels also add up to the
total at the turn's end). The losses the log does not write are named: Void drawn, the Bread relic on
turn 1, Amnesia, a co-op death and a play with no payment event. Any other gap fails, naming the run,
fight, turn and gap. A sign that a turn was taken back with an undo mod is a turn number going down,
an HP take-back, or (only in a run that shows one of those) energy rising with nothing
logged. A co-op log with no seat numbers is reported as "no seats" and neither passes nor fails.

Such a turn is not counted here. The site publishes the final version of a solo fight with an undone
turn, which this check does not rebuild. A solo fight shows a sign of an undo when the log itself does:
an HP take-back, a turn number going down, the energy level rising with nothing logged, or a card leaving
a pile it was not put in. Only the log decides this: a published figure that differs from the log never
moves its fight to the weaker rule. A fight with no sign is compared exactly; one with a sign is judged on
facts that hold for any correct final version:
- the fight row's turns equal the run file's turns_taken (checked on every solo fight row);
- energy closes: gained less spent equals the energy left at the end of each final turn, summed, where
  a turn's end is the last player side1 of its number (the level before fight1 for a turn with none).
  Energy lost with nothing logged (Void, a level drop) may account for exactly its own amount, and
  each fight where it does is listed;
- gained, spent and cards played are no larger than the raw log holds;
- in a run with such a fight, a turn record is no larger than the raw log holds for its turn and no
  smaller than the best turn of the fights with no sign;
- in such a run, blockTotal is exact for the fights with no sign. For each final turn of a fight with
  one, the game's snapshot at the turn's end bounds the block gained: at least the player's block less
  what was carried into the turn (the turn's opening snapshot less the block logged since the clear), at
  most that block plus the block hits took during the turn (and never more than the log holds for the
  turn's number). Unproven, so anything from nothing to all the log holds passes: a turn with no
  snapshot at its end (the one a fight ends in, or a log without snapshots), and block gained after the
  turn's end snapshot. Turn numbers past the fight's last were taken back and count nothing.
A figure or record left out of such a fight or run is listed each time, neither passed nor failed.
A record published in such a run must also reach the highest as-logged value of every fight whose measured row
leaves `gained` out: the site cannot say what stood there, so it may publish no record that fight could beat.

shop_bought: in a solo run, a potion or relic published as bought at a shop is one the run file lists in
bought_potions or bought_relics. Multiplayer saves can lack those lists after purchases, so there the visits the
mod's shop log covers are judged against the log's purchases, and any other visit only for a list the node has.

shop_potions: the potions published at a shop floor as bought, rewarded or untold are together exactly those the
run file's node picked up there, multiplayer included.

shop_for_sale: in a solo run, what is published as for sale at a shop is what was left on its shelf. A potion
Cauldron offered and the player declined is not. Where the counts do not add up it is listed as unproved.

card_source says where a card row came from: its type is "shop" exactly when the raw run file's node on that
floor is a shop room, and "reward" (a reward screen's pick inside a shop) appears only there. Every
cardsOffered row is judged, void ones too; Blitz runs are left out, as in the other card rules.

site_totals recounts the pick tables of users/_stats.json.gz and, per act, of users/_stats_acts.json.gz. Of
each entry's slots, shopOffers counts the shop rows (type "shop", not "reward", not granted, not void) and
shopSkipWins those not picked in a won run. An offer belongs to the act of its floor in the published
timeline, a boss reward to the next act, one past the last act to none. "cardsSince" counts the runs whose
build is at or after the card's last change in card_versions.json and has game data (a snapshot in
game_builds, an approved mapping to one, or a build older than the first). A new build's snapshot is here
before the site deploys it, so when the cardsSince figures differ only by every run of the newest snapshot
build, that is listed once as not judged, while the first published run of that build started under
NEW_BUILD_DAYS before the newest published run. A file without its givenVersion, sinceVersion or actPickVersion has
the figures that version vouches for listed as not judged. A folder with no per-act file, or a file without
its shopVersion, fails.

floor_cards holds the data behind the run page's floor box: the cards published as joining the deck on a
floor are the ones the run file lists there as gained or as a transform's result (floor 1 may also hold the
starting deck). The known differences are written exceptions.

shop_log reads the mod's shop log apart from shop_balance.py: each logged opening price of a visit the run file
bears out must equal the replayed one, and the published shop rows and "shopLog" counts must be the log's.

shop_afford judges every unbought shelf row, card or relic, against the whole visit's gold: "skipped" and
void "gold" must hold in every order of purchases, gains and losses that balances. A verdict it cannot prove
fails with why; only void "price_unknown", which claims nothing, is counted and passed over. card_verdict and
shop_verdict accept a "price_unknown" where they would demand a verdict only when the same judgment can prove
neither "skipped" nor void "gold" for that item.

The relic rules (relics_obtained, relics_afford, relics_vote) judge only profiles whose summary
(users/<slug>.json.gz) says parser 34 or later: an older record has no "void" rows, so it is "not
judged", never passed.

The shop card rules (card_replay, card_rows, card_verdict, card_table) work out card prices, slots, the split
of a visit into shelf, purchases, reward screens and free copies, and the gold, from the raw run record alone;
only the stream, its eras and the relic helpers come from shop_prices_seed.py. card_rows and card_verdict
judge only profiles parsed by 35 or later. card_replay is raw only and judged per build (fits of at least
98% once there are 50 samples): the shelf fits the slot pattern, the gold paid fits (all card-only visits,
and single buys that can sit in one slot only), and no bought card cost more than the gold there. Dolly's
copy is the gained card with the lowest floor_added_to_deck. Where that names no one card and the copy
cannot be told apart otherwise, only what every reading holds is surely bought and the shelf rows are void
"price_unknown"; a visit left ambiguous by Bing Bong bought in it is listed as not judged. card_table compares card_shop.json, when there is one,
with the card facts used here.

Known gaps:
- Card rules: between the lowest and highest price a card can be asked at, "skipped", void "gold" and void
  "price_unknown" cannot be disproven. A Courier card that may be a restock is judged only when every price
  it could have, sale or not, is on one side of the gold. A card of another mod that the game data does not
  list makes its visit unfit, so every row after its last reward pick is void "price_unknown".
- The HP take-back is read with derive_telemetry's fight_hp, which the site uses too.
- Logs from before gained energy was recorded have no energy ledger.
- Block given between two fights counts in the next fight's first turn by the same rule here as on the site, so
  a mistake in that rule is invisible here.
- In a fight with a sign of an undo the figures are only bounded: a wrong final version that still
  closes its energy passes, and listPrice and draw are not judged.
- The rules here judge blockTotal only in solo runs with an undone turn (log_records in number_checks compares
  it too), and a turn record there only by its bounds.
- An undone turn with no sign here fails the exact comparison of its gained energy if the site rewrote it.
- A card out of place is followed by card instance alone, so a log whose pile events carry none shows none.
- An energy gain that was itself undone looks like a level drop, so it widens what the closing allows.
- energy_gained pairs a fight row with the log by encounter; where the run file and the log disagree
  on how often an encounter was fought, any of the log's fights with it may match.

- Relic rules: whether a row is "granted" is judged only in shops and multiplayer chests. A choice
  invented or lost at an elite, solo chest, event, Ancient or the Fake Merchant passes them, and so
  do the skipped and void rows there.
- A shop's shelf is not in the run file beyond relic_choices: it is all that is compared. Between the lowest and
  highest price a relic can be asked at, "skipped", void "gold" and void "price_unknown" cannot be disproven,
  unless the visit proves no verdict at all (_unproven) or the relic is another mod's with no price.
- shop_replay measures the price replay (shop_prices_seed.py, whose generators and formula it shares) against
  the raw runs, per build. shop_verdict compares published rows with it only where the price is one number and
  the gold is certain.
- Restarted and replayed fights are removed from a log by number_checks/log_filter.py, written apart
  from the site's filter. fight_hp's reading of losses and undone turns is still shared with the site.
- A copy the site refuses for unsafe text is recognised only in the seed and in the props of the
  uploader's final deck. Refused for any other parsed value, its run is reported as missing.
- site_totals compares only the card and relic picks among the picks (each slot, the per-act and since-last-change
  tallies included). Events and the player list, and the same tallies again, are compared by rules in
  tools/number_checks/, whose registry.json lists what is not. Acts and shop rows are read from the published
  run, so a wrong act or type there passes here (card_source judges the type of cardsOffered rows only).
- A figure the check reads wrong in the same way the site does is not caught.

--diff compares two published folders (each a users/ folder or a folder holding one) and lists
every changed value as run, field, old, new. Exit 1 when anything changed.
"""
import _thread
import argparse
import contextlib
import datetime
import functools
import gzip
import itertools
import json
import math
import operator
import os
import pickle
import re
import struct
import subprocess
import sys
import threading
import time
import traceback
import zlib
from collections import Counter, defaultdict
from bisect import bisect_left, bisect_right
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "tools" / "power_curve"), str(ROOT)]
from cpu_affinity import avoid_cpu0  # noqa: E402
import shop_prices_seed  # noqa: E402
import fast_json  # noqa: E402
import fight_hp  # noqa: E402
from game_builds import build_key  # noqa: E402
from game_data_resolver import Resolver  # noqa: E402
import relic_rolls  # noqa: E402  (only for the reasons of dropped chests)
import relic_rolls_replay  # noqa: E402
from number_checks import balances  # noqa: E402
from number_checks import mod_log  # noqa: E402
from number_checks.log_filter import kept_events, unreliable  # noqa: E402
from number_checks import run_file as number_run_file  # noqa: E402
from number_checks.base import COMPARED, NotJudged, Player, Rule, Skipped, differs  # noqa: E402
from number_checks.registry import (HASHES, all_rules, run_within, select_changed,  # noqa: E402
                                     with_relied)
import worktree_setup  # noqa: E402

MONTHS = "????-??.json.gz"
KEY = ROOT / "tools" / "answer_key.json"  # runs of one public profile, read by hand from their run files
ASSISTED_MODS = {"spireadvisor", "speedx"}  # auto-play mods: left out of every site-wide figure
UNCOUNTED_MODES = ("daily", "blitz", "custom")  # site totals count these in allRuns only
# Relics and events whose own screen offers cards (game source: Models/Relics/LeadPaperweight.cs,
# HeftyTablet.cs, MassiveScroll.cs; Models/Events/RoomFullOfCheese.cs, BrainLeech.cs).
CARD_VOID_PARSER = 35  # the first parser that writes "void" and "reward" card rows as the card rules read them
SHOP_BOUGHT_PARSER = 39  # the first parser that reads a potion or relic given at a shop as given
CARD_SHOP = ROOT / "card_shop.json"  # what the site prices cards from; only card_table reads it
# Shop card list prices (game source: Entities/Merchant/MerchantCardEntry.cs, Factories/CardFactory.cs); a
# colourless card costs 1.15 of it. The shop rolls 0.95 to 1.05 of the list price.
CARD_BASES = {"Common": 50, "Uncommon": 75, "Rare": 150}
COLOURLESS = 1.15
CARD_TYPES = ("Attack", "Skill", "Power")
# Older facts shop_prices.json "earlier" does not hold, shown by the gold players paid, the slot a card sat in
# and the v0.113.0 game data: {card: (version it changed in, value before it)}.
OLDER_RARITY = {"CARD.ARCHERY": ((0, 114, 0), "Uncommon"), "CARD.HEAVY_SHOT": ((0, 114, 0), "Common"),
                "CARD.QUIVER": ((0, 114, 0), "Rare")}
OLDER_TYPE = {"CARD.BEGONE": ((0, 100, 0), "Attack"), "CARD.DRUM_OF_BATTLE": ((0, 104, 0), "Power"),
              "CARD.OUTBREAK": ((0, 110, 0), "Power"), "CARD.FEAR": ((0, 115, 0), "Attack"),
              "CARD.STEADY_CADENCE": ((0, 115, 0), "Attack")}
RETIRED_CARDS = {"CARD.FOLLOW_THROUGH": ("Common", "Attack"), "CARD.GRAPPLE": ("Uncommon", "Attack"),
                 "CARD.PREPARE": ("Common", "Skill"), "CARD.SCARE": ("Uncommon", "Skill")}
# A shop's card slots: two attacks, two skills, a power, an uncommon colourless and a rare colourless one.
TYPE_SLOTS = {"Attack": (0, 1), "Skill": (2, 3), "Power": (4,)}
COLOURLESS_SLOTS = {"Uncommon": (5,), "Rare": (6,)}
CARD_SLOTS = 7
PRICE_DRAWS = (17, 21, 25, 29, 33, 36, 39)  # positions of the slot prices from v0.113.0
CARD_REPLAY = "card replay"  # key of the card replay's counts: (CARD_REPLAY, build, what, matched)
CARD_SLOT = "card slot"  # key of the single buys by slot: (CARD_SLOT, slot, matched)
CARD_REPLAY_KINDS = (("fit", "shelf fits the slots"), ("paid", "gold paid for cards"),
                     ("single", "single buys with one slot"), ("within", "bought cards within the gold"))
# 50 samples, so that one odd save cannot put a build under 98%
CARD_REPLAY_SHARE, CARD_REPLAY_SAMPLES = 0.98, 50
CARD_VERDICT = "card verdict"  # key of the counts of card rows left unpicked
# Written exception: a card left on a shelf whose possible prices straddle the gold held (or whose gold is
# unknown) is "unsure". The run file records no price for a card nobody bought, so whether it could be
# afforded is the site's replayed price alone: those rows are never counted as passed. 4,912 of 296,822
# (1.65%) on 2026-12-29. New uploads keep about that share; above the ceiling the full check fails.
CARD_UNSURE_MOST = 0.0175
CARD_UNSURE_FROM = 10_000  # rows: a smaller set swings too much to judge
AFFORD = "shop afford"  # key of the counts of rule_shop_afford: (AFFORD, result)
CARD_UNKNOWN = "card price unknown"  # key of the published price_unknown rows: (CARD_UNKNOWN, rarity, how)
CHOICE_RELICS = {"RELIC.LEAD_PAPERWEIGHT", "RELIC.HEFTY_TABLET", "RELIC.MASSIVE_SCROLL"}
# Each event's card screen, by the option that opens it.
CHOICE_EVENTS = {"EVENT.ROOM_FULL_OF_CHEESE": "GORGE", "EVENT.BRAIN_LEECH": "SHARE_KNOWLEDGE"}
# Game events event_catalog.json leaves out: the Ancients and the Fake Merchant.
EVENTS_OUTSIDE_CATALOG = ("EVENT.DARV", "EVENT.NEOW", "EVENT.NONUPEIPE", "EVENT.OROBAS", "EVENT.PAEL",
                          "EVENT.TANX", "EVENT.TEZCATARA", "EVENT.THE_ARCHITECT", "EVENT.VAKUU",
                          "EVENT.FAKE_MERCHANT")
NOT_CHOSEN_TYPES = ("Curse", "Status", "Quest")  # handed over, never picked from a screen
# Relics that put a fixed card in the deck as they are obtained, with no choice (game source:
# AfterObtained in Models/Relics/NeowsTorment.cs, JewelryBox.cs, Storybook.cs, SereTalon.cs,
# TanxsWhistle.cs, DowsingRod.cs, PaelsHorn.cs, DistinguishedCape.cs, LargeCapsule.cs).
HANDED_BY_RELIC = {
    "RELIC.NEOWS_TORMENT": ("CARD.NEOWS_FURY",), "RELIC.JEWELRY_BOX": ("CARD.APOTHEOSIS",),
    "RELIC.STORYBOOK": ("CARD.BRIGHTEST_FLAME",), "RELIC.SERE_TALON": ("CARD.WISH",),
    "RELIC.TANXS_WHISTLE": ("CARD.WHISTLE",), "RELIC.DOWSING_ROD": ("CARD.DOWSING",),
    "RELIC.PAELS_HORN": ("CARD.RELAX",), "RELIC.DISTINGUISHED_CAPE": ("CARD.APPARITION",),
    "RELIC.LARGE_CAPSULE": ("CARD.STRIKE_", "CARD.DEFEND_"),  # the character's basic Strike and Defend
}
# Relics that hand over cards the character's pool draws at random: (rarities, how many).
# ArcaneScroll.cs gives one Rare; ScrollBoxes.cs a bundle of three Commons and Uncommons, chosen
# against a bundle the save does not list. DustyTome.cs gives one Ancient card.
HANDED_AT_RANDOM = {"RELIC.ARCANE_SCROLL": (("Rare",), 1), "RELIC.SCROLL_BOXES": (("Common", "Uncommon"), 3),
                    "RELIC.DUSTY_TOME": (("Ancient",), 1)}
# Any text after the dot: mod content uses hyphens and other characters the game's own IDs do not.
GAME_ID = re.compile(r'"((?:CARD|RELIC|CHARACTER)\.[^"\\]+)"')
EVENT_ID = re.compile(r'"(EVENT\.[A-Z0-9_]+)"')  # as the site reads them


# The upload check refuses a run holding a string outside this (mirrors handler.SAFE_STRING_RE; a
# custom run's typed seed can have spaces), so such a run is rightly not published.
SAFE_SEED = re.compile(r"^[A-Za-z0-9_.\-]{0,80}$")
UNSAFE_SEED = "refused: seed has characters the upload check refuses"
# Some mods save free text on an enchanted card, and the upload check holds card props to the same
# rule (and ints to handler.MAX_ABS_INT).
UNSAFE_CARD = "refused: a card holds text the upload check refuses"
MAX_ABS_INT = 2 ** 53
NO_KEY_PROFILE = "answer key profile not published"
VOID_PARSER = 34  # the first parser that writes "granted" and "void" relic rows as the relic rules read them
# Shop list prices by rarity (game source: Models/RelicModel.cs MerchantCost); each was 25 more before
# v0.100.0 (patch notes). The shop rolls 0.85 to 1.15 of it (Entities/Merchant/MerchantRelicEntry.cs),
# then the discount relics apply (Models/Relics/MembershipCard.cs, TheCourier.cs).
RELIC_PRICES = {"Common": 175, "Uncommon": 225, "Rare": 275, "Shop": 200}
DISCOUNTS = {"RELIC.MEMBERSHIP_CARD": 0.5, "RELIC.THE_COURIER": 0.8}
PARASOL = "RELIC.LORDS_PARASOL"  # takes the whole shop for nothing
# The pick slots of a total: [picked rows (granted included), their wins, bought, their wins, offers,
# wins when skipped, granted, their wins].
SLOTS = ("picked", "pickedWins", "bought", "boughtWins", "offers", "skipWins", "granted", "grantedWins",
         "shopOffers", "shopSkipWins")
SLOT_BITS = 32  # a counted pick entry is its slots packed into one integer, which keeps the recount small
LAST_ACT = 3
NEW_BUILD_DAYS = 7  # a new build's cardsSince gap is excused only this long, so a broken count cannot stay green
FIGHT_ROOMS = ("monster", "elite", "boss")  # an event's fight is a room of one of these too
LACKS_FIGHT = "lacks a fight"  # key of the informational count, by mod version
REPLAY = "shop replay"  # key of the price replay's counts: (REPLAY, build, what, matched)
REPLAY_KINDS = (("paid", "gold paid for relics"), ("shelf", "shelf rarities"),
                ("within", "bought relics within the gold"))
REPLAY_SHARE, REPLAY_SAMPLES = 0.90, 20
VERDICT = "shop verdict"  # key of the counts of relics left on a shelf
LEDGER = "ledger"  # key of the informational counts of the energy ledger
FINAL = "final"  # key of the informational counts of the facts a final version must hold
SKIPPED = "skipped"  # (SKIPPED, rule, reason): what a rule could not run on
SECONDS = "seconds"  # (SECONDS, rule): time spent in the rule, over all workers
TRACEBACK = "traceback"  # (TRACEBACK, rule, frames): where a rule that could not run raised
CRASHED = "could not run"  # (CRASHED, rule, type and place): players or runs the rule raised on
UNFINISHED = "unfinished"  # (UNFINISHED, rule): the time budget ran out before the rule was done
RUN_TALLY = "run tally"  # key in check's `keep` of {ts: one run's tally}, for the scoped daily check
RELIED = "relied"  # (RELIED, rule, names): passes not judged because a rule it relies on did not pass
CHANGED_BUDGET = 120  # seconds --changed may take unless --budget says otherwise
UNLOGGED_LOSS = "energy lost with nothing logged, allowed in closing the fight"
LEFT_OUT = "figure left out of a fight with an undone turn"
NO_RECORD = "record left out of a run with an undone turn"
ROLLS_DROPPED = "relic chest dropped"  # keys of the informational counts of the logged multiplayer chests
ROLLS_REPLAY = "relic rolls replayed from the seed"
ROLLS_LOGGED = "runs with a chest log"
QUIT_BEFORE_CHEST_SAVE = "the run was quit before the game saved the chest's relics"
RECORDS = (("cards", "cardsInTurn"), ("energy", "energyInTurn"), ("block", "blockInTurn"))
# (slug, start_time) of the one run whose log has neither the payment nor the play of some cards.
UNLOGGED_CARDS = ("akura", 1797728723)
# A turn left out of the records because energy rose in it, though nothing else in its fight shows a take-back.
UNSIGNED_RISE = "energy rise, no other sign in the fight"

OWNER_PARSER = 35  # the first parser that credits damage with no dealer; CHECK_OWNER_PARSER overrides it
TIE = "two players' effects fit equally"
NO_APPLIER = "the log names no applier"
UNSEEN = "the stack changed with no logged event"
OWNER_REASONS = (TIE, NO_APPLIER, UNSEEN)  # the only reasons HP may go to nobody
OWNER = "damage owner"  # key of the HP totals
OWNER_SOURCES = ("poison", "doom", "demise", "haunt", "strangle", "judgement", "other")
POISON, DOOM, DEMISE = "POWER.POISON_POWER", "POWER.DOOM_POWER", "POWER.DEMISE_POWER"
STRANGLE, HAUNT = "POWER.STRANGLE_POWER", "POWER.HAUNT_POWER"
FALLBACK_REACH = 40  # events searched for the card of an old log, or for a loss's damageResolved

# -- Reading ------------------------------------------------------------------

def read_gz(path):
    with gzip.open(path, "rb") as f:
        return fast_json.loads(f.read())


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def ids(items, key="id"):
    return [x.get(key) for x in items or [] if isinstance(x, dict) and x.get(key)]


def version_tuple(v):
    return tuple(int(n) for n in re.findall(r"\d+", v if isinstance(v, str) else ""))


def gameplay_mod(doc):
    """Whether the run lists a mod that says it changes gameplay (only the mod's uploads list any)."""
    reported = doc.get("slay_my_stats_mod")
    mods = reported.get("mods") if isinstance(reported, dict) else None
    return isinstance(mods, list) and any(isinstance(m, dict) and m.get("affects_gameplay") is True for m in mods)


def nodes_of(doc):
    return [n for act in doc.get("map_point_history") or [] if isinstance(act, list) for n in act]


def seat_of(doc, account):
    """The uploader's index in players: exact id, then numeric (some builds store the id as a
    float), then the only seat of a solo run. None when a co-op run does not name them."""
    players = doc.get("players") or []
    for i, p in enumerate(players):
        if str(p.get("id")) == account:
            return i
    for i, p in enumerate(players):
        try:
            if float(p.get("id")) == float(account):
                return i
        except (TypeError, ValueError):
            pass
    return 0 if len(players) <= 1 else None


def facts_of(log, seat, upload, doc):
    """log_facts of one uploaded copy's log, with what the run file says about the party."""
    players = doc.get("players") or []
    bread = {i for i, p in enumerate(players) if "RELIC.BREAD" in ids(p.get("relics"))}
    return log_facts(log, seat, len(players) <= 1, flagged_fights(upload), len(players), bread)


@dataclass
class Game:
    """Game data the rules read: card types and every known content ID, over all the game-build snapshots."""
    card_types: dict
    known: frozenset
    builds: frozenset = frozenset()  # versions with a snapshot or an approved mapping to one
    card_info: dict = field(default_factory=dict)  # card: (rarity, pool)
    relic_rarity: dict = field(default_factory=dict)  # relic: rarity, from relic_data.json
    every_id: frozenset = frozenset()  # the known-ID and run-ID tables: any ID a run may name

    @classmethod
    def load(cls, root=ROOT):
        read = lambda p: json.loads(p.read_text(encoding="utf-8"))
        cards, relics = {}, {}
        snapshots = Resolver(root)
        if not snapshots.builds:
            raise SystemExit("no game-build snapshots in game_builds/: cannot tell known content from unknown")
        for build in sorted(snapshots.builds, key=build_key):  # the newest build's card type wins
            cards.update(snapshots.card_data(build))
            relics.update(snapshots.relic_data(build))
        known = set(cards) | set(relics)
        known |= {f"CHARACTER.{c['pool']}" for c in cards.values() if str(c.get("pool", "")).isupper()}
        known |= {k for k in read(root / "tools" / "retired_ids.json") if not k.startswith("_")}
        events = root / "event_catalog.json"
        if events.is_file():
            known |= set(read(events)) | set(EVENTS_OUTSIDE_CATALOG)
        builds = set(snapshots.builds)
        builds |= {b for b, target in snapshots.policy["mappings"].items() if target in snapshots.builds}
        prices = root / "relic_data.json"  # without it every shop price is "not judged", never a pass
        rarity = {k: v.get("rarity") for k, v in read(prices).items()} if prices.is_file() else {}
        every_id = frozenset()
        if Path(root) == ROOT:  # the two tables are built from this checkout only
            from number_checks import site_files  # late: the rules import this module
            listed, run_table = site_files._real_content()
            every_id = listed | run_table
        return cls({k: v.get("type") for k, v in cards.items()}, frozenset(known), frozenset(builds),
                   {k: (v.get("rarity"), v.get("pool")) for k, v in cards.items()}, rarity, every_id)

    def unknown_in(self, doc):
        """Content IDs of a run that the game data does not have."""
        found = set(GAME_ID.findall(json.dumps(doc.get("players") or [])))
        if any(k.startswith("EVENT.") for k in self.known):
            found |= set(EVENT_ID.findall(json.dumps(doc.get("map_point_history") or [])))
        if self.every_id:  # the site also holds a run for any other ID the game lacks, anywhere in it
            from number_checks import site_files
            named = set()
            site_files._named(doc, named)
            found |= named - self.every_id
        return found - self.known

    def holds(self, doc):
        """Whether the site keeps this copy off the page for content it does not know. It does not
        on a version newer than the first snapshot that has none of its own, unless the run lists
        a gameplay mod: the unknown IDs are then taken to be the new game's."""
        if not self.unknown_in(doc):
            return False
        build = doc.get("build_id")
        no_snapshot = (bool(self.builds) and bool(version_tuple(build)) and build not in self.builds
                       and version_tuple(build) >= min(map(version_tuple, self.builds)))
        return not no_snapshot or gameplay_mod(doc)


_GAME = None  # loaded once per process, and only if a rule asks for it


def use_game(game):
    global _GAME
    _GAME = game


def the_game():
    if _GAME is None:
        use_game(Game.load())
    return _GAME


_VERDICTS = None  # {id(copy): (copy, game, why_unpublishable's answer)} inside once_per_copy()


@contextlib.contextmanager
def once_per_copy():
    """Within this, why_unpublishable judges each parsed copy once: one player's job in one worker, whose
    copies are not written to once parsed. It reads the copy and the loaded game data, so the answer is kept
    for that very object and game, both held so neither id can be handed on."""
    global _VERDICTS
    before, _VERDICTS = _VERDICTS, {}
    try:
        yield
    finally:
        _VERDICTS = before


def why_unpublishable(doc):
    """Why the site would not publish this copy of a run, or None if it would."""
    if _VERDICTS is None:
        return _why_unpublishable(doc)
    hit = _VERDICTS.get(id(doc))
    if hit is None or hit[0] is not doc or hit[1] is not _GAME:
        why = _why_unpublishable(doc)
        hit = _VERDICTS[id(doc)] = (doc, _GAME, why)  # _GAME after: the first answer may load it
    return hit[2]


def _why_unpublishable(doc):
    if len(nodes_of(doc)) < 3:
        return "under 3 floors"
    if type(doc.get("ascension")) is not int:
        return "refused: no ascension"
    if the_game().holds(doc):
        return "held: content the game data does not have"
    return None


def safe_value(v, depth):
    """Mirrors handler.check_safe on one value of a parsed run, depth levels down in it."""
    if depth > 12:
        return False
    if v is None or isinstance(v, bool):
        return True
    if isinstance(v, int):
        return abs(v) <= MAX_ABS_INT
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, str):
        return SAFE_SEED.match(v) is not None
    if isinstance(v, list):
        return all(safe_value(x, depth + 1) for x in v)
    return all(safe_value(k, depth) and safe_value(x, depth + 1) for k, x in v.items())


def stored_props(card):
    """A saved card's typed prop lists as the site stores them: {name: value}, the last one winning."""
    groups = card.get("props")
    return {p["name"]: p.get("value") for g in (groups.values() if isinstance(groups, dict) else ())
            if isinstance(g, list) for p in g if isinstance(p, dict) and "name" in p}


def upload_refusal(doc, account):
    """Why the upload check would refuse this copy's values, or None. A teammate's deck is not stored."""
    if isinstance(doc.get("seed"), str) and not SAFE_SEED.match(doc["seed"]):
        return UNSAFE_SEED
    seat, players = seat_of(doc, account), doc.get("players") or []
    deck = players[seat].get("deck") if seat is not None and seat < len(players) else None
    # A stored props dict sits three levels down: run, finalDeck, card.
    if any(c.get("id") and not safe_value(stored_props(c), 3) for c in deck or []):
        return UNSAFE_CARD
    return None


def floors_played(doc):
    """What two copies of a run share floor by floor when they are the same play."""
    return [(n.get("map_point_type"), [r.get("model_id") for r in n.get("rooms") or []],
             [s.get("current_hp") for s in n.get("player_stats") or []]) for n in nodes_of(doc)]


def stops_short(doc, other):
    """Whether `doc` is an older snapshot of `other`: the same floors, fewer of them."""
    mine, theirs = floors_played(doc), floors_played(other)
    return len(mine) < len(theirs) and theirs[:len(mine)] == mine


def published_copy(docs):
    """Of one run's copies in upload order, the one the page is built from."""
    kept = None
    if len(docs) > 1:
        for doc in docs:
            if not why_unpublishable(doc) and (kept is None or not stops_short(doc, kept)):
                kept = doc
    return kept or docs[-1]


def flagged_fights(doc):
    """The fights the mod's logHealth on this upload lists as incomplete: 0-based over every fight0 of
    the raw log."""
    reported = doc.get("slay_my_stats_mod")
    health = reported.get("logHealth") if isinstance(reported, dict) else None
    listed = health.get("incompleteFights") if isinstance(health, dict) and health.get("v") == 1 else None
    return {max(0, n) for n in listed[:50] if type(n) is int} if isinstance(listed, list) else set()


def cut_fight(log, events, flagged):
    """Whether a public fight was cut off: flagged by the mod, holding an `err` event, or left without
    `fight1` with a later fight in the log. An open last fight is the run's own end unless the log
    lacks a later fight, which makes the run partial anyway."""
    starts = [e.get("q") for e in sorted((e for e in log if isinstance(e, dict)), key=lambda e: e.get("q", 0))
              if e.get("k") == "fight0"]
    listed = {starts[n] for n in flagged if n < len(starts)}
    fights = []
    for e in events:
        if e.get("k") == "fight0":
            fights.append([e])
        elif fights and fights[-1][-1].get("k") != "fight1":
            fights[-1].append(e)
    return any(f[0].get("q") in listed or any(e.get("k") == "err" for e in f)
               or (f[-1].get("k") != "fight1" and i < len(fights) - 1) for i, f in enumerate(fights))


def whole(v):
    return v if type(v) is int else 0


class Turn:
    """One seat's open turn: the energy level the log implies, from turn0 until the turn ends."""
    __slots__ = ("key", "level", "total", "owed", "orbit", "paid")

    def __init__(self, key, level):
        self.key, self.level, self.total = key, level, level
        self.owed = []  # (name, amount) of losses the log does not write, until a level shows them
        self.orbit = 0  # a payment already taken off the level an energy+ showed
        self.paid = Counter()  # payments not yet matched by their play1

class Ledger:
    """What one walk over a log collects for every seat."""

    def __init__(self):
        self.gaps = defaultdict(list)  # (seat, fight, turn): energy the log does not explain
        self.taken = defaultdict(set)  # (seat, fight, turn): signs that it was taken back
        self.counts = Counter()
        self.turns = set()  # (seat, fight, turn) that had an opening
        self.open = {}  # seat: Turn

    def unwritten(self, turns, gap, expected):
        """The gap left once the losses `turns` may still owe are taken out. A relic or power takes
        its energy at its own moment, so a loss counts only when a level is short by it."""
        short = -gap
        if short <= 0:
            return gap
        left, used = short, []
        for turn in turns:
            for loss in turn.owed:
                amount = min(loss[1], expected)
                if 0 < amount <= left:
                    left -= amount
                    used.append((turn, loss))
        if left:
            return gap
        for turn, loss in used:
            turn.owed.remove(loss)
            self.counts[loss[0]] += 1
        return 0

    def see(self, turn, level, expected):
        """A level the log shows where `expected` follows from what it wrote."""
        gap = self.unwritten([turn], level - expected, expected)
        if gap:
            self.gaps[turn.key].append(gap)
        turn.level = level

    def close(self, seat):
        turn = self.open.pop(seat, None)
        if turn and turn.orbit:
            self.gaps[turn.key].append(-turn.orbit)

    def party_total(self, level, party):
        """At the end of the players' turn the log gives the whole party's energy."""
        turns = [self.open.get(i) for i in range(party)]
        if not all(turns):
            return  # a seat had no opening this turn
        expected = sum(t.level for t in turns)
        gap = self.unwritten(turns, level - expected, expected)
        if gap:
            self.gaps[turns[0].key].append(gap)


def final_turns(events):
    """What a solo fight's final version must agree with, read straight off the log. A turn's number
    is the latest one stamped, so a turn gone back into ends at its own last side1. "end" is the
    energy left after each turn, "losses" what left the level with nothing logged, "spent" and
    "played" the raw totals."""
    end, losses, level, cur, last, spent, played = {}, {}, 0, None, 0, 0, 0
    ended = False  # no energy has moved since the last side1
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        stamp, shown = a.get("playerTurn"), a.get("energy")
        if k == "turn0" and type(a.get("turn")) is int and a["turn"] > 0:
            cur = last = a["turn"]
            level, losses[cur], ended = whole(shown), [], False
            end.pop(cur, None)
            continue
        if k == "eps":
            spent += whole(a.get("n"))
        elif k == "play1":
            played += 1
        if cur is None:
            continue
        jumped = False
        if k in ("energy+", "play1", "draw1") and type(stamp) is int and 0 < stamp <= last:
            jumped, cur = stamp < cur, stamp  # gone back: the level carried here is another turn's
        lost = losses.setdefault(cur, [])
        if k in ("energy+", "eps"):
            expected = level + whole(a.get("n")) * (1 if k == "energy+" else -1)
            if type(shown) is int and shown < expected and not jumped:
                lost.append(expected - shown)
            level, ended = shown if type(shown) is int else expected, False
        elif k == "draw1" and a.get("card") == "CARD.VOID" and level > 0:
            lost.append(1)
            level -= 1
        elif k == "side1" and a.get("side") == "Player" and type(shown) is int:
            if shown < level:
                lost.append(level - shown)
            end[cur], level, ended = shown, shown, True
        elif k == "fight1" and not ended:
            end[cur], last = level, cur  # a turn gone back into can be the fight's last
    return {"end": sum(v for n, v in end.items() if n <= last),
            "losses": [x for n, found in losses.items() if n <= last for x in found],
            "spent": spent, "played": played}


def card_out_of_place(events, seat):
    """Whether one of the seat's cards leaves a pile it was not put in. Older logs name no pile a card
    goes to, so theirs cannot be followed and show nothing."""
    mine = [(e.get("k"), e.get("a") or {}) for e in events]
    mine = [(k, a) for k, a in mine if k in ("pile", "draw1") and (a.get("targetSlot") or 0) == seat
            and a.get("instance") is not None]
    if not any(k == "pile" and a.get("to") == "Hand" for k, a in mine):
        return False
    where = {}
    for k, a in mine:
        card = a["instance"]
        if k == "draw1":
            if a.get("hand"):
                where[card] = "Hand"
            continue
        source = a.get("from")
        if source != "None" and where.get(card, source) != source:
            return True
        where[card] = a.get("to") or "gone"
    return False


def block_bounds(events):
    """(least, most) block a solo fight's final version can have gained, by the game's snapshots; the
    module docstring says how and what stays unproven."""
    # per turn number: block logged while the turn was open, after its end, and taken by hits while open
    raw, tail, lost = Counter(), Counter(), Counter()
    opening, closing, carried = {}, {}, {}
    number, is_open, pre, ended, fixed, hits = None, False, 0, False, 0, set()
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        if k == "fight1":
            ended = True
        elif k in ("blk", "energy+", "eps", "play1", "draw1"):
            if k == "blk" and a.get("c") != "P":
                continue
            stamp = a.get("playerTurn")
            if not ended and number is not None:
                back = type(stamp) is int and 0 < stamp < number  # gone back into an earlier turn
                # a card played or paid by hand after the turn ended: the end was taken back
                again = not is_open and number in closing and (k == "eps" or k == "play1" and a.get("auto") is False)
                if back or again:
                    number, is_open, pre = stamp if back else number, True, None
                    closing.pop(number, None)
            if k != "blk":
                continue
            if ended:
                fixed += whole(a.get("n"))  # the fight is over: nothing can take it back
            elif is_open:
                raw[number] += whole(a.get("n"))
            elif number is None or pre is not None:
                pre += whole(a.get("n"))  # opening block, for the turn about to start
            else:
                tail[number] += whole(a.get("n"))
        elif k == "blkc" and a.get("c") == "P":
            # block logged before the first turn (given as the fight starts) outlives that turn's clear
            is_open, pre = False, pre or 0
        elif k == "turn0" and type(a.get("turn")) is int and not ended:
            number, is_open = a["turn"], True
            opening[number] = pre or 0
            raw[number] += pre or 0
            pre = None
            closing.pop(number, None)  # entered again: an earlier end of this turn did not stand
            carried.pop(number, None)
        elif k in ("hit", "recv") and is_open and a.get("t") == "P" and whole(a.get("blk")) > 0:
            # one blow can be logged as both
            if a.get("damageId") is None and k == "hit" or a.get("damageId") not in hits:
                hits.add(a.get("damageId"))
                lost[number] += a["blk"]
        elif k == "snap" and a.get("why") in ("turn0", "side1") and number is not None and not ended:
            you = next((c for c in a.get("creatures") or [] if c.get("you")), None)
            if you is None or type(you.get("blk")) is not int:
                continue
            if a["why"] == "turn0":
                carried[number] = max(you["blk"] - opening.get(number, 0), 0)
            elif is_open:
                closing[number] = you["blk"]
                is_open, pre = False, None
    least = most = fixed
    if pre:
        most += pre  # opening block of a turn the log never opened
    for n in {*raw, *tail}:
        if number is not None and n > number:
            continue  # taken back and never played again
        high = raw[n]
        if n in closing:
            high = min(high, closing[n] + lost[n])
            if n in carried:
                least += min(max(closing[n] - carried[n], 0), high)
        most += high + tail[n]
    return least, most


def sums(amounts):
    """Every total some of the amounts add up to."""
    out = {0}
    for amount in amounts:
        out |= {x + amount for x in out}
    return out


def log_facts(log, seat, solo, flagged=(), party=1, bread=()):
    """What a log says for one seat: the most cards played by hand, energy and block in one turn, each
    with the (fight, turn)s that tie for it (None where the log cannot say, with the reason in "why").
    One walk also keeps the energy ledger of every seat of the party ("gaps": turns it cannot close),
    "gained" of each fight (encounter, energy per seat, whether the site has a figure for it, whether a turn of
    it was taken back), "unsigned" (fight, turn, seat)s left out for an unexplained rise, "fights" by encounter, the public event count,
    whether there is anything to publish ("has") and whether a fight was cut off ("cut"). "unjudged"
    names why no turn record can be proven. `bread` is the seats holding the Bread relic.
    Block counts for the player whose card gave it, not the one who received it."""
    events = kept_events(log)
    starts = [i for i, e in enumerate(events) if e.get("k") == "fight0"]
    kinds = {e.get("k") for e in events}
    attributed = "action0" in kinds  # logs from before action0 did not record gained energy
    ledger_on = attributed or "energy+" in kinds
    party = 1 if solo else max(party, 1)

    book = Ledger()
    plays, blocked, energy = Counter(), Counter(), {}  # per (fight, turn) of `seat`
    paid, played = defaultdict(Counter), defaultdict(set)  # payments and plays by instance, per (fight, turn) of `seat`
    fights, gained, finals = Counter(), [], []
    dealt, seatless = [], False  # per fight (HP each seat's own hits took, whether it has its fight1)
    marked, rose = set(), set()  # fights with an HP take-back or a card out of place; with an unlogged rise
    blocks = {}  # fight: (least, most) block its final version can have gained
    indexed = seats = hand = False

    for n, first in enumerate(starts):
        fight_events = events[first:starts[n + 1] if n + 1 < len(starts) else len(events)]
        f = fight_events[0].get("f")
        later = events[starts[n + 1]].get("f") if n + 1 < len(starts) else None
        enc = (fight_events[0].get("a") or {}).get("enc")
        fights[enc] += 1
        reading = fight_hp.read(fight_events)
        undone = reading.touched
        hits, closed = [0] * party, False
        number, top, last_reset, dead = {}, {}, {}, 0
        if party == 1:
            if undone or card_out_of_place(fight_events, seat):
                marked.add(f)
            blocks[f] = *block_bounds(fight_events), sum(
                whole(e["a"].get("n")) for e in fight_events
                if e.get("k") == "blk" and e["a"].get("c") == "P")
        reset_q = {}
        amnesia, got = set(), {}
        over = False
        book.open.clear()

        def now(s):
            return s, f, number.get(s, 1)

        def set_turn(s, value):
            high = top.get(s, 1)
            if value < high:  # turns taken back: the new number up to the highest seen
                for t in range(value, high + 1):
                    book.taken[s, f, t].add("turn number down")
            number[s] = value
            top[s] = value  # played again from here, a later number is not a second take-back

        for e in fight_events:
            a, k = e.get("a") or {}, e.get("k")
            source, target = a.get("sourceSlot"), a.get("targetSlot")
            if source is not None or target is not None:
                seats = True
            if k == "blk":
                if a.get("c") != "P":
                    continue
                s = source if source is not None else target or 0
                receiver = target if target is not None else s
                stamp = a.get("playerTurn")  # the receiver's turn number
                if over and later is not None and stamp in (None, 1):
                    key = (s, later, 1)  # given as the next fight starts
                else:
                    if type(stamp) is int and stamp > 0 and not over:
                        set_turn(receiver, stamp)
                    key = now(s)
                    if e.get("t") in undone:
                        book.taken[key].add("HP take-back")
                if s == seat:
                    blocked[key[1:]] += whole(a.get("n"))
                continue
            if k == "hit":
                # what the game adds to a player's DamageDealt: its own unblocked hits on anything but a player
                hp = a.get("unb")
                if (a.get("by") == "P" and a.get("t") != "P" and type(hp) is int and hp > 0
                        and reading.causes.get(fight_hp.ref(e)) != "undone"):
                    if type(source) is int and 0 <= source < party:
                        hits[source] += hp
                    else:
                        seatless = True
            elif k == "fight1":
                over = closed = True
                for s in list(book.open):
                    book.close(s)
            elif k == "side0":
                if a.get("side") == "Enemy":
                    for s in list(book.open):
                        book.close(s)
                    amnesia.clear()
                elif solo:
                    value = a.get("turn", e.get("t"))
                    if type(value) is int and value > 0:
                        set_turn(0, value)
            elif k == "side1":
                if a.get("side") == "Player":
                    level = a.get("energy")
                    if type(level) is int:
                        if solo and seat in book.open:
                            book.see(book.open[seat], level, book.open[seat].level)
                        elif not solo:
                            book.party_total(level, party)
                    for s in list(book.open):
                        book.close(s)
                else:  # the next turn begins, before its erese; `top` waits for a number the log gives
                    for s in {seat, *range(party), *number}:
                        number[s] = (top[s] if s in top else number.get(s, 1)) + 1
            elif k in ("erese", "turn0", "extra"):
                s = target or 0
                value = a.get("turn")
                if k == "erese":
                    if type(value) is not int or value <= 0:
                        continue
                    if e.get("q") is not None:
                        if e["q"] == reset_q.get(s):
                            continue  # a copy of the same event
                        reset_q[s] = e["q"]
                    book.close(s)
                    if value <= last_reset.get(s, 0):
                        for t in range(value, max(top.get(s, 1), last_reset[s]) + 1):
                            book.taken[s, f, t].add("turn number down")
                        top[s] = value
                    last_reset[s] = value
                if type(value) is int and value > 0:
                    set_turn(s, value)
                if k == "turn0" and not over:
                    book.close(s)
                    start = a.get("energy")
                    turn = book.open[s] = Turn(now(s), whole(start))
                    book.turns.add(turn.key)
                    total, count = got.get(s, (0, 0))
                    got[s] = total + max(whole(start), 0), count + 1
                    if s in bread and turn.key[2] == 1:
                        turn.owed.append(("Bread", 2))
                    if s in amnesia:
                        turn.owed.append(("Amnesia", 1))
                    if e.get("t") in undone:
                        book.taken[turn.key].add("HP take-back")
                    if s == seat:
                        energy[turn.key[1:]] = turn.total
            elif k == "energy+":
                s = target or 0
                if type(a.get("playerTurn")) is int and a["playerTurn"] > 0:
                    set_turn(s, a["playerTurn"])
                turn = book.open.get(s)
                if turn:
                    amount, level = whole(a.get("n")), a.get("energy")
                    if amount > 0:
                        got[s] = got[s][0] + amount, got[s][1]
                        if s == seat:
                            energy[turn.key[1:]] += amount
                    expected = turn.level + amount
                    if type(level) is int and level < expected:
                        short = book.unwritten([turn], level - expected, expected)
                        turn.orbit, turn.level = turn.orbit - short, level  # the next payment's, if it is Orbit
                    elif type(level) is int:
                        book.see(turn, level, expected)
                    else:
                        turn.level = expected
                    if e.get("t") in undone:
                        book.taken[turn.key].add("HP take-back")
            elif k == "eps":
                s = source or 0
                card = a.get("instance", a.get("card"))
                if s == seat and a.get("instance") is not None and a.get("card"):
                    paid[now(s)[1:]][a["instance"]] += 1
                turn = book.open.get(s)
                if turn:
                    cost, level = whole(a.get("n")), a.get("energy")
                    turn.paid[card] += 1
                    if turn.orbit == cost and cost:
                        turn.orbit, expected = 0, turn.level
                    else:
                        expected = turn.level - cost
                    if type(level) is int:
                        book.see(turn, level, expected)
                    else:
                        turn.level = expected
                    if e.get("t") in undone:
                        book.taken[turn.key].add("HP take-back")
            elif k == "play1":
                s = source or 0
                if type(a.get("playerTurn")) is int and a["playerTurn"] > 0 and not over:
                    set_turn(s, a["playerTurn"])
                key = now(s)
                if e.get("t") in undone:
                    book.taken[key].add("HP take-back")
                first_play = a.get("playIndex", 0) == 0
                if s == seat:
                    hand = hand or (a.get("auto") is not True and first_play)
                    if a.get("instance") is not None:
                        played[key[1:]].add(a["instance"])
                    if "playIndex" in a:
                        indexed = True
                        if first_play and a.get("auto") is False:
                            plays[key[1:]] += 1
                turn = book.open.get(s)
                if turn and first_play and whole(a.get("energySpent")) > 0:
                    card = a.get("instance", a.get("card"))
                    if turn.paid[card] > 0:
                        turn.paid[card] -= 1
                    else:
                        turn.level = max(turn.level - a["energySpent"], 0)
                        book.counts["spend missing"] += 1
            elif k == "draw1":
                s = target or 0
                if type(a.get("playerTurn")) is int and a["playerTurn"] > 0 and not over:
                    set_turn(s, a["playerTurn"])
                turn = book.open.get(s)
                if turn and a.get("card") == "CARD.VOID" and turn.level > 0:
                    turn.level -= 1
                    book.counts["Void"] += 1
            elif k == "pow" and a.get("p") == "POWER.AMNESIA_POWER" and whole(a.get("d")) > 0:
                s = target or 0
                amnesia.add(s)
                if s in book.open and not book.open[s].owed:
                    book.open[s].owed.append(("Amnesia", 1))
            elif k == "hp" and a.get("c") == "P" and a.get("hp") == 0:
                dead = target or 0
            elif k == "die" and not solo and a.get("c") == "P" and a.get("stop") is False:
                turn = book.open.get(dead)
                if turn and turn.level > 0:
                    turn.level, turn.owed = 0, []
                    book.counts["death"] += 1
        for s in list(book.open):
            book.close(s)
        # Why the site leaves a fight's row without a figure (measured.resource_numbers).
        grants = [e.get("a") or {} for e in fight_events if e.get("k") == "energy+"]
        figure = ledger_on and any(e.get("k") == "fight1" for e in fight_events)
        if party > 1:
            figure = figure and party <= 8 and bool(got) and all(
                type(a.get("targetSlot")) is int and 0 <= a["targetSlot"] < party
                and type(a.get("n")) is int and a["n"] >= 0 for a in grants)
        else:
            figure = figure and all(type(a.get("n")) is int for a in grants)
        gained.append((enc, {s: total for s, (total, _) in got.items()}, figure, f))
        finals.append(final_turns(fight_events) if party == 1 else None)
        dealt.append((hits, closed))

    unjudged = None if solo or seats else "no seats"
    # A rise with nothing logged is a take-back when the same fight shows one another way. A run that
    # shows one only elsewhere leaves the turn out too, and lists it.
    signed = {f for (_, f, _), why in book.taken.items() if why} | marked
    gaps, unsigned = [], []
    for key, found in sorted(book.gaps.items(), key=str):
        if key in book.taken:
            continue
        if signed and any(g > 0 for g in found):
            s, f, t = key
            if f in signed:
                book.taken[key].add("energy rise")
            else:
                book.taken[key].add(UNSIGNED_RISE)
                unsigned.append((f, t, s))
            continue
        gaps += [(key, g) for g in found]
    ledger = Counter()
    if ledger_on and not unjudged:
        ledger.update(book.counts)
        ledger["turns balanced"] = len(book.turns - set(book.taken) - set(book.gaps))
        for key, why in book.taken.items():
            if key in book.turns:
                ledger.update(f"turns taken back, {sign}" for sign in why)

    gone = {key[1:] for key in book.taken if key[0] == seat}
    if party == 1:
        # An older log records no gained energy, so its level rises prove nothing.
        rose = {f for (_, f, _), found in book.gaps.items() if attributed and any(g > 0 for g in found)}
        hit = {f for f, _ in gone} | marked
    else:
        rose, hit = set(), {key[1] for key, why in book.taken.items() if why}
    cards = Counter(plays)
    for key, payments in paid.items():  # each payment of a card with no play in the turn is a play
        cards[key] += sum(n for instance, n in payments.items() if instance not in played[key])
    why = {}
    if not indexed:
        why["cards"] = "no play in the log carries a play index"
    if not energy:
        why["energy"] = "the log records no turn's opening energy"
    elif not attributed:
        why["energy"] = "the log is from before gained energy was recorded"
    # The most one opening of each turn held, with every gain the log has for that turn number.
    openings, gains, turn_at = Counter(), Counter(), {}
    running, reached = {}, Counter()  # as logged: an opening and the gains after it (earlier ones are in it)
    for e in events:
        a, k = e.get("a") or {}, e.get("k")
        if (a.get("targetSlot") or 0) != seat:
            continue
        if k == "turn0":
            turn_at[e.get("f")] = a.get("turn")
            key = e.get("f"), a.get("turn")
            openings[key] = max(openings[key], whole(a.get("energy")))
            running[key] = whole(a.get("energy"))
            reached[key] = max(reached[key], running[key])
        elif k == "energy+":
            number = a.get("playerTurn") or turn_at.get(e.get("f"))
            key = e.get("f"), number
            gains[key] += max(whole(a.get("n")), 0)
            if key in running:
                running[key] += max(whole(a.get("n")), 0)
                reached[key] = max(reached[key], running[key])
    most_held = {key: max(openings[key] + gains[key], energy.get(key, 0)) for key in {*openings, *energy}}
    out = {"why": why, "unjudged": unjudged, "fights": fights, "events": len(events), "turns": {},
           "gaps": gaps if ledger_on else [], "balance": bool(ledger_on and book.turns), "ledger": ledger,
           "gained": [(enc, got, figure, f in hit | rose) for enc, got, figure, f in gained],
           "finals": finals, "undone": bool(hit) and party == 1, "numbers": [f for *_, f in gained],
           "dealt": None if seatless else dealt,
           "raw": {"cards": cards, "energy": most_held, "block": blocked},
           "reached": {"cards": cards, "energy": reached, "block": blocked},  # what a turn shows as logged
           "block_total": sum(blocked.values()),
           # exact for a fight with no sign of an undo, bounded by its snapshots for one with a sign
           "block_bounds": tuple(map(sum, zip((0, 0), *(
               (least, most) if f in hit else (most_raw, most_raw)
               for f, (least, most, most_raw) in blocks.items())))),
           "unsigned": unsigned if ledger_on and not unjudged else [], "party": party,
           "cut": cut_fight(log, events, flagged)}
    for name, table in (("cards", cards), ("energy", energy), ("block", blocked)):
        # solo: a lower bound only, since the site may leave every turn of such a fight out
        counted = {key: v for key, v in table.items() if (key[0] not in hit if party == 1 else key not in gone)}
        most = max(counted.values(), default=0)
        out[name] = None if name in why else most
        out["turns"][name] = {key for key, v in counted.items() if v == most}
    out["has"] = {"cards": hand or any(paid.values()), "energy": attributed and bool(energy),
                  "block": any(blocked.values())}
    return out


# -- One run ------------------------------------------------------------------

def logged_chests(doc):
    """(published form expected, the raw entries) of a multiplayer run file's logged chests; None as the
    expected form when the page should have no relicRolls (no list, or nothing in it readable). The last entry of a floor and round counts, of the first 40, with only the
    contract's keys. Worked out here, not with relic_rolls.py: an entry the site dropped shows as missing."""
    mod = doc.get("slay_my_stats_mod")
    raw = mod.get("chests") if isinstance(mod, dict) else None
    if len(doc.get("players") or []) < 2 or not isinstance(raw, list):
        return None, []
    kept = {}
    for c in raw[:40]:
        if not isinstance(c, dict):
            continue
        entry = {k: c[k] for k in ("floor", "round", "blitz", "relics", "votes", "got") if k in c}
        rolls = c.get("rolls")
        entry["rolls"] = [{k: r.get(k) for k in ("relic", "who", "rounds")}
                          for r in (rolls if isinstance(rolls, list) else []) if isinstance(r, dict)]
        key = repr((c.get("floor"), c.get("round")))
        kept.pop(key, None)
        kept[key] = entry
    return list(kept.values()) or None, raw


def chest_reasons(doc):
    """Why the site drops entries of a run's chest log. Only the reasons are the site's; nothing published
    is compared with them."""
    raw = logged_chests(doc)[1]
    dropped = relic_rolls.clean(raw, len(doc.get("players") or []))[1] if raw else []
    return Counter(r for r in dropped if r != "replaced")


class PackedLog:
    """An upload's event log, compressed until it is read: the parsed events of all of a player's
    runs at once take gigabytes."""

    def __init__(self, log):
        self.events, self.data = len(log), zlib.compress(pickle.dumps(log, pickle.HIGHEST_PROTOCOL), 1)

    def unpack(self):
        return pickle.loads(zlib.decompress(self.data))


def _floors_by_encounter(timeline):
    """{encounter: the floors (from 1) it was fought on, in order}."""
    out = defaultdict(list)
    for e in timeline:
        if type(e.get("floor")) is int and e.get("turns"):
            out[e.get("fight") or e.get("enc")].append(e["floor"] + 1)
    return {enc: sorted(floors) for enc, floors in out.items()}


def _floors_of(timeline, encounters):
    """Each logged fight's floor, matched by occurrence; None where the log and the page hold a different
    number of fights with that encounter."""
    floors, total, seen, out = _floors_by_encounter(timeline), Counter(encounters), Counter(), []
    for enc in encounters:
        found = floors.get(enc, [])
        out.append(found[seen[enc]] if len(found) == total[enc] else None)
        seen[enc] += 1
    return out


class Run:
    """One published run beside its source copy."""

    reparsed = None  # the one released run that holds parsed events

    def __init__(self, pub, doc, seat, log, game, other_logs=(), name=None, parser=None, raw_log=None, slug=None):
        self.pub, self.doc, self.log, self.game, self.name = pub, doc, log, game, name
        self.raw_log, self.slug = raw_log, slug  # the chosen upload's events, when a log rule is run
        self.account = None  # the Steam ID the run was uploaded by
        self.parser = parser  # of the profile the run is published in
        self.tally = Counter()  # counts over the whole data folder a rule adds to
        self.counts, self.notes = Counter(), []  # what a rule counts and lists beside its failures
        self.card_visits = None  # the shop visits, worked out once for the card rules
        self.splits = {}  # shop_splits() by seat
        self.shop_log = None  # _logged(), worked out once
        self.seat, self.other_logs = seat, other_logs
        self.packed = None  # the PackedLog a released run reads its log from
        self.copies, self.uploaded = [doc], []  # every uploaded copy, and (copy, PackedLog) of those with a log
        players = doc.get("players") or [{}]
        self.player = players[seat] if seat < len(players) else {}
        self.nodes = nodes_of(doc)
        self.stats = []
        for n in self.nodes:
            s = n.get("player_stats") or []
            self.stats.append(s[seat] if seat < len(s) and isinstance(s[seat], dict) else {})
        self.timeline = pub.get("timeline") or []
        self.fight_nodes = [i for i, n in enumerate(self.nodes) if n.get("map_point_type") in ("elite", "boss")]

    def same_play_copies(self):
        """The copies of this run the site's kept record can draw on, in upload order (handler.combine): an
        older snapshot of what is kept changes nothing, whenever it came, and a copy that played another way
        starts over."""
        result = lambda doc: (bool(doc.get("win")), bool(doc.get("was_abandoned")))
        out, kept = [], None
        for doc in self.copies:
            if doc != self.doc and why_unpublishable(doc):
                continue
            if kept is not None:
                old, new = floors_played(kept), floors_played(doc)
                shared = min(len(old), len(new))
                if old[:shared] != new[:shared] or len(old) == len(new) and result(kept) != result(doc):
                    out = []
                elif len(new) < len(old):
                    continue
            out.append(doc)
            kept = doc
        return out if self.doc in out else [self.doc]

    def carried(self, name, ids):
        """{entry id: the entries} of one of the mod's lists over same_play_copies, as the site keeps them
        (handler._union): for each id, the copy with the most published rows, the later upload on a tie."""
        out = {}
        for doc in self.same_play_copies():
            for key, entries in _grouped(doc, name, ids).items():
                if _published_rows(name, entries) >= _published_rows(name, out.get(key, ())):
                    out[key] = entries
        return out

    def help_every(self, every):
        """The page's helpEvery, where `every(doc)` is one copy's own: a copy without it keeps the earlier
        one's only when it also takes help rows from it (handler.combine)."""
        out, shown = {}, False
        for doc in self.same_play_copies():
            ours = _grouped(doc, "help", ("kind", "floor"))
            taken = [k for k, v in out.items()
                     if _published_rows("help", v) > _published_rows("help", ours.get(k, ()))]
            shown = bool(every(doc) or taken and shown)
            out = {**out, **ours, **{k: out[k] for k in taken}}
        return shown

    def peak_unjudged(self):
        """Why this run's damageInTurn and overkillTotal cannot be judged by their parser 36 meaning, or None."""
        needed = int(os.environ.get("CHECK_PEAK_PARSER") or PEAK_PARSER)
        return f"profile parsed before version {needed}" if type(self.parser) is not int or self.parser < needed \
            else None

    def concoct_skulls(self, floor):
        """The seats the run file shows holding Snecko Skull on arriving at `floor` (None: ever), for _Owners,
        which takes the log's snapshots over this; None for a profile parsed before Concoct's Poison was
        credited to its giver, or a game version whose code for it is unchecked (fight_hp.concoct_checked)."""
        if (type(self.parser) is not int or self.parser < CONCOCT_PARSER
                or not fight_hp.concoct_checked(self.doc.get("build_id"))):
            return None
        return frozenset(seat for seat, player in enumerate(self.doc.get("players") or [])
                         if self._held_skull(seat, player, floor))

    def _held_skull(self, seat, player, floor):
        if any(r.get("id") == SNECKO_SKULL and (floor is None or (r.get("floor_added_to_deck") or 0) < floor)
               for r in player.get("relics") or []):
            return True
        picked = None  # the first floor a pick of it is recorded on
        for n, node in enumerate(self.nodes, 1):
            stats = node.get("player_stats") or []
            s = stats[seat] if seat < len(stats) and isinstance(stats[seat], dict) else {}
            if picked is None and SNECKO_SKULL in ids(_picked(s, "relic_choices"), "choice"):
                picked = n
            if SNECKO_SKULL in (s.get("relics_removed") or []):  # traded away since
                if floor is None or (n >= floor and (picked is None or picked < floor)):
                    return True
        return False

    def peaks(self):
        """Each logged fight's peak damage walk (_peak_fight), for peak_damage and log_records: (fight number,
        encounter, events, whether a turn in it may have been undone, *_peak_fight's figures). Walked once and
        kept under an _nc_ name, so release() and number_checks' page_run drop it."""
        cached = self.__dict__.get("_nc_peaks")
        if cached is None:
            party = max(len(self.doc.get("players") or []), 1)
            logged = []
            for e in self.events:
                if e.get("k") == "fight0":
                    logged.append((e.get("f"), (e.get("a") or {}).get("enc"), [e]))
                elif logged:
                    logged[-1][2].append(e)
            marked = {f for (*_, flag), f in zip(self.log["gained"], self.log["numbers"]) if flag}
            floors = _floors_of(self.timeline, [enc for _, enc, _ in logged])
            cached = self.__dict__["_nc_peaks"] = [
                (f, enc, events,
                 bool(f in marked or fight_hp.read(events).touched or card_out_of_place(events, self.seat)),
                 *_peak_fight(events, self.seat if party > 1 else 0, party, self.concoct_skulls(floor)))
                for (f, enc, events), floor in zip(logged, floors)]
        return cached

    def peak_value(self, parts):
        """(n, parts) of a turn's exact damage, rounded as published."""
        return _peak_value(parts)

    def shop_splits(self, seat=None):
        """{floor: what the run file proves a shop visit did, or None where it does not say} of one seat's
        shops, {} for a Blitz run, None for a record parsed before the card rules' parser. The card figures
        of number_checks count from this: "bought" one per purchase, "rewards" the reward screens' picks,
        "shelf" and "screen" the cards left on the shelf and on reward screens, "gained" every card."""
        if type(self.parser) is not int or self.parser < CARD_VOID_PARSER:
            return None
        seat = self.seat if seat is None else seat
        if seat not in self.splits:
            run = self if seat == self.seat else Run(self.pub, self.doc, seat, None, self.game,
                                                     name=self.name, parser=self.parser)
            out = self.splits[seat] = {}
            for visit, split in _card_shops(run):
                parasol = split["status"] == "parasol"
                flagged = Counter() if parasol else split["flagged"]
                if (split["range"] or split["status"] == "ambiguous" or flagged - split["gained"]
                        or len({frozenset(b.items()) for b in split["boughts"]}) != 1):
                    out[visit["n"]] = None
                    continue
                bought, shelf = split["boughts"][0], Counter(split["shelf"])
                out[visit["n"]] = {"bought": bought - number_run_file.handed_out(run.stats[visit["n"]], bought),
                                   "rewards": flagged, "shelf": shelf,
                                   "screen": Counter(split["unpicked"]) - shelf, "gained": split["gained"]}
        return self.splits[seat]

    def logged_buys(self, seat=None):
        """{floor: Counter of the ids bought} of one seat's shop visits the mod's shop log covers and the run
        file bears out; none for a record parsed before the log was read."""
        if type(self.parser) is not int or self.parser < SHOP_LOG_PARSER:
            return {}
        seat = self.seat if seat is None else seat
        run = self if seat == self.seat else Run(self.pub, self.doc, seat, None, self.game,
                                                 name=self.name, parser=self.parser)
        return {n: Counter(item for item, _ in visit["bought"]) for n, visit in _logged(run)[0].items()}

    def shelf_sold(self, seat):
        """{floor: the shelf copies of one seat's proven purchases (_lost_buys), still listed unpicked}."""
        cache = self.__dict__.setdefault("_sold", {})    # asked once a shop: worked out once a seat
        if seat in cache:
            return cache[seat]
        run = self if seat == self.seat else Run(self.pub, self.doc, seat, None, self.game,
                                                 name=self.name, parser=self.parser)
        out = cache[seat] = {}
        for visit in _card_nodes(run):
            if not visit["courier"]:
                listed = Counter((c.get("card") or {}).get("id") for c in visit["s"].get("card_choices") or []
                                 if not c.get("was_picked"))
                out[visit["n"]] = Counter(_lost_buys(run, visit)) & listed
        return out

    def release(self, packed):
        """Drop what only the per-run rules read, so the whole-site rules can hold every run.
        raw_log and events are read again from `packed` when asked for; of the log's
        facts only whether it can be judged stays, and the other copies' logs are gone."""
        for key in [k for k in self.__dict__ if k.startswith("_nc_")
                    or k in ("raw_log", "events", "other_facts", "_floors", "_seats")]:
            del self.__dict__[key]
        self.packed, self.other_logs = packed, None
        self.copies, self.uploaded = None, None
        if self.log is not None:  # "gained" and "numbers" are what peaks() reads for a whole-site rule
            self.log = {key: self.log[key] for key in ("unjudged", "undone", "gained", "numbers") if key in self.log}

    @property
    def raw_log(self):
        return self.__dict__["raw_log"] if "raw_log" in self.__dict__ else self.packed.unpack()

    @raw_log.setter
    def raw_log(self, log):
        self.__dict__["raw_log"] = log

    @property
    def events(self):
        """The public events of raw_log, parsed once for all the rules that read them."""
        if "events" in self.__dict__:
            return self.__dict__["events"]
        raw = self.raw_log
        events = self.__dict__["events"] = None if raw is None else kept_events(raw)
        if self.packed is not None:  # or a whole-site rule would end up holding every run's again
            if Run.reparsed is not None:
                Run.reparsed.__dict__.pop("events", None)
            Run.reparsed = self
        return events

    @functools.cached_property
    def other_facts(self):
        """The facts of the other publishable copies' logs, read only once a rule has failed."""
        return [facts_of(log, self.seat, doc, self.doc) for doc, log in self.other_logs]

    @functools.cached_property
    def from_shorter_copy(self):
        """Whether one other copy explains everything published: the one the records were read from
        (records.events is its number of public events, fewer than the kept log's), giving both turn
        records and the page's note."""
        records = self.pub.get("records") or {}

        def agrees(facts, key, fact):
            shown = (records.get(key) or {}).get("n")
            return not facts["has"][fact] if shown is None else shown == facts[fact]

        return any(f["events"] == records.get("events") and f["events"] < self.log["events"]
                   and all(agrees(f, key, fact) for fact, key in RECORDS)
                   and not _coverage(self, f) for f in self.other_facts)

    def fights(self):
        """(node index, fight number, published fight) for each elite and boss."""
        return [(n, k, f) for k, (n, f) in enumerate(zip(self.fight_nodes, self.pub.get("fights") or []))]


def fight_count(run):
    return differs("fights (count)", len(run.pub.get("fights") or []), len(run.fight_nodes))


# Each rule returns (items checked, [(field, published, expected)]), and may add a third list:
# one reason for each figure it could not judge.

def rule_identity(run):
    d, r = run.doc, run.pub
    pairs = [("won", r.get("won"), bool(d.get("win")) and not d.get("was_abandoned")),
             ("asc", r.get("asc"), d.get("ascension")),
             ("char", r.get("char"), str(run.player.get("character")).replace("CHARACTER.", "")),
             ("seed", r.get("seed"), d.get("seed")),
             ("build", r.get("build"), d.get("build_id")),
             ("mode", r.get("mode"), d.get("game_mode")),
             ("mp", bool(r.get("mp")), len(d.get("players") or []) > 1),
             ("floor", r.get("floor"), len(run.nodes)),
             ("timeline (count)", len(run.timeline), len(run.nodes))]
    return len(pairs), [x for pair in pairs for x in differs(*pair)]


def rule_deck(run):
    got = Counter((c.get("id"), c.get("upgrade") or 0) for c in run.pub.get("finalDeck") or [])
    want = Counter((c.get("id"), c.get("current_upgrade_level") or 0)
                   for c in run.player.get("deck") or [] if c.get("id"))
    return 1, differs("finalDeck", sorted((got - want).elements()), sorted((want - got).elements()))


def rule_relics(run):
    got = Counter(ids(run.pub.get("finalRelics")))
    want = Counter(ids(run.player.get("relics")))
    return 1, differs("finalRelics", sorted((got - want).elements()), sorted((want - got).elements()))


def rule_minutes(run):
    return 1, differs("mins", run.pub.get("mins"), round((run.doc.get("run_time") or 0) / 60, 1))


def rule_gold(run):
    return 1, differs("goldGained", run.pub.get("goldGained"),
                      sum(number(s.get("gold_gained")) or 0 for s in run.stats))


def rule_hp(run):
    """HP entering a floor is the HP the game recorded leaving the floor before."""
    entering = {}
    for n in range(1, len(run.nodes)):
        prev = run.stats[n - 1]
        if (number(prev.get("max_hp")) or 0) > 0 and number(prev.get("current_hp")) is not None:
            entering[n] = prev["current_hp"]
    bad, checked = [], 0
    for n, hp in entering.items():
        if n < len(run.timeline):
            checked += 1
            bad += differs(f"timeline[{n}].hpBefore", run.timeline[n].get("hpBefore"), hp)
    for n, k, fight in run.fights():
        if n in entering:
            checked += 1
            bad += differs(f"fights[{k}].hp", fight.get("hp"), entering[n])
    return checked, bad


def _picked(s, key):
    return [x for x in s.get(key) or [] if x.get("was_picked")]


def _screens(run):
    """(floor, player stats, source, cards gained, proven) of each floor that offers a card screen.
    "proven": the save lists no card at all, but the option taken opens the event's screen."""
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        if n >= len(run.timeline) or run.timeline[n].get("type") == "shop":
            continue
        room = (node.get("rooms") or [{}])[0].get("model_id")
        relics = CHOICE_RELICS & set(ids(_picked(s, "relic_choices"), "choice"))
        if not (relics or room in CHOICE_EVENTS):
            continue
        taken = Counter(c for c in ids(s.get("cards_gained"))
                        if run.game.card_types.get(c) not in NOT_CHOSEN_TYPES)
        option = f".options.{CHOICE_EVENTS.get(room)}."
        proven = (room in CHOICE_EVENTS and not s.get("card_choices")
                  and any(option in str((c.get("title") or {}).get("key")) for c in s.get("event_choices") or []))
        yield n, s, room if room in CHOICE_EVENTS else " + ".join(sorted(relics)), taken, proven


def _copies_per_card(run, floor):
    """Deck entries each added card makes: the Hoarder modifier adds two more copies
    (Models/Modifiers/Hoarder.cs), Bing Bong one more (Models/Relics/BingBong.cs)."""
    hoarder = any(m.get("id") == "MODIFIER.HOARDER" for m in run.doc.get("modifiers") or [] if isinstance(m, dict))
    bing = any(r.get("id") == "RELIC.BING_BONG" and (number(r.get("floor_added_to_deck")) or 0) <= floor + 1
               for r in run.player.get("relics") or [])
    return 1 + 2 * hoarder + bing


def _picks_from(run, stats, rest):
    """Of the cards gained and not flagged as picked, take out those a relic obtained on this floor
    hands over. Returns (rest, [(cards, picks among them)]) where a random hand-out leaves it
    unknown which of several cards was picked."""
    relics = set(ids(_picked(stats, "relic_choices"), "choice"))
    fixed = [c for relic in relics for c in HANDED_BY_RELIC.get(relic, ())]
    rest = Counter({c: n for c, n in rest.items()
                    if not any(c.startswith(f) if f.endswith("_") else c == f for f in fixed)})
    groups = []
    pool = str(run.player.get("character")).replace("CHARACTER.", "")
    for relic, (rarities, count) in HANDED_AT_RANDOM.items():
        if relic not in relics:
            continue
        cards = [c for c in rest
                 if run.game.card_info.get(c, (None, None))[0] in rarities
                 and run.game.card_info[c][1] == pool]
        total = sum(rest[c] for c in cards)
        if total <= count:
            for c in cards:
                del rest[c]
        elif len(cards) == 1:
            rest[cards[0]] -= count
        else:
            groups.append((cards, total - count))
    return rest, groups


def rule_choice_pick(run):
    """At a choose-a-card screen the picks are the cards flagged as picked, plus the cards gained
    that nothing handed over: each shows as taken, and nothing else does."""
    checked, bad, unjudged = 0, [], []
    for n, s, source, taken, proven in _screens(run):
        if proven:
            continue  # choice_gain's
        flagged = Counter((c.get("card") or {}).get("id") for c in _picked(s, "card_choices"))
        per = _copies_per_card(run, n)
        originals = Counter({c: -(-count // per) for c, count in taken.items()})
        rest, groups = _picks_from(run, s, originals - flagged)
        floor = run.timeline[n]
        shown = Counter((floor.get("cardsRewarded") or []) + (floor.get("cardsBought") or []))
        offered = Counter({card: sum(o.get("floor") == n and bool(o.get("picked")) for o in offers)
                           for card, offers in (run.pub.get("cardsOffered") or {}).items()})
        for card in sorted(set(originals) | set(shown) | set(+offered)):
            checked += 1
            if max(shown[card], offered[card]) > flagged[card] + rest[card]:
                bad.append((f"timeline[{n}].cardsRewarded", "not a pick in the run file", card))
        if len(_picked(s, "card_choices")) == len(s.get("card_choices") or []):
            # no turned-down card listed: the file records no screen, a missing card may be a hand-out
            unjudged += [f"gained card, no turned-down card listed and no option proving a screen, {source}"] \
                * sum(rest.values())
            continue
        grouped = {c for cards, _ in groups for c in cards}
        for card, count in rest.items():
            if card not in grouped and count and shown[card] < count + flagged[card]:
                where = "skipped" if card in (floor.get("cardsSkipped") or []) else "missing"
                bad.append((f"timeline[{n}].cardsRewarded", where, card))
        for cards, picks in groups:
            got = sum(max(0, shown[c] - flagged[c]) for c in cards)
            if got != picks:
                bad.append((f"timeline[{n}].cardsRewarded", f"{got} of these", f"{picks} of {sorted(cards)}"))
    return checked, bad, unjudged


def rule_choice_gain(run):
    """A card chosen on a screen whose turned-down cards were not recorded is an event gain, and no
    offer: in pick rates it would be a pick with nothing rejected."""
    checked, bad = 0, []

    def at(field, card, n):
        return sum(o.get("floor") == n for o in (run.pub.get(field) or {}).get(card) or [])

    for n, _, source, taken, proven in _screens(run):
        for card, count in taken.items() if proven else ():
            checked += 1
            got = (at("eventCardsGained", card, n), at("cardsOffered", card, n))
            if got != (count, 0):
                bad.append((f"floor {n} {source} {card} (eventCardsGained, cardsOffered)", got, (count, 0)))
    return checked, bad


def _held_before(run, gained, lost, start):
    held, out = start, []
    for s in run.stats:
        out.append(held)
        held += gained(s) - lost(s)
    return out


def rule_potions(run):
    """Potions held going into an elite or boss: picked up, less used and thrown away."""
    gained = lambda s: [c.get("choice") for c in _picked(s, "potion_choices")]
    lost = lambda s: (s.get("potion_used") or []) + (s.get("potion_discarded") or [])
    held = Counter()
    for s in run.stats:
        held.update(gained(s))
        held.subtract(lost(s))
        if run.fight_nodes and any(n < 0 for n in held.values()):
            raise NotJudged("a potion was used or thrown away with no recorded gain")
    before = _held_before(run, lambda s: len(gained(s)), lambda s: len(lost(s)), 0)
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].potions", fight.get("potions"), before[n])
    return len(run.fight_nodes), bad


def _held_picks(run):
    """For each floor, the picked relics this player really held: each is in the final relic list or
    among relics_removed from that floor on. A pick in neither went to someone else (a co-op chest
    hands it to a teammate). The latest picks are matched first."""
    removed = [Counter(s.get("relics_removed") or []) for s in run.stats]
    final = Counter(ids(run.player.get("relics")))
    held = [[] for _ in run.stats]
    for n in reversed(range(len(run.stats))):
        for relic in ids(_picked(run.stats[n], "relic_choices"), "choice"):
            gone = next((r for r in removed[n:] if r[relic] > 0), None)
            source = final if gone is None else gone
            if source[relic] > 0:
                source[relic] -= 1
                held[n].append(relic)
    return held


def rule_fight_relics(run):
    """Relics held going into an elite or boss. A relic with no recorded pick counts from the floor
    written on the relic itself, or from the start when it has none."""
    picks = _held_picks(run)
    removed = [len(s.get("relics_removed") or []) for s in run.stats]
    start = len(ids(run.player.get("relics"))) + sum(removed) - sum(map(len, picks))
    unrecorded = Counter(ids(run.player.get("relics")))
    unrecorded -= Counter(c for floor in picks for c in floor)
    late = []  # floors (from 1) of the unrecorded relics
    for relic in run.player.get("relics") or []:
        if unrecorded[relic.get("id")] > 0 and (number(relic.get("floor_added_to_deck")) or 0) > 1:
            unrecorded[relic.get("id")] -= 1
            late.append(relic["floor_added_to_deck"])
    before, held = [], start - len(late)
    for n, (got, gone) in enumerate(zip(picks, removed)):
        before.append(held + sum(floor <= n for floor in late))
        held += len(got) - gone
    bad = fight_count(run)
    for n, k, fight in run.fights():
        bad += differs(f"fights[{k}].relics", fight.get("relics"), before[n])
    return len(run.fight_nodes), bad


def rule_fight_result(run):
    """An elite or boss is lost only where an unwon run ended with this player at 0 HP."""
    bad, unjudged = fight_count(run), []
    won = bool(run.doc.get("win")) and not run.doc.get("was_abandoned")
    for n, k, fight in run.fights():
        if not (number(run.stats[n].get("max_hp")) or 0) > 0:
            unjudged.append("the fight's node has a blank record for this player")
            continue
        ended_here = n == len(run.nodes) - 1 and not won
        hp = number(run.stats[n].get("current_hp"))
        bad += differs(f"fights[{k}].won", fight.get("won"), not (ended_here and not (hp or 0) > 0))
    return len(run.fight_nodes), bad, unjudged


def rule_boss_deaths(run):
    """The bosses a run reached, by act, and the act whose boss ended it. The page's side pairs the
    boss fights in order with the timeline's boss nodes and takes the act from the node; the run
    file's side reads the acts of the map and killed_by_encounter, never a player's HP."""
    nodes = [n for n in run.timeline if n.get("type") == "boss"]
    fights = [f for f in run.pub.get("fights") or [] if f.get("type") == "boss"]
    acts = [n.get("act") for n in nodes[:len(fights)]]
    history = run.doc.get("map_point_history") or []
    reached = [a for a, floors in enumerate(history, 1) for n in floors or [] if n.get("map_point_type") == "boss"]
    died = []
    if run.nodes and not (run.doc.get("win") and not run.doc.get("was_abandoned")):
        last = run.nodes[-1]
        if (last.get("map_point_type") == "boss"
                and run.doc.get("killed_by_encounter") in ids(last.get("rooms"), "model_id")):
            died = [max(a for a, floors in enumerate(history, 1) if floors)]
    return 1, (differs("boss fights (count)", len(fights), len(nodes))
               + differs("boss reached", acts, reached)
               + differs("boss deaths", [a for a, f in zip(acts, fights) if not f.get("won")], died))


def _left_out(run):
    """The log's fight numbers whose measured row leaves `gained` out though the log has the figure."""
    rows = {r.get("floor"): r for r in run.pub.get("measured") or []}
    by_floor = {e["floor"] + 1: e.get("fight") or e.get("enc") for e in run.timeline
                if type(e.get("floor")) is int and e.get("turns")}
    out = set()
    for floor, row in rows.items():
        enc = by_floor.get(floor)
        if "gained" in row or enc is None:
            continue
        floors = sorted(n for n, e in by_floor.items() if e == enc)
        logged = [(f, figure) for (name, _, figure, _), f in zip(run.log["gained"], run.log["numbers"])
                  if name == enc]
        if len(logged) == len(floors):
            logged = [logged[floors.index(floor)]]
        elif any("gained" in rows.get(n, {}) for n in floors):
            continue  # which of the log's fights this row is cannot be told
        out.update(f for f, figure in logged if figure)
    return out


def _turn_record(run, key, fact):
    if run.log is None:
        return 0, []  # no log to compare with
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    want = run.log[fact]
    if want is None:
        raise NotJudged(run.log["why"][fact])
    record = (run.pub.get("records") or {}).get(key) or {}
    shown = record.get("n")
    undone = run.log["undone"]
    if undone and shown is None and (want or run.log["raw"][fact]):
        raise NotJudged(NO_RECORD)
    if shown is None and not want:
        return 0, []  # nothing to show
    if shown is None and run.log.get("unpublishable"):
        raise NotJudged("the only log is on a copy the site holds or refuses")
    at = (record.get("fight"), record.get("turn"))
    if undone:
        run.counts["records judged"] += 1
        most = run.log["raw"][fact].get(at, 0)
        left = _left_out(run)
        least = max([want, *(v for (f, _), v in run.log["reached"][fact].items() if f in left)])
        bad = [] if type(shown) is int and least <= shown <= most else [
            (f"records.{key}.n", shown, f"from {least} to {most}")]
        run.counts["records failed"] += bool(bad)
        return 1, bad
    bad = differs(f"records.{key}.n", shown, want)
    if not bad and want and at not in run.log["turns"][fact]:  # any turn that ties for the most
        bad = [(f"records.{key}.turn", list(at), [list(t) for t in sorted(run.log["turns"][fact], key=str)])]
    return 1, bad


def rule_cards_turn(run):
    return _turn_record(run, "cardsInTurn", "cards")


def rule_energy_turn(run):
    return _turn_record(run, "energyInTurn", "energy")


def rule_block_turn(run):
    n, bad = _turn_record(run, "blockInTurn", "block")
    if run.log is None or not run.log["undone"]:
        return n, bad
    shown = (run.pub.get("records") or {}).get("blockTotal")
    if shown is None:
        if not run.log["block_total"]:
            return n, bad
        return n, bad, [NO_RECORD]
    run.counts["blockTotal judged"] += 1
    least, most = run.log["block_bounds"]
    if not least <= shown <= most:
        run.counts["blockTotal failed"] += 1
        bad = bad + [("records.blockTotal", shown, f"from {least} to {most}")]
    return 1, bad


def rule_energy_balance(run):
    """Every seat's turn closes: opening, gains and payments give the level the log shows."""
    if run.log is None:
        return 0, []
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    if not run.log["balance"]:
        return 0, []
    return 1, [(f"fight {f} turn {t} seat {s} energy gap", gap, 0) for (s, f, t), gap in run.log["gaps"]]


def _turns_taken(run, floor):
    """turns_taken of the fight the run file holds on this floor, None unless it names exactly one."""
    node = run.nodes[floor - 1] if type(floor) is int and 0 < floor <= len(run.nodes) else {}
    found = [r["turns_taken"] for r in node.get("rooms") or [] if type(r.get("turns_taken")) is int
             and r["turns_taken"] > 0]
    return found[0] if len(found) == 1 else None


def _fact(run, bad, fact, ok, field, published, expected):
    run.counts[f"{fact} judged"] += 1
    if not ok:
        run.counts[f"{fact} failed"] += 1
        bad.append((field, published, expected))


def _final_version(run, row, raw_gained, final):
    """The facts a fight row must hold whichever way its undone turns were settled."""
    bad, floor = [], row.get("floor")
    field = f"measured floor {floor}"
    turns, gained, spent = row.get("resourceTurns"), row.get("gained"), row.get("spent")
    if None not in (turns, gained, spent):
        paid = round(spent * turns)
        left = gained - paid - final["end"]
        _fact(run, bad, "closing", left in sums(final["losses"]), f"{field} energy left", gained - paid,
              final["end"])
        if left and left in sums(final["losses"]):
            run.notes.append((f"{field} energy left", left, final["losses"], UNLOGGED_LOSS))
    if gained is not None:
        _fact(run, bad, "bound", gained <= raw_gained, f"{field} gained", gained, f"at most {raw_gained}")
    for key in ("spent", "played"):
        if turns is not None and row.get(key) is not None:
            total = round(row[key] * turns)
            _fact(run, bad, "bound", total <= final[key], f"{field} {key}", total, f"at most {final[key]}")
    return bad


def rule_energy_gained(run):
    """A fight row's energy gained is the openings plus what was gained before each turn ended. A row
    without the figure fails when the log gives one. A solo row's turns are the run file's, and a
    fight with a sign of an undo is judged on what any final version of it must hold."""
    rows = run.pub.get("measured") or []
    if not rows or run.log is None:
        return 0, []
    if run.log["unjudged"]:
        if any("gained" in r or "resourcesBySlot" in r for r in rows):
            raise NotJudged(run.log["unjudged"])
        return 0, []
    party = run.log["party"]
    by_floor = {e["floor"] + 1: e.get("fight") or e.get("enc") for e in run.timeline
                if type(e.get("floor")) is int and e.get("turns")}
    bad, unjudged, checked = [], [], 0
    for row in rows:
        has = "gained" in row or "resourcesBySlot" in row
        taken_turns = _turns_taken(run, row.get("floor"))
        if party == 1 and row.get("resourceTurns") is not None and taken_turns is not None:
            checked += 1
            _fact(run, bad, "turns", row["resourceTurns"] == taken_turns,
                  f"measured floor {row['floor']} resourceTurns", row["resourceTurns"], taken_turns)
        enc = by_floor.get(row.get("floor"))
        floors = sorted(floor for floor, e in by_floor.items() if e == enc)
        logged = [(*fight, final) for fight, final in zip(run.log["gained"], run.log["finals"]) if fight[0] == enc]
        if enc is None or not logged:
            if has:
                unjudged.append("the row's fight cannot be found in the log")
            continue
        if len(logged) == len(floors):
            logged = [logged[floors.index(row["floor"])]]
        undone = any(taken for _, _, _, taken, _ in logged)
        if not has and not all(figure for _, _, figure, _, _ in logged):
            continue  # the site has no figure for this fight either
        if party > 1:
            if undone:
                unjudged.append("a turn in the fight was taken back")
                continue
            shown = [x.get("gained") if x else None for x in row.get("resourcesBySlot") or []]
            want = [[got.get(s) for s in range(party)] for _, got, _, _, _ in logged]
        else:
            shown, want = row.get("gained"), [got.get(0, 0) for _, got, _, _, _ in logged]
        if party == 1 and undone:
            if not has:
                unjudged.append(LEFT_OUT)
            elif len(logged) > 1:
                unjudged.append("the row's fight cannot be told apart in the log")
            else:
                checked += 1
                bad += _final_version(run, row, want[0], logged[0][4])
            continue
        checked += 1
        if shown not in want:
            bad.append((f"measured floor {row['floor']} gained", shown, want[0] if len(want) == 1 else want))
    return checked, bad, unjudged


def _compare_fights(run, facts):
    """Whether the run file holds a fight the log does not. A fight room with no model_id is taken
    as any log fight the named ones leave over."""
    held = Counter(room.get("model_id") or None for n in run.nodes for room in n.get("rooms") or []
                   if room.get("room_type") in FIGHT_ROOMS)
    unnamed = held.pop(None, 0)
    return bool(held - facts["fights"]) or unnamed > sum((facts["fights"] - held).values())


def _lacks_fight(run, facts):
    """_compare_fights, once for each log of a run."""
    if "lacks" not in facts:
        facts["lacks"] = _compare_fights(run, facts)
    return facts["lacks"]


def _page_partial(run):
    """Whether the run page takes the run's fight numbers as partial: a fight floor with no measured row and not
    in logUnsettled."""
    known = {row.get("floor") for row in run.pub.get("measured") or []} | set(run.pub.get("logUnsettled") or [])
    return any(e.get("turns") and (e.get("fight") or e.get("enc"))
               and (e.get("floor") is None or e["floor"] + 1 not in known)
               for e in run.timeline)


def _coverage(run, facts):
    partial = _page_partial(run)
    if _lacks_fight(run, facts) or facts["cut"]:
        return [] if partial else [("measured", "whole", "partial")]
    return [("measured", "partial", "whole")] if partial else []


# -- Damage owners ------------------------------------------------------------
# damage_owner judges only profiles at parser 35 or later (CHECK_OWNER_PARSER overrides it for a trial on
# rebuilt local data). It works out every seat's share of each multiplayer fight from the log: its own hits,
# plus the damage with no dealer that its Poison, Doom, Demise, Haunt, Strangle or Judgement caused. A published
# figure that differs, is negative or adds up to more than `removed` fails. HP nobody gets must have one of the
# reasons in OWNER_REASONS; any other fails, naming the fight, the kind of event and the HP. It shares only
# fight_hp's reading of which losses count. A co-op log with no seat numbers is not judged.
# From parser CONCOCT_PARSER on, the Poison that Concoct adds is credited to whoever played Concoct, not to
# the holder who attacked (Models/Powers/ConcoctPower.cs), but only where the log proves it (_Owners._concocted)
# and only for the game versions in tools/power_curve/concoct_checked.json.

CONCOCT_PARSER = 37
CONCOCT, ENVENOM = "POWER.CONCOCT_POWER", "POWER.ENVENOM_POWER"
CORROSIVE_WAVE, SNECKO_SKULL = "POWER.CORROSIVE_WAVE_POWER", "RELIC.SNECKO_SKULL"

def _creature(a, name):
    key = a.get("targetId")
    return key if type(key) is int or type(key) is str else name


def _count(v):
    return v if type(v) is int and v > 0 else 0


def _skulls_at(events, skulls):
    """`skulls`, corrected by what the fight's snapshots show each seat holding."""
    out = set(skulls)
    for e in events:
        if e.get("k") != "snap":
            continue
        for p in (e.get("a") or {}).get("you") or []:
            relics = p.get("relics") if isinstance(p, dict) else None
            if isinstance(relics, list):
                held = SNECKO_SKULL in ids(relics)
                (out.add if held else out.discard)(p.get("slot"))
    return frozenset(out)


class _Owners:
    """One fight's damage by seat, from the log alone. A stack is {owner: Fraction}, an owner being a seat
    or the reason from OWNER_REASONS that nobody is."""

    def __init__(self, events, party, skulls=None):
        """`skulls`: the seats the run file shows holding Snecko Skull, or None to leave Concoct's Poison with
        the holder."""
        self.events, self.party = events, party
        self.skulls = None if skulls is None else _skulls_at(events, skulls)
        self.concoct, self.envenom, self.corrosive = {}, {}, set()  # by holder's seat
        self.causes = fight_hp.read(events).causes  # only for which losses count
        self.owned = [Fraction(0)] * party
        self.direct = 0
        self.sources, self.unowned = Counter(), Counter()  # HP by source, HP by reason
        self.unknown = []  # (event kind, HP) from a source the walk does not recognise
        self.stacks, self.strangle, self.haunt = {}, {}, {}  # (creature, power), (creature, seat), seat
        self.frozen, self.strangled, self.spent = {}, {}, set()  # by action: Misery, Strangle
        self._index()
        for i, e in enumerate(events):
            a, kind = e.get("a") or {}, e.get("k")
            if kind == "pow":
                self._power(i, a)
            elif kind == "side1":  # ConcoctPower and CorrosiveWavePower, AfterSideTurnEnd
                (self.concoct if a.get("side") == "Enemy" else self.corrosive).clear()
            elif kind == "action0":
                self._action(a)
            elif kind == "play1" and self.repeats[a.get("action")] > 1:
                self._replay(a)
            elif kind == "snap":
                self._snapshot(a)
            elif kind == "hit":
                self._hit(i, e, a)
            elif kind == "hp":
                self._loss(i, e, a)

    def _index(self):
        """Where each thing the walk looks ahead or back for is, so it stays one pass."""
        self.plays, self.play_of, self.miseries = [], {}, []
        self.repeats = Counter()  # play1s by action
        self.sides, self.turn_marks, self.demise_marks = [], [], []  # positions, in order
        self.hits, self.ticks, self.hps, self.resolved = (defaultdict(list) for _ in range(4))
        self.hit_ids = set()
        self.attacks = Counter()  # (action, creature, seat): unblocked attack hits not yet matched to a Poison
        self.has_actions = False
        for i, e in enumerate(self.events):
            a, kind = e.get("a") or {}, e.get("k")
            if a.get("action") is not None or (kind == "action0" and a.get("id") is not None):
                self.has_actions = True
            if kind == "play1":
                self.plays.append(i)
                if a.get("action") is not None:
                    self.play_of[a["action"]] = a
                    self.repeats[a["action"]] += 1
                if a.get("card") == "CARD.MISERY":
                    self.miseries.append(i)
            if kind in ("side0", "side1"):
                self.sides.append(i)
            if kind in ("play1", "side0", "side1", "hit", "fight1"):
                self.turn_marks.append(i)
            if kind in ("play1", "hit") or (kind == "side1" and a.get("side") == "Enemy"):
                self.demise_marks.append(i)
            if kind == "hit":
                self.hits[_creature(a, a.get("t"))].append(i)
                if a.get("damageId") is not None:
                    self.hit_ids.add(a["damageId"])
                seat = self._seat(a.get("sourceSlot"))
                if (seat is not None and a.get("action") is not None and a.get("by") == "P" and a.get("card")
                        and a.get("t") != "P" and a.get("enemy") is True and _count(a.get("unb"))):
                    self.attacks[a["action"], _creature(a, a.get("t")), seat] += 1
            elif kind == "pow" and a.get("p") == POISON and a.get("d") == -1 and a.get("sourceSlot") is None:
                self.ticks[_creature(a, a.get("c"))].append(i)
            elif kind == "hp":
                self.hps[_creature(a, a.get("c"))].append(i)
            elif kind == "damageResolved":
                self.resolved[_creature(a, a.get("t"))].append(i)

    def _next(self, places, i):
        k = bisect_right(places, i)
        return places[k] if k < len(places) else None

    def _seat(self, slot):
        return slot if type(slot) is int and 0 <= slot < self.party else None

    def _dealer(self, a):
        """The seat that dealt it, or whose pet did. The log writes a null sourceSlot beside petOwnerSlot."""
        seat = self._seat(a.get("sourceSlot"))
        return seat if seat is not None else self._seat(a.get("petOwnerSlot"))

    # -- stacks

    def _power(self, i, a):
        power, n, d = a.get("p"), a.get("n"), a.get("d")
        if type(n) is not int or type(d) is not int:
            return
        if power == HAUNT:
            seat = self._seat(a.get("targetSlot"))
            if a.get("c") == "P" and seat is not None:
                self.haunt[seat] = n
            return
        if a.get("c") == "P":
            self._held(a, power, n, d)
            return
        key = _creature(a, a.get("c"))
        if power == STRANGLE:
            seat = self._seat(a.get("sourceSlot"))
            if seat is not None:
                action = a.get("action")
                if d > 0 and self.repeats[action] > 1 and action in self.strangled:
                    # a repeat's effects can all precede its play1, so each gain may follow a repeat's start
                    self.strangled[action].append(self._strangles(seat))
                self.strangle[key, seat] = n
        if power not in (POISON, DOOM, DEMISE):
            return
        stack = self.stacks.get((key, power), {})
        if n == d:
            stack = {}
        missed = n != sum(stack.values()) + d  # the log missed something, so no share of it is known
        if d > 0:
            stack = dict(stack)
            for owner, amount in self._gained(i, a, key, power, d):
                stack[owner] = stack.get(owner, 0) + amount
        total = sum(stack.values())
        if n <= 0:
            stack = {}
        elif missed:
            stack = {UNSEEN: Fraction(n)}
        elif total > n:
            stack = {owner: amount * n / total for owner, amount in stack.items()}
        self.stacks[key, power] = stack

    def _held(self, a, power, n, d):
        """A player's own power that decides whose Poison follows."""
        holder = self._seat(a.get("targetSlot"))
        if holder is None:
            return
        if power == ENVENOM:
            self.envenom[holder] = n
        elif power == CORROSIVE_WAVE:
            (self.corrosive.add if n > 0 else self.corrosive.discard)(holder)
        elif power == CONCOCT:
            shares = {} if n == d else dict(self.concoct.get(holder, {}))
            missed = n != sum(shares.values()) + d
            giver = self._seat(a.get("sourceSlot"))
            if d > 0:
                shares[giver] = shares.get(giver, 0) + d
            if n <= 0:
                self.concoct.pop(holder, None)
            else:  # a stack the log does not add up has no known giver
                self.concoct[holder] = {None: n} if missed or d < 0 else shares

    def _concocted(self, a, key, d):
        """The givers' shares of a Poison gain that Concoct added, or None where that is not proven."""
        holder, action = self._seat(a.get("sourceSlot")), a.get("action")
        shares = self.concoct.get(holder)
        if self.skulls is None or not shares or None in shares or a.get("card") or action is None:
            return None
        stacked = sum(shares.values())
        if (d != stacked + (holder in self.skulls) or self.envenom.get(holder) == stacked
                or holder in self.corrosive or not self.attacks[action, key, holder]):
            return None
        self.attacks[action, key, holder] -= 1
        return [(giver, Fraction(d * amount, stacked)) for giver, amount in shares.items()]

    def _gained(self, i, a, key, power, d):
        """(owner, amount) of a gain. Misery hands on the shares its target held before the attack."""
        seat = self._seat(a.get("sourceSlot"))
        applier = seat if seat is not None else NO_APPLIER
        if a.get("card") != "CARD.MISERY":
            found = self._concocted(a, key, d) if power == POISON else None
            return found or [(applier, Fraction(d))]
        if a.get("action") is not None:
            origin, frozen = self.frozen.get(a["action"], (None, {}))
        else:
            at = self._next(self.miseries, i)
            play = self.events[at]["a"] if at is not None else {}
            origin = _creature(play, None)
            frozen = self.stacks.get((origin, power), {})
        if origin == key:
            return [(applier, Fraction(d))]
        frozen = frozen.get(power, {}) if a.get("action") is not None else frozen
        total = sum(frozen.values())
        if not total:
            return [(NO_APPLIER, Fraction(d))]
        out = [(owner, amount * min(d, total) / total) for owner, amount in frozen.items()]
        return out + ([(applier, d - total)] if d > total else [])

    def _action(self, a):
        action, seat = a.get("id"), self._seat(a.get("sourceSlot"))
        if action is None:
            return
        if self.play_of.get(action, {}).get("card") == "CARD.MISERY":
            key = _creature(a, None)
            self.frozen[action] = key, {p: dict(self.stacks.get((key, p), {})) for p in (POISON, DOOM, DEMISE)}
        self.strangled[action] = [self._strangles(seat)]

    def _replay(self, a):
        """The game saves the Strangle amount once per repeat of a card, the log one action0 and a play1 per
        repeat, with effects possibly ahead of their play1: each play1 passed is where a later repeat may start."""
        if a["action"] in self.strangled:
            self.strangled[a["action"]].append(self._strangles(self._seat(a.get("sourceSlot"))))

    def _strangles(self, seat):
        return {key: n for (key, who), n in self.strangle.items() if who == seat}

    def _snapshot(self, a):
        for c in a.get("creatures") or []:
            if not isinstance(c, dict) or c.get("you"):
                continue
            key = c.get("combatId")
            key = key if type(key) is int or type(key) is str else c.get("c")
            shown = c.get("pow") or {}
            for power in (POISON, DOOM, DEMISE):
                amount, held = _count(shown.get(power)), sum(self.stacks.get((key, power), {}).values())
                if not amount:
                    self.stacks.pop((key, power), None)
                elif amount != held:
                    self.stacks[key, power] = {UNSEEN: Fraction(amount)}
            if not shown.get(STRANGLE):
                for seat in range(self.party):
                    self.strangle.pop((key, seat), None)

    # -- credit

    def _credit(self, source, hp, shares):
        total = sum(shares.values())
        for owner, amount in shares.items():
            part = hp * Fraction(amount) / total
            if type(owner) is int:
                self.owned[owner] += part
                self.sources[source] += part
            else:
                self.unowned[owner] += part

    def _hit(self, i, e, a):
        hp = a.get("unb")
        if (a.get("t") == "P" or a.get("enemy") is not True or type(hp) is not int
                or not 0 < hp < fight_hp.HP_SENTINEL
                or self.causes.get(fight_hp.ref(e), "hit") not in fight_hp.COUNTED):
            return
        slot = self._dealer(a)
        if slot is not None:
            self.owned[slot] += hp
            self.direct += hp
        elif a.get("by"):
            self.unknown.append(("seatless hit with a dealer", hp))
        else:
            self._no_dealer(i, a, hp)

    def _no_dealer(self, i, a, hp):
        key = _creature(a, a.get("t"))
        size = hp + _count(a.get("ovk"))
        poison = self.stacks.get((key, POISON), {})
        tick, after = self._next(self.ticks.get(key, []), i), self._next(self.hits[key], i)
        if tick is not None and (after is None or tick < after):
            return self._credit("poison", hp, poison or {UNSEEN: 1})
        before = bisect_left(self.hps[key], i)
        died = bool(_count(a.get("ovk"))) or bool(
            before and self.events[self.hps[key][before - 1]]["a"].get("hp") == 0)
        follows = self._next(self.turn_marks, i)
        ending = died or (follows is not None and self.events[follows].get("k") == "fight1")

        play, action, fallback = None, a.get("action"), False
        if action is not None:
            play = self.play_of.get(action)
        elif not self.has_actions:
            k = bisect_left(self.plays, i)
            turn = bisect_left(self.sides, i)
            near = [j for j in self.plays[max(0, k - 1):k + 1]
                    if abs(j - i) <= FALLBACK_REACH and bisect_left(self.sides, j) == turn]
            if near:
                play, fallback = self.events[min(near, key=lambda j: abs(j - i))]["a"], True
        amounts = {}  # kind: (amount, shares)
        if poison and ending:  # on a survivor poison only loses 1 after its tick, which returned above
            amounts["poison"] = sum(poison.values()), poison
        fits = []
        if play is not None:
            seat = self._seat(play.get("sourceSlot"))
            if seat is not None:
                if play.get("card") == "CARD.SOUL" and self.haunt.get(seat):
                    amounts["haunt"] = self.haunt[seat], {seat: 1}
                saved = ([s.get(key, 0) for s in self.strangled[action]] if action in self.strangled
                         else [self.strangle.get((key, seat), 0)])
                held = size if size in saved else max(saved)
                if held:
                    amounts["strangle"] = held, {seat: 1}
            fits = [kind for kind in ("haunt", "strangle", "poison")
                    if kind in amounts and amounts[kind][0] == size]
        if play is None or (fallback and not fits):  # a guessed card must not hide a turn-phase hit
            demise = self.stacks.get((key, DEMISE), {})
            if demise:
                amounts["demise"] = sum(demise.values()), demise
            equal = {kind for kind, (amount, _) in amounts.items() if amount == size}
            if "demise" in equal and self._enemy_turn_ended(i):
                fits = ["demise"]
            elif "poison" in equal:
                fits = ["poison"]
            elif "demise" in equal:
                fits = ["demise"]
        if not fits:
            larger = [kind for kind, (amount, _) in amounts.items() if amount > size]
            if len(larger) > 1:
                self.unowned[TIE] += hp
                return
            fits = larger
        if not fits:
            self.unknown.append(("no-dealer hit", hp))
            return
        if len(fits) > 1:
            seats = {tuple(amounts[kind][1]) for kind in fits}
            if len(seats) > 1 or any(len(s) > 1 or type(s[0]) is not int for s in seats):
                self.unowned[TIE] += hp
                return
        self._credit(fits[0], hp, amounts[fits[0]][1])

    def _enemy_turn_ended(self, i):
        k = bisect_left(self.sides, i)
        if k:
            side = self.sides[k - 1]
            played = self._next(self.plays, side)
            if (self.events[side].get("k") == "side1" and self.events[side]["a"].get("side") == "Enemy"
                    and (played is None or played > i)):
                return True
        follows = self._next(self.demise_marks, i)
        return follows is not None and self.events[follows].get("k") == "side1"

    def _loss(self, i, e, a):
        """HP that left a creature with no hit: Doom, Judgement, or a loss nothing explains."""
        cause, d = self.causes.get(fight_hp.ref(e)), a.get("d")
        if cause not in ("doom", "judgement", "unknown") or type(d) is not int or d >= 0:
            return
        hp, key = -d, _creature(a, a.get("c"))
        if cause == "doom":
            self._credit("doom", hp, self.stacks.get((key, DOOM)) or {UNSEEN: 1})
        elif cause == "judgement":
            play = self.play_of.get(a.get("action"))
            if play is None:
                at = self._next(self.plays, i)
                play = self.events[at]["a"] if at is not None else {}
            seat = self._seat(play.get("sourceSlot")) if play.get("card") == "CARD.JUDGEMENT" else None
            self._credit("judgement", hp, {seat if seat is not None else NO_APPLIER: 1})
        else:
            places = self.resolved.get(key, [])
            found = [j for j in places[bisect_left(places, i - FALLBACK_REACH):bisect_left(places, i)]
                     if j not in self.spent and self.events[j]["a"].get("hpLost") == hp
                     and self.events[j]["a"].get("damageId") not in self.hit_ids]
            if not found:
                # a loss that a hit on this creature explains is counted at the hit
                after, loss = self._next(self.hits.get(key, []), i), self._next(self.hps[key], i)
                if after is None or (loss is not None and loss < after):
                    self.unknown.append(("hp loss", hp))
                return
            self.spent.add(found[-1])
            seats = {self._dealer(self.events[j]["a"]) for j in found}
            owner = next(iter(seats)) if len(seats) == 1 else TIE
            self._credit("other", hp, {NO_APPLIER if owner is None else owner: 1})

    def whole(self):
        """Each seat's whole HP: the fight's total rounded down, then by the largest remainders."""
        out = [math.floor(x) for x in self.owned]
        order = sorted(range(self.party), key=lambda s: (out[s] - self.owned[s], s))
        for s in order[:math.floor(sum(self.owned)) - sum(out)]:
            out[s] += 1
        return out


# What the game itself credits, and where the site differs on purpose: docs/game-data.md,
# "How the game credits damage and debuffs".
def rule_damage_owner(run):
    """Every seat's damage in a multiplayer fight row is its own hits plus the damage with no dealer that it
    caused, and what nobody gets has a known reason."""
    rows = [r for r in run.pub.get("measured") or [] if r.get("damageBySlot") is not None]
    party = len(run.doc.get("players") or [])
    if not rows or party < 2 or run.log is None:
        return 0, []
    needed = int(os.environ.get("CHECK_OWNER_PARSER") or OWNER_PARSER)
    if type(run.parser) is not int or run.parser < needed:
        raise NotJudged(f"profile parsed before version {needed}")
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    logged = defaultdict(list)  # encounter: each fight's events up to its fight1
    current = None
    for e in kept_events(run.log["events_raw"]):
        if e.get("k") == "fight0":
            current = [e]
            logged[(e.get("a") or {}).get("enc")].append(current)
        elif current is not None:
            current.append(e)
            if e.get("k") == "fight1":
                current = None
    on = _floors_by_encounter(run.timeline)
    by_floor = {floor: enc for enc, floors in on.items() for floor in floors}
    bad, unjudged, checked = [], [], 0
    for row in rows:
        floor, shown, removed = row.get("floor"), row["damageBySlot"], row.get("removed")
        enc = by_floor.get(floor)
        fights = logged.get(enc) if enc is not None else None
        if not fights:
            unjudged.append("the row's fight cannot be found in the log")
            continue
        if len(fights) == len(on[enc]):
            fights = [fights[on[enc].index(floor)]]
        checked += 1
        judged = [_judge_owners(f"measured floor {floor} {enc}", shown, removed,
                                _Owners(f, party, run.concoct_skulls(floor))) for f in fights]
        found, walk = min(judged, key=lambda j: len(j[0]))
        bad += found
        run.tally[OWNER, "owned directly"] += walk.direct
        for kind, hp in walk.sources.items():
            run.tally[OWNER, f"owned by {kind}"] += hp
        for why, hp in walk.unowned.items():
            run.tally[OWNER, f"unowned, {why}"] += hp
    return checked, bad, unjudged


def _judge_owners(field, shown, removed, walk):
    expected, bad = walk.whole(), []
    if not isinstance(shown, list) or len(shown) != walk.party or any(type(x) is not int for x in shown):
        return [(f"{field} damageBySlot", shown, expected)], walk
    for seat, (got, want) in enumerate(zip(shown, expected)):
        if got < 0:
            bad.append((f"{field} seat {seat} negative", got, want))
        elif got != want:
            bad.append((f"{field} seat {seat}", got, want))
    if type(removed) is int:
        if sum(shown) > removed:
            bad.append((f"{field} more than removed", sum(shown), f"at most {removed}"))
        left = removed - sum(walk.owned) - sum(walk.unowned.values())
        for kind, hp in walk.unknown:
            bad.append((f"{field} unowned {kind}", hp, "a known reason"))
        left -= sum(hp for _, hp in walk.unknown)
        if left > 0:
            bad.append((f"{field} unowned hp loss with no hit", float(left), "a known reason"))
    else:
        bad.append((f"{field} removed", removed, "a number"))
    return bad, walk


# -- Peak damage --------------------------------------------------------------
# peak_damage works out from the log the most damage one of the uploader's turns did and what it was made of:
# own hits and pet hits (HP + Block + overkill), and the HP removed by damage no dealer is named for (in a solo
# run all of it; in multiplayer the uploader's share, by _Owners). It keeps its own turn numbers: a turn lasts
# until the next one's first event, so damage at the end of the enemies' turn stays with the turn that ended.
# A fight with a sign of an undone turn is judged only as far as the fights without one bound it. In a solo run
# the HP of each clean fight must also equal the fight row's `removed`. The peak's dealt and overkill and the
# run's records.overkillTotal (own and pet) are counted the same way. Which losses were Doom is read from the
# log's own `doom` events (the game names who Doom killed), not from fight_hp.py. No other loss has a record of
# its own: what counts as a loss at all, and Judgement and unexplained losses, come from fight_hp.read(), the
# reading records.py uses, so a mistake there passes this rule. It judges profiles at PEAK_PARSER or later
# (CHECK_PEAK_PARSER overrides it for a trial).

PEAK_PARSER = 36
PEAK_PARTS = ("own", "pet", "doom", "poison", "other")  # also the order that breaks a tie of remainders
NO_HP_LOSS = "hits the log shows no HP loss for"
PEAK_UNDONE = "the peak turn is in a fight with an undone turn"


class _PeakOwners(_Owners):
    """_Owners, also keeping each no-dealer loss's split: {event index: (HP per seat, source)}."""

    def __init__(self, events, party, skulls=None):
        self.split, self.source = {}, "other"
        super().__init__(events, party, skulls)

    def _credit(self, source, hp, shares):
        self.source = source
        super()._credit(source, hp, shares)

    def _keep(self, i, walk):
        before, self.source = list(self.owned), "other"
        walk()
        self.split[i] = [after - was for after, was in zip(self.owned, before)], self.source

    def _hit(self, i, e, a):
        if (a.get("t") != "P" and not a.get("by") and self._dealer(a) is None and _count(a.get("unb"))
                and self.causes.get(fight_hp.ref(e)) in fight_hp.COUNTED):
            self._keep(i, lambda: self._no_dealer(i, a, a["unb"]))

    def _loss(self, i, e, a):
        self._keep(i, lambda: super(_PeakOwners, self)._loss(i, e, a))


def _peak_fight(events, seat, party, skulls=None):
    """One fight's ({turn: {part: damage}}, {turn: damage nobody can be named for}, enemy HP removed,
    HP of the counted hits that show no HP loss, {turn: overkill in own and pet hits}, whether a pet hit with
    overkill has no owner)."""
    closed = next((k + 1 for k, e in enumerate(events) if e.get("k") == "fight1"), len(events))
    walk = _PeakOwners(events[:closed], party, skulls)
    waiting, receipt_only = defaultdict(list), {}
    silent = 0
    emptied, doomed = {}, set()  # losses to 0 HP with no hit yet: {index: name}; those a `doom` event names
    for i, e in enumerate(events[:closed]):
        a = e.get("a") or {}
        if e.get("k") == "hp" and a.get("c") != "P" and whole(a.get("d")) < 0:
            waiting[_creature(a, a.get("c")), -a["d"]].append(i)
            if walk.causes.get(fight_hp.ref(e)) == "hit":
                receipt_only[i] = -a["d"]
            if a.get("hp") == 0:
                emptied[i] = a.get("c")
        elif e.get("k") == "doom":
            for name in a["c"] if type(a.get("c")) is list else []:
                last = max((k for k, who in emptied.items() if who == name), default=None)
                if last is not None:
                    del emptied[last]
                    doomed.add(last)
        elif e.get("k") == "hit" and a.get("t") != "P" and _count(a.get("unb")):
            found = waiting.get((_creature(a, a.get("t")), a["unb"]))
            if found:
                k = found.pop()
                receipt_only.pop(k, None)
                emptied.pop(k, None)
            elif walk.causes.get(fight_hp.ref(e)) in fight_hp.COUNTED:
                silent += a["unb"]
    turns, doubt, removed, turn = defaultdict(Counter), Counter(), 0, 1
    over, unowned_over = Counter(), False
    seen, ended = 1, False  # the highest turn number so far, and whether the enemies have ended their turn since
    for i, e in enumerate(events):
        a, k = e.get("a") or {}, e.get("k")
        mine = (a.get("sourceSlot", a.get("targetSlot")) or 0) == seat
        number = None
        if k in ("turn0", "erese", "extra") and (a.get("targetSlot") or 0) == seat:
            number = a.get("turn")
        elif k == "side0" and a.get("side") != "Enemy":
            # in multiplayer the table's number is not the player's: count on from the turns seen
            number = (a.get("turn") or e.get("t")) if party == 1 else seen + 1 if ended else None
        elif k in ("play1", "draw1", "energy+") and mine:
            number = a.get("playerTurn")
        if k == "side1" and a.get("side") == "Enemy":
            ended = True
        if type(number) is int and number > 0 and i < closed:
            turn, seen, ended = number, max(seen, number), False
        cause = walk.causes.get(fight_hp.ref(e))
        if k == "hit" and a.get("t") != "P":
            if cause is not None and cause not in fight_hp.COUNTED:
                continue
            by, hp = a.get("by"), whole(a.get("unb"))
            removed += hp if cause else 0
            dealer = a.get("sourceSlot")
            dealer = a.get("petOwnerSlot") if dealer is None else dealer
            if by:
                amount = whole(a.get("total")) + whole(a.get("ovk"))
                if by == "P":
                    if party == 1 or (a.get("sourceSlot", a.get("targetSlot")) or 0) == seat:
                        turns[turn]["own"] += amount
                        over[turn] += whole(a.get("ovk"))
                elif party == 1 or dealer == seat:
                    turns[turn]["pet"] += amount
                    over[turn] += whole(a.get("ovk"))
                elif dealer is None:
                    doubt[turn] += amount
                    unowned_over = unowned_over or whole(a.get("ovk")) > 0
            elif cause and hp > 0:
                shares, source = walk.split.get(i, (None, "other"))
                got = (hp if party == 1 or dealer == seat else 0) if dealer is not None or party == 1 \
                    else shares[seat] if shares else 0
                if got:
                    turns[turn]["poison" if source == "poison" else "other"] += got
                if party > 1 and dealer is None:
                    doubt[turn] += hp - sum(shares or [])
        elif k == "hp" and a.get("c") != "P" and whole(a.get("d")) < 0:
            doom = i in doomed and cause not in ("ally", "dead", "undone")
            if not (doom or cause in ("doom", "judgement", "unknown") or i in receipt_only):
                continue
            hp = -a["d"]
            removed += hp
            shares, _ = walk.split.get(i, (None, None))
            got = hp if party == 1 else shares[seat] if shares else 0
            if got:
                turns[turn]["doom" if doom else "other"] += got
            if party > 1:
                doubt[turn] += hp - sum(shares or [])
    return turns, doubt, removed, silent, over, unowned_over


def _peak_value(parts):
    """(n, parts) as published: the turn rounded once, half up, then shared by the largest remainders."""
    exact = {name: Fraction(parts.get(name, 0)) for name in PEAK_PARTS}
    n = math.floor(sum(exact.values()) + Fraction(1, 2))
    out = {name: math.floor(v) for name, v in exact.items()}
    for name in sorted(PEAK_PARTS, key=lambda p: (out[p] - exact[p], PEAK_PARTS.index(p)))[:n - sum(out.values())]:
        out[name] += 1
    return n, {name: v for name, v in out.items() if v}


def rule_peak_damage(run):
    """records.damageInTurn is the most damage one turn of the uploader did, with the parts it was made of, or
    nothing when damage nobody can be named for could have made another turn or size; records.overkillTotal is
    the overkill of the uploader's own and pet hits."""
    if run.log is None:
        return 0, []
    why = run.peak_unjudged() or run.log["unjudged"]
    if why:
        raise NotJudged(why)
    party = max(len(run.doc.get("players") or []), 1)
    from number_checks import mod_log
    lacks = mod_log.fights_the_file_lacks(run)
    if lacks is None:
        raise NotJudged("the log replays a fight and the run file cannot say which telling it holds")
    logged = [fight for fight in run.peaks() if fight[0] not in lacks]
    by_floor = {e["floor"] + 1: e.get("fight") or e.get("enc") for e in run.timeline
                if type(e.get("floor")) is int and e.get("turns")}
    rows = {r.get("floor"): r for r in run.pub.get("measured") or []}
    clean, unclear, hp_of, dirty = {}, Counter(), {}, set()
    overs, over_clean, over_dirty = {}, 0, 0
    unowned_over = False  # then records.py cannot say whose it was, and publishes no total
    for f, enc, events, undone, turns, doubt, removed, silent, over, unowned in logged:
        unowned_over = unowned_over or unowned
        if undone:
            dirty.add(f)
            over_dirty += sum(over.values())
            continue
        over_clean += sum(over.values())
        overs.update({(f, turn): hp for turn, hp in over.items()})
        for turn, parts in turns.items():
            clean[f, turn] = _peak_value(parts)
        for turn, hp in doubt.items():
            if hp > 0:
                total = sum(turns.get(turn, {}).values()) + hp
                unclear[f, turn] = math.floor(total + Fraction(1, 2))
        hp_of[f] = enc, removed, silent
    bad = []
    if party == 1:
        for floor_number, enc in by_floor.items():
            floors = sorted(n for n, name in by_floor.items() if name == enc)
            fights = [f for f, name, *_ in logged if name == enc]
            row = rows.get(floor_number) or {}
            if len(fights) != len(floors) or type(row.get("removed")) is not int:
                continue
            f = fights[floors.index(floor_number)]
            if f in hp_of and hp_of[f][1] != row["removed"]:
                tail = f", {NO_HP_LOSS}" if hp_of[f][1] - row["removed"] == hp_of[f][2] else ""
                bad.append((f"measured floor {floor_number} removed{tail}", row["removed"], hp_of[f][1]))
    records = run.pub.get("records")
    record = (records or {}).get("damageInTurn")
    best = max((n for n, _ in clean.values()), default=None)
    doubt = max(unclear.values(), default=0)
    if not records:
        if best is None:
            if dirty:
                raise NotJudged(PEAK_UNDONE)
            return (1, bad) if bad else (0, [])
        return 1, bad + [("records", None, f"a peak of at least {best}")]
    has_ovk = any(e.get("k") == "hit" and "ovk" in (e.get("a") or {}) for _, _, events, *_ in logged for e in events)
    total = records.get("overkillTotal")
    if has_ovk:
        # an undone fight's log holds both versions: its overkill only widens what the total may be
        if total is None:
            if not over_dirty and not unowned_over:
                bad.append(("records.overkillTotal", None, over_clean))
        elif not over_clean <= total <= over_clean + over_dirty:
            want = over_clean if not over_dirty else f"{over_clean} to {over_clean + over_dirty}"
            bad.append(("records.overkillTotal", total, want))
    elif total is not None:
        bad.append(("records.overkillTotal", total, None))
    if record is None:
        if best is None and not doubt:
            if dirty and not bad:
                raise NotJudged(PEAK_UNDONE)
            return (1, bad) if bad else (0, [])
        if doubt <= (best or 0):
            if dirty:
                if bad:  # what was already found wrong stays found
                    return 1, bad
                raise NotJudged(PEAK_UNDONE)
            bad.append(("records.damageInTurn.n", None, best))
        return 1, bad
    n, parts, at = record.get("n"), record.get("parts"), (record.get("fight"), record.get("turn"))
    if type(parts) is not dict or sum(parts.values()) != n:
        bad.append(("records.damageInTurn.parts add up", parts, n))
    if "dealt" in record and record["dealt"] + record.get("overkill", 0) != n:
        bad.append(("records.damageInTurn.dealt + overkill", record["dealt"] + record.get("overkill", 0), n))
    if doubt > n:
        bad.append(("records.damageInTurn.n", n, f"not recorded: unowned damage reaches {doubt}"))
    if at[0] in dirty:
        if best is not None and n < best:
            bad.append(("records.damageInTurn.n", n, f"at least {best}"))
        return (1, bad) if bad else (0, [], [PEAK_UNDONE])
    if n != best:  # a clean fight's peak must be the best of the clean fights
        bad.append(("records.damageInTurn.n", n, best))
    elif clean.get(at, (None,))[0] != n:
        ties = [list(key) for key, (value, _) in clean.items() if value == n]
        bad.append(("records.damageInTurn.turn", list(at), ties))
    elif clean[at][1] != parts:
        bad.append(("records.damageInTurn.parts", parts, clean[at][1]))
    else:
        over = overs.get(at, 0)
        split = (record.get("dealt"), record.get("overkill"))
        want = (n - over, over) if has_ovk else (None, None)
        if split != want:
            bad.append(("records.damageInTurn.dealt, overkill", list(split), list(want)))
    return 1, bad


def rule_log_coverage(run):
    """The page's note about missing fights is right: it is there when the log lacks a fight or one
    was cut off."""
    if not run.pub.get("records"):
        return 0, []
    if run.log is None:
        raise NotJudged("no event log to compare with")
    return 1, _coverage(run, run.log)


def rule_fight_missing(run):
    """A finished fight with a turn in the log, on a floor the run file has, is a row on that floor or has a
    stated reason: the floor is listed unsettled, or the mod says the fight's log has holes. The floor is the
    fight's own when the log holds as many fights of the encounter as the run file has floors of it; otherwise
    only the number of rows can be compared."""
    if run.events is None:
        raise NotJudged("no event log to compare with")
    page = mod_log.page_run(run)  # the log the page was read from
    mod = run.doc.get("slay_my_stats_mod")
    holes = unreliable(page.raw_log, mod.get("logHealth") if isinstance(mod, dict) else None)
    met, start, turns = defaultdict(list), None, False  # encounter: per fight, [finished, owes a row]
    for e in page.events:
        if e.get("k") == "fight0":
            start, turns = e, False
            mine = [False, False]
            met[(e.get("a") or {}).get("enc")].append(mine)
        elif e.get("k") == "turn0":
            turns = True
        elif e.get("k") == "fight1" and start is not None:
            mine[:] = True, turns and start.get("q") not in holes  # no turn played: the site has no row
            start = None
    floors = defaultdict(list)
    for n in range(1, len(run.nodes) + 1):
        floors[mod_log.floor_encounter(run, n)].append(n)
    rows = {row.get("floor") for row in run.pub.get("measured") or []}
    reasons = rows | set(run.pub.get("logUnsettled") or [])
    bad, checked = [], 0
    for enc, fights in met.items():
        on = floors.get(enc) if enc is not None else None
        if not on or not any(done for done, _ in fights):
            continue
        checked += 1
        owed = sum(owes for _, owes in fights)
        if len(fights) == len(on):
            missing = [n for n, (_, owes) in zip(on, fights) if owes and n not in reasons]
        elif sum(n in reasons for n in on) < min(len(on), owed):
            missing = [n for n in on if n not in reasons]
        else:
            missing = []
        if missing:
            bad.append((f"measured floor {', '.join(map(str, missing))} {enc}", "no row and no reason",
                        f"{owed} finished fight(s) in the log"))
    return int(checked > 0), bad


# -- Damage leader ------------------------------------------------------------
# The game's Damage Leader badge is a second witness of who hit hardest (Models/Badges/DamageLeader.cs): the
# first player with the most ExtraFields.DamageDealt, the unblocked HP its own hits took off enemies
# (CreatureCmd.cs: no pet, Poison, Doom or other damage without a player dealing it), from 5 map points in
# Act 1 on.

DAMAGE_LEADER, LEADER_POINTS = "DAMAGE_LEADER", 5


def rule_damage_leader(run):
    """The uploader of a multiplayer run has the Damage Leader badge exactly when the log says they hit
    hardest. Judged only where the log holds every fight of the run file."""
    party, badges = len(run.doc.get("players") or []), run.pub.get("badges")
    if party < 2 or badges is None:
        return 0, []
    me = run.pub.get("partySlot")
    if type(me) is not int:
        raise NotJudged("the record names no seat for the uploader")
    if run.log is None:
        raise NotJudged("no event log to compare with")
    if run.log["unjudged"]:
        raise NotJudged(run.log["unjudged"])
    if _lacks_fight(run, run.log) or run.log["cut"]:
        raise NotJudged("the log does not hold every fight of the run")
    done = run.log["dealt"]  # log_facts, per fight
    if done is None:
        raise NotJudged("a player's hit in the log has no seat")
    if not done:
        raise NotJudged("the log holds no fight")
    totals = [sum(seat) for seat in zip(*(hits for hits, _ in done))]
    leader = totals.index(max(totals))
    last, closed = done[-1]
    if not closed:
        # the game may have saved the run before this fight or after it
        earlier = [total - own for total, own in zip(totals, last)]
        if earlier.index(max(earlier)) != leader:
            raise NotJudged("the unfinished last fight decides who leads")
    acts = run.doc.get("map_point_history") or [[]]
    expected = leader == me and len(acts[0]) >= LEADER_POINTS
    published = any(b.get("id") == DAMAGE_LEADER for b in badges)
    return 1, [] if published == expected else [(f"badges {DAMAGE_LEADER}", published, expected)]


def _grouped(doc, name, ids):
    out = defaultdict(list)
    for e in _mod_list(doc, name):
        out[tuple(e.get(k) for k in ids)].append(e)
    return out


def _published_rows(name, entries):
    """How many rows the site makes of one id's logged entries: a shop visit is one row per screen asked on
    that offered a card, at least one (run._merge_shop_repeats); the rest are counted as logged."""
    if not entries or name != "help" or entries[0].get("kind") != "shop":
        return len(entries)
    offers = lambda e: any(re.fullmatch(r"CARD\.[A-Z0-9_]{1,60}", str(o.get("id") if isinstance(o, dict) else o))
                           for o in (e.get("options") if isinstance(e.get("options"), list) else []))
    return max(1, sum(e.get("asked") is not False and offers(e) for e in entries))


def _mod_list(doc, key):
    mod = doc.get("slay_my_stats_mod")
    listed = mod.get(key) if isinstance(mod, dict) else None
    return [x for x in listed if isinstance(x, dict)] if isinstance(listed, list) else []


def _gives_help(doc):
    return any(type(e.get("floor")) is int and 0 <= e["floor"] <= 200 and isinstance(e.get("kind"), str)
               and isinstance(e.get("options"), list) and e["options"] for e in _mod_list(doc, "help"))


def _gives_map(doc):
    return any(all(type(m.get(k)) is int for k in ("act", "width", "height")) and m.get("points")
               for m in _mod_list(doc, "maps"))


def _finished_fight(log):
    """Whether a log holds a fight from its start through a turn to its end."""
    state = 0
    for e in kept_events(log):
        kind = e.get("k")
        if kind == "fight0":
            state = 1
        elif kind == "turn0" and state:
            state = 2
        elif kind == "fight1" and state == 2:
            return True
    return False


def rule_copies_kept(run):
    """A poorer copy of a run removed nothing: what a copy with the same floors gives is on the page."""
    copies = run.same_play_copies()  # judged on every run: one owed nothing passes
    same = lambda doc: doc in copies and not why_unpublishable(doc)
    bad = [(field, "none", "a copy of this run lists them")
           for field, gives in (("help", _gives_help), ("maps", _gives_map))
           if not run.pub.get(field) and any(gives(d) for d in copies if same(d))]
    if not any(run.pub.get(k) for k in ("measured", "records", "logCut", "logUnsettled")) \
            and any(same(doc) and _finished_fight(packed.unpack()) for doc, packed in run.uploaded):
        bad.append(("measured, records, logCut", "none", "a log of this run has a finished fight"))
    return 1, bad


def abandoned_no_badges(run, field, published, expected):
    """An abandoned run is saved with no badges (RunHistoryUtilities.GetBadgesForPlayer)."""
    return published is False and bool(run.doc.get("was_abandoned"))


def blitz_no_badges(run, field, published, expected):
    """A Blitz run has no badges (ScoreUtility.GetBadges)."""
    return published is False and run.doc.get("game_mode") == "blitz"


def _relic_rows(run):
    """{floor: [(relic, row)]} of the page's relicsOffered."""
    if type(run.parser) is not int:
        raise NotJudged("no profile summary says which parser read the run")
    if run.parser < VOID_PARSER:
        raise NotJudged(f"parsed before v{VOID_PARSER}: the record has no void rows")
    out = defaultdict(list)
    for relic, rows in (run.pub.get("relicsOffered") or {}).items():
        for row in rows:
            out[row.get("floor")].append((relic, row))
    return out


def _row_state(row):
    """picked, granted, skipped or "void <why>"; a combination the page may not hold is spelled out."""
    picked, granted, void = row.get("picked"), row.get("granted"), row.get("void")
    if void:
        known = ("gold", "price_unknown", "vote")
        return f"void {void}" if not picked and not granted and void in known else f"bad: {row}"
    if granted:
        return "granted" if picked else "bad: granted and not picked"
    return "picked" if picked else "skipped"


def _obtained(run, n):
    return Counter(ids(_picked(run.stats[n], "relic_choices"), "choice"))


def rule_relics_obtained(run):
    """Each relic the run file says was obtained on a floor is one picked row (bought, chosen or
    granted), and there is no picked row for any other."""
    rows = _relic_rows(run)
    got, bad = Counter(), []
    for floor, found in rows.items():
        for relic, row in found:
            state = _row_state(row)
            if state.startswith("bad") or type(floor) is not int or not 0 <= floor < len(run.nodes):
                bad.append((f"floor {floor} {relic} row", state, "a floor of the run and one known kind of row"))
            elif row.get("picked"):
                got[floor, relic] += 1
    want = Counter({(n, relic): count for n in range(len(run.nodes)) for relic, count in _obtained(run, n).items()})
    for floor, relic in sorted(set(got) | set(want)):
        bad += differs(f"floor {floor} {relic} picked rows", got[floor, relic], want[floor, relic])
    return int(bool(rows or want or bad)), bad


def _is_room(node, kind):
    return any(r.get("room_type") == kind for r in node.get("rooms") or [] if isinstance(r, dict))


_rarity_before = None  # (rarityBeforeBuild, rarityBefore) of relic_prices.json, read once


def rarity_before():
    """(version, {relic: rarity}): the relics whose rarity was another one on builds older than the version
    (patch notes v0.101.0)."""
    global _rarity_before
    if _rarity_before is None:
        path = ROOT / "relic_prices.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        _rarity_before = (version_tuple(data.get("rarityBeforeBuild")), data.get("rarityBefore", {}))
    return _rarity_before


def _rarity(run, relic):
    """The relic's rarity on the run's build."""
    version = version_tuple(run.doc.get("build_id"))
    boundary, moved = rarity_before()
    old = moved.get(relic) if version and boundary and version < boundary else None
    return old or run.game.relic_rarity.get(relic)


def _price(run, relic, roll, held):
    """The shop's price at one end of its roll, or None for a relic with no known list price."""
    base = RELIC_PRICES.get(_rarity(run, relic))
    version = version_tuple(run.doc.get("build_id"))
    if base is None or not version:
        return None
    cost = round((base + (25 if version < (0, 100, 0) else 0)) * roll)
    for discount, factor in DISCOUNTS.items():
        if discount in held:
            cost *= factor
    return int(cost + 1e-9)


def _unproven(s, gold_before, maw, held):
    """Why a shop visit can carry no verdict at all, or None: Lord's Parasol left nothing for sale, its gold does
    not add up from the floor before, or less was gained than the relics held on entering pay. gold_before is None
    on the first floor. maw is whether Maw Bank paid on walking in."""
    if held[PARASOL] > 0:
        return "Lord's Parasol shop"
    have, gained = number(s.get("current_gold")), number(s.get("gold_gained")) or 0
    if have is None:
        return "no record of the gold"
    out = sum(number(s.get(k)) or 0 for k in ("gold_spent", "gold_lost", "gold_stolen"))
    if gold_before is not None and gold_before + gained - out != have:
        return "gold that does not add up"
    times = 0 if held["RELIC.ECTOPLASM"] > 0 else 1.25 if held["RELIC.BOWLER_HAT"] > 0 else 1
    pays = int(MAW_GOLD * times) if maw else 0
    if held["RELIC.LUCKY_FYSH"] > 0:
        pays += _fysh(held) * len(s.get("cards_gained") or [])
    return "less gold gained than the relics held pay" if gained < pays else None


def rule_relics_afford(run):
    """Shops, on raw facts only: each relic left unpicked on the shelf is one unpicked row and there are
    no others, what counts as bought was paid for, a relic the player could not have paid for is not
    offered or void "price_unknown", one they certainly could is not void, and every game relic on a shelf
    has a price. A shelf relic of a visit that proves nothing (_unproven), or of another mod with no price, is
    void "price_unknown"; on a visit the mod's shop log covers, the log's verdict stands (rule_shop_log)."""
    rows = _relic_rows(run)
    checked, bad, unjudged = 0, [], []
    held, before, maw_spent = Counter(), None, False  # relics held and gold on entering the floor
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        entering, gold_before = +held, before
        held.update(_obtained(run, n))
        held.subtract(s.get("relics_removed") or [])
        before = number(s.get("current_gold"))
        maw = entering["RELIC.MAW_BANK"] > 0 and not maw_spent
        if ((_is_room(node, "shop") or any(
                r.get("model_id") == "EVENT.FAKE_MERCHANT" for r in node.get("rooms") or []))
                and held["RELIC.MAW_BANK"] > 0 and (number(s.get("gold_spent")) or 0) > 0):
            maw_spent = True
        if not _is_room(node, "shop"):
            continue
        left = Counter(c["choice"] for c in s.get("relic_choices") or [] if c.get("choice") and not c.get("was_picked"))
        if not (left or rows.get(n)):
            continue
        checked += 1
        unpicked = Counter(relic for relic, row in rows.get(n, []) if not row.get("picked"))
        for relic in sorted(set(left) | set(unpicked)):
            bad += differs(f"floor {n} shop {relic} unpicked rows", unpicked[relic], left[relic])
        gained, spent, after = number(s.get("gold_gained")) or 0, number(s.get("gold_spent")) or 0, \
            number(s.get("current_gold"))
        free = run.doc.get("game_mode") == "blitz" or PARASOL in entering
        logged = n in _logged(run)[0]
        unproven = None if logged else _unproven(s, gold_before, maw, entering)
        if n:
            gold = None if gold_before is None else gold_before + gained
        else:
            gold = None if after is None else after + spent + (number(s.get("gold_lost")) or 0)
        bought = s.get("bought_relics")  # not written by every build
        paid, said = spent, "gold_spent"
        if gold is not None and after is not None and gold - after > spent:
            # some co-op saves book a purchase as gold_lost, not gold_spent: the gold still fell
            paid, said = gold - after, "gold fell by"
        discounted = entering | Counter(x for x in _obtained(run, n) if x in DISCOUNTS)
        def unpriced(at, state, relic, what):
            # only another mod's relic may lack a price: a game relic on a shelf must have one
            game = run.game.relic_rarity
            if version_tuple(run.doc.get("build_id")) and game and (relic in game or relic in run.game.known):
                bad.append((f"{at} game relic with no price", state, "a price for every game relic on a shelf"))
            else:
                unjudged.append(f"{what} with no known price")

        for relic, row in rows[n]:
            state, at = _row_state(row), f"floor {n} shop {relic}"
            low, high = _price(run, relic, 0.85, discounted), _price(run, relic, 1.15, entering)
            shown = state in ("skipped", "void gold")
            if state == "void vote":
                bad.append((at, state, "no vote in a shop"))
            elif unproven and (shown or state == "void price_unknown"):
                if shown:
                    bad.append((f"{at} verdict shown ({unproven})", state, "void price_unknown"))
            elif logged and PARASOL in entering and (shown or state == "void price_unknown"):
                pass  # the shop log says what was left (rule_shop_log)
            elif free:
                if state in ("picked", "skipped", "void price_unknown"):
                    bad.append((f"{at} (Blitz or Lord's Parasol shop)", state, "granted or void gold"))
            elif state == "granted":
                if bought is not None and relic in bought:
                    bad.append((f"{at} (in bought_relics)", state, "picked"))
            elif state == "picked":
                if bought and relic not in bought:
                    bad.append((f"{at} (not in bought_relics)", state, "a relic the node says was bought"))
                if not paid > 0:
                    bad.append((f"{at} bought with no gold paid", spent, "gold_spent over 0, or gold that fell"))
                elif low is not None and paid < low:
                    bad.append((f"{at} bought below the lowest price", f"{said} {paid}", f"at least {low}"))
                elif low is None:
                    unpriced(at, state, relic, "bought relic")
            elif low is None:
                game = run.game.relic_rarity
                if shown and not logged and game and relic not in game and relic not in run.game.known:
                    bad.append((f"{at} verdict on another mod's relic with no price", state, "void price_unknown"))
                else:
                    unpriced(at, state, relic, "shelf relic")
            elif state == "skipped":
                if gold is None:
                    unjudged.append("no record of the gold on entering the shop")
                elif gold < low:
                    bad.append((f"{at} offered under the lowest price", f"offered with {gold} gold",
                                f"void gold, lowest price {low}"))
            elif state in ("void gold", "void price_unknown"):
                if state == "void price_unknown" and gold is not None and gold < low:
                    bad.append((f"{at} price unknown under the lowest price", f"{state} with {gold} gold",
                                f"void gold, lowest price {low}"))
                elif after is None:
                    unjudged.append("no record of the gold on leaving the shop")
                else:
                    # Gold gained in the shop (a thrown Foul Potion, say) may have come after the choice, so
                    # only what was there without it proves the relic affordable. A Courier sale is judged on
                    # the gold taken out of the shop, less what Lucky Fysh paid for the cards bought.
                    if "RELIC.THE_COURIER" in entering and _obtained(run, n):
                        there = after  # Lucky Fysh paid in before each card was paid for
                    else:
                        there = after - gained
                    if there >= high:
                        bad.append((f"{at} void with the highest price covered",
                                    f"{state} with {after} gold left, {gained} gained",
                                    f"offered, highest price {high}"))
    return checked, bad, unjudged


def _exact_id(player, account):
    """The player's Steam ID as the game had it: the account, where the file's ID is it or its float64."""
    try:
        return int(account) if float(player["id"]) == float(int(account)) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _shop_walk(run, first_shelf=False):
    """Every shop of a run the price replay is attempted on, from raw records: the stream is walked here and
    a dict is yielded per shop. Stops where the number of draws taken is unknown. Nothing is yielded for
    Blitz, a gameplay mod, a build outside shop_prices_seed, a seed starting "old" (a save converted
    mid-run), or multiplayer or a missing player id before v0.107.1. With first_shelf, the visit the walk
    stops at for unknown restock draws is still yielded with its first shelf's draws, which are certain."""
    doc, seed = run.doc, run.doc.get("seed")
    version = shop_prices_seed.version_of(doc.get("build_id"))
    era = shop_prices_seed.era_of(version)
    players = doc.get("players") or []
    if (not era or doc.get("game_mode") == "blitz" or gameplay_mod(doc) or not any(_is_room(n, "shop") for n in run.nodes)
            or not isinstance(seed, str) or not seed or seed.startswith("old") or run.seat >= len(players)):
        return
    try:
        net_id = int(players[run.seat].get("id"))
    except (TypeError, ValueError, OverflowError):
        net_id = None
    if version < (0, 107, 1):
        if len(players) > 1:
            net_id = _exact_id(players[run.seat], run.account)
        if net_id is None:
            return
    stream = shop_prices_seed.shop_stream(era, seed, run.seat, net_id or 0)
    held, before, maw_spent = Counter(), None, False
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        entering, gold_before, maw = +held, before, maw_spent
        got = _obtained(run, n)
        held.update(got)
        held.subtract(s.get("relics_removed") or [])
        before = number(s.get("current_gold"))
        spent = number(s.get("gold_spent")) or 0
        if any(r.get("model_id") == "EVENT.FAKE_MERCHANT" for r in node.get("rooms") or []):
            for _ in range(shop_prices_seed.FAKE_DRAWS):
                next(stream)
        if not _is_room(node, "shop"):
            continue
        maw_spent = maw_spent or (held["RELIC.MAW_BANK"] > 0 and bool(spent > 0 or _lost_buys(
            run, {"n": n, "s": s, "got": got, "entering": entering, "version": version})))
        rolls = [next(stream) for _ in range(era[3])]
        courier = shop_prices_seed.COURIER in entering
        count, per_relic, other_draws = shop_prices_seed.restock_draws(s, version) if courier else (0, 0, [])
        if courier:
            unknown = shop_prices_seed.courier_draws_unknown(doc, s, set(entering), set(got))
            extra = 0 if unknown else count * per_relic + sum(other_draws)
            if unknown or extra > shop_prices_seed.MAX_RESTOCK_DRAWS:
                if first_shelf:
                    yield {"n": n, "rolls": rolls, "era": era, "version": version, "s": s, "entering": entering,
                           "courier": courier}
                elif unknown:
                    run.tally[REPLAY, "courier_unknown"] += 1
                return
            rolls += [next(stream) for _ in range(extra)]
        yield {"n": n, "s": s, "entering": entering, "got": got, "gold_before": gold_before, "spent": spent,
               "maw": entering["RELIC.MAW_BANK"] > 0 and not maw, "courier": courier, "count": count,
               "per_relic": per_relic, "other_draws": other_draws, "rolls": rolls, "era": era, "version": version}
        if courier and shop_prices_seed.cards_uncounted(s, entering, got):
            return  # how far the stream moved is unknown from here on


def _bases(version):
    return shop_prices_seed.OLD_BASES if version < shop_prices_seed.CHEAPER_FROM else shop_prices_seed.BASES


def _listed(s):
    return [x for x in s.get("bought_relics") or [] if isinstance(x, str)]


def _shelf(run, shop):
    """(rows, rarities) of the shelf: the relics left and, with The Courier held, the ones bought; None when
    that is not three slots with a known price."""
    listed = _listed(shop["s"])
    rows = [c for c in shop["s"].get("relic_choices") or [] if c.get("choice")]
    if shop["courier"]:
        rows = [c for c in rows if not c.get("was_picked") or c["choice"] in listed]
        fits = sum(not c.get("was_picked") for c in rows) == 3
    else:
        fits = len(rows) == 3
    rarity = [_rarity(run, c["choice"]) for c in rows]
    return (rows, rarity) if fits and all(r in _bases(shop["version"]) for r in rarity) else None


def _rolled(shop):
    """The rolled rarities of slots 1 and 2, or None before they were rolled."""
    if shop["version"] < shop_prices_seed.ROLLED_RARITIES_FROM:
        return None
    return [shop_prices_seed.rarity_roll(u) for u in shop["rolls"][:2]]


def _arranged(shop, rows, rarity):
    """The price of each row under every way the three rows can sit in the three slots: unbought rows keep
    shelf order, the third slot is the Shop relic, and a rolled slot holds its rarity, or one the game falls
    back to from an empty pool when nothing fits strictly."""
    rolled, order = _rolled(shop), ("Shop", "Common", "Uncommon", "Rare")

    def holds(slot, r, fallen):
        if slot == 2 or r == "Shop":
            return slot == 2 and r == "Shop"
        return not rolled or r == rolled[slot] or (fallen and order.index(r) > order.index(rolled[slot]))

    discount = 0.5 if shop_prices_seed.MEMBERSHIP in shop["entering"] else 1.0
    for fallen in (False, True):
        found = []
        for slots in itertools.permutations(range(3)):
            unbought = [x for x, c in zip(slots, rows) if not c.get("was_picked")]
            if unbought == sorted(unbought) and all(holds(x, r, fallen) for x, r in zip(slots, rarity)):
                found.append([shop_prices_seed.price(_bases(shop["version"])[r],
                                                     shop["rolls"][shop["era"][4] + x], discount)
                              for x, r in zip(slots, rarity)])
        if found:
            return found
    return []


def _places(shop, wanted, restocks):
    """{place: {rarity: price}} where a relic of a Courier visit can have come from: a first-shelf slot, or,
    with restocks, a position in the stream where a restock can start (never a Shop relic)."""
    rolls, era, rolled, bases = shop["rolls"], shop["era"], _rolled(shop), _bases(shop["version"])
    discount = (0.5 if shop_prices_seed.MEMBERSHIP in shop["entering"] else 1.0) * 0.8
    out = defaultdict(dict)
    for r in wanted:
        for slot in range(3):
            if (r == "Shop") == (slot == 2) and (not rolled or slot == 2 or rolled[slot] == r):
                out["slot", slot][r] = shop_prices_seed.price(bases[r], rolls[era[4] + slot], discount)
    if restocks:
        mixed = {0}
        for size in shop["other_draws"]:
            mixed |= {m + size for m in mixed}
        for start in {era[3] + i * shop["per_relic"] + m for i in range(shop["count"]) for m in mixed}:
            for r in set(wanted) - {"Shop"}:
                if not rolled:
                    out["start", start][r] = shop_prices_seed.price(bases[r], rolls[start], discount)
                elif shop_prices_seed.rarity_roll(rolls[start]) == r:
                    out["start", start][r] = shop_prices_seed.price(bases[r], rolls[start + 1], discount)
    return out


def _adds_up(places, wanted, spent):
    """Whether the wanted relics (rarities), each from its own place, can have cost exactly spent. The totals
    reachable with each set of relics still wanted are the bits of an int, so no product is built."""
    kinds = sorted(set(wanted))
    reach = {tuple(wanted.count(k) for k in kinds): 1}
    limit = (1 << (int(spent) + 1)) - 1
    for prices in places.values():
        more = dict(reach)
        for left, totals in reach.items():
            for i, kind in enumerate(kinds):
                if left[i] and kind in prices:
                    after = left[:i] + (left[i] - 1,) + left[i + 1:]
                    more[after] = more.get(after, 0) | (totals << prices[kind]) & limit
        reach = more
    return spent == int(spent) and bool(reach.get((0,) * len(kinds), 0) >> int(spent) & 1)


def _relics_only(shop, rows):
    """Whether the gold spent in a visit went on the bought relics and nothing else."""
    s, listed = shop["s"], _listed(shop["s"])
    return bool(listed and shop["spent"] > 0 and shop_prices_seed.MEMBERSHIP not in listed
                and not any(s.get(k) for k in ("bought_potions", "bought_colorless", "cards_gained", "cards_removed"))
                and Counter(listed) == Counter(c["choice"] for c in rows if c.get("was_picked")))


def rule_shop_replay(run):
    """Whether shop_prices_seed's prices fit the run file, counted for every shop a replay is attempted on,
    whatever run.py later keeps: the gold paid on visits that bought relics only, the rolled rarities of the
    shelf, and that no bought relic cost more than the player had. A purchase only uses a slot or restock
    position its rarity fits, and each explains one purchase. With The Courier held the rarities are compared
    when no relic was bought. Left out: what _shop_walk leaves out, visits that bought Membership Card, and
    visits of unknown Courier draws. The counts are judged per build in replay_findings; a run alone never
    fails."""
    run.tally[REPLAY, "price_unknown"] += sum(
        row.get("void") == "price_unknown" for rows in (run.pub.get("relicsOffered") or {}).values() for row in rows)
    build = run.doc.get("build_id")
    version = shop_prices_seed.version_of(build)
    shops = [n for n, node in enumerate(run.nodes) if _is_room(node, "shop")]
    if not version or not shops or run.doc.get("game_mode") == "blitz" or gameplay_mod(run.doc):
        return 0, []
    if version[:2] > shop_prices_seed.NEWEST:
        run.tally[REPLAY, build, "newer", False] += len(shops)
        return 1, []
    attempted = 0
    for shop in _shop_walk(run):
        s, listed = shop["s"], _listed(shop["s"])
        shelf = _shelf(run, shop)
        if shop_prices_seed.MEMBERSHIP in listed or not shelf:
            continue
        rows, rarity = shelf
        attempted += 1
        rolled = _rolled(shop)
        if rolled and not (shop["courier"] and listed):
            run.tally[REPLAY, build, "shelf", Counter(rolled + ["Shop"]) == Counter(rarity)] += 1
        if PARASOL in shop["entering"]:
            continue
        bought = [i for i, c in enumerate(rows) if c.get("was_picked") and c["choice"] in listed]
        if not bought:
            continue
        if shop["courier"]:
            wanted = [rarity[i] for i in bought]
            places = _places(shop, wanted, len(listed) > 1)
            cheapest = [min((p[r] for p in places.values() if r in p), default=None) for r in wanted]
        else:
            found = _arranged(shop, rows, rarity)
            cheapest = [min((f[i] for f in found), default=None) for i in bought]
        gold = None if shop["gold_before"] is None else shop["gold_before"] + (number(s.get("gold_gained")) or 0)
        for cost in cheapest:
            if gold is not None and cost is not None:
                run.tally[REPLAY, build, "within", cost <= gold] += 1
        if _relics_only(shop, rows) and len(listed) == len(bought):
            fits = (_adds_up(places, wanted, shop["spent"]) if shop["courier"]
                    else any(sum(f[i] for i in bought) == shop["spent"] for f in found))
            run.tally[REPLAY, build, "paid", fits] += 1
    return int(attempted > 0), []


def _copies(run, visit):
    """(fewest, most) deck entries one card bought in the visit makes: the Hoarder modifier adds two more copies
    (Models/Modifiers/Hoarder.cs), Bing Bong one more (Models/Relics/BingBong.cs). Bing Bong obtained in the visit
    copies only what came after it, so the two differ."""
    hoarder = any(m.get("id") == "MODIFIER.HOARDER" for m in run.doc.get("modifiers") or [] if isinstance(m, dict))
    fewest = 1 + 2 * hoarder + (shop_prices_seed.BING_BONG in visit["entering"])
    return fewest, fewest + (shop_prices_seed.BING_BONG in visit["got"]
                             and shop_prices_seed.BING_BONG not in visit["entering"])


def _fysh(held):
    """What Lucky Fysh pays per card added to the deck with these relics held."""
    if held["RELIC.LUCKY_FYSH"] <= 0 or held["RELIC.ECTOPLASM"] > 0:
        return 0
    return int(FYSH_GOLD * (1.25 if held["RELIC.BOWLER_HAT"] > 0 else 1))


def _arrival_gold(shop, copies, restock=True):
    """(least, most) gold that was certainly, and at most, there to buy with; None without the record. What
    is left was still for sale when the player left, so the gold left counts as held. With restock, a Courier
    visit that obtained a relic is judged on the gold left too, as the restock came later; an item no
    purchase can have replaced was there from the start."""
    s, start = shop["s"], shop["gold_before"]
    if start is None:
        return None
    gain = number(s.get("gold_gained")) or 0
    # Lucky Fysh pays only during the purchase that brings the cards, so net of that price: of one purchase's
    # payout for all its copies, no more than the cheapest price is certain to cancel. Only the fewest
    # purchases the cards gained can have been, each with the fewest copies, are counted
    member = 0.5 if shop_prices_seed.MEMBERSHIP in shop["got"] else 1.0
    fewest, most = copies
    purchases = -(-len(s.get("cards_gained") or []) // most)
    later = purchases * min(_fysh(shop["entering"]) * fewest, int(CHEAPEST_CARD * _discount(shop) * member))
    entry = min(12, gain) if shop["maw"] else 0  # Models/Relics/MawBank.cs pays on entering the room
    low, high = start + entry, start + gain - min(later, gain - entry)
    left = number(s.get("current_gold"))
    if restock and shop["courier"] and shop["got"]:
        if left is None:
            return None
        low = min(low, left)
    if left is not None:
        low, high = max(low, left), max(high, left)
    return low, high


def rule_shop_verdict(run):
    """A relic left on a shelf whose replayed price is one number, with the gold to judge it against certain,
    is "skipped" when the gold covered it and void "gold" when it did not. Slots and gold are worked out here.
    A relic-only payment that fits no arrangement ends the judging from that shop on. A relic whose verdict
    shop_afford's judgment cannot prove either way may also be void "price_unknown"."""
    checked, bad, rows_of = 0, [], None
    visits = None
    for shop in _shop_walk(run):
        shelf = _shelf(run, shop)
        if not shelf:
            continue
        rows, rarity = shelf
        found = None
        if not shop["courier"]:
            found = _arranged(shop, rows, rarity)
            if found and _relics_only(shop, rows) and PARASOL not in shop["entering"]:
                found = [f for f in found
                         if sum(x for x, c in zip(f, rows) if c.get("was_picked")) == shop["spent"]]
                if not found:
                    break
        if PARASOL in shop["entering"] or (shop["n"] not in _logged(run)[0]
                                           and _unproven(shop["s"], shop["gold_before"], shop["maw"], shop["entering"])):
            continue  # no verdict to require; rule_relics_afford fails a shown one
        left = [i for i, c in enumerate(rows) if not c.get("was_picked")]
        if not left:
            continue
        if rows_of is None:
            rows_of = _relic_rows(run)
        gold = _arrival_gold(shop, _copies(run, shop))
        for slot, i in enumerate(left):
            if found is not None:
                prices = {f[i] for f in found}
            else:  # the relic its own slot started with, or a restock
                r = rarity[i]
                prices = {p[r] for place, p in _places(shop, [r], True).items()
                          if r in p and (place[0] == "start" or place[1] == slot)}
            relic = rows[i]["choice"]
            cost = next(iter(prices)) if len(prices) == 1 else None
            if cost is None or gold is None or gold[0] < cost <= gold[1]:
                run.tally[VERDICT, "unsure"] += 1
                continue
            want = "skipped" if gold[0] >= cost else "void gold"
            states = [_row_state(row) for name, row in rows_of.get(shop["n"], [])
                      if name == relic and not row.get("picked")]
            if states == ["void price_unknown"]:
                if visits is None:
                    visits = {visit["n"]: (visit, split) for visit, split in _card_shops(run)}
                if shop["n"] in visits and not _verdict_provable(run, *visits[shop["n"]], "relic", relic):
                    run.tally[VERDICT, "unsure"] += 1
                    continue
            checked += 1
            run.tally[VERDICT, "rows"] += 1
            if states != [want]:
                run.tally[VERDICT, "failed"] += 1
                bad.append((f"floor {shop['n']} shop {relic} verdict", states, [want, f"price {cost}", f"gold {gold}"]))
    return int(checked > 0), bad


def _replay_counts(checked):
    """{build: {what: [matched, seen]}} of the replay's tallies."""
    out = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for key, n in checked.items():
        if isinstance(key, tuple) and key[0] == REPLAY and len(key) == 4:
            _, build, what, matched = key
            out[build][what][0] += n if matched else 0
            out[build][what][1] += n
    return out


def replay_findings(checked):
    """A failure for each build whose replay stopped matching, or that is newer than the price table knows."""
    found = []

    def fail(build, field, published, expected):
        found.append({"rule": "shop_replay", "run": "_builds", "ts": None, "version": build, "field": field,
                      "published": published, "expected": expected, "exception": None, "unjudged": None})

    for build, kinds in _replay_counts(checked).items():
        newer = kinds.get("newer", [0, 0])[1]
        if newer >= REPLAY_SAMPLES:
            fail(build, f"{build}: update shop_prices_seed.py", f"{newer} shop visits on a newer game version",
                 "a version shop_prices_seed.py covers")
        for what, label in REPLAY_KINDS:
            matched, seen = kinds.get(what, [0, 0])
            if seen >= REPLAY_SAMPLES and matched < REPLAY_SHARE * seen:
                fail(build, f"{build}: {label} (shop_prices_seed.py)", f"{matched} of {seen}",
                     f"at least {REPLAY_SHARE:.0%}")
    return found


def _replay_lines(checked):
    lines = []
    for build, kinds in sorted(_replay_counts(checked).items(), key=lambda kv: version_tuple(kv[0]) or ()):
        said = [f"{label} {m} of {n}" + (f" ({m / n:.1%})" if n >= REPLAY_SAMPLES else " (too few)")
                for what, label in REPLAY_KINDS for m, n in [kinds.get(what, [0, 0])] if n]
        if "newer" in kinds:
            said.append(f"{kinds['newer'][1]} shop visits newer than shop_prices_seed.py covers")
        lines.append(f"shop replay, {build}: " + ", ".join(said))
    return lines + [f"shop replay, published rows void price_unknown: {checked[REPLAY, 'price_unknown']}",
                    f"shop replay, Courier visits left out (draws unknown): {checked[REPLAY, 'courier_unknown']}",
                    f"shop verdict, relics left on a shelf: {checked[VERDICT, 'rows']} checked, "
                    f"{checked[VERDICT, 'failed']} failed, {checked[VERDICT, 'unsure']} not certain"]


# -- Shop cards ---------------------------------------------------------------

_older_cards = None  # {card: {"rarity" or "type": [(version it changed in, value before)]}}, read once


def older_cards():
    """Every older rarity and type, oldest boundary first: shop_prices.json "earlier" and the tables above."""
    global _older_cards
    if _older_cards is None:
        out = defaultdict(lambda: defaultdict(list))
        prices = json.loads((ROOT / "shop_prices.json").read_text(encoding="utf-8"))
        for card, entries in prices.get("earlier", {}).items():
            for entry in entries:
                for what in ("rarity", "type"):
                    if what in entry:
                        out[card][what].append((shop_prices_seed.version_of(entry["before"]), entry[what]))
        for what, table in (("rarity", OLDER_RARITY), ("type", OLDER_TYPE)):
            for card, entry in table.items():
                out[card][what].append(entry)
        _older_cards = {card: {what: sorted(v) for what, v in kinds.items()} for card, kinds in out.items()}
    return _older_cards


def card_facts(game, card, version):
    """(rarity, type) of a card on a version, the type of a colourless card being "Colourless"; None for a
    card the game data does not have. version None reads as the newest."""
    if card in RETIRED_CARDS:
        rarity, kind = RETIRED_CARDS[card]
    elif card in game.card_info:
        rarity, pool = game.card_info[card]
        kind = "Colourless" if pool == "colorless" else game.card_types.get(card)
    else:
        return None
    older = older_cards().get(card, {})
    if version:
        rarity = next((v for before, v in older.get("rarity", ()) if version < before), rarity)
        if kind != "Colourless":
            kind = next((v for before, v in older.get("type", ()) if version < before), kind)
    return rarity, kind


def _slots(facts):
    """The slots a card of these facts can sit in; none for a card no shop sells."""
    if not facts or facts[0] not in CARD_BASES:
        return ()
    rarity, kind = facts
    return COLOURLESS_SLOTS.get(rarity, ()) if kind == "Colourless" else TYPE_SLOTS.get(kind, ())


def _f32(x):
    return struct.unpack("f", struct.pack("f", x))[0]


_CARD_LOW, _CARD_HIGH = _f32(0.95), _f32(1.05)
_CARD_SPAN = _f32(_CARD_HIGH - _CARD_LOW)


def _list_price(facts):
    base = CARD_BASES[facts[0]]
    return round(_f32(base * _f32(COLOURLESS))) if facts[1] == "Colourless" else base


def card_price(rolls, version, slot, list_price, discount=1.0):
    """What a shop asks for the card in a slot, from the draws of its first shelf. One of the five class cards
    is on sale at half price; from v0.113.0 its price is rolled again."""
    if version >= (0, 113, 0):
        sale = slot == int(rolls[40] * 5)
        u = rolls[41] if sale else rolls[PRICE_DRAWS[slot]]
    else:
        on_sale = int(rolls[0] * 5)
        sale = slot == on_sale
        u = rolls[2 + 2 * slot + (slot >= on_sale)]
    asked = round(_f32(list_price * _f32(u * _CARD_SPAN + _CARD_LOW)))
    return int((asked // 2 if sale else asked) * discount + 1e-9)


def card_bounds(facts, discount=1.0, sale=True):
    """(lowest, highest) price a card can be asked at; a class card can be the one on sale unless said."""
    low, high = (round(_f32(_list_price(facts) * edge)) for edge in (_CARD_LOW, _CARD_HIGH))
    if sale and facts[1] != "Colourless":
        low //= 2
    return int(low * discount + 1e-9), int(high * discount + 1e-9)


def _card_nodes(run):
    """Every shop of a run that is not Blitz, with what the record says about the visit; "rolls" are the draws
    of its first shelf, or None where the stream cannot be replayed."""
    if run.doc.get("game_mode") == "blitz" or not any(_is_room(n, "shop") for n in run.nodes):
        return []
    version = shop_prices_seed.version_of(run.doc.get("build_id"))
    out, held, before, maw_spent = [], Counter(), None, False
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        entering, gold_before = +held, before
        got = _obtained(run, n)
        held.update(got)
        held.subtract(s.get("relics_removed") or [])
        before = number(s.get("current_gold"))
        shop = _is_room(node, "shop")
        fake = any(r.get("model_id") == "EVENT.FAKE_MERCHANT" for r in node.get("rooms") or [])
        maw = entering["RELIC.MAW_BANK"] > 0 and not maw_spent
        if (shop or fake) and held["RELIC.MAW_BANK"] > 0 and ((number(s.get("gold_spent")) or 0) > 0 or shop and _lost_buys(
                run, {"n": n, "s": s, "got": got, "entering": entering, "version": version})):
            maw_spent = True
        if shop:
            out.append({"n": n, "s": s, "entering": entering, "got": got, "gold_before": gold_before,
                        "maw": maw, "courier": shop_prices_seed.COURIER in entering, "version": version,
                        "rolls": None, "era": None})
    at = {v["n"]: v for v in out}
    for shop in _shop_walk(run, first_shelf=True):
        shelf = None if shop["courier"] or PARASOL in shop["entering"] else _shelf(run, shop)
        if shelf and _relics_only(shop, shelf[0]):
            found = _arranged(shop, *shelf)
            if found and not any(sum(x for x, c in zip(f, shelf[0]) if c.get("was_picked")) == shop["spent"]
                                 for f in found):
                break  # the relics paid for contradict the replay: nothing from here on can be trusted
        at[shop["n"]].update(rolls=shop["rolls"], era=shop["era"])
    return out


def _cards_only(visit):
    """Whether the gold a visit spent can only have gone on cards."""
    s = visit["s"]
    return (not visit["got"] and not any(s.get(k) for k in (
        "bought_relics", "bought_potions", "cards_removed", "gold_lost")))


def _arrangements(run, visit, shelf, bought):
    """Every way the cards left (in shelf order) and the cards bought can fill the seven slots: a slot per
    card, left cards first. With The Courier the shelf is all seven slots in order."""
    cards = shelf + bought
    options = [_slots(card_facts(run.game, c, visit["version"])) for c in cards]
    if visit["courier"]:
        fits = len(shelf) == CARD_SLOTS and all(i in options[i] for i in range(CARD_SLOTS))
        return [tuple(range(CARD_SLOTS))] if fits else []
    if len(cards) != CARD_SLOTS or not all(options):
        return []
    return [a for a in itertools.product(*options)
            if len(set(a)) == CARD_SLOTS and list(a[:len(shelf)]) == sorted(a[:len(shelf)])]


def _prices_of(run, visit, cards, slots, discount):
    return [card_price(visit["rolls"], visit["version"], slot,
                       _list_price(card_facts(run.game, c, visit["version"])), discount)
            for c, slot in zip(cards, slots)]


def _discount(visit):
    return ((0.5 if shop_prices_seed.MEMBERSHIP in visit["entering"] else 1.0)
            * (0.8 if visit["courier"] else 1.0))


def _dolly_price(run, visit):
    """The one price Dolly's Mirror can have been bought at here, or None when it is in doubt."""
    s = visit["s"]
    if (_listed(s) != ["RELIC.DOLLYS_MIRROR"] or visit["courier"] or not visit["rolls"]
            or any(s.get(k) for k in ("bought_potions", "cards_removed", "gold_lost"))):
        return None
    shelf = _shelf(run, visit)
    if not shelf:
        return None
    index = next((i for i, c in enumerate(shelf[0]) if c["choice"] == "RELIC.DOLLYS_MIRROR"), None)
    prices = set() if index is None else {f[index] for f in _arranged(visit, *shelf)}
    return prices.pop() if len(prices) == 1 else None


def _dolly_copy(stats):
    """The card Dolly's Mirror copied, or None when the run file does not say. A clone keeps the original's
    floor_added_to_deck and a card just bought is newer, so the lowest floor among the gains marks the copy."""
    marked = [(c["floor_added_to_deck"], c["id"]) for c in stats.get("cards_gained") or []
              if isinstance(c, dict) and c.get("id") and type(c.get("floor_added_to_deck")) is int]
    lowest = min((floor for floor, _ in marked), default=None)
    cards = {card for floor, card in marked if floor == lowest}
    return cards.pop() if len(cards) == 1 else None


@functools.lru_cache(maxsize=None)
def _potion_rarities():
    return json.loads((ROOT / "card_shop.json").read_text(encoding="utf-8"))["potions"]


def _lost_buys(run, visit):
    """The picked rows of a shop that the raw record proves were bought (a run file written on another
    player's PC books a purchase as a pick, its gold in gold_lost), else []. Worked out here, not by the
    site's parser, so a proven purchase published as Rewarded fails card_rows."""
    s, got, version = visit["s"], set(visit["got"]), visit["version"]
    held = set(visit["entering"]) | got
    picked = [(c.get("card") or {}).get("id") for c in s.get("card_choices") or [] if c.get("was_picked")]
    lost = number(s.get("gold_lost")) or 0
    if not picked or lost <= 0 or run.doc.get("game_mode") == "blitz":
        return []
    if (got & {"RELIC.ORRERY", "RELIC.DOLLYS_MIRROR"} or held & {PARASOL, "RELIC.BING_BONG"}
            or any(n == visit["n"] for n, *_ in _screens(run)) or Counter(picked) - Counter(ids(s.get("cards_gained")))):
        return []
    mod = run.doc.get("slay_my_stats_mod") or {}
    named = json.dumps([run.doc.get("players"), run.doc.get("map_point_history")])
    if (run.doc.get("modifiers") or any(m.get("affects_gameplay") is True for m in mod.get("mods") or [])
            or any(f'"{kind}.' in value and "-" in value for kind in ("CARD", "RELIC", "POTION")
                   for value in re.findall(r'"(?:CARD|RELIC|POTION)\.[^"]*"', named))
            or any(card_facts(run.game, c.get("id"), version) is None
                   for p in run.doc.get("players") or [] for c in p.get("deck") or [])):
        return []
    discount = ((0.5 if shop_prices_seed.MEMBERSHIP in held else 1.0)
                * (0.8 if "RELIC.THE_COURIER" in held else 1.0))
    least, saving = 0, 0
    for card in picked:
        facts = card_facts(run.game, card, version)
        if not _slots(facts):
            return []
        base = CARD_BASES[facts[0]]
        if facts[1] == "Colourless":
            base = round(base * 1.15)
        full = int(round(base * 0.95) * discount)
        least += full
        if facts[1] != "Colourless":    # one card of a shop is on sale
            saving = max(saving, full - int((round(base * 0.95) // 2) * discount))
    for relic in got:
        price = _price(run, relic, 0.85, held)
        if price is None:
            return []
        least += price
    potions = [_potion_rarities().get(p.get("choice")) for p in _picked(s, "potion_choices")]
    paid = len(potions)    # every potion taken was paid for, except the five a Cauldron gives
    if "RELIC.CAULDRON" in got:
        paid = min(paid, max(paid - 5, len(s.get("bought_potions") or [])))
    if paid:
        if None in potions:
            return []
        prices = sorted(int(round({"Uncommon": 75, "Rare": 100}.get(r, 50) * 0.95) * discount) for r in potions)
        least += sum(prices[:paid])    # which were the free ones is not recorded
    return picked if lost >= least - saving else []


def _split(run, visit):
    """How a visit's card rows and gains divide, from the raw record. "status" is "parasol" (nothing was for
    sale), "fit" (one split), "no shelf", "no fit" or "ambiguous"; "shelf" are the unpicked rows that were on
    the shelf (the others are reward screens: the shelf is written after every screen, so no row before the
    last flagged pick is on it); "boughts" are the purchases allowed (more than one only when ambiguous);
    "range" is (fewest, most) purchases where Dolly's copy cannot be told apart (the run file marks no one
    card), else None; "fit" holds
    (shelf, purchases, arrangements) of the one split."""
    s = visit["s"]
    rows = [((c.get("card") or {}).get("id"), bool(c.get("was_picked"))) for c in s.get("card_choices") or []]
    for card in _lost_buys(run, visit):    # a proven purchase, and its shelf copy, which is still listed
        rows.remove((card, True))
        if not visit["courier"] and (card, False) in rows:
            rows.remove((card, False))
    unpicked = [c for c, picked in rows if c and not picked]
    last_pick = max((i for i, (c, picked) in enumerate(rows) if c and picked), default=-1)
    tail = [c for c, picked in rows[last_pick + 1:] if c and not picked]
    flagged = Counter(c for c, picked in rows if c and picked)
    gained = Counter(ids(s.get("cards_gained")))
    out = {"unpicked": unpicked, "flagged": flagged, "gained": gained, "shelf": tail, "range": None,
           "fit": None, "why": None}
    if PARASOL in visit["entering"]:
        return {**out, "status": "parasol", "shelf": unpicked, "boughts": [Counter()]}
    hoarder = any(m.get("id") == "MODIFIER.HOARDER" for m in run.doc.get("modifiers") or [] if isinstance(m, dict))
    held = 1 + (shop_prices_seed.BING_BONG in visit["entering"]) + 2 * hoarder
    # bought here, Bing Bong copies only what came after it: both readings, settled by the fit
    readings = [held] + [held + 1] * (shop_prices_seed.BING_BONG in visit["got"])
    dolly = "RELIC.DOLLYS_MIRROR" in visit["got"]
    marked = _dolly_copy(s) if dolly else None
    counted, candidates = [], []
    for k in readings:
        bought = Counter({c: -(-n // k) for c, n in gained.items()}) - flagged
        counted.append(bought)
        for copy in ([marked] if marked else sorted(bought) if dolly and bought else [None]):
            candidate = bought - Counter([copy] if copy else [])
            if candidate not in candidates:
                candidates.append(candidate)
    facts = lambda c: card_facts(run.game, c, visit["version"])
    if marked:  # the copy is known, so no reading keeps it as bought
        counted = candidates
    doubt = dolly and not marked

    def undivided(status, why, boughts, readings=()):
        """A visit with no single fit. With Dolly's copy in doubt only what every reading holds is surely bought;
        a reading that has a card no shop sells as bought is none, unless every reading does."""
        found = {**out, "status": status, "why": why, "boughts": boughts}
        if doubt:
            possible = readings or [c for c in candidates
                                    if all(facts(x) is None or _slots(facts(x)) for x in c)] or candidates
            found["range"] = tuple(functools.reduce(operator.and_, group) for group in (candidates, possible))
        return found

    if not tail:
        if len(candidates) == 1:
            return undivided("no shelf", None, candidates)
        return undivided("ambiguous", "no shelf row, and a copy to place", candidates)
    # a card the game data lacks may have had any slot, so no arrangement of the others proves anything
    if any(facts(c) is None for c, _ in rows if c) or any(facts(c) is None for c in gained):
        return undivided("no fit", "a card the game data does not have", counted)
    fits = []
    for bought in candidates:
        cards = sorted(bought.elements())
        length = CARD_SLOTS if visit["courier"] else CARD_SLOTS - len(cards)
        if not 0 <= length <= len(tail):
            continue
        shelf = tail[len(tail) - length:]
        found = _arrangements(run, visit, shelf, cards)
        if found:
            fits.append((bought, shelf, cards, found))
    if dolly:  # a card no shop sells was not bought, so it is the copy (a Courier's slots do not show it)
        fits = [f for f in fits if all(_slots(facts(c)) for c in f[2])] or fits
    if len(fits) > 1 and dolly:
        price = _dolly_price(run, visit)
        if price is not None:
            paid = (number(s.get("gold_spent")) or 0) - price
            exact = [f for f in fits if any(
                sum(_prices_of(run, visit, f[2], a[len(f[1]):], _discount(visit))) == paid for a in f[3])]
            fits = exact if len(exact) == 1 else fits
    if not fits:
        return undivided("no fit", "no slot pattern fits", counted)
    if len(fits) == 1:
        bought, shelf, cards, found = fits[0]
        return {**out, "status": "fit", "shelf": shelf, "boughts": [bought], "fit": (shelf, cards, found)}
    why = "Dolly's copy" if doubt else "Bing Bong bought in the visit"
    return {**undivided("ambiguous", why, [f[0] for f in fits] + counted, [f[0] for f in fits]),
            "fits": [(f[1], f[2], f[3]) for f in fits]}


def _card_shops(run):
    """[(visit, split)] of a run, worked out once for the card rules."""
    if run.card_visits is None:
        run.card_visits = [(v, _split(run, v)) for v in _card_nodes(run)]
    return run.card_visits


def rule_card_replay(run):
    """Whether the card slots and prices worked out here fit the run file, counted per build: a shelf fits the
    slot pattern, the gold paid on card-only visits is what one arrangement asks, a single buy that can only sit
    in one slot cost that slot's price, and no visit's bought cards cost more than the gold there. Nothing
    published is read, and a run alone never fails. With The Courier only the last is counted, at the lowest
    price, since a bought card may be a restock."""
    build, attempted = run.doc.get("build_id"), 0
    for visit, split in _card_shops(run):
        if split["status"] == "parasol":
            continue
        s = visit["s"]
        if (split["shelf"] and not gameplay_mod(run.doc)
                and split["why"] != "a card the game data does not have"):
            run.tally[CARD_REPLAY, build, "fit", split["status"] != "no fit"] += 1
            attempted += 1
        fits = [split["fit"]] if split["fit"] else split.get("fits", [])
        if not fits or not fits[0][1]:
            continue
        cards = fits[0][1]
        gold = None if visit["gold_before"] is None else visit["gold_before"] + (number(s.get("gold_gained")) or 0)
        cheap = _discount(visit) * (0.5 if shop_prices_seed.MEMBERSHIP in visit["got"] else 1.0)
        exact = visit["rolls"] is not None and not visit["courier"]
        if gold is not None and all(_slots(card_facts(run.game, c, visit["version"])) for f in fits for c in f[1]):
            if exact:
                least = min(sum(_prices_of(run, visit, f[1], a[len(f[0]):], cheap)) for f in fits for a in f[2])
            else:
                least = min(sum(card_bounds(card_facts(run.game, c, visit["version"]), cheap,
                                            not visit["courier"])[0] for c in f[1]) for f in fits)
            run.tally[CARD_REPLAY, build, "within", least <= gold] += 1
            attempted += 1
        spent = number(s.get("gold_spent"))
        if not exact or not spent or not _cards_only(visit):
            continue
        paid = [sum(_prices_of(run, visit, f[1], a[len(f[0]):], _discount(visit))) for f in fits for a in f[2]]
        run.tally[CARD_REPLAY, build, "paid", spent in paid] += 1
        attempted += 1
        slots = {a[-1] for f in fits for a in f[2]}
        if split["fit"] and len(cards) == 1 and len(slots) == 1:
            run.tally[CARD_REPLAY, build, "single", spent in paid] += 1
            run.tally[CARD_SLOT, slots.pop(), spent in paid] += 1
    return int(attempted > 0), []


def _card_parser(run):
    if type(run.parser) is not int:
        raise NotJudged("no profile summary says which parser read the run")
    if run.parser < CARD_VOID_PARSER:
        raise NotJudged(f"parsed before v{CARD_VOID_PARSER}: the record has no void card rows")


def _floor_rows(run, key):
    """{floor: [(card, row)]} of one of the page's card tables."""
    out = defaultdict(list)
    for card, rows in (run.pub.get(key) or {}).items():
        for row in rows:
            out[row.get("floor")].append((card, row))
    return out


def rule_card_rows(run):
    """Shops: every unpicked card_choices row is one unpicked row and there are no others; bought, reward picks
    and free copies account for every card gained; the purchases are what the record gives, with copies of a
    purchase (Bing Bong, Hoarder, Dolly's Mirror, Lord's Parasol) never bought; shelf rows carry no "reward" and
    reward screen rows do; and the timeline's lists say the same."""
    shops = _card_shops(run)
    if not shops:
        return 0, []
    _card_parser(run)
    offered, events = _floor_rows(run, "cardsOffered"), _floor_rows(run, "eventCardsGained")
    checked, bad, unjudged = 0, [], []
    for n, found in offered.items():
        for card, row in found:
            if row.get("type") == "shop" and not (type(n) is int and 0 <= n < len(run.nodes)
                                                  and _is_room(run.nodes[n], "shop")):
                bad.append((f"floor {n} {card} shop row", "on a floor with no shop", "no row"))
    for visit, split in shops:
        n, at = visit["n"], f"floor {visit['n']} shop"
        unpicked, gained, flagged = Counter(split["unpicked"]), split["gained"], split["flagged"]
        mine = offered.get(n, [])
        if not (mine or events.get(n) or unpicked or gained or flagged):
            continue
        checked += 1
        bought, reward, screen, shelf = Counter(), Counter(), Counter(), Counter()
        for card, row in mine:
            state = _row_state(row)
            if state.startswith("bad") or state in ("granted", "void vote"):
                bad.append((f"{at} {card} row", state, "picked, skipped or void gold or price_unknown"))
            elif row.get("picked"):
                (reward if row.get("reward") else bought)[card] += 1
            else:
                (screen if row.get("reward") else shelf)[card] += 1
        granted = Counter(card for card, _ in events.get(n, []))

        def same(field, got, want):
            if got != want:
                bad.append((f"{at} {field}", sorted(got.elements()), sorted(want.elements())))

        same("unpicked rows", screen + shelf, unpicked)
        if split["status"] != "parasol":
            same("reward picks", reward, flagged)
        if flagged - gained:
            unjudged.append("a card flagged as picked that is not among the cards gained")
        else:
            same("cards gained (bought, reward picks and free copies)", bought + reward + granted, gained)
        if split["range"]:
            fewest, most = split["range"]
            if fewest - bought or bought - most:
                same("cards bought", bought, fewest if fewest - bought else most)
        elif bought not in split["boughts"]:
            same("cards bought", bought, split["boughts"][0])
        if split["status"] == "ambiguous" and not split["range"]:
            unjudged.append(f"split ambiguous: {split['why']}")
        else:
            left = Counter(split["shelf"])
            same("shelf rows", shelf, left)
            same("reward screen rows", screen, unpicked - left)
        floor = run.timeline[n] if n < len(run.timeline) else {}
        same("timeline cardsBought", Counter(floor.get("cardsBought") or []), bought)
        same("timeline cardsRewarded", Counter(floor.get("cardsRewarded") or []), reward + granted)
        same("timeline cardsSkipped", Counter(floor.get("cardsSkipped") or []), unpicked)
    return int(checked > 0), bad, unjudged


def _verdict_of(low, high, gold):
    """What a card left at a price between low and high must be published as with gold (least, most), or None."""
    if gold is None:
        return None
    return "skipped" if gold[0] >= high else "void gold" if gold[1] < low else None


def _left_verdicts(run, visit, split):
    """[(card, the state its row must have or None, whether its price was replayed)] of a fitting shelf."""
    shelf, cards, found = split["fit"]
    version, discount, s = visit["version"], _discount(visit), visit["s"]
    if _cards_only(visit) and not visit["courier"] and visit["rolls"]:
        paid = number(s.get("gold_spent")) or 0
        found = [a for a in found
                 if sum(_prices_of(run, visit, cards, a[len(shelf):], discount)) == paid] or found
    gold = _arrival_gold(visit, _copies(run, visit), restock=False)
    kinds = set()  # what was bought: a Courier restocks a slot of the same type or colourless rarity
    for c in cards:
        facts = card_facts(run.game, c, version)
        kinds.add(facts if facts and facts[1] == "Colourless" else facts and facts[1])
    out = []
    for i, card in enumerate(shelf):
        facts = card_facts(run.game, card, version)
        if not _slots(facts):
            out.append((card, None if card in run.game.known else "void price_unknown", False))
            continue
        mine, replayed = gold, False
        if visit["courier"] and (facts if facts[1] == "Colourless" else facts[1]) in kinds:
            # the card may be a restock or, in the other slot of its type, the first one and on sale
            low, high = card_bounds(facts, discount)
            left = number(s.get("current_gold"))
            mine = None if gold is None or left is None else (min(gold[0], left), gold[1])
        elif visit["rolls"]:
            prices = [_prices_of(run, visit, [card], [a[i]], discount)[0] for a in found]
            low, high, replayed = min(prices), max(prices), True
        else:
            low, high = card_bounds(facts, discount)
        out.append((card, _verdict_of(low, high, mine), replayed))
    return out


def rule_card_verdict(run):
    """A card left unpicked in a shop is "skipped" when the gold there covered every price it could have had,
    void "gold" when the gold covered none, "skipped" on a reward screen, and void "price_unknown" on a shelf
    with no single fit (no slot pattern, a card the game data lacks, Dolly's copy in doubt) or of a visit that
    proves nothing (_unproven: Lord's Parasol, gold that does not add up). A shelf card whose verdict shop_afford's
    judgment cannot prove either way may also be void "price_unknown". Also counts the published "price_unknown" rows."""
    shops = _card_shops(run)
    if not shops:
        return 0, []
    _card_parser(run)
    offered = _floor_rows(run, "cardsOffered")
    checked, bad, unjudged = 0, [], []
    for visit, split in shops:
        n, mine = visit["n"], offered.get(visit["n"], [])
        for card, row in mine:
            if row.get("void") == "price_unknown":
                facts = card_facts(run.game, card, visit["version"])
                run.tally[CARD_UNKNOWN, facts[0] if facts else "unknown card",
                          "replayed" if visit["rolls"] else "no replay"] += 1
        unpicked = split["unpicked"]
        if not unpicked:
            continue
        if split["status"] == "ambiguous" and not split["range"]:
            run.tally[CARD_VERDICT, "ambiguous split"] += len(unpicked)
            unjudged.append(f"split ambiguous: {split['why']}")
            continue
        screens = unpicked[:len(unpicked) - len(split["shelf"])]
        want = [(c, "skipped", False) for c in screens]
        unproven = n not in _logged(run)[0] and _unproven(s=visit["s"], gold_before=visit["gold_before"],
                                                          maw=visit["maw"], held=visit["entering"])
        if split["status"] == "fit" and not unproven:
            want += _left_verdicts(run, visit, split)
        else:
            want += [(c, "void price_unknown", False) for c in split["shelf"]]
        if n in _logged(run)[0]:  # the log settles what the run file leaves open (rule_shop_log judges those)
            want = [w for w in want if w[1] != "void price_unknown"]
        certain, shelved = defaultdict(Counter), Counter((c, state) for c, state, _ in want[len(screens):] if state)
        for card, state, replayed in want:
            if state is None:
                run.tally[CARD_VERDICT, "unsure"] += 1
                continue
            certain[card][state] += 1
            run.tally[CARD_VERDICT, "replayed" if replayed else "by rule or bounds"] += 1
            checked += 1
        for card, states in certain.items():
            left = [row for name, row in mine if name == card and not row.get("picked")]
            got = Counter(_row_state(row) for row in left)
            unknown = sum(_row_state(row) == "void price_unknown" and not row.get("reward") for row in left)
            if states - got and unknown and not _verdict_provable(run, visit, split, "card", card):
                shelf_missing = Counter({state: k for state, k in (states - got).items() if shelved[card, state]})
                excused = Counter(sorted(shelf_missing.elements())[:unknown])
                states = states - excused
                checked -= sum(excused.values())
                run.tally[CARD_VERDICT, "unsure"] += sum(excused.values())
            if states - got:
                run.tally[CARD_VERDICT, "failed"] += sum((states - got).values())
                bad.append((f"floor {n} shop {card} verdict", sorted(got.elements()), sorted(states.elements())))
    return int(checked > 0), bad, unjudged


# What Lucky Fysh, Maw Bank and a thrown Foul Potion pay (game source: Models/Relics/LuckyFysh.cs,
# MawBank.cs; Models/Potions/FoulPotion.cs GoldVar), before Ectoplasm or Bowler Hat (Models/Relics/).
FYSH_GOLD, MAW_GOLD, FOUL_GOLD = 15, 12, 100
FOUL = "POTION.FOUL_POTION"
DOLLY = "RELIC.DOLLYS_MIRROR"
CHEAPEST_CARD = 23  # a Common on sale at the lowest roll, before discounts


def _visit_gold(run, visit):
    """What the run file proves about one visit's gold, or why it proves nothing. "start" is the gold held
    as the shelf opened, "most" no order can exceed, "left" what was carried out, "free" the gain that is
    neither Maw Bank's nor Lucky Fysh's "movable" whether that gain can have come before or after any
    purchase (a Foul Potion held on arrival and thrown), "out" all the gold that went."""
    s, held = visit["s"], visit["entering"]
    left, gained = number(s.get("current_gold")), number(s.get("gold_gained")) or 0
    out = sum(number(s.get(k)) or 0 for k in ("gold_spent", "gold_lost", "gold_stolen"))
    before = visit["gold_before"]
    if visit["n"] == 0 and left is not None:
        before = left + out - gained
    if left is None or before is None:
        return "no record of the gold"
    if before + gained - out != left:
        return "the visit's gold does not balance"
    times = 0 if held["RELIC.ECTOPLASM"] > 0 else 1.25 if held["RELIC.BOWLER_HAT"] > 0 else 1
    maw = int(MAW_GOLD * times) if visit["maw"] else 0
    cards = len(s.get("cards_gained") or []) if held["RELIC.LUCKY_FYSH"] > 0 else 0
    payout = _fysh(held)
    fysh = payout * cards
    free = gained - maw - fysh
    if free < 0:
        return "less gold gained than the relics held pay"
    name = lambda x: x.get("id") if isinstance(x, dict) else x
    thrown = [name(x) for x in s.get("potion_used") or []].count(FOUL)
    foul = int(FOUL_GOLD * times)
    movable = free == 0 or bool(foul and not free % foul and free // foul <= thrown
                                and FOUL not in [name(x) for x in s.get("bought_potions") or []])
    # a purchase cheaper than what Fysh pays back for all its copies raises the gold above the start; the fewer
    # the purchases, the fewer the prices taken off
    cheap = int(CHEAPEST_CARD * _discount(visit) * 0.5)
    fewest, most = _copies(run, visit)
    bump = max(0, fysh - cheap * -(-cards // most))
    return {"start": before + maw, "most": before + maw + free + bump, "left": left, "free": free,
            "movable": movable, "out": out, "bump": bump}


def _judge_afford(state, gold, price, restock):
    """("proved" | "failed" | "unproved", why) of one unbought item published as `state`. price is
    (lowest, highest) as the shelf opened and (lowest, highest) as the player left; restock: the item may
    have appeared only after a purchase, so only the leaving is certain to have had it."""
    low, high, low_end, high_end = price
    start, left = gold["start"], gold["left"]
    held_at_end = left >= high_end
    if state == "skipped":
        if held_at_end or not restock and start >= high:
            return "proved", None
        if gold["most"] < low_end:
            return "failed", "never affordable"
        # purchases first, gains after: legal when the start covered everything that went
        if (gold["movable"] and gold["out"] <= start and start + gold["bump"] < low and left < low_end):
            return "failed", "an order that balances never affords it"
    elif state == "void gold":
        if gold["most"] < low_end:
            return "proved", None
        if held_at_end or not restock and start >= high:
            return "failed", "affordable"
        # gains first: more gold earlier never blocks a purchase
        if not restock and gold["movable"] and start + gold["free"] >= high:
            return "failed", "an order that balances affords it"
    if restock:
        return "unproved", "may be a restock that came after a purchase"
    if gold["free"] and not gold["movable"]:
        return "unproved", "gold gained at a time the run file does not give"
    if gold["out"] > start:
        return "unproved", "buying needed gold gained in the visit, at unrecorded prices"
    return "unproved", "the price is not one number and the gold falls inside its range"


def _card_offers(run, visit, split):
    """card -> (price as _judge_afford takes it, may be a restock), or None where no shop sells it."""
    cheap = _discount(visit)
    end = cheap * (0.5 if shop_prices_seed.MEMBERSHIP in visit["got"] else 1.0)
    kinds = set()
    for bought in split["boughts"]:
        for c in bought:
            facts = card_facts(run.game, c, visit["version"])
            if facts:
                kinds.add(facts if facts[1] == "Colourless" else facts[1])

    def offer(card):
        facts = card_facts(run.game, card, visit["version"])
        if not _slots(facts):
            return None
        restock = visit["courier"] and (facts if facts[1] == "Colourless" else facts[1]) in kinds
        if split["fit"] and visit["rolls"] and not restock and card in split["fit"][0]:
            shelf, cards, found = split["fit"]
            at = [i for i, c in enumerate(shelf) if c == card]
            prices = [[_prices_of(run, visit, [card], [a[i]], d)[0] for a in found for i in at] for d in (cheap, end)]
            return (min(prices[0]), max(prices[0]), min(prices[1]), max(prices[1])), restock
        return (*card_bounds(facts, cheap), *card_bounds(facts, end)), restock
    return offer


def _relic_offers(run, visit, replay):
    """relic -> (price, may be a restock) like _card_offers: the replayed price where the shelf replays and
    agrees with a relic-only payment, else the price bounds."""
    got = Counter(x for x in visit["got"] if x in DISCOUNTS)
    late = shop_prices_seed.MEMBERSHIP in got
    replayed = {}
    shelf = None if replay is None or replay["courier"] else _shelf(run, replay)
    if shelf:
        rows, rarity = shelf
        found = _arranged(replay, rows, rarity)
        if found and _relics_only(replay, rows):
            found = [f for f in found
                     if sum(x for x, c in zip(f, rows) if c.get("was_picked")) == replay["spent"]]
        for i, c in enumerate(rows):
            if found and not c.get("was_picked"):
                prices = [f[i] for f in found]
                ends = [p // 2 for p in prices] if late else prices
                replayed[c["choice"]] = (min(prices), max(prices), min(ends), max(ends))
    restock = visit["courier"] and bool(visit["got"])

    def offer(relic):
        if relic in replayed:
            return replayed[relic], restock
        ends = visit["entering"] | got
        price = (_price(run, relic, 0.85, visit["entering"]), _price(run, relic, 1.15, visit["entering"]),
                 _price(run, relic, 0.85, ends), _price(run, relic, 1.15, ends))
        return None if None in price else (price, restock)
    return offer


# Every order of one visit's purchases and gains, for the rows the gold bounds leave open. Written apart from
# shop_balance.py. Draws a Courier restock takes from the shop's stream, the price last (game source:
# MerchantCardEntry, MerchantRelicEntry, MerchantPotionEntry, CardFactory.CreateForMerchant), before and from
# v0.113.0: a relic (price; rarity, price), a class card (rarity, card, upgrade, price), a colourless card
# (card, upgrade, price), a potion (rarity, potion, price). The older counts are fitted to gold paid.
RESTOCK_SIZES = {False: {"relic": 1, "class": 2, "colourless": 2, "potion": 3},
                 True: {"relic": 2, "class": 4, "colourless": 3, "potion": 3}}
ORDERS_MOST = 200_000  # states one visit's orders may open before it is given up
CARD_AT, RELIC_AT, POTION_SLOTS = range(0, 7), range(7, 10), range(10, 13)


class _Unsettled(Exception):
    pass


def _visit_purchases(run, visit, split, gold):
    """[(bought cards, cards left in shelf order)] a visit can have been, and its other facts."""
    s = visit["s"]
    if split["fit"]:
        fits = [(split["boughts"][0], split["shelf"])]
    elif split.get("fits"):
        fits = [(Counter(cards), shelf) for shelf, cards, _ in split["fits"]]
    else:
        raise _Unsettled("which cards were bought or left is not settled")
    if number(s.get("gold_lost")) or number(s.get("gold_stolen")):
        raise _Unsettled("gold lost or stolen in the shop")
    return fits


def _settle_visit(run, visit, split, replay, removals):
    """{(kind, name): (fewest, most)} copies of each card and relic left on the shelf that the player could
    have paid for, over every order of the visit's purchases and gains that asks the replayed prices, adds up
    to the run file's gold and leaves the shelf it lists. Raises _Unsettled with why there is no answer."""
    s, held = visit["s"], visit["entering"]
    if replay is None or not replay["rolls"]:
        raise _Unsettled("the prices cannot be replayed")
    gold = _visit_gold(run, visit)
    if isinstance(gold, str):
        raise _Unsettled(gold)
    fits = _visit_purchases(run, visit, split, gold)
    rolls, version, era = replay["rolls"], replay["version"], replay["era"]
    courier, new = shop_prices_seed.COURIER in held, version >= (0, 113, 0)
    sizes, bases = RESTOCK_SIZES[new], _bases(version)
    rolled = ([shop_prices_seed.rarity_roll(u) for u in rolls[:2]]
              if version >= shop_prices_seed.ROLLED_RARITIES_FROM else None)
    discount = [(0.5 if m else 1.0) * (0.8 if courier else 1.0) for m in (False, True)]
    bought_relics, potions = _listed(s), len(s.get("bought_potions") or [])
    left_relics = [c["choice"] for c in s.get("relic_choices") or [] if c.get("choice") and not c.get("was_picked")]
    removal = 1 if s.get("cards_removed") else 0

    payout = _fysh(held)
    gained = len(s.get("cards_gained") or []) if payout else 0
    fewest, most = _copies(run, visit)

    facts = {}

    def fact(card):
        if card not in facts:
            facts[card] = card_facts(run.game, card, version)
            if not _slots(facts[card]):
                raise _Unsettled("a card with no known price")
        return facts[card]

    rarity = {r: _rarity(run, r) for r in set(bought_relics) | set(left_relics)}
    if any(r not in bases for r in rarity.values()):
        raise _Unsettled("a relic with no known price")
    ascension = run.doc.get("ascension")
    dear = type(ascension) is int and ascension >= 6 and version >= (0, 102, 0)
    removal_base = (100 if dear else 75) + (50 if dear else 25) * removals

    def draw(origin, size):
        return rolls[origin + size - 1]

    def card_cost(card, slot, origin, m):
        cost = _list_price(fact(card))
        if origin < 0:
            return card_price(rolls, version, slot, cost, discount[m])
        u = draw(origin, sizes["colourless" if slot > 4 else "class"])
        return int(round(_f32(cost * _f32(u * _CARD_SPAN + _CARD_LOW))) * discount[m] + 1e-9)

    def relic_cost(relic, slot, origin, m):
        roll = rolls[era[4] + slot - 7] if origin < 0 else draw(origin, sizes["relic"])
        return shop_prices_seed.price(bases[rarity[relic]], roll, discount[m])

    def relic_fits(relic, slot, origin, fallen):
        mine, order = rarity[relic], ("Shop", "Common", "Uncommon", "Rare")
        if origin < 0 and (slot == 9 or mine == "Shop"):
            return slot == 9 and mine == "Shop"
        if mine == "Shop":
            return False
        if origin < 0:
            want = rolled and rolled[slot - 7]
        else:
            want = shop_prices_seed.rarity_roll(rolls[origin]) if new else None
        return not want or mine == want or (fallen and order.index(mine) > order.index(want))

    def potion_cost(slot, origin, m):
        rarity_at, price_at = POTION_AT[new][slot - 10] if origin < 0 else (origin, origin + 2)
        u = _f32(rolls[rarity_at])
        base = next(base for _, most, base in POTION_LIST if most is None or u <= _f32(most))
        return int(round(_f32(base * _f32(rolls[price_at] * _CARD_SPAN + _CARD_LOW))) * discount[m] + 1e-9)

    def seen(slots, money, m):
        """Every card and relic on the shelf has now had `money` held at full (m False) or half price."""
        return tuple(place if place is None or i >= 10 or place[1 + m] >= money
                     else (place[0], place[1], money) if m else (place[0], money, place[2])
                     for i, place in enumerate(slots))

    def restocked(slots, slot, pos, size):
        """(shelf, stream position) after a purchase from `slot`: The Courier fills it from the stream."""
        out = list(slots)
        if not courier:
            out[slot] = None
            return tuple(out), pos
        if pos + size > len(rolls):
            return None, pos
        out[slot] = (pos, -1, -1)
        return tuple(out), pos + size

    opened = 0

    def orders(cards, per_card, free, fallen, copy):
        """The states left when everything bought has been bought and every gain has come."""
        nonlocal opened
        member = shop_prices_seed.MEMBERSHIP in held
        start = seen(((-1, -1, -1),) * 13, gold["start"], member)
        # the game appends each purchase to its own list, so cards are bought in the order of cards_gained and
        # relics in that of bought_relics; the run file does not say how the kinds interleave
        need, queue = Counter(cards), []
        entries = list(s.get("cards_gained") or [])
        if copy:    # Dolly's copy is not a purchase: drop its entry, the oldest of its card
            del entries[min((i for i, c in enumerate(entries) if isinstance(c, dict) and c.get("id") == copy
                             and type(c.get("floor_added_to_deck")) is int),
                            key=lambda i: entries[i]["floor_added_to_deck"])]
        for c in entries:
            name = c.get("id") if isinstance(c, dict) else c
            if need[name]:
                need[name] -= 1
                queue.append(name)
        lumps = (free,) if free else ()
        layer = {(tuple(queue), tuple(bought_relics), potions, removal,
                  lumps, gold["start"], member, era[3], start)}
        for _ in range(sum(cards.values()) + len(bought_relics) + potions + removal + len(lumps)):
            after = set()
            for state in layer:
                want_cards, want_relics, want_potions, want_removal, lump, money, m, pos, slots = state

                def step(cost, gain=0, slot=None, size=0, cards_=want_cards, relics_=want_relics,
                         potions_=want_potions, removal_=want_removal, member_=m):
                    if cost > money:  # what a purchase pays back is not there to buy it with
                        return
                    shelf, at = slots, pos
                    if slot is not None:
                        shelf, at = restocked(shelf, slot, pos, size)
                        if shelf is None:
                            return
                    now = money + gain - cost
                    after.add((cards_, relics_, potions_, removal_, lump, now, member_, at,
                               seen(shelf, now, member_)))

                if lump:
                    now = money + lump[0]
                    after.add((want_cards, want_relics, want_potions, want_removal, lump[1:], now, m, pos,
                               seen(slots, now, m)))
                if want_removal:
                    step(int(removal_base * discount[m] + 1e-9), removal_=0)
                for slot, place in enumerate(slots):
                    if place is None:
                        continue
                    if slot in CARD_AT:
                        if want_cards and slot in _slots(fact(want_cards[0])):
                            step(card_cost(want_cards[0], slot, place[0], m), per_card, slot,
                                 sizes["colourless" if slot > 4 else "class"], cards_=want_cards[1:])
                    elif slot in RELIC_AT:
                        if want_relics and relic_fits(want_relics[0], slot, place[0], fallen):
                            paid_back = payout if copy and want_relics[0] == DOLLY else 0
                            step(relic_cost(want_relics[0], slot, place[0], m), paid_back, slot, sizes["relic"],
                                 relics_=want_relics[1:], member_=m or want_relics[0] == shop_prices_seed.MEMBERSHIP)
                    elif want_potions:
                        step(potion_cost(slot, place[0], m), 0, slot, sizes["potion"], potions_=want_potions - 1)
            opened += len(after)
            if opened > ORDERS_MOST:
                raise _Unsettled("too many purchase orders to walk")
            layer = after
        return [state for state in layer if state[5] == gold["left"]]

    def affordable(state, left_cards, fallen):
        """[(kind, name)] left that the player could pay for in a finished order, or None where the shelf it
        leaves is not the one the run file lists (both list the shelf in slot order)."""
        slots, out = state[8], []
        for kind, names, places in (("card", left_cards, CARD_AT), ("relic", left_relics, RELIC_AT)):
            there = [i for i in places if slots[i] is not None]
            if len(there) != len(names):
                return None
            for name, slot in zip(names, there):
                origin, full, half = slots[slot]
                if kind == "card":
                    if slot not in _slots(fact(name)):
                        return None
                    cost = card_cost
                elif relic_fits(name, slot, origin, fallen):
                    cost = relic_cost
                else:
                    return None
                if full >= cost(name, slot, origin, False) or half >= cost(name, slot, origin, True):
                    out.append((kind, name))
        return out

    for fallen in (False, True):  # an empty rarity pool gives the next rarity: only when nothing fits strictly
        low, high = None, Counter()
        for cards, left_cards in fits:
            # a card a relic hands over (Orrery) is paid during that relic's purchase, not a card's and not free
            # Dolly's Mirror adds its copy as it is bought (DollysMirror.AfterObtained), so Fysh pays for that one
            # during the mirror's purchase
            copy = _dolly_copy(s) if gained and DOLLY in bought_relics else None
            if copy and (Counter(ids(s.get("cards_gained")))
                         != Counter({c: n * fewest for c, n in cards.items()}) + Counter([copy])):
                copy = None
            if gained and (fewest != most or gained != sum(cards.values()) * fewest + bool(copy)):
                raise _Unsettled("cards gained that are not the cards bought times their copies, so when Lucky "
                                 "Fysh paid for them is not known")
            for state in orders(Counter(cards), payout * fewest if gained else 0, gold["free"], fallen, copy):
                found = affordable(state, left_cards, fallen)
                if found is None:
                    continue
                count = Counter(found)
                low = count if low is None else low & count
                high |= count
        if low is not None:
            names = [("card", c) for _, left in fits for c in left] + [("relic", r) for r in left_relics]
            return {key: (low[key], high[key]) for key in set(names)}
    raise _Unsettled("no order of the replayed prices adds up to the visit's gold")


def _removals_before(run):
    """{floor: cards removed at the shops before it}."""
    removals, before = 0, {}
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        before[n] = removals
        if node.get("map_point_type") == "shop" or _is_room(node, "shop"):
            removals += len(s.get("cards_removed") or [])
    return before


def _shelf_items(run, n):
    """[(kind, name, state)] of the cards and relics published as left on a shop's shelf."""
    rows = ([("card", name, row) for name, row in _floor_rows(run, "cardsOffered").get(n, []) if not row.get("reward")]
            + [("relic", name, row) for name, row in _relic_rows(run).get(n, [])])
    return [(kind, name, _row_state(row)) for kind, name, row in rows
            if not row.get("picked") and not row.get("granted")]


def _judge_visit(run, visit, split, replay, removals, items):
    """(judged, contradictions) of one visit's shelf `items` [(kind, name, state)]: judged is
    [[kind, name, state, "proved" | "failed" | "unproved", why]] of every item but the void "price_unknown"
    ones, contradictions the walked orders the shop log disagrees with, as failures."""
    n = visit["n"]
    logged = _logged(run)[0]
    gold = _visit_gold(run, visit)
    offers = {"card": _card_offers(run, visit, split), "relic": _relic_offers(run, visit, replay)}
    judged, bad = [], []
    for kind, name, state in items:
        if state == "void price_unknown":
            continue
        if state not in ("skipped", "void gold"):
            result, why = "failed", "not a verdict a shop shelf can have"
        elif PARASOL in visit["entering"]:
            result, why = "unproved", "Lord's Parasol shop, nothing was for sale"
        elif isinstance(gold, str):
            result, why = "unproved", gold
        else:
            offer = offers[kind](name)
            if offer is None:
                result, why = "unproved", "no known price"
            else:
                result, why = _judge_afford(state, gold, *offer)
        judged.append([kind, name, state, result, why])
    walked, stuck = {}, None
    if PARASOL not in visit["entering"] and (n in logged or any(j[3] == "unproved" for j in judged)):
        try:
            walked = _settle_visit(run, visit, split, replay, removals)
        except _Unsettled as e:
            stuck = str(e)
    if n in logged:  # the log settles the unproved rows, and the walked orders must agree with what it says
        could = logged[n]["affordable"]
        for (kind, name), (fewest, most) in walked.items():
            said = could[name]
            if name in logged[n]["left"] and not fewest <= said <= most:
                bad.append((f"floor {n} shop {name} affordability: log, replayed orders", said, [fewest, most]))
        for j in judged:
            _, name, state, result, why = j
            if state in ("skipped", "void gold") and name in logged[n]["left"]:
                enough = could[name] if state == "skipped" else logged[n]["left"][name] - could[name]
                if result == "unproved":
                    j[3:] = ("proved", None) if enough else ("failed", "the shop log says otherwise")
                elif bool(enough) != (result == "proved"):  # the log never clears what the run file disproves
                    j[3:] = ("failed", "contradiction: the shop log says it holds, but " + why if enough
                             else "contradiction: the run file proves it, but the shop log says otherwise")
    copies = Counter((kind, name) for kind, name, _ in items)
    said = Counter(items)
    for j in judged:
        kind, name, state, result, why = j
        if result != "unproved" or n in logged:
            continue
        if (kind, name) in walked:
            fewest, most = walked[kind, name]
            holds = (fewest >= said[kind, name, state] if state == "skipped"
                     else most <= copies[kind, name] - said[kind, name, state])
            j[3:] = ("proved", None) if holds else ("failed", "an order of the replayed prices says otherwise")
        elif stuck:
            j[4] = f"{why}; {stuck}"
    return judged, bad


def _verdict_provable(run, visit, split, kind, name):
    """Whether rule_shop_afford's judgment can prove "skipped" or void "gold" for one of the item's rows
    published void "price_unknown". Where it can prove neither, the older verdict rules demand none."""
    items = _shelf_items(run, visit["n"])
    at = items.index((kind, name, "void price_unknown"))
    replay = next((shop for shop in _shop_walk(run) if shop["n"] == visit["n"]), None)
    removals = _removals_before(run)[visit["n"]]
    for state in ("skipped", "void gold"):
        supposed = items[:at] + [(kind, name, state)] + items[at + 1:]
        judged, _ = _judge_visit(run, visit, split, replay, removals, supposed)
        if any(j[:4] == [kind, name, state, "proved"] for j in judged):
            return True
    return False


def rule_shop_afford(run):
    """Every card and relic left on a shop shelf and published "skipped" (the player could afford it at some
    point of the visit) or void "gold" (never could) must hold in every order of purchases, gains and losses
    that balances the visit's gold, as far as the run file proves it. A row that an order or a fact
    contradicts fails, and so does one that cannot be proved either way: a published verdict is a claim, and
    no game rule makes one certain that the gold, the prices or the walk below do not already show, so there
    is no exception. A void "price_unknown" row claims nothing and is only counted. A row the gold bounds leave open is settled by
    walking every order the run file allows at the replayed prices (_settle_visit): it holds when it does in all of them. On a
    visit the mod's shop log covers, the log says what was affordable, and the walked orders must agree."""
    shops = _card_shops(run)
    if not shops:
        return 0, []
    _card_parser(run)
    replays = {shop["n"]: shop for shop in _shop_walk(run)}
    proved, bad = 0, []
    before = _removals_before(run)
    for visit, split in shops:
        n = visit["n"]
        items = _shelf_items(run, n)
        if not items:
            continue
        run.tally[AFFORD, "price_unknown"] += sum(state == "void price_unknown" for _, _, state in items)
        judged, contradictions = _judge_visit(run, visit, split, replays.get(n), before[n], items)
        bad += contradictions
        for kind, name, state, result, why in judged:
            run.tally[AFFORD, result] += 1
            if result == "proved":
                proved += 1
            else:
                if result == "unproved":
                    run.tally[AFFORD, "why", why] += 1
                    why = f"unproved: {why}"
                bad.append((f"floor {n} shop {name} affordability", state, why))
    return int(bool(proved or bad)), bad


def rule_shop_bought(run):
    """Solo runs: every potion and relic published as bought at a shop (timeline potionsBought and relicsBought, and
    relicsOffered rows picked and not granted) is one the run file's node lists in bought_potions or bought_relics,
    no more often than listed. A multiplayer save can lack those lists after purchases, so there a visit the mod's shop
    log covers is judged against the log's purchases, and any other only for a list the node has (not empty)."""
    shops = [(n, s) for n, (node, s) in enumerate(zip(run.nodes, run.stats))
             if node.get("map_point_type") == "shop" or _is_room(node, "shop")]
    multiplayer = len(run.doc.get("players") or []) > 1
    if multiplayer:
        logged = run.logged_buys()
        keys = (("bought_potions", "POTION."), ("bought_relics", "RELIC."))
        shops = [(n, {key: [x for x in logged[n].elements() if x.startswith(kind)] for key, kind in keys}
                  if n in logged else {key: s[key] for key, _ in keys if s.get(key)}) for n, s in shops]
        shops = [(n, s) for n, s in shops if s]
    if not shops:
        return 0, []
    if type(run.parser) is not int or run.parser < SHOP_BOUGHT_PARSER:
        raise NotJudged(f"parsed before v{SHOP_BOUGHT_PARSER}: given items are published as bought")
    rows = _relic_rows(run)
    checked, bad = 0, []
    for n, s in shops:
        floor = run.timeline[n] if n < len(run.timeline) else {}
        offered = [relic for relic, row in rows.get(n, []) if row.get("picked") and not row.get("granted")]
        for field, published, listed in (("potionsBought", floor.get("potionsBought"), "bought_potions"),
                                         ("relicsBought", floor.get("relicsBought"), "bought_relics"),
                                         ("relicsOffered", offered, "bought_relics")):
            if multiplayer and listed not in s:
                continue
            published = Counter(published or [])
            checked += bool(published)
            for item, extra in sorted((published - Counter(s.get(listed) or [])).items()):
                bad.append((f"floor {n} shop {field} {item} not in {listed}", published[item],
                            published[item] - extra))
    return int(checked > 0), bad


def rule_shop_potions(run):
    """Every potion the run file's node picked up at a shop, multiplayer included, is published there once:
    bought, rewarded or untold."""
    checked, bad = 0, []
    for n, (node, s) in enumerate(zip(run.nodes, run.stats)):
        if node.get("map_point_type") != "shop" and not _is_room(node, "shop"):
            continue
        floor = run.timeline[n] if n < len(run.timeline) else {}
        shown = sorted(item for key in ("potionsBought", "potionsRewarded", "potionsUntold")
                       for item in floor.get(key) or [])
        taken = sorted(c["choice"] for c in s.get("potion_choices") or [] if c.get("was_picked") and c.get("choice"))
        checked += bool(shown or taken)
        bad += differs(f"floor {n} shop potions", shown, taken)
    return int(checked > 0), bad


def rule_shop_for_sale(run):
    """Solo runs: the potions and relics published as for sale at a shop are the ones left on its shelf
    (number_checks.run_file.shop_shelf), not reward offers the player declined there."""
    shops = [(n, s) for n, (node, s) in enumerate(zip(run.nodes, run.stats))
             if node.get("map_point_type") == "shop" or _is_room(node, "shop")]
    if not shops or len(run.doc.get("players") or []) > 1:
        return 0, []
    if type(run.parser) is not int or run.parser < SHOP_BOUGHT_PARSER:
        raise NotJudged(f"parsed before v{SHOP_BOUGHT_PARSER}: declined offers are published as for sale")
    checked, bad, unjudged = 0, [], []
    for n, s in shops:
        floor = run.timeline[n] if n < len(run.timeline) else {}
        potions, relics = number_run_file.shop_shelf(run, run.seat, n, s)
        for field, shelf in (("potionsForSale", potions), ("relicsForSale", relics)):
            published = floor.get(field) or []
            if shelf is None:
                unjudged.append("unproved: a Cauldron shop whose potion counts do not add up")
            elif published or shelf:
                checked += 1
                if Counter(published) != Counter(shelf):
                    bad.append((f"floor {n} shop {field}", published, shelf))
    return int(checked > 0), bad, unjudged


def rule_card_source(run):
    """A card row's type is "shop" exactly when the run file's node on that floor is a shop room, and only a row
    there is marked "reward"."""
    if run.doc.get("game_mode") == "blitz":
        return 0, []
    bad, rows = [], 0
    for n, found in _floor_rows(run, "cardsOffered").items():
        for card, row in found:
            rows += 1
            at = f"floor {n} {card}"
            if type(n) is not int or not 0 <= n < len(run.nodes):
                bad.append((f"{at} row", "on a floor the run does not have", "no row"))
                continue
            shop = _is_room(run.nodes[n], "shop")
            if (row.get("type") == "shop") != shop:
                bad.append((f"{at} row type", row.get("type"), "shop" if shop else "not shop"))
            if row.get("reward") and not shop:
                bad.append((f"{at} reward flag", True, "only at a shop"))
    return int(rows > 0), bad


def card_table_findings(game, path=None):
    """(cards compared, cards that agree, failures) of card_shop.json against the card facts used here;
    (0, 0, []) without one."""
    path = path or CARD_SHOP
    if not path.is_file():
        return 0, 0, []
    theirs = json.loads(path.read_text(encoding="utf-8"))
    found = []

    def fail(field, published, expected):
        found.append({"rule": "card_table", "run": "_card_shop", "ts": None, "version": "all", "field": field,
                      "published": published, "expected": expected, "exception": None, "unjudged": None})

    for name, want in (("bases", CARD_BASES), ("colourless", COLOURLESS)):
        if theirs.get(name) != want:
            fail(name, theirs.get(name), want)
    cards, earlier = theirs.get("cards") or {}, theirs.get("earlier") or {}
    sold = {c for c in set(game.card_info) | set(RETIRED_CARDS) if _slots(card_facts(game, c, None))}
    for card in sorted(sold ^ set(cards)):
        fail(card, "listed" if card in cards else "not listed", "listed" if card in sold else "not listed")
    wrong = 0
    for card in sorted(sold & set(cards)):
        entries = [(shop_prices_seed.version_of(e["before"]), e) for e in earlier.get(card, [])]
        changes = [b for b, _ in entries] + [b for kind in older_cards().get(card, {}).values() for b, _ in kind]
        versions = {(999, 0, 0)} | set(changes) | {(b[0], b[1] - 1, 999) for b in changes}
        for version in sorted(versions):
            got = [next((e[what] for before, e in entries if version < before and what in e), today)
                   for what, today in zip(("rarity", "type"), cards[card])]
            if tuple(got) != card_facts(game, card, version):
                fail(f"{card} at v{'.'.join(map(str, version))}", got, list(card_facts(game, card, version)))
                wrong += 1
                break
    return len(sold & set(cards)), len(sold & set(cards)) - wrong, found


def _card_counts(checked):
    """{build: {what: [matched, seen]}} of the card replay's tallies."""
    out = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for key, n in checked.items():
        if isinstance(key, tuple) and key[0] == CARD_REPLAY:
            _, build, what, matched = key
            out[build][what][0] += n if matched else 0
            out[build][what][1] += n
    return out


def card_replay_findings(checked):
    """A failure for each build whose card slots or prices stopped matching."""
    found = []
    for build, kinds in _card_counts(checked).items():
        for what, label in CARD_REPLAY_KINDS:
            matched, seen = kinds.get(what, [0, 0])
            if seen >= CARD_REPLAY_SAMPLES and matched < CARD_REPLAY_SHARE * seen:
                found.append({"rule": "card_replay", "run": "_builds", "ts": None, "version": build,
                              "field": f"{build}: {label}", "published": f"{matched} of {seen}",
                              "expected": f"at least {CARD_REPLAY_SHARE:.0%}", "exception": None,
                              "unjudged": None})
    return found


def _card_lines(rule_names, checked):
    lines = []
    if "card_replay" in rule_names:
        for build, kinds in sorted(_card_counts(checked).items(), key=lambda kv: version_tuple(kv[0]) or ()):
            said = [f"{label} {m} of {n}" + (f" ({m / n:.1%})" if n >= CARD_REPLAY_SAMPLES else " (too few)")
                    for what, label in CARD_REPLAY_KINDS for m, n in [kinds.get(what, [0, 0])] if n]
            lines.append(f"card replay, {build}: " + ", ".join(said))
        for slot in range(CARD_SLOTS):
            matched, missed = checked[CARD_SLOT, slot, True], checked[CARD_SLOT, slot, False]
            if matched or missed:
                lines.append(f"card replay, slot {slot}: single buys {matched} of {matched + missed}")
    if "card_verdict" in rule_names:
        lines.append("card verdict, rows left unpicked: " + ", ".join(
            f"{checked[CARD_VERDICT, k]} {k}" for k in
            ("replayed", "by rule or bounds", "failed", "unsure", "ambiguous split"))
            + " (unsure rows are unproven, not passed: no price is recorded for a card nobody bought)")
        lines += [f"published card rows void price_unknown, {key[1]}, {key[2]}: {n}"
                  for key, n in sorted((k, v) for k, v in checked.items()
                                       if isinstance(k, tuple) and k[0] == CARD_UNKNOWN)]
    return lines


def _votes(run):
    """{floor: (options, taken)} of the mod's "treasure" help entries, the last one of a floor."""
    mod = run.doc.get("slay_my_stats_mod")
    entries = mod.get("help") if isinstance(mod, dict) else None
    full = lambda x: f"RELIC.{x}"
    out = {}
    for e in entries if isinstance(entries, list) else []:
        if not (isinstance(e, dict) and e.get("kind") == "treasure" and type(e.get("floor")) is int):
            continue
        taken, options = e.get("taken"), e.get("options")
        if isinstance(taken, str) and isinstance(options, list):
            out[e["floor"] - 1] = ([full(x) for x in options], None if taken == "SKIP" else full(taken))
    return out


def rule_relics_vote(run):
    """Multiplayer chests: a logged vote with two or more options is the only source of an offer. The
    voted relic is picked if obtained and void "vote" if a different option was obtained (a lost roll or a
    changed vote, the record cannot say which)."""
    if len(run.doc.get("players") or []) <= 1:
        return 0, []
    rows = _relic_rows(run)
    blitz, votes = run.doc.get("game_mode") == "blitz", _votes(run)
    checked, bad = 0, []
    for n, node in enumerate(run.nodes):
        if not (_is_room(node, "treasure") or n in votes):
            continue
        obtained = _obtained(run, n)
        options, taken = votes.get(n, ([], None))
        want = Counter({(relic, "granted"): count for relic, count in obtained.items()})
        usable = not blitz and len(options) > 1 and (taken is None or taken in options)
        mine = [x for x in obtained if x in options]
        if usable and taken is None and not obtained:
            want = Counter((x, "skipped") for x in options)
        elif usable and taken is not None and len(mine) == 1 and sum(obtained.values()) == 1:
            won = mine[0]
            want = Counter((x, "skipped") for x in options if x not in (won, taken))
            want[won, "picked" if won == taken else "granted"] += 1
            if won != taken:
                want[taken, "void vote"] += 1
        got = Counter((relic, _row_state(row)) for relic, row in rows.get(n, []))
        if not (got or want):
            continue
        checked += 1
        if got != want:
            name = "voted chest" if n in votes else "chest with no logged vote"
            bad.append((f"floor {n} {name} rows", sorted(map(list, got.elements())),
                        sorted(map(list, want.elements()))))
    return checked, bad


def cheaper_before_v0_100(run, field, published, expected):
    """A purchase under the lowest price on a build before v0.100.0: the price is worked out from the
    relic's rarity today, and the relics seen there were presumably cheaper then."""
    version = version_tuple(run.doc.get("build_id"))
    return field.endswith(" bought below the lowest price") and bool(version) and version < (0, 100, 0)


def from_shorter_copy(run, field, published, expected):
    return run.from_shorter_copy


SHORTER_COPY = (("published from a shorter copy of the log", from_shorter_copy),)


def unlogged_cards(run, field, published, expected):
    return (run.name, run.pub.get("ts")) == UNLOGGED_CARDS


UNLOGGED = (("the log lacks both the payment and the play of some cards", unlogged_cards),)


def abandoned_in_fight(run, field, published, expected):
    """Abandoned runs are losses: the elite or boss the player quit in is stored as lost."""
    m = re.match(r"fights\[(\d+)\]\.won", field)
    return bool(m and run.doc.get("was_abandoned") and published is False
                and run.fight_nodes[int(m.group(1))] == len(run.nodes) - 1)


def abandoned_death(run, field, published, expected):
    """Abandoned runs are losses, and a quit run's file and page need not agree on whether the boss
    it was quit at killed it. Every earlier boss's death, and the bosses reached, must still match."""
    if not (field == "boss deaths" and run.doc.get("was_abandoned")
            and run.nodes and run.nodes[-1].get("map_point_type") == "boss"):
        return False
    quit_act = max(a for a, floors in enumerate(run.doc.get("map_point_history") or [], 1) if floors)
    earlier = lambda acts: acts[:-1] if acts[-1:] == [quit_act] else acts
    return earlier(published) == earlier(expected)


def rule_relic_rolls(run):
    """The logged multiplayer chests: what was published is what was logged, and on each chest floor the
    relics of the shelf that the run file gives each seat are the ones the log gives that seat (in Blitz the
    floor's two awards together). A run with no chest log, raw or published, has nothing to check."""
    want, raw = logged_chests(run.doc)
    got = run.pub.get("relicRolls")
    if not raw and got is None:
        return 0, [], []
    bad = differs("relicRolls", got, want)
    bad += [(f"relicRolls dropped: {why}", n, 0) for why, n in sorted(chest_reasons(run.doc).items())]
    unjudged, floors = [], defaultdict(list)
    for chest in got or []:
        floors[chest["floor"]].append(chest)
    for floor, chests in floors.items():
        node = run.nodes[floor - 1] if 0 < floor <= len(run.nodes) else {}
        if not (node.get("map_point_type") == "treasure"
                or any(r.get("room_type") == "treasure" for r in node.get("rooms") or [])):
            unjudged.append("the chest's floor is not a treasure room in the run file")
            continue
        took = [{str(r.get("choice")).replace("RELIC.", "", 1) for r in ps.get("relic_choices") or []
                 if r.get("was_picked")} if isinstance(ps, dict) else set()
                for ps in node.get("player_stats") or []]
        if floor == len(run.nodes) and not any(took):
            unjudged.append(QUIT_BEFORE_CHEST_SAVE)
            continue
        shelf = {relic for c in chests for relic in c["relics"] if relic}
        logged = [(seat, relic) for c in chests for relic, seat in zip(c["relics"], c["got"]) if seat >= 0]
        for seat in range(max([len(took), *(s + 1 for s, _ in logged)])):
            mine = {relic for s, relic in logged if s == seat}
            theirs = took[seat] & shelf if seat < len(took) else set()
            if mine != theirs:
                bad.append((f"relicRolls floor {floor} seat {seat}", sorted(map(str, mine)), sorted(theirs)))
    return 1, bad, unjudged


# Each character's starting deck (game source: StartingDeck in Models/Characters/*.cs) and Ascender's
# Bane: the cards a run holds from floor 1 without the floor's list naming them. Written here on its own,
# not shared with the page.
STARTING_CARDS = {char: {f"CARD.{name}": n for name, n in {**deck, "ASCENDERS_BANE": 1}.items()} for char, deck in {
    "IRONCLAD": {"STRIKE_IRONCLAD": 5, "DEFEND_IRONCLAD": 4, "BASH": 1},
    "SILENT": {"STRIKE_SILENT": 5, "DEFEND_SILENT": 5, "NEUTRALIZE": 1, "SURVIVOR": 1},
    "DEFECT": {"STRIKE_DEFECT": 4, "DEFEND_DEFECT": 4, "ZAP": 1, "DUALCAST": 1},
    "NECROBINDER": {"STRIKE_NECROBINDER": 4, "DEFEND_NECROBINDER": 4, "BODYGUARD": 1, "UNLEASH": 1},
    "REGENT": {"STRIKE_REGENT": 4, "DEFEND_REGENT": 4, "FALLING_STAR": 1, "VENERATE": 1},
    "FOOL": {"STRIKE_FOOL": 5, "DEFEND_FOOL": 4, "FOOLISH_SHOT": 1},
}.items()}


def rule_floor_cards(run):
    """The page shows as joining the deck on a floor what it holds with that floor (final deck and cards
    later lost). That has to be what the run file lists there: cards_gained and transform results. Floor 1
    may hold the starting deck as well."""
    deck = [c.get("id") for c in run.pub.get("finalDeck") or []]
    added = run.pub.get("deckAdded")
    if not isinstance(added, list) or len(added) != len(deck):
        return 1, [("deckAdded", added if added is None else len(added), len(deck))]
    held = defaultdict(Counter)
    for card, floor in zip(deck, added):
        held[floor][card] += 1
    for card, floor, _removed in run.pub.get("cardsLost") or []:
        held[floor][card] += 1
    listed = defaultdict(Counter)
    for floor, s in enumerate(run.stats, 1):
        got = [*(s.get("cards_gained") or []),
               *(t.get("final_card") or {} for t in s.get("cards_transformed") or [])]
        listed[floor].update(c["id"] for c in got if c.get("id"))
    start = Counter(STARTING_CARDS.get(str(run.player.get("character")).replace("CHARACTER.", ""), {}))
    bad = []
    for floor in sorted(set(held) | set(listed)):
        extra, missing = held[floor] - listed[floor], listed[floor] - held[floor]
        if floor == 1:
            extra -= start
        if extra or missing:
            bad.append((f"floor {floor}", sorted(extra.elements()), sorted(missing.elements())))
    return 1, bad


# Known differences between the two, each in the run file as the game wrote it.
MOD_DECKS = {"MODIFIER.ULTIMATE_FORM_MODIFIER", "MODIFIER.SHOOTING_STAR_MODIFIER", "MODIFIER.HARD_CARRY_MODIFIER"}
SWAPPED_CURSE = ("player-6", 1776078145, "floor 31", ["CARD.DEBT"], ["CARD.SHAME"])


def _card_floor(run, field):
    """(floor, room model IDs, the seat's stats) behind a rule_floor_cards field, or None."""
    m = re.fullmatch(r"floor (\d+)", field)
    floor = int(m.group(1)) if m else 0
    if not 0 < floor <= len(run.nodes):
        return None
    return floor, {r.get("model_id") for r in run.nodes[floor - 1].get("rooms") or []}, run.stats[floor - 1]


def doubt_not_listed(run, field, published, expected):
    at = _card_floor(run, field)
    return bool(at and published == ["CARD.DOUBT"] and not expected and "EVENT.CRYSTAL_SPHERE" in at[1]
                and version_tuple(run.doc.get("build_id"))[:2] == (0, 98))


def reward_not_listed(run, field, published, expected):
    """A multiplayer reward in v0.105.0 that is in the deck while card_choices says it was not picked,
    or the Lantern Key at its event."""
    at = _card_floor(run, field)
    if not at or expected or version_tuple(run.doc.get("build_id")) != (0, 105, 0) \
            or len(run.doc.get("players") or []) < 2:
        return False
    offered = Counter((c.get("card") or {}).get("id") for c in at[2].get("card_choices") or []
                      if not c.get("was_picked"))
    if "EVENT.THE_LANTERN_KEY" in at[1]:
        offered["CARD.LANTERN_KEY"] += 1
    return not Counter(published) - offered


def mod_starting_deck(run, field, published, expected):
    return field == "floor 1" and not expected and any(
        m.get("id") in MOD_DECKS for m in run.doc.get("modifiers") or [] if isinstance(m, dict))


def stolen_card_won_back(run, field, published, expected):
    """A stolen card won back is listed more often than the deck holds it: in multiplayer, the Thieving
    Hopper's floor lists the returned card again while the deck holds it from that floor."""
    at = _card_floor(run, field)
    if not at or published or "ENCOUNTER.THIEVING_HOPPER_WEAK" not in at[1] \
            or len(run.doc.get("players") or []) < 2:
        return False
    removed = set(ids(at[2].get("cards_removed")))
    held = [*zip(ids(run.pub.get("finalDeck")), run.pub.get("deckAdded") or []),
            *((c, f) for c, f, _ in run.pub.get("cardsLost") or [])]  # it may have left the deck since
    here = {c for c, f in held if f == at[0]}
    return set(expected) <= removed & here


def swapped_curse(run, field, published, expected):
    return (run.name, run.pub.get("ts"), field, published, expected) == SWAPPED_CURSE


FLOOR_CARD_EXCEPTIONS = (
    ("Doubt from the Crystal Sphere (v0.98) is in the deck but not in the floor's list", doubt_not_listed),
    ("a multiplayer v0.105.0 reward is in the deck but not in the floor's list", reward_not_listed),
    ("a mod's own starting deck on floor 1", mod_starting_deck),
    ("a stolen card won back is listed more often than the deck holds it", stolen_card_won_back),
    ("one run has Debt in the deck and Shame in the floor's list", swapped_curse),
)


# -- The mod's shop log -------------------------------------------------------
# Read here from the mod's docs/shop-log.md and the run file, apart from shop_balance.py. A shelf slot is the
# shop's own number: 0 to 6 the cards, 7 to 9 the relics, 10 to 12 the potions, 13 the card removal.

BLANK_FLOOR = "the run file's record of the floor is blank"
SHOPLOG = "shop log"  # key of the counts of rule_shop_log: (SHOPLOG, what)
SHOP_LOG_PARSER = 39  # the first parser that reads the log
SHOPLOG_REFUSED_MOST = 0.05  # of the logged visits; any refusal counts when none is used
# Where a potion slot's rarity and price are in the shop's own draws, before and from v0.113.0.
POTION_AT = {False: ((19, 25), (21, 26), (23, 27)), True: ((5, 11), (7, 12), (9, 13))}
POTION_LIST = (("Rare", 0.1, 100), ("Uncommon", 0.35, 75), ("Common", None, 50))


def _log_int(value):
    if type(value) is not int or not 0 <= value <= 10 ** 9:
        raise ValueError
    return value


def _log_list(value):
    if not isinstance(value, list) or len(value) > 40:
        raise ValueError
    return value


def _log_shelf(rows):
    """{slot: (id, price)} of [slot, id, price, on sale] rows."""
    out = {}
    for row in _log_list(rows):
        if not isinstance(row, list) or not 3 <= len(row) <= 4 or not isinstance(row[1], str):
            raise ValueError
        prefix, dot, name = row[1].partition(".")
        if row[1] != "CARD_REMOVAL" and not (prefix in ("CARD", "RELIC", "POTION", "BLITZ") and 0 < len(name) <= 80
                                             and not set(name) & set('"\\')):
            raise ValueError
        out[_log_int(row[0])] = (row[1], _log_int(row[2]))
    return out


def _log_visit(entry):
    """What one entry says, or the reason (a str) it cannot be used. Affordability is kept per shelf place: an
    item has its own only from when it reached the place, so a restock does not take over what was bought
    there, while a new price on the same unsold item keeps what was already affordable."""
    if not isinstance(entry, dict):
        return "not a log entry"
    if entry.get("gap"):
        return "the log says it missed something"
    try:
        opening = _log_shelf(entry.get("shelf"))
        buys = _log_list(entry.get("buys"))
        moves = [(_log_int(k), _log_int(v)) for k, v in _log_list(entry.get("moves", []))]
        at = [k for k, _ in moves]
        if at != sorted(at) or (at and at[-1] > len(buys)):
            return "gold changes out of order"
        shelf, gold = dict(opening), _log_int(entry.get("gold"))
        arrived, bought, affordable, gains = gold, [], set(), 0

        def look(held):
            affordable.update(slot for slot, (_, price) in shelf.items() if held >= price)

        def move(held):
            nonlocal gold, gains
            gains += max(held - gold, 0)
            gold = held
            look(gold)

        for i in range(len(buys) + 1):
            look(gold)
            for k, held in moves:
                if k == i:
                    move(held)
            if i == len(buys):
                break
            buy = buys[i]
            slot, price = _log_int(buy.get("slot")), _log_int(buy.get("price"))
            if slot not in shelf or shelf[slot][0] != buy.get("id") or price not in (0, shelf[slot][1]):
                return "a purchase the shelf does not hold at that price"
            if _log_int(buy.get("gold")) != gold:
                return "the gold does not add up"
            # gold on the way through a purchase is a gain like any other, but nothing can be bought with it
            for held in [_log_int(x) for x in _log_list(buy.get("during", []))]:
                gains += max(held - gold, 0)
                gold = held
            if _log_int(buy.get("after")) != gold - price:
                return "the gold does not add up"
            gold = buy["after"]
            bought.append((buy["id"], price))
            shelf.pop(slot)  # what comes into the place is another item, affordable or not on its own
            affordable.discard(slot)
            for place, row in _log_shelf(buy.get("set", [])).items():
                if place in shelf and shelf[place][0] != row[0]:
                    affordable.discard(place)
                shelf[place] = row
            for empty in _log_list(buy.get("gone", [])):
                shelf.pop(_log_int(empty), None)
                affordable.discard(empty)
    except (TypeError, ValueError, AttributeError, KeyError):
        return "not the shape of a log entry"
    return {"opening": opening, "arrived": arrived, "end": gold, "bought": bought, "gains": gains,
            "left": Counter(item for item, _ in shelf.values()),
            "affordable": Counter(item for slot, (item, _) in shelf.items() if slot in affordable)}


def _log_of(ids, prefix):
    return Counter({item: n for item, n in ids.items() if item.startswith(prefix)})


def _log_agrees(run, n, visit):
    """Why the run file does not bear an entry out (gold, prices paid, purchases, what was left), or None."""
    s = run.stats[n]
    keys = ("current_gold", "gold_gained", "gold_spent", "gold_lost", "gold_stolen")
    if "current_gold" not in s or any(type(s.get(k, 0)) is not int for k in keys):
        return "the run file has no record of the gold"
    have, gained, spent, lost, stolen = (s.get(k, 0) for k in keys)
    start = have + spent + lost + stolen - gained
    if visit["end"] != have or not start <= visit["arrived"] <= start + gained:
        return "the gold held is not the run file's"
    # what came in before arriving and every rise the log shows must fit in the run file's gains
    if visit["arrived"] - start + visit["gains"] > gained:
        return "the gold rises by more than the run file says was gained"
    if not spent <= sum(price for _, price in visit["bought"]) <= spent + lost + stolen:
        return "the prices paid are not the gold spent"
    ids = Counter(item for item, _ in visit["bought"])
    cards, relics, potions = (_log_of(ids, p) for p in ("CARD.", "RELIC.", "POTION."))
    if ids["CARD_REMOVAL"] > 1 or ids["CARD_REMOVAL"] and not s.get("cards_removed"):
        return "a card removal the run file does not have"

    def choices(key, picked):
        return Counter(c["choice"] for c in s.get(key) or [] if isinstance(c.get("choice"), str) and c["choice"]
                       and bool(c.get("was_picked")) is picked)

    def listed(key):
        return Counter(x for x in s.get(key) or [] if isinstance(x, str))

    gains = Counter(c.get("id") for c in s.get("cards_gained") or [] if isinstance(c.get("id"), str) and c["id"])
    if cards - gains or relics - choices("relic_choices", True) or potions - choices("potion_choices", True):
        return "a purchase the run file does not list as gained"
    said_relics, said_potions = listed("bought_relics"), listed("bought_potions")
    if said_relics - relics or said_potions - potions or listed("bought_colorless") - cards:
        return "the run file lists a purchase the log does not"
    if len(run.doc.get("players") or []) == 1 and (relics - said_relics or potions - said_potions):
        return "the log has a purchase the run file does not list"
    rows = [(c["card"]["id"], bool(c.get("was_picked"))) for c in s.get("card_choices") or []
            if isinstance(c.get("card"), dict) and isinstance(c["card"].get("id"), str) and c["card"]["id"]]
    shelf = _log_of(visit["left"], "CARD.")
    size = sum(shelf.values())
    tail = rows[len(rows) - size:] if size <= len(rows) else []
    if (Counter(card for card, picked in tail if not picked) != shelf
            or _log_of(visit["left"], "RELIC.") != choices("relic_choices", False)
            or _log_of(visit["left"], "POTION.") - choices("potion_choices", False)):
        return "what was left is not what the run file lists"
    return None


def _log_entries(run):
    """({floor index: visit} the run file bears out, [(floor index, why not)] of the others), run.seat's shops."""
    mod = run.doc.get("slay_my_stats_mod")
    entries = mod.get("shops") if isinstance(mod, dict) else None
    if (not isinstance(entries, list) or run.doc.get("game_mode") == "blitz"
            or not 0 <= run.seat < len(run.doc.get("players") or [])):
        return {}, []
    mine = [e for e in entries[:100] if isinstance(e, dict) and type(e.get("seat")) is int and e["seat"] == run.seat
            and type(e.get("floor")) is int]
    floors = Counter(e["floor"] for e in mine)
    used, refused = {}, []
    for floor, entry in {e["floor"]: e for e in mine}.items():
        n = floor - 1
        node = run.nodes[n] if 0 <= n < len(run.nodes) else {}
        if any(r.get("model_id") == "EVENT.FAKE_MERCHANT" for r in node.get("rooms") or []):
            continue
        shop = node.get("map_point_type") == "shop" or _is_room(node, "shop")
        own = shop and bool(run.stats[n])
        held = Counter()
        for m in range(max(n, 0) if shop else 0):
            held.update(_obtained(run, m))
            held.subtract(run.stats[m].get("relics_removed") or [])
        if held[PARASOL] > 0 and floors[floor] == 1 and own:
            continue
        if floors[floor] > 1:
            refused.append((n, "two entries for one floor"))
            continue
        if not own:
            refused.append((n, "no shop of the run file on that floor"))
            continue
        visit = _log_visit(entry)
        try:
            why = visit if isinstance(visit, str) else _log_agrees(run, n, visit)
        except (TypeError, ValueError, KeyError, AttributeError):
            why = "the run file's record of the floor cannot be read"
        if why and not isinstance(visit, str) and run.stats[n].get("max_hp") == 0:
            why = BLANK_FLOOR  # a floor the game never closed (a scripted run jumping rooms): nothing to compare with
        if why:
            refused.append((n, why))
        else:
            used[n] = visit
    return used, refused


def shop_log_findings(checked):
    """A failure where the check refuses more of the logged visits than a real gap explains, with why."""
    used, refused = checked[SHOPLOG, "used"], checked[SHOPLOG, "not used"]
    if not refused or refused <= SHOPLOG_REFUSED_MOST * (used + refused) or (used and refused < 3):
        return []
    why = sorted((k[2], n) for k, n in checked.items()
                 if isinstance(k, tuple) and k[:2] == (SHOPLOG, "refused"))
    return [{"rule": "shop_log", "run": "_shop_logs", "ts": None, "version": "all", "field": "logged visits refused",
             "published": f"{refused} of {used + refused}: " + "; ".join(f"{w}: {n}" for w, n in why),
             "expected": f"at most {SHOPLOG_REFUSED_MOST:.0%}", "exception": None, "unjudged": None}]


def _logged(run):
    """_log_entries of the run, worked out once."""
    if run.shop_log is None:
        run.shop_log = _log_entries(run)
    return run.shop_log


def _replayed_price(run, shop, slot, item, removals):
    """What the replay says the item in an opening slot cost, or None where it cannot say."""
    rolls, version, discount = shop["rolls"], shop["version"], _discount(shop)
    if item == "CARD_REMOVAL":
        ascension = run.doc.get("ascension")
        dear = type(ascension) is int and ascension >= 6 and version >= (0, 102, 0)
        return int(((100 if dear else 75) + (50 if dear else 25) * removals) * discount + 1e-9)
    if rolls is None:
        return None
    if item.startswith("CARD.") and 0 <= slot < CARD_SLOTS:
        facts = card_facts(run.game, item, version)
        if not facts or facts[0] not in CARD_BASES:
            return None
        return card_price(rolls, version, slot, _list_price(facts), discount)
    if item.startswith("RELIC.") and 7 <= slot <= 9:
        rarity = _rarity(run, item)
        if rarity not in _bases(version):
            return None
        return shop_prices_seed.price(_bases(version)[rarity], rolls[shop["era"][4] + slot - 7], discount)
    if item.startswith("POTION.") and 10 <= slot <= 12:
        rarity_at, price_at = POTION_AT[version >= (0, 113, 0)][slot - 10]
        u = _f32(rolls[rarity_at])
        base = next(base for _, most, base in POTION_LIST if most is None or u <= _f32(most))
        return int(round(_f32(base * _f32(rolls[price_at] * _CARD_SPAN + _CARD_LOW))) * discount + 1e-9)
    return None


def rule_shop_log(run):
    """The mod's shop log beside the replay and the published record. For every player, each opening shelf price
    of a visit the run file bears out equals the replayed price wherever the replay has one (restocked places are
    not compared). For the published player, the shop rows are the log's purchases and leftovers, a leftover is
    "skipped" when the gold held covered it while it was on the shelf and void "gold" when not, and "shopLog"
    counts the visits used and not used. The potions and relics bought are the timeline's too. Only a visit that
    is used counts as checked; shop_log_findings fails a data set that refuses too many."""
    mod = run.doc.get("slay_my_stats_mod")
    if not isinstance(mod, dict) or "shops" not in mod:
        if "shopLog" in run.pub:
            return 1, [("shopLog", run.pub["shopLog"], None)]
        return 0, []
    run.tally[SHOPLOG, "runs"] += 1
    bad, checked, unjudged, blank, real = [], 0, [], 0, 0
    for seat in range(len(run.doc.get("players") or [])):
        who = run if seat == run.seat else Run(run.pub, run.doc, seat, None, run.game, name=run.name,
                                               parser=run.parser)
        who.account = run.account
        used, refused = _logged(who)
        checked += len(used)
        run.tally[SHOPLOG, "used"] += len(used)
        for _, why in refused:
            if why == BLANK_FLOOR:  # not a refusal: the file says nothing about the floor either way
                unjudged.append(why)
                blank += 1
                continue
            real += 1
            run.tally[SHOPLOG, "not used"] += 1
            run.tally[SHOPLOG, "refused", why] += 1
        replays = {shop["n"]: shop for shop in _card_nodes(who)}
        removals, before = 0, {}
        for n, (node, s) in enumerate(zip(who.nodes, who.stats)):
            before[n] = removals
            if node.get("map_point_type") == "shop" or _is_room(node, "shop"):
                removals += len(s.get("cards_removed") or [])
        for n, visit in used.items():
            shop = replays.get(n)
            if shop is None or gameplay_mod(run.doc):
                continue
            for slot, (item, price) in sorted(visit["opening"].items()):
                replayed = _replayed_price(who, shop, slot, item, before[n])
                if replayed is None:
                    continue
                run.tally[SHOPLOG, "prices compared"] += 1
                if replayed != price:
                    bad.append((f"floor {n} seat {seat} slot {slot} {item} price: logged, replayed", price, replayed))
    if blank and not checked and not real:
        run.tally[SHOPLOG, "all blank"] += 1
    if type(run.parser) is not int or run.parser < SHOP_LOG_PARSER:
        unjudged.append(f"parsed before v{SHOP_LOG_PARSER}: the shop log is not read")
        return int(checked > 0), bad, unjudged
    used, refused = _logged(run)
    said = {"used": len(used), "fallback": len(refused)} if used or refused else None
    if run.pub.get("shopLog") != said:
        bad.append(("shopLog", run.pub.get("shopLog"), said))
    cards, relics = _floor_rows(run, "cardsOffered"), _relic_rows(run)
    for n, visit in used.items():
        floor = run.timeline[n] if n < len(run.timeline) else {}
        for field, kind in (("potionsBought", "POTION."), ("relicsBought", "RELIC.")):
            said = sorted(_log_of(Counter(item for item, _ in visit["bought"]), kind).elements())
            bad += differs(f"floor {n} shop {field}", sorted(floor.get(field) or []), said)
        for kind, rows in (("CARD.", [r for r in cards.get(n, []) if not r[1].get("reward")]),
                           ("RELIC.", [r for r in relics.get(n, []) if not r[1].get("granted")])):
            bought = _log_of(Counter(item for item, _ in visit["bought"]), kind)
            got = Counter((name, "picked" if row.get("picked") else _row_state(row)) for name, row in rows)
            want = Counter()
            for name, count in bought.items():
                want[name, "picked"] += count
            for name, count in _log_of(visit["left"], kind).items():
                want[name, "skipped"] += visit["affordable"][name]
                want[name, "void gold"] += count - visit["affordable"][name]
            want = +want
            if got != want:
                bad.append((f"floor {n} shop {kind[:-1].lower()} rows", sorted(got.elements()),
                            sorted(want.elements())))
    return int(checked > 0), bad, unjudged


RULES = [
    Rule("completeness", "users/<slug>/<month>.runs", "raw run files; known IDs from the game data"),
    Rule("identity", "won, asc, char, seed, build, mode, mp, floor", "run file fields", rule_identity),
    Rule("deck", "finalDeck", "players[].deck", rule_deck),
    Rule("relics", "finalRelics", "players[].relics", rule_relics),
    Rule("minutes", "mins", "run_time", rule_minutes),
    Rule("floor_cards", "finalDeck, deckAdded, cardsLost by floor", "cards_gained and cards_transformed",
         rule_floor_cards, FLOOR_CARD_EXCEPTIONS),
    Rule("gold_gained", "goldGained", "sum of player_stats.gold_gained", rule_gold),
    Rule("hp_entering", "timeline[].hpBefore, fights[].hp", "previous node's current_hp", rule_hp),
    Rule("choice_pick", "timeline[].cardsRewarded", "cards_gained at a choose-a-card screen", rule_choice_pick),
    Rule("choice_gain", "eventCardsGained, not cardsOffered", "cards_gained and event_choices", rule_choice_gain),
    Rule("potions_held", "fights[].potions", "potion_choices, potion_used, potion_discarded", rule_potions),
    Rule("relics_held", "fights[].relics", "players[].relics, relic_choices, relics_removed", rule_fight_relics),
    Rule("fight_result", "fights[].won", "win, was_abandoned, current_hp on the last node", rule_fight_result,
         (("abandoned run, the fight it was quit in", abandoned_in_fight),)),
    Rule("boss_deaths", "fights[] and timeline[] boss rooms", "killed_by_encounter and the act the map ends in",
         rule_boss_deaths, (("abandoned run, boss death", abandoned_death),)),
    Rule("cards_in_turn", "records.cardsInTurn", "log play1 and eps events", rule_cards_turn,
         SHORTER_COPY + UNLOGGED),
    Rule("energy_in_turn", "records.energyInTurn", "log turn0 and energy+ events", rule_energy_turn, SHORTER_COPY),
    Rule("block_in_turn", "records.blockInTurn", "log blk events", rule_block_turn, SHORTER_COPY),
    Rule("energy_balance", "the energy the records count", "log energy levels", rule_energy_balance, UNLOGGED),
    Rule("energy_gained", "measured[].gained", "log turn0 and energy+ events", rule_energy_gained),
    Rule("copies_kept", "measured, records, logCut, help, maps", "every uploaded copy that played the same floors",
         rule_copies_kept, log=True),
    Rule("log_coverage", "measured", "fights in the log vs fights in the run file", rule_log_coverage, SHORTER_COPY),
    Rule("fight_missing", "measured", "finished fights in the log vs the page's rows and stated reasons",
         rule_fight_missing, log=True),
    Rule("relics_obtained", "relicsOffered picked rows", "relic_choices was_picked", rule_relics_obtained),
    Rule("relics_afford", "relicsOffered shop rows", "bought_relics, gold and relic prices", rule_relics_afford,
         (("bought under today's lowest price on a build before v0.100.0", cheaper_before_v0_100),)),
    Rule("relics_vote", "relicsOffered multiplayer chest rows", "the mod's treasure votes", rule_relics_vote),
    Rule("shop_replay", "shop_prices_seed.py prices", "gold paid, shelf rarities and gold held, per build",
         rule_shop_replay),
    Rule("shop_verdict", "relicsOffered skipped and void gold shop rows", "the replayed price and the gold held",
         rule_shop_verdict),
    Rule("card_replay", "card slots and prices", "gold paid, shelf order and gold held, per build",
         rule_card_replay),
    Rule("card_rows", "cardsOffered, eventCardsGained and timeline[] at shops",
         "card_choices, cards_gained and relics held", rule_card_rows),
    Rule("card_verdict", "cardsOffered skipped and void shop rows", "the card's price and the gold held",
         rule_card_verdict),
    Rule("shop_afford", "cardsOffered and relicsOffered skipped and void gold shelf rows",
         "the visit's gold in every order that balances", rule_shop_afford),
    Rule("shop_bought", "timeline[].potionsBought and relicsBought, relicsOffered picked shop rows",
         "bought_potions and bought_relics, or the shop log", rule_shop_bought),
    Rule("shop_potions", "timeline[].potionsBought, potionsRewarded and potionsUntold at shops",
         "potion_choices picked", rule_shop_potions),
    Rule("shop_for_sale", "timeline[].potionsForSale and relicsForSale at shops",
         "potion_choices and relic_choices left unpicked, Cauldron's five offers, solo runs", rule_shop_for_sale),
    Rule("shop_log", "shopLog, logged shop rows",
         "slay_my_stats_mod.shops, the run file and the replayed prices", rule_shop_log),
    Rule("card_source", "cardsOffered rows' source", "the raw run file's room type and card_choices",
         rule_card_source),
    Rule("card_table", "card_shop.json", "the card data and its older values"),
    Rule("relic_rolls", "relicRolls", "slay_my_stats_mod.chests and player_stats.relic_choices", rule_relic_rolls),
    Rule("damage_owner", "measured[].damageBySlot", "log hits, power stacks and HP losses", rule_damage_owner),
    Rule("peak_damage", "records.damageInTurn", "log hits, power stacks and HP losses", rule_peak_damage,
         ((NO_HP_LOSS, lambda run, field, published, expected: field.endswith(NO_HP_LOSS)),) + SHORTER_COPY),
    Rule("damage_leader", "badges DAMAGE_LEADER of the uploader (partySlot)", "log hits by each player",
         rule_damage_leader, (("abandoned run, the game awards no badges", abandoned_no_badges),
                              ("Blitz run, the game awards no badges", blitz_no_badges)), log=True),
    Rule("site_totals", "users/_stats.json.gz", "a count of the published runs"),
    Rule("answer_key", "the published run", "tools/answer_key.json, read by hand"),
]
BY_NAME = {r.name: r for r in RULES}
BY_NAME = {r.name: r for r in RULES.__iadd__(all_rules())}  # plus the rules of tools/number_checks


# -- Site totals --------------------------------------------------------------

def _version_of(build):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", build) if isinstance(build, str) else None
    return tuple(map(int, m.groups())) if m else None


@functools.lru_cache(maxsize=None)
def card_changes():
    """{card id: build of its last change}."""
    return json.loads((ROOT / "card_versions.json").read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def data_builds():
    """(builds with game data, the oldest of them as numbers, the newest snapshot), or None when there is no
    snapshot to say."""
    snapshots = Resolver(ROOT)
    if not snapshots.builds:
        return None
    builds = set(snapshots.builds)
    builds |= {b for b, target in snapshots.policy["mappings"].items() if target in snapshots.builds}
    return frozenset(builds), min(map(version_tuple, builds)), max(snapshots.builds, key=version_tuple)


@functools.lru_cache(maxsize=None)
def counts_since_change(build, changed):
    """Whether a run of this build counts toward a card last changed in `changed`."""
    mine, since = _version_of(build), _version_of(changed)
    if mine is None or since is None or mine < since:
        return False
    known = data_builds()
    return known is None or build in known[0] or version_tuple(build) < known[1]


def act_of(timeline, floor):
    """The act an offer on this floor counts toward, or None: a boss reward belongs to the next act."""
    if type(floor) is not int or not 0 <= floor < len(timeline):
        return None
    node = timeline[floor]
    act = node.get("act")
    if type(act) is not int:
        return None
    act += node.get("type") == "boss"
    return act if act <= LAST_ACT else None


def pack(q):
    return sum(int(n) << (SLOT_BITS * i) for i, n in enumerate(q))


def unpack(v):
    return [(v >> (SLOT_BITS * i)) & ((1 << SLOT_BITS) - 1) for i in range(len(SLOTS))]


@functools.lru_cache(maxsize=None)
def _row_slots(picked, granted, shop, reward, won):
    """One counted offer row's addition to the slots, packed."""
    bought = picked and shop and not granted and not reward
    on_shelf = shop and not reward and not granted
    return pack((picked, picked and won, bought, bought and won, not granted, won and not picked, granted,
                 granted and won, on_shelf, on_shelf and won and not picked))


def add_to_totals(t, pub, slug=None):
    """One published run into a count of what the site-wide stats hold: {path: number}, and for the pick
    tables {(table, character, kind, item): packed slots}. A won run is also noted as a tuple key, a
    candidate for the fastest win, and every run as ("ran", build, start), which dates the builds."""
    if pub.get("ts"):
        t["ran", pub.get("build"), pub["ts"]] += 1
    mods = pub.get("mods") or []
    if pub.get("floor") in (0, 1, 2) or pub.get("assisted") is True \
            or any(str(m.get("id") or "").strip().lower() in ASSISTED_MODS for m in mods):
        return
    t["allRuns"] += 1
    if pub.get("mode") in UNCOUNTED_MODES:
        return
    mode, won, char = "multi" if pub.get("mp") else "solo", bool(pub.get("won")), pub.get("char") or "UNKNOWN"
    mins, asc = pub.get("mins") or 0, pub.get("asc")
    cohort = "dread" if pub.get("mode") == "dread" else str(asc) if type(asc) is int and asc >= 0 else "unknown"
    t[f"{mode}.runs"] += 1
    t[f"{mode}.wins"] += won
    t[f"{mode}.minutes"] += mins
    if won and mins > 0:
        t[("fastestWin", mode, mins, slug, char, pub.get("ts"))] += 1
    pairs = [(f"chars.{char}", won), (f"ascPicks.{cohort}.chars.{char}", won)]
    pairs += [(f"cards.{i}", won) for i in {c.get("id") for c in pub.get("finalDeck") or []} if i]
    pairs += [(f"relics.{i}", won) for i in {c.get("id") for c in pub.get("finalRelics") or []} if i]
    for key, win in pairs:
        t[f"{mode}.{key}.runs"] += 1
        t[f"{mode}.{key}.wins"] += win
    timeline, build = pub.get("timeline") or [], pub.get("build")
    tables = {act: (sys.intern(f"{mode}.{p}picks"), sys.intern(f"{mode}.{a}{cohort}{z}")) for act, p, a, z in
              [(0, "", "ascPicks.", ".picks")]
              + [(n, f"actPicks.{n}.", f"actPicks.{n}.asc.", "") for n in range(1, LAST_ACT + 1)]}
    changes = card_changes()
    for kind in ("cards", "relics"):
        offered = pub.get(f"{kind[:-1]}sOffered") or {}
        # An Ancient offers at least three relics: a node listing one that was not handed over is an old
        # record that kept only the relic taken. The site counts that relic as granted (obtained, no offer)
        # and leaves out a row that was not picked.
        alone = Counter((o.get("floor"), o.get("enc")) for rows in offered.values() for o in rows
                        if kind == "relics" and o.get("type") == "ancient" and not o.get("granted"))
        for item, rows in offered.items():
            by_act = defaultdict(int)  # 0 is the whole run
            for o in rows:
                partial = o.get("type") == "ancient" and alone[o.get("floor"), o.get("enc")] == 1
                granted, picked = bool(o.get("granted")) or partial, bool(o.get("picked"))
                if o.get("void") or (partial and not picked):
                    continue
                q = _row_slots(picked, granted, o.get("type") == "shop", bool(o.get("reward")), won)
                by_act[0] += q
                act = act_of(timeline, o.get("floor"))
                if act:
                    by_act[act] += q
            since = kind == "cards" and item in changes and counts_since_change(build, changes[item])
            known = data_builds() if since else None
            newest = known is not None and build == known[2]  # kept apart too: the site may not have it yet
            for act, q in by_act.items():
                for table in tables[act]:
                    t[table, char, kind, item] += q
                    if since:
                        t[table, char, "cardsSince", item] += q
                        if newest:
                            t[table, char, "cardsSinceNewest", item] += q
    fights = pub.get("fights") or []
    if not won and fights and fights[-1].get("won") is False and fights[-1].get("enc"):
        t[f"{mode}.killers.{fights[-1]['enc']}"] += 1


def pick_tables(stats, acts=None):
    """(table name, {character: {kind: {item: slots}}}, the file it is in) of every pick table."""
    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        yield f"{mode}.picks", m.get("picks"), stats
        for cohort, grouped in (m.get("ascPicks") or {}).items():
            yield f"{mode}.ascPicks.{cohort}.picks", grouped.get("picks"), stats
        for act, grouped in (((acts or {}).get(mode) or {}).get("actPicks") or {}).items():
            yield f"{mode}.actPicks.{act}.picks", grouped.get("picks"), acts
            for cohort, by_char in (grouped.get("asc") or {}).items():
                yield f"{mode}.actPicks.{act}.asc.{cohort}", by_char, acts


def published_totals(stats, acts=None):
    """The same count, read from _stats.json.gz and the per-act file; a pick entry is its list of slots."""
    t = Counter(allRuns=stats.get("allRuns", 0))

    def pairs(prefix, table):
        for key, (runs, wins) in (table or {}).items():
            t[f"{prefix}.{key}.runs"], t[f"{prefix}.{key}.wins"] = runs, wins

    for mode in ("solo", "multi"):
        m = stats.get(mode) or {}
        for k in ("runs", "wins", "minutes"):
            t[f"{mode}.{k}"] = m.get(k, 0)
        for kind in ("chars", "cards", "relics"):
            pairs(f"{mode}.{kind}", m.get(kind))
        for enc, n in (m.get("killers") or {}).items():
            t[f"{mode}.killers.{enc}"] = n
        for cohort, grouped in (m.get("ascPicks") or {}).items():
            pairs(f"{mode}.ascPicks.{cohort}.chars", grouped.get("chars"))
    for table, by_char, _ in pick_tables(stats, acts):
        for char, kinds in (by_char or {}).items():
            for kind in ("cards", "cardsSince", "relics"):
                for item, q in (kinds.get(kind) or {}).items():
                    t[table, char, kind, item] = q
    return t


def compare_totals(stats, acts, counted):
    """(figures, not-judged notes): figures yields (field, published, counted) of every total; a figure its
    file cannot vouch for is left out and named in a note."""
    site, notes, missing = published_totals(stats, acts), [], []
    hidden = {"_stats": set(), "_stats_acts": set()}  # slot names and "cardsSince" not judged, per file

    def note(run, what, why):
        notes.append({"rule": "site_totals", "run": run, "ts": None, "version": "all", "field": what,
                      "published": None, "expected": None, "exception": None, "unjudged": why})

    for name, doc in (("_stats", stats), ("_stats_acts", acts)):
        if doc is None:
            continue
        if not doc.get("givenVersion"):
            hidden[name].add("grantedWins")
            note(name, "slot 7", "no givenVersion: the granted wins are not complete")
        if not doc.get("shopVersion"):
            hidden[name].update(("shopOffers", "shopSkipWins"))
            missing.append((f"{name}.shopVersion", "missing", "present"))
    if not stats.get("sinceVersion"):
        note("_stats", "cardsSince", "no sinceVersion: the runs since each card's change were not counted")
    elif data_builds() is None:
        note("_stats", "cardsSince", "no game data snapshot says which builds count since a card's change")
    since_ok = bool(stats.get("sinceVersion")) and data_builds() is not None
    acts_ok = bool(acts and acts.get("actPickVersion"))
    if acts is not None and not acts_ok:
        note("_stats_acts", "actPicks", "no actPickVersion: the per-act picks are not complete")

    keys = set(site) | {k for k in counted if not (isinstance(k, tuple)
                                                  and (k[0] in ("fastestWin", "ran") or k[2] == "cardsSinceNewest"))}

    def cards_since_differ(without_newest):
        for key in keys:
            if not isinstance(key, tuple) or key[2] != "cardsSince":
                continue
            act = ".actPicks." in key[0]
            if act and not acts_ok:
                continue
            want = counted.get(key, 0)
            if without_newest:
                want -= counted.get((key[0], key[1], "cardsSinceNewest", key[3]), 0)
            got = list(site.get(key) or []) + [0] * len(SLOTS)
            skip = hidden["_stats_acts" if act else "_stats"]
            if any(a != b for slot, a, b in zip(SLOTS, got, unpack(want)) if slot not in skip):
                return True
        return False

    def build_is_new():
        ran = [k for k in counted if isinstance(k, tuple) and k[0] == "ran"]
        first = min((ts for _, build, ts in ran if build == data_builds()[2]), default=None)
        return first is not None and max(ts for _, _, ts in ran) - first < NEW_BUILD_DAYS * 86400

    if since_ok and cards_since_differ(False) and not cards_since_differ(True) and build_is_new():
        note("_stats", "cardsSince", f"game data for {data_builds()[2]} is not deployed or not recounted yet")
        since_ok = False

    def figures():
        if acts is None:  # one failure for the file, not one for every figure it should hold
            yield "_stats_acts.json.gz", "missing", "present"
        yield from missing
        for key in sorted(keys, key=str):
            if not isinstance(key, tuple):
                yield key, site[key], counted[key]
                continue
            act = ".actPicks." in key[0]
            if (key[2] == "cardsSince" and not since_ok) or (act and not acts_ok):
                continue
            got, want = list(site.get(key) or []), unpack(counted.get(key, 0))
            got += [0] * (len(SLOTS) - len(got))
            name, skip = ".".join(key), hidden["_stats_acts" if act else "_stats"]
            for slot, a, b in zip(SLOTS, got, want):
                if slot not in skip:
                    yield f"{name}.{slot}", a, b

    return figures(), notes


def slot_identities(stats, acts=None):
    """(field, published, expected) of every pick table entry: obtained = picks + granted, offers =
    picks + skips, and wins never above their counts; with shopVersion, shop offers lie between the buys and
    the offers, and what is left for the reward screens is never negative."""
    for prefix, by_char, doc in pick_tables(stats, acts):
        for char, kinds in (by_char or {}).items():
            for kind in ("cards", "cardsSince", "relics"):
                for item, q in (kinds.get(kind) or {}).items():
                    v = dict(zip(SLOTS, list(q) + [0] * len(SLOTS)))
                    picks = v["picked"] - v["granted"]
                    skips = v["offers"] - picks
                    limits = [("granted", "picked"), ("pickedWins", "picked"), ("boughtWins", "bought"),
                              ("grantedWins", "granted"), ("grantedWins", "pickedWins")]
                    if doc.get("shopVersion"):
                        limits += [("bought", "shopOffers"), ("shopOffers", "offers"), ("shopSkipWins", "skipWins")]
                    broken = [f"{a} {v[a]} over {b} {v[b]}" for a, b in limits if v[a] > v[b]]
                    broken += [f"bought {v['bought']} over picks {picks}"] if v["bought"] > picks else []
                    broken += [f"picks {picks} over offers {v['offers']}"] if skips < 0 else []
                    broken += [f"skipWins {v['skipWins']} over skips {skips}"] if v["skipWins"] > skips else []
                    if doc.get("shopVersion") and v["shopSkipWins"] > v["shopOffers"] - v["bought"]:
                        broken.append(f"shopSkipWins {v['shopSkipWins']} over shop skips "
                                      f"{v['shopOffers'] - v['bought']}")
                    if doc.get("givenVersion"):  # slot 7 is complete only then
                        wins = v["pickedWins"] - v["grantedWins"]
                        broken += [f"wins of picks {wins} over picks {picks}"] if wins > picks else []
                        if doc.get("shopVersion") and wins < v["boughtWins"]:
                            broken.append(f"boughtWins {v['boughtWins']} over wins of picks {wins}")
                    yield f"{prefix}.{char}.{kind}.{item} identities", broken, []


def fastest_wins(stats, candidates):
    """(field, published, expected) of each mode's fastest win record. Any run tied for the
    fastest may hold it."""
    for mode in ("solo", "multi"):
        rec = ((stats.get(mode) or {}).get("records") or {}).get("fastestWin")
        mine = [c[2:] for c in candidates if c[1] == mode]
        if not rec and not mine:
            continue
        best = min((c[0] for c in mine), default=None)
        got = tuple(rec.get(k) for k in ("mins", "slug", "char", "ts")) if rec else None
        tied = [c for c in mine if c[0] == best]
        yield f"{mode}.records.fastestWin", got, got if got in tied else (tied[0] if tied else None)


# -- Answer key ---------------------------------------------------------------

def card_name(card):
    """A card as the key names it: no CARD. prefix and no upgrade mark."""
    return str(card).replace("CARD.", "").split("+")[0]


def key_differences(pub, expected):
    """(field, published, key) wherever a published run differs from the hand-read one. A null in the
    key is not compared."""
    fights, want = pub.get("fights") or [], expected["fights"]
    pairs = [("won", pub.get("won"), expected["won"]),
             ("asc", pub.get("asc"), expected["ascension"]),
             ("floor", pub.get("floor"), expected["floors"]),
             ("finalDeck (count)", len(pub.get("finalDeck") or []), expected["final_deck_size"]),
             ("finalRelics (count)", len(pub.get("finalRelics") or []), expected["final_relic_count"]),
             ("goldGained", pub.get("goldGained"), expected["gold_gained_total"]),
             ("fights (count)", len(fights), len(want))]
    for k, (fight, key) in enumerate(zip(fights, want)):
        potions, relics = key["potions_held"], key["relics_held"]
        pairs += [(f"fights[{k}].won", fight.get("won"), key["result"] == "won"),
                  (f"fights[{k}].hp", fight.get("hp"), key["hp_entering"])]
        if potions is not None:
            pairs.append((f"fights[{k}].potions", fight.get("potions"), len(potions)))
        if relics is not None:
            pairs.append((f"fights[{k}].relics", fight.get("relics"), len(relics)))
    bad = [x for pair in pairs if pair[2] is not None for x in differs(*pair)]
    timeline = pub.get("timeline") or []
    for pick in expected.get("choose_a_card_picks") or []:
        n = pick["floor"] - 1  # the key counts floors from 1
        picked = Counter(map(card_name, pick["picked"]))
        if pick.get("turned_down"):
            shown = Counter(map(card_name, (timeline[n].get("cardsRewarded") or []) if n < len(timeline) else []))
            if picked - shown:  # one finding per pick screen
                bad.append((f"timeline[{n}].cardsRewarded", "missing", sorted((picked - shown).elements())))
            continue

        def on_floor(field):
            return Counter(card_name(card) for card, at in (pub.get(field) or {}).items()
                           for o in at if o.get("floor") == n)

        gained, offered = on_floor("eventCardsGained"), on_floor("cardsOffered")
        bad += [(f"floor {n} eventCardsGained", "missing", card) for card in sorted(picked - gained)]
        bad += [(f"floor {n} cardsOffered", card, "not an offer") for card in sorted(picked) if offered[card]]
    return bad


def check_key(data, since, only=None):
    """(checked, passed, found) of the answer_key rule. A key run that is not published fails."""
    key = json.loads(Path(KEY).read_text(encoding="utf-8"))
    slug, checked, passed, found = key["player"], Counter(), Counter(), []
    if only is not None and not only.get(slug):
        return checked, passed, found
    pubs = dict(published_runs(data, slug))
    if not pubs:  # one line, not one for every run of the key
        return Counter(answer_key=1), passed, [{"rule": "answer_key", "run": slug, "ts": None, "version": "all",
                                                "field": NO_KEY_PROFILE, "published": "nothing",
                                                "expected": "published", "exception": None, "unjudged": None}]
    for entry in key["runs"]:
        ts = entry["start_time"]
        if since is not None and ts < since or only is not None and ts not in only[slug]:
            continue
        pub = pubs.get(ts)
        bad = [("runs", "not published", "published")] if pub is None else key_differences(pub, entry["expected"])
        checked["answer_key"] += 1
        if not bad:
            passed["answer_key"] += 1
        found += [{"rule": "answer_key", "run": slug, "ts": ts, "version": entry.get("version") or "?",
                   "field": name, "published": published, "expected": expected, "exception": None,
                   "unjudged": None} for name, published, expected in bad]
    return checked, passed, found


# -- Running ------------------------------------------------------------------

def published_runs(data, slug):
    """[(ts, run)] of one profile, every copy, so a run published twice is seen."""
    return [(r.get("ts"), r) for path in sorted((data / "users" / slug).glob(MONTHS)) for r in read_gz(path)["runs"]]


def raw_runs(data, account, wanted):
    """{ts: [copies]} of one account's uploads in upload order, and {ts: [(copy, PackedLog)]} of the
    logs of the runs in `wanted`."""
    copies, logs = defaultdict(list), defaultdict(list)
    for path in sorted((data / "raw" / account).glob("*.gz"), key=lambda p: p.name):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    doc = fast_json.loads(line)
                except ValueError:
                    continue
                if not isinstance(doc, dict):
                    continue
                ts = doc.get("start_time")
                log = (doc.pop("telemetry", None) or {}).get("log")
                if isinstance(log, list) and log and ts in wanted:
                    logs[ts].append((doc, PackedLog(log)))
                if doc in copies[ts]:
                    copies[ts].remove(doc)  # keeps its latest place
                copies[ts].append(doc)
    return copies, logs


def _timed(checked, name, call, *args):
    """call(*args), its time added to the rule's. A rule that raises Skipped returns it."""
    start = time.perf_counter()
    try:
        return call(*args)
    except Skipped as why:
        return why
    finally:
        checked[SECONDS, name] += time.perf_counter() - start


def _crashed(checked, name, e):
    """Counts a rule as not run. Type and places only: a message may hold a private folder name."""
    frames = traceback.extract_tb(e.__traceback__)
    kind = "out of memory (MemoryError)" if isinstance(e, MemoryError) else type(e).__name__
    checked[CRASHED, name, f"{kind} at {Path(frames[-1].filename).name}:{frames[-1].lineno}"] += 1
    checked[TRACEBACK, name, " > ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in frames)] += 1


@contextlib.contextmanager
def _guarded(checked, name):
    """A rule that raises loses only what it was doing, and is named."""
    try:
        yield
    except Exception as e:  # noqa: BLE001
        _crashed(checked, name, e)


def _why(rule, run, field, published, expected):
    """(exception, known mistake) of a failing row, at most one of them set: exceptions win."""
    def first(pairs):
        return next((why for why, test in pairs if test(run, field, published, expected)), None)

    reason = first(rule.exceptions)
    return reason, None if reason else first(rule.faults)


@once_per_copy()
def check_player(data, account, slug, rule_names, since, only=None, keep=False):
    """Every rule over one player. account is None for a profile with no uploads, slug None for
    uploads with no profile. `only`: the start_times to judge, None for all. `keep` also returns each run's
    tally (RUN_TALLY)."""
    checked, passed, found, totals, partials = Counter(), Counter(), [], Counter(), {}
    per_run = [r.name for r in RULES if r.fn and r.name in rule_names]
    # whole-site figures are all-time, like site_totals
    whole_site = [r for r in RULES if r.finish and r.name in rule_names and since is None]
    pubs = published_runs(data, slug) if slug else []
    if only is not None:
        pubs = [(ts, pub) for ts, pub in pubs if ts in only]
    tallies = {}
    if "site_totals" in rule_names:
        with _guarded(checked, "site_totals"):
            for _, pub in pubs:
                add_to_totals(totals, pub, slug)
    if not per_run and not whole_site and "completeness" not in rule_names:
        return checked, passed, found, totals, partials
    by_ts = dict(pubs)
    summary = data / "users" / f"{slug}.json.gz"
    parser = read_gz(summary).get("parser") if slug and summary.is_file() else None
    name = slug or "no-profile"
    wants_log = bool({"cards_in_turn", "energy_in_turn", "block_in_turn", "energy_balance", "energy_gained",
                      "log_coverage", "damage_owner", "peak_damage"} & rule_names) or any(r.log and r.name in rule_names for r in RULES)
    copies, logs = raw_runs(data, account, by_ts.keys() if wants_log else ()) if account else ({}, {})
    if only is not None:
        copies = {ts: docs for ts, docs in copies.items() if ts in only}

    def note(rule, ts, build, field, published, expected, exception=None, unjudged=None, known=None):
        found.append({"rule": rule, "run": name, "ts": ts, "version": build or "?", "field": field,
                      "published": published, "expected": expected, "exception": exception,
                      "unjudged": unjudged, "known": known})

    def wanted_time(ts):
        return since is None or (ts or 0) >= since

    def completeness():
        for ts, n in Counter(ts for ts, _ in pubs).items():
            if not wanted_time(ts):
                continue
            checked["completeness"] += 1
            if n > 1:
                note("completeness", ts, by_ts[ts].get("build"), "runs", f"{n} times", "once")
            elif ts not in copies:
                note("completeness", ts, by_ts[ts].get("build"), "runs", "published", "no run file")
            else:
                passed["completeness"] += 1
        for ts, docs in copies.items():
            if ts in by_ts or not wanted_time(ts):
                continue
            if max(len(nodes_of(d)) for d in docs) < 3:
                continue  # under 3 floors: never published
            checked["completeness"] += 1
            whys = [why_unpublishable(d) or upload_refusal(d, account) for d in docs]
            if all(whys) and {UNSAFE_SEED, UNSAFE_CARD} & set(whys):
                passed["completeness"] += 1
            reason = "; ".join(sorted(set(whys))) if all(whys) else None
            note("completeness", ts, docs[-1].get("build_id"), "runs", "not published", "published", reason)

    if "completeness" in rule_names:
        with _guarded(checked, "completeness"):
            completeness()

    def judge(rule, run, ts, pub):
        try:
            result = _timed(checked, rule.name, rule.fn, run)
        except NotJudged as why:
            note(rule.name, ts, pub.get("build"), rule.field, None, None, unjudged=str(why))
            return
        if isinstance(result, Skipped):
            checked[SKIPPED, rule.name, result.reason] += 1
            return
        n, bad, *unjudged = result
        unjudged = unjudged[0] if unjudged else []
        # a tuple is a (COMPARED, rule, what) count, kept as it is; a name is a fact of the final versions
        checked.update({fact if isinstance(fact, tuple) else (FINAL, fact): run.counts.pop(fact)
                        for fact in list(run.counts)})
        for field, published, expected, why in run.notes:
            note(rule.name, ts, pub.get("build"), field, published, expected, why)
        run.notes.clear()
        if rule.name == "log_coverage" and n and _lacks_fight(run, run.log):
            mod = run.doc.get("slay_my_stats_mod")
            checked[LACKS_FIGHT, str((mod.get("version") if isinstance(mod, dict) else None) or "unknown")] += 1
        for why in unjudged:
            note(rule.name, ts, pub.get("build"), rule.field, None, None, unjudged=why)
        if rule.name == "relic_rolls" and not bad and set(unjudged) == {QUIT_BEFORE_CHEST_SAVE}:
            checked[ROLLS_LOGGED, "quit before the save"] += 1
        if not bad and (unjudged or not n):
            return  # nothing for the rule, or only part of it could be judged: never a pass
        checked[rule.name] += 1
        if not bad:
            passed[rule.name] += 1
        for field, published, expected in bad:
            reason, known = _why(rule, run, field, published, expected)
            note(rule.name, ts, pub.get("build"), field, published, expected, reason, known=known)

    kept_docs, runs = {}, {}  # held for the whole-site rules
    for ts, pub in by_ts.items() if per_run or whole_site else ():
        if ts not in copies or not wanted_time(ts):
            continue
        whys = [why_unpublishable(d) for d in copies[ts]]
        if all(whys):
            for rule in per_run:
                note(rule, ts, pub.get("build"), BY_NAME[rule].field, None, None,
                     unjudged="every copy is now " + "; ".join(sorted(set(whys))))
            continue
        doc = published_copy(copies[ts])
        seat = seat_of(doc, account)
        if "relic_rolls" in rule_names:
            checked.update({(ROLLS_DROPPED, why): n for why, n in chest_reasons(doc).items()})
            if logged_chests(doc)[1] or pub.get("relicRolls") is not None:
                checked[ROLLS_LOGGED, "runs"] += 1
            if run_chests := pub.get("relicRolls"):
                checked.update({(ROLLS_REPLAY, how): n
                                for how, n in relic_rolls_replay.replay(doc, run_chests).items()})
        if "damage_owner" in rule_names and len(doc.get("players") or []) > 1 \
                and any(r.get("damageBySlot") is not None for r in pub.get("measured") or []):
            checked[OWNER, "runs with shares"] += 1
        run = None
        if seat is not None:
            facts, others, log, packed = None, [], None, None
            if uploaded := logs.pop(ts, []):
                good = [(d, log) for d, log in uploaded if not why_unpublishable(d)]
                # the log the site keeps (handler._keep_telemetry): most events, the later on a tie
                kept = max(range(len(good)), key=lambda i: (good[i][1].events, i)) if good else None
                others = [(d, other.unpack()) for i, (d, other) in enumerate(good) if i != kept]
                upload, packed = uploaded[-1] if kept is None else good[kept]
                log = packed.unpack()
                facts = facts_of(log, seat, upload, doc)
                facts["unpublishable"] = not good
                facts["events_raw"] = log  # for a rule that walks the kept log itself
                if "energy_balance" in rule_names:
                    checked.update({(LEDGER, name): n for name, n in facts["ledger"].items()})
                    for f, t, s in facts["unsigned"]:
                        note("energy_balance", ts, pub.get("build"), "energy_balance", None,
                             {"fight": f, "turn": t, "seat": s}, unjudged=UNSIGNED_RISE)
            needs_game = {"choice_pick", "choice_gain", "relics_afford", "shop_replay", "shop_verdict", "page_ratings",
                          "card_replay", "card_rows", "card_verdict", "shop_afford", "shop_log", "floor_items", "offers", "party_seats",
                          "page_run", "page_tables", "page_partners"}
            run = Run(pub, doc, seat, facts, the_game() if needs_game & rule_names else None, others, name, parser,
                      log, slug)
            run.account = account
            run.copies, run.uploaded = copies[ts], uploaded
        if whole_site:
            kept_docs[ts] = doc
            if run is not None:
                runs[ts] = run
        for rule in (BY_NAME[r] for r in per_run):
            if run is None:
                checked[rule.name] += 1
                note(rule.name, ts, pub.get("build"), "players", "published", "uploader not in the run")
                continue
            with _guarded(checked, rule.name):
                judge(rule, run, ts, pub)
            run.notes.clear()
            run.counts.clear()
        if run is not None:
            checked.update(run.tally)
            if keep and run.tally:
                tallies[ts] = dict(run.tally)
            if whole_site:
                run.release(packed)
    made = [r for r in whole_site if r.partial]
    if made and slug:  # an upload folder with no profile has nothing published
        docs = {}
        for ts, uploads in copies.items():
            doc = kept_docs.get(ts) or published_copy(uploads)
            if ts in kept_docs or not why_unpublishable(doc):
                docs[ts] = doc
        player = Player(slug, account, name, data, by_ts, docs,
                        {ts: seat_of(doc, account) for ts, doc in docs.items()}, dict(copies), runs)
        for rule in made:
            try:
                value = _timed(checked, rule.name, rule.partial, player)
            except NotJudged as why:
                note(rule.name, None, "all", rule.field, None, None, unjudged=str(why))
                continue
            except Exception as e:  # noqa: BLE001
                _crashed(checked, rule.name, e)
                continue
            if isinstance(value, Skipped):
                checked[SKIPPED, rule.name, value.reason] += 1
            else:
                partials[rule.name] = value
    if tallies:
        partials[RUN_TALLY] = tallies
    return checked, passed, found, totals, {(rule, slug): value for rule, value in partials.items()}


def _start_worker(game):
    avoid_cpu0()
    use_game(game)


def _job(job):
    try:
        return check_player(*job)
    except Exception as e:  # noqa: BLE001 - outside any one rule: every rule lost this player
        return _lost_player(job, lambda checked, name: _crashed(checked, name, e))


def _lost_player(job, record):
    """The result of a job that gave none: every rule that reads this player is recorded as not run."""
    checked = Counter()
    for rule in RULES:
        if rule.name in job[3] and (rule.fn or rule.partial or rule.name in ("completeness", "site_totals")):
            record(checked, rule.name)
    return checked, Counter(), [], Counter(), {}


def _worker_died(checked, name):
    checked[CRASHED, name, "a worker process died"] += 1


def players(data):
    """[(account or None, slug or None)] for every upload folder and every profile."""
    out, seen = [], set()
    raw = data / "raw"
    for folder in sorted(raw.iterdir()) if raw.is_dir() else []:
        idf = data / "ids" / f"{folder.name}.json.gz"
        slug = read_gz(idf).get("slug") if idf.is_file() else None
        seen.add(slug)
        out.append((folder.name, slug))
    out += [(None, p.name) for p in sorted((data / "users").iterdir())
            if p.is_dir() and not p.name.startswith("_") and p.name not in seen]
    return out


def _finish(data, rule, partials, checked, passed, found):
    """The one call of a whole-site rule, on what its partial returned for each player."""
    def note(field, published, expected, exception=None, unjudged=None, known=None, **more):
        found.append({"rule": rule.name, "run": "site", "ts": None, "version": "all", "field": field,
                      "published": published, "expected": expected, "exception": exception, "unjudged": unjudged,
                      "known": known, **more})

    with _guarded(checked, rule.name):
        try:
            result = _timed(checked, rule.name, rule.finish, data, partials)
        except NotJudged as why:
            note(rule.field, None, None, unjudged=str(why))
            return
        if isinstance(result, Skipped):
            checked[SKIPPED, rule.name, result.reason] += 1
            return
        n, bad, unjudged, *unproven = result
        for field, published, expected in unproven[0] if unproven else ():
            reason, known = _why(rule, None, field, published, expected)
            if reason or known:
                note(field, published, expected, reason, known=known)
            else:
                note(field, published, expected, unjudged=STALE_WHY, stale=True)
        checked[rule.name] += max(n, len(bad))
        passed[rule.name] += max(n - len(bad), 0)
        for field, published, expected in bad:
            reason, known = _why(rule, None, field, published, expected)
            note(field, published, expected, reason, known=known)
        for why in unjudged:
            note(rule.field, None, None, unjudged=why)


STALE_WHY = "built before the data was rebuilt"


class TimeUp(Exception):
    """The time budget ran out."""


@contextlib.contextmanager
def _alarm(deadline):
    """Raises TimeUp in the main thread once time.monotonic() passes deadline (None: never)."""
    if deadline is None:
        yield
        return
    rang = threading.Event()

    def ring():
        rang.set()
        _thread.interrupt_main()

    timer = threading.Timer(max(deadline - time.monotonic(), 0), ring)
    try:
        try:
            timer.start()
            yield
        finally:
            timer.cancel()
            timer.join()
    except KeyboardInterrupt:
        if not rang.is_set():
            raise
        raise TimeUp from None


def _end(pool):
    """Stops a pool's workers and whatever they started."""
    workers = list((pool._processes or {}).values())
    pool.shutdown(wait=False, cancel_futures=True)
    for worker in workers:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(worker.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            worker.kill()


def _player_results(jobs, game, workers, deadline):
    """(results of the jobs that finished, whether time ran out)."""
    if workers > 1:
        pool = ProcessPoolExecutor(workers, initializer=_start_worker, initargs=(game,))
        try:
            futures = [pool.submit(_job, j) for j in jobs]
            done, late = wait(futures, None if deadline is None else max(deadline - time.monotonic(), 0))
            # a worker the system kills breaks the pool: every job still open raises, the finished ones keep
            results = [_lost_player(j, _worker_died) if isinstance(f.exception(), BrokenProcessPool) else f.result()
                       for j, f in zip(jobs, futures) if f in done]
            if late:
                _end(pool)
            return results, bool(late)
        finally:
            pool.shutdown(cancel_futures=True)
    use_game(game)
    results = []
    try:
        with _alarm(deadline):
            for job in jobs:
                results.append(_job(job))
    except TimeUp:
        return results, True
    return results, False


def left_out_by_since(names):
    """The rules among `names` with nothing to judge for part of the history: whole-site figures are
    all-time. One that reads no player and that another rule relies on still runs."""
    relied = {n for name in names for n in BY_NAME[name].relies}
    return {n for n in names if n == "site_totals"
            or BY_NAME[n].finish and (BY_NAME[n].partial or n not in relied)}


def _judge_relied(names, checked, passed, found):
    """Takes the passes away from each rule that relies on one that did not pass in full."""
    bad = {f["rule"] for f in failures(found) + stale(found)} | set(unchecked(names, checked))
    bad |= {k[1] for k in checked if isinstance(k, tuple) and k[0] in (SKIPPED, CRASHED, UNFINISHED)}

    @functools.lru_cache(maxsize=None)
    def full(name):
        return name in names and name not in bad and not blocked(name)

    def blocked(name):
        return [n for n in BY_NAME[name].relies if not full(n)]

    lost = {name: blocked(name) for name in names if passed[name]}
    for name, by in lost.items():
        if by:
            checked[RELIED, name, ", ".join(by)] += passed[name]
            passed[name] = 0


def check(data, game=None, rule_names=None, since=None, workers=0, budget=None, only=None, keep=None):
    """(checked, passed, found) by rule. An entry of found is a failure unless it carries an
    "exception" that explains it or an "unjudged" reason why nothing could be proven. A rule that
    raised, or that `budget` seconds left no time for, is named in checked.

    `only` {slug, or the account of one with no profile: {start_time}} judges those runs of those players: no
    rule is added for relies, and the build-wide shop figures are left to the caller, which has every run's
    tally (tools/scoped_check.py). `keep`, a dict, gets {(rule, slug): partial} and {(RUN_TALLY, slug): tallies}."""
    data = Path(data)
    deadline = None if budget is None else time.monotonic() + budget
    names = with_relied(rule_names or BY_NAME, RULES) if only is None else set(rule_names)
    if since is not None:
        names -= left_out_by_since(names)
    jobs = [(data, account, slug, names, since, None if only is None else only[slug or account], keep is not None)
            for account, slug in players(data) if only is None or (slug or account) in only]
    results, late = _player_results(jobs, game, workers, deadline)
    checked, passed, found, totals, partials = Counter(), Counter(), [], Counter(), {}
    for c, p, f, t, v in results:
        checked += c
        passed += p
        found += f
        totals.update(t)
        partials.update(v)
    if keep is not None:
        keep.update(partials)
    left = {r.name for r in RULES if r.name in names and r.finish}
    left |= names & {"shop_replay", "card_replay", "shop_log", "card_table", "answer_key", "site_totals"}
    if late:
        left = names  # no rule has seen every player
    else:
        try:
            with _alarm(deadline):
                for rule in RULES:
                    if rule.finish and rule.name in names:
                        # a player the rule raised on is missing from what its finish would add up
                        if not (rule.partial and any(k[0] == CRASHED and k[1] == rule.name
                                                     for k in checked if isinstance(k, tuple))):
                            _finish(data, rule, {slug: v for (name, slug), v in partials.items() if name == rule.name},
                                    checked, passed, found)
                        left.discard(rule.name)
                if "shop_replay" in names:
                    with _guarded(checked, "shop_replay"):
                        if only is None:
                            found += replay_findings(checked)
                    left.discard("shop_replay")
                if "card_replay" in names:
                    with _guarded(checked, "card_replay"):
                        if only is None:
                            found += card_replay_findings(checked)
                    left.discard("card_replay")
                if "shop_log" in names:
                    with _guarded(checked, "shop_log"):
                        if only is None:
                            found += shop_log_findings(checked)
                    left.discard("shop_log")
                if "card_table" in names:
                    with _guarded(checked, "card_table"):
                        if CARD_SHOP.is_file():
                            compared, agreeing, f = card_table_findings(game or the_game())
                            checked["card_table"] += compared
                            passed["card_table"] += agreeing
                            found.extend(f)
                    left.discard("card_table")
                if "answer_key" in names:
                    with _guarded(checked, "answer_key"):
                        c, p, f = check_key(data, since, only)
                        checked.update(c)
                        passed.update(p)
                        found.extend(f)
                    left.discard("answer_key")
                if "site_totals" in names and not any(isinstance(k, tuple) and k[:2] == (CRASHED, "site_totals")
                                                      for k in checked):
                    with _guarded(checked, "site_totals"):
                        stats = read_gz(data / "users" / "_stats.json.gz")
                        path = data / "users" / "_stats_acts.json.gz"
                        acts = read_gz(path) if path.is_file() else None  # missing is a failure
                        candidates = [k for k in totals if isinstance(k, tuple) and k[0] == "fastestWin"]
                        compared, notes = compare_totals(stats, acts, totals)
                        found.extend(notes)
                        for key, got, want in itertools.chain(compared, slot_identities(stats, acts),
                                                              fastest_wins(stats, candidates)):
                            checked["site_totals"] += 1
                            if got == want or (key.endswith("minutes") and abs(got - want) <= 0.5):
                                passed["site_totals"] += 1
                            else:
                                found.append({"rule": "site_totals", "run": "_stats", "ts": None, "version": "all",
                                              "field": key, "published": got, "expected": want, "exception": None,
                                              "unjudged": None})
                left.discard("site_totals")
                left = set()
        except TimeUp:
            pass
    for name in left:
        checked[UNFINISHED, name] += 1
    _judge_relied(names, checked, passed, found)
    return checked, passed, found


def _item(f):
    """What one finding counts as: a run, or for the site totals one figure."""
    return f["run"], f["ts"] if f["ts"] is not None else f["field"]


def failures(found):
    """The new failures: a known mistake on the site is counted by known_mistakes instead."""
    return [f for f in found if not f["exception"] and not f["unjudged"] and not f.get("known")]


def stale(found):
    """The rows that do not match a file built before the data was rebuilt: neither passed nor proven wrong,
    so a check holding one does not pass."""
    return [f for f in found if f.get("stale")]


def known_mistakes(found):
    """{(rule, reason): runs} of the rows that are a known mistake on the site."""
    runs = defaultdict(set)
    for f in found:
        if f.get("known"):
            runs[f["rule"], f["known"]].add(_item(f))
    return {key: len(items) for key, items in sorted(runs.items())}


def unproven_share(rule_names, checked, check_least=False):
    """(unsure, all rows) of the card verdict when too large a share is unproven, else None."""
    if not check_least or "card_verdict" not in rule_names:
        return None
    unsure = checked[CARD_VERDICT, "unsure"]
    rows = unsure + checked[CARD_VERDICT, "replayed"] + checked[CARD_VERDICT, "by rule or bounds"]
    return (unsure, rows) if rows >= CARD_UNSURE_FROM and unsure > rows * CARD_UNSURE_MOST else None


def short_compared(rule, checked, scale=1):
    """(label, count, fewest) of each of the rule's `compared` counts that is below its fewest times `scale`."""
    return [(label, checked[COMPARED, rule.name, what], least) for what, label, least in rule.compared
            if checked[COMPARED, rule.name, what] < least * scale]


def unchecked(rule_names, checked, check_least=False, scale=1):
    """The rules among rule_names that checked nothing without an excuse, and with check_least (for a
    check of the full data) those that checked fewer items than their `least` times `scale`. A skipped rule that
    checked nothing is excused, and one that raised or ran out of time is reported as that instead. relic_rolls is excused while no
    run has a chest log, or while every run that has one was quit before the game saved the chest;
    damage_owner while no multiplayer run publishes a fight's damage by seat; shop_log while no run has a shop log
    with a visit on a floor the run file filled in; card_table without card_shop.json."""
    skipped = {k[1] for k in checked if isinstance(k, tuple) and k[0] == SKIPPED}
    broken = {k[1] for k in checked if isinstance(k, tuple) and k[0] in (CRASHED, UNFINISHED)}
    empty = [r.name for r in RULES if r.name in rule_names and r.name not in broken
             and (not checked[r.name] and r.name not in skipped
                  or check_least and (0 < checked[r.name] < r.least * scale
                                      or checked[r.name] and short_compared(r, checked, scale)))]
    if "relic_rolls" in empty and checked[ROLLS_LOGGED, "runs"] == checked[ROLLS_LOGGED, "quit before the save"]:
        empty.remove("relic_rolls")
    if "damage_owner" in empty and not checked[OWNER, "runs with shares"]:
        empty.remove("damage_owner")
    if "shop_log" in empty and checked[SHOPLOG, "runs"] == checked[SHOPLOG, "all blank"]:
        empty.remove("shop_log")
    if "card_table" in empty and not CARD_SHOP.is_file():
        empty.remove("card_table")
    if "card_verdict" not in empty and unproven_share(rule_names, checked, check_least):
        empty.append("card_verdict")
    return empty


def report(rule_names, checked, passed, found, check_least=False):
    lines = [f"{'rule':<15} {'checked':>8} {'passed':>8} {'excepted':>8} {'unjudged':>8} {'known':>8} {'bad runs':>8} {'players':>7}"]
    unexplained = defaultdict(list)
    for f in failures(found):
        unexplained[f["rule"]].append(f)
    for rule in RULES:
        if rule.name not in rule_names:
            continue
        mine = [f for f in found if f["rule"] == rule.name]
        excepted = {_item(f) for f in mine if f["exception"]}
        # a whole-site reason says how many rows it stands for
        unjudged = {_item(f) for f in mine if f["unjudged"] and f["run"] != "site"}
        site_rows = sum(getattr(f["unjudged"], "rows", 1) for f in mine if f["unjudged"] and f["run"] == "site")
        known = {_item(f) for f in mine if f.get("known")}
        runs = {_item(f) for f in unexplained[rule.name]}
        relied = sum(v for k, v in checked.items() if isinstance(k, tuple) and k[:2] == (RELIED, rule.name))
        lines.append(f"{rule.name:<15} {checked[rule.name]:>8} {passed[rule.name]:>8} {len(excepted):>8} "
                     f"{len(unjudged) + site_rows + relied:>8} {len(known):>8} {len(runs):>8} "
                     f"{len({r[0] for r in runs}):>7}")
    for kind, label in (("exception", "known exception"), ("unjudged", "not judged")):
        for (rule, why), n in sorted(Counter((f["rule"], f[kind]) for f in found if f[kind]).items()):
            lines.append(f"{label}, {rule}: {why}: {n}")
    lines += [f"not judged, {k[1]}: {k[2]} did not pass: {n}"
              for k, n in sorted((k, v) for k, v in checked.items() if isinstance(k, tuple) and k[0] == RELIED)]
    lines += [f"known mistake on the site, not passed, {rule}: {why}: {n} runs"
              for (rule, why), n in known_mistakes(found).items()]
    if "log_coverage" in rule_names:
        lines += [f"runs with records whose log lacks a fight, mod {key[1]}: {n}"
                  for key, n in sorted((k, v) for k, v in checked.items()
                                       if isinstance(k, tuple) and k[0] == LACKS_FIGHT)]
    if "shop_replay" in rule_names:
        lines += _replay_lines(checked)
    lines += _card_lines(rule_names, checked)
    if "shop_afford" in rule_names:
        lines.append("shop afford, shelf rows: " + ", ".join(
            f"{checked[AFFORD, k]} {k}" for k in ("proved", "failed", "unproved", "price_unknown")))
    if "shop_log" in rule_names:
        lines.append("shop log, visits: " + ", ".join(
            f"{checked[SHOPLOG, k]} {k}" for k in ("used", "not used", "prices compared"))
            if checked[SHOPLOG, "runs"] else "nothing to check, no run has a shop log: shop_log")
    lines += balances.report_lines(rule_names, checked, check_least)
    if "card_table" in rule_names and not CARD_SHOP.is_file():
        lines.append("nothing to check, no card_shop.json: card_table")
    lines += [f"energy ledger, {key[1]}: {n}"
              for key, n in sorted((k, v) for k, v in checked.items() if isinstance(k, tuple) and k[0] == LEDGER)]
    lines += [f"{key[0]}, {key[1]}: {n}"
              for key, n in sorted((k, v) for k, v in checked.items()
                                   if isinstance(k, tuple) and k[0] in (ROLLS_DROPPED, ROLLS_REPLAY))]
    if "damage_owner" in rule_names:
        names = ["owned directly", *(f"owned by {k}" for k in OWNER_SOURCES),
                 *(f"unowned, {why}" for why in OWNER_REASONS)]
        lines += [f"{OWNER} HP, {n}: {float(checked[OWNER, n]):.0f}" for n in names]
    lines += [f"{UNSIGNED_RISE}: {f['run']} {f['ts']} fight {at['fight']} turn {at['turn']} seat {at['seat']}"
              for f in found if f["unjudged"] == UNSIGNED_RISE for at in [f["expected"]]]
    lines += [f"final versions, {key[1]}: {n}"
              for key, n in sorted((k, v) for k, v in checked.items() if isinstance(k, tuple) and k[0] == FINAL)]
    lines += [f"{f['exception']}: {f['run']} {f['ts']} {f['field']}: {f['published']}"
              for f in found if f["exception"] == UNLOGGED_LOSS]
    lines += [f"skipped, {key[1]}: {key[2]}: {n}"
              for key, n in sorted((k, v) for k, v in checked.items() if isinstance(k, tuple) and k[0] == SKIPPED)]
    empty = unchecked(rule_names, checked, check_least)
    if "relic_rolls" in rule_names and not checked["relic_rolls"] and "relic_rolls" not in empty:
        why = ("every run with a chest log was quit before the chest was saved" if checked[ROLLS_LOGGED, "runs"]
               else "no run has a chest log")
        lines.append(f"nothing to check, {why}: relic_rolls")
    unproven = unproven_share(rule_names, checked, check_least)
    if unproven:
        lines.append(f"FAILED, too many rows unproven: card_verdict: {unproven[0]} of {unproven[1]}, at most "
                     f"{CARD_UNSURE_MOST:.2%}")
    for name in empty:
        if name == "card_verdict" and unproven:
            continue
        if not checked[name]:
            lines.append(f"FAILED, nothing checked: {name}")
        elif BY_NAME[name].compared:
            lines += [f"FAILED, too few checked: {name}: {label}: {n} of at least {least}"
                      for label, n, least in short_compared(BY_NAME[name], checked)]
        else:
            lines.append(f"FAILED, too few checked: {name}: {checked[name]} of at least {BY_NAME[name].least}")
    crashed = sorted((k[1], k[2], v) for k, v in checked.items() if isinstance(k, tuple) and k[0] == CRASHED)
    lines += [f"FAILED, {CRASHED}: {name}: {where}: {n}" for name, where, n in crashed]
    late = sorted(k[1] for k in checked if isinstance(k, tuple) and k[0] == UNFINISHED)
    if late:
        lines.append(f"FAILED, ran out of time, unfinished: {', '.join(late)}")
    lines += [f"FAILED, could not judge, {f['unjudged']}: {f['rule']}: {f['field']}: shown "
              f"{str(f['published'])[:80]}, expected {str(f['expected'])[:80]}" for f in stale(found)]
    for rule in RULES:
        by_version = defaultdict(dict)
        for f in unexplained.get(rule.name, []):
            by_version[f["version"]].setdefault(_item(f), f)
        if not by_version:
            continue
        lines.append(f"\n{rule.name}: {rule.field} vs {rule.truth}")
        for version, runs in sorted(by_version.items(), key=lambda kv: -len(kv[1])):
            examples = "; ".join(f"{f['run']} {f['ts'] or f['field']}" for f in list(runs.values())[:3])
            lines.append(f"  {version}: {len(runs)} (e.g. {examples})")
    return "\n".join(lines), bool(empty or crashed or late or stale(found)) or any(unexplained.values())


def timing_lines(checked):
    """The slowest rules, by time summed over the workers. It decides nothing."""
    spent = sorted(((v, k[1]) for k, v in checked.items() if isinstance(k, tuple) and k[0] == SECONDS), reverse=True)
    return "\n".join(["slowest rules (seconds, all workers)"]
                     + [f"  {name:<20} {seconds:>8.2f}" for seconds, name in spent[:10]]
                     + [f"  {'total':<20} {sum(s for s, _ in spent):>8.2f}"])


# -- Diff ---------------------------------------------------------------------

def flatten(value, prefix=""):
    if isinstance(value, dict) and value:
        for k, v in value.items():
            yield from flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, list) and value:
        for i, v in enumerate(value):
            yield from flatten(v, f"{prefix}[{i}]")
    else:
        yield prefix, value


def snapshot(folder):
    """{run: published record} of a folder of published files, plus the site totals."""
    users = Path(folder) / "users" if (Path(folder) / "users").is_dir() else Path(folder)
    out = {}
    for path in users.glob("*/" + MONTHS):
        for r in read_gz(path)["runs"]:
            out[f"{path.parent.name} {r.get('ts')}"] = r
    if (users / "_stats.json.gz").is_file():
        out["_stats"] = read_gz(users / "_stats.json.gz")
    if not out:
        raise SystemExit(f"nothing published found under {folder}")
    return out


def diff(old, new):
    a, b = snapshot(old), snapshot(new)
    changes = []
    for run in sorted(set(a) | set(b)):
        if run not in a or run not in b:
            changes.append({"run": run, "field": "(run)", "old": "present" if run in a else None,
                            "new": "present" if run in b else None})
        elif a[run] != b[run]:
            x, y = dict(flatten(a[run])), dict(flatten(b[run]))
            changes += [{"run": run, "field": k, "old": x.get(k), "new": y.get(k)}
                        for k in sorted(set(x) | set(y)) if x.get(k) != y.get(k) or (k in x) != (k in y)]
    return changes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--data", type=Path, help="pinned data folder (raw/, ids/, users/), read only")
    what.add_argument("--diff", nargs=2, metavar=("OLD", "NEW"), help="list what changed between two published folders")
    ap.add_argument("--rule", action="append", choices=sorted(BY_NAME), help="run only this rule (repeatable)")
    ap.add_argument("--since", help="only runs started on or after this date (YYYY-MM-DD, UTC); skips site_totals "
                                    "and answer_key")
    ap.add_argument("--out", type=Path, default=ROOT / "local_data" / "check_published.json")
    ap.add_argument("--changed", metavar="BASE", help="run only the rules whose inputs differ from the merge base "
                                                      "with this git ref")
    ap.add_argument("--list", action="store_true", help="with --changed: print the rules chosen and why, run nothing")
    ap.add_argument("--budget", type=float, metavar="SECONDS",
                    help=f"fail when the check takes longer (with --changed: {CHANGED_BUDGET} unless given; 0 for none)")
    args = ap.parse_args(argv)
    if args.changed and (args.rule or args.diff):
        ap.error("--changed goes with --data, without --rule")
    if args.list and not args.changed:
        ap.error("--list goes with --changed")
    if args.budget is None and args.changed and not args.list:
        args.budget = CHANGED_BUDGET
    if args.budget:
        return run_within(args.budget, [__file__, *(sys.argv[1:] if argv is None else argv)])
    out = args.out.resolve()
    for folder in [args.data] if args.data else args.diff:
        if Path(folder).resolve() in out.parents:
            ap.error("--out must be outside the folders being read")
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.diff:
        changes = diff(*args.diff)
        out.write_text(json.dumps(changes), encoding="utf-8")
        for c in changes[:40]:
            print(f"{c['run']}  {c['field']}  {json.dumps(c['old'])[:60]} -> {json.dumps(c['new'])[:60]}")
        print(f"{len(changes)} changed values in {len({c['run'] for c in changes})} runs; all in {out}")
        return 1 if changes else 0
    since = None
    if args.since:
        since = datetime.datetime.fromisoformat(args.since).replace(tzinfo=datetime.timezone.utc).timestamp()
    names, stale = with_relied(args.rule or BY_NAME, RULES), set()
    if args.changed:
        record = worktree_setup.main_checkout(ROOT) / HASHES
        names, stale = select_changed(args.data, ROOT, args.changed, RULES, record)
        if args.list:
            return 0
        if not names:
            return 1 if stale else 0
    if since is not None:
        out_of_range = left_out_by_since(names) | (set() if args.rule else names & {"answer_key"})
        names -= out_of_range
        if out_of_range:
            print(f"left out with --since, their figures are all-time: {', '.join(sorted(out_of_range))}")
    avoid_cpu0()
    checked, passed, found = check(args.data, None, names, since, max(1, min((os.cpu_count() or 2) - 1, 11)))
    out.write_text(json.dumps([{**f, "run": f["run"] if f["ts"] is None else f"{f['run']} {f['ts']}"}
                               for f in found]), encoding="utf-8")
    text, failed = report(names, checked, passed, found, check_least=since is None and not args.rule)
    print(text)
    print("\n" + timing_lines(checked))
    print(f"\nevery failure: {out}")
    return 1 if failed or stale else 0


if __name__ == "__main__":
    sys.exit(main())
