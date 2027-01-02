"""Tests for the ingest Lambda's core, with Steam and S3 stubbed out.

    infra\\.venv\\Scripts\\python.exe -m unittest discover infra/tests

The round-trip test uses real .run files from this machine's STS2 history
when there are any, and is skipped otherwise.
"""
import hashlib
import ast
import contextlib
import gzip
import io
import json
import logging
from unittest import mock
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
import urllib.parse
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "infra" / "lambda" / "ingest"), str(REPO / "tools"), str(REPO / "tools" / "power_curve")]

import handler  # noqa: E402
import run  # noqa: E402
import validate_parser  # noqa: E402
import digest_html  # noqa: E402
import known_mods  # noqa: E402
import rejects  # noqa: E402
import snapshots  # noqa: E402
import health  # noqa: E402
import feedback  # noqa: E402
import fixture_ids  # noqa: E402

_IDS = fixture_ids.table("ENCOUNTER.SHOP", "ENCOUNTER.TOAD", "ENCOUNTER.X", "EVENT.BUTT_WALL")  # made-up IDs of these fixtures


def setUpModule():
    _IDS.start()


def tearDownModule():
    _IDS.stop()


STEAM_ID = "76561198000000001"
NOW = 1_800_000_000.0
ALLOWED = ["https://slay-my-stats.com/"]


def openid_params(steam_id=STEAM_ID, issued=NOW - 60, nonce_suffix="abc", **overrides):
    stamp = datetime.fromtimestamp(issued, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ident = f"https://steamcommunity.com/openid/id/{steam_id}"
    p = {
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.mode": "id_res",
        "openid.op_endpoint": handler.STEAM_OPENID_ENDPOINT,
        "openid.claimed_id": ident,
        "openid.identity": ident,
        "openid.return_to": "https://slay-my-stats.com/upload",
        "openid.response_nonce": stamp + nonce_suffix,
        "openid.assoc_handle": "1234567890",
        "openid.signed": "signed,op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle",
        "openid.sig": "c2ln",
    }
    p.update(overrides)
    return p


def steam_says(valid=True):
    calls = []

    def post(params):
        calls.append(params)
        return "ns:http://specs.openid.net/auth/2.0\nis_valid:" + ("true" if valid else "false") + "\n"
    post.calls = calls
    return post


def body_of(*runs):
    return gzip.compress("\n".join(json.dumps(r) for r in runs).encode())


class MemStore:
    def __init__(self):
        self.objects = {}  # key -> (bytes, mtime, etag, meta)
        self.puts = 0
        self.clock = 0.0

    def get(self, key):
        return self.objects.get(key)

    def put(self, key, data, metadata, if_match):
        cur = self.objects.get(key)
        if (cur[2] if cur else None) != if_match:
            raise handler.StoreConflict()
        self.puts += 1
        self.objects[key] = (data, self.clock, f"etag{self.puts}", dict(metadata))

    def delete(self, key, if_match=None):
        if if_match is not None and (self.objects[key][2] if key in self.objects else None) != if_match:
            raise handler.StoreConflict()
        self.objects.pop(key, None)

    def list(self, prefix):
        return [k for k in self.objects if k.startswith(prefix)]

    def list_sizes(self, prefix, limit):
        return [(k, len(self.objects[k][0])) for k in sorted(self.list(prefix))[:limit]]

    def list_modified(self, prefix):
        return [(k, self.objects[k][1]) for k in self.objects if k.startswith(prefix)]

    def etag(self, key):
        return self.objects[key][2] if key in self.objects else None

    def json(self, key):
        return json.loads(gzip.decompress(self.objects[key][0]))

    def slug(self, steam_id=STEAM_ID):
        return self.json(handler.id_key(steam_id))["slug"]

    def profile(self, steam_id=STEAM_ID):
        return self.json(handler.blob_key(self.slug(steam_id)))

    def runs(self, steam_id=STEAM_ID):
        slug = self.slug(steam_id)
        return [r for _, runs in handler.stored_months(self, slug, self.profile(steam_id)) for r in runs]

    def months(self, slug="mrbean"):
        """The month files stored for a profile."""
        prefix = f"users/{slug}/"
        return sorted(k[len(prefix):-len(".json.gz")] for k in self.objects if k.startswith(prefix) and not k.startswith(prefix + "_"))

    def index(self):
        return self.json(handler.INDEX_KEY)["players"]


def named(name):
    return lambda steam_id: name


def minimal_run(start_time, **extra):
    """The smallest raw .run shape parse_run_data accepts."""
    r = {
        "start_time": start_time, "run_time": 1200, "ascension": 3, "win": True,
        "was_abandoned": False, "killed_by_encounter": "NONE.NONE", "seed": "ABC123",
        "build_id": "v0.99.1", "game_mode": "standard",
        "players": [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}],
        "map_point_history": [[{}, {}, {}]],
    }
    r.update(extra)
    return r


def multiplayer_run(start_time, round_ids=False):
    """A two-player run where the uploader (STEAM_ID) is *not* index 0.

    Each player buys a different card at one shop node, so a parser that reads
    player_stats[0] attributes the other player's card (ANGER) to the uploader
    instead of the uploader's own (SNAKEBITE). The other per-player fields
    (HP, gold) differ too, so they can be checked the same way.

    round_ids=True writes the IDs the way some game builds do -- as float64,
    which rounds the last digits -- to exercise the numeric ID match.
    """
    # Far enough from STEAM_ID that float64 rounding can't merge the two IDs.
    other_id = "76561198099999999"

    def ident(steam_id):
        return int(float(steam_id)) if round_ids else steam_id

    def player(pid, char):
        return {"id": pid, "character": char, "deck": [], "relics": []}

    def stats(pid, card, hp, gold):
        return {
            "player_id": pid, "current_hp": hp, "max_hp": 80, "damage_taken": 10,
            "hp_healed": 0, "gold_gained": gold, "gold_spent": 0, "current_gold": gold,
            "card_choices": [{"card": {"id": card}, "was_picked": True}],
            "cards_gained": [{"id": card}],
        }

    node = {
        "map_point_type": "shop",
        "rooms": [{"model_id": "ENCOUNTER.SHOP", "turns_taken": 0}],
        "player_stats": [stats(ident(other_id), "CARD.ANGER", 55, 999),
                         stats(ident(STEAM_ID), "CARD.SNAKEBITE", 70, 100)],
    }
    players = [player(ident(other_id), "CHARACTER.IRONCLAD"),
               player(ident(STEAM_ID), "CHARACTER.SILENT")]
    return minimal_run(start_time, players=players, map_point_history=[[node, {}, {}]])


def shop_run(start_time, bought=("CARD.SNAKEBITE",), shelf=("CARD.ANGER",)):
    """A solo run with one shop node.

    The shop's shelf is listed in card_choices with was_picked false; the card
    actually bought is in cards_gained. A parser reading only card_choices
    reports no buys.
    """
    node = {
        "map_point_type": "shop",
        "rooms": [{"model_id": "ENCOUNTER.SHOP", "turns_taken": 0}],
        "player_stats": [{
            "player_id": 1, "current_hp": 70, "max_hp": 80, "gold_spent": 100,
            "card_choices": [{"card": {"id": cid}, "was_picked": False} for cid in shelf],
            "cards_gained": [{"id": cid} for cid in bought],
        }],
    }
    return minimal_run(start_time, map_point_history=[[node, {}, {}]])


def nonoffer_run(start_time):
    """A run whose nodes hand over cards without ever offering a choice.

    An event option that grants a card, and a rest-site CLONE that duplicates
    one already in the deck. Both land in cards_gained; neither records a card
    offer, so neither may count as a pick. This is the shape a future game
    version could add more of -- things that look like picks but aren't.
    """
    event = {
        "map_point_type": "unknown",
        "rooms": [{"model_id": "EVENT.BYRDONIS_NEST", "turns_taken": 0}],
        "player_stats": [{
            "player_id": 1, "current_hp": 70, "max_hp": 80,
            "event_choices": [{"title": {"key": "BYRDONIS_NEST.pages.INITIAL.options.TAKE.title",
                                         "table": "events"}, "variables": {}}],
            "cards_gained": [{"id": "CARD.BYRDONIS_EGG"}],
        }],
    }
    rest = {
        "map_point_type": "rest_site",
        "rooms": [],
        "player_stats": [{
            "player_id": 1, "current_hp": 40, "max_hp": 80,
            "rest_site_choices": ["CLONE"],
            "cards_gained": [{"id": "CARD.POMMEL_STRIKE"}, {"id": "CARD.POMMEL_STRIKE"}],
        }],
    }
    return minimal_run(start_time, map_point_history=[[event, rest, {}]])


class ShopPriceBound(unittest.TestCase):
    def test_gold_held_only_during_a_purchase_buys_nothing(self):
        # Lucky Fysh: 37 paid and 15 gained on one card, so the gain is never held on top of the arrival gold.
        fysh = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}],
                "player_stats": [{"current_gold": 140, "relic_choices": [{"choice": "RELIC.LUCKY_FYSH",
                                                                          "was_picked": True}]}]}
        # The relic asks 149 to 201; arrival gold is the gold left plus 22.
        for left, want in ((118, "gold"), (165, "price_unknown"), (202, None)):
            first = {**fysh, "player_stats": [{**fysh["player_stats"][0], "current_gold": left + 22}]}
            shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
                    "player_stats": [{"current_gold": left, "gold_spent": 37, "gold_gained": 15,
                                      "cards_gained": [{"id": "CARD.ANGER"}],
                                      "relic_choices": [{"choice": "RELIC.ANCHOR", "was_picked": False}]}]}
            parsed = run.parse_run_data({"start_time": 1, "build_id": "v0.116.0", "ascension": 0,
                                         "players": [{"character": "CHARACTER.IRONCLAD"}],
                                         "map_point_history": [[first, shop]]})
            [row] = parsed["relicsOffered"]["RELIC.ANCHOR"]
            with self.subTest(left=left):
                self.assertEqual(row.get("void"), want)

    def test_lucky_fysh_gold_is_cancelled_once_per_purchase_not_per_copy(self):
        # One 23 card giving several copies pays 15 each, and all but 23 of it stays.
        for held, hoarder, start, copies, most in ((["RELIC.BING_BONG"], False, 145, 2, 152), ([], True, 135, 3, 157)):
            ps = {"current_gold": start + 15 * copies - 23, "gold_spent": 23, "gold_gained": 15 * copies,
                  "cards_gained": [{"id": "CARD.ANGER"}] * copies}
            with self.subTest(copies=copies):
                got = run._gold_range(ps, start, 0, {"RELIC.LUCKY_FYSH", *held}, hoarder)
                self.assertEqual(got, (start, most))

    def test_lucky_fysh_gold_is_kept_when_the_copies_cannot_be_told(self):
        ps = {"current_gold": 100, "gold_spent": 200, "gold_gained": 45,
              "cards_gained": [{"id": "CARD.ANGER"}] * 3,
              "relic_choices": [{"choice": "RELIC.ORRERY", "was_picked": True}]}
        self.assertEqual(run._gold_range(ps, 255, 0, {"RELIC.LUCKY_FYSH"}), (255, 300))


class ShopWithNoVerdict(unittest.TestCase):
    def voids(self, held, before, ps, relic="RELIC.ANCHOR"):
        first = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}], "player_stats": [
            {"current_gold": before, "relic_choices": [{"choice": r, "was_picked": True} for r in held]}]}
        shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [
            {**ps, "card_choices": [{"card": {"id": "CARD.BASH"}, "was_picked": False}],
             "relic_choices": [{"choice": relic, "was_picked": False}]}]}
        parsed = run.parse_run_data({"start_time": 1, "build_id": "v0.116.0", "ascension": 0,
                                     "players": [{"character": "CHARACTER.IRONCLAD"}],
                                     "map_point_history": [[first, shop]]})
        return [parsed["cardsOffered"]["CARD.BASH"][0].get("void"),
                parsed["relicsOffered"][relic][0].get("void")]

    def test_no_verdict_where_the_gold_or_the_shelf_proves_none(self):
        unknown = ["price_unknown", "price_unknown"]
        for name, got in (
                ("Parasol", self.voids(["RELIC.LORDS_PARASOL"], 500, {"current_gold": 500})),
                ("unbalanced", self.voids([], 500, {"current_gold": 900})),
                ("unpaid relic gold", self.voids(["RELIC.LUCKY_FYSH"], 500, {
                    "current_gold": 500, "cards_gained": [{"id": "CARD.ANGER"}]}))):
            with self.subTest(name):
                self.assertEqual(got, unknown)

    def test_another_mods_relic_has_no_price_to_judge(self):
        got = self.voids([], 500, {"current_gold": 500}, relic="RELIC.SOMEONE_ELSES")
        self.assertEqual(got[1], "price_unknown")


class VerifyOpenIdTests(unittest.TestCase):
    def verify(self, params, post=None):
        return handler.verify_openid(params, ALLOWED, now=NOW, post=post or steam_says())

    def assertRejected(self, params, code="bad_openid", post=None):
        with self.assertRaises(handler.IngestError) as cm:
            self.verify(params, post)
        self.assertEqual(cm.exception.code, code)

    def test_valid(self):
        post = steam_says()
        self.assertEqual(self.verify(openid_params(), post), STEAM_ID)
        self.assertEqual(post.calls[0]["openid.mode"], "check_authentication")
        self.assertEqual(post.calls[0]["openid.sig"], "c2ln")

    def test_steam_says_invalid(self):
        self.assertRejected(openid_params(), post=steam_says(False))

    def test_wrong_mode(self):
        self.assertRejected(openid_params(**{"openid.mode": "cancel"}))

    def test_wrong_endpoint(self):
        self.assertRejected(openid_params(**{"openid.op_endpoint": "https://evil.example/openid/login"}))

    def test_identity_mismatch(self):
        self.assertRejected(openid_params(**{"openid.identity": "https://steamcommunity.com/openid/id/76561198000000002"}))

    def test_bad_claimed_id(self):
        self.assertRejected(openid_params(**{"openid.claimed_id": "https://steamcommunity.com.evil/openid/id/1",
                                             "openid.identity": "https://steamcommunity.com.evil/openid/id/1"}))

    def test_other_sites_return_to(self):
        # An assertion another site obtained for its own users must not work here.
        self.assertRejected(openid_params(**{"openid.return_to": "https://other-site.example/login"}))
        self.assertRejected(openid_params(**{"openid.return_to": "https://slay-my-stats.com.evil.example/"}))
        self.assertRejected(openid_params(**{"openid.return_to": "https://slay-my-stats.com@evil.example/"}))
        self.assertRejected(openid_params(**{"openid.return_to": "http://slay-my-stats.com/"}))
        self.assertRejected(openid_params(**{"openid.return_to": "garbage"}))

    def test_localhost_port_must_match(self):
        allowed = ["http://localhost:8123"]
        ok = openid_params(**{"openid.return_to": "http://localhost:8123/upload"})
        self.assertEqual(handler.verify_openid(ok, allowed, now=NOW, post=steam_says()), STEAM_ID)
        for bad in ("http://localhost:8123.evil.example/", "http://localhost:9999/"):
            with self.assertRaises(handler.IngestError):
                handler.verify_openid(openid_params(**{"openid.return_to": bad}), allowed, now=NOW, post=steam_says())

    def test_unsigned_return_to(self):
        self.assertRejected(openid_params(**{"openid.signed": "signed,op_endpoint,claimed_id,identity,response_nonce"}))

    def test_expired(self):
        self.assertRejected(openid_params(issued=NOW - 31 * 60), code="signin_expired")

    def test_future_nonce(self):
        self.assertRejected(openid_params(issued=NOW + 10 * 60))

    def test_garbage_nonce(self):
        self.assertRejected(openid_params(**{"openid.response_nonce": "yesterday"}))

    def test_steam_down(self):
        def post(_):
            raise OSError("timed out")
        self.assertRejected(openid_params(), code="steam_unreachable", post=post)

    def test_local_checks_skip_steam(self):
        post = steam_says()
        self.assertRejected(openid_params(**{"openid.mode": "cancel"}), post=post)
        self.assertEqual(post.calls, [])


class BodyTests(unittest.TestCase):
    def test_bad_gzip(self):
        with self.assertRaises(handler.IngestError) as cm:
            list(handler.iter_upload_lines(b"not gzip"))
        self.assertEqual(cm.exception.code, "bad_body")

    def test_truncated(self):
        with self.assertRaises(handler.IngestError):
            list(handler.iter_upload_lines(body_of(minimal_run(1700000000))[:-10]))

    def test_lines_and_blank_lines(self):
        lines = list(handler.iter_upload_lines(gzip.compress(b'{"a":1}\n\n{"b":2}\n')))
        self.assertEqual(lines, [b'{"a":1}', b'{"b":2}'])

    def test_decompression_bomb(self):
        # A small body that inflates past the cap: must be cut off, not inflated.
        # (The cap is lowered here so the test doesn't inflate gigabytes.)
        bomb = gzip.compress(b"\n" * (30 * 1024 * 1024), compresslevel=9)
        old = handler.MAX_DECOMPRESSED_BYTES
        handler.MAX_DECOMPRESSED_BYTES = 10 * 1024 * 1024
        try:
            with self.assertRaises(handler.IngestError) as cm:
                for _ in handler.iter_upload_lines(bomb):
                    pass
        finally:
            handler.MAX_DECOMPRESSED_BYTES = old
        self.assertEqual(cm.exception.code, "too_large")

    def test_long_line_is_read_whole(self):
        # Size is capped at the S3 front door, not per line: a 12 MB run (real
        # mod uploads reach that) comes through in one piece.
        line = b"x" * (12 * 1024 * 1024)
        self.assertEqual(list(handler.iter_upload_lines(gzip.compress(line + b"\n{}"))), [line, b"{}"])


class SafetyTests(unittest.TestCase):
    def test_allows_real_shapes(self):
        self.assertTrue(handler.check_safe({"character": "IRONCLAD", "floors": [1, 2.5, None, True], 3: {"x": "CARD.STRIKE_R"}}))

    def test_rejects_markup(self):
        for bad in ["<img src=x onerror=alert(1)>", "a b", "\"quote", "x" * 81, "é"]:
            self.assertFalse(handler.check_safe({"k": bad}), bad)
            self.assertFalse(handler.check_safe({bad: 1}), bad)

    def test_rejects_non_finite_and_huge(self):
        self.assertFalse(handler.check_safe(float("nan")))
        self.assertFalse(handler.check_safe(float("inf")))
        self.assertFalse(handler.check_safe(2 ** 60))

    def test_rejects_deep_nesting(self):
        v = 1
        for _ in range(handler.MAX_DEPTH + 2):
            v = [v]
        self.assertFalse(handler.check_safe(v))


def fake_presign(key, max_bytes, expires):
    return {"url": "https://s3.example/", "fields": {"key": key, "Content-Type": "application/gzip"}}


class Uploads:
    """Drives an upload end to end: authorize, the browser's POST to S3 (a
    plain put here), then the S3 event's processing."""
    def setUp(self):
        self.store = MemStore()

    def authorize(self, now=NOW, ip="203.0.113.7", steam_id=STEAM_ID):
        return handler.authorize(steam_id, ip, self.store, fake_presign, now=now)

    def process(self, key, now=NOW, name="Mr. Bean!"):
        return handler.process_upload(key, self.store, now=now, lookup_name=named(name))

    def ingest(self, body, now=NOW, name="Mr. Bean!", ip="203.0.113.7", **kw):
        auth = self.authorize(now=now, ip=ip, **kw)
        key = auth["fields"]["key"]
        self.store.put(key, body, {}, None)
        self.last_key = key
        return self.process(key, now=now, name=name)

    def stats(self):
        return self.store.json(handler.STATS_KEY)


class AuthorizeTests(Uploads, unittest.TestCase):
    def assertRefused(self, code, **kw):
        with self.assertRaises(handler.IngestError) as cm:
            self.authorize(**kw)
        self.assertEqual(cm.exception.code, code)

    def test_hands_out_one_raw_key(self):
        auth = self.authorize()
        self.assertRegex(auth["fields"]["key"], rf"^raw/{STEAM_ID}/\d{{8}}T\d{{6}}Z-[A-Za-z0-9_-]{{16}}\.ndjson\.gz$")
        self.assertEqual(auth["fields"]["key"], handler.raw_key(STEAM_ID, auth["uploadId"], NOW))
        self.assertEqual((auth["maxBytes"], auth["slug"]), (handler.UPLOAD_MAX_BYTES, None))
        self.assertNotEqual(auth["uploadId"], self.authorize(now=NOW + 120)["uploadId"])

    def test_returns_known_slug(self):
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertEqual(self.authorize(now=NOW + 120)["slug"], "mrbean")

    def test_cooldown(self):
        self.authorize()
        self.assertRefused("cooldown", now=NOW + 10)
        self.authorize(now=NOW + 61)

    def test_ip_limit(self):
        for i in range(handler.IP_UPLOADS_PER_HOUR):
            self.authorize(steam_id=f"7656119800000001{i}", now=NOW + i)
        self.assertRefused("rate_limited", steam_id="76561198000000020", now=NOW + 10)
        # Another address is unaffected, and the window slides.
        self.authorize(steam_id="76561198000000021", ip="198.51.100.1", now=NOW + 10)
        self.authorize(steam_id="76561198000000022", now=NOW + handler.IP_WINDOW_SECONDS + 1)

    CHECK_ID = "76561190000000001"  # secrets-ok: synthetic, below the real account range

    def check_env(self, **over):
        env = patch.dict(os.environ, {"UPLOAD_CHECK_STEAM_ID": self.CHECK_ID, **over})
        env.start()
        self.addCleanup(env.stop)

    def fill_ip(self):
        for i in range(handler.IP_UPLOADS_PER_HOUR):
            self.authorize(steam_id=f"7656119800000001{i}", now=NOW + i)

    def test_upload_check_id_leaves_other_accounts_limited(self):
        self.check_env()
        self.fill_ip()
        self.assertRefused("rate_limited", steam_id="76561198000000020", now=NOW + 10)

    def test_upload_check_id_is_limited_without_the_variable(self):
        with patch.dict(os.environ):
            os.environ.pop("UPLOAD_CHECK_STEAM_ID", None)
            for i in range(handler.IP_UPLOADS_PER_HOUR):
                self.authorize(steam_id=self.CHECK_ID, now=NOW + i * 61)
            self.assertRefused("rate_limited", steam_id=self.CHECK_ID, now=NOW + 600)

    def test_upload_check_id_skips_the_ip_limit_and_bucket(self):
        self.check_env()
        key = handler.ip_limit_key("203.0.113.7")
        for i in range(handler.IP_UPLOADS_PER_HOUR * 3):
            self.authorize(steam_id=self.CHECK_ID, now=NOW + i * 60)
        self.assertIsNone(self.store.get(key))

    def test_upload_check_id_works_on_a_full_ip_bucket(self):
        self.check_env()
        self.fill_ip()
        before = self.store.get(handler.ip_limit_key("203.0.113.7"))
        self.authorize(steam_id=self.CHECK_ID, now=NOW + 10)
        self.assertEqual(self.store.get(handler.ip_limit_key("203.0.113.7")), before)
        self.assertRefused("cooldown", steam_id=self.CHECK_ID, now=NOW + 11)

    def test_upload_check_id_still_needs_to_be_allowed(self):
        self.check_env(ALLOWED_STEAM_IDS=STEAM_ID)
        with self.assertRaises(handler.IngestError) as cm:
            self.authorize(steam_id=self.CHECK_ID)
        self.assertEqual((cm.exception.status, cm.exception.code), (403, "forbidden"))

    def test_ip_limit_is_per_ipv6_block(self):
        self.assertEqual(handler.ip_limit_key("2001:db8:1:2::1"), handler.ip_limit_key("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(handler.ip_limit_key("2001:db8:1:2::1"), handler.ip_limit_key("2001:db8:1:3::1"))
        self.assertNotIn("203.0.113.7", handler.ip_limit_key("203.0.113.7"))

    @patch.dict(os.environ, {"ORIGIN_VERIFY_SHA256": hashlib.sha256(b"s" * 40).hexdigest()})
    def test_viewer_ip_comes_from_cloudfront(self):
        event = {"headers": {"cloudfront-viewer-address": "198.51.100.4:51234", "x-origin-verify": "s" * 40},
                 "requestContext": {"http": {"sourceIp": "192.0.2.1"}}}
        self.assertEqual(handler.viewer_ip(event), "198.51.100.4")
        event["headers"]["cloudfront-viewer-address"] = "2001:db8::7:443"
        self.assertEqual(handler.viewer_ip(event), "2001:db8::7")
        event["headers"]["cloudfront-viewer-address"] = "junk"
        self.assertEqual(handler.viewer_ip(event), "192.0.2.1")

    @patch.dict(os.environ, {"ORIGIN_VERIFY_SHA256": hashlib.sha256(b"s" * 40).hexdigest()})
    def test_viewer_ip_ignores_a_faked_address(self):
        # A direct call to the Function URL: the made-up address doesn't count without the secret.
        event = {"headers": {"cloudfront-viewer-address": "198.51.100.4:51234"},
                 "requestContext": {"http": {"sourceIp": "192.0.2.1"}}}
        self.assertEqual(handler.viewer_ip(event), "192.0.2.1")
        event["headers"]["x-origin-verify"] = "wrong"
        self.assertEqual(handler.viewer_ip(event), "192.0.2.1")
        # The fingerprint itself is not the secret: sending it back proves nothing.
        event["headers"]["x-origin-verify"] = hashlib.sha256(b"s" * 40).hexdigest()
        self.assertEqual(handler.viewer_ip(event), "192.0.2.1")

    def test_viewer_ip_without_a_configured_fingerprint_is_never_cloudfront(self):
        event = {"headers": {"cloudfront-viewer-address": "198.51.100.4:51234", "x-origin-verify": ""},
                 "requestContext": {"http": {"sourceIp": "192.0.2.1"}}}
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ORIGIN_VERIFY_SHA256", None)
            self.assertEqual(handler.viewer_ip(event), "192.0.2.1")


TICKET = "14000000" + "ab" * 100


def steam_ticket_says(steam_id=STEAM_ID, result="OK"):
    """Stands in for _http_get on AuthenticateUserTicket."""
    calls = []

    def get(url):
        calls.append(url)
        if result != "OK":
            return json.dumps({"response": {"error": {"errorcode": 101, "errordesc": "Invalid ticket"}}})
        return json.dumps({"response": {"params": {"result": "OK", "steamid": steam_id, "ownersteamid": steam_id}}})
    get.calls = calls
    return get


class VerifyTicketTests(unittest.TestCase):
    def setUp(self):
        self.saved, handler._api_key = handler._api_key, "KEY"

    def tearDown(self):
        handler._api_key = self.saved

    def assertRefused(self, code, ticket=TICKET, get=None):
        with self.assertRaises(handler.IngestError) as cm:
            handler.verify_ticket(ticket, get=get or steam_ticket_says())
        self.assertEqual(cm.exception.code, code)
        return cm.exception

    def test_valid(self):
        get = steam_ticket_says()
        self.assertEqual(handler.verify_ticket(TICKET, get=get), STEAM_ID)
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(get.calls[0]).query))
        self.assertEqual(asked, {"key": "KEY", "appid": handler.STS2_APP_ID, "ticket": TICKET,
                                 "identity": handler.TICKET_IDENTITY})

    def test_steam_says_invalid(self):
        self.assertRefused("bad_ticket", get=steam_ticket_says(result="Invalid ticket"))

    def test_junk_skips_steam(self):
        get = steam_ticket_says()
        for junk in (None, "", "abcd", "zz" * 40, "ab" * 3000, 5, TICKET + "&key=x"):
            self.assertRefused("bad_ticket", ticket=junk, get=get)
        self.assertEqual(get.calls, [])

    def test_unexpected_answers(self):
        for answer in ("not json", "[]", '{"response": {"params": {"result": "OK", "steamid": "7"}}}',
                       '{"response": {"params": {"result": "OK", "steamid": 76561198000000001}}}',
                       '{"response": {"params": ["OK"]}}'):
            with self.subTest(answer=answer):
                code = "steam_unreachable" if answer == "not json" else "bad_ticket"
                self.assertRefused(code, get=lambda url, answer=answer: answer)

    def test_steam_down_and_key_refused(self):
        def down(url):
            raise OSError("timed out")

        def refused(url):
            raise handler.urllib.error.HTTPError(url, 403, "Forbidden", None, None)
        self.assertEqual(self.assertRefused("steam_unreachable", get=down).status, 502)
        e = self.assertRefused("steam_key_rejected", get=refused)
        # The URL has the key in it; nothing about it may reach the caller.
        self.assertNotIn("KEY", e.message)

    def test_no_key(self):
        handler._api_key = ""
        get = steam_ticket_says()
        self.assertRefused("no_steam_key", get=get)
        self.assertEqual(get.calls, [])


class AuthorizeModTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved, handler._api_key = handler._api_key, "KEY"

    def tearDown(self):
        handler._api_key = self.saved

    def authorize_mod(self, now=NOW, steam_id=STEAM_ID, ticket_for=None, get=None, **body):
        get = get or steam_ticket_says(steam_id if ticket_for is None else ticket_for)
        return handler.authorize_mod({"steamId": steam_id, "ticket": TICKET, **body}, self.store,
                                     fake_presign, now=now, verify=lambda t: handler.verify_ticket(t, get=get))

    def assertRefused(self, code, **kw):
        with self.assertRaises(handler.IngestError) as cm:
            self.authorize_mod(**kw)
        self.assertEqual(cm.exception.code, code)
        return cm.exception

    def test_hands_out_one_raw_key(self):
        auth = handler.authorize_mod(
            {"steamId": STEAM_ID, "ticket": TICKET}, self.store,
            lambda key, max_bytes, expires: {
                **fake_presign(key, max_bytes, expires), "signedMaxBytes": max_bytes,
            },
            now=NOW, verify=lambda ticket: STEAM_ID,
        )
        self.assertEqual(auth["fields"]["key"], handler.raw_key(STEAM_ID, auth["uploadId"], NOW, mod=True))
        self.assertEqual((auth["maxBytes"], auth["slug"]), (5 * 1024 * 1024, None))
        self.assertEqual(auth["signedMaxBytes"], auth["maxBytes"])

    def test_upload_lands_on_the_same_profile_as_the_site(self):
        self.ingest(body_of(minimal_run(1700000001)))
        auth = self.authorize_mod()
        self.assertEqual(auth["slug"], "mrbean")
        self.store.put(auth["fields"]["key"], body_of(minimal_run(1700000002, slay_my_stats_mod={"mods": ["X"]})),
                       {}, None)
        self.assertEqual(self.process(auth["fields"]["key"])["added"], 1)
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001, 1700000002])

    def test_the_mods_a_run_was_played_with_are_kept(self):
        reported = {"version": "v0.0.1", "mods": [
            {"id": "SlayMyStats", "name": "Slay My Stats", "version": "v0.0.1", "affects_gameplay": False},
            {"id": "CheatMod", "name": "Cheats!", "version": "2.0", "affects_gameplay": True},
        ]}
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002, slay_my_stats_mod=reported)))
        plain, modded = self.store.runs()
        self.assertNotIn("mods", plain)
        self.assertEqual(modded["mods"], [{"id": "SlayMyStats", "version": "v0.0.1"},
                                          {"id": "CheatMod", "version": "2.0", "gameplay": True}])

    def test_the_map_of_each_act_and_the_path_are_kept_and_cleaned(self):
        reported = {"maps": [
            {"act": 0, "width": 7, "height": 15, "boss": [16, 3],
             "points": [[1, 2, "Monster", [[2, 2]]], [2, 2, "Elite", []], [2, 3, "<b>", []], [99, 1, "Shop", []]],
             "path": [[1, 2], [2, 2], [7, "x"]]},
            "NotAnAct", {"act": 1, "width": 7, "height": 15, "points": []},
        ]}
        self.ingest(body_of(minimal_run(1700000001, slay_my_stats_mod=reported)))
        maps = self.store.runs()[0]["maps"]
        self.assertEqual(maps, [{"act": 0, "w": 7, "h": 15, "path": [[1, 2], [2, 2]], "boss": [16, 3],
                                 "nodes": [[1, 2, "Monster", [[2, 2]]], [2, 2, "Elite", []]]}])

    # --- the help record: parsed as the mod sends it, then read against the run file ---

    def helped(self, entries, floors=(), maps=None):
        """Parse a solo run whose nodes are `floors` (one list of (card, picked) per node, [] for none),
        carrying the given help entries; returns the parsed run's help."""
        nodes = [{"map_point_type": "monster", "rooms": [{"model_id": "ENCOUNTER.X"}],
                  "player_stats": [{"card_choices": [{"card": {"id": c}, "was_picked": p} for c, p in offer]}]}
                 for offer in floors] or [{}]
        mod = {"help": entries, **({"maps": maps} if maps else {})}
        run = handler.run.parse_run_data(
            minimal_run(1700000002, map_point_history=[nodes], slay_my_stats_mod=mod), steam_id=STEAM_ID)
        return run.get("help", [])

    def test_help_shop_stock_changes_merge_into_one_visit(self):
        full = ["CARD.KI_WHIP", "CARD.HOBBLING_SHOT", "CARD.CHO_KI", "CARD.CHO_READY", "CARD.SONG_PATH", "CARD.PURITY", "CARD.BOLAS"]
        marks = {"CARD.KI_WHIP", "CARD.CHO_KI", "CARD.CHO_READY", "CARD.PURITY"}

        def shop(ids, floor=8, **extra):
            return {"kind": "shop", "floor": floor, "asked": False, "taken": [],
                    "options": [{"id": i, "mark": "yellow"} if i in marks else i for i in ids], **extra}
        e2 = [i for i in full if i not in ("CARD.KI_WHIP", "CARD.CHO_KI")]
        e3 = [i for i in e2 if i != "CARD.PURITY"]
        e4 = [i for i in e3 if i != "CARD.CHO_READY"]
        entry, = self.helped([shop(full), shop(e2, followed=False), shop(e3), shop(e4)])
        self.assertEqual(entry["taken"], ["CARD.KI_WHIP", "CARD.CHO_KI", "CARD.PURITY", "CARD.CHO_READY"])
        self.assertNotIn("followed", entry)  # no run file: a stock difference alone earns no verdict
        self.assertEqual([o["id"] for o in entry["options"]], full)
        self.assertFalse(entry["asked"])

    def test_help_merged_shop_visit_keeps_every_entrys_values(self):
        def vals(n, bars):
            return {"model": 7, "need": 0, "take": [0.1] * n, "bars": [bars] * n}
        entry, = self.helped([
            {"kind": "shop", "floor": 8, "asked": False, "options": ["CARD.A", "CARD.B", "CARD.C"], "values": vals(3, 2), "party": 1},
            {"kind": "shop", "floor": 8, "asked": False, "options": ["CARD.B", "CARD.C"], "values": vals(2, 1), "pick1": False},
            {"kind": "shop", "floor": 8, "asked": False, "options": ["CARD.C"], "values": vals(1, 0), "error": "x"}])
        self.assertEqual(entry["values"], vals(3, 2))
        self.assertEqual([r["values"] for r in entry["repeats"]], [vals(2, 1), vals(1, 0)])
        self.assertEqual((entry["repeats"][0]["pick1"], entry["repeats"][1]["error"]), (False, "x"))

    def test_help_single_shop_entry_is_unchanged(self):
        entry, = self.helped([{"kind": "shop", "floor": 2, "options": ["CARD.A", "CARD.B"], "taken": ["CARD.A"]}])
        self.assertEqual((entry["taken"], entry["modTaken"], entry["asked"]), (["CARD.A"], ["CARD.A"], True))

    def test_help_shops_on_different_floors_are_not_merged(self):
        got = self.helped([{"kind": "shop", "floor": 2, "options": ["CARD.A", "CARD.B"]},
                           {"kind": "shop", "floor": 9, "options": ["CARD.A"]}])
        self.assertEqual([e["floor"] for e in got], [2, 9])

    # --- shop rows: each asked entry is its own, the others fold into one of them, a visit never asked on is one ---

    def shop_entry(self, options, taken=(), asked=True, pick=None, floor=2, marks=()):
        e = {"kind": "shop", "floor": floor, "asked": asked, "taken": list(taken),
             "options": [{"id": i, "mark": "green"} if i in marks else i for i in options]}
        if pick is not None:
            e["call"] = {"src": "bot", "pick": pick}
        return e

    def test_every_asked_shop_entry_stays_its_own_row(self):
        shelf = ["CARD.A", "CARD.B", "CARD.C"]
        got = self.helped([self.shop_entry(shelf, ["CARD.A"], pick=0), self.shop_entry(shelf[1:], ["CARD.B"], pick=0),
                           self.shop_entry(shelf[2:], [], pick=-1)])
        self.assertEqual([e["taken"] for e in got], [["CARD.A"], ["CARD.B"], []])
        self.assertEqual([len(e["options"]) for e in got], [3, 2, 1])
        self.assertEqual([e.get("followedCall") for e in got], [True, True, None])
        self.assertEqual([("repeats" in e, "apart" in e) for e in got], [(False, False)] * 3)

    def test_a_shop_entry_not_asked_on_folds_into_the_asked_row_before_it(self):
        shelf = ["CARD.A", "CARD.B", "CARD.C"]
        sel = {"kind": "card_select", "floor": 2, "options": ["CARD.X", "CARD.Y"], "taken": ["CARD.X"], "call": {"src": "bot", "pick": 0}}
        got = self.helped([self.shop_entry(shelf, ["CARD.A"], pick=1, marks=["CARD.B"]), sel,
                           self.shop_entry(shelf[1:], ["CARD.B"], asked=False, pick=0),
                           self.shop_entry(shelf[1:], ["CARD.C"], pick=1)])
        self.assertEqual([e["kind"] for e in got], ["shop", "card_select", "shop"])
        first = got[0]
        self.assertEqual((first["asked"], first["taken"], first["modTaken"], len(first["repeats"])),
                         (True, ["CARD.A", "CARD.B"], ["CARD.A", "CARD.B"], 1))
        # the call's pick was bought from the folded entry only: the asked row did not follow it
        self.assertEqual((first["followedCall"], first["followed"]), (False, False))
        self.assertEqual((got[2]["taken"], got[2]["followedCall"]), (["CARD.C"], True))

    def test_a_shop_entry_not_asked_on_folds_forward_when_no_asked_row_precedes(self):
        shelf = ["CARD.A", "CARD.B"]
        got = self.helped([self.shop_entry(shelf, ["CARD.A"], asked=False),
                           self.shop_entry(shelf[1:], [], pick=-1)])
        entry, = got
        self.assertEqual((entry["asked"], entry["taken"], [o["id"] for o in entry["options"]]), (True, ["CARD.A"], ["CARD.B"]))
        row, = self.helped([self.shop_entry(shelf, ["CARD.A"], asked=False),
                            self.shop_entry(shelf, [], pick=-1)])
        self.assertEqual((row["taken"], row["followedCall"]), (["CARD.A"], True))  # left with nothing bought, as asked

    def test_a_visit_never_asked_on_is_one_row_judged_on_the_first_call_and_every_purchase(self):
        shelf = ["CARD.A", "CARD.B", "CARD.C"]
        other = {"kind": "card", "floor": 2, "options": ["CARD.X"]}
        got = self.helped([self.shop_entry(shelf, ["CARD.A"], asked=False, pick=1), other,
                           self.shop_entry(shelf[1:], ["CARD.B", "RELIC.X"], asked=False, pick=0),
                           self.shop_entry(["CARD.D"], ["CARD.D"], asked=False, pick=0)])
        shop, = [e for e in got if e["kind"] == "shop"]
        self.assertEqual((shop["asked"], shop["taken"], shop["followedCall"]),
                         (False, ["CARD.A", "CARD.B", "RELIC.X", "CARD.D"], True))

    def test_entries_left_next_to_each_other_by_folding_are_marked_apart(self):
        sel = {"kind": "card_select", "floor": 2, "options": ["CARD.X", "CARD.Y"], "taken": ["CARD.X"], "call": {"src": "bot", "pick": 0}}
        shelf = ["CARD.A", "CARD.B"]
        got = self.helped([self.shop_entry(shelf), sel, self.shop_entry(shelf, asked=False), dict(sel, options=["CARD.Y"])])
        self.assertEqual([(e["kind"], e.get("apart", False)) for e in got],
                         [("shop", False), ("card_select", False), ("card_select", True)])

    def test_help_violations_fire_on_a_not_asked_shop_row_beside_another(self):
        row = {"kind": "shop", "floor": 3, "options": [{"id": "A"}], "taken": []}
        self.assertEqual(handler.run.help_violations([dict(row, asked=True), dict(row, asked=True)]), [])
        self.assertEqual(len(handler.run.help_violations([dict(row, asked=True), dict(row, asked=False)])), 1)

    def test_help_violations_fire_on_a_crafted_repeat_and_a_verdict_without_pick(self):
        opts = [{"id": "A"}, {"id": "B"}]
        repeat = [{"kind": "card", "floor": 3, "options": opts, "taken": ["A"]},
                  {"kind": "card", "floor": 3, "options": opts[:1], "taken": ["A"]}]
        self.assertEqual(len(handler.run.help_violations(repeat)), 1)
        self.assertEqual(len(handler.run.help_violations(
            [{"kind": "card", "floor": 3, "options": opts, "taken": [], "followed": False}])), 1)
        self.assertEqual(handler.run.help_violations(
            [{"kind": "shop", "floor": 3, "options": opts, "taken": [], "followed": False}]), [])
        self.assertEqual(handler.run.help_violations(
            [{"kind": "shop", "floor": 3, "options": opts, "taken": ["A"], "followed": True}]), [])
        with self.assertLogs("run", "ERROR"):
            self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"]}] * 2)

    # Older mods (v0.0.12, v0.0.13) write "taken": [] on every entry; the run file is the authority on what was bought.

    def old_shop_entries(self, marks):
        """Two snapshots of one visit as an old mod wrote them: the stock shrank, "taken" is [] on both."""
        full = ["CARD.A", "CARD.B", "CARD.C", "CARD.D"]
        mk = lambda ids: [{"id": i, "mark": "yellow"} if marks and i in ("CARD.A", "CARD.D") else i for i in ids]
        return [{"kind": "shop", "floor": 1, "options": mk(full), "taken": [], "rules": "built-in.7"},
                {"kind": "shop", "floor": 1, "options": mk(full[1:3]), "taken": [], "rules": "built-in.7"}]

    def test_old_shop_entry_with_empty_taken_and_run_showing_no_buy_invents_nothing(self):
        for marks in (True, False):
            with self.subTest(marks=marks), self.assertNoLogs("run", "ERROR"):
                shelf = [("CARD.A", False), ("CARD.B", False), ("CARD.C", False), ("CARD.D", False)]
                for entry in self.helped(self.old_shop_entries(marks), floors=[shelf]):  # both asked: two rows
                    self.assertEqual((entry["taken"], entry["modTaken"], entry["tookMarks"]), ([], [], []))
                    self.assertEqual(handler.run.help_violations([entry]), [])
                    self.assertNotIn("followedCall", entry)
                    if not marks:
                        self.assertNotIn("followed", entry)

    def test_old_shop_stock_shrink_still_counts_when_the_run_file_cannot_say(self):
        first, second = self.helped(self.old_shop_entries(True))  # no shop on that floor in the run file
        self.assertEqual((first["taken"], first["takenFrom"], second["taken"]), (["CARD.A", "CARD.D"], "mod", []))

    def test_old_shop_stock_shrink_is_one_rows_buy_only_when_the_run_file_confirms_it(self):
        shelf = [("CARD.A", True), ("CARD.B", False), ("CARD.C", False), ("CARD.D", False)]
        first, second = self.helped(self.old_shop_entries(True), floors=[shelf])
        self.assertEqual((first["taken"], first["followed"], second["taken"]), (["CARD.A"], True, []))

    def old_row(self, options, marked, asked=True):
        return {"kind": "shop", "floor": 1, "asked": asked, "taken": [],
                "options": [{"id": i, "mark": "green"} if i == marked else i for i in options]}

    def test_old_shop_buy_no_stock_change_shows_goes_to_the_row_that_offered_it(self):
        shelf = [("CARD.A", True), ("CARD.B", False), ("CARD.C", False)]
        entry, = self.helped([self.old_row(["CARD.A", "CARD.B", "CARD.C"], "CARD.A"),
                              self.old_row(["CARD.D", "CARD.B", "CARD.C"], None, asked=False)], floors=[shelf])
        self.assertEqual((entry["taken"], entry["followed"]), (["CARD.A"], True))

    def test_old_shop_rows_each_get_their_confirmed_buy(self):
        shelf = [("CARD.A", True), ("CARD.B", False), ("CARD.C", True)]
        first, second = self.helped([self.old_row(["CARD.A", "CARD.B", "CARD.C"], "CARD.A"),
                                     self.old_row(["CARD.B", "CARD.C"], "CARD.C")], floors=[shelf])
        self.assertEqual((first["taken"], first["followed"]), (["CARD.A"], True))
        self.assertEqual((second["taken"], second["takenFrom"], second["followed"]), (["CARD.C"], "run", True))
        self.assertEqual(second["modTaken"], [])

    def test_old_shop_buy_nobody_offered_leaves_the_last_row_unjudged(self):
        shelf = [("CARD.A", False), ("CARD.B", False), ("CARD.Z", True)]
        first, second = self.helped([self.old_row(["CARD.A", "CARD.B"], "CARD.A"),
                                     self.old_row(["CARD.A", "CARD.B"], "CARD.A")], floors=[shelf])
        self.assertIs(first["followed"], False)
        self.assertNotIn("followed", second)

    def test_old_shop_unconfirmed_stock_shrink_never_earns_followed(self):
        first, _ = self.helped(self.old_shop_entries(True))
        self.assertNotIn("followed", first)

    def test_a_src_shop_row_is_never_followed_on_a_stock_shrink(self):
        got = self.helped([self.shop_entry(["CARD.A", "CARD.B"], pick=0, marks=["CARD.A"]),
                           self.shop_entry(["CARD.B"], pick=-1)])
        self.assertEqual((got[0]["taken"], got[0]["followed"], got[0]["followedCall"]), ([], False, False))

    def test_help_comparison_reads_the_folded_entries_stock_and_taken(self):
        row = {"kind": "shop", "floor": 1, "options": [{"id": "CARD.A"}], "modTaken": [], "call": {"src": "bot"},
               "repeats": [{"options": ["CARD.B"], "taken": ["RELIC.X"]}]}
        buys = {1: {"ids": ["RELIC.X", "CARD.B"], "potionsSure": False}}
        problem, = handler.run.help_disagreements([row], buys)
        self.assertIn("['CARD.B']", problem)
        self.assertNotIn("RELIC.X", problem)

    def test_old_grid_entry_with_empty_taken_has_no_verdict(self):
        opts = [{"id": "CARD.A", "mark": "yellow"}, "CARD.B", {"id": "CARD.C", "mark": "yellow"}]
        with self.assertNoLogs("run", "ERROR"):
            entry, = self.helped([{"kind": "grid", "floor": 1, "options": opts, "taken": [], "party": 1,
                                   "rules": "built-in.18"}])
        self.assertEqual((entry["taken"], entry["modTaken"], entry["party"]), ([], [], 1))
        self.assertNotIn("followed", entry)
        self.assertNotIn("followedCall", entry)

    def test_help_card_with_empty_taken_has_no_verdict(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "options": [{"id": "CARD.A", "mark": "green"}, "CARD.B"],
                               "taken": []}])
        self.assertNotIn("followed", entry)

    def test_help_violation_line_names_the_run(self):
        raw = minimal_run(1700000002, seed="SEED123", slay_my_stats_mod={"help": [
            {"kind": "card", "floor": 1, "options": ["CARD.A"]}] * 2})
        with self.assertLogs("run", "ERROR") as logs:
            handler.run.parse_run_data(raw, steam_id=STEAM_ID)
        line = logs.records[0].getMessage()
        self.assertIn(f"steam_id={STEAM_ID}", line)
        self.assertIn("seed='SEED123'", line)
        self.assertIn(f"start_time={raw.get('start_time')!r}", line)

    def test_help_shop_inside_a_question_mark_room_counts_its_buys(self):
        """The shape of a real file: map_point_type "unknown", rooms[0].room_type "shop", the buys in cards_gained."""
        shelf = ["CARD.A", "CARD.B", "CARD.C"]
        node = {"map_point_type": "unknown", "rooms": [{"room_type": "shop", "turns_taken": 0}],
                "player_stats": [{"card_choices": [{"card": {"id": c}, "was_picked": False} for c in shelf],
                                  "cards_gained": [{"id": "CARD.A"}, {"id": "CARD.C"}],
                                  "relic_choices": [{"choice": "RELIC.X", "was_picked": True}],
                                  "potion_choices": [{"choice": "POTION.Y", "was_picked": True}],
                                  "bought_relics": ["RELIC.X"], "bought_potions": ["POTION.Y"],
                                  "current_gold": 53, "gold_spent": 332}]}
        shop = lambda ids: {"kind": "shop", "floor": 1, "asked": False, "taken": [],
                            "options": [{"id": i, "mark": "yellow"} if i != "CARD.B" else i for i in ids]}
        mod = {"help": [shop(shelf), shop(["CARD.B", "CARD.C"]), shop(["CARD.B"])]}
        parsed = handler.run.parse_run_data(
            minimal_run(1700000002, map_point_history=[[node]], slay_my_stats_mod=mod), steam_id=STEAM_ID)
        t = parsed["timeline"][0]
        self.assertEqual((t["type"], t["cardsBought"], t["relicsBought"], t["potionsBought"]),
                         ("shop", ["CARD.A", "CARD.C"], ["RELIC.X"], ["POTION.Y"]))
        entry, = parsed["help"]
        self.assertEqual((entry["taken"], entry["takenFrom"], entry["followed"]), (["CARD.A", "CARD.C"], "run", True))
        self.assertEqual(handler.run.help_violations(parsed["help"]), [])

    def shop_visit(self, mod_taken, src="bot", options=("CARD.A", "CARD.B"), **node):
        """Parse a run whose one node is a shop with these player stats; returns (help entry, warning lines)."""
        raw = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [node]}
        entry = {"kind": "shop", "floor": 1, "asked": True, "options": list(options), "taken": list(mod_taken),
                 "bot": {"id": "LEAVE"}}
        if src:
            entry["call"] = {"src": src, "pick": -1}
        with self.assertLogs("run", "WARNING") as logs:
            logging.getLogger("run").warning("sentinel")
            parsed = handler.run.parse_run_data(
                minimal_run(1700000002, map_point_history=[[raw]], slay_my_stats_mod={"help": [entry]}), steam_id=STEAM_ID)
        self.assertEqual([r for r in logs.records if r.levelname == "ERROR"], [])
        return parsed["help"][0], [r.getMessage() for r in logs.records[1:]]

    def test_help_relic_only_shop_visit_logs_nothing(self):
        _, lines = self.shop_visit(["RELIC.X"], bought_relics=["RELIC.X"])
        self.assertEqual(lines, [])

    def test_help_mod_listing_an_unbought_card_is_a_warning(self):
        _, lines = self.shop_visit(["CARD.A"], card_choices=[{"card": {"id": "CARD.A"}, "was_picked": False}])
        line, = lines
        self.assertTrue(line.startswith("run.help mod and run file differ"), line)
        self.assertIn("CARD.A", line)

    def test_help_empty_mod_list_with_purchases_is_a_warning(self):
        entry, lines = self.shop_visit([], cards_gained=[{"id": "CARD.A"}], relic_choices=[{"choice": "RELIC.X", "was_picked": True}],
                                       cards_removed=[{"id": "CARD.STRIKE"}], potion_choices=[{"choice": "POTION.Y", "was_picked": True}],
                                       bought_relics=["RELIC.X"], bought_potions=["POTION.Y"])
        self.assertEqual(entry["modTaken"], [])
        line, = lines
        self.assertIn("['CARD.A', 'RELIC.X', 'POTION.Y', 'CARD_REMOVAL']", line)

    def test_help_pickup_relic_items_are_not_purchases(self):
        gained = {"cards_gained": [{"id": "CARD.A"}], "potion_choices": [{"choice": "POTION.Y", "was_picked": True}],
                  "bought_potions": ["POTION.Y"]}
        _, lines = self.shop_visit(["RELIC.ORRERY", "POTION.Y"], bought_relics=["RELIC.ORRERY"], **gained)
        self.assertEqual(lines, [])
        _, lines = self.shop_visit([], bought_relics=["RELIC.ORRERY"], **gained)
        self.assertIn("['RELIC.ORRERY', 'POTION.Y']", lines[0])

    def test_help_shop_entry_without_a_src_is_not_checked_for_missing_buys(self):
        _, lines = self.shop_visit([], src=None, bought_relics=["RELIC.X"])
        self.assertEqual(lines, [])

    def test_help_malformed_shop_stats_never_break_the_parse(self):
        for node in ({"bought_relics": 5}, {"bought_relics": [["x"], {}, 3]}, {"bought_potions": "x"},
                     {"bought_potions": [{}]}, {"potion_choices": [{"choice": ["x"], "was_picked": True}]},
                     {"potion_choices": [{"choice": 7, "was_picked": True}]}):
            _, lines = self.shop_visit([], **node)
            self.assertEqual(lines, [], node)
        bad = {"map_point_type": "shop", "player_stats": [{"relic_choices": [5, {"choice": {}, "was_picked": True}],
                                                           "potion_choices": 5}]}
        self.assertEqual(handler.run._shop_buys({"map_point_history": [[bad]]}, 0, {1: [["x"], 4]}),
                         {1: {"ids": [], "potionsSure": True}})

    def test_help_a_fault_in_the_comparison_is_a_warning_and_the_run_parses(self):
        with mock.patch.object(handler.run, "help_disagreements", side_effect=TypeError("boom")):
            entry, lines = self.shop_visit([])
        self.assertEqual(entry["kind"], "shop")
        line, = lines
        self.assertTrue(line.startswith("run.help comparison failed"), line)

    def test_help_bought_potions_are_purchases_even_with_a_potion_pickup_relic(self):
        _, lines = self.shop_visit(["RELIC.CAULDRON"], bought_relics=["RELIC.CAULDRON"], bought_potions=["POTION.Y"],
                                   potion_choices=[{"choice": "POTION.Z", "was_picked": True}])
        line, = lines
        self.assertIn("['POTION.Y']", line)

    def test_help_missing_buys_need_a_src_call_on_every_entry_with_a_list(self):
        sourced = {"kind": "shop", "floor": 1, "options": [{"id": "CARD.A"}], "modTaken": [], "call": {"src": "bot"}}
        buys = {1: {"ids": ["RELIC.X"], "potionsSure": False}}
        other = {"kind": "shop", "floor": 1, "options": [{"id": "CARD.B"}], "modTaken": []}
        self.assertEqual(handler.run.help_disagreements([sourced, other], buys), [])
        del other["modTaken"]
        self.assertEqual(len(handler.run.help_disagreements([sourced, other], buys)), 1)

    def test_pickup_relics_match_the_game_source(self):
        # A fixed copy of what the game source says, so this runs the same everywhere (the deploy export has no
        # decompile). To refresh after a game patch: in MegaCrit.Sts2.Core.Models.Relics, take each relic whose
        # AfterObtained, or a method of its class that it calls, matches
        #   card:    CardPileCmd.Add(..PileType.Deck, AddCurse(s)ToDeck, CardCmd.Transform, new (Special)CardReward(
        #   removal: CardPileCmd.RemoveFromDeck(
        #   potion:  PotionCmd.TryToProcure, new PotionReward(
        #   relic:   new RelicReward(, RelicCmd.Obtain, RelicCmd.Replace
        # and update both this list and run.PICKUP_RELICS. A relic's id is its class name in UPPER_SNAKE_CASE.
        expected = {
            "card": """ARCANE_SCROLL ARCHAIC_TOOTH ASTROLABE BLOOD_SOAKED_ROSE BYRDINE BYRDPIP CALLING_BELL CLAWS
                CURSED_PEARL DISTINGUISHED_CAPE DOLLYS_MIRROR DOWSING_ROD DUSTY_TOME GLASS_EYE HEFTY_TABLET JEWELRY_BOX
                KALEIDOSCOPE LARGE_CAPSULE LEAD_PAPERWEIGHT LEAFY_POULTICE LOST_COFFER MASSIVE_SCROLL NEOWS_BONES
                NEOWS_SACRIFICE NEOWS_TORMENT NEW_LEAF ORRERY PAELS_HORN PANDORAS_BOX PRESERVED_FOG SCROLL_BOXES
                SEA_GLASS SERE_TALON STORYBOOK TANXS_WHISTLE""",
            "removal": "BIIIG_HUG EMPTY_CAGE PAELS_TOOTH PRECARIOUS_SHEARS PRECISE_SCISSORS PRESERVED_FOG",
            "potion": "ALCHEMICAL_COFFER CAULDRON LOST_COFFER NEOWS_SACRIFICE PHIAL_HOLSTER",
            "relic": "CALLING_BELL LARGE_CAPSULE NEOWS_BONES SMALL_CAPSULE TOUCH_OF_OROBAS TOY_BOX",
        }
        self.maxDiff = None
        self.assertEqual({k: sorted(f"RELIC.{r}" for r in v.split()) for k, v in expected.items()},
                         {k: sorted(v) for k, v in handler.run.PICKUP_RELICS.items()})

    def test_help_options_as_strings_or_objects_with_marks(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "options": [
            "CARD.A", {"id": "CARD.B", "upgrade": 2, "mark": "yellow"}, {"id": "CARD.C", "mark": "purple"},
            {"id": "<b>"}, 7, {"id": "CARD.D", "upgrade": True}]}])
        self.assertEqual(entry["options"], [{"id": "CARD.A"}, {"id": "CARD.B", "upgrade": 2, "mark": "yellow"},
                                            {"id": "CARD.C"}, {"id": "CARD.D"}])

    def test_help_call_is_kept_and_scored_against_what_was_taken(self):
        call = {"model": 1764800000, "pick": 1, "bars": 2, "conf": 0.52, "take": [0.18, 0.52], "skip": 0.31}
        floors = [[("CARD.A", False), ("CARD.B", True)]]
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": call}], floors=floors)
        self.assertEqual(entry["call"], call)
        self.assertTrue(entry["followedCall"])
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": call}],
                             floors=[[("CARD.A", True), ("CARD.B", False)]])
        self.assertFalse(entry["followedCall"])
        skip = dict(call, pick=-1)
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": skip}],
                             floors=[[("CARD.A", False), ("CARD.B", False)]])
        self.assertTrue(entry["followedCall"])
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": skip}], floors=floors)
        self.assertFalse(entry["followedCall"])

    def test_help_call_keeps_the_skip_margin_when_the_mod_sends_one(self):
        call = {"model": 1764800000, "pick": -1, "bars": 2, "conf": 0.52, "take": [0.18, 0.2], "skip": 0.52}
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"],
                               "call": dict(call, margin=0.15)}])
        self.assertEqual(entry["call"], dict(call, margin=0.15))
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"],
                               "call": dict(call, margin="x")}])
        self.assertEqual(entry["call"], dict(call, margin="x"))  # kept as sent, never read

    def test_help_call_without_taken_has_no_followed_call(self):
        call = {"model": 5, "pick": 0, "bars": 1, "conf": 0.4, "take": [0.4], "skip": 0.2}
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"], "call": call}])
        self.assertEqual(entry["call"], call)
        self.assertNotIn("followedCall", entry)

    def test_help_malformed_call_is_dropped_but_the_entry_stays(self):
        good = {"model": 5, "pick": 0, "bars": 1, "conf": 0.4, "take": [0.4, 0.1], "skip": 0.2}
        bad = [dict(good, pick=2), dict(good, pick=-2), dict(good, bars=4), dict(good, bars=0), dict(good, conf=1.5),
               dict(good, skip=-0.1), dict(good, take=[0.4]), dict(good, take=[0.4, "x"]), dict(good, model=True),
               dict(good, model="5"), dict(good, conf=True), {k: v for k, v in good.items() if k != "skip"}, "call", [1]]
        for b in bad:
            entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "taken": ["CARD.A"], "call": b}])
            self.assertNotIn("call", entry, b)
            self.assertNotIn("followedCall", entry, b)
            self.assertEqual(entry["taken"], ["CARD.A"])

    def test_help_rules_is_kept_capped_and_optional(self):
        base = {"kind": "card", "floor": 1, "options": ["CARD.A"]}
        plain, = self.helped([base])
        self.assertNotIn("rules", plain)  # no field: parses as before
        for rules in ("advice.0a1b2c3d4e.json", "built-in.7"):
            entry, = self.helped([dict(base, rules=rules)])
            self.assertEqual(entry, dict(plain, rules=rules))
        entry, = self.helped([dict(base, rules="built-in:7 <b>")])
        self.assertEqual(entry["rules"], "built-in.7..b.")  # the upload check only takes A-Za-z0-9_.-
        entry, = self.helped([dict(base, rules="x" * 500)])
        self.assertEqual(entry["rules"], "x" * handler.run.MAX_HELP_RULES)
        for rules in (7, True, None, ["a"], {"a": 1}, ""):
            entry, = self.helped([dict(base, rules=rules)])
            self.assertEqual(entry, plain, rules)
        mapped, = self.helped([{"kind": "map", "floor": 3, "act": 0, "options": [[5, 2]], "rules": "built-in:1"}])
        self.assertEqual(mapped["rules"], "built-in.1")

    def test_help_build_is_kept_capped_and_optional(self):
        base = {"kind": "card", "floor": 1, "options": ["CARD.A"]}
        plain, = self.helped([base])
        self.assertNotIn("build", plain)
        entry, = self.helped([dict(base, rules="built-in.18", build="3d17a75479de")])
        self.assertEqual(entry, dict(plain, rules="built-in.18", build="3d17a75479de"))
        entry, = self.helped([dict(base, build="a b<c>")])
        self.assertEqual(entry["build"], "a.b.c.")
        entry, = self.helped([dict(base, build="x" * 500)])
        self.assertEqual(entry["build"], "x" * handler.run.MAX_HELP_RULES)
        for build in (7, True, None, ["a"], {"a": 1}, ""):
            entry, = self.helped([dict(base, build=build)])
            self.assertEqual(entry, plain, build)
        mapped, = self.helped([{"kind": "map", "floor": 3, "act": 0, "options": [[5, 2]], "build": "3d17a75479de"}])
        self.assertEqual(mapped["build"], "3d17a75479de")

    def test_help_commit_is_kept_capped_and_optional(self):
        base = {"kind": "card", "floor": 1, "options": ["CARD.A"]}
        plain, = self.helped([base])
        entry, = self.helped([dict(base, build="3d17a75479de", commit="b1f2b5d00000")])
        self.assertEqual(entry, dict(plain, build="3d17a75479de", commit="b1f2b5d00000"))
        entry, = self.helped([dict(base, commit="b1f2b5d00000-dirty")])
        self.assertEqual(entry["commit"], "b1f2b5d00000-dirty")
        entry, = self.helped([dict(base, commit="a b<c>")])
        self.assertEqual(entry["commit"], "a.b.c.")
        entry, = self.helped([dict(base, commit="x" * 500)])
        self.assertEqual(entry["commit"], "x" * handler.run.MAX_HELP_RULES)
        for commit in (7, True, None, ["a"], {"a": 1}, ""):
            entry, = self.helped([dict(base, commit=commit)])
            self.assertEqual(entry, plain, commit)

    # --- the bot-pick log: a call with a src (no bars), the new kinds, bot_health ---

    def test_help_bot_call_without_bars_is_kept_as_call_with_ours_and_bot(self):
        ours = {"model": 1764800000, "pick": 0, "bars": 2, "conf": 0.5, "take": [0.5, 0.2], "skip": 0.3}
        bot = {"kind": "card", "id": "CARD.B", "slot": 1, "net": "abcdef012345", "ms": 120}
        call = {"src": "bot", "pick": 1, "ours": ours, "bot": bot}
        floors = [[("CARD.A", False), ("CARD.B", True)]]
        entry, = self.helped([{"kind": "card", "floor": 1, "asked": False, "options": ["CARD.A", "CARD.B"], "call": call}],
                             floors=floors)
        self.assertEqual(entry["call"], call)
        self.assertNotIn("callRaw", entry)
        self.assertIs(entry["followedCall"], True)
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": dict(call, pick=0)}],
                             floors=floors)
        self.assertIs(entry["followedCall"], False)
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": {"src": "ours", "pick": -1}}],
                             floors=[[("CARD.A", False), ("CARD.B", False)]])
        self.assertIs(entry["followedCall"], True)  # Skip counts
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": {"src": "ours", "pick": -1}}],
                             floors=floors)
        self.assertIs(entry["followedCall"], False)
        for bad in ({"src": "bot", "pick": 5}, {"src": "bot", "pick": "x"}, {"src": "bot"}):  # no readable pick: kept apart
            entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"], "call": bad}])
            self.assertNotIn("call", entry)
            self.assertEqual(entry["callRaw"], bad)

    def test_help_new_kinds_are_kept_whole_and_judged_against_taken(self):
        cases = [
            ("ancient", ["RELIC.A", "RELIC.B"], "RELIC.B", 1, True),
            ("ancient", ["RELIC.A", "RELIC.B"], "RELIC.A", 1, False),
            ("event", [{"id": "EVENT.X.options.A", "text": "a"}, "EVENT.X.options.B"], "EVENT.X.options.A", 0, True),
            ("event", ["EVENT.X.options.A", "EVENT.X.options.B"], "EVENT.X.options.A", 1, False),
            ("map_pick", [[1, 1], [1, 2]], "1_2", 1, True),
            ("map_pick", [[1, 1], [1, 2]], [1, 1], 1, False),
            ("rest", ["HEAL", "SMITH"], "SMITH", 1, True),
            ("rest", ["HEAL", "SMITH"], "HEAL", 1, False),
            ("reward", ["GOLD", "POTION"], ["GOLD"], 0, True),
            ("reward", ["GOLD", "POTION"], ["POTION"], 0, False),
            ("treasure", ["RELIC.Z", "RELIC.W"], "RELIC.Z", 0, True),
            ("treasure", ["RELIC.Z", "RELIC.W"], "RELIC.Y", 0, False),
        ]
        for kind, options, taken, pick, followed in cases:
            for src in ("bot", "ours"):
                for asked in (True, False):
                    raw = {"kind": kind, "floor": 3, "asked": asked, "options": options, "taken": taken,
                           "call": {"src": src, "pick": pick, "bot": {"kind": "x", "id": "y", "slot": 0, "net": "ab", "ms": 5}}}
                    entry, = self.helped([raw])
                    label = (kind, taken, src, asked)
                    self.assertIs(entry["followedCall"], followed, label)
                    self.assertEqual({k: v for k, v in entry.items() if k != "followedCall"}, raw, label)  # as sent
        entry, = self.helped([{"kind": "reward", "floor": 3, "options": ["GOLD", "POTION"], "call": {"src": "bot", "pick": -1}, "taken": ["SKIP"]}])
        self.assertIs(entry["followedCall"], True)
        entry, = self.helped([{"kind": "rest", "floor": 3, "options": ["HEAL"], "call": {"src": "bot", "pick": 0}}])
        self.assertNotIn("followedCall", entry)  # nothing recorded as taken: no verdict

    def test_help_room_screen_taken_comes_from_the_run_file_when_the_click_did_not_happen(self):
        stats = {"ancient_choice": [{"TextKey": "A", "was_chosen": False}, {"TextKey": "B", "was_chosen": True}],
                 "rest_site_choices": ["HEAL"], "event_choices": [{"title": {"key": "E.options.B.title"}}]}
        entries = [
            {"kind": "ancient", "floor": 1, "options": ["A", "B"], "taken": "A", "call": {"src": "bot", "pick": 0}},
            {"kind": "rest", "floor": 1, "options": ["HEAL", "SMITH"], "taken": "SMITH", "call": {"src": "bot", "pick": 0}},
            {"kind": "event", "floor": 1, "options": ["E.options.A", "E.options.B"], "taken": "E.options.A",
             "call": {"src": "bot", "pick": 1}}]

        def parsed(party, seat_stats):
            players = [{"id": str(int(STEAM_ID) + i), "character": "CHARACTER.IRONCLAD"} for i in range(party)]
            node = {"map_point_type": "ancient", "rooms": [], "player_stats": seat_stats}
            run = handler.run.parse_run_data(minimal_run(
                1700000002, players=players, map_point_history=[[node]], slay_my_stats_mod={"help": entries}),
                steam_id=players[-1]["id"])
            return [(e["taken"], e.get("takenFrom"), e.get("modTaken"), e["followedCall"]) for e in run["help"]]

        ran = [("B", "run", "A", False), ("HEAL", "run", "SMITH", True), ("E.options.B", "run", "E.options.A", True)]
        self.assertEqual(parsed(1, [stats]), ran)
        # the second seat reads its own entry; a multiplayer event can be the party's vote, so it stays the mod's
        self.assertEqual(parsed(2, [{}, stats]), ran[:2] + [("E.options.A", None, None, False)])
        self.assertEqual([r[0] for r in parsed(2, [stats, {}])], ["A", "SMITH", "E.options.A"])

    def test_help_room_screen_option_listed_once_per_player_is_one_option(self):
        node = {"map_point_type": "rest_site", "rooms": [], "player_stats": [{"rest_site_choices": ["MEND"]}]}
        entry = {"kind": "rest", "floor": 1, "options": ["HEAL", "SMITH", "MEND", "MEND"], "taken": "SMITH"}
        run = handler.run.parse_run_data(minimal_run(
            1700000004, map_point_history=[[node]], slay_my_stats_mod={"help": [entry]}), steam_id=STEAM_ID)
        self.assertEqual([(e["taken"], e.get("modTaken")) for e in run["help"]], [("MEND", "SMITH")])

    def test_help_room_screen_relic_options_are_matched_to_the_run_files_keys(self):
        # an event option offering a relic, and a Sea Glass, whose TextKey is a character
        mushroom = "HUNGRY_FOR_MUSHROOMS.pages.INITIAL.options.FRAGRANT_MUSHROOM.title"
        stats = {"event_choices": [{"title": {"key": mushroom}}],
                 "ancient_choice": [{"TextKey": "NECROBINDER", "title": {"key": "SEA_GLASS.NECROBINDER.title"},
                                     "was_chosen": True}]}
        entries = [{"kind": "event", "floor": 1, "options": ["BIG_MUSHROOM", "FRAGRANT_MUSHROOM"], "taken": "BIG_MUSHROOM"},
                   {"kind": "ancient", "floor": 1, "options": ["PRISMATIC_GEM", "SEA_GLASS"], "taken": "PRISMATIC_GEM"}]
        node = {"map_point_type": "ancient", "rooms": [], "player_stats": [stats]}
        run = handler.run.parse_run_data(minimal_run(
            1700000003, map_point_history=[[node]], slay_my_stats_mod={"help": entries}), steam_id=STEAM_ID)
        self.assertEqual([(e["taken"], e.get("takenFrom")) for e in run["help"]],
                         [("FRAGRANT_MUSHROOM", "run"), ("SEA_GLASS", "run")])

    def test_help_shop_call_is_judged_against_every_purchase(self):
        bot = lambda i: {"kind": "shop_entry", "id": i, "slot": 0, "net": "ab", "ms": 4}
        base = {"kind": "shop", "floor": 3, "asked": False, "options": ["CARD.A", "CARD.B"], "ours": {"pick": 0}}
        cases = [  # (call pick, bot id, purchases, followed)
            (1, "CARD.B", ["CARD.B"], True), (1, "CARD.B", ["CARD.A"], False), (1, "CARD.B", [], False),
            (1, "CARD.B", ["RELIC.X", "CARD.A", "CARD.B"], True),  # one of several purchases
            (-1, "CARD_REMOVAL", ["CARD_REMOVAL"], True), (-1, "CARD_REMOVAL", ["CARD.A"], False), (-1, "CARD_REMOVAL", [], False),
            (-1, "RELIC.X", ["CARD.A", "RELIC.X"], True), (-1, "POTION.Y", ["RELIC.X"], False),
            (-1, "LEAVE", [], True), (-1, "LEAVE", ["CARD.A"], False),  # no card named: it advised leaving
        ]
        for pick, bot_id, bought, followed in cases:
            raw = dict(base, taken=bought, call={"src": "bot", "pick": pick}, bot=bot(bot_id))
            entry, = self.helped([raw])
            self.assertIs(entry["followedCall"], followed, (pick, bot_id, bought))
            self.assertEqual(entry["modTaken"], bought)  # every purchase kept, relics and the removal too
            self.assertEqual(entry["bot"], raw["bot"])
            self.assertEqual(entry["ours"], {"pick": 0})
        entry, = self.helped([dict(base, taken=["CARD.A"], call={"src": "ours", "pick": 0, "model": 5, "conf": 0.5})])
        self.assertIs(entry["followedCall"], True)
        entry, = self.helped([dict(base, call={"src": "ours", "pick": 0})])  # nothing recorded as bought yet
        self.assertNotIn("followedCall", entry)

    def test_help_old_shop_entry_is_unchanged(self):
        entry, = self.helped([{"kind": "shop", "floor": 3, "options": ["CARD.A", "CARD.B"], "taken": ["CARD.B", "RELIC.X"]}])
        self.assertNotIn("followedCall", entry)
        self.assertEqual(entry["taken"], ["CARD.B"])  # the offered cards, as before the purchase list existed

    def test_help_card_select_is_kept_and_judged(self):
        base = {"kind": "card_select", "floor": 4, "select": "Upgrade", "source": "ENCHANT_X", "asked": False,
                "options": ["CARD.A", "CARD.B", "CARD.C"], "bot": {"kind": "card_select", "id": "CARD.B", "slot": 1, "net": "ab", "ms": 3}}
        for pick, taken, followed in ((1, ["CARD.B"], True), (1, ["CARD.A"], False), (1, [], False),
                                      (0, ["CARD.A", "CARD.C"], True), (-1, ["CARD.A"], None), (-1, [], None)):
            raw = dict(base, call={"src": "bot", "pick": pick}, taken=taken)
            entry, = self.helped([raw])
            self.assertEqual({k: v for k, v in entry.items() if k != "followedCall"}, raw)  # as sent
            self.assertEqual(entry.get("followedCall"), followed, (pick, taken))
        entry, = self.helped([dict(base, call={"src": "ours", "pick": 1})])
        self.assertNotIn("followedCall", entry)  # not taken yet

    def test_help_room_entries_as_the_mod_writes_them(self):
        """HelpLog.Room: options are ids (a map node "col_row"), pick -1 is the skip / proceed button, taken an id, "SKIP" or "PROCEED"."""
        bot = {"kind": "map_node", "id": "2_1", "slot": 0, "net": "ab", "ms": 4}
        cases = [("map_pick", ["2_1", "3_1"], 0, "2_1", True), ("map_pick", ["2_1", "3_1"], 0, "3_1", False),
                 ("rest", ["HEAL", "SMITH"], -1, "PROCEED", True), ("rest", ["HEAL", "SMITH"], -1, "HEAL", False),
                 ("reward", ["GOLD", "POTION"], -1, "SKIP", True), ("reward", ["GOLD", "POTION"], -1, "PROCEED", True),
                 ("reward", ["GOLD", "POTION"], 1, "PROCEED", False), ("treasure", ["RELIC.X", "RELIC.Y"], -1, "SKIP", True),
                 ("treasure", ["RELIC.X", "RELIC.Y"], 0, "RELIC.X", True)]
        for kind, options, pick, taken, followed in cases:
            raw = {"kind": kind, "floor": 3, "asked": False, "options": options, "call": {"src": "bot", "pick": pick},
                   "bot": bot, "ours": {"pick": 0}, "taken": taken}
            entry, = self.helped([raw])
            self.assertEqual({k: v for k, v in entry.items() if k != "followedCall"}, raw)
            self.assertIs(entry["followedCall"], followed, (kind, pick, taken))

    def test_help_call_with_no_choice_is_not_judged(self):
        for raw in ({"kind": "rest", "floor": 3, "options": [], "call": {"src": "bot", "pick": -1}, "taken": "PROCEED"},
                    {"kind": "map_pick", "floor": 3, "options": ["3_16"], "call": {"src": "bot", "pick": 0}, "taken": "3_16"}):
            entry, = self.helped([raw])
            self.assertNotIn("followedCall", entry)
            self.assertEqual(entry["call"], raw["call"])  # the call itself is kept

    def test_help_map_call_with_a_src_is_judged_too(self):
        entry, = self.helped([{"kind": "map", "floor": 3, "act": 0, "options": [[5, 2], [5, 4]], "taken": [5, 4],
                               "call": {"src": "bot", "pick": 1}}])
        self.assertIs(entry["followedCall"], True)
        entry, = self.helped([{"kind": "map", "floor": 3, "act": 0, "options": [[5, 2], [5, 4]], "taken": [5, 4],
                               "call": {"src": "ours", "pick": 0}}])
        self.assertIs(entry["followedCall"], False)

    def test_help_old_entries_without_a_src_parse_as_before(self):
        call = {"model": 5, "pick": 0, "bars": 1, "conf": 0.4, "take": [0.4], "skip": 0.2}
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"], "taken": ["CARD.A"], "call": call}])
        self.assertEqual(entry["call"], call)
        self.assertIs(entry["followedCall"], True)
        entry, = self.helped([{"kind": "ancient", "floor": 0, "options": ["RELIC.A"], "taken": "RELIC.A", "bars": 2}])
        self.assertNotIn("followedCall", entry)
        entry, = self.helped([{"kind": "map", "floor": 3, "act": 0, "options": [[5, 2]], "taken": [5, 2]}])
        self.assertNotIn("followedCall", entry)

    def test_bot_health_is_kept_on_the_run_and_absent_without_it(self):
        health = {"covered": 9, "bot_shown": 7, "ours": {"late": 1, "failed": 0}, "none": 0, "uncovered_ours": 2}
        base = minimal_run(1700000002, slay_my_stats_mod={"help": [], "bot_health": health})
        self.assertEqual(handler.run.parse_run_data(base, steam_id=STEAM_ID)["botHealth"], health)
        base = minimal_run(1700000002, slay_my_stats_mod={"help": [], "bot_health": "x"})
        self.assertNotIn("botHealth", handler.run.parse_run_data(base, steam_id=STEAM_ID))
        self.assertNotIn("botHealth", handler.run.parse_run_data(minimal_run(1700000002), steam_id=STEAM_ID))

    def test_help_a_bot_log_survives_ingest_but_a_comma_in_a_string_is_refused(self):
        """The upload check takes only [A-Za-z0-9_.-] in a string: a map node must be sent as "x_y", not "x,y"."""
        good = {"help": [{"kind": "map_pick", "floor": 2, "act": 0, "options": [[1, 1]], "taken": "1_1",
                          "call": {"src": "bot", "pick": 0, "bot": {"kind": "map_node", "id": "1_1", "slot": 0, "net": "ab", "ms": 3}}}],
                "bot_health": {"covered": 1, "bot_shown": 1}}
        self.assertIsNone(handler.unsafe_path(minimal_run(1700000002, slay_my_stats_mod=good)))
        bad = json.loads(json.dumps(good).replace('"1_1"', '"1,1"'))
        self.assertEqual(handler.unsafe_path(minimal_run(1700000002, slay_my_stats_mod=bad)) is None, False)

    def test_help_coop_run_keeps_only_the_uploaders_entries(self):
        data = minimal_run(1700000002, slay_my_stats_mod={"help": [{"kind": "rest", "floor": 1, "options": ["HEAL"], "taken": "HEAL",
                                                                   "call": {"src": "bot", "pick": 0}}]})
        data["players"] = [data["players"][0], dict(data["players"][0], id=2)]
        parsed = handler.run.parse_run_data(data, steam_id=STEAM_ID)
        self.assertEqual([e["kind"] for e in parsed["help"]], ["rest"])
        self.assertTrue(all("help" not in (s or {}) for s in parsed.get("partySeats", [])))

    def test_help_each_kind_is_parsed(self):
        got = self.helped([
            {"kind": "card", "floor": 1, "options": ["CARD.A"], "taken": ["CARD.A"]},
            {"kind": "shop", "floor": 2, "options": ["CARD.A", "CARD.B"], "taken": []},
            {"kind": "grid", "floor": 3, "options": ["CARD.A"], "taken": ["CARD.A"]},
            {"kind": "map", "floor": 3, "act": 0, "options": [[5, 2]], "taken": [5, 2]},
            {"kind": "relic", "floor": 3, "options": ["RELIC.X"]}])
        self.assertEqual([e["kind"] for e in got], ["card", "shop", "grid", "map", "relic"])  # any kind is kept whole
        self.assertEqual(got[4], {"kind": "relic", "floor": 3, "options": ["RELIC.X"]})
        self.assertEqual(got[2]["taken"], ["CARD.A"])            # a grid: only the mod can say
        self.assertEqual(got[2]["takenFrom"], "mod")
        self.assertEqual(got[1]["modTaken"], [])

    def test_help_skip_suggested_and_skipped_is_followed(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "skip": True,
                               "options": ["CARD.A", {"id": "CARD.B", "mark": "red"}]}],
                             floors=[[("CARD.A", False), ("CARD.B", False)]])
        self.assertEqual((entry["taken"], entry["takenFrom"], entry["followed"]), (["SKIP"], "run", True))
        self.assertFalse(entry["tookRed"])
        self.assertTrue(entry["skip"])

    def test_help_took_a_green_then_a_yellow_with_a_green_on_offer(self):
        options = [{"id": "CARD.A", "mark": "green"}, {"id": "CARD.B", "mark": "yellow"}, "CARD.C"]
        green, = self.helped([{"kind": "card", "floor": 1, "options": options}],
                             floors=[[("CARD.A", True), ("CARD.B", False), ("CARD.C", False)]])
        self.assertEqual((green["tookMarks"], green["followed"]), (["green"], True))
        yellow, = self.helped([{"kind": "card", "floor": 1, "options": options}],
                              floors=[[("CARD.A", False), ("CARD.B", True), ("CARD.C", False)]])
        self.assertEqual((yellow["tookMarks"], yellow["followed"], yellow["tookRed"]), (["yellow"], True, False))
        other, = self.helped([{"kind": "card", "floor": 1, "options": options}],
                             floors=[[("CARD.A", False), ("CARD.B", False), ("CARD.C", True)]])
        self.assertEqual((other["taken"], other["tookMarks"], other["followed"]), (["CARD.C"], ["none"], False))

    def test_help_took_a_red(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "options": [
            {"id": "CARD.A", "mark": "green"}, {"id": "CARD.B", "mark": "red"}]}],
            floors=[[("CARD.A", False), ("CARD.B", True)]])
        self.assertEqual((entry["tookMarks"], entry["tookRed"], entry["followed"]), (["red"], True, False))

    def test_help_the_run_file_wins_over_what_the_mod_says_was_taken(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "taken": ["CARD.B"], "options": [
            {"id": "CARD.A", "mark": "green"}, "CARD.B"]}], floors=[[("CARD.A", True), ("CARD.B", False)]])
        self.assertEqual((entry["taken"], entry["modTaken"], entry["followed"]), (["CARD.A"], ["CARD.B"], True))

    def test_help_an_entry_with_nothing_marked_is_not_counted(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A", "CARD.B"]}],
                             floors=[[("CARD.A", True), ("CARD.B", False)]])
        self.assertEqual(entry["taken"], ["CARD.A"])
        self.assertNotIn("followed", entry)

    def test_a_shop_item_not_listed_as_bought_was_given(self):
        """Solo: of what was obtained at a shop only what bought_potions / bought_relics lists is bought (a
        Cauldron's potions are not). A multiplayer save can lack a list, so there all of that kind reads as bought,
        while a list it has is read as in a solo run."""
        got = lambda *ids: [{"choice": i, "was_picked": True} for i in ids]
        node = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [
            {"relic_choices": got("RELIC.CAULDRON", "RELIC.X"),
             "potion_choices": got("POTION.A", "POTION.A", "POTION.B"),
             "bought_relics": ["RELIC.CAULDRON"], "bought_potions": ["POTION.A"]}]}
        none = {**node, "player_stats": [{k: v for k, v in node["player_stats"][0].items() if "bought" not in k}]}
        read = lambda n, players=1: handler.run.extract_timeline(
            {"players": [{}] * players, "map_point_history": [[n]]})[0]
        fields = ("relicsBought", "relicsRewarded", "potionsBought", "potionsRewarded")
        self.assertEqual([read(node)[f] for f in fields],
                         [["RELIC.CAULDRON"], ["RELIC.X"], ["POTION.A"], ["POTION.A", "POTION.B"]])
        self.assertEqual([read(none)[f] for f in fields],
                         [[], ["RELIC.CAULDRON", "RELIC.X"], [], ["POTION.A", "POTION.A", "POTION.B"]])
        # multiplayer, a Cauldron and no potion list: with no gold out every potion was given, and with gold out
        # none of these three is told, so none is shown as bought or given
        self.assertEqual([read(none, players=2)[f] for f in fields],
                         [["RELIC.CAULDRON", "RELIC.X"], [], [], ["POTION.A", "POTION.A", "POTION.B"]])
        paid = lambda *ids: {**node, "player_stats": [{"relic_choices": got("RELIC.CAULDRON"), "gold_spent": 200,
                                                       "potion_choices": got(*ids)}]}
        self.assertEqual([read(paid("POTION.A", "POTION.B"), players=2)[f] for f in fields],
                         [["RELIC.CAULDRON"], [], [], []])
        self.assertEqual([read(paid(*["POTION.A"] * 6), players=2)[f] for f in fields],
                         [["RELIC.CAULDRON"], [], ["POTION.A"], []])
        self.assertEqual(read(paid("POTION.A", "POTION.B"), players=2)["potionsUntold"], ["POTION.A", "POTION.B"])
        self.assertEqual(read(paid(*["POTION.A"] * 6), players=2)["potionsUntold"], ["POTION.A"] * 5)
        self.assertEqual([read(node, players=2)[f] for f in fields],
                         [["RELIC.CAULDRON"], ["RELIC.X"], ["POTION.A"], ["POTION.A", "POTION.B"]])
        potions_only = {**node, "player_stats": [{k: v for k, v in node["player_stats"][0].items()
                                                  if k != "bought_relics"}]}
        self.assertEqual([read(potions_only, players=2)[f] for f in fields],
                         [["RELIC.CAULDRON", "RELIC.X"], [], ["POTION.A"], ["POTION.A", "POTION.B"]])
        buys = lambda n, players=1: handler.run._shop_buys(
            {"players": [{}] * players, "map_point_history": [[n]]}, 0, {})[1]
        self.assertEqual(buys(node), {"ids": ["RELIC.CAULDRON", "POTION.A"], "potionsSure": True})
        self.assertEqual(buys(none), {"ids": [], "potionsSure": True})
        self.assertEqual(buys(none, players=2), {"ids": ["RELIC.CAULDRON", "RELIC.X"], "potionsSure": True})
        self.assertEqual(buys(potions_only, players=2),
                         {"ids": ["RELIC.CAULDRON", "RELIC.X", "POTION.A"], "potionsSure": True})

    def test_help_shop_buys_come_from_the_run(self):
        entry, = self.helped([{"kind": "shop", "floor": 1, "options": [
            {"id": "CARD.A", "mark": "green"}, "CARD.B"]}], floors=[[("CARD.A", False), ("CARD.B", True)]])
        self.assertEqual((entry["taken"], entry["followed"]), (["CARD.B"], False))

    def test_help_map_routes_shop_warned_and_the_path_walked(self):
        maps = [{"act": 0, "width": 7, "height": 15, "points": [[5, 2, "Monster", []]],
                 "path": [[5, 4], [6, 4], [7, 3]]}]
        entry = {"kind": "map", "floor": 4, "act": 0, "options": [[5, 2], [5, 4], [5, 5]],
                 "elites": [5, 4], "safe": [5, 2], "shop": [5, 5], "warned": [[7, 3, "red"], [9, 9, "bogus"]],
                 "taken": [5, 2]}
        got, = self.helped([entry], maps=maps)
        self.assertEqual((got["elites"], got["safe"], got["shop"]), ([5, 4], [5, 2], [5, 5]))
        self.assertEqual(got["warned"], [[7, 3, "red"]])
        self.assertEqual((got["taken"], got["takenFrom"], got["modTaken"]), ([5, 4], "run", [5, 2]))
        self.assertEqual((got["followed"], got["tookRed"], got["tookMarks"]), (True, True, ["green", "red"]))
        # no path in the run: the mod's own pick stands in, and a shop step is a yellow
        entry["taken"] = [5, 5]
        got, = self.helped([entry])
        self.assertEqual((got["takenFrom"], got["tookMarks"], got["followed"]), ("mod", ["yellow"], True))
        self.assertNotIn("tookRed", got)

    def test_help_malformed_entries_are_dropped_and_never_raise(self):
        bad = [{"kind": "card", "floor": "x", "options": ["CARD.A"]}, {"kind": "card", "floor": 2, "options": []},
               {"kind": "card", "floor": 2, "options": "CARD.A"}, {"kind": "map", "floor": 2, "options": [[1, 1]]},
               {"kind": "map", "floor": 2, "act": 0, "options": [[1, 1, 1], "x", [True, 1]]},
               {"kind": "card", "floor": 99999, "options": ["CARD.A"]}, "NotHelp", None, 5]
        self.assertEqual(self.helped(bad), [])
        weird = {"kind": "card", "floor": 1, "options": ["CARD.A"], "skip": "yes", "taken": "CARD.A"}
        got, = self.helped([weird])
        self.assertNotIn("skip", got)
        self.assertNotIn("modTaken", got)
        self.assertEqual(self.helped("nope"), [])
        self.assertEqual(len(self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"]}] * 500)), 400)
        self.assertEqual(len(self.helped([{"kind": "card", "floor": 1, "options": [f"CARD.C{i}" for i in range(30)]}])[0]["options"]), 12)

    def test_help_survives_the_ingest_round_trip(self):
        reported = {"help": [{"kind": "card", "floor": 4, "options": ["CARD.BASH"]}, "NotHelp"]}
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002, slay_my_stats_mod=reported)))
        plain, helped = self.store.runs()
        self.assertNotIn("help", plain)
        self.assertEqual(helped["help"], [{"kind": "card", "floor": 4, "asked": True, "options": [{"id": "CARD.BASH"}]}])

    def test_help_asked_defaults_to_true_and_false_is_kept(self):
        opts = ["CARD.A", "CARD.B"]
        missing, yes, no, shop, grid, mapped = self.helped([
            {"kind": "card", "floor": 1, "options": opts},
            {"kind": "card", "floor": 1, "asked": True, "options": opts},
            {"kind": "card", "floor": 2, "asked": False, "options": opts},
            {"kind": "shop", "floor": 3, "asked": False, "options": opts},
            {"kind": "grid", "floor": 4, "asked": "no", "options": opts},
            {"kind": "map", "floor": 5, "act": 0, "options": [[5, 2]], "asked": False}])
        self.assertIs(missing["asked"], True)
        self.assertIs(yes["asked"], True)
        self.assertIs(no["asked"], False)
        self.assertIs(shop["asked"], False)
        self.assertIs(grid["asked"], True)  # only a real false means not asked
        self.assertIs(mapped["asked"], False)  # a map entry gets no default, but a field the mod sent is kept

    def test_help_asked_differs_and_error_are_kept_trimmed(self):
        entry, = self.helped([{"kind": "card", "floor": 1, "asked": False, "options": ["CARD.A"],
                               "askedDiffers": {"pick": True, "bars": 2, "why": "x" * 500, "bad key!": 1, "obj": {"a": 1}},
                               "error": "boom" * 100}])
        self.assertEqual(entry["askedDiffers"], {"pick": True, "bars": 2, "why": "x" * handler.run.MAX_HELP_TEXT})
        self.assertEqual(len(entry["error"]), handler.run.MAX_HELP_TEXT)
        plain, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"], "askedDiffers": [1], "error": 5}])
        self.assertNotIn("askedDiffers", plain)
        self.assertNotIn("error", plain)

    def test_clicks_is_kept_as_a_whole_number_and_dropped_otherwise(self):
        base = {"kind": "map_pick", "floor": 3, "options": ["1_1", "2_1"], "asked": True}
        got = [self.helped([dict(base, **({} if c is None else {"clicks": c}))])[0] for c in (0, 2, 1.5, "2", True, -1, None, 10**9)]
        self.assertEqual([e.get("clicks", "dropped") for e in got], [0, 2, "dropped", "dropped", "dropped", "dropped", "dropped", "dropped"])
        card, = self.helped([{"kind": "card", "floor": 1, "options": ["CARD.A"], "clicks": 3}])
        self.assertEqual(card["clicks"], 3)  # any kind
        self.assertIn("clicks", handler.run.HELP_LOG_FIELDS)

    def test_help_every_marks_runs_whose_mod_logged_every_draft_screen(self):
        opts = ["CARD.A", "CARD.B"]
        def parsed(entries):
            return run.parse_run_data(minimal_run(1700000001, slay_my_stats_mod={"help": entries}), steam_id=STEAM_ID)
        self.assertIs(parsed([{"kind": "card", "floor": 1, "asked": False, "options": opts}])["helpEvery"], True)
        self.assertIs(parsed([{"kind": "shop", "floor": 1, "asked": True, "options": opts}])["helpEvery"], True)
        # an older mod: no asked key, so the stored asked: true is a default
        old = parsed([{"kind": "card", "floor": 1, "options": opts}])
        self.assertNotIn("helpEvery", old)
        self.assertIs(old["help"][0]["asked"], True)
        self.assertNotIn("helpEvery", parsed([{"kind": "card", "floor": 1, "asked": "no", "options": opts}]))
        self.assertNotIn("helpEvery", parsed([{"kind": "map", "floor": 1, "act": 0, "options": [[5, 2]], "asked": False}]))
        self.assertNotIn("helpEvery", run.parse_run_data(minimal_run(1700000001), steam_id=STEAM_ID))

    def test_help_counts_asked_only(self):
        opts = ["CARD.A", "CARD.B"]
        got = self.helped([{"kind": "card", "floor": 1, "options": opts},
                           {"kind": "card", "floor": 2, "asked": False, "options": opts},
                           {"kind": "shop", "floor": 3, "asked": False, "options": opts}])
        self.assertEqual(sum(1 for e in got if e["kind"] in ("card", "shop", "grid") and e["asked"]), 1)

    def test_what_a_mod_says_about_itself_is_cleaned_not_trusted(self):
        reported = {"mods": [
            {"id": "<img src=x onerror=alert(1)>", "version": "1.0 beta", "affects_gameplay": "yes"},
            {"id": "x" * 500}, {"id": ""}, {"id": 7}, {"version": "1"}, "NotAMod", None,
        ] + [{"id": f"Mod{i}"} for i in range(500)]}
        self.assertEqual(self.ingest(body_of(minimal_run(1700000001, slay_my_stats_mod=reported)))["added"], 1)
        mods = self.store.runs()[0]["mods"]
        self.assertEqual(mods[:2], [{"id": "_img_src_x_onerror_alert_1__", "version": "1.0_beta"}, {"id": "x" * 80}])
        # Only the first MAX_MODS_PER_RUN reported are looked at; five of those have no usable id.
        self.assertEqual(len(mods), run.MAX_MODS_PER_RUN - 5)

    def test_a_mod_report_that_is_not_a_list_is_ignored(self):
        for junk in ("yes", 3, ["A"], {"mods": "A"}, {"mods": {"id": "A"}}, {"modded": True}):
            self.assertNotIn("mods", run.parse_run_data(minimal_run(1700000001, slay_my_stats_mod=junk)))

    def test_a_custom_runs_modifiers_are_kept_as_plain_ids(self):
        listed = [{"id": "MODIFIER.SEALED_DECK"}, {"id": "MODIFIER.CHARACTER_CARDS", "props": {"model_ids": []}},
                  {"id": "<b>x</b>"}, {"nope": 1}, "junk"]
        parsed = run.parse_run_data(minimal_run(1700000001, game_mode="custom", modifiers=listed))
        self.assertEqual(parsed["mode"], "custom")
        self.assertEqual(parsed["modifiers"], ["MODIFIER.SEALED_DECK", "MODIFIER.CHARACTER_CARDS", "_b_x__b_"])
        # None listed, or not a list, leaves the key off like any run without them.
        for junk in ([], "yes", {"id": "A"}, None):
            self.assertNotIn("modifiers", run.parse_run_data(minimal_run(1700000002, game_mode="custom", modifiers=junk)))
        self.assertNotIn("modifiers", run.parse_run_data(minimal_run(1700000003)))

    def test_any_steam_account(self):
        # No list to be on: whoever Steam vouches for gets an upload.
        other = "76561198000000002"
        auth = self.authorize_mod(steam_id=other)
        self.assertEqual(auth["fields"]["key"], handler.raw_key(other, auth["uploadId"], NOW, mod=True))

    def test_someone_elses_ticket(self):
        # An id claimed with a real ticket for another account.
        self.assertRefused("bad_ticket", ticket_for="76561198000000002")
        self.assertRefused("bad_ticket", ticket="00")
        self.assertRefused("bad_ticket", get=steam_ticket_says(result="Invalid ticket"))
        self.assertEqual(self.store.objects, {})

    def test_bad_requests(self):
        for body in (None, [], {}, {"steamId": 76561198000000001}, {"steamId": "76561198000000001x"}):
            with self.subTest(body=body), self.assertRaises(handler.IngestError) as cm:
                handler.authorize_mod(body, self.store, fake_presign, now=NOW)
            self.assertEqual(cm.exception.code, "bad_request")

    def test_cooldown_is_short(self):
        self.authorize_mod()
        self.assertRefused("cooldown", now=NOW + handler.MOD_COOLDOWN_SECONDS - 1)
        self.authorize_mod(now=NOW + handler.MOD_COOLDOWN_SECONDS)

    def test_daily_cap(self):
        step = handler.MOD_COOLDOWN_SECONDS
        for i in range(handler.MOD_UPLOADS_PER_DAY):
            self.authorize_mod(now=NOW + i * step)
        last = NOW + handler.MOD_UPLOADS_PER_DAY * step
        self.assertEqual(self.assertRefused("rate_limited", now=last).status, 429)
        # Another player is unaffected, and the window slides.
        other = "76561198000000002"
        self.authorize_mod(now=last, steam_id=other)
        self.authorize_mod(now=NOW + handler.MOD_WINDOW_SECONDS + 1)

    def test_separate_from_the_sites_limits(self):
        # Right after a site upload, and more of them than one address gets
        # there: neither the site's cooldown nor its per-IP count applies.
        self.authorize()
        for i in range(handler.IP_UPLOADS_PER_HOUR + 2):
            self.authorize_mod(now=NOW + i * handler.MOD_COOLDOWN_SECONDS)
        self.assertEqual(len(self.store.json(handler.ip_limit_key("203.0.113.7"))["times"]), 1)
        self.authorize(now=NOW + 61)


class ModRunsTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved, handler._api_key = handler._api_key, "KEY"

    def tearDown(self):
        handler._api_key = self.saved

    def mod_runs(self, steam_id=STEAM_ID, ticket_for=None, get=None):
        get = get or steam_ticket_says(steam_id if ticket_for is None else ticket_for)
        return handler.mod_runs({"steamId": steam_id, "ticket": TICKET}, self.store,
                                verify=lambda t: handler.verify_ticket(t, get=get))

    def test_no_profile_yet(self):
        self.assertEqual(self.mod_runs(), {"slug": None, "runs": []})

    def test_every_run_on_the_profile_across_months(self):
        # Runs 40 days apart land in different month files; the answer has them all.
        later = 1700000001 + 40 * 86400
        self.ingest(body_of(minimal_run(1700000001), minimal_run(later)))
        self.assertEqual(self.mod_runs(), {"slug": "mrbean", "runs": [1700000001, later]})

    def test_writes_nothing(self):
        self.ingest(body_of(minimal_run(1700000001)))
        before = dict(self.store.objects)
        self.mod_runs()
        self.assertEqual(self.store.objects, before)

    def test_checked_like_an_upload(self):
        with self.assertRaises(handler.IngestError) as cm:
            self.mod_runs(ticket_for="76561198000000002")
        self.assertEqual(cm.exception.code, "bad_ticket")


class RelicRollUploadTests(Uploads, unittest.TestCase):
    """A mod upload is accepted the same with the chest log, without it and with a broken one."""
    CHEST = {"floor": 1, "relics": ["ANCHOR"], "votes": [0, 0], "got": [1],
             "rolls": [{"relic": 0, "who": [0, 1], "rounds": ["PS"]}]}

    def mod_upload(self, n, mod):
        run_data = multiplayer_run(1700000001 + n * 1000, round_ids=False)
        run_data["slay_my_stats_mod"] = mod
        key = handler.raw_key(STEAM_ID, "abcDEF123456abcd", NOW + n, mod=True)
        self.store.put(key, body_of(run_data), {}, None)
        return self.process(key, now=NOW + n)

    def test_the_run_is_kept_and_garbage_is_dropped(self):
        garbage = ["x y,z", None, {"floor": "a b", "relics": [{}]}, {**self.CHEST, "got": [0]}]
        for n, mod in enumerate(({"chests": [self.CHEST]}, {}, {"chests": garbage}, {"chests": "a b"})):
            res = self.mod_upload(n, mod)
            self.assertEqual((res["status"], res["added"], res["rejected"]), ("done", 1, 0), mod)
        stored = [r.get("relicRolls") for r in self.store.runs()]
        self.assertEqual(stored, [[self.CHEST], None, None, None])


class ProcessTests(Uploads, unittest.TestCase):
    def test_large_run_processed_from_either_door(self):
        # Size is capped by S3 at upload; a 12 MB run (real mod uploads reach
        # that) goes through from the site and from the mod alike.
        run_data = minimal_run(1700000001)
        run_data["telemetry"] = {"padding": "x" * (12 * 1024 * 1024)}
        body = body_of(run_data)
        for n, mod in enumerate((False, True)):
            with self.subTest(mod=mod):
                key = handler.raw_key(STEAM_ID, "abcDEF123456abcd", NOW + n, mod=mod)
                self.store.put(key, body, {}, None)
                self.assertEqual(self.process(key)["status"], "done")

    def result(self, key=None):
        m = handler.RAW_KEY_RE.match(key or self.last_key)
        return self.store.json(handler.result_key(m.group(3)))

    def test_first_upload_then_dedupe(self):
        res = self.ingest(body_of(minimal_run(1700000002), minimal_run(1700000001), minimal_run(1700000001)))
        self.assertEqual((res["added"], res["duplicates"], res["rejected"], res["total"]), (2, 0, 0, 2))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001, 1700000002])
        self.assertEqual(self.result(), res)
        self.assertEqual(res["status"], "done")

        res = self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000003)),
                          now=NOW + 120)
        self.assertEqual((res["added"], res["duplicates"], res["total"]), (1, 1, 3))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001, 1700000002, 1700000003])

    def test_raw_upload_is_kept(self):
        body = body_of(minimal_run(1700000001))
        self.ingest(body)
        self.assertEqual(self.store.objects[self.last_key][0], body)

    def test_stored_blob_is_gzip_json(self):
        self.ingest(body_of(minimal_run(1700000001)))
        blob = json.loads(gzip.decompress(self.store.objects["users/mrbean.json.gz"][0]))
        self.assertEqual(blob, {"v": 2, "name": "Mr. Bean!", "parser": run.PARSER_VERSION,
                                "months": {"2023-11": [1700000001]}, "noRaw": [],
                                "tally": {"2023-11": {"v": handler.TALLY_VERSION, "n": 1, "wins": 1, "a10": 0, "low": 1, "dread": 0,
                                                      "last": 1700000001,
                                                      "chars": {"IRONCLAD": [3, 0]}}}})
        month = json.loads(gzip.decompress(self.store.objects["users/mrbean/2023-11.json.gz"][0]))
        self.assertEqual((month["v"], [r["ts"] for r in month["runs"]]), (2, [1700000001]))

    def test_uploads_in_any_order_land_in_month_files(self):
        # 2024-03, 2023-07, then 2023-11 between them and a resend of 2023-07.
        self.ingest(body_of(minimal_run(1710000000), minimal_run(1690000000)))
        res = self.ingest(body_of(minimal_run(1700000000), minimal_run(1690000000)),
                          now=NOW + 120)
        self.assertEqual((res["added"], res["duplicates"], res["total"]), (1, 1, 3))
        self.assertEqual(self.store.months(), ["2023-07", "2023-11", "2024-03"])
        self.assertEqual(self.store.profile()["months"],
                         {"2023-07": [1690000000], "2023-11": [1700000000], "2024-03": [1710000000]})
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000000, 1700000000, 1710000000])

    def test_only_touched_months_are_written(self):
        self.ingest(body_of(minimal_run(1690000000), minimal_run(1700000000)))
        july = self.store.objects["users/mrbean/2023-07.json.gz"]
        self.ingest(body_of(minimal_run(1700000001)), now=NOW + 120)
        self.assertIs(self.store.objects["users/mrbean/2023-07.json.gz"], july)

    def test_resent_run_is_reparsed(self):
        self.ingest(body_of(minimal_run(1700000001)))
        res = self.ingest(body_of(minimal_run(1700000001, ascension=9)), now=NOW + 120)
        self.assertEqual((res["added"], res["duplicates"]), (0, 1))
        self.assertEqual(self.store.runs()[0]["asc"], 9)
        self.assertEqual(self.stats()["allRuns"], 1)  # counted once

    def test_nothing_new_does_not_write_profile(self):
        self.ingest(body_of(minimal_run(1700000001)))
        before = dict(self.store.objects)
        res = self.ingest(body_of(minimal_run(1700000001)), now=NOW + 120)
        self.assertEqual((res["added"], res["duplicates"], res["slug"], res["total"]), (0, 1, "mrbean", 1))
        for key in ("users/mrbean.json.gz", "users/mrbean/2023-11.json.gz", handler.INDEX_KEY):
            self.assertIs(self.store.objects[key], before[key])

    def put_v1_profile(self, *ts, **extra):
        """A profile from before month files: every run in the one file."""
        runs = [handler.run.parse_run_data(minimal_run(t), steam_id=STEAM_ID) for t in ts]
        self.store.put(handler.blob_key("mrbean"),
                       handler._pack({"v": 1, "name": "Mr. Bean!", "runs": runs, **extra}), {}, None)
        self.store.put(handler.id_key(STEAM_ID), handler._pack({"slug": "mrbean"}), {}, None)

    def test_legacy_profile_catch_up(self):
        # A profile from before raw uploads: no noRaw key, so none of its runs
        # have a raw copy until they're sent again.
        self.put_v1_profile(1700000001, 1700000002)
        self.ingest(body_of(minimal_run(1700000003)))
        self.assertEqual(self.store.profile()["noRaw"], [1700000001, 1700000002])
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)), now=NOW + 120)
        self.assertEqual(self.store.profile()["noRaw"], [])
        self.assertEqual(len(self.store.runs()), 3)

    def test_v1_profile_is_migrated_on_upload(self):
        self.put_v1_profile(1690000000, 1700000001, noRaw=[], parser=0)
        res = self.ingest(body_of(minimal_run(1710000000)))
        self.assertEqual((res["added"], res["total"]), (1, 3))
        doc = self.store.profile()
        self.assertEqual((doc["v"], doc["parser"], doc["noRaw"]), (2, 0, []))  # parser kept: not reparsed
        self.assertEqual(self.store.months(), ["2023-07", "2023-11", "2024-03"])
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000000, 1700000001, 1710000000])

    def test_migrate_profile_tool(self):
        self.put_v1_profile(1690000000, 1700000001, noRaw=[1690000000])
        self.assertTrue(handler.migrate_profile(self.store, "mrbean"))
        self.assertFalse(handler.migrate_profile(self.store, "mrbean"))  # already done
        self.assertEqual(self.store.profile()["noRaw"], [1690000000])
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000000, 1700000001])

    def test_rejected_runs_keep_the_upload(self):
        res = self.ingest(body_of(
            minimal_run(1700000001),
            minimal_run(1700000002, seed="<script>alert(1)</script>"),
            minimal_run(12),  # implausible start time
            [1, 2, 3],
            {"no": "fields"},
        ) + gzip.compress(b"\n{not json"))
        self.assertEqual((res["added"], res["rejected"]), (1, 5))
        self.assertIn(self.last_key, self.store.objects)

    def test_unparseable_run_shaped_upload_is_kept(self):
        # Looks like runs, but the parser can't take them: maybe the parser's
        # fault, so the upload stays for a rebuild after a fix.
        res = self.ingest(body_of(minimal_run(12), minimal_run(13)))
        self.assertEqual((res["status"], res["added"], res["rejected"]), ("done", 0, 2))
        self.assertIn(self.last_key, self.store.objects)
        self.assertNotIn(handler.id_key(STEAM_ID), self.store.objects)  # no empty profile

    def test_junk_is_deleted(self):
        for i, body in enumerate([b"not gzip", body_of({"no": "fields"}, [1]), body_of()]):
            res = self.ingest(body, now=NOW + 120 * i)
            self.assertEqual(res["status"], "failed", body)
            self.assertNotIn(self.last_key, self.store.objects)
            self.assertEqual(self.result()["status"], "failed")
        self.assertEqual(self.result()["error"], "no_runs")

    def test_other_keys_ignored(self):
        self.store.put("raw/not-a-steam-id/x.ndjson.gz", b"x", {}, None)
        self.assertIsNone(self.process("raw/not-a-steam-id/x.ndjson.gz"))
        self.assertIsNone(self.process(handler.raw_key(STEAM_ID, "A" * 16, NOW)))  # already gone

    def test_first_upload_creates_profile_record_and_index(self):
        res = self.ingest(body_of(minimal_run(1700000001)))
        self.assertEqual((res["slug"], res["name"]), ("mrbean", "Mr. Bean!"))
        self.assertEqual(self.store.slug(), "mrbean")
        self.assertEqual(self.store.index(),
                         [{"slug": "mrbean", "name": "Mr. Bean!", "runs": 1, "updated": int(NOW),
                           "wins": 1, "a10": 0, "low": 1, "dread": 0, "last": 1700000001,
                           "chars": {"IRONCLAD": [3, 0]}}])

    def test_steam_id_never_public(self):
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertNotIn(STEAM_ID, json.dumps(self.authorize(now=NOW + 120)["slug"]))
        for key, (data, *_rest) in self.store.objects.items():
            if key.startswith("users/"):
                self.assertNotIn(STEAM_ID, key)
                self.assertNotIn(STEAM_ID.encode(), gzip.decompress(data))

    def test_slugify(self):
        for name, slug in [("Mr. Bean!", "mrbean"), ("Zoë-99", "zoe99"), ("日本語", "player"),
                           ("a" * 80, "a" * 32), ("ＦＵＬＬ", "full")]:
            self.assertEqual(handler.slugify(name), slug, name)
        self.assertEqual(handler.clean_name("  x​\n y "), "x y")
        self.assertIsNone(handler.clean_name(" \t"))

    def test_same_name_gets_numbered_slug(self):
        self.ingest(body_of(minimal_run(1700000001)))
        res = self.ingest(body_of(minimal_run(1700000001)), steam_id="76561198000000002", name="mr bean")
        self.assertEqual(res["slug"], "mrbean-2")
        res = self.ingest(body_of(minimal_run(1700000001)), steam_id="76561198000000003", name="MRBEAN")
        self.assertEqual(res["slug"], "mrbean-3")
        self.assertEqual([p["slug"] for p in self.store.index()], ["mrbean", "mrbean-2", "mrbean-3"])

    def test_slug_taken_but_not_yet_indexed(self):
        self.store.put("users/mrbean.json.gz", b"x", {}, None)
        self.assertEqual(self.ingest(body_of(minimal_run(1700000001)))["slug"], "mrbean-2")
        self.assertEqual(self.store.objects["users/mrbean.json.gz"][0], b"x")

    def test_rename_keeps_slug(self):
        self.ingest(body_of(minimal_run(1700000001)))
        res = self.ingest(body_of(minimal_run(1700000002)), now=NOW + 120, name="Sir Bean")
        self.assertEqual((res["slug"], res["name"]), ("mrbean", "Sir Bean"))
        self.assertEqual([(p["slug"], p["name"], p["runs"]) for p in self.store.index()], [("mrbean", "Sir Bean", 2)])

    def test_new_player_without_name_is_retried(self):
        with self.assertRaises(handler.IngestError) as cm:
            self.ingest(body_of(minimal_run(1700000001)), name=None)
        self.assertEqual(cm.exception.status, 502)  # the Lambda retries it
        self.assertIn(self.last_key, self.store.objects)
        self.assertNotIn(handler.id_key(STEAM_ID), self.store.objects)
        res = self.process(self.last_key)
        self.assertEqual((res["added"], res["slug"]), (1, "mrbean"))

    def test_returning_player_keeps_name_if_steam_is_down(self):
        self.ingest(body_of(minimal_run(1700000001)))
        res = self.ingest(body_of(minimal_run(1700000002)), now=NOW + 120, name=None)
        self.assertEqual((res["added"], res["name"]), (1, "Mr. Bean!"))

    def test_redelivered_event_counts_once(self):
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        again = self.process(self.last_key)
        self.assertEqual((again["added"], again["duplicates"]), (0, 2))
        self.assertEqual(self.stats()["allRuns"], 2)

    def test_racing_upload_is_merged_not_lost(self):
        # Another upload's write lands between our read and our put; the
        # merge is redone on top of it.
        self.ingest(body_of(minimal_run(1700000001)))
        store = self.store

        class Racy(MemStore):
            pass
        racy = Racy()
        racy.objects, racy.puts = store.objects, store.puts
        orig_put = racy.put
        state = {"raced": False}

        def put(key, data, metadata, if_match):
            if key == "users/mrbean/2023-11.json.gz" and not state["raced"]:
                # The other upload writes the same month, a new one, and the
                # summary, all before ours does.
                state["raced"] = True
                handler._merge_upload(racy, STEAM_ID, body_of(minimal_run(1700000009), minimal_run(1702000000)),
                                      NOW, named("Mr. Bean!"))
            orig_put(key, data, metadata, if_match)
        racy.put = put
        self.store = racy
        res = self.ingest(body_of(minimal_run(1700000002)), now=NOW + 120)
        self.assertEqual(res["total"], 4)
        self.assertEqual([r["ts"] for r in racy.runs()], [1700000001, 1700000002, 1700000009, 1702000000])
        self.assertEqual(racy.profile()["months"], {"2023-11": [1700000001, 1700000002, 1700000009],
                                                    "2023-12": [1702000000]})
        self.assertEqual(self.stats()["allRuns"], 4)

    def test_racing_first_uploads_leave_no_orphan(self):
        class Racy(MemStore):
            def put(self, key, data, metadata, if_match):
                if key == handler.id_key(STEAM_ID) and key not in self.objects and not getattr(self, "done", 0):
                    self.done = 1
                    super().put(key, handler._pack({"slug": "elsewhere"}), {}, None)
                super().put(key, data, metadata, if_match)
        self.store = Racy()
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertNotIn("users/mrbean.json.gz", self.store.objects)
        self.assertEqual(self.store.profile()["months"], {"2023-11": [1700000001]})
        self.assertEqual(self.store.months("elsewhere"), ["2023-11"])

    def test_upload_caps(self):
        for cap, value, body, error in [
            ("MAX_RUNS_PER_UPLOAD", 2, body_of(*(minimal_run(1700000000 + i) for i in range(3))), "too_many_runs"),
            ("MAX_MONTHS_PER_UPLOAD", 1, body_of(minimal_run(1690000000), minimal_run(1700000000)),
             "too_many_months"),
        ]:
            self.setUp()
            old = getattr(handler, cap)
            setattr(handler, cap, value)
            try:
                res = self.ingest(body)
            finally:
                setattr(handler, cap, old)
            self.assertEqual((res["status"], res["error"]), ("failed", error))
            self.assertIn(self.last_key, self.store.objects)  # real runs: kept
            self.assertNotIn(handler.id_key(STEAM_ID), self.store.objects)  # nothing saved

    def test_stats_count_each_run_once(self):
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002, win=False)))
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000003, run_time=900)),
                    now=NOW + 120)
        s = self.stats()
        solo = s["solo"]
        self.assertEqual((s["allRuns"], solo["runs"], solo["wins"], solo["minutes"]), (3, 3, 2, 55))
        self.assertEqual(solo["chars"], {"IRONCLAD": [3, 2]})
        self.assertEqual(solo["records"]["fastestWin"]["mins"], 15)
        self.assertEqual(solo["records"]["fastestWin"]["slug"], "mrbean")

    def test_runs_below_floor_three_are_omitted_from_history_and_stats(self):
        node = {"map_point_type": "monster", "rooms": []}
        result = self.ingest(body_of(*[
            minimal_run(1700000000 + floor, win=False, was_abandoned=floor < 3,
                        map_point_history=[[node] * floor])
            for floor in (0, 1, 2, 3)
        ]))
        self.assertEqual((result["added"], result["skippedEarly"]), (1, 3))
        self.assertEqual([r["floor"] for r in self.store.runs()], [3])
        stats = self.stats()
        self.assertEqual((stats["allRuns"], stats["solo"]["runs"], stats["solo"]["wins"]), (1, 1, 0))

    def test_stats_count_picks_and_buys_per_character(self):
        def stored(won, cards, relics=None):
            return {"char": "IRONCLAD", "won": won, "mins": 20,
                    "cardsOffered": cards, "relicsOffered": relics or {}}
        bash = "CARD.BASH"
        runs = [
            stored(True, {bash: [{"type": "monster", "picked": True}, {"type": "shop", "picked": True}],
                          "CARD.ANGER": [{"type": "monster", "picked": False}]},
                   {"RELIC.ANCHOR": [{"type": "shop", "picked": True}]}),
            stored(False, {bash: [{"type": "shop", "picked": True}]}),
        ]
        total = handler.merge_stats(handler.tally(runs[:1], "a"), handler.tally(runs[1:], "b"))
        picks = total["solo"]["picks"]["IRONCLAD"]
        # [obtained, wins, buys, wins when bought, offers, wins when skipped, granted, wins of granted, shop offers, wins not bought]
        self.assertEqual(picks["cards"], {bash: [3, 2, 2, 1, 3, 0, 0, 0, 2, 0], "CARD.ANGER": [0, 0, 0, 0, 1, 1, 0, 0, 0, 0]})
        self.assertEqual(picks["relics"], {"RELIC.ANCHOR": [1, 1, 1, 1, 1, 0, 0, 0, 1, 0]})

    def test_stats_merge_onto_totals_recounted_before_offers_were_kept(self):
        old = {"solo": {"picks": {"IRONCLAD": {"cards": {"CARD.BASH": [2, 1, 0, 0]}}}}}
        delta = handler.tally([{"char": "IRONCLAD", "won": True, "mins": 9,
                                "cardsOffered": {"CARD.BASH": [{"type": "monster", "picked": True}]}}], "a")
        total = handler.merge_stats(old, delta)
        self.assertEqual(total["solo"]["picks"]["IRONCLAD"]["cards"]["CARD.BASH"], [3, 2, 0, 0, 1, 0, 0, 0, 0, 0])

    def test_handed_over_relics_are_picks_but_not_offers(self):
        run = {"char": "IRONCLAD", "won": True, "mins": 9, "relicsOffered": {
            "RELIC.BLACK_BLOOD": [{"type": "ancient", "picked": True, "granted": True}],
            "RELIC.PEARL": [{"type": "ancient", "picked": False}, {"type": "ancient", "picked": True}]}}
        relics = handler.tally([run], "a")["solo"]["picks"]["IRONCLAD"]["relics"]
        self.assertEqual(relics["RELIC.BLACK_BLOOD"], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(relics["RELIC.PEARL"], [1, 1, 0, 0, 2, 1, 0, 0, 0, 0])

    def test_seed_entry_is_compact_and_skips_seedless_runs(self):
        run = {"seed": "S1", "char": "IRONCLAD", "won": True, "ts": 5, "asc": 3, "build": "v1",
               "cardsOffered": {"CARD.BASH": [{"floor": 2, "type": "monster", "enc": "E.X", "picked": True},
                                              {"floor": 9, "type": "shop", "enc": None, "picked": False}]},
               "relicsOffered": {}, "mp": True}
        self.assertEqual(handler.seed_entry(run), {
            "s": "S1", "c": "IRONCLAD", "w": 1, "t": 5, "a": 3, "b": "v1", "p": True,
            "o": {"CARD.BASH": [[2, "monster", "E.X", 1], [9, "shop", None, 0]]}, "r": {}})
        self.assertIsNone(handler.seed_entry({"char": "IRONCLAD", "ts": 6}))

    def test_merge_seeds_replaces_by_ts_and_sorts(self):
        have = [{"t": 3, "s": "A"}, {"t": 1, "s": "B"}]
        self.assertEqual(handler.merge_seeds(have, [{"t": 3, "s": "C"}, {"t": 2, "s": "D"}]),
                         [{"t": 1, "s": "B"}, {"t": 2, "s": "D"}, {"t": 3, "s": "C"}])

    def test_upload_writes_the_seed_file_and_remove_takes_it_along(self):
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        self.ingest(body_of(minimal_run(1700000003)), now=NOW + 120)
        got = self.store.get(handler.seeds_key("mrbean"))
        doc = handler._unpack(got[0])
        self.assertEqual(doc["v"], 1)
        self.assertEqual([e["t"] for e in doc["runs"]], [1700000001, 1700000002, 1700000003])
        self.assertEqual(doc["runs"][0]["s"], "ABC123")
        handler.remove_profile(self.store, "mrbean", raw=True)
        self.assertNotIn(handler.seeds_key("mrbean"), self.store.objects)

    def test_stats_split_multiplayer_and_leave_out_daily_blitz_and_custom(self):
        second = {"character": "CHARACTER.SILENT", "deck": [], "relics": []}
        players = [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}, second]
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002, players=players, win=False),
                            minimal_run(1700000003, game_mode="daily"),
                            minimal_run(1700000004, game_mode="blitz"), minimal_run(1700000005, game_mode="dread"),
                            minimal_run(1700000006, game_mode="custom"),
                            minimal_run(1700000007, game_mode="custom", players=players)))
        s = self.stats()
        self.assertEqual((s["allRuns"], s["solo"]["runs"], s["multi"]["runs"], s["multi"]["wins"]), (7, 2, 1, 0))

    def test_multiplayer_reads_only_the_local_players_stats(self):
        # The uploader is index 1 in this run, so every per-player field must
        # come from their own player_stats entry, never index 0's.
        self.ingest(body_of(multiplayer_run(1700000001)))
        run_doc = self.store.runs()[0]
        self.assertTrue(run_doc["mp"])
        self.assertEqual(run_doc["char"], "SILENT")
        self.assertEqual(list(run_doc["cardsOffered"]), ["CARD.SNAKEBITE"])
        self.assertEqual([n["cardPicked"] for n in run_doc["timeline"] if n["cardPicked"]], ["CARD.SNAKEBITE"])
        self.assertEqual(run_doc["timeline"][0]["hpAfter"], 70)
        self.assertEqual(run_doc["timeline"][0]["goldGained"], 100)
        # The party's characters, in the save's slot order, never their Steam IDs.
        self.assertEqual(run_doc["party"], ["IRONCLAD", "SILENT"])

    def test_multiplayer_ids_shared_is_kept_per_co_op_run(self):
        self.ingest(body_of(minimal_run(1700000001, multiplayerIdsShared=False),
                            multiplayer_run(1700000002),
                            {**multiplayer_run(1700000003), "multiplayerIdsShared": False},
                            {**multiplayer_run(1700000004), "multiplayerIdsShared": True}))
        by_ts = {r["ts"]: r for r in self.store.runs()}
        self.assertNotIn("multiplayerIdsShared", by_ts[1700000001])      # solo: no partners
        self.assertIs(by_ts[1700000002]["multiplayerIdsShared"], True)   # absent = shared
        self.assertIs(by_ts[1700000003]["multiplayerIdsShared"], False)
        self.assertIs(by_ts[1700000004]["multiplayerIdsShared"], True)

    def test_party_is_kept_for_multiplayer_runs_only(self):
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertNotIn("party", self.store.runs()[0])
        self.ingest(body_of(multiplayer_run(1700000002)), now=NOW + 120)
        self.assertEqual([r["party"] for r in self.store.runs() if "party" in r], [["IRONCLAD", "SILENT"]])
    def test_shop_card_buys_come_from_cards_gained(self):
        # The shelf (card_choices) is all was_picked false; the bought card is
        # in cards_gained -- both cardsOffered (Most bought) and the Run Detail
        # timeline must see it as a buy, and the shelf card as skipped.
        self.ingest(body_of(shop_run(1700000001)))
        run_doc = self.store.runs()[0]
        loc = run_doc["cardsOffered"]["CARD.SNAKEBITE"][0]
        self.assertEqual((loc["type"], loc["picked"]), ("shop", True))
        node = run_doc["timeline"][0]
        self.assertEqual(node["cardsBought"], ["CARD.SNAKEBITE"])
        self.assertEqual(node["cardPicked"], "CARD.SNAKEBITE")
        self.assertEqual(node["cardsSkipped"], ["CARD.ANGER"])

    def test_cards_gained_without_an_offer_are_not_picks(self):
        # An event handing over a card, and a rest-site CLONE duplicating one,
        # are not choices -- they must not show up as picked. This is the guard
        # for the whole class of "looks like a pick but isn't": only a shop
        # (a real offer you pay for) may turn cards_gained into picks.
        self.ingest(body_of(nonoffer_run(1700000001)))
        run_doc = self.store.runs()[0]
        self.assertEqual(run_doc["cardsOffered"], {})
        event_node, rest_node = run_doc["timeline"][:2]
        for node in (event_node, rest_node):
            self.assertEqual((node["cardPicked"], node["cardsBought"], node["cardsRewarded"]),
                             (None, [], []))
        self.assertEqual(rest_node["restChoice"], "CLONE")

    def test_an_event_fight_stays_the_event_on_the_map(self):
        # The fight is a second room behind the event's own. The map keeps showing the
        # event; the fight's turns and encounter sit beside it.
        event = {"model_id": "EVENT.X", "turns_taken": 0}
        fight = {"model_id": "ENCOUNTER.Y", "monster_ids": ["MONSTER.Z"], "turns_taken": 3}
        node = {"map_point_type": "unknown", "rooms": [event, fight], "player_stats": [{}]}
        got = handler.run.extract_timeline({"map_point_history": [[node]]})[0]
        self.assertEqual((got["enc"], got["fight"], got["turns"]), ("EVENT.X", "ENCOUNTER.Y", 3))
        plain = {"map_point_type": "monster", "rooms": [fight], "player_stats": [{}]}
        self.assertNotIn("fight", handler.run.extract_timeline({"map_point_history": [[plain]]})[0])

    def test_multiplayer_matches_float_rounded_steam_ids(self):
        # Some game builds write the Steam ID as a float64, which rounds the
        # last digits (76561198012345678 -> 76561198012345680). The uploader
        # must still be found in their own run, not fall back to index 0.
        self.ingest(body_of(multiplayer_run(1700000001, round_ids=True)))
        run_doc = self.store.runs()[0]
        self.assertEqual(run_doc["char"], "SILENT")
        self.assertEqual(list(run_doc["cardsOffered"]), ["CARD.SNAKEBITE"])

    def test_stats_retry_on_conflict(self):
        class Busy(MemStore):
            clashes = 2
            def put(self, key, data, metadata, if_match):
                if key == handler.STATS_KEY and self.clashes:
                    self.clashes -= 1
                    raise handler.StoreConflict()
                super().put(key, data, metadata, if_match)
        self.store = Busy()
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertEqual(self.stats()["solo"]["runs"], 1)

    def test_tallies_add_up_to_a_recount(self):
        parse = lambda ts, **kw: handler.run.parse_run_data(minimal_run(ts, **kw))
        a = [parse(1700000001), parse(1700000002, win=False)]
        b = [parse(1700000003, run_time=900), parse(1700000004, run_time=3000)]
        merged = handler.merge_stats(handler.merge_stats(handler.empty_stats(), handler.tally(a, "x")),
                                     handler.tally(b, "y"))
        whole = handler.merge_stats(handler.empty_stats(), handler.tally(a + b, "y"))
        self.assertEqual(merged, whole)
        self.assertEqual(merged["solo"]["records"]["fastestWin"]["mins"], 15)


class SpoolTelemetryTests(unittest.TestCase):
    def test_round_trips_through_disk_later_copy_wins(self):
        a = {"v": 3, "log": [{"q": 1, "f": 0, "t": 0, "k": "fight0", "a": {}}], "truncated": False}
        b = {"v": 3, "log": [{"q": 2, "f": 0, "t": 0, "k": "fight0", "a": {"x": 1}}], "truncated": False}
        with handler.Spool() as spool:
            spool.add_telemetry(100, a)
            spool.add_telemetry(200, a)
            spool.add_telemetry(100, b)
            self.assertEqual(dict(spool.telemetry()), {100: b, 200: a})

    def test_spool_upload_can_skip_keeping_telemetry(self):
        ev = [{"k": "fight0", "f": 1, "t": 0, "q": 0, "a": {"enc": "ENCOUNTER.JAW_WORM"}},
              {"k": "fight1", "f": 1, "t": 1, "q": 1, "a": {}}]
        r = minimal_run(1700000001)
        r["telemetry"] = {"v": 3, "log": ev}
        body = body_of(r)
        for keep, want in ((True, [1700000001]), (False, [])):
            with handler.Spool() as spool:
                handler.spool_upload(body, STEAM_ID, spool, keep_telemetry=keep)
                self.assertEqual([ts for ts, _ in spool.telemetry()], want)


class ShorterCopyTests(Uploads, unittest.TestCase):
    """A later copy of a run with a shorter log, or none, must not cost the run its figures."""

    TS = 1700000001

    def copy(self, events=None):
        fight = {"map_point_type": "monster",
                 "rooms": [{"room_type": "monster", "model_id": "ENCOUNTER.TOAD", "turns_taken": 1}]}
        run = minimal_run(self.TS, build_id="v0.114.0", map_point_history=[[fight, {}, {}]])
        if events:
            run["telemetry"] = {"v": 3, "log": [{"q": q, "f": 0, "t": 1, "k": k, "a": a}
                                                for q, (k, a) in enumerate(events, 1)]}
        return run

    LOG = [("fight0", {"enc": "ENCOUNTER.TOAD", "hp": 80}), ("turn0", {}),
           ("hp", {"c": "enemy", "enemy": True, "d": -30}),
           ("hit", {"by": "P", "t": "enemy", "enemy": True, "unb": 30}), ("fight1", {})]

    def figures(self):
        (run,) = self.store.runs()
        return {k: run.get(k) for k in ("measured", "records", "logCut", "logUnsettled")}

    def test_a_rebuild_keeps_the_figures_of_the_fuller_log(self):
        for later in (self.LOG[:2], None):
            with self.subTest(later=later and len(later)):
                self.store = MemStore()
                self.ingest(body_of(self.copy(self.LOG)))
                full = self.figures()
                self.assertTrue(full["measured"] and full["records"])
                self.ingest(body_of(self.copy(later)), now=NOW + 120)
                key = handler.telemetry_key(STEAM_ID, self.TS)
                stored = self.store.get(key)
                for dry_run in (True, False):
                    handler.rebuild_profile(self.store, STEAM_ID, dry_run=dry_run)
                self.assertEqual(self.figures(), full)
                self.assertEqual(self.store.get(key), stored)  # not even rewritten

    def test_the_stored_log_is_read_with_the_log_health_of_its_own_copy(self):
        bad = {"v": 1, "incompleteFights": [0]}
        for full_health, later_health in ((bad, None), (None, bad)):
            with self.subTest(full=full_health):
                self.store = MemStore()
                for n, (events, health) in enumerate(((self.LOG, full_health), (None, later_health))):
                    run = self.copy(events)
                    if health:
                        run["slay_my_stats_mod"] = {"logHealth": health}
                    self.ingest(body_of(run), now=NOW + 120 * n)
                handler.rebuild_profile(self.store, STEAM_ID)
                (got,) = self.store.runs()
                self.assertEqual(got.get("logHealth"), full_health)
                self.assertEqual(bool(got.get("measured")), not full_health)

    def rebuilt_after(self, full):
        self.ingest(body_of(self.copy(self.LOG[:4])))  # what the shorter copy gives on its own
        newest = self.figures()
        self.assertTrue(newest["measured"] and newest["records"])
        self.store = MemStore()
        self.ingest(body_of(full))
        fuller = self.figures()
        self.ingest(body_of(self.copy(self.LOG[:4])), now=NOW + 120)
        handler.rebuild_profile(self.store, STEAM_ID)
        return fuller, newest, self.figures()

    def test_a_figure_only_the_later_copy_gives_is_kept(self):
        _, newest, got = self.rebuilt_after(self.copy([("turn0", {})] * 6))  # a fuller log without the fight
        self.assertEqual(got["measured"], newest["measured"])
        self.assertLessEqual(set(newest["records"]), set(got["records"] or {}))

    def test_a_rebuild_keeps_a_row_only_the_stored_log_has(self):
        self.ingest(body_of(self.copy(self.LOG)))
        full = self.figures()
        self.assertTrue(full["measured"])
        self.store.delete(self.last_key)  # the stored log is now fuller than every raw copy
        for n, events in enumerate((self.LOG[:2], self.LOG[:1]), 1):
            self.ingest(body_of(self.copy(events)), now=NOW + 120 * n)
        handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(self.figures(), full)

    def test_a_fight_the_fuller_log_calls_incomplete_is_not_published(self):
        full = self.copy(self.LOG)
        full["slay_my_stats_mod"] = {"logHealth": {"v": 1, "incompleteFights": [0]}}
        fuller, _, got = self.rebuilt_after(full)
        self.assertEqual(got, fuller)  # no row, and the fuller log's records alone
        self.assertIsNone(got["measured"])

    def test_an_abandoned_attempt_is_not_published(self):
        fuller, _, got = self.rebuilt_after(self.copy(self.LOG[:4] + [("restart", {})]))
        self.assertEqual(got, fuller)
        self.assertIsNone(got["measured"])

    def test_a_floor_two_finished_attempts_claim_is_not_published(self):
        fuller, _, got = self.rebuilt_after(self.copy(self.LOG + self.LOG))
        self.assertEqual(got, fuller)
        self.assertIsNone(got["measured"])

    def test_a_replay_of_a_missing_profile_keeps_the_fuller_log(self):
        self.ingest(body_of(self.copy(self.LOG)))
        full = self.figures()
        self.ingest(body_of(self.copy(self.LOG[:2])), now=NOW + 120)
        for key in [k for k in self.store.objects if k.startswith(("u/", "users/")) and "_uploads" not in k]:
            del self.store.objects[key]
        self.assertTrue(handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 240, lookup_name=named("Mr. Bean!"))["new"])
        self.assertEqual(self.figures(), full)

    def test_an_upload_without_the_log_keeps_the_published_figures(self):
        self.ingest(body_of(self.copy(self.LOG)))
        full = self.figures()
        self.ingest(body_of(self.copy()), now=NOW + 120)
        self.assertEqual(self.figures(), full)


class RebuildTests(Uploads, unittest.TestCase):
    def test_rebuild_reparses_raw_and_keeps_legacy_runs(self):
        legacy = handler.run.parse_run_data(minimal_run(1600000000), steam_id=STEAM_ID)
        handler.save_profile(self.store, STEAM_ID, None, None, "Mr. Bean!", [legacy], {}, NOW)
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        self.ingest(body_of(minimal_run(1700000003)), now=NOW + 120)

        # Simulate an old parser's output on the profile.
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        runs = self.store.runs()
        for r in runs:
            r["asc"] = -1
        handler.save_profile(self.store, STEAM_ID, slug, etag, doc["name"], runs, {}, NOW,
                             no_raw=doc["noRaw"])

        dry = handler.rebuild_profile(self.store, STEAM_ID, dry_run=True)
        self.assertEqual(self.store.runs()[1]["asc"], -1)
        summary = handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(dry, summary)
        self.assertEqual((summary["runs"], summary["fromRaw"], summary["noRaw"], summary["dropped"]), (4, 3, 1, 0))
        runs = self.store.runs()
        self.assertEqual([r["asc"] for r in runs], [-1, 3, 3, 3])  # the legacy run can't be rebuilt
        self.assertEqual(self.store.profile()["noRaw"], [1600000000])

    def test_rebuild_drops_months_left_empty(self):
        # A run whose raw copy is gone (say, stripped) leaves the profile, and
        # so does its month file when it was the only run in it.
        self.ingest(body_of(minimal_run(1690000000), minimal_run(1700000000)))
        self.store.delete(self.last_key)
        self.ingest(body_of(minimal_run(1700000000)), now=NOW + 120)
        with self.assertRaises(handler.IngestError) as cm:  # it would remove a published run
            handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(cm.exception.code, "would_drop")
        self.assertEqual(self.store.months(), ["2023-07", "2023-11"])
        summary = handler.rebuild_profile(self.store, STEAM_ID, allow_drop={1690000000})
        self.assertEqual((summary["runs"], summary["dropped"]), (1, 1))
        self.assertEqual(self.store.months(), ["2023-11"])
        self.assertEqual(self.store.profile()["months"], {"2023-11": [1700000000]})

    def test_rebuild_removes_early_runs_from_raw_and_legacy_profiles(self):
        legacy = handler.run.parse_run_data(minimal_run(1600000000, map_point_history=[]), steam_id=STEAM_ID)
        early = minimal_run(1700000001, map_point_history=[[{}, {}]])
        full = minimal_run(1700000002)
        handler.save_profile(self.store, STEAM_ID, None, None, "Mr. Bean!", [legacy], {}, NOW)
        self.ingest(body_of(early, full))
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        processed = self.store.runs() + [handler.run.parse_run_data(early, steam_id=STEAM_ID)]
        handler.save_profile(self.store, STEAM_ID, slug, etag, doc["name"], processed, {}, NOW,
                             no_raw=doc["noRaw"])
        raw = self.store.get(self.last_key)

        summary = handler.rebuild_profile(self.store, STEAM_ID, now=NOW)

        self.assertEqual((summary["runs"], summary["dropped"], summary["noRaw"]), (1, 2, 0))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000002])
        self.assertEqual(handler._read_index(self.store)[0][0]["runs"], 1)
        self.assertEqual(self.store.get(self.last_key), raw)

    def _racing_store(self, times, month=None, base=1700000100, creates=False):
        """A store where an upload lands just before the rebuild's conditional month write,
        the first `times` tries (None: every try); `month` limits it to that month's file."""
        test = self

        class Racing(MemStore):
            landed = 0
            busy = False

            def _race(self, key):
                if (not re.search(r"/\d{4}-\d{2}\.json\.gz$", key) or self.busy
                        or (month and not key.endswith(f"/{month}.json.gz"))
                        or (times is not None and self.landed >= times)):
                    return
                self.busy = True  # the racing upload's own writes pass through
                try:
                    self.landed += 1
                    test.ingest(body_of(minimal_run(base + self.landed)), now=NOW + 1000 * self.landed)
                finally:
                    self.busy = False

            def put(self, key, data, metadata, if_match):
                if if_match is not None or creates:
                    self._race(key)
                super().put(key, data, metadata, if_match)

            def delete(self, key, if_match=None):
                if if_match is not None:
                    self._race(key)
                super().delete(key, if_match)
        return Racing()

    def test_rebuild_reruns_when_an_upload_lands_before_the_month_write(self):
        self.store = self._racing_store(1)
        self.ingest(body_of(minimal_run(1700000000)))
        self.assertEqual(self.store.landed, 0)
        summary = handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 99999)
        self.assertEqual(self.store.landed, 1)
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000000, 1700000101])
        self.assertEqual(summary["runs"], 2)
        self.assertEqual(self.store.profile()["months"], {"2023-11": [1700000000, 1700000101]})

    def test_rebuild_reruns_when_an_upload_lands_before_a_month_delete(self):
        self.store = self._racing_store(1, month="2023-07", base=1690000100)
        self.ingest(body_of(minimal_run(1690000000), minimal_run(1700000000)))
        self.store.delete(self.last_key)
        self.ingest(body_of(minimal_run(1700000000)), now=NOW + 120)
        # July's only run has lost its raw copy, so the rebuild deletes the month; an upload
        # lands in July first, the delete is refused, and the rerun keeps the new run.
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 99999, allow_drop={1690000000})
        self.assertEqual(self.store.landed, 1)
        self.assertEqual(self.store.profile()["months"]["2023-07"], [1690000101])
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000101, 1700000000])

    def test_rebuild_reruns_when_an_upload_creates_a_new_month_first(self):
        self.store = self._racing_store(1, month="2023-07", base=1690000100, creates=True)
        self.ingest(body_of(minimal_run(1700000000)))
        # A July raw copy the summary doesn't list yet; the rebuild will create July.
        auth = self.authorize(now=NOW + 120)
        self.store.put(auth["fields"]["key"], body_of(minimal_run(1690000000)), {}, None)
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 99999)
        self.assertEqual(self.store.landed, 1)
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000000, 1690000101, 1700000000])

    def test_rebuild_replaces_an_unlisted_month_file(self):
        self.ingest(body_of(minimal_run(1700000000)))
        auth = self.authorize(now=NOW + 120)
        self.store.put(auth["fields"]["key"], body_of(minimal_run(1690000000)), {}, None)
        slug = self.store.slug()
        orphan = handler.month_key(slug, "2023-07")
        self.store.put(orphan, handler._pack({"v": 2, "runs": [{"ts": 1690000555}]}), {}, None)
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 99999)
        self.assertEqual([r["ts"] for r in self.store.runs()], [1690000000, 1700000000])

    def test_rebuild_gives_up_busy_when_a_month_moves_every_time(self):
        self.store = self._racing_store(None)
        self.ingest(body_of(minimal_run(1700000000)))
        with self.assertRaises(handler.IngestError) as cm:
            handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 99999)
        self.assertEqual((cm.exception.status, cm.exception.code), (503, "busy"))
        self.assertEqual(self.store.landed, handler.MERGE_RETRIES)
        # Only the uploads wrote the month; each of their runs is still there.
        ts = [r["ts"] for r in self.store.runs()]
        self.assertEqual(ts, [1700000000] + [1700000100 + i for i in range(1, handler.MERGE_RETRIES + 1)])

    def test_remove_profile(self):
        self.ingest(body_of(minimal_run(1690000000), minimal_run(1700000000)))
        self.ingest(body_of(minimal_run(1700000001)), steam_id="76561198000000002", name="Other")
        dry = handler.remove_profile(self.store, "mrbean", raw=True, dry_run=True)
        self.assertIn("users/mrbean.json.gz", self.store.objects)
        self.assertEqual(handler.remove_profile(self.store, "mrbean", raw=True), dry)
        self.assertEqual(dry["steamIds"], [STEAM_ID])
        self.assertEqual([k for k in self.store.objects if "mrbean" in k or STEAM_ID in k and "limits" not in k], [])
        self.assertEqual([p["slug"] for p in self.store.index()], ["other"])
        self.assertEqual(len(self.store.runs("76561198000000002")), 1)  # someone else's: untouched
        # Their next upload starts over, under the same slug.
        res = self.ingest(body_of(minimal_run(1700000000)), now=NOW + 120)
        self.assertEqual((res["slug"], res["added"], res["total"]), ("mrbean", 1, 1))

    def test_remove_runs(self):
        self.ingest(body_of(minimal_run(1690000000), minimal_run(1700000000), minimal_run(1700000001)))
        self.store.put(handler.telemetry_key(STEAM_ID, 1700000001), handler._pack({"v": 1}), {}, None)
        dry = handler.remove_runs(self.store, "mrbean", [1700000001, 1699999999], dry_run=True)
        self.assertEqual(dry["months"], {"2023-11": [1700000001]})
        self.assertEqual(dry["missing"], [1699999999])
        self.assertEqual(len(dry["raw"]), 1)
        self.assertEqual(len(self.store.runs(STEAM_ID)), 3)  # a dry run changes nothing
        got = handler.remove_runs(self.store, "mrbean", [1700000001, 1699999999])
        self.assertEqual(got, dry)
        self.assertEqual(dry["telemetry"], [handler.telemetry_key(STEAM_ID, 1700000001)])
        self.assertEqual(self.store.profile()["months"], {"2023-07": [1690000000], "2023-11": [1700000000]})
        self.assertEqual([p["runs"] for p in self.store.index()], [2])
        self.assertNotIn(handler.telemetry_key(STEAM_ID, 1700000001), self.store.objects)
        # A rebuild from the raw uploads can't bring it back.
        summary = handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual(summary["runs"], 2)
        self.assertEqual(self.store.profile()["months"], {"2023-07": [1690000000], "2023-11": [1700000000]})

    def test_remove_runs_drops_a_month_and_raw_upload_left_empty(self):
        self.ingest(body_of(minimal_run(1690000000)))
        self.ingest(body_of(minimal_run(1700000000)), now=NOW + 120)
        handler.remove_runs(self.store, "mrbean", [1700000000])
        self.assertEqual(self.store.months(), ["2023-07"])
        self.assertEqual(len([k for k in self.store.objects if k.startswith(f"raw/{STEAM_ID}/")]), 1)

    def test_rebuild_needs_a_profile(self):
        with self.assertRaises(handler.IngestError):
            handler.rebuild_profile(self.store, STEAM_ID)


class RunEndAndGuardTests(Uploads, unittest.TestCase):
    """The run's `end` block, per-seat HP presence and the ascension guard (parser v17)."""

    def room(self, rtype, mid, **stats):
        return {"map_point_type": rtype, "rooms": [{"room_type": rtype, "model_id": mid}],
                "player_stats": [stats or {"current_hp": 40, "max_hp": 80}]}

    def parse(self, **extra):
        return handler.run.parse_run_data(minimal_run(1700000001, **extra))

    def test_end_of_a_death_in_a_combat_room(self):
        mph = [[self.room("monster", "ENCOUNTER.JAW_WORM", current_hp=0, max_hp=80)]]
        end = self.parse(win=False, map_point_history=mph, killed_by_encounter="ENCOUNTER.JAW_WORM")["end"]
        self.assertEqual(end, {"abandoned": False, "room_type": "monster", "room_id": "ENCOUNTER.JAW_WORM",
                               "killed_by_encounter": "ENCOUNTER.JAW_WORM", "killed_by_event": None})

    def test_end_of_a_death_outside_combat(self):
        mph = [[self.room("monster", "ENCOUNTER.X"), self.room("event", "EVENT.BYRDONIS_NEST", current_hp=0)]]
        end = self.parse(win=False, map_point_history=mph, killed_by_event="EVENT.BYRDONIS_NEST")["end"]
        self.assertEqual((end["room_type"], end["room_id"]), ("event", "EVENT.BYRDONIS_NEST"))
        self.assertEqual((end["killed_by_encounter"], end["killed_by_event"]), (None, "EVENT.BYRDONIS_NEST"))

    def test_end_of_an_abandoned_run(self):
        mph = [[self.room("monster", "ENCOUNTER.X")]]
        end = self.parse(win=False, was_abandoned=True, map_point_history=mph)["end"]
        self.assertIs(end["abandoned"], True)
        self.assertEqual((end["killed_by_encounter"], end["killed_by_event"]), (None, None))

    def test_a_missing_value_stays_null(self):
        raw = minimal_run(1700000001, map_point_history=[])
        for key in ("was_abandoned", "killed_by_encounter"):
            raw.pop(key)
        self.assertEqual(handler.run.parse_run_data(raw)["end"], {
            "abandoned": None, "room_type": None, "room_id": None,
            "killed_by_encounter": None, "killed_by_event": None})

    def test_a_missing_local_seat_hp_is_marked_not_zero_filled(self):
        node = self.room("monster", "ENCOUNTER.X", max_hp=80)  # no current_hp for the seat
        known = self.room("monster", "ENCOUNTER.Y", current_hp=0, max_hp=80)
        got = self.parse(map_point_history=[[node, known]])["timeline"]
        self.assertEqual([t["hpKnown"] for t in got], [False, True])
        self.assertEqual(got[1]["hpAfter"], 0)  # a recorded 0 stays distinguishable from a missing one

    def test_a_partner_seat_without_stats_is_marked_unknown(self):
        raw = multiplayer_run(1700000001)
        node = raw["map_point_history"][0][0]
        node["player_stats"][0].pop("current_hp")
        raw["map_point_history"] = [[node, dict(node)]]
        parsed = handler.run.parse_run_data(raw, steam_id=STEAM_ID)
        seat = next(s for s in parsed["partySeats"] if s)
        self.assertTrue(all("hpKnown" in t for t in seat["timeline"]))
        self.assertFalse(any(t["hpKnown"] for t in seat["timeline"]))

    def test_a_seat_with_no_stats_does_not_borrow_seat_zeros_hp(self):
        raw = multiplayer_run(1700000001)   # the uploader is seat 1
        node = raw["map_point_history"][0][0]
        node["player_stats"] = [node["player_stats"][0]]  # only seat 0 has stats
        parsed = handler.run.parse_run_data(raw, steam_id=STEAM_ID)
        self.assertIs(parsed["timeline"][0]["hpKnown"], False)

    def test_a_history_without_an_integer_ascension_is_refused(self):
        for bad in (None, "3", 3.5, True):
            raw = minimal_run(1700000001)
            raw.pop("ascension")
            if bad is not None:
                raw["ascension"] = bad
            with self.assertRaises(handler.run.RunRejected):
                handler.run.parse_run_data(raw)

    def test_an_upload_without_ascension_is_rejected_and_logged(self):
        raw = minimal_run(1700000001)
        raw.pop("ascension")
        with handler.Spool() as spool, patch("builtins.print") as out:
            counts = handler.spool_upload(body_of(raw, minimal_run(1700000002)), STEAM_ID, spool)
        self.assertEqual(counts[:2], (1, 1))
        logged = [json.loads(c.args[0]) for c in out.call_args_list]
        self.assertIn({"run_rejected": 1700000001, "reason": "ascension_missing"}, logged)

    def test_a_rebuild_keeps_the_existing_run_whose_raw_copy_lacks_ascension(self):
        self.ingest(body_of(minimal_run(1700000001), minimal_run(1700000002)))
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        runs = self.store.runs()
        for r in runs:  # stand in for an older parser's output on the profile
            r["asc"] = -1
        handler.save_profile(self.store, STEAM_ID, slug, etag, doc["name"], runs, {}, NOW, no_raw=doc["noRaw"])
        before = {r["ts"]: dict(r) for r in self.store.runs()}
        broken = minimal_run(1700000001)
        broken.pop("ascension")
        self.store.put(self.last_key, body_of(broken, minimal_run(1700000002)), {}, self.store.etag(self.last_key))
        with patch("builtins.print") as out:
            summary = handler.rebuild_profile(self.store, STEAM_ID)
        self.assertEqual((summary["runs"], summary["dropped"]), (2, 0))
        after = {r["ts"]: r for r in self.store.runs()}
        self.assertEqual(after[1700000001], before[1700000001])  # kept as published (asc -1)
        self.assertEqual(after[1700000002]["asc"], 3)            # the other run was re-parsed
        logged = [json.loads(c.args[0]) for c in out.call_args_list if c.args and str(c.args[0]).startswith("{")]
        self.assertIn({"run_rejected": 1700000001, "reason": "ascension_missing"}, logged)


class HoldTests(Uploads, unittest.TestCase):
    """Runs naming a character, card, relic or event the game data lacks are held, not processed."""
    KNOWN = frozenset({"CHARACTER.IRONCLAD", "CHARACTER.SILENT", "CARD.STRIKE_IRONCLAD",
                       "CARD.FOLLOW_THROUGH", "RELIC.BURNING_BLOOD", "EVENT.NEOW", "EVENT.TRASH_HEAP"})

    def setUp(self):
        super().setUp()
        self.saved = handler._known
        handler._known = self.KNOWN

    def tearDown(self):
        handler._known = self.saved

    def run_with(self, ts, character="CHARACTER.IRONCLAD", cards=(), relics=(), teammate=None, **extra):
        players = [{"character": character, "deck": [{"id": c} for c in cards],
                    "relics": [{"id": r} for r in relics]}]
        if teammate:
            players.append({"character": teammate, "deck": [], "relics": []})
        return minimal_run(ts, players=players, **extra)

    def test_records_and_badges_ride_on_the_run(self):
        # A v3 event log: one fight, one turn, Block 12, a 30-damage card hit with 5 overkill.
        ev = [{"k": "fight0", "f": 1, "t": 0, "q": 0, "a": {"enc": "ENCOUNTER.JAW_WORM"}},
              {"k": "play1", "f": 1, "t": 1, "q": 1, "a": {"auto": False, "instance": 7}},
              {"k": "hit", "f": 1, "t": 1, "q": 2, "a": {"by": "P", "t": "JawWorm", "total": 30, "ovk": 5, "card": "CARD.BASH"}},
              {"k": "blk", "f": 1, "t": 1, "q": 3, "a": {"c": "P", "n": 12}}]
        r = self.run_with(1700000001, cards=["CARD.STRIKE_IRONCLAD"])
        r["players"][0]["badges"] = [{"id": "ELITE", "rarity": "silver", "extra": "x"}]
        r["telemetry"] = {"v": 3, "log": ev}
        plain = self.run_with(1700000002, cards=["CARD.STRIKE_IRONCLAD"])
        self.ingest(body_of(r, plain))
        got = {x["ts"]: x for x in self.store.runs()}
        rec = got[1700000001]["records"]
        self.assertEqual((rec["damageInTurn"]["n"], rec["blockInTurn"]["n"], rec["largestHit"]["n"]), (35, 12, 35))
        self.assertEqual(got[1700000001]["badges"], [{"id": "ELITE", "rarity": "silver"}])
        self.assertNotIn("records", got[1700000002])
        self.assertNotIn("badges", got[1700000002])

    def test_a_modded_character_card_or_relic_is_held(self):
        res = self.ingest(body_of(
            self.run_with(1700000001, cards=["CARD.STRIKE_IRONCLAD"], relics=["RELIC.BURNING_BLOOD"]),
            self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD"),
            self.run_with(1700000003, cards=["CARD.LIMIT_BREAK_MOD"]),
            self.run_with(1700000004, relics=["RELIC.THREAD"])))
        self.assertEqual((res["added"], res["rejected"], res["held"]), (1, 0, 3))
        self.assertEqual(res["heldIds"], ["CARD.LIMIT_BREAK_MOD", "CHARACTER.CLOUD-CLOUD", "RELIC.THREAD"])
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001])

    def test_held_runs_stay_in_raw(self):
        body = body_of(self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD"))
        res = self.ingest(body)
        self.assertEqual(self.store.objects[self.last_key][0], body)
        self.assertEqual((res["added"], res["held"]), (0, 1))

    def test_a_modded_event_is_held(self):
        modded = self.run_with(1700000001)
        modded["map_point_history"] = [[{}, {"rooms": [{"model_id": "EVENT.BUTT_WALL", "room_type": "event"}]}, {}]]
        core = self.run_with(1700000002)
        core["map_point_history"] = [[{"rooms": [{"model_id": "EVENT.NEOW", "room_type": "event"}]},
                                      {"rooms": [{"model_id": "EVENT.TRASH_HEAP", "room_type": "event"}]}, {}]]
        res = self.ingest(body_of(modded, core))
        self.assertEqual((res["added"], res["held"], res["heldIds"]), (1, 1, ["EVENT.BUTT_WALL"]))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000002])

    def test_events_go_unchecked_without_known_events(self):
        handler._known = self.KNOWN - {"EVENT.NEOW", "EVENT.TRASH_HEAP"}
        modded = self.run_with(1700000001)
        modded["map_point_history"] = [[{}, {"rooms": [{"model_id": "EVENT.BUTT_WALL", "room_type": "event"}]}, {}]]
        res = self.ingest(body_of(modded))
        self.assertEqual(res["added"], 1)
        self.assertNotIn("held", res)

    def test_retired_content_is_known(self):
        res = self.ingest(body_of(self.run_with(1700000001, cards=["CARD.FOLLOW_THROUGH"])))
        self.assertEqual(res["added"], 1)
        self.assertNotIn("held", res)

    def test_a_modded_teammate_holds_the_run(self):
        res = self.ingest(body_of(self.run_with(1700000001, teammate="CHARACTER.REMILIA_CHARACTER_REMILIA")))
        self.assertEqual((res["added"], res["held"]), (0, 1))

    def test_without_game_data_nothing_is_held(self):
        handler._known = frozenset()
        res = self.ingest(body_of(self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD")))
        self.assertEqual(res["added"], 1)
        self.assertNotIn("held", res)

    def test_a_newcomer_with_every_run_held_still_shows(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD")))
        subject, body = handler.build_digest(self.store, NOW + 3600)
        self.assertEqual(subject, "Slay My Stats: 0 new run(s) from 0 player(s) yesterday")
        self.assertIn("Players with no profile yet: 1 run(s), all held", body)
        self.assertIn("From modded runs: 1 run held (CLOUD).", body)

    def test_once_the_game_data_catches_up_a_rebuild_adds_them(self):
        self.ingest(body_of(self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD")))
        self.assertIsNone(self.store.objects.get("users/mrbean.json.gz"))
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, dry_run=True)
        self.assertEqual((s["runs"], s["held"]), (0, 1))
        handler._known = self.KNOWN | {"CHARACTER.CLOUD-CLOUD"}
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, dry_run=True)
        self.assertEqual((s["runs"], s["held"]), (1, 0))
        self.assertIsNone(self.store.objects.get("users/mrbean.json.gz"))  # dry run wrote nothing
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, lookup_name=named("Mr. Bean!"))
        self.assertEqual((s["slug"], s["runs"], s["new"]), ("mrbean", 1, True))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000002])
        self.assertEqual(self.stats()["allRuns"], 1)

    def test_a_rebuild_drops_runs_now_held(self):
        handler._known = frozenset()  # processed before the hold existed
        self.ingest(body_of(self.run_with(1700000001),
                            self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD")))
        handler._known = self.KNOWN
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW)
        # Held now, but already published: it keeps its published record.
        self.assertEqual((s["runs"], s["held"], s["heldKept"], s["dropped"]), (2, 1, 1, 0))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001, 1700000002])

    def build_known(self):
        """The known IDs as the Lambda bundle lists them (with builds): snapshots for v1 and v3,
        none for v2, which sits between them with no mapping."""
        import build_known_ids
        return self.KNOWN | frozenset(build_known_ids.build({}, {}, {}, builds=["v1.0.0", "v3.0.0"]))

    def ingest_published_across_builds(self):
        """Five runs published before the hold: v1 (1), v2 (2, 3), v3 (4), and 5 on v1; the
        v2 runs arrive in two uploads, one of them twice. Then the bundle's known IDs apply."""
        handler._known = frozenset()
        runs = {n: self.run_with(1700000000 + n, build_id=b)
                for n, b in ((1, "v1.0.0"), (2, "v2.0.0"), (3, "v2.0.0"), (4, "v3.0.0"), (5, "v1.0.0"))}
        self.ingest(body_of(runs[1], runs[2]), now=NOW)
        self.ingest(body_of(runs[3], runs[4]), now=NOW + 120)
        self.ingest(body_of(runs[2]), now=NOW + 240)  # a duplicate upload of a held run
        self.ingest(body_of(runs[5]), now=NOW + 360)
        self.key_of_5 = self.last_key
        handler._known = self.build_known()
        self.assertEqual(handler.unknown_ids(runs[2]), set())  # a build with no snapshot holds nothing
        self.assertEqual(handler.unknown_ids(runs[1]), set())

    def test_a_rebuild_keeps_published_runs_from_a_build_with_no_game_data(self):
        """Runs on a build between snapshots are published, and a rebuild re-reads them from raw/ into
        the profile (the runs once held only for their build come in this way)."""
        self.ingest_published_across_builds()
        want = [1700000001, 1700000002, 1700000003, 1700000004, 1700000005]
        self.assertEqual([r["ts"] for r in self.store.runs()], want)
        for dry in (True, False):
            s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, dry_run=dry)
            self.assertEqual((s["runs"], s["held"], s["heldKept"], s["dropped"], s["proposedDrops"]),
                             (5, 0, 0, 0, []))
            self.assertNotIn("heldIds", s)
            self.assertEqual([r["ts"] for r in self.store.runs()], want)
            self.assertEqual(sorted(sum(self.store.profile()["months"].values(), [])), want)

    def test_held_counts_add_up_across_uploads_and_a_duplicate_counts_once(self):
        handler._known = self.build_known()
        modded = ["CARD.MODDED"]
        self.ingest(body_of(self.run_with(1700000002, build_id="v1.0.0", cards=modded)))
        self.ingest(body_of(self.run_with(1700000003, build_id="v1.0.0", cards=modded),
                            self.run_with(1700000002, build_id="v1.0.0", cards=modded)), now=NOW + 120)
        self.ingest(body_of(self.run_with(1700000001, build_id="v1.0.0")), now=NOW + 240)
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, dry_run=True)
        self.assertEqual((s["runs"], s["held"], s["heldKept"]), (1, 2, 0))

    def test_a_held_copy_never_overwrites_a_valid_parse_of_the_same_run(self):
        handler._known = frozenset()
        self.ingest(body_of(self.run_with(1700000002, build_id="v1.0.0", cards=["CARD.MODDED"])))
        handler._known = self.build_known()
        mid = self.last_key
        self.ingest(body_of(self.run_with(1700000002, build_id="v1.0.0")), now=NOW + 120)  # same ts, valid
        self.assertNotEqual(self.last_key, mid)
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW)
        self.assertEqual((s["runs"], s["fromRaw"], s["held"]), (1, 1, 0))
        self.assertEqual(self.store.runs()[0]["build"], "v1.0.0")

    def test_a_rebuild_that_would_remove_a_published_run_refuses_and_writes_nothing(self):
        self.ingest_published_across_builds()
        self.store.delete(self.key_of_5)  # run 5 loses its raw copy: a rebuild would remove it
        before = dict(self.store.objects)
        dry = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, dry_run=True)
        self.assertEqual((dry["proposedDrops"], dry["runs"], dry["dropped"]), ([1700000005], 4, 1))
        with self.assertRaises(handler.IngestError) as cm:
            handler.rebuild_profile(self.store, STEAM_ID, now=NOW)
        self.assertEqual(cm.exception.code, "would_drop")
        self.assertIn("1700000005", cm.exception.message)
        self.assertEqual(self.store.objects, before)
        # Only the exact start time lets it through.
        for wrong in (set(), {1700000004}, {1700000006}):
            with self.assertRaises(handler.IngestError):
                handler.rebuild_profile(self.store, STEAM_ID, now=NOW, allow_drop=wrong)
            self.assertEqual(self.store.objects, before)
        s = handler.rebuild_profile(self.store, STEAM_ID, now=NOW, allow_drop={1700000005})
        self.assertEqual((s["runs"], s["dropped"], s["heldKept"]), (4, 1, 0))
        self.assertEqual([r["ts"] for r in self.store.runs()], [1700000001, 1700000002, 1700000003, 1700000004])

    def test_held_runs_count_toward_the_cap(self):
        saved = handler.MAX_RUNS_PER_UPLOAD
        handler.MAX_RUNS_PER_UPLOAD = 2
        try:
            with self.assertRaises(handler.IngestError):
                handler.spool_upload(body_of(*(self.run_with(1700000000 + i, character="CHARACTER.X")
                                               for i in range(3))), STEAM_ID, handler.Spool(), {})
        finally:
            handler.MAX_RUNS_PER_UPLOAD = saved

    def test_odd_ids_never_get_this_far(self):
        res = self.ingest(body_of(self.run_with(1700000001, cards=["CARD.WITH A SPACE"]),
                                  self.run_with(1700000002, cards=["CARD." + "X" * 200])))
        self.assertEqual((res["rejected"], res.get("held")), (2, None))

    def test_the_installed_game_version_is_stored_apart_from_the_build(self):
        mod = {"installed_game_version": "v0.115.0"}
        res = self.ingest(body_of(minimal_run(1700000001, slay_my_stats_mod=mod),
                                  minimal_run(1700000002)))
        self.assertEqual((res["added"], res["rejected"]), (2, 0))
        runs = {r["ts"]: r for r in self.store.runs()}
        self.assertEqual((runs[1700000001]["build"], runs[1700000001]["installedGameVersion"]),
                         ("v0.99.1", "v0.115.0"))
        self.assertNotIn("installedGameVersion", runs[1700000002])

    def test_the_installed_game_version_the_mod_writes_at_the_top_level_is_stored(self):
        # the shape the mod sends (Uploader.cs): "installed_game_version" beside the run's own keys
        res = self.ingest(body_of(minimal_run(1700000001, installed_game_version="v0.115.0"),
                                  minimal_run(1700000002)))
        self.assertEqual((res["added"], res["rejected"]), (2, 0))
        runs = {r["ts"]: r for r in self.store.runs()}
        self.assertEqual((runs[1700000001]["build"], runs[1700000001]["installedGameVersion"]),
                         ("v0.99.1", "v0.115.0"))
        self.assertNotIn("installedGameVersion", runs[1700000002])

    def test_a_real_shaped_mod_upload_line_lands_every_field_where_the_server_keeps_it(self):
        # Guard against the mod and the server drifting apart: the line is built by hand to match
        # the mod's Uploader.Enqueue, and every field the mod sends must come out the other side.
        line = (Path(__file__).resolve().parent / "fixtures" / "mod_upload" / "line.json").read_text(encoding="utf-8")
        sent = json.loads(line)
        self.assertEqual(sorted(set(sent) & {"slay_my_stats_mod", "telemetry", "installed_game_version"}),
                         ["installed_game_version", "slay_my_stats_mod", "telemetry"])
        res = self.ingest(gzip.compress(line.encode()))
        self.assertEqual((res["added"], res["rejected"]), (1, 0))
        stored = self.store.runs()[0]
        self.assertEqual(stored["installedGameVersion"], sent["installed_game_version"])
        self.assertEqual(stored["mods"], [{"id": "SlayMyStats", "version": "0.0.12"},
                                          {"id": "SomeOtherMod", "version": "1.2.3", "gameplay": True}])
        self.assertTrue(self.store.json(handler.telemetry_key(STEAM_ID, 1700000001)))
        month = handler.month_key("mrbean", handler.month_of(1700000001))
        self.assertNotIn("telemetry", json.dumps(self.store.json(month)))

    def test_a_built_in_advice_label_is_accepted_and_stored_with_a_dot(self):
        mod = {"help": [{"kind": "card", "floor": 1, "options": ["CARD.A"], "rules": "built-in:123"}]}
        res = self.ingest(body_of(minimal_run(1700000001, slay_my_stats_mod=mod)))
        self.assertEqual((res["added"], res["rejected"]), (1, 0))
        self.assertNotIn("rejectedWhy", res)
        self.assertEqual(self.store.runs()[0]["help"][0]["rules"], "built-in.123")

    def test_a_rejected_run_says_where_but_never_what(self):
        secret = "bad value<script>"
        bad = minimal_run(1700000001)
        bad["players"][0]["character"] = secret  # a character check_safe refuses
        res = self.ingest(body_of(bad, minimal_run(1700000002)))
        self.assertEqual((res["added"], res["rejected"]), (1, 1))
        self.assertEqual(len(res["rejectedWhy"]), 1)
        self.assertNotIn("script", json.dumps(res))
        self.assertRegex(res["rejectedWhy"][0], r"^[A-Za-z0-9_.\[\]\-?]{1,80}$")

    def test_unsafe_path_names_the_first_refused_part(self):
        self.assertIsNone(handler.unsafe_path({"a": [1, "ok"], "b": None}))
        self.assertEqual(handler.unsafe_path({"help": [{"rules": "built-in:1"}]}), "help[].rules")
        self.assertEqual(handler.unsafe_path({"a": {"b c": 1}}), "a.b?c")
        self.assertEqual(handler.unsafe_path({"a": 1, "b": ["x", ["y z"]]}), "b[][]")
        self.assertLessEqual(len(handler.unsafe_path({"k" * 200: 1})), 80)

    def test_rejected_why_is_distinct_sorted_and_capped_at_five(self):
        runs = []
        for i in range(14):
            r = minimal_run(1700000000 + i)
            r["players"][0]["character"] = "bad value"
            runs.append(r)
        with patch.object(handler, "unsafe_path", side_effect=[f"k{i % 7}" for i in range(14)]):
            res = self.ingest(body_of(*runs))
        self.assertEqual(res["rejected"], 14)
        self.assertEqual(res["rejectedWhy"], ["k0", "k1", "k2", "k3", "k4"])

    def test_known_ids_cover_the_game_data(self):
        import build_known_ids
        ids = build_known_ids.build(
            {"CARD.BASH": {"pool": "IRONCLAD"}, "CARD.MADNESS": {"pool": "colorless"}},
            {"RELIC.BURNING_BLOOD": {}}, {"_about": "notes", "CARD.SCARE": "v0.109.1"})
        self.assertEqual(ids, ["CARD.BASH", "CARD.MADNESS", "CARD.SCARE", "CHARACTER.IRONCLAD",
                               "RELIC.BURNING_BLOOD"])
        with_events = build_known_ids.build({}, {}, {}, {"EVENT.TRASH_HEAP": {}})
        self.assertIn("EVENT.TRASH_HEAP", with_events)
        self.assertIn("EVENT.NEOW", with_events)  # an Ancient: not in the Events page's catalog

    def test_known_ids_list_the_builds_that_have_game_data(self):
        import build_known_ids
        ids = build_known_ids.build({}, {}, {}, builds=["v0.114.0", "v0.115.0"])
        self.assertEqual(ids, ["BUILD.v0.114.0", "BUILD.v0.115.0"])

    def test_a_build_without_game_data_holds_nothing_but_unknown_content_there_depends_on_mods(self):
        known = frozenset({"CARD.BASH", "BUILD.v0.114.0"})
        run = lambda build, card="CARD.BASH", **extra: {"build_id": build, "players": [{"deck": [{"id": card}]}], **extra}
        self.assertEqual(handler.unknown_ids(run("v0.114.0"), known), set())
        self.assertEqual(handler.unknown_ids(run("v0.115.0"), known), set())   # no snapshot: not held
        self.assertEqual(handler.unknown_ids(run("v0.111.1"), known), set())
        self.assertEqual(handler.unknown_ids(run("UNKNOWN"), known), set())
        # A new card on a build with no snapshot is the new game's own; on a snapshot build it is a mod's.
        self.assertEqual(handler.unknown_ids(run("v0.115.0", "CARD.NEW"), known), set())
        self.assertEqual(handler.unknown_ids(run("v0.114.0", "CARD.NEW"), known), {"CARD.NEW"})
        gameplay = {"slay_my_stats_mod": {"mods": [{"id": "M", "affects_gameplay": True}]}}
        self.assertEqual(handler.unknown_ids(run("v0.115.0", "CARD.NEW", **gameplay), known), {"CARD.NEW"})
        released = frozenset(known | {"BUILD.v0.115.0"})
        self.assertEqual(handler.unknown_ids(run("v0.115.0", "CARD.NEW"), released), {"CARD.NEW"})

    def test_no_build_entries_means_no_build_is_checked(self):
        known = frozenset({"CARD.BASH"})
        self.assertEqual(handler.unknown_ids({"build_id": "v9.9.9", "players": []}, known), set())

    def test_the_digest_names_what_was_held(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000001),
                            self.run_with(1700000002, character="CHARACTER.CLOUD-CLOUD")))
        _, body = handler.build_digest(self.store, NOW + 3600)
        self.assertIn("1 new run(s) from 1 upload(s), via ? - new player, 1 held", body)
        self.assertIn("From modded runs: 1 run held (CLOUD).", body)



# ---------------------------------------------------------------------------
# Co-op links
# ---------------------------------------------------------------------------

# Far enough apart that rounding through a float64 (spacing 16 here) keeps them apart.
PAL_ID = "76561198012345678"
ATK_ID = "76561198087654321"


def coop_copy(start_time, ids=(STEAM_ID, PAL_ID), chars=("IRONCLAD", "SILENT"), seed="COOPSEED1", **extra):
    """One player's copy of a co-op game: every copy lists the same party, in the
    same order, with that player's own start time."""
    players = [{"id": pid, "character": f"CHARACTER.{c}", "deck": [], "relics": []}
               for pid, c in zip(ids, chars)]
    return minimal_run(start_time, players=players, seed=seed, **extra)


class CoopLinkTests(Uploads, unittest.TestCase):
    NAMES = {STEAM_ID: "Mr. Bean!", PAL_ID: "Pal", ATK_ID: "Atkins"}

    def upload(self, steam_id, *runs, now=NOW):
        # A fresh address each time: these tests are about links, not the per-IP limit.
        self.ip = getattr(self, "ip", 0) + 1
        auth = handler.authorize(steam_id, f"203.0.113.{self.ip}", self.store, fake_presign, now=now)
        key = auth["fields"]["key"]
        self.store.put(key, body_of(*runs), {}, None)
        return handler.process_upload(key, self.store, now=now, lookup_name=lambda s: self.NAMES[s])

    def links(self, slug):
        key = handler.links_key(slug)
        return self.store.json(key)["runs"] if key in self.store.objects else {}

    def test_both_copies_link_whoever_uploads_first(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.assertEqual(self.links("mrbean"), {})  # the partner has no copy yet
        self.upload(PAL_ID, coop_copy(1700000003))
        self.assertEqual(self.links("mrbean"), {"1700000000": {"i": 0, "with": [{"slug": "pal", "ts": 1700000003, "i": 1}]}})
        self.assertEqual(self.links("pal"), {"1700000003": {"i": 1, "with": [{"slug": "mrbean", "ts": 1700000000, "i": 0}]}})

    def test_three_player_game(self):
        ids, chars = (STEAM_ID, PAL_ID, ATK_ID), ("SILENT", "IRONCLAD", "SILENT")
        for n, sid in enumerate(ids):
            self.upload(sid, coop_copy(1700000000 + 10 * n, ids, chars), now=NOW + n)
        self.assertEqual([w["slug"] for w in self.links("pal")["1700000010"]["with"]], ["mrbean", "atkins"])
        self.assertEqual(self.links("atkins")["1700000020"]["i"], 2)

    def test_steam_ids_are_never_public(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.upload(PAL_ID, coop_copy(1700000001))
        for key, (data, *_rest) in self.store.objects.items():
            if key.startswith("users/"):
                text = gzip.decompress(data).decode()
                for sid in (STEAM_ID, PAL_ID):
                    self.assertNotIn(sid, text, key)
                    self.assertNotIn(str(int(float(sid))), text, key)

    def test_no_link_unless_both_shared_ids(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.upload(PAL_ID, {**coop_copy(1700000001, ids=("", PAL_ID)), "multiplayerIdsShared": False})
        self.assertEqual(self.links("mrbean"), {})
        self.assertEqual(self.links("pal"), {})

    def test_turning_sharing_off_takes_the_link_away(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.upload(PAL_ID, coop_copy(1700000001))
        self.upload(PAL_ID, {**coop_copy(1700000001), "multiplayerIdsShared": False}, now=NOW + 60)
        self.assertEqual(self.links("mrbean"), {})

    def test_different_games_on_one_seed_dont_link(self):
        self.upload(STEAM_ID, coop_copy(1700000000), coop_copy(1700100000, seed="DAILY"),
                    coop_copy(1700200000, seed="SOLOISH"))
        # Same seed, party and result, but seven hours later: past any clock difference.
        self.upload(PAL_ID, coop_copy(1700025200),
                    # Another group on the same daily seed at the same moment.
                    coop_copy(1700100002, ids=(ATK_ID, PAL_ID), seed="DAILY"),
                    # The same people, different characters.
                    coop_copy(1700200001, chars=("SILENT", "IRONCLAD"), seed="SOLOISH"))
        self.assertEqual(self.links("mrbean"), {})

    def test_a_clock_off_by_minutes_still_links(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.upload(PAL_ID, coop_copy(1700001500))  # pal's clock 25 minutes fast
        self.assertIn("1700000000", self.links("mrbean"))

    def test_repeat_attempts_pair_by_result(self):
        self.upload(STEAM_ID, coop_copy(1700000000, win=False),
                    coop_copy(1700003000, win=True))
        self.upload(PAL_ID, coop_copy(1700000002, win=False),
                    coop_copy(1700003001, win=True))
        mine = self.links("mrbean")
        self.assertEqual(mine["1700000000"]["with"][0]["ts"], 1700000002)
        self.assertEqual(mine["1700003000"]["with"][0]["ts"], 1700003001)

    def test_repeat_attempts_with_one_result_pair_by_corrected_time(self):
        # Pal's clock runs 20 minutes fast, as their other games together show...
        for n in range(3):
            self.upload(STEAM_ID, coop_copy(1690000000 + n * 86400, seed=f"OTHER{n}"), now=NOW + 120 * n)
            self.upload(PAL_ID, coop_copy(1690001200 + n * 86400, seed=f"OTHER{n}"), now=NOW + 120 * n)
        # ...so two quick abandons 15 minutes apart pair up by the corrected times,
        # where the raw ones would pair mrbean's second try with pal's first.
        self.upload(STEAM_ID, coop_copy(1700000000, was_abandoned=True, win=False),
                    coop_copy(1700000900, was_abandoned=True, win=False), now=NOW + 600)
        self.upload(PAL_ID, coop_copy(1700001200, was_abandoned=True, win=False),
                    coop_copy(1700002100, was_abandoned=True, win=False), now=NOW + 600)
        mine = self.links("mrbean")
        self.assertEqual(mine["1700000000"]["with"][0]["ts"], 1700001200)
        self.assertEqual(mine["1700000900"]["with"][0]["ts"], 1700002100)

    def test_unclear_repeat_attempts_stay_unlinked(self):
        self.upload(STEAM_ID, coop_copy(1700000000, win=False), coop_copy(1700000030, win=False))
        self.upload(PAL_ID, coop_copy(1700000015, win=False), coop_copy(1700000045, win=False))
        self.assertEqual(self.links("mrbean"), {})
        self.assertEqual(self.links("pal"), {})

    def test_rounded_ids_still_match(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        rounded = [int(float(STEAM_ID)), int(float(PAL_ID))]
        self.upload(PAL_ID, coop_copy(1700000001, ids=rounded))
        self.assertIn("1700000000", self.links("mrbean"))

    def test_remove_runs_and_profile_take_links_away(self):
        self.upload(STEAM_ID, coop_copy(1700000000), coop_copy(1700050000, seed="SECOND"))
        self.upload(PAL_ID, coop_copy(1700000001), coop_copy(1700050001, seed="SECOND"))
        handler.remove_runs(self.store, "pal", [1700000001])
        self.assertEqual(list(self.links("mrbean")), ["1700050000"])
        self.assertEqual(list(self.links("pal")), ["1700050001"])
        handler.remove_profile(self.store, "pal")
        self.assertEqual(self.links("mrbean"), {})
        self.assertEqual({r["slug"] for r in self.store.json(handler.coop_key("COOPSEED1"))["runs"]}, {"mrbean"})

    def test_rebuild_relinks(self):
        self.upload(STEAM_ID, coop_copy(1700000000))
        self.upload(PAL_ID, coop_copy(1700000001))
        for key in self.store.list("coop/") + self.store.list("users/mrbean/_coop") + self.store.list("users/pal/_coop"):
            self.store.delete(key)
        handler.rebuild_profile(self.store, STEAM_ID, lookup_name=lambda s: self.NAMES[s])
        self.assertEqual(self.links("mrbean"), {})  # pal's copy isn't listed again yet
        handler.rebuild_profile(self.store, PAL_ID, lookup_name=lambda s: self.NAMES[s])
        self.assertIn("1700000000", self.links("mrbean"))
        self.assertIn("1700000001", self.links("pal"))

    def _ambiguous_games(self):
        """Pal's clock runs 20 minutes fast (three games on other seeds show it); two quick
        abandons 15 minutes apart pair up only once that gap is known."""
        for n in range(3):
            self.upload(STEAM_ID, coop_copy(1690000000 + n * 86400, seed=f"OTHER{n}"), now=NOW + 120 * n)
            self.upload(PAL_ID, coop_copy(1690001200 + n * 86400, seed=f"OTHER{n}"), now=NOW + 120 * n)
        self.upload(STEAM_ID, coop_copy(1700000000, was_abandoned=True, win=False),
                    coop_copy(1700000900, was_abandoned=True, win=False), now=NOW + 600)
        self.upload(PAL_ID, coop_copy(1700001200, was_abandoned=True, win=False),
                    coop_copy(1700002100, was_abandoned=True, win=False), now=NOW + 600)

    def _wipe_coop(self):
        for key in self.store.list("coop/") + self.store.list("users/mrbean/_coop") + self.store.list("users/pal/_coop"):
            self.store.delete(key)

    def test_links_pass_matches_a_second_full_pass(self):
        self._ambiguous_games()
        want = self.links("mrbean")
        self.assertEqual(want["1700000000"]["with"][0]["ts"], 1700001200)
        lookup = lambda s: self.NAMES[s]  # noqa: E731

        def snapshot():
            return {k: v[0] for k, v in self.store.objects.items()}

        outcomes = {}
        for flow in ("full", "links"):
            self._wipe_coop()
            for sid in (STEAM_ID, PAL_ID):
                handler.rebuild_profile(self.store, sid, lookup_name=lookup)
            first = {s: self.links(s) for s in ("mrbean", "pal")}
            for sid in (STEAM_ID, PAL_ID):
                if flow == "full":
                    handler.rebuild_profile(self.store, sid, lookup_name=lookup)
                else:
                    out = handler.refresh_profile_links(self.store, sid)
                    self.assertEqual(out["seeds"], 4)
            outcomes[flow] = ({s: self.links(s) for s in ("mrbean", "pal")}, snapshot())
        self.assertNotEqual(first["mrbean"], want)  # the first pass alone leaves the unclear pair unlinked
        self.assertEqual(outcomes["links"][0], outcomes["full"][0])
        self.assertEqual(outcomes["links"][1], outcomes["full"][1])  # every object, byte for byte
        self.assertEqual(outcomes["links"][0]["mrbean"], want)

    def test_links_pass_parses_and_writes_nothing_but_links(self):
        self._ambiguous_games()
        for key in self.store.list("users/mrbean/_coop") + self.store.list("users/pal/_coop"):
            self.store.delete(key)  # coop/<seed> stays: only the links are stale
        before = {k: v for k, v in self.store.objects.items() if not k.startswith("users/mrbean/_coop")}
        written = []
        real_put = self.store.put
        self.store.put = lambda key, *a, **k: (written.append(key), real_put(key, *a, **k))[1]
        with patch.object(handler, "spool_upload", side_effect=AssertionError("parsed")), \
                patch.object(handler, "_raw_uploads", side_effect=AssertionError("read raw")):
            out = handler.refresh_profile_links(self.store, STEAM_ID)
        self.assertEqual(out["slug"], "mrbean")
        self.assertEqual(out["multiplayerRuns"], 5)
        self.assertTrue(written)
        self.assertEqual({k for k in written if not k.startswith("users/mrbean/_coop")}, set())
        self.assertEqual({k: v for k, v in self.store.objects.items() if k in before}, before)
        with self.assertRaises(handler.IngestError):
            handler.refresh_profile_links(self.store, "76561198000000099")  # secrets-ok


class DigestTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store.clock = NOW  # results land "now", inside the digest's day

    def test_a_quiet_day_still_sends(self):
        subject, body = handler.build_digest(self.store, NOW)
        self.assertEqual(subject, "Slay My Stats: no uploads yesterday")
        self.assertIn("No uploads yesterday.", body)

    def test_new_player_via_the_mod_and_a_failure(self):
        self.ingest(body_of(minimal_run(1700000000), minimal_run(1700000100)))
        [key] = self.store.list("users/_uploads/")
        upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
        month = handler.datetime.fromtimestamp(NOW, handler.timezone.utc).strftime("%Y-%m")
        self.store.put(f"analytics/{month}/{upload_id}.json.gz", handler._pack({"via": "mod"}), {}, None)
        self.store.put(handler.result_key("x" * 16), handler._pack(
            {"status": "failed", "error": "process_failed"}), {}, None)

        subject, body = handler.build_digest(self.store, NOW + 3600)
        self.assertEqual(subject, "Slay My Stats: 2 new run(s) from 1 player(s) yesterday")
        self.assertIn("2 new run(s) from 1 upload(s), via mod - new player", body)
        self.assertIn("/u/mrbean", body)
        self.assertIn("Failed uploads: 1 (process_failed)", body)
        self.assertIn("Site total: 2 runs, 1 players.", body)

    def _proof_mail(self, live):
        sent = []
        with patch.object(handler, "_get_store", return_value=self.store), \
                patch.object(handler.time, "time", return_value=NOW + 3600), \
                patch.object(handler, "record_adoption"), \
                patch.object(handler, "feedback_sections", return_value=[]), \
                patch.object(handler, "_send_digest", lambda s, t, h: sent.append((s, t, h))), \
                patch.object(handler, "workshop_report",
                             return_value={"items": [], "failed": [], "found": {}, "state": None}), \
                patch.object(handler.spirenet, "rows", return_value=[]), \
                patch.object(handler, "_live_deployed", live), \
                patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("ADOPTION_TABLE", None)
            handler.digest_handler({}, None)
        [mail] = sent
        return mail

    def test_the_uploads_since_the_release_line_reaches_both_forms(self):
        self.ingest(body_of(minimal_run(1700000000)))
        [key] = self.store.list("users/_uploads/")
        upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
        month = datetime.fromtimestamp(NOW, timezone.utc).strftime("%Y-%m")
        self.store.put(f"analytics/{month}/{upload_id}.json.gz",
                       handler._pack({"via": "mod", "at": int(NOW)}), {}, None)
        # a release older than the digest's own 24 hours: the line still reads back to it
        self.store.clock = NOW - 2 * 86400
        self.store.put(handler.result_key("f" * 16), handler._pack({"status": "failed", "error": "no_runs"}), {}, None)
        subject, text, html = self._proof_mail(lambda: NOW - 3 * 86400)
        for form in (text, html):
            self.assertIn("Uploads since the last release (", form)
            self.assertIn("mod proven (first ", form)
            self.assertIn("website not proven yet (no completed upload seen)", form)
            self.assertIn("1 upload with no route recorded (failed: no_runs)", form)
        self.assertNotIn("release", subject)
        self.assertIn(f'<span style="color:{digest_html.WARN}">Uploads since the last release (', html)

    def test_a_release_check_that_fails_says_so_and_the_digest_still_goes(self):
        def live():
            raise TimeoutError()
        _, text, html = self._proof_mail(live)
        for form in (text, html):
            self.assertIn("Uploads since the last release: could not check (TimeoutError).", form)
        self.assertIn("Site total:", text)

    def test_a_hung_read_costs_the_line_and_not_the_email(self):
        import threading
        self.ingest(body_of(minimal_run(1700000000)))
        release, get = threading.Event(), self.store.get
        self.addCleanup(release.set)
        threads = []

        def hung(key):
            if key.startswith("users/_uploads/") and threading.current_thread() is not threading.main_thread():
                release.wait(5)
            return get(key)
        self.store.get = hung
        with patch.object(handler, "RELEASE_PROOF_DEADLINE_S", 0.2):
            began = time.monotonic()
            _, text, html = self._proof_mail(lambda: NOW - 3600)
        self.assertLess(time.monotonic() - began, 4)
        self.assertIn("could not check (TimeoutError)", text)
        self.assertIn("could not check (TimeoutError)", html)

    def test_the_live_deploy_time_comes_from_build_json(self):
        asked = []

        def urlopen(req, timeout):
            asked.append((req.full_url.split("?")[0], timeout))
            return contextlib.closing(io.BytesIO(b'{"deployed": "2027-01-01T20:12:00Z"}'))
        with patch.object(handler.urllib.request, "urlopen", urlopen):
            self.assertEqual(handler._live_deployed(),
                             datetime(2027, 1, 1, 20, 12, tzinfo=timezone.utc).timestamp())
        self.assertEqual(asked, [(f"https://{handler.SITE_DOMAIN}/build.json", 5)])

    def _digest_with_builds(self, version, *builds, snapshots=None):
        self.ingest(body_of(*(minimal_run(1700000000 + i * 100, build_id=b) for i, b in enumerate(builds))))
        with patch.object(handler, "game_version", return_value=version), \
                patch.object(handler, "snapshot_builds", return_value=snapshots):
            data = {}
            _, body = handler.build_digest(self.store, NOW + 3600, data=data)
        return body, data

    def test_a_newer_build_than_the_card_data_is_flagged(self):
        body, data = self._digest_with_builds("v0.114.0", "v0.115.0", "v0.115.0", "v0.114.0", "v0.99.1")
        self.assertIn("Card data NOT current: v0.115.0 ×2 have no snapshot (stable v0.114.0)", body)
        self.assertNotIn("v0.99.1 ×", body)
        self.assertEqual(data["newer_builds"], [("v0.115.0", 2)])

    def test_a_build_with_a_snapshot_is_covered(self):
        body, data = self._digest_with_builds("v0.114.0", "v0.115.0", "v0.115.0",
                                              snapshots=["v0.114.0", "v0.115.0"])
        self.assertIn("Card data: current (stable v0.114.0, newest snapshot v0.115.0)", body)
        self.assertNotIn("NOT current", body)
        self.assertEqual(data["newer_builds"], [])
        self.assertEqual(data["snapshots"], ["v0.114.0", "v0.115.0"])
        self.assertEqual(data["newest_snapshot"], "v0.115.0")

    def test_a_build_beyond_the_snapshots_is_flagged_with_its_runs(self):
        body, data = self._digest_with_builds("v0.114.0", "v0.115.0", "v0.116.0", "v0.116.0",
                                              snapshots=["v0.114.0", "v0.115.0"])
        self.assertIn("Card data NOT current: v0.116.0 ×2 have no snapshot "
                      "(stable v0.114.0, newest snapshot v0.115.0)", body)
        self.assertEqual(data["newer_builds"], [("v0.116.0", 2)])

    def test_current_with_no_newer_snapshot_names_only_the_stable_build(self):
        body, _ = self._digest_with_builds("v0.114.0", "v0.114.0", snapshots=["v0.114.0"])
        self.assertIn("Card data: current (stable v0.114.0)", body)

    def test_equal_or_older_builds_are_not_flagged(self):
        body, data = self._digest_with_builds("v0.114.0", "v0.114.0", "v0.99.1")
        self.assertNotIn("NOT current", body)
        self.assertEqual(data["newer_builds"], [])

    def test_unknown_builds_are_ignored(self):
        body, _ = self._digest_with_builds("v0.114.0", "UNKNOWN")
        self.assertNotIn("NOT current", body)
        [key] = self.store.list("users/_uploads/")
        self.assertNotIn("builds", handler._unpack(self.store.get(key)[0]))

    def test_without_a_card_data_version_the_line_is_absent(self):
        body, _ = self._digest_with_builds(None, "v0.115.0")
        self.assertNotIn("Card data", body)

    def test_the_snapshot_list_is_read_from_the_bundle_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "game_version.json"
            with patch.object(handler, "_GAME_VERSION", f):
                self.assertIsNone(handler.snapshot_builds())
                f.write_text(json.dumps({"gameVersion": "v0.114.0"}), encoding="utf-8")
                self.assertIsNone(handler.snapshot_builds())
                f.write_text(json.dumps({"snapshots": ["v0.114.0", "v0.115.0"]}), encoding="utf-8")
                self.assertEqual(handler.snapshot_builds(), ["v0.114.0", "v0.115.0"])

    def test_the_tally_counts_players_by_route(self):
        self.ingest(body_of(minimal_run(1700000000), minimal_run(1700000100)))
        [key] = self.store.list("users/_uploads/")
        upload_id = key.rsplit("/", 1)[-1].split(".", 1)[0]
        month = handler.datetime.fromtimestamp(NOW, handler.timezone.utc).strftime("%Y-%m")
        self.store.put(f"analytics/{month}/{upload_id}.json.gz", handler._pack({"via": "mod"}), {}, None)
        tally = {}
        handler.build_digest(self.store, NOW + 3600, tally)
        self.assertEqual({k: v for k, v in tally.items() if k != "day"},
                         {"TotalPlayers": 1, "TotalRuns": 2, "ActivePlayersSite": 0,
                          "ActivePlayersMod": 1, "NewPlayers": 1, "RunsAdded": 2})

    def test_adoption_is_kept_in_the_table_and_as_metrics(self):
        items, metrics = [], []
        tally = {"day": "2026-11-16", "TotalPlayers": 3, "TotalRuns": 9, "ActivePlayersSite": 1,
                 "ActivePlayersMod": 2, "NewPlayers": 1, "RunsAdded": 4, "FeedbackFiled": 2}
        handler.record_adoption(tally, NOW, "adoption", lambda **kw: items.append(kw),
                                lambda **kw: metrics.append(kw))
        self.assertEqual(items[0]["Item"]["day"], {"S": "2026-11-16"})
        self.assertEqual(items[0]["Item"]["TotalRuns"], {"N": "9"})  # the table keeps every field
        sent = {m["MetricName"]: m["Value"] for m in metrics[0]["MetricData"]}
        self.assertEqual(sent, {"TotalPlayers": 3.0, "ActivePlayersSite": 1.0, "ActivePlayersMod": 2.0,
                                "NewPlayers": 1.0, "RunsAdded": 4.0, "FeedbackFiled": 2.0})
        self.assertEqual(metrics[0]["Namespace"], "slay-my-stats")

    def test_a_failed_adoption_write_never_stops_the_digest(self):
        def boom(**kw):
            raise RuntimeError("no table")
        handler.record_adoption({"day": "2026-11-16"}, NOW, "adoption", boom, boom)  # no raise

    def _bad_run(self, ts):
        r = minimal_run(ts)
        r["players"][0]["character"] = "bad value"
        return r

    def test_rejected_runs_are_counted_and_explained(self):
        self.ingest(body_of(minimal_run(1700000000), self._bad_run(1700000100), self._bad_run(1700000200)))
        data = {}
        _, body = handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertIn("1 new run(s) from 1 upload(s), via ? - new player, 2 rejected", body)
        self.assertIn("Mr. Bean!: 2 runs rejected. The character had a symbol we don't allow (U+0020). "
                      "Value: bad value.", body)
        self.assertNotIn("Rejected because of", body)
        self.assertEqual(data["players"][0]["rejected"], 2)
        self.assertEqual((data["rejected_unnamed"], data["rejected_why"]), (0, []))

    def test_rejected_runs_from_someone_with_no_profile_still_show(self):
        self.ingest(body_of(self._bad_run(1700000100)))
        data = {}
        subject, body = handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertEqual(subject, "Slay My Stats: 0 new run(s) from 0 player(s) yesterday")
        self.assertIn("Players with no profile yet: 1 run rejected", body)
        self.assertEqual(data["rejected_unnamed"], 1)

    def test_uploads_older_than_a_day_are_left_out(self):
        self.ingest(body_of(minimal_run(1700000000)))
        subject, _ = handler.build_digest(self.store, NOW + 2 * 86400)
        self.assertEqual(subject, "Slay My Stats: no uploads yesterday")


class DigestCopyTests(Uploads, unittest.TestCase):
    """The private copy of the morning email (tools/read_digest.py reads it)."""

    AT = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc).timestamp()  # Wednesday 8 AM Chicago

    def run_digest(self, event=None, *, env=None, ses=None, store=None, at=AT):
        store = store or self.store
        store.clock = at
        client = MagicMock()
        if ses:
            client.send_email.side_effect = ses
        out = io.StringIO()
        env = {"DIGEST_FROM": "digest@slay.test", "DIGEST_TO": "me@slay.test",
               "ALERT_TOPIC_ARN": "arn:x", **(env or {})}
        with patch.object(handler, "_get_store", return_value=store), \
                patch.object(handler.time, "time", return_value=at), \
                patch.object(handler, "record_adoption"), \
                patch.object(handler, "feedback_sections", return_value=[]), \
                patch.object(handler, "workshop_report",
                             return_value={"items": [], "failed": [], "found": {}, "state": None}), \
                patch.object(handler.spirenet, "rows", return_value=[]), \
                patch.object(handler, "_live_deployed", side_effect=OSError), \
                patch("boto3.client", return_value=client), \
                patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("ADOPTION_TABLE", None)
            handler.digest_handler(event or {}, None)
        return client, out.getvalue()

    def copies(self):
        return self.store.list(health.DIGEST_SENT_PREFIX)

    def test_ses_keeps_exactly_what_was_sent(self):
        client, out = self.run_digest()
        sent = client.send_email.call_args.kwargs["Content"]["Simple"]
        [key] = self.copies()
        self.assertEqual(key, "analytics/health/digest-sent/2.json.gz")
        self.assertTrue(key.startswith("analytics/health/"))
        self.assertEqual(self.store.json(key), {
            "schema": 1, "at": int(self.AT), "transport": "ses", "subject": sent["Subject"]["Data"],
            "text": sent["Body"]["Text"]["Data"], "html": sent["Body"]["Html"]["Data"]})
        self.assertIn('{"digest_copy": ', out)

    def test_the_weekday_is_chicagos_and_the_next_week_overwrites(self):
        late = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc).timestamp()  # still Wednesday there
        self.run_digest(at=late)
        self.run_digest(at=late + 7 * 86400)
        [key] = self.copies()
        self.assertTrue(key.endswith("/2.json.gz"))
        self.assertEqual(self.store.json(key)["at"], int(late + 7 * 86400))

    def test_the_copy_needs_no_time_zone_database(self):
        missing = MagicMock(side_effect=KeyError("no time zone data"))  # the Lambda's is not relied on
        with patch("zoneinfo.ZoneInfo", missing), patch.object(handler, "ZoneInfo", missing, create=True):
            self.run_digest()
        self.assertEqual(self.copies(), ["analytics/health/digest-sent/2.json.gz"])

    def test_the_sns_fallback_keeps_the_cut_subject_and_no_html(self):
        with patch.object(handler, "build_digest", return_value=("s" * 250, "body")):
            client, _ = self.run_digest(ses=RuntimeError("sandbox"))
        doc = self.store.json(self.copies()[0])
        published = client.publish.call_args.kwargs
        self.assertEqual((doc["transport"], doc["subject"], doc["text"], doc["html"]),
                         ("sns", published["Subject"], published["Message"], None))
        self.assertEqual(len(doc["subject"]), 99)

    def test_nothing_sent_keeps_nothing(self):
        self.run_digest(env={"DIGEST_FROM": "", "ALERT_TOPIC_ARN": ""})
        self.assertEqual(self.copies(), [])

    def test_a_failing_or_refused_write_leaves_one_email(self):
        for error in (RuntimeError("denied"), handler.StoreConflict()):
            class Broken(MemStore):
                def put(self, key, data, metadata, if_match):
                    if key.startswith(health.DIGEST_SENT_PREFIX):
                        raise error
                    super().put(key, data, metadata, if_match)
            store = Broken()
            client, out = self.run_digest(store=store)
            self.assertEqual(client.send_email.call_count, 1)
            client.publish.assert_not_called()
            self.assertIn('{"digest_copy_failed": ', out)
            self.assertNotIn('{"digest_copy": ', out)
            self.assertIn(health.DIGEST_KEY, store.objects)

    def test_the_dry_run_and_the_backfill_write_no_copy(self):
        for event in ({"workshopDryRun": True}, {"adoptionBackfill": 2}):
            client, _ = self.run_digest(event)
            client.send_email.assert_not_called()
            self.assertEqual(self.store.objects, {}, event)


class DigestDiagnostics(HoldTests):
    """The digest names known mods in one line, lists every other held ID and says why runs were rejected.
    None of it may change which runs are held or rejected."""
    # HoldTests's own tests run once, under that name.
    locals().update({n: None for n in vars(HoldTests) if n.startswith("test_")})

    def hextech(self, ts, **extra):
        extra.setdefault("slay_my_stats_mod", {"mods": [{"id": "HextechRunes", "affects_gameplay": True}]})
        return self.run_with(ts, relics=["RELIC.LOOP_RUNE"], **extra)

    def digest(self):
        data = {}
        _, body = handler.build_digest(self.store, self.store.clock + 3600, data=data)
        return body, data, digest_html.render(data, [], None, "slay.test")

    def result(self):
        [key] = self.store.list("users/_uploads/")
        return handler._unpack(self.store.get(key)[0])

    def test_mods_are_one_line_and_unknown_ids_are_listed_in_full(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000001, cards=["CARD.ACME-ZAP"]), self.hextech(1700000002),
                            self.run_with(1700000003, relics=["RELIC.NEWTHING"])))
        res = self.result()
        self.assertEqual((res["held"], res["heldOther"], res["heldMods"], res["heldByModsOnly"]),
                         (3, ["RELIC.NEWTHING"], ["ACME", "HextechRunes"], 2))
        self.assertEqual(res["heldIds"], ["CARD.ACME-ZAP", "RELIC.LOOP_RUNE", "RELIC.NEWTHING"])
        body, data, html = self.digest()
        line = "From modded runs: 2 runs held (ACME, HextechRunes)."
        for out in (body, html):
            self.assertIn(line, out)
            self.assertIn("RELIC.NEWTHING", out)
            self.assertNotIn("ACME-ZAP", out)
            self.assertNotIn("LOOP_RUNE", out)
        self.assertEqual(colour_of(html, line), digest_html.MUTED)

    def test_only_mod_content_has_no_warning_heading(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000001, cards=["CARD.ACME-ZAP"])))
        body, _, html = self.digest()
        self.assertNotIn("content the game data", body + html)
        self.assertIn("From modded runs: 1 run held (ACME).", html)

    def test_a_new_game_id_survives_a_crowd_of_mod_ids(self):
        self.store.clock = NOW
        runs = [self.run_with(1700000000 + i, cards=[f"CARD.ACME-{i}_{j}" for j in range(50)]) for i in range(6)]
        runs.append(self.run_with(1700000100, cards=["CARD.ZZZ_NEW_PATCH_CARD"]))
        self.ingest(body_of(*runs))
        self.assertNotIn("CARD.ZZZ_NEW_PATCH_CARD", self.result()["heldIds"])  # the old list does crowd it out
        body, _, html = self.digest()
        self.assertIn("CARD.ZZZ_NEW_PATCH_CARD", body)
        self.assertIn("CARD.ZZZ_NEW_PATCH_CARD", html)

    def test_capped_lists_say_so(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000001, cards=[f"CARD.NEW_{i}" for i in range(101)]),
                            self.run_with(1700000002, cards=[f"CARD.MOD{i}-A" for i in range(51)])))
        res = self.result()
        self.assertEqual((len(res["heldOther"]), len(res["heldMods"]), res["heldOtherMore"], res["heldModsMore"]),
                         (100, 50, True, True))
        body, _, html = self.digest()
        for out in (body, html):
            self.assertEqual([i for i in res["heldOther"] if i not in out], [])  # all of them, no shorter cut
            self.assertIn("The list is cut off; there are more.", out)
            self.assertIn(", and more).", out)

    # KNOWN lists no build, so every build counts as having a snapshot; this one lists v0.99.1 only.
    SNAPSHOT = HoldTests.KNOWN | {"BUILD.v0.99.1"}
    MODDED = {"slay_my_stats_mod": {"mods": [{"id": "Other", "affects_gameplay": True}]}}

    def test_an_unprefixed_id_on_a_build_with_no_snapshot_is_listed(self):
        data = self.run_with(1700000001, relics=["RELIC.NEWTHING"], build_id="v0.100.0", **self.MODDED)
        self.assertIsNone(known_mods.source("RELIC.NEWTHING", data, self.SNAPSHOT))

    def test_an_unprefixed_id_with_no_mod_evidence_is_listed(self):
        for extra in ({}, {"slay_my_stats_mod": {"mods": [{"id": "Other", "affects_gameplay": False}]}}):
            data = self.run_with(1700000001, relics=["RELIC.NEWTHING"], build_id="v0.99.1", **extra)
            with patch.object(handler, "_known", self.SNAPSHOT):
                self.assertIsNone(known_mods.source("RELIC.NEWTHING", data, self.SNAPSHOT))

    def test_an_unprefixed_id_in_a_modded_run_on_a_snapshot_build_is_summarized(self):
        def source(relics=("RELIC.NEWTHING",), **extra):
            data = self.run_with(1700000001, relics=relics, build_id="v0.99.1", **extra)
            with patch.object(handler, "_known", self.SNAPSHOT):
                return known_mods.source("RELIC.NEWTHING", data, self.SNAPSHOT)
        self.assertEqual(source(**self.MODDED), "other mods")
        self.assertEqual(source(relics=("RELIC.NEWTHING", "RELIC.ACME-X")), "other mods")
        with patch.object(handler.modded, "run_ids", return_value=frozenset({"CARD.X"})):
            self.assertEqual(source(modifiers=[{"id": "MODIFIER.MADE_UP"}]), "other mods")
        self.assertEqual(source(modifiers=[{"id": "MODIFIER.HEXTECH_MAYHEM_MODIFIER"}], **self.MODDED),
                         "HextechRunes")
        self.assertEqual(source(slay_my_stats_mod={"mods": [{"id": "HextechRunes", "affects_gameplay": True}]}),
                         "HextechRunes")
        self.assertIsNone(known_mods.source("CARD.-X", None, self.SNAPSHOT))
        self.assertEqual(known_mods.source("CARD.ACME-X", None, self.SNAPSHOT), "ACME")

    def test_an_event_in_the_games_run_ids_is_listed(self):
        data = self.run_with(1700000001, build_id="v0.99.1", **self.MODDED)
        with patch.object(handler.modded, "run_ids", return_value=frozenset({"EVENT.NEWTHING"})):
            self.assertIsNone(known_mods.source("EVENT.NEWTHING", data, self.SNAPSHOT))

    def test_a_run_with_no_build_number_is_listed(self):
        data = self.run_with(1700000001, build_id="v0.99.1", **self.MODDED)
        for build in (None, "", "beta"):
            self.assertIsNone(known_mods.source("RELIC.NEWTHING", {**data, "build_id": build}, self.SNAPSHOT))
        del data["build_id"]
        self.assertIsNone(known_mods.source("RELIC.NEWTHING", data, self.SNAPSHOT))

    def test_other_mods_are_named_last(self):
        self.assertEqual(known_mods.digest_line(["other mods", "zed", "ACME"], 2),
                         "From modded runs: 2 runs held (ACME, zed, other mods).")

    def test_the_mod_is_read_from_the_refused_value(self):
        value = "COLORFUL_PHILOSOPHERS.pages.INITIAL.options.CARD_POOL\u2234AWAKENED-AWAKENED_CARD_POOL.title"
        self.assertEqual(rejects._mod(value, {}), "AWAKENED")
        for text in ("a well-known thing", "Half-Life", "X-ray", "2027-01-01", "CARD.Acme-zap"):
            self.assertIsNone(rejects._mod(text, {}), text)

    def test_a_cut_value_ends_in_dots(self):
        self.assertEqual(rejects.clean("y" * 80), "y" * 80)
        self.assertEqual(rejects.clean("y" * 81), "y" * 77 + "...")

    def test_an_older_result_is_split_by_prefix_without_a_run_count(self):
        self.store.clock = NOW
        self.store.put("users/_uploads/aaaaaaaaaaaaaaaa.json.gz", handler._pack(
            {"status": "done", "slug": None, "held": 3, "heldIds": ["CARD.ACME-ZAP", "RELIC.THREAD"]}), {}, None)
        self.ingest(body_of(self.run_with(1700000001, cards=["CARD.OTHER-A"])))
        body, data, _ = self.digest()
        self.assertEqual(data["held_ids"], ["RELIC.THREAD"])
        self.assertIn("From modded runs: runs held (ACME, OTHER).", body)

    def test_the_rebuild_summary_and_stamp_are_as_before(self):
        self.ingest(body_of(self.run_with(1700000000)))
        self.ingest(body_of(self.run_with(1700000001, cards=["CARD.ACME-ZAP"]),
                            self.run_with(1700000002, relics=["RELIC.THREAD"])), now=NOW + 120)
        s = handler.rebuild_profile(self.store, STEAM_ID, NOW + 240)
        self.assertEqual(s["heldIds"], ["CARD.ACME-ZAP", "RELIC.THREAD"])
        self.assertFalse({"heldOther", "heldMods", "heldByModsOnly"} & set(s))
        self.assertEqual(self.store.profile()["built"]["held"], ["CARD.ACME-ZAP", "RELIC.THREAD"])

    def test_rejected_runs_count_once_and_their_detail_is_owner_only(self):
        self.store.clock = NOW
        bad = self.run_with(1700000001, slay_my_stats_mod={"mods": [{"id": "Acme", "affects_gameplay": True}]})
        bad["seed"] = "<b>\nx" + "y" * 100
        res = self.ingest(body_of(bad, bad))
        self.assertEqual((res["added"], res["rejected"], res["rejectedWhy"]), (0, 2, ["seed"]))
        public = json.dumps(self.result())
        self.assertNotIn("<b>", public)
        self.assertNotIn("Acme", public)
        [key] = self.store.list(rejects.PREFIX)
        [entry] = handler._unpack(self.store.get(key)[0])["rejects"]
        self.assertEqual((entry["n"], entry["where"], entry["why"], entry["mod"]), (2, "seed", "bad_chars", "Acme"))
        self.assertEqual(entry["value"], "<b>?x" + "y" * 72 + "...")
        body, _, html = self.digest()
        self.assertIn("Players with no profile yet: 1 run rejected, sent twice. It's from the Acme mod. "
                      "The seed had symbols we don't allow (<, >, U+000A). Value: <b>?x", body)
        self.assertIn("&lt;b&gt;?x", html)
        self.assertNotIn("<b>", html)
        self.assertNotIn("Rejected because of", body)

    def test_a_long_mod_list_is_cut_between_names(self):
        mods = [{"id": f"SomeModName{i}", "affects_gameplay": True} for i in range(20)]
        entries = []
        rejects.add(entries, 1, "bad_chars", "seed", "a b", {"slay_my_stats_mod": {"mods": mods}})
        shown = entries[0]["mod"]
        self.assertLessEqual(len(shown), rejects.MAX_CHARS)
        self.assertTrue(shown.endswith(", ..."))
        self.assertTrue(set(shown[:-5].split(", ")) <= {m["id"] for m in mods})

    def test_the_same_run_in_two_uploads_counts_once(self):
        self.store.clock = NOW
        bad = self.run_with(1700000001, seed="a b")
        self.ingest(body_of(bad))
        self.ingest(body_of(bad), now=NOW + 120)
        body, _, _ = self.digest()
        self.assertIn(": 1 run rejected, sent twice.", body)

    def test_detail_is_capped_and_says_so(self):
        self.store.clock = NOW
        self.ingest(body_of(*(self.run_with(1700000000 + i, seed="a b") for i in range(12))))
        body, _, _ = self.digest()
        self.assertIn(": 10 runs rejected.", body)
        self.assertIn(": details for 10 of 12 shown.", body)

    def test_a_failed_diagnostic_changes_nothing(self):
        runs = body_of(self.run_with(1700000001, seed="a b"), self.run_with(1700000002))
        clean = self.ingest(runs)
        self.store.objects.clear()
        real = self.store.put

        def put(key, *args):
            if key.startswith(rejects.PREFIX):
                raise RuntimeError("denied")
            return real(key, *args)
        with patch.object(self.store, "put", put):
            self.assertEqual(self.ingest(runs), clean)
        self.store.objects.clear()
        with patch.object(rejects, "add", side_effect=RuntimeError("x")):
            self.assertEqual(self.ingest(runs), clean)

    def test_a_failed_mod_tally_lists_the_ids_and_changes_nothing(self):
        runs = body_of(self.run_with(1700000001, cards=["CARD.ACME-ZAP"]), self.run_with(1700000002))
        clean = self.ingest(runs)
        self.store.objects.clear()
        with patch.object(known_mods, "source", side_effect=RuntimeError("x")):
            got = self.ingest(runs)
        self.assertEqual((got["heldOther"], got["heldMods"], got["heldByModsOnly"]), (["CARD.ACME-ZAP"], [], 0))
        split = ("heldOther", "heldMods", "heldByModsOnly")
        self.assertEqual({k: v for k, v in got.items() if k not in split},
                         {k: v for k, v in clean.items() if k not in split})

    def test_a_malformed_reject_note_is_skipped(self):
        self.store.clock = NOW
        self.ingest(body_of(self.run_with(1700000001, seed="a b")))
        [key] = self.store.list(rejects.PREFIX)
        [good] = handler._unpack(self.store.get(key)[0])["rejects"]
        bad = [{}, None, "x", {**good, "n": "2"}, {**good, "ts": []}, {**good, "mod": 1}]
        for notes, shown in ((bad + [good], True), (bad, False), (5, False)):
            handler._put_over(self.store, key, handler._pack({"rejects": notes}))
            body, _, _ = self.digest()
            self.assertEqual(": 1 run rejected." in body, shown)
            self.assertEqual("Rejected because of:" in body, not shown)

    def test_every_reason_code_is_reachable(self):
        deep = 1
        for _ in range(handler.MAX_DEPTH + 2):
            deep = [deep]
        walked = {"bad_chars": "a b", "too_long": "a" * 200, "bad_key": {"a b": 1}, "big_number": 2 ** 60,
                  "not_finite": float("inf"), "too_deep": deep, "bad_type": object()}
        for code, value in walked.items():
            self.assertEqual(handler.unsafe_part({"x": value})[1], code)
        notes = []
        no_asc = minimal_run(1700000001)
        del no_asc["ascension"]
        lines = [json.dumps(r) for r in (no_asc, minimal_run(1700000002, ascension="3"), minimal_run(12),
                                         minimal_run(1700000003, players=5), [1])] + ["{not json"]
        with handler.Spool() as spool:
            handler.spool_upload(gzip.compress("\n".join(lines).encode()), STEAM_ID, spool, reject_notes=notes)
        self.assertEqual([e["why"] for e in notes], ["ascension_missing", "ascension_not_int", "bad_start_time",
                                                     "crash", "unreadable", "unreadable"])
        self.assertEqual(set(walked) | {e["why"] for e in notes}, set(rejects.REASONS))

    def test_check_safe_fails_exactly_when_a_code_comes_back(self):
        nested = []
        for depth in range(handler.MAX_DEPTH + 3):
            nested = [nested] if depth % 2 else {"k": nested}
            for value in (nested, None, True, 0, 1.5, "", "a" * 81, "ok\n", {1: 2}, {True: 1}, {2 ** 60: 1}, (1,)):
                wrapped = value
                for _ in range(depth):
                    wrapped = [wrapped]
                for v in (value, wrapped):
                    self.assertEqual(handler.unsafe_part(v) is None, handler.check_safe(v), repr(v))

    def test_every_place_in_a_parsed_run_has_a_phrase(self):
        tree = ast.parse(Path(run.__file__).read_text(encoding="utf-8"))
        [parser] = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == "parse_run_data"]
        [record] = [n.value for n in parser.body if isinstance(n, ast.Return)]
        keys = set()
        for k, v in zip(record.keys, record.values):
            if k is not None:
                keys.add(k.value)
            elif isinstance(v, ast.IfExp):  # **({...} if x else {})
                keys |= {key.value for key in v.body.keys}
        keys |= set(run.extract_deck_history({}, {})) | {"relicRolls", "multiplayerIdsShared"}
        self.assertGreater(len(keys), 40)
        self.assertEqual(keys - set(rejects.PLACES), set())


    PHILOSOPHERS = ("COLORFUL_PHILOSOPHERS.pages.INITIAL.options."
                    "CARD_POOL\u2234AWAKENED-AWAKENED_CARD_POOL.title")

    def line(self, why, where, value, mod=None, copies=1, runs=1):
        entries = []
        for ts in range(runs):
            for _ in range(copies):
                rejects.add(entries, ts, why, where, value,
                            {"slay_my_stats_mod": {"mods": [{"id": mod, "affects_gameplay": True}]}} if mod else {})
        [out] = rejects.lines("roemerkoppes", entries, runs * copies)
        return out

    def test_the_event_case_reads_in_words(self):
        self.assertGreater(len(self.PHILOSOPHERS), rejects.MAX_CHARS)
        self.assertEqual(self.line("bad_chars", "events[][]", self.PHILOSOPHERS, copies=2),
                         "roemerkoppes: 1 run rejected, sent twice. It's from the Awakened mod. The Colorful "
                         "Philosophers event had a choice with a symbol we don't allow (\u2234).")

    def test_a_symbol_past_the_cut_and_a_mod_setting_are_named(self):
        self.assertEqual(self.line("bad_chars", "finalDeck[].props.Holocards", "a" * 90 + "\u2234", copies=3),
                         "roemerkoppes: 1 run rejected, sent 3 times. The Holocards setting in the final deck "
                         "had a symbol we don't allow (\u2234).")

    def test_every_reason_and_place_renders_without_paths(self):
        outs = []
        for why in rejects.REASONS:
            for top in [*rejects.PLACES, "somethingNew"]:
                for runs in (1, 2):
                    outs.append(self.line(why, f"{top}[][].x", "a b", mod="AWAKENED", runs=runs))
            outs.append(self.line(why, None, None))
        outs += [rejects.place(w) for w in ("events[][]", "finalDeck[].props.Holocards", "run", "help[].rules")]
        outs.append(known_mods.digest_line(["ACME"], 31))
        for out in outs:
            for banned in ("[]", "refused", "Refused", "(s)", "finalDeck", "somethingNew"):
                self.assertNotIn(banned, out)

    def test_the_fallback_names_places_not_paths(self):
        self.store.clock = NOW
        self.store.put("users/_uploads/aaaaaaaaaaaaaaaa.json.gz", handler._pack(
            {"status": "done", "slug": None, "rejected": 2, "rejectedWhy": ["events[][]", "run"]}), {}, None)
        body, data, html = self.digest()
        self.assertEqual(data["rejected_why"], ["an event choice", "the run"])
        for out in (body, html):
            self.assertIn("Rejected because of: an event choice, the run", out)
            self.assertNotIn("[]", out)

    def test_the_largest_note_is_bounded(self):
        pick = random.Random(1)
        def text(n):  # printable, four bytes each, hard to compress
            return "".join(chr(pick.randrange(0x1F300, 0x1F5FF)) for _ in range(n))
        entries = []
        for i in range(rejects.MAX_ENTRIES + 5):
            mods = [{"id": text(200), "affects_gameplay": True}]
            rejects.add(entries, handler.MAX_ABS_INT - i, text(200), text(200), text(200),
                        {"slay_my_stats_mod": {"mods": mods}})
            entries[-1].update(symbols=rejects._symbols(text(200)), n=handler.MAX_ABS_INT)
        self.assertEqual(len(entries), rejects.MAX_ENTRIES)
        for e in entries:
            for k, v in e.items():
                if isinstance(v, str):
                    self.assertLessEqual(len(v), rejects.MAX_CHARS, k)
        packed = handler._pack({"rejects": entries})
        unpacked = len(gzip.decompress(packed))
        print(f"largest reject note: {len(packed)} bytes packed, {unpacked} unpacked")
        self.assertLess(len(packed), 16 * 1024)
        self.assertLess(unpacked, 64 * 1024)


class HeldIdTables(unittest.TestCase):
    """What known_mods.py relies on, checked against every game ID list we have."""

    def known(self):
        import build_known_ids
        if not build_known_ids.CARDS.is_file():
            self.skipTest("no game data")
        ids = set(build_known_ids.load(with_builds=True))
        for table in (handler.modded.run_ids(), ):
            ids |= set(table or ())
        game = Path(build_known_ids.CARDS).with_name("game_ids.json")
        if game.is_file():
            ids |= {i for v in json.loads(game.read_text(encoding="utf-8"))["ids"].values() for i in v}
        return ids

    def test_no_game_id_holds_a_dash(self):
        self.assertEqual([i for i in self.known() if not i.startswith("BUILD.") and "-" in i], [])


class DigestHtmlTests(Uploads, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.store.clock = NOW

    def test_the_email_renders_from_the_digest_data(self):
        self.ingest(body_of(minimal_run(1700000000), minimal_run(1700000100)))
        data = {}
        subject, _ = handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertEqual(data["added"], 2)
        self.assertEqual([p["slug"] for p in data["players"]], ["mrbean"])
        notes = [{"created": NOW, "author": "1234", "comment": "<script>x</script>", "path": "/",
                  "seq": 7, "category": "bug"}]
        sites = [feedback.report_data(notes, NOW + 3600, "daily", "https://prod.test", "Prod")]
        today = {"views": 5, "visitors": 2, "loads": 3, "pages": {"/u/<player>": 4, "/": 1},
                 "tabs": {"detail": 3}, "players": {"mrbean": 4}, "runs": {"mrbean#123": 2}}
        html = digest_html.render(data, sites, (today, []), "slay.test")
        self.assertIn('href="https://slay.test/u/mrbean"', html)
        self.assertIn("FB-7", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("Runs", html)  # the detail tab, by its name

    def test_a_player_who_added_nothing_is_not_counted_in_the_title_or_subject(self):
        self.store.clock = NOW - 2 * 86400  # gives the player a profile before the digest's day
        self.ingest(body_of(minimal_run(1700000000)), now=NOW - 2 * 86400)
        self.store.clock = NOW
        saved, handler._known = handler._known, frozenset({"CHARACTER.IRONCLAD"})
        self.addCleanup(setattr, handler, "_known", saved)
        res = self.ingest(body_of(minimal_run(1700000100, players=[
            {"character": "CHARACTER.CLOUD-CLOUD", "deck": [], "relics": []}])))
        self.assertEqual((res["added"], res["held"]), (0, 1))
        data = {}
        subject, body = handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertEqual(subject, "Slay My Stats: 0 new run(s) from 0 player(s) yesterday")
        self.assertIn("0 new run(s) from 1 upload(s)", body)
        self.assertEqual([(p["slug"], p["added"], p["held"]) for p in data["players"]], [("mrbean", 0, 1)])
        html = digest_html.render(data, [], None, "slay.test")
        self.assertIn(">0 new run(s) from 0 player(s)<", html)
        self.assertIn('href="https://slay.test/u/mrbean"', html)

    def test_a_mixed_day_counts_only_the_player_who_added_runs(self):
        other = "76561198000000002"
        self.store.clock = NOW - 2 * 86400
        self.ingest(body_of(minimal_run(1700000000)), now=NOW - 2 * 86400)
        self.store.clock = NOW
        saved, handler._known = handler._known, frozenset({"CHARACTER.IRONCLAD"})
        self.addCleanup(setattr, handler, "_known", saved)
        held = self.ingest(body_of(minimal_run(1700000100, players=[
            {"character": "CHARACTER.CLOUD-CLOUD", "deck": [], "relics": []}])))
        added = self.ingest(body_of(minimal_run(1700000200)), steam_id=other, name="Second", ip="203.0.113.8")
        self.assertEqual((held["added"], held["held"], added["added"]), (0, 1, 1))
        data = {}
        subject, _ = handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertEqual(subject, "Slay My Stats: 1 new run(s) from 1 player(s) yesterday")
        html = digest_html.render(data, [], None, "slay.test")
        self.assertIn(">1 new run(s) from 1 player(s)<", html)
        self.assertEqual(sorted((p["slug"], p["added"]) for p in data["players"]), [("mrbean", 0), ("second", 1)])
        for slug in ("mrbean", "second"):
            self.assertIn(f'href="https://slay.test/u/{slug}"', html)

    def test_rejected_runs_get_a_column_a_tile_and_a_line(self):
        bad = minimal_run(1700000100)
        bad["players"][0]["character"] = "bad value"
        self.ingest(body_of(minimal_run(1700000000), bad))
        data = {}
        handler.build_digest(self.store, NOW + 3600, data=data)
        html = digest_html.render(data, [], None, "slay.test")
        self.assertIn(">Rejected<", html)
        self.assertIn("Runs rejected", html)
        self.assertIn("1 run rejected. The character had a symbol we don&#x27;t allow (U+0020).", html)
        quiet = dict(data, players=[], reject_lines=[], rejected_unnamed=0)
        self.assertNotIn("rejected.", digest_html.render(quiet, [], None, "slay.test"))

    def test_only_rejections_still_render_the_uploads(self):
        bad = minimal_run(1700000100)
        bad["players"][0]["character"] = "bad value"
        self.ingest(body_of(bad))
        data = {}
        handler.build_digest(self.store, NOW + 3600, data=data)
        html = digest_html.render(data, [], None, "slay.test")
        self.assertIn("Players with no profile yet: 1 run rejected.", html)
        self.assertNotIn("No uploads yesterday", html)

    def test_the_newer_builds_get_a_table(self):
        self.ingest(body_of(minimal_run(1700000000, build_id="v0.115.0")))
        data = {}
        with patch.object(handler, "game_version", return_value="v0.114.0"), \
                patch.object(handler, "snapshot_builds", return_value=["v0.114.0"]):
            handler.build_digest(self.store, NOW + 3600, data=data)
        html = digest_html.render(data, [], None, "slay.test")
        self.assertIn("Card data NOT current", html)
        self.assertIn("v0.115.0", html)
        data["newer_builds"] = []
        data["newest_snapshot"] = "v0.115.0"
        html = digest_html.render(data, [], None, "slay.test")
        self.assertNotIn("NOT current", html)
        self.assertIn("Card data: current (stable v0.114.0, newest snapshot v0.115.0)", html)

    def test_the_digest_goes_by_ses_with_sns_as_fallback(self):
        sent, alerts = [], []
        client = MagicMock()
        client.send_email.side_effect = lambda **kw: sent.append(kw)
        env = {"DIGEST_FROM": "digest@slay.test", "DIGEST_TO": "me@slay.test"}
        with patch.dict(os.environ, env), patch("boto3.client", return_value=client),                 patch.object(handler, "_alert", side_effect=lambda *a: alerts.append(a)):
            handler._send_digest("Subj", "text", "<p>html</p>")
            self.assertEqual(sent[0]["Content"]["Simple"]["Body"]["Html"]["Data"], "<p>html</p>")
            self.assertEqual(sent[0]["Content"]["Simple"]["Body"]["Text"]["Data"], "text")
            self.assertEqual(alerts, [])
            handler._send_digest("Subj", "text", None)  # no HTML: SNS text
            client.send_email.side_effect = RuntimeError("sandbox")
            handler._send_digest("Subj", "text", "<p>html</p>")  # SES refused: SNS text
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DIGEST_FROM", None)
            with patch.object(handler, "_alert", side_effect=lambda *a: alerts.append(a)):
                handler._send_digest("Subj", "text", "<p>html</p>")  # not configured: SNS text
        self.assertEqual(alerts, [("Subj", "text")] * 3)


try:
    CHICAGO = ZoneInfo("America/Chicago")  # tests only: handler.py carries its own rule
except Exception:  # noqa: BLE001  no tz database here
    CHICAGO = None


@unittest.skipIf(CHICAGO is None, "no zoneinfo data")
class CutoffsAlertTests(unittest.TestCase):
    """The owner-only digest alert for the nightly rating-cutoff file."""
    def at(self, y, mo, d, h, mi):
        return datetime(y, mo, d, h, mi, tzinfo=CHICAGO).timestamp()

    GOOD = {"encounters": {"ENCOUNTER.A": {"pool": [100, 120], "many": False, "count": 1, "tiers": []}},
            "cuts": {"acts": [{"guard": [0.9, 1.2], "pace": [0.8, 1.1]}], "run": {"guard": [0.9, 1.2], "pace": [0.8, 1.1]}},
            "ratings": {"IRONCLAD": {"0": [1, 2, 3, 4]}}}

    def store(self, doc=None, written=0.0, raw=None):
        store = MemStore()
        store.objects[handler.CUTOFFS_KEY] = (raw if raw is not None else handler._pack(doc), written, "e", {})
        return store

    def test_a_file_written_after_todays_refresh_is_fine(self):
        now = self.at(2026, 12, 15, 8, 0)
        self.assertIsNone(handler.cutoffs_alert(self.store(self.GOOD, self.at(2026, 12, 15, 4, 33)), now))

    def test_last_nights_late_write_is_stale_at_the_morning_digest(self):
        now = self.at(2026, 12, 15, 8, 0)
        line = handler.cutoffs_alert(self.store(self.GOOD, self.at(2026, 12, 14, 4, 35)), now)
        self.assertEqual(line,
                         "RATING CUTOFFS STALE: no cutoff file written since the scheduled 4:30 AM Chicago refresh. Last written 27 h ago.")

    def test_before_the_refresh_yesterdays_counts(self):
        now = self.at(2026, 12, 15, 4, 10)
        self.assertIsNone(handler.cutoffs_alert(self.store(self.GOOD, self.at(2026, 12, 14, 4, 33)), now))

    def test_the_refresh_time_follows_daylight_saving(self):
        for day, offset in ((self.at(2026, 7, 10, 12, 0), 5), (self.at(2026, 1, 10, 12, 0), 6)):
            expected = datetime.fromtimestamp(handler.last_cutoffs_refresh(day), timezone.utc)
            self.assertEqual((expected.hour, expected.minute), (4 + offset, 30))
        # The day clocks go forward (2026-03-08) and back (2026-11-01): still 04:30 local.
        for now in (self.at(2026, 3, 8, 9, 0), self.at(2026, 11, 1, 9, 0)):
            local = datetime.fromtimestamp(handler.last_cutoffs_refresh(now), CHICAGO)
            self.assertEqual((local.hour, local.minute), (4, 30))
        self.assertIsNone(handler.cutoffs_alert(self.store(self.GOOD, self.at(2026, 7, 10, 4, 31)), self.at(2026, 7, 10, 8, 0)))
        self.assertIn("STALE", handler.cutoffs_alert(self.store(self.GOOD, self.at(2026, 7, 10, 4, 29)), self.at(2026, 7, 10, 8, 0)))

    def test_the_hand_made_chicago_rule_matches_the_tz_database(self):
        try:
            zone = ZoneInfo("America/Chicago")
        except Exception:  # no tz database in this environment
            self.skipTest("no zoneinfo data")
        from datetime import date, timedelta
        day, end = date(2025, 1, 1), date(2031, 1, 1)
        while day < end:
            for h, m in ((0, 0), (1, 59), (2, 30), (3, 0), (4, 29), (4, 30), (4, 31), (9, 0), (23, 59)):
                now = datetime(day.year, day.month, day.day, h, m, tzinfo=zone).timestamp()
                at = datetime.fromtimestamp(now, zone)
                want = datetime.combine(at.date(), handler.CUTOFFS_REFRESH_AT, tzinfo=zone)
                if want > at:
                    want = datetime.combine(at.date() - timedelta(days=1), handler.CUTOFFS_REFRESH_AT, tzinfo=zone)
                self.assertEqual(handler.last_cutoffs_refresh(now), want.timestamp(), (day, h, m))
            day += timedelta(days=1)

    def test_missing(self):
        line = handler.cutoffs_alert(MemStore(), self.at(2026, 12, 15, 8, 0))
        self.assertTrue(line.startswith("RATING CUTOFFS MISSING:"))
        self.assertEqual(line, "RATING CUTOFFS MISSING: site is using cutoffs from the last deploy.")

    def test_garbage_and_browser_rejected_shapes_are_unreadable(self):
        now, fresh = self.at(2026, 12, 15, 8, 0), self.at(2026, 12, 15, 5, 0)

        def change(**edits):
            doc = json.loads(json.dumps(self.GOOD))
            for path, value in edits.items():
                node = doc
                *head, last = path.split("__")
                for part in head:
                    node = node[int(part)] if isinstance(node, list) else node[part]
                node[int(last) if isinstance(node, list) else last] = value
            return doc
        bad = [change(encounters={}), change(cuts=None), change(cuts=[1]), change(cuts__acts="x"),
               change(cuts__run=None), change(cuts__run__guard=[1]), change(cuts__run__pace=[True, 1]),
               change(cuts__acts__0__guard=[float("nan"), 1]), change(cuts__run__guard=[1, float("inf")]),
               {**self.GOOD, "encounters": {"E": 1}}, {**self.GOOD, "encounters": {"E": {"pool": [1, True]}}},
               change(ratings=[]), change(ratings__IRONCLAD__0="x"), [], "text", 5]
        for doc in bad:
            line = handler.cutoffs_alert(self.store(doc, fresh), now)
            self.assertTrue(line and line.startswith("RATING CUTOFFS UNREADABLE:"), (doc, line))
        for raw in (b"not gzip", gzip.compress(b"not json"), b""):
            line = handler.cutoffs_alert(self.store(raw=raw, written=fresh), now)
            self.assertTrue(line.startswith("RATING CUTOFFS UNREADABLE:"), line)

    def test_a_storage_error_raises(self):
        class Broken(MemStore):
            def get(self, key):
                raise OSError("denied")
        with self.assertRaises(OSError):
            handler.cutoffs_alert(Broken(), 0.0)

    def test_the_key_and_schedule_match_their_owners(self):
        import benchmark
        self.assertEqual(handler.CUTOFFS_KEY, benchmark.BENCHMARK_KEY)
        source = (REPO / "infra" / "slay_my_stats" / "slay_my_stats_stack.py").read_text(encoding="utf-8")
        block = source[source.index('"BenchmarkSchedule"'):]
        cron = re.search(r"cron\((.*?)\)", block, re.S)[1]
        self.assertEqual(re.search(r'minute="(\d+)"', cron)[1], str(handler.CUTOFFS_REFRESH_AT.minute))
        self.assertEqual(re.search(r'hour="(\d+)"', cron)[1], str(handler.CUTOFFS_REFRESH_AT.hour))
        self.assertIn("TimeZone.AMERICA_CHICAGO", cron)
        self.assertEqual(handler.CUTOFFS_REFRESH_TZ, "America/Chicago")


@unittest.skipIf(CHICAGO is None, "no zoneinfo data")
class CutoffsDigestTests(Uploads, unittest.TestCase):

    def run_digest(self, cutoffs_store=None, *, check=None, snapshot_fails=False):
        now = datetime(2026, 12, 15, 8, 0, tzinfo=CHICAGO).timestamp()
        self.store.clock = now
        sent = []
        patches = [patch.object(handler, "_get_store", return_value=self.store),
                   patch.object(handler.time, "time", return_value=now),
                   patch.object(handler, "record_adoption"),
                   patch.object(handler, "feedback_sections", return_value=[]),
                   patch.object(handler, "_send_digest", lambda s, t, h: sent.append((s, t, h))),
                   patch.object(handler, "workshop_report", return_value={"items": [], "failed": [], "found": {}, "state": None}),  # no calls to Steam
                   patch.object(handler.spirenet, "rows", return_value=[]),  # none to GitHub
                   patch.object(handler, "_live_deployed", side_effect=OSError)]  # nor the live site
        if check:
            patches.append(patch.object(handler, "cutoffs_alert", side_effect=check))
        if snapshot_fails:
            patches.append(patch.object(handler.snapshots, "report_data", side_effect=RuntimeError("x")))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("ADOPTION_TABLE", None)
            for p in patches:
                p.start()
            try:
                # The handler logs its cutoffs_alert line (a forced check failure included); keep it
                # out of the test run's output, where it reads like a real failure.
                with contextlib.redirect_stdout(io.StringIO()):
                    handler.digest_handler({}, None)
            finally:
                for p in reversed(patches):
                    p.stop()
        [mail] = sent
        return mail

    def test_a_missing_file_on_a_day_with_no_uploads_still_sends_the_alert_first(self):
        subject, text, html = self.run_digest()
        self.assertTrue(text.startswith("RATING CUTOFFS MISSING:"))
        self.assertTrue(subject.endswith(" | rating cutoffs missing"))
        self.assertIn("RATING CUTOFFS MISSING:", html)
        self.assertEqual(colour_of(html, "RATING CUTOFFS MISSING: site is using cutoffs from the last deploy."),
                         digest_html.WARN)

    def test_stale_unreadable_and_failed_checks_name_themselves_in_the_subject(self):
        stale = datetime(2026, 12, 14, 4, 35, tzinfo=CHICAGO).timestamp()
        good = CutoffsAlertTests.GOOD
        self.store.objects[handler.CUTOFFS_KEY] = (handler._pack(good), stale, "e", {})
        self.assertTrue(self.run_digest()[0].endswith(" | rating cutoffs stale"))
        self.store.objects[handler.CUTOFFS_KEY] = (b"junk", stale, "e", {})
        self.assertTrue(self.run_digest()[0].endswith(" | rating cutoffs unreadable"))
        subject, text, html = self.run_digest(check=RuntimeError("boom"))
        self.assertTrue(subject.endswith(" | rating cutoffs check failed"))
        self.assertTrue(text.startswith("RATING CUTOFFS CHECK FAILED: RuntimeError"))
        self.assertNotIn("boom", text)
        self.assertIn("RATING CUTOFFS CHECK FAILED", html)

    def test_a_failing_snapshot_alert_check_is_reported_and_does_not_stop_the_rest(self):
        with patch.object(handler.snapshots, "alert_line", side_effect=ValueError("x")):
            subject, text, html = self.run_digest()
        lines = text.split("\n\n")
        self.assertEqual(lines[0], "MOD SNAPSHOT CHECK FAILED: ValueError")
        self.assertTrue(lines[1].startswith("RATING CUTOFFS MISSING"))
        self.assertIn("| mod snapshot check failed | rating cutoffs missing", subject)

    def test_the_sns_subject_stays_under_100_characters(self):
        client = MagicMock()
        with patch.dict(os.environ, {"ALERT_TOPIC_ARN": "arn:x"}), patch("boto3.client", return_value=client):
            handler._alert("s" * 150, "m")
        self.assertEqual(len(client.publish.call_args.kwargs["Subject"]), 99)

    def test_a_fresh_file_adds_nothing(self):
        fresh = datetime(2026, 12, 15, 4, 40, tzinfo=CHICAGO).timestamp()
        self.store.objects[handler.CUTOFFS_KEY] = (handler._pack(CutoffsAlertTests.GOOD), fresh, "e", {})
        subject, text, html = self.run_digest()
        self.assertNotIn("RATING CUTOFFS", subject + text + html)

    def test_a_failing_snapshot_report_does_not_stop_the_cutoffs_alert(self):
        subject, text, _ = self.run_digest(snapshot_fails=True)
        self.assertTrue(text.startswith("RATING CUTOFFS MISSING:"))

    def test_snapshot_alert_comes_before_the_cutoffs_alert(self):
        with patch.object(handler.snapshots, "alert_line", return_value="MOD SNAPSHOT MISMATCH: 1 stale"):
            subject, text, _ = self.run_digest()
        lines = text.split("\n\n")
        self.assertTrue(lines[0].startswith("MOD SNAPSHOT MISMATCH") and lines[1].startswith("RATING CUTOFFS MISSING"))
        self.assertIn("| mod snapshot mismatch | rating cutoffs missing", subject)

    def test_the_html_banner_is_optional(self):
        data = {}
        handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertNotIn("RATING", digest_html.render(data, [], None, "slay.test"))
        self.assertIn("RATING <b>", digest_html.render(data, [], None, "slay.test", alerts=["RATING <b>"]).replace("&lt;", "<").replace("&gt;", ">"))


class KeepTelemetryRaceTests(unittest.TestCase):
    def logs(self, n):
        return {"v": 3, "log": [{"q": i, "k": "x"} for i in range(n)]}

    def test_a_longer_copy_stored_between_read_and_write_is_not_written_over(self):
        store = MemStore()
        handler._keep_telemetry(store, "k", self.logs(3))
        racy = MemStore()
        racy.objects, racy.puts = store.objects, store.puts
        orig_put, state = racy.put, {"raced": False}

        def put(key, data, metadata, if_match):
            if not state["raced"]:
                state["raced"] = True  # the longer upload lands after ours compared lengths
                orig_put(key, handler._pack(self.logs(9)), {}, if_match)
            orig_put(key, data, metadata, if_match)
        racy.put = put
        handler._keep_telemetry(racy, "k", self.logs(5))
        self.assertEqual(len(racy.json("k")["log"]), 9)

    def test_a_create_race_is_reread_too(self):
        store = MemStore()
        orig_put, state = store.put, {"raced": False}

        def put(key, data, metadata, if_match):
            if not state["raced"]:
                state["raced"] = True
                orig_put(key, handler._pack(self.logs(9)), {}, None)
            orig_put(key, data, metadata, if_match)
        store.put = put
        handler._keep_telemetry(store, "k", self.logs(2))
        self.assertEqual(len(store.json("k")["log"]), 9)


class DirStoreTests(unittest.TestCase):
    def test_roundtrip_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            store = handler.DirStore(d)
            key = handler.blob_key("mrbean")
            self.assertIsNone(store.get(key))
            store.put(key, b"one", {"last-nonce": "n1"}, None)
            data, _, etag, meta = store.get(key)
            self.assertEqual((data, meta), (b"one", {"last-nonce": "n1"}))
            with self.assertRaises(handler.StoreConflict):
                store.put(key, b"two", {}, None)
            store.put(key, b"two", {}, etag)
            self.assertEqual(store.get(key)[0], b"two")


class LambdaHandlerTests(unittest.TestCase):
    def setUp(self):
        self.store = MemStore()
        self.store.presign_post = fake_presign
        handler._store = self.store
        self.saved = (handler.time.time, handler.lookup_steam_name)
        handler.time.time = lambda: NOW
        handler.lookup_steam_name = named("Mr. Bean!")
        env = patch.dict(os.environ, {"SESSION_SECRET": "test-key", "SITE_ORIGIN": "https://slay-my-stats.com"})
        env.start()
        self.addCleanup(env.stop)
        import session
        session._secret = None
        self.addCleanup(setattr, session, "_secret", None)

    def tearDown(self):
        handler._store = None
        handler.time.time, handler.lookup_steam_name = self.saved

    @patch.dict(os.environ, {"ORIGIN_VERIFY_SHA256": hashlib.sha256(b"s" * 40).hexdigest()})
    def test_event_plumbing(self):
        import session
        cookie = session.session_cookie(STEAM_ID).split(";", 1)[0]
        event = {
            "rawPath": "/auth/upload",
            "requestContext": {"http": {"method": "POST", "sourceIp": "192.0.2.9"}},
            "headers": {"User-Agent": "TestBrowser/1", "Referer": "https://example.test/upload",
                        "origin": "https://slay-my-stats.com", "cloudfront-viewer-address": "203.0.113.7:50000",
                        "x-origin-verify": "s" * 40},
            "cookies": [cookie],
        }
        resp = handler.lambda_handler(event, None)
        self.assertEqual(resp["statusCode"], 200, resp["body"])
        auth = json.loads(resp["body"])
        key = auth["fields"]["key"]
        self.assertEqual((auth["url"], auth["slug"]), ("https://s3.example/", None))
        self.assertEqual(handler.lambda_handler(event, None)["statusCode"], 429)  # again at once: cooldown

        # Each handed-out upload leaves a private note.
        notes = [k for k in self.store.list("analytics/")]
        self.assertEqual(len(notes), 1)
        note = self.store.json(notes[0])
        self.assertEqual((note["via"], note["userAgent"], note["referer"]), ("site", "TestBrowser/1", "https://example.test/upload"))
        self.assertEqual(note["ip"], "203.0.113.7")
        self.assertEqual(len(note["network"]), 32)

        # S3 URL-encodes keys in events.
        self.store.put(key, body_of(minimal_run(1700000001)), {}, None)
        handler.process_handler({"Records": [{"s3": {"object": {"key": urllib.parse.quote_plus(key)}}}]}, None)
        upload_id = handler.RAW_KEY_RE.match(key).group(3)
        result = self.store.json(handler.result_key(upload_id))
        self.assertEqual((result["added"], result["slug"]), (1, "mrbean"))

        # Signed out, from another site, or not a POST: refused before any limit is touched.
        for change, status in [({"cookies": []}, 401),
                               ({"headers": {**event["headers"], "origin": "https://evil.example"}}, 403),
                               ({"requestContext": {"http": {"method": "GET"}}}, 405)]:
            self.assertEqual(handler.lambda_handler({**event, **change}, None)["statusCode"], status)
        # The old way in (OpenID on the Function URL root) is gone.
        self.assertEqual(handler.lambda_handler({**event, "rawPath": "/"}, None)["statusCode"], 404)

    def test_mod_event_plumbing(self):
        saved = handler.verify_ticket
        handler.verify_ticket = lambda ticket, get=None: STEAM_ID if ticket == TICKET else "76561198000000002"
        lines = []
        orig_print, handler.print = getattr(handler, "print", None), lambda line: lines.append(json.loads(line))

        def post(body, path="/mod", **extra):
            event = {"requestContext": {"http": {"method": "POST", "sourceIp": "203.0.113.7"}},
                     "rawPath": path, "rawQueryString": "", "body": body, **extra}
            resp = handler.lambda_handler(event, None)
            return resp["statusCode"], json.loads(resp["body"])
        env_patch = patch.dict(os.environ, {}, clear=False)   # ENTRY is undone when the test ends
        env_patch.start()
        try:
            good = json.dumps({"steamId": STEAM_ID, "ticket": TICKET})
            status, auth = post(good)
            self.assertEqual(status, 200, auth)
            self.assertRegex(auth["fields"]["key"], rf"^raw/{STEAM_ID}/")
            self.assertEqual(auth["maxBytes"], handler.MOD_UPLOAD_MAX_BYTES)
            self.assertEqual(lines[-1], {"via": "mod", "status": 200, "uploadId": auth["uploadId"]})

            self.assertEqual(post(good, path="/mod/")[1]["error"], "cooldown")
            self.assertEqual(lines[-1], {"via": "mod", "status": 429, "code": "cooldown"})
            self.assertEqual(post(json.dumps({"steamId": "76561198000000002", "ticket": TICKET}))[0], 401)
            self.assertEqual(lines[-1], {"via": "mod", "status": 401, "code": "bad_ticket"})
            self.assertEqual(post(json.dumps({"steamId": STEAM_ID, "ticket": TICKET + "00"}))[1]["error"], "bad_ticket")
            for junk in (None, "", "{", "[1]", '"x"', "x" * (handler.MOD_BODY_MAX_BYTES + 1)):
                self.assertEqual(post(junk)[1]["error"], "bad_request")
            self.assertEqual(post("!!!", isBase64Encoded=True)[1]["error"], "bad_request")

            status, have = post(good, path="/mod/runs")
            self.assertEqual((status, have), (200, {"slug": None, "runs": []}))
            self.assertEqual(lines[-1], {"via": "mod", "status": 200, "runs": 0})
            other = json.dumps({"steamId": "76561198000000002", "ticket": TICKET})
            self.assertEqual(post(other, path="/mod/runs")[0], 401)
            self.assertEqual(lines[-1], {"via": "mod", "status": 401, "code": "bad_ticket"})

            # Nothing else answers on the mod's way in, and it isn't counted as the mod's.
            calls = len(lines)
            self.assertEqual(post(good, path="/")[1]["error"], "not_found")
            self.assertEqual(len(lines), calls)

            # On AWS each function answers only its own way in, so the mod's
            # can be shut off alone. Refused before Steam or storage is asked.
            calls = len(lines)
            os.environ["ENTRY"] = "site"
            for path in ("/mod", "/mod/runs"):
                self.assertEqual(post(good, path=path)[1]["error"], "not_found")
            os.environ["ENTRY"] = "mod"
            self.assertEqual(post(good, path="/")[1]["error"], "not_found")
            self.assertEqual(len(lines), calls)
            self.assertEqual(post(good, path="/mod/runs")[0], 200)
        finally:
            env_patch.stop()
            handler.verify_ticket = saved
            if orig_print is None:
                del handler.print

    def test_failure_handler_tells_the_page(self):
        key = handler.raw_key("76561197960287930", "abcDEF123456abcd", 1700000000)
        s3_event = {"Records": [{"s3": {"object": {"key": urllib.parse.quote_plus(key)}}}]}
        alerts = []
        orig_alert, handler._alert = handler._alert, lambda subject, message: alerts.append(message)
        try:
            handler.failure_handler({"requestPayload": s3_event,
                                     "responsePayload": {"errorMessage": "Task timed out"}}, None)
        finally:
            handler._alert = orig_alert
        result = self.store.json(handler.result_key("abcDEF123456abcd"))
        self.assertEqual((result["status"], result["error"]), ("failed", "process_failed"))
        self.assertEqual(len(alerts), 1)
        self.assertIn(key, alerts[0])
        self.assertIn("Task timed out", alerts[0])

class ParserFloorTests(unittest.TestCase):
    """HP, potions and relics held entering a floor, and picks on choose-a-card screens."""

    @staticmethod
    def stat(hp=70, **extra):
        return {"current_hp": hp, "max_hp": 80, **extra}

    def parse(self, *nodes, **extra):
        history = [[{"map_point_type": kind, "rooms": [{"model_id": room}], "player_stats": [ps]}
                    for kind, room, ps in nodes]]
        return handler.run.parse_run_data(minimal_run(1700000001, map_point_history=history, **extra))

    def entering(self, run_doc):
        return ([f["hp"] for f in run_doc["fights"]], [n["hpBefore"] for n in run_doc["timeline"]])

    def test_hp_entering_an_abandoned_or_fatal_floor_is_the_previous_floors(self):
        for name, last in (("abandoned", {"current_hp": 0, "max_hp": 80}),
                           ("death", {"current_hp": 0, "max_hp": 80, "damage_taken": 90, "hp_healed": 6})):
            with self.subTest(name):
                got = self.parse(("monster", "E.A", self.stat(55)), ("elite", "E.B", last))
                self.assertEqual(self.entering(got), ([55], [55, 55]))

    def test_hp_on_the_first_floor_and_after_a_blank_record_uses_the_floors_own_stats(self):
        own = self.stat(60, damage_taken=15, hp_healed=5)
        self.assertEqual(self.entering(self.parse(("elite", "E.A", own))), ([70], [70]))
        got = self.parse(("monster", "E.A", {"current_hp": 0, "max_hp": 0}), ("elite", "E.B", own))
        self.assertEqual(self.entering(got), ([70], [0, 70]))

    def screen_node(self, source, taken, skipped, handed=()):
        ps = self.stat(cards_gained=[{"id": c} for c in (*taken, *handed)],
                       card_choices=[{"card": {"id": c}, "was_picked": False} for c in skipped])
        kind, _, name = source.partition(".")
        if kind == "RELIC":
            ps["relic_choices"] = [{"choice": source, "was_picked": True}]
            return ("ancient", "EVENT.NEOW", ps)
        option = handler.run.SCREEN_EVENTS[source][0]
        ps["event_choices"] = [{"title": {"key": f"{name}.pages.INITIAL.options.{option}.title"}}]
        return ("unknown", source, ps)

    def test_each_choose_a_card_screen_counts_its_taken_cards(self):
        sources = {"RELIC.LEAD_PAPERWEIGHT": (1, ()), "RELIC.HEFTY_TABLET": (1, ("CARD.INJURY",)),
                   "RELIC.MASSIVE_SCROLL": (1, ()), "EVENT.BRAIN_LEECH": (1, ()),
                   "EVENT.ROOM_FULL_OF_CHEESE": (2, ())}
        for source, (count, handed) in sources.items():
            for took in (True, False):
                with self.subTest(source, taken=took):
                    taken = [f"CARD.T{i}" for i in range(count)] if took else []
                    got = self.parse(self.screen_node(source, taken, ["CARD.NO"], handed))
                    node = got["timeline"][0]
                    self.assertEqual(node["cardsRewarded"], taken)
                    self.assertEqual(node["cardPicked"], taken[0] if taken else None)
                    self.assertEqual(node["cardsSkipped"], ["CARD.NO"])
                    self.assertEqual({c: [o["picked"] for o in v] for c, v in got["cardsOffered"].items()},
                                     {"CARD.NO": [False], **{c: [True] for c in taken}})
                    self.assertNotIn("eventCardsGained", got)

    def test_an_ancient_screen_pick_is_not_also_listed_as_gained(self):
        _, room, ps = self.screen_node("RELIC.LEAD_PAPERWEIGHT", ["CARD.T0"], ["CARD.NO"], ["CARD.DEBT"])
        node = {"map_point_type": "ancient", "rooms": [{"model_id": room, "room_type": "event"}], "player_stats": [ps]}
        got = handler.run.parse_run_data(minimal_run(1700000001, map_point_history=[[node]]))
        self.assertEqual(list(got["eventCardsGained"]), ["CARD.DEBT"])
        self.assertEqual([o["picked"] for o in got["cardsOffered"]["CARD.T0"]], [True])

    def test_a_handed_over_card_beside_a_screen_is_not_a_pick(self):
        kind, room, ps = self.screen_node("RELIC.LEAD_PAPERWEIGHT", ["CARD.T0"], ["CARD.NO"])
        ps["relic_choices"].insert(0, {"choice": "RELIC.SCROLL_BOXES", "was_picked": True})
        ps["cards_gained"] = [{"id": c} for c in
                              ("CARD.B1", "CARD.B2", "CARD.B3", "CARD.T0", "CARD.NEOWS_FURY", "CARD.DEBT")]
        got = self.parse((kind, room, ps))
        self.assertEqual(got["timeline"][0]["cardsRewarded"], ["CARD.T0"])
        # No screen on the node: a gained card beside an unpicked reward stays unpicked.
        plain = self.stat(cards_gained=[{"id": "CARD.X"}],
                          card_choices=[{"card": {"id": "CARD.NO"}, "was_picked": False}])
        self.assertEqual(self.parse(("unknown", "EVENT.X", plain))["timeline"][0]["cardsRewarded"], [])

    def beside_paperweight(self, first, gained, *, paperweight_first=False, **extra):
        kind, room, ps = self.screen_node("RELIC.LEAD_PAPERWEIGHT", [], ["CARD.NO"])
        ps["relic_choices"].insert(1 if paperweight_first else 0, {"choice": first, "was_picked": True})
        ps["cards_gained"] = [{"id": c} for c in gained]
        return self.parse((kind, room, ps), **extra)["timeline"][0]["cardsRewarded"]

    def test_three_equal_cards_are_one_only_under_hoarder(self):
        self.assertEqual(self.beside_paperweight(
            "RELIC.SCROLL_BOXES", ["CARD.B", "CARD.B", "CARD.B", "CARD.T0"]), ["CARD.T0"])
        self.assertEqual(self.beside_paperweight(
            "RELIC.ARCANE_SCROLL", ["CARD.A"] * 3 + ["CARD.T0"] * 3,
            modifiers=[{"id": "MODIFIER.HOARDER"}]), ["CARD.T0"])

    def test_a_copy_of_a_handed_over_card_is_not_the_screen_pick(self):
        for first in (False, True):
            with self.subTest(paperweight_first=first):
                self.assertEqual(self.beside_paperweight(
                    "RELIC.ARCANE_SCROLL", ["CARD.A", "CARD.A"], paperweight_first=first), [])

    def test_blitz_draft_counts_its_taken_cards(self):
        ps = self.stat(cards_gained=[{"id": c} for c in ("CARD.A", "CARD.B", "CARD.C")],
                       card_choices=[{"card": {"id": "CARD.NO"}, "was_picked": False}])
        got = self.parse(("ancient", "EVENT.NEOW", ps), game_mode="blitz")
        self.assertEqual(got["timeline"][0]["cardsRewarded"], ["CARD.A", "CARD.B", "CARD.C"])

    def test_potions_and_relics_held_entering_a_fight(self):
        got_two = self.stat(potion_choices=[{"choice": "POTION.A", "was_picked": True},
                                            {"choice": "POTION.B", "was_picked": True}])
        player = {"character": "CHARACTER.IRONCLAD", "deck": [],
                  "relics": [{"id": "RELIC.A", "floor_added_to_deck": 2},
                             {"id": "RELIC.B", "floor_added_to_deck": 3}]}
        got = self.parse(("monster", "E.A", got_two),
                         ("monster", "E.B", self.stat(potion_discarded=["POTION.A"])),
                         ("elite", "E.C", self.stat()), players=[player])
        # A null list is read as an empty one.
        self.parse(("elite", "E.A", self.stat(potion_used=None, potion_discarded=None)))
        # RELIC.A came from the floor just before the fight, RELIC.B from the fight itself.
        self.assertEqual((got["fights"][0]["potions"], got["fights"][0]["relics"]), (1, 1))

    def test_a_potion_used_but_never_recorded_as_gained_takes_no_other_potion(self):
        got_a = self.stat(potion_choices=[{"choice": "POTION.A", "was_picked": True}])
        got = self.parse(("monster", "E.A", got_a),
                         ("monster", "E.B", self.stat(potion_used=["POTION.UNSEEN"])),
                         ("elite", "E.C", self.stat(potion_used=["POTION.A"])),
                         ("elite", "E.D", self.stat()))
        self.assertEqual([f["potions"] for f in got["fights"]], [1, 0])

    def test_relics_removed_later_are_held_until_they_are_removed(self):
        def picked(rid):
            return self.stat(relic_choices=[{"choice": rid, "was_picked": True}])
        player = {"character": "CHARACTER.IRONCLAD", "deck": [],
                  "relics": [{"id": "RELIC.NEW", "floor_added_to_deck": 4}]}
        got = self.parse(("ancient", "EVENT.NEOW", self.stat()),
                         ("elite", "E.A", self.stat()),
                         ("treasure", "", picked("RELIC.TRADED")),
                         ("elite", "E.B", self.stat(relics_removed=["RELIC.STARTER"])),
                         ("boss", "E.C", self.stat(relics_removed=["RELIC.TRADED"])),
                         ("elite", "E.D", self.stat()), players=[player])
        # STARTER (no recorded gain) from the start; TRADED from floor 3 up to the boss that removes it.
        self.assertEqual([f["relics"] for f in got["fights"]], [1, 2, 2, 1])

    def test_doubled_copies_of_an_event_pick_count_once(self):
        kind, room, ps = self.screen_node("EVENT.ROOM_FULL_OF_CHEESE", ["CARD.A", "CARD.A", "CARD.B", "CARD.B"],
                                          ["CARD.NO"])
        got = self.parse((kind, room, ps))
        self.assertEqual(got["timeline"][0]["cardsRewarded"], ["CARD.A", "CARD.B"])

    def test_a_random_card_that_was_also_turned_down_is_not_the_screen_pick(self):
        kind, room, ps = self.screen_node("RELIC.HEFTY_TABLET", ["CARD.RANDOM", "CARD.TAKEN"], ["CARD.RANDOM"])
        ps["relic_choices"].insert(0, {"choice": "RELIC.ARCANE_SCROLL", "was_picked": True})
        got = self.parse((kind, room, ps))
        self.assertEqual(got["timeline"][0]["cardsRewarded"], ["CARD.TAKEN"])

    def test_the_hand_written_curse_list_matches_the_game(self):
        path = Path(__file__).resolve().parents[2] / "card_data.json"
        if not path.exists():
            self.skipTest("no card_data.json (built from the game)")
        cards = json.loads(path.read_text(encoding="utf-8"))
        curses = {cid for cid, meta in cards.items() if meta.get("type") == "Curse"}
        self.assertEqual(curses - handler.run.CURSE_CARDS, set())


class ScreenListTests(unittest.TestCase):
    """run.py names the choose-a-card screens and handed-over cards by hand (the Lambda has
    no game data). These read the decompiled game, and fail when it changes under the lists."""

    def setUp(self):
        roots = [os.environ.get("STS2_PCK_ROOT"), REPO / "pck_recover_full",
                 REPO.parent / "sts2-history-dashboard" / "pck_recover_full"]
        if os.environ.get("SMS_REPO_FOLDER"):  # the deploy gate runs from an export that has no decompile
            repo = Path(os.environ["SMS_REPO_FOLDER"])
            roots += [repo / "pck_recover_full", repo.parent / "sts2-history-dashboard" / "pck_recover_full"]
        self.core = next((Path(r) / "src" / "Core" for r in roots if r and (Path(r) / "src" / "Core").is_dir()), None)
        if self.core is None:
            self.skipTest("no decompiled game (pck_recover_full)")

    def sources(self, folder=""):
        return {p.stem: p.read_text(encoding="utf-8-sig") for p in (self.core / folder).rglob("*.cs")}

    @staticmethod
    def game_id(name):
        return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()

    def test_the_places_that_record_card_choices_are_the_known_ones(self):
        writers = {name for name, src in self.sources().items() if "CardChoices.Add(new CardChoiceHistoryEntry" in src}
        relics = {name for name in self.sources("Models/Relics") if name in writers}
        self.assertEqual({"RELIC." + self.game_id(n) for n in relics}, set(handler.run.SCREEN_RELICS))
        # Card rewards and shops record their own picks; EventModel is the event grid and
        # BlitzRunModel the opening draft.
        self.assertEqual(writers - relics, {"BlitzRunModel", "EventModel", "CardReward", "SpecialCardReward",
                                            "MerchantSynchronizer", "RewardSynchronizer"})

    def test_the_event_screens_and_the_blitz_draft_match(self):
        events = {name: src for name, src in self.sources("Models/Events").items()
                  if "SelectCardsToAddToDeckFromGrid(" in src}
        self.assertEqual({"EVENT." + self.game_id(n) for n in events}, set(handler.run.SCREEN_EVENTS))
        for name, src in events.items():
            option, count = handler.run.SCREEN_EVENTS["EVENT." + self.game_id(name)]
            self.assertIn(f".pages.INITIAL.options.{option}\"", src)
            got = re.search(r"CardSelectorPrefs\([^;]*?,\s*(\w+)\)", src)
            self.assertIsNotNone(got, name)
            if got[1].isdigit():
                self.assertEqual(int(got[1]), count, name)
        blitz = self.sources("Models/Blitz")["BlitzRunModel"]
        self.assertIn(f'"BLITZ.NEOW.selectionScreenPrompt"), {handler.run.BLITZ_START_PICKS})', blitz)

    def test_every_relic_that_adds_cards_is_accounted_for(self):
        adders = {name: src for name, src in self.sources("Models/Relics").items()
                  if ("CardPileCmd.Add(" in src and "PileType.Deck" in src) or "CardPileCmd.AddCurse" in src}
        # A new name here: decide whether it is a screen, hands over random cards
        # (RANDOM_CARD_RELICS), named ones (HANDED_CARDS / CURSE_CARDS), or only copies.
        self.assertEqual(set(adders), {
            "ArcaneScroll", "BingBong", "BloodSoakedRose", "CallingBell", "CursedPearl", "DistinguishedCape",
            "DollysMirror", "DowsingRod", "DustyTome", "HeftyTablet", "JewelryBox", "LargeCapsule",
            "LeadPaperweight", "MassiveScroll", "NeowsBones", "NeowsSacrifice", "NeowsTorment", "PaelsHorn",
            "PaelsTooth", "PreservedFog", "ScrollBoxes", "SeaGlass", "SereTalon", "Storybook", "TanxsWhistle"})
        unlisted = set()
        for name, src in adders.items():
            if "RELIC." + self.game_id(name) in (*handler.run.SCREEN_RELICS, *handler.run.RANDOM_CARD_RELICS):
                continue
            for card in re.findall(r"(?:CreateCard<|ModelDb\.Card<|AddCurseToDeck<)(\w+)>", src):
                unlisted.add("CARD." + self.game_id(card))
        unlisted -= handler.run.CURSE_CARDS | handler.run.HANDED_CARDS
        self.assertEqual({c for c in unlisted if not c.startswith(("CARD.STRIKE_", "CARD.DEFEND_"))}, set())


class ValidatorTests(unittest.TestCase):
    """The parser validator must reject a parse that picked the wrong player.

    tools/validate_parser.py is only useful if it can fail; without this guard
    it could quietly accept everything and prove nothing.
    """

    def test_rejects_a_parse_of_the_wrong_player(self):
        data = multiplayer_run(1700000001)
        self.assertEqual(validate_parser.validate_run(data, STEAM_ID), [])
        original = run.local_player_index
        run.local_player_index = lambda _data, _sid: 0   # the old multiplayer bug
        try:
            problems = validate_parser.validate_run(data, STEAM_ID)
        finally:
            run.local_player_index = original
        self.assertTrue(problems, "validator accepted a parse of the wrong player")

    def test_each_replay_check_rejects_a_mutated_parse(self):
        ps = {"current_hp": 70, "max_hp": 80}
        first = {**ps, "relic_choices": [{"choice": "RELIC.LEAD_PAPERWEIGHT", "was_picked": True}],
                 "cards_gained": [{"id": "CARD.T"}], "card_choices": [{"card": {"id": "CARD.NO"}}],
                 "potion_choices": [{"choice": "POTION.A", "was_picked": True}]}
        data = minimal_run(1700000001, map_point_history=[[
            {"map_point_type": "ancient", "player_stats": [first]},
            {"map_point_type": "elite", "player_stats": [dict(ps)]}]])
        self.assertEqual(validate_parser.validate_run(data, STEAM_ID), [])
        good = run.parse_run_data(data, steam_id=STEAM_ID)
        for name, mutate in (("hpBefore", lambda d: d["timeline"][1].update(hpBefore=1)),
                             ("potion count", lambda d: d["fights"][0].update(potions=9)),
                             ("relic count", lambda d: d["fights"][0].update(relics=9)),
                             ("screen pick", lambda d: d["timeline"][0].update(cardsRewarded=[]))):
            with self.subTest(name):
                bad = json.loads(json.dumps(good))
                mutate(bad)
                with patch.object(run, "parse_run_data", return_value=bad):
                    problems = validate_parser.validate_run(data, STEAM_ID)
                self.assertTrue(any(name in p for p in problems), problems)

    def test_accepts_the_real_history(self):
        """The made-up run above can't notice the validator falling behind the
        parser (a new field on deck entries once failed 440 real runs unseen),
        so run it over this machine's real history too."""
        dirs = run.find_history_dirs()
        if not dirs:
            self.skipTest("no local STS2 history")
        failed = {label: problems for sid, label, data in validate_parser.from_history(str(dirs[0]))
                  if (problems := validate_parser.validate_run(data, sid))}
        self.assertEqual(failed, {})


class RealHistoryTests(unittest.TestCase):
    """Uploading real .run files must store the parsed runs eligible for profiles.

    NOTE: this compares the Lambda's output against run.parse_run() -- the same
    parse_run_data on both sides -- so it proves the plumbing is faithful, NOT
    that the parse is right. tools/validate_parser.py checks the parse against
    the game's own labels (players[].id, player_stats[].player_id).
    
    """

    def test_matches_local_parse(self):
        dirs = run.find_history_dirs()
        if not dirs:
            self.skipTest("no local STS2 history")
        files = sorted(dirs[0].glob("*.run"), key=lambda p: int(p.stem))
        steam_id = dirs[0].parts[-4]
        body = gzip.compress("\n".join(json.dumps(json.loads(f.read_text(encoding="utf-8"))) for f in files).encode())

        store = MemStore()
        key = handler.raw_key(steam_id, "A" * 16, NOW)
        store.put(key, body, {}, None)
        res = handler.process_upload(key, store, now=NOW, lookup_name=named("Me"))
        self.assertEqual(res["rejected"], 0, res)
        parsed = (run.parse_run(f) for f in files)
        expected = sorted((r for r in parsed if r["floor"] >= 3), key=lambda r: r["ts"])
        # Ingest adds multiplayerIdsShared to co-op runs (the mod's upload setting) and the game's win badges, read from
        # the upload at ingest; the local parse reads neither.
        # It also adds versionStatus (checked separately below).
        added = {"multiplayerIdsShared", "badges", "versionStatus"}
        stored_runs = store.runs(steam_id)
        for r in stored_runs:
            self.assertIn(r.get("versionStatus"), {"confirmed", "unverified"})
        stored = [{k: v for k, v in r.items() if k not in added} for r in stored_runs]
        self.assertEqual(stored, json.loads(json.dumps(expected)))

    def test_help_invariants_hold_on_every_local_run_with_help(self):
        """Every run with help data in the local copies (the game's saves, modded profiles included, and the
        repo folder's local_data/advice_review/srcgate/runs) parses without a broken invariant."""
        here = Path(__file__).resolve().parents[2]
        folders = [here.parent / "slay-my-stats" / "local_data" / "advice_review" / "srcgate" / "runs",
                   here / "local_data" / "advice_review" / "srcgate" / "runs"]
        if os.environ.get("SMS_REPO_FOLDER"):  # the deploy gate runs from an export that has no local_data
            folders.append(Path(os.environ["SMS_REPO_FOLDER"]) / "local_data" / "advice_review" / "srcgate" / "runs")
        folders += [d.parents[2] for d in run.find_history_dirs()]  # steam/<id>: profileN and modded/profileN
        runs = []  # (label, steam id, parsed json)
        for d in folders:
            for f in (d.rglob("*.run") if d.is_dir() else []):
                try:
                    text = f.read_text(encoding="utf-8")
                    if '"help"' in text:
                        runs.append((f.name, f.name.split("-")[0] if "-" in f.name else d.name, json.loads(text)))
                except (OSError, ValueError):
                    pass
        if not runs:
            self.skipTest("no local run copies")
        scanned, bad = 0, []
        for label, steam_id, data in runs:
            mod = data.get("slay_my_stats_mod") if isinstance(data, dict) else None
            if not (isinstance(mod, dict) and mod.get("help")):
                continue
            scanned += 1
            try:
                parsed = run.parse_run_data(data, steam_id=steam_id)
            except Exception:  # not a help problem; other tests cover parse failures
                continue
            bad += [f"{label}: {p}" for p in run.help_violations(parsed.get("help", []))]
        print(f"help invariants: scanned {scanned} local runs with help data, {len(bad)} violations")
        self.assertGreater(scanned, 0, "local copies exist but none carry help data")
        self.maxDiff = None
        self.assertEqual(bad, [])

HELP_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "help_log"


def help_fixture_runs():
    """[(file name, raw gzip bytes, the run as the mod sent it)] of the real raw uploads copied from
    local_data/advice_review/today_20261212/raw (one solo run each, help log included)."""
    out = []
    for f in sorted(HELP_FIXTURES.glob("*.mod.ndjson.gz")):
        data = f.read_bytes()
        out.append((f.name, data, json.loads(gzip.decompress(data).decode().splitlines()[0])))
    return out


def help_helplog_cs():
    """(text, source) of the mod's HelpLog.cs, or None when the mod repo is absent.

    SMS_HELPLOG_CS (an explicit file) wins. Otherwise the sibling `slay-my-stats-mod` repo is used only as a git
    database: origin/main is fetched and HelpLog.cs is read from that ref, never from a working tree (a checkout can
    sit on any branch). `source` names the ref and its full SHA. A failed fetch or read skips the test as UNVERIFIED.
    """
    explicit = os.environ.get("SMS_HELPLOG_CS")
    if explicit and Path(explicit).is_file():
        return Path(explicit).read_text(encoding="utf-8"), f"file {explicit}"
    repo = Path(__file__).resolve().parents[3] / "slay-my-stats-mod"
    if not repo.exists():
        return None

    def git(*args):
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            lines = [l for l in r.stderr.splitlines() if l.strip()]
            fatal = next((l for l in lines if l.startswith(("fatal", "error"))), lines[-1] if lines else f"exit {r.returncode}")
            raise unittest.SkipTest(f"UNVERIFIED: git {args[0]} failed: {fatal}")
        return r.stdout

    git("fetch", "-q", "origin", "main")
    sha = git("rev-parse", "refs/remotes/origin/main").strip()
    text = git("show", "refs/remotes/origin/main:SlayMyStatsCode/HelpLog.cs")
    return text, f"refs/remotes/origin/main @ {sha}"


class HelpLogKeepsEverythingTests(Uploads, unittest.TestCase):
    """The mod's help log must reach the user file whole: every entry kind and every field, as sent. The first
    version dropped the "ancient" entries, the grid and shop "values" and each call's path / barred / rule /
    trigger without a word. These run the real raw uploads through ingest, and fail when the mod writes a field the
    parser does not know."""

    def expected(self, raw_run):
        return run._merge_shop_repeats(raw_run["slay_my_stats_mod"]["help"])[:run.MAX_HELP]

    def check_entry(self, label, e, s):
        self.assertEqual(s["kind"], e["kind"], label)
        for k, v in e.items():
            where = f"{label} {e['kind']} floor {e['floor']} field {k}"
            if k == "options" and e["kind"] in ("card", "shop", "grid"):
                self.assertEqual([o if isinstance(o, str) else o["id"] for o in v],
                                 [o["id"] for o in s[k]], where)
                for ro, so in zip(v, s[k]):
                    if isinstance(ro, dict):
                        self.assertEqual({a: b for a, b in ro.items()}, so, where)
            elif k == "taken" and e["kind"] != "ancient":
                self.assertEqual(s.get("modTaken"), v, where)  # the mod's own answer, beside the run file's reading
            elif k in ("rules", "build", "commit"):
                self.assertEqual(s[k], run._HELP_RULES_UNSAFE.sub(".", v)[:run.MAX_HELP_RULES], where)
            elif k == "call":
                self.assertIn("call", s, where)
                for ck, cv in v.items():
                    self.assertIn(ck, s["call"], f"{where}.{ck}")
                    self.assertEqual(s["call"][ck], cv, f"{where}.{ck}")
            else:
                self.assertIn(k, s, where)
                self.assertEqual(s[k], v, where)

    def test_real_raw_uploads_land_whole_in_the_user_file(self):
        fixtures = help_fixture_runs()
        self.assertTrue(fixtures, "the copied raw uploads are missing")
        # the repo is public: a fixture holds the run and the help log only, never telemetry, fight attempts or a seed
        for name, _, raw_run in fixtures:
            self.assertEqual(sorted(set(raw_run) & {"telemetry", "seed"}), [], name)
            self.assertEqual(sorted(set(raw_run["slay_my_stats_mod"]) - {"version", "mods", "maps", "help"}), [], name)
            blob = json.dumps(raw_run)
            for word in ("attempt", "restart", "turns", "fights"):
                self.assertNotIn(f'"{word}":', blob, f"{name} holds {word} data")
        kinds, fields = set(), set()
        for name, data, raw_run in fixtures:
            self.store = MemStore()
            res = self.ingest(data)
            self.assertEqual(res["rejected"], 0, (name, res))
            stored, = self.store.runs()
            want = self.expected(raw_run)
            self.assertEqual([e["kind"] for e in stored["help"]], [e["kind"] for e in want], name)
            for e, s in zip(want, stored["help"]):
                self.check_entry(name, e, s)
                kinds.add(e["kind"])
                fields |= set(e) | set(e.get("call") or {}) | set(e.get("values") or {})
        # the fixtures must really hold what this guards, or the test proves nothing
        self.assertEqual(kinds, {"card", "shop", "grid", "map", "ancient"})
        for f in ("values", "need", "path", "barred", "trigger", "model_pick", "model_bars", "weights", "encounter",
                  "party", "pick1", "hp", "band", "eliteChecks"):
            self.assertIn(f, fields, f"no fixture entry has {f!r}")

    def test_a_field_the_mod_adds_later_is_kept_as_sent(self):
        entry = {"kind": "ancient", "floor": 0, "encounter": "NEOW", "options": ["RELIC.A", "RELIC.B"], "asked": False,
                 "bars": 0, "weight": 0, "weights": [], "belowCut": False, "futureField": {"x": [0, False, None, []]}}
        card = {"kind": "card", "floor": 3, "options": ["CARD.A"], "futureFlag": False, "futureCount": 0,
                "call": {"model": 1, "pick": 0, "bars": 1, "conf": 0.5, "take": [0.5], "skip": 0.1, "futureCall": []}}
        shop = {"kind": "shop", "floor": 4, "options": ["CARD.A"], "values": {"model": 1, "need": 0, "take": [0.1],
                "bars": [0], "futureValue": 0}}
        got = run.parse_run_data(minimal_run(1700000009, slay_my_stats_mod={"help": [entry, card, shop]}),
                                 steam_id=STEAM_ID)["help"]
        self.assertEqual(got[0], entry)
        self.assertIs(got[1]["futureFlag"], False)
        self.assertEqual((got[1]["futureCount"], got[1]["call"]["futureCall"]), (0, []))
        self.assertEqual(got[2]["values"], shop["values"])

    def test_an_unreadable_call_is_kept_apart_not_dropped(self):
        bad = {"model": 1, "pick": 9, "bars": 2, "conf": 0.5, "take": [0.5], "skip": 0.1, "path": "model"}
        got, = run.parse_run_data(minimal_run(1700000009, slay_my_stats_mod={"help": [
            {"kind": "card", "floor": 3, "options": ["CARD.A"], "call": bad}]}), steam_id=STEAM_ID)["help"]
        self.assertNotIn("call", got)
        self.assertEqual(got["callRaw"], bad)

    def test_the_parsers_field_list_is_the_committed_snapshot(self):
        """Always runs (the deploy's export has no mod repo): run.HELP_LOG_FIELDS is tools/helplog_fields.json."""
        snap = json.loads((REPO / "tools" / "helplog_fields.json").read_text(encoding="utf-8"))["fields"]
        self.assertEqual(snap, sorted(snap))
        self.assertEqual(sorted(run.HELP_LOG_FIELDS), snap,
                         "run.HELP_LOG_FIELDS and tools/helplog_fields.json differ: change both together, after HelpLog.cs")

    def test_every_snapshot_field_is_kept_as_sent(self):
        """Every field name in the snapshot, set on an entry of a kind the parser does not read, comes back (the copy-whole path)."""
        snap = json.loads((REPO / "tools" / "helplog_fields.json").read_text(encoding="utf-8"))["fields"]
        for kind in ("ancient", "future_kind"):
            entry = {"kind": kind, "floor": 3, "options": ["CARD.A"], **{f: 0 for f in snap if f not in ("kind", "floor", "options")}}
            got, = run.parse_run_data(minimal_run(1700000009, slay_my_stats_mod={"help": [entry]}), steam_id=STEAM_ID)["help"]
            self.assertEqual([f for f in snap if f not in got and f not in ("rules", "build", "commit")], [], kind)

    def test_snapshot_matches_helplog_cs(self):
        """Only where the mod repo is next to this one (or SMS_HELPLOG_CS): the snapshot is what HelpLog.cs writes
        on the mod repo's GitHub main."""
        found = help_helplog_cs()
        if found is None:
            self.skipTest("no slay-my-stats-mod repo next to this one (set SMS_HELPLOG_CS)")
        text, source = found
        doc = json.loads((REPO / "tools" / "helplog_fields.json").read_text(encoding="utf-8"))
        snap = set(doc["fields"])
        written = set(re.findall(r'\["([A-Za-z][A-Za-z0-9_]*)"\]\s*=', text))
        self.assertTrue({"kind", "floor", "call", "values", "weights", "eliteChecks"} <= written, written)
        self.assertEqual(sorted(written - snap), [],
                         "HelpLog.cs writes a field the snapshot lacks: make sure run._help_used keeps it, add it to "
                         "tools/helplog_fields.json and run.HELP_LOG_FIELDS, and give tools/run_db.py a column (ADVICE_*_FIELDS); "
                         f"compared against {source}")
        mentioned = set(re.findall(r'\["([A-Za-z][A-Za-z0-9_]*)"\]', text))
        self.assertEqual(sorted(snap - mentioned - set(doc.get("pending", []))), [], f"in the snapshot but HelpLog.cs no longer writes it (compared against {source})")


class TelemetryTests(Uploads, unittest.TestCase):
    """The mod's per-turn log: stored on its own, kept out of the profile, and
    treated as the untrusted input it is."""

    TELEMETRY = {
        "v": 1,
        "fights": [{
            "enc": "ENCOUNTER.BYGONE_EFFIGY_ELITE", "hp0": 80, "hp1": 60,
            "turns": [{"n": 1, "e": 3, "ee": 1, "es": 3, "star": 0, "dmg": 12, "taken": 5, "blk": 4, "bgn": 6,
                       "orbs": 0, "hand": ["CARD.STRIKE_IRONCLAD"], "drawn": ["CARD.BASH"], "played": ["CARD.BASH"],
                       "powers": {"POWER.VULNERABLE": 2}}],
        }],
    }

    def test_stored_apart_from_the_profile(self):
        self.ingest(body_of(minimal_run(1700000001, telemetry=self.TELEMETRY)))
        stored = self.store.json(handler.telemetry_key(STEAM_ID, 1700000001))
        self.assertEqual(stored["v"], 1)
        self.assertEqual(stored["fights"][0]["enc"], "ENCOUNTER.BYGONE_EFFIGY_ELITE")
        turn = stored["fights"][0]["turns"][0]
        self.assertEqual(turn["played"], ["CARD.BASH"])
        self.assertEqual(turn["hand"], ["CARD.STRIKE_IRONCLAD"])
        self.assertEqual(turn["ee"], 1)
        month = handler.month_key("mrbean", handler.month_of(1700000001))
        self.assertNotIn("telemetry", json.dumps(self.store.json(month)))

    def test_a_run_without_it_is_unchanged(self):
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertIsNone(self.store.get(handler.telemetry_key(STEAM_ID, 1700000001)))
        self.assertIn("mrbean", handler.blob_key("mrbean"))

    def test_junk_is_refused(self):
        for junk in ({"v": 99, "fights": []}, {"v": 1, "fights": "nope"}, "telemetry", [1, 2]):
            with self.subTest(junk=junk):
                self.store = MemStore()
                self.ingest(body_of(minimal_run(1700000001, telemetry=junk)))
                self.assertIsNone(self.store.get(handler.telemetry_key(STEAM_ID, 1700000001)))

    def test_capped(self):
        fights = [{"enc": "E", "turns": [{"n": i, "drawn": ["X"] * 100} for i in range(100)]}
                  for _ in range(200)]
        cleaned = handler.clean_telemetry({"v": 1, "fights": fights})
        self.assertEqual(len(cleaned["fights"]), handler.TELEMETRY_MAX_FIGHTS)
        self.assertEqual(len(cleaned["fights"][0]["turns"]), handler.TELEMETRY_MAX_TURNS)
        self.assertEqual(len(cleaned["fights"][0]["turns"][0]["drawn"]), handler.TELEMETRY_MAX_CARDS)

    def test_fights_keep_their_place(self):
        # A fight with no turns still keeps its slot: telemetry fights are read
        # alongside the run's own fight list, so dropping one would shift the rest.
        cleaned = handler.clean_telemetry({"v": 1, "fights": [{"enc": "E"}, "junk", {"enc": "F", "turns": [{"n": 1}]}]})
        self.assertEqual([f["enc"] for f in cleaned["fights"]], ["E", "F"])


class EventLogTests(Uploads, unittest.TestCase):
    """The v3 event log: stored whole, bounded, and never read at ingest."""

    LOG = {"v": 3, "log": [
        {"q": 1, "f": 0, "t": 0, "k": "fight0", "a": {"enc": "ENCOUNTER.X", "hp": 80, "round": 1, "deck": 12}},
        {"q": 2, "f": 0, "t": 1, "k": "draw0", "a": {"turn": 1, "energy": 3, "hand": 0, "max": 10}},
        {"q": 3, "f": 0, "t": 1, "k": "hp", "a": {"c": "P", "d": -9, "hp": 71}},
        {"q": 4, "f": 0, "t": 1, "k": "play1", "a": {"card": "CARD.BASH"}},
        {"q": 5, "f": 0, "t": 1, "k": "hit", "a": {"by": "P", "t": "E0", "total": 12}},
    ], "truncated": False}

    def test_stored_whole(self):
        self.ingest(body_of(minimal_run(1700000001, telemetry=self.LOG)))
        stored = self.store.json(handler.telemetry_key(STEAM_ID, 1700000001))
        self.assertEqual(stored["v"], 3)
        self.assertEqual(len(stored["log"]), 5)
        self.assertEqual(stored["log"][2]["a"]["d"], -9)
        self.assertFalse(stored["truncated"])

    def test_a_summary_and_a_log_can_both_be_stored(self):
        for telemetry, version in ((self.LOG, 3), (TelemetryTests.TELEMETRY, 1)):
            with self.subTest(version=version):
                self.store = MemStore()
                self.ingest(body_of(minimal_run(1700000001, telemetry=telemetry)))
                stored = self.store.json(handler.telemetry_key(STEAM_ID, 1700000001))
                self.assertEqual(stored["v"], version)

    def test_junk_events_are_dropped_not_the_log(self):
        log = {"v": 3, "log": ["junk", {"q": 1}, {"q": 2, "k": "hp", "a": "nope"},
                               {"q": 3, "k": "hit", "a": {"by": "P", "weird": object()}}]}
        cleaned = handler.clean_event_log(log)
        self.assertEqual([e["k"] for e in cleaned["log"]], ["hp", "hit"])
        self.assertEqual(cleaned["log"][1]["a"], {"by": "P"})

    def test_a_turn_snapshot_survives_whole(self):
        snap = {"why": "turn0", "round": 1,
                "creatures": [{"c": "E0", "you": False, "hp": 44, "max": 44, "blk": 6,
                               "pow": {"POWER.VULNERABLE": 2}, "move": "MOVE.BITE", "atk": True}],
                "you": [{"en": 3, "st": 0, "gold": 120, "hand": ["CARD.A"], "draw": 5,
                         "disc": 0, "exh": 0, "orbs": ["ORB.FROST"],
                         "relics": [{"id": "RELIC.PEN_NIB", "n": 7, "used": False, "state": "Active"}],
                         "potions": ["POTION.FIRE"]}]}
        cleaned = handler.clean_event_log({"v": 3, "log": [{"q": 1, "f": 0, "t": 1, "k": "snap", "a": snap}]})
        got = cleaned["log"][0]["a"]
        self.assertEqual(got["creatures"][0]["pow"], {"POWER.VULNERABLE": 2})
        self.assertEqual(got["creatures"][0]["move"], "MOVE.BITE")
        self.assertEqual(got["you"][0]["relics"][0]["n"], 7)
        self.assertEqual(got["you"][0]["hand"], ["CARD.A"])

    def test_a_snapshot_is_bounded_at_every_level(self):
        deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": 1}}}}}}}}
        cleaned = handler.clean_event_log({"v": 3, "log": [{"q": 1, "k": "snap", "a": deep}]})
        self.assertNotIn('"h"', json.dumps(cleaned["log"][0]["a"]), "depth is capped")
        wide = {"cards": [f"CARD.{i}" for i in range(handler.TELEMETRY_MAX_LIST + 50)]}
        cleaned = handler.clean_event_log({"v": 3, "log": [{"q": 1, "k": "snap", "a": wide}]})
        self.assertEqual(len(cleaned["log"][0]["a"]["cards"]), handler.TELEMETRY_MAX_LIST)

    def test_long_trace_retains_damage_calculation_and_fight_end(self):
        args = {"before": 4, "after": 6, "modifiers": [{"model": "POWER.VULNERABLE", "sourceSlot": 0}]}
        events = [{"k": "hp", "a": {"d": -1}}] * 146_494
        events.extend([{"k": "damageCalc", "a": args}, {"k": "fight1", "a": {}}])
        cleaned = handler.clean_event_log({"v": 3, "log": events})
        self.assertFalse(cleaned["truncated"])
        self.assertEqual(len(cleaned["log"]), len(events))
        self.assertEqual(cleaned["log"][-2]["a"], args)
        self.assertEqual(cleaned["log"][-1]["k"], "fight1")

    def test_capped_and_marked(self):
        log = {"v": 3, "log": [{"q": i, "k": "hp", "a": {"d": -1}} for i in range(handler.TELEMETRY_MAX_EVENTS + 10)]}
        cleaned = handler.clean_event_log(log)
        self.assertEqual(len(cleaned["log"]), handler.TELEMETRY_MAX_EVENTS)
        self.assertTrue(cleaned["truncated"])

    def test_an_attempt_closed_by_a_restart_event_is_kept_in_the_private_copy(self):
        events = [{"k": "fight0", "a": {"enc": "ENCOUNTER.A"}}, {"k": "hp", "a": {"d": -3}},
                  {"k": "restart", "a": {"attempt": 1, "next": 2, "turn": 2, "hp": 40, "ended": False, "abandoned": True}},
                  {"k": "fight0", "a": {"enc": "ENCOUNTER.A", "attempt": 2}}, {"k": "fight1", "a": {}}]
        cleaned = handler.clean_event_log({"v": 3, "log": events})
        self.assertEqual([e["k"] for e in cleaned["log"]], ["fight0", "hp", "restart", "fight0", "fight1"])

    def test_a_fight_quit_partway_and_started_again_stays_in_the_private_copy_and_is_cut_for_the_public(self):
        import derive_telemetry as dt

        def fight(enc, *, ended):
            return ([("fight0", {"enc": enc}), ("hp", {"d": -3})]
                    + ([("fight1", {}), ("pile", {"to": "Deck"})] if ended else []))
        events = (fight("ENCOUNTER.A", ended=True) + fight("ENCOUNTER.BOSS", ended=False)
                  + fight("ENCOUNTER.BOSS", ended=False) + fight("ENCOUNTER.BOSS", ended=True)
                  + fight("ENCOUNTER.C", ended=False))
        log = [{"q": q, "k": k, "a": a} for q, (k, a) in enumerate(events, 1)]
        cleaned = handler.clean_event_log({"v": 3, "log": log})
        self.assertEqual([e["q"] for e in cleaned["log"]], list(range(1, 15)))  # nothing dropped
        public = dt.public_events(cleaned["log"])
        starts = [(e["q"], e["a"]["enc"]) for e in public if e["k"] == "fight0"]
        # Both cut-off boss attempts go; the death that ends the run keeps its place.
        self.assertEqual(starts, [(1, "ENCOUNTER.A"), (9, "ENCOUNTER.BOSS"), (13, "ENCOUNTER.C")])
        self.assertEqual([e["q"] for e in public], [1, 2, 3, 4, 9, 10, 11, 12, 13, 14])
        self.assertFalse(cleaned["truncated"])

    def test_debug_health_findings_are_kept_bounded_and_absent_otherwise(self):
        events = [{"q": 1, "k": "fight0", "a": {}}, {"q": 2, "k": "fight1", "a": {}}]
        self.assertNotIn("health", handler.clean_event_log({"v": 3, "log": events}))
        self.assertNotIn("health", handler.clean_event_log({"v": 3, "log": events, "health": "junk"}))
        health = {"events": 2, "hooks": 9, "hookMs": 1.5, "hookMaxMs": 0.4,
                  "problems": [{"code": "duplicate-fight", "detail": "x" * 500}] * 300}
        kept = handler.clean_event_log({"v": 3, "log": events, "health": health})["health"]
        self.assertEqual(kept["events"], 2)
        self.assertEqual(kept["problems"][0]["code"], "duplicate-fight")
        self.assertEqual(len(kept["problems"][0]["detail"]), handler.TELEMETRY_MAX_NAME)
        self.assertLessEqual(len(kept["problems"]), handler.TELEMETRY_MAX_LIST)

    def test_a_log_with_no_usable_events_is_refused(self):
        self.assertIsNone(handler.clean_event_log({"v": 3, "log": []}))
        self.assertIsNone(handler.clean_event_log({"v": 3, "log": "nope"}))
        self.assertIsNone(handler.clean_event_log({"v": 4, "log": [{"q": 1, "k": "hp"}]}))


class PlayerStatsTests(unittest.TestCase):
    """The site writes HP and gold into page HTML, so a run file can't smuggle markup in them."""

    def test_non_numbers_in_the_numeric_stats_become_zero(self):
        node = {"player_stats": [{"current_hp": "<img src=x onerror=alert(1)>", "max_hp": 80,
                                  "damage_taken": True, "hp_healed": float("nan"),
                                  "current_gold": "99", "gold_gained": [1], "cards_gained": ["kept"]}]}
        ps = run.player_stats_at(node, 0)
        self.assertEqual((ps["current_hp"], ps["max_hp"], ps["damage_taken"], ps["hp_healed"]), (0, 80, 0, 0))
        self.assertEqual((ps["current_gold"], ps["gold_gained"]), (0, 0))
        self.assertEqual(ps["cards_gained"], ["kept"])

    def test_missing_gold_stays_missing(self):
        self.assertIsNone(run.player_stats_at({"player_stats": [{"max_hp": 70}]}, 0).get("current_gold"))



class FightCardCountTests(unittest.TestCase):
    """A fight's card counts include cards held then but gone from the final deck."""

    @staticmethod
    def fights():
        card = lambda cid, floor: {"id": cid, "floor_added_to_deck": floor}
        elite = {"map_point_type": "elite", "rooms": [{"model_id": "ENCOUNTER.X_ELITE"}],
                 "player_stats": [{"current_hp": 50, "max_hp": 80}]}
        shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}],
                "player_stats": [{"cards_removed": [card("CARD.STRIKE_IRONCLAD", 1)]}]}
        event = {"map_point_type": "unknown", "rooms": [{"room_type": "event"}],
                 "player_stats": [{"cards_transformed": [{"original_card": card("CARD.DEFEND_IRONCLAD", 1),
                                                          "final_card": card("CARD.ANGER", 5)}]}]}
        ancient = {"map_point_type": "ancient", "rooms": [{"room_type": "event"}], "player_stats": [{}]}
        deck = [card("CARD.STRIKE_IRONCLAD", 1), card("CARD.DEFEND_IRONCLAD", 1), card("CARD.ANGER", 5)]
        raw = minimal_run(1700000000, map_point_history=[[ancient, elite, shop, elite, event, elite]],
                          players=[{"character": "CHARACTER.IRONCLAD", "deck": deck, "relics": []}])
        return run.parse_run_data(raw)["fights"]

    def test_a_card_removed_at_a_later_shop_still_counts_before_it_and_not_after(self):
        first, second, _ = self.fights()
        # Starting 2 Strikes + 2 Defends; the shop (between the fights) removes one Strike.
        self.assertEqual((first["cards"], first["strikes"], first["defends"]), (4, 2, 2))
        self.assertEqual((second["cards"], second["strikes"], second["defends"]), (3, 1, 2))

    def test_a_transformed_card_counts_until_it_is_transformed_then_its_replacement_does(self):
        _, second, third = self.fights()
        self.assertEqual((third["cards"], third["strikes"], third["defends"]), (3, 1, 1))
        self.assertEqual(second["cards"], 3)  # the Defend is still held, the new card not yet


class RelicChoiceParsingTests(unittest.TestCase):
    """How each node records a relic choice, from the owner's raw runs."""

    @staticmethod
    def parse(nodes, char="CHARACTER.IRONCLAD"):
        raw = minimal_run(1700000000, map_point_history=[nodes],
                          players=[{"character": char, "deck": [], "relics": []}])
        return run.parse_run_data(raw)["relicsOffered"]

    @staticmethod
    def ancient(event, offers, chosen, extra=()):
        return {"map_point_type": "ancient", "rooms": [{"model_id": event, "room_type": "event"}],
                "player_stats": [{"ancient_choice": [
                    {"TextKey": k, "title": {"key": f"{k}.title"}, "was_chosen": k == chosen} for k in offers],
                    "relic_choices": [{"choice": f"RELIC.{k}", "was_picked": True} for k in (chosen, *extra)]}]}

    @staticmethod
    def event(event, option, relics=()):
        name = event[len("EVENT."):]
        return {"map_point_type": "unknown", "rooms": [{"model_id": event, "room_type": "event"}],
                "player_stats": [{"event_choices": [{"title": {"key": f"{name}.pages.INITIAL.options.{option}.title"}}],
                                  "relic_choices": [{"choice": f"RELIC.{r}", "was_picked": True} for r in relics]}]}

    def flags(self, got, rid):
        return [(bool(l["picked"]), bool(l.get("granted"))) for l in got.get(f"RELIC.{rid}", [])]

    def test_ancient_offer_counts_every_relic_and_the_starter_upgrade_is_handed_over_by_touch_of_orobas(self):
        offers = ("ELECTRIC_SHRYMP", "ALCHEMICAL_COFFER", "TOUCH_OF_OROBAS")
        got = self.parse([self.ancient("EVENT.OROBAS", offers, "TOUCH_OF_OROBAS", ("BLACK_BLOOD",)),
                          self.ancient("EVENT.OROBAS", offers, "ELECTRIC_SHRYMP")])
        self.assertEqual(self.flags(got, "TOUCH_OF_OROBAS"), [(True, False), (False, False)])
        # the upgrade is no option: handed over with the pick, and no row at the visit that turned Touch down
        self.assertEqual(self.flags(got, "BLACK_BLOOD"), [(True, True)])
        self.assertEqual(self.flags(got, "ALCHEMICAL_COFFER"), [(False, False), (False, False)])

    def test_sea_glass_variants_are_one_relic_not_one_named_for_each_character(self):
        node = self.ancient("EVENT.OROBAS", ("DRIFTWOOD", "IRONCLAD"), "IRONCLAD", ("SEA_GLASS",))
        node["player_stats"][0]["ancient_choice"][1]["title"] = {"key": "SEA_GLASS.IRONCLAD.title"}
        node["player_stats"][0]["relic_choices"] = [{"choice": "RELIC.SEA_GLASS", "was_picked": True}]
        got = self.parse([node])
        self.assertEqual(self.flags(got, "SEA_GLASS"), [(True, False)])
        self.assertNotIn("RELIC.IRONCLAD", got)

    def test_cards_an_ancient_relic_hands_over_are_listed_as_gained(self):
        node = self.ancient("EVENT.OROBAS", ("SEA_GLASS", "ELECTRIC_SHRYMP"), "SEA_GLASS")
        stats = node["player_stats"][0]
        stats["cards_gained"] = [{"id": c} for c in ("CARD.A", "CARD.B", "CARD.B")]
        stats["event_choices"] = [{"title": {"key": "OROBAS.pages.INITIAL.options.SEA_GLASS.title"}}]
        raw = minimal_run(1700000000, map_point_history=[[node]], seed="S")
        got = run.parse_run_data(raw)
        loc = {"floor": 0, "type": "ancient", "enc": "EVENT.OROBAS", "picked": True}
        self.assertEqual(got["eventCardsGained"], {"CARD.A": [loc], "CARD.B": [loc, loc]})
        self.assertEqual(got["cardsOffered"], {})
        self.assertFalse(got.get("events"))
        row = [0, "ancient", "EVENT.OROBAS", 1]
        self.assertEqual(handler.seed_entry(got)["g"], {"CARD.A": [row], "CARD.B": [row, row]})

    def test_ancient_extras_are_handed_over(self):
        got = self.parse([self.ancient("EVENT.NEOW", ("NEOWS_BONES", "LARGE_CAPSULE", "SCROLL_BOXES"),
                                       "NEOWS_BONES", ("GOLDEN_PEARL",))])
        self.assertEqual(self.flags(got, "GOLDEN_PEARL"), [(True, True)])
        self.assertEqual(self.flags(got, "LARGE_CAPSULE"), [(False, False)])

    def test_event_option_that_grants_a_relic_is_offered_every_visit(self):
        got = self.parse([self.event("EVENT.SUNKEN_STATUE", "GRAB_SWORD", ("SWORD_OF_STONE",)),
                          self.event("EVENT.SUNKEN_STATUE", "DIVE_INTO_WATER")])
        self.assertEqual(self.flags(got, "SWORD_OF_STONE"), [(True, False), (False, False)])

    def test_byrdpip_is_only_a_hatch_pick_with_no_offer_from_the_nest(self):
        hatch = {"map_point_type": "rest_site", "rooms": [{"room_type": "rest_site"}],
                 "player_stats": [{"relic_choices": [{"choice": "RELIC.BYRDPIP", "was_picked": True}]}]}
        got = self.parse([self.event("EVENT.BYRDONIS_NEST", "TAKE"), hatch,
                          self.event("EVENT.BYRDONIS_NEST", "EAT")])
        self.assertEqual(self.flags(got, "BYRDPIP"), [(True, True)])

    def test_rewards_and_random_event_relics_have_no_alternative(self):
        elite = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}],
                 "player_stats": [{"relic_choices": [{"choice": "RELIC.VAJRA", "was_picked": True}]}]}
        got = self.parse([elite, self.event("EVENT.RANWID_THE_ELDER", "RELIC", ("PEAR",))])
        self.assertEqual(self.flags(got, "VAJRA"), [(True, True)])
        self.assertEqual(self.flags(got, "PEAR"), [(True, True)])

    def test_shop_shelf_is_a_real_choice(self):
        shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [{"relic_choices": [
            {"choice": "RELIC.ANCHOR", "was_picked": True}, {"choice": "RELIC.LANTERN", "was_picked": False}],
            "bought_relics": ["RELIC.ANCHOR"], "current_gold": 300}]}
        got = self.parse([shop])
        self.assertEqual((self.flags(got, "ANCHOR"), self.flags(got, "LANTERN")), ([(True, False)], [(False, False)]))


def balanced(nodes):
    """The nodes, each shop given the gold_spent (or gold_gained) its fixture left out, so its gold adds up from
    the floor before, as a real save's does."""
    out, before = [], None
    for node in nodes:
        ps = node["player_stats"][0]
        if node["map_point_type"] == "shop" and before is not None and "gold_spent" not in ps:
            spent = before + ps.get("gold_gained", 0) - ps.get("gold_lost", 0) - ps.get("current_gold", 0)
            paid = {"gold_spent": spent} if spent >= 0 else {"gold_gained": ps.get("gold_gained", 0) - spent}
            node = {**node, "player_stats": [{**ps, **paid}, *node["player_stats"][1:]]}
        out.append(node)
        before = ps.get("current_gold")
    return out


class CardRowTests(unittest.TestCase):
    """Parser v35: a shop's cardsOffered rows are the choices there were. See shop_prices_seed.card_shelf."""

    SHELF = ["CARD.ANGER", "CARD.POMMEL_STRIKE", "CARD.HAVOC", "CARD.SHRUG_IT_OFF", "CARD.INFLAME",
             "CARD.OMNISLICE", "CARD.HAND_OF_GREED"]     # slot order: see card_shop.json

    @staticmethod
    def shop(left, got=(), picked=(), **ps):
        rows = [{"card": {"id": c}, "was_picked": True} for c in picked] + \
               [{"card": {"id": c}, "was_picked": False} for c in left]
        return {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [
            {"card_choices": rows, "cards_gained": [{"id": c} for c in got], **ps}]}

    def parse(self, *nodes, **extra):
        raw = minimal_run(1700000000, map_point_history=[balanced(nodes)], build_id="v0.116.0", **extra)  # no replay
        return run.parse_run_data(raw)

    @staticmethod
    def rows(doc, floor):
        """{card: the rows of one node, each "picked", "skipped", a void word, with "reward " before a reward row}"""
        out = {}
        for card, locs in doc["cardsOffered"].items():
            for l in locs:
                if l["floor"] == floor:
                    what = l.get("void") or ("picked" if l["picked"] else "skipped")
                    out.setdefault(card, []).append(("reward " if l.get("reward") else "") + what)
        return out

    def agree(self, doc):
        """Both parser paths say the same of every shop node."""
        for node in doc["timeline"]:
            if node["type"] != "shop":
                continue
            bought, rewarded = Counter(), Counter()
            for card, locs in doc["cardsOffered"].items():
                for l in locs:
                    if l["floor"] == node["floor"] and l["picked"]:
                        (rewarded if l.get("reward") else bought)[card] += 1
            granted = Counter({card: sum(l["floor"] == node["floor"] for l in locs)
                               for card, locs in doc.get("eventCardsGained", {}).items()})
            self.assertEqual(Counter(node["cardsBought"]), bought)
            self.assertEqual(Counter(node["cardsRewarded"]), rewarded + +granted)

    def test_a_shelf_card_is_skipped_only_when_affordable(self):
        for gold, want in ((300, "skipped"), (10, "gold"), (50, "price_unknown")):
            doc = self.parse(self.shop(self.SHELF, current_gold=gold))
            with self.subTest(gold):
                self.assertEqual(self.rows(doc, 0)["CARD.ANGER"], [want])
                self.assertEqual(doc["timeline"][0]["cardsSkipped"], self.SHELF)
                self.agree(doc)

    def test_copies_and_reward_screens_are_not_buys(self):
        bing_bong = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}], "player_stats": [
            {"relic_choices": [{"choice": "RELIC.BING_BONG", "was_picked": True}], "current_gold": 500}]}
        node = self.shop(["CARD.BASH", *self.SHELF[1:]], got=["CARD.ANGER", "CARD.ANGER", "CARD.CLASH", "CARD.CLASH"],
                         picked=["CARD.CLASH"], current_gold=500)
        doc = self.parse(bing_bong, node)
        got = self.rows(doc, 1)
        self.assertEqual(got["CARD.ANGER"], ["picked"])
        self.assertEqual(got["CARD.CLASH"], ["reward picked"])
        self.assertEqual(got["CARD.BASH"], ["reward skipped"])
        self.assertEqual(got["CARD.HAVOC"], ["skipped"])
        self.assertEqual({c: len(l) for c, l in doc["eventCardsGained"].items()},
                         {"CARD.ANGER": 1, "CARD.CLASH": 1})
        self.assertEqual(doc["timeline"][1]["cardsBought"], ["CARD.ANGER"])
        self.assertEqual(run._help_run_picks(doc["cardsOffered"])[1:],
                         ({2: ["CARD.ANGER"]}, {2: ["CARD.CLASH"]}))
        self.agree(doc)

    def test_a_possible_courier_restock_needs_the_gold_left(self):
        courier = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}], "player_stats": [
            {"relic_choices": [{"choice": "RELIC.THE_COURIER", "was_picked": True}], "current_gold": 500}]}
        shelf = self.SHELF
        # An Attack was bought, so an Attack left may be the restock: 19 to 41 with the discount.
        for gold, left, want in ((500, 41, "skipped"), (500, 40, "price_unknown"), (18, 0, "gold")):
            doc = self.parse(courier | {"player_stats": [{**courier["player_stats"][0], "current_gold": gold}]},
                             self.shop(shelf, got=["CARD.ANGER"], current_gold=left))
            with self.subTest(gold=gold, left=left):
                self.assertEqual(self.rows(doc, 1)["CARD.POMMEL_STRIKE"], [want])

    def test_a_blitz_shop_is_read_as_before(self):
        doc = self.parse(self.shop(["CARD.BASH"], got=["CARD.ANGER"], current_gold=0), game_mode="blitz")
        self.assertEqual(self.rows(doc, 0), {"CARD.BASH": ["skipped"], "CARD.ANGER": ["picked"]})
        self.assertEqual(doc["timeline"][0]["cardsBought"], ["CARD.ANGER"])

    def test_the_totals_count_no_reward_as_a_buy_and_no_void_row(self):
        row = {"floor": 0, "type": "shop", "enc": ""}
        offered = {"CARD.ANGER": [{**row, "picked": True, "reward": True}],
                   "CARD.BASH": [{**row, "picked": False, "void": "gold"}],
                   "CARD.CLASH": [{**row, "picked": True}]}
        picks = {}
        handler._tally_picks(picks, {"char": "IRONCLAD", "cardsOffered": offered}, True)
        cards = picks["IRONCLAD"]["cards"]
        self.assertEqual((cards["CARD.ANGER"][:5], cards["CARD.CLASH"][:5]), ([1, 1, 0, 0, 1], [1, 1, 1, 1, 1]))
        self.assertNotIn("CARD.BASH", cards)


class ShopDeclinedRewardTests(unittest.TestCase):
    """A reward offer declined inside a solo shop is not an item the shop had for sale."""

    @staticmethod
    def for_sale(declined, taken=(), bought=(), shelf=("S1", "S2", "S3"), cauldron=True, after=True,
                 players=1, held=(), field="potionsForSale", **extra):
        def choice(name, picked):
            return {"choice": f"POTION.{name}", "was_picked": picked}
        ps = {"potion_choices": [choice(n, True) for n in (*bought, *taken)]
                                + [choice(n, False) for n in (*declined, *shelf)],
              "bought_potions": [f"POTION.{n}" for n in bought],
              "relic_choices": ([{"choice": "RELIC.CAULDRON", "was_picked": True}] if cauldron else [])
                               + [{"choice": "RELIC.ANCHOR", "was_picked": False}]}
        before = {"map_point_type": "elite", "rooms": [{"room_type": "elite"}], "player_stats": [
            {"relic_choices": [{"choice": f"RELIC.{r}", "was_picked": True} for r in held]}]}
        shop = {"map_point_type": "shop", "rooms": [{"room_type": "shop"}], "player_stats": [ps]}
        nodes = [before, shop] + ([before] if after else [])
        raw = minimal_run(1700000000, map_point_history=[nodes], **{
            "players": [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}] * players, **extra})
        return [i.split(".")[1] for i in run.parse_run_data(raw)["timeline"][1][field]]

    def test_declined_cauldron_potions_are_not_for_sale(self):
        d = ("D1", "D2", "D3")
        self.assertEqual(self.for_sale(d, taken=("T1", "T2")), ["S1", "S2", "S3"])
        self.assertEqual(self.for_sale(d, taken=("T1", "T2"), bought=("B",), shelf=("S1", "S2")), ["S1", "S2"])
        self.assertEqual(self.for_sale(d, taken=("T1", "T2"), bought=("B",), held=("THE_COURIER",)),
                         ["S1", "S2", "S3"])
        self.assertEqual(self.for_sale(d, taken=("T1", "T2"), shelf=(), after=False), [])   # never left
        self.assertEqual(self.for_sale(d, held=("SOZU",)), ["S1", "S2", "S3"])

    def test_a_count_that_does_not_come_out_takes_nothing(self):
        four = ("S1", "S2", "S3", "S4")     # another mod's larger shelf
        self.assertEqual(self.for_sale(("D1",), taken=("T1", "T2", "T3", "T4"), shelf=four), ["D1", *four])
        self.assertEqual(len(self.for_sale(("D1",), cauldron=False)), 4)
        self.assertEqual(len(self.for_sale(("D1", "D2", "D3", "D4", "D5"), players=2)), 8)

    def test_a_blitz_shop_has_no_potion_or_relic_shelf_rows(self):
        self.assertEqual(self.for_sale(("D1",), shelf=(), cauldron=False, game_mode="blitz"), [])
        self.assertEqual(self.for_sale((), shelf=(), cauldron=False, game_mode="blitz", field="relicsForSale"), [])


class RelicRowTests(unittest.TestCase):
    """Parser v34: which relicsOffered rows were choices (picked / skipped), handed over ("granted") or
    never a choice ("void": "gold" not affordable, "price_unknown" maybe not, "vote" a chest vote not got). See run._node_relics."""

    # ---- node builders; a relic name without "RELIC." is one

    @staticmethod
    def node(kind, room="", room_type=None, **ps):
        return {"map_point_type": kind, "rooms": [{"model_id": room, "room_type": room_type or kind}],
                "player_stats": [ps]}

    @staticmethod
    def choices(got=(), left=()):
        return [{"choice": f"RELIC.{r}", "was_picked": True} for r in got] + \
               [{"choice": f"RELIC.{r}", "was_picked": False} for r in left]

    def have(self, *relics, gold=0, **ps):
        """An earlier node that hands the player relics and ends on `gold`."""
        return self.node("elite", relic_choices=self.choices(relics), current_gold=gold, **ps)

    def shop(self, got=(), left=(), **ps):
        """A shop node; `got` was bought unless bought_relics says otherwise."""
        ps.setdefault("bought_relics", [f"RELIC.{r}" for r in got])
        return self.node("shop", relic_choices=self.choices(got, left), current_gold=ps.pop("after", 0), **ps)

    def event(self, event, *options, got=(), page="INITIAL"):
        name = event
        keys = [f"{name}.pages.{'INITIAL' if i == 0 else page}.options.{o}.title" for i, o in enumerate(options)]
        return self.node("unknown", f"EVENT.{name}", "event", relic_choices=self.choices(got),
                         event_choices=[{"title": {"key": k}} for k in keys])

    def rows(self, *nodes, players=1, **extra):
        """{relic: ["picked" | "granted" | "skipped" | "gold" | "price_unknown" | "vote", ...]}"""
        raw = minimal_run(1700000000, map_point_history=[balanced(nodes)], **{
            "players": [{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}] * players,
            "build_id": "v0.111.0", **extra})
        out = {}
        for rid, locs in run.parse_run_data(raw)["relicsOffered"].items():
            for l in locs:
                self.assertFalse(l.get("granted") and l.get("void"))
                self.assertEqual(l["picked"] and not l.get("void"), l["picked"])
                what = l.get("void") or ("granted" if l.get("granted") else "picked" if l["picked"] else "skipped")
                out.setdefault(rid.removeprefix("RELIC."), []).append(what)
        return out

    def test_a_shop_works_out_its_gold_reach_once_however_many_relics_it_lists(self):
        shop = self.shop(left=["ANCHOR", "LANTERN", "VAJRA"])
        with patch.object(run, "_gold_reach", wraps=run._gold_reach) as reach:
            self.rows(self.have(gold=300), self.shop(left=["ANCHOR"]))
            one = reach.call_count
            reach.reset_mock()
            self.rows(self.have(gold=300), shop)
        self.assertEqual(reach.call_count, one)

    def test_a_solo_shop_listing_nothing_as_bought_gave_the_relic(self):
        shop = self.shop(got=["ANCHOR"], bought_relics=[])
        self.assertEqual(self.rows(shop)["ANCHOR"], ["granted"])
        self.assertEqual(self.rows(shop, players=2)["ANCHOR"], ["picked"])

    def shelf(self, gold, *held, build="v0.111.0", got=(), **ps):
        """What the unbought Anchor (175) is on a shop reached with `gold`."""
        return self.rows(self.have(*held, gold=gold), self.shop(got, ["ANCHOR"], **ps), build_id=build)["ANCHOR"]

    # ---- ancient

    def test_a_passed_over_ancient_option_the_pick_handed_over_keeps_its_offer_and_is_granted(self):
        offers = ("NEOWS_BONES", "GOLDEN_PEARL", "LARGE_CAPSULE")
        node = self.node("ancient", "EVENT.NEOW", "event", relic_choices=self.choices(
            ["NEOWS_BONES", "GOLDEN_PEARL", "PEAR"]), ancient_choice=[
            {"TextKey": k, "title": {"key": f"{k}.title"}, "was_chosen": k == "NEOWS_BONES"} for k in offers])
        self.assertEqual(self.rows(node), {"NEOWS_BONES": ["picked"], "GOLDEN_PEARL": ["skipped", "granted"],
                                           "LARGE_CAPSULE": ["skipped"], "PEAR": ["granted"]})
        relics = run.parse_run_data(minimal_run(1700000000, map_point_history=[[node]]))["relicsOffered"]
        self.assertEqual(run.ancient_handed_over(relics, "IRONCLAD"), relics)

    # ---- shop
    # These shelves are one relic long, so no price is replayed: a shop asks the list price within 15%
    # (175: 149 to 201), and only gold below or above that whole range decides.

    def judged(self, lo, hi, *held, **kw):
        """The verdicts at the four edges of the price range lo..hi."""
        for gold, want in ((hi, "skipped"), (hi - 1, "price_unknown"), (lo, "price_unknown"), (lo - 1, "gold")):
            with self.subTest(gold=gold, held=held, **kw):
                self.assertEqual(self.shelf(gold, *held, **kw), [want])

    def test_shelf_relic_is_skipped_only_when_affordable(self):
        self.judged(149, 201)
        self.assertEqual(self.rows(self.have(gold=300), self.shop(["LANTERN"], ["ANCHOR"]))["LANTERN"], ["picked"])

    def test_builds_before_the_price_cut_asked_25_more(self):
        self.judged(170, 230, build="v0.99.1")
        self.judged(149, 201, build="v0.100.0")

    def test_discount_relics_held_on_entering(self):
        for held, lo, hi in ((("MEMBERSHIP_CARD",), 74, 100), (("THE_COURIER",), 119, 160),
                             (("MEMBERSHIP_CARD", "THE_COURIER"), 59, 80)):
            self.judged(lo, hi, *held)

    def test_a_removed_or_just_bought_discount_relic_is_not_held(self):
        got = self.rows(self.have("MEMBERSHIP_CARD"), self.have(gold=100, relics_removed=["RELIC.MEMBERSHIP_CARD"]),
                        self.shop([], ["ANCHOR"]))
        self.assertEqual(got["ANCHOR"], ["gold"])
        self.assertEqual(self.shelf(100, got=["MEMBERSHIP_CARD"]), ["gold"])

    def test_courier_restock_judges_leftovers_on_the_gold_left_only_after_a_purchase(self):
        # Courier price 119 to 160. A relic left may be one of the originals, on the shelf since 500 gold was held,
        # or the restock that appeared after the purchase: only enough gold left (160) proves it either way.
        for after, want in ((118, "price_unknown"), (159, "price_unknown"), (160, "skipped")):
            with self.subTest(after=after):
                self.assertEqual(self.shelf(500, "THE_COURIER", got=["LANTERN"], after=after), [want])
        self.assertEqual(self.shelf(118, "THE_COURIER", got=["LANTERN"], after=0), ["gold"])   # never held 119
        self.assertEqual(self.shelf(500, "THE_COURIER", after=0), ["skipped"])          # nothing bought
        self.assertEqual(self.shelf(500, got=["LANTERN"], after=0), ["skipped"])        # no Courier

    def test_a_relic_obtained_beyond_bought_relics_was_handed_over(self):
        got = self.rows(self.have(gold=500), self.shop(["ORRERY", "LANTERN"], bought_relics=["RELIC.ORRERY"]))
        self.assertEqual((got["ORRERY"], got["LANTERN"]), (["picked"], ["granted"]))

    def test_gold_gained_in_the_shop_may_have_come_after_the_choice(self):
        # Arrival gold alone proves it affordable; arrival plus everything gained proves it was not.
        for gold, gained, want in ((201, 75, "skipped"), (100, 101, "price_unknown"), (100, 49, "price_unknown"),
                                   (100, 48, "gold")):
            with self.subTest(gold=gold, gained=gained):
                self.assertEqual(self.shelf(gold, gold_gained=gained), [want])

    def test_the_first_node_reads_the_arrival_gold_from_its_own_record(self):
        # Arrival is current 50 + spent + 35 lost - 10 gained; the 10 gained may have come before the choice.
        for spent, want in ((126, "skipped"), (125, "price_unknown"), (64, "price_unknown"), (63, "gold")):
            node = self.shop([], ["ANCHOR"], after=50, gold_spent=spent, gold_lost=35, gold_gained=10)
            with self.subTest(spent=spent):
                self.assertEqual(self.rows(node)["ANCHOR"], [want])

    def test_a_relic_with_no_known_price_is_a_choice_only_when_bought(self):
        got = self.rows(self.have(gold=999), self.shop(["MODDED_A"], ["MODDED_B"]))
        self.assertEqual((got["MODDED_A"], got["MODDED_B"]), (["picked"], ["price_unknown"]))

    def test_a_missing_price_file_raises(self):
        with patch.object(run, "_RELIC_PRICES_FILE", REPO / "no_such_prices.json"), \
                patch.dict(run._relic_prices_cache, clear=True):
            with self.assertRaises(FileNotFoundError):
                self.shelf(999)

    def test_lords_parasol_and_blitz_shops_are_no_choice(self):
        for name, void, got in (
                ("parasol", "price_unknown",
                 self.rows(self.have("LORDS_PARASOL", gold=999), self.shop(["LANTERN"], ["ANCHOR"]))),
                ("blitz", "gold",
                 self.rows(self.have(gold=999), self.shop(["LANTERN"], ["ANCHOR"]), game_mode="blitz"))):
            with self.subTest(name):
                self.assertEqual((got["LANTERN"], got["ANCHOR"]), (["granted"], [void]))

    def test_an_unpicked_relic_anywhere_else_gives_no_row(self):
        got = self.rows(self.node("elite", relic_choices=self.choices(["VAJRA"], ["PEAR"])))
        self.assertEqual(got, {"VAJRA": ["granted"]})

    # ---- Fake Merchant

    FAKES = ["FAKE_ANCHOR", "FAKE_MANGO", "FAKE_BLOOD_VIAL", "FAKE_HAPPY_FLOWER", "FAKE_LEES_WAFFLE",
             "FAKE_ORICHALCUM"]

    def fake(self, got=(), left=(), gold=100):
        room = self.node("unknown", "EVENT.FAKE_MERCHANT", "event", relic_choices=self.choices(got, left))
        return self.rows(self.have(gold=gold), room)

    def test_fake_merchant_full_shelf_is_a_choice(self):
        got = self.fake(self.FAKES[:1], self.FAKES[1:])
        self.assertEqual(got["FAKE_ANCHOR"], ["picked"])
        self.assertEqual(got["FAKE_MANGO"], ["skipped"])

    def test_fake_merchant_short_of_gold_voids_the_unbought(self):
        # Its six prices (50 within 15%: 42 to 58) are dealt in shuffled order, so only the range is known.
        for gold, want in ((58, "skipped"), (57, "price_unknown"), (42, "price_unknown"), (41, "gold")):
            with self.subTest(gold=gold):
                self.assertEqual(self.fake(left=self.FAKES, gold=gold)["FAKE_MANGO"], [want])

    def test_fake_merchant_without_a_full_shelf_or_fought_offers_nothing(self):
        self.assertEqual(self.fake(self.FAKES[:2]), {r: ["granted"] for r in self.FAKES[:2]})   # before v0.108
        fought = [*self.FAKES[:5], "FAKE_MERCHANTS_RUG"]
        self.assertEqual(self.fake(fought), {r: ["granted"] for r in fought})
        self.assertEqual(self.fake([*self.FAKES, "FAKE_MERCHANTS_RUG"]),
                         {r: ["granted"] for r in [*self.FAKES, "FAKE_MERCHANTS_RUG"]})

    # ---- multiplayer chest

    def chest(self, got=(), taken=None, players=2, kind="treasure", floor=2, options=("ANCHOR", "PEAR", "MANGO"),
              **extra):
        room = self.node(kind, "", "treasure", relic_choices=self.choices(got))
        log = [] if taken is None else [{"kind": "treasure", "floor": floor, "options": list(options), "taken": taken}]
        return self.rows(self.node("monster"), room, players=players, slay_my_stats_mod={"help": log}, **extra)

    def test_chest_vote_got(self):
        for kind in ("treasure", "unknown"):     # a "?" node can be a chest
            with self.subTest(kind):
                self.assertEqual(self.chest(["ANCHOR"], "ANCHOR", kind=kind),
                                 {"ANCHOR": ["picked"], "PEAR": ["skipped"], "MANGO": ["skipped"]})

    def test_chest_vote_lost(self):
        self.assertEqual(self.chest(["PEAR"], "ANCHOR"),
                         {"PEAR": ["granted"], "ANCHOR": ["vote"], "MANGO": ["skipped"]})

    def test_chest_skipped(self):
        self.assertEqual(self.chest([], "SKIP"),
                         {"ANCHOR": ["skipped"], "PEAR": ["skipped"], "MANGO": ["skipped"]})

    def test_chest_without_a_usable_vote_only_grants(self):
        for name, args in (("not logged", {}), ("another floor", {"taken": "ANCHOR", "floor": 1}),
                           ("solo", {"taken": "ANCHOR", "players": 1}),
                           ("one option", {"taken": "ANCHOR", "options": ("ANCHOR",)}),
                           ("not an option", {"taken": "ANCHOR", "options": ("PEAR", "MANGO")}),
                           ("blitz", {"taken": "ANCHOR", "game_mode": "blitz"})):
            with self.subTest(name):
                self.assertEqual(self.chest(["ANCHOR"], **args), {"ANCHOR": ["granted"]})

    def test_chest_room_after_the_first_room_of_the_node(self):
        room = self.node("unknown", "EVENT.X", "event", relic_choices=self.choices(["ANCHOR"]))
        room["rooms"].append({"room_type": "treasure"})
        log = [{"kind": "treasure", "floor": 2, "options": ["ANCHOR", "PEAR"], "taken": "ANCHOR"}]
        self.assertEqual(self.rows(self.node("monster"), room, players=2, slay_my_stats_mod={"help": log}),
                         {"ANCHOR": ["picked"], "PEAR": ["skipped"]})

    def test_chest_vote_is_left_alone_when_two_relics_were_obtained(self):
        self.assertEqual(self.chest(["ANCHOR", "VAJRA"], "ANCHOR"),
                         {"ANCHOR": ["granted"], "VAJRA": ["granted"]})

    # ---- events

    def test_a_null_choice_key_is_ignored(self):
        room = self.event("TEA_MASTER", "BONE_TEA", got=["BONE_TEA"])
        for bad in (None, 5, ""):
            room["player_stats"][0]["event_choices"].insert(0, {"title": {"key": bad}})
        self.assertEqual(self.rows(self.have(gold=60), room)["BONE_TEA"], ["picked"])

    def visit(self, gold, event, *options, got=(), **kw):
        return self.rows(self.have(gold=gold), self.event(event, *options, got=got, **kw))

    def test_each_new_event_taken_and_passed_over(self):
        cases = (("TEA_MASTER", "BONE_TEA", "BONE_TEA"), ("TEA_MASTER", "EMBER_TEA", "EMBER_TEA"),
                 ("ROUND_TEA_PARTY", "ENJOY_TEA", "ROYAL_POISON"),
                 ("WELCOME_TO_WONGOS", "MYSTERY_BOX", "WONGOS_MYSTERY_TICKET"),
                 ("WUPPY_IN_TROUBLE", "HELP_IMMEDIATELY", "WUPPY"), ("WUPPY_IN_TROUBLE", "BE_CAUTIOUS", "WUPPY"),
                 ("SHRINE_OF_THE_WARLORD", "TAKE_WINGS", "MIGHTY_WINGS"),
                 ("THERMAE_NONUPEIPE", "THERMAL_BATHS", "BATH_TOWEL"),
                 ("THERMAE_NONUPEIPE", "PRIVATE_OASIS", "BATH_ROBES"),
                 ("WAR_HISTORIAN_REPY", "UNLOCK_CAGE", "HISTORY_COURSE"))
        for event, option, relic in cases:
            with self.subTest(event, option=option):
                self.assertEqual(self.visit(999, event, option, got=[relic])[relic], ["picked"])
                self.assertEqual(self.visit(999, event, "LEAVE")[relic], ["skipped"])
                self.assertNotIn(relic, self.visit(999, event, option))     # taken, never obtained

    def test_gold_gated_options(self):
        for event, relic, need in (("TEA_MASTER", "BONE_TEA", 50), ("TEA_MASTER", "EMBER_TEA", 150),
                                   ("WELCOME_TO_WONGOS", "WONGOS_MYSTERY_TICKET", 300)):
            with self.subTest(relic):
                self.assertEqual(self.visit(need, event, "LEAVE")[relic], ["skipped"])
                self.assertNotIn(relic, self.visit(need - 1, event, "LEAVE"))

    def test_the_flower_core_is_offered_only_on_the_last_page(self):
        deep = ("REACH_DEEPER_1", "REACH_DEEPER_2")
        flower = lambda *o, got=(): self.visit(0, "COLOSSAL_FLOWER", *o, got=got, page="REACH_DEEPER_1")
        self.assertEqual(flower(*deep, "POLLINOUS_CORE", got=["POLLINOUS_CORE"]), {"POLLINOUS_CORE": ["picked"]})
        self.assertEqual(flower(*deep, "EXTRACT_INSTEAD"), {"POLLINOUS_CORE": ["skipped"]})
        self.assertEqual(flower("REACH_DEEPER_1", "EXTRACT_CURRENT_PRIZE_2"), {})

    def test_war_historian_cage_at_the_second_step(self):
        got = self.visit(0, "WAR_HISTORIAN_REPY", "UNLOCK_CHEST", "UNLOCK_CAGE", got=["PEAR", "HISTORY_COURSE"])
        self.assertEqual(got, {"HISTORY_COURSE": ["picked"], "PEAR": ["granted"]})

    def test_doll_room(self):
        dolls = ("DAUGHTER_OF_THE_WIND", "MR_STRUGGLES", "BING_BONG")
        room = self.event("DOLL_ROOM", "EXAMINE", got=["BING_BONG"])
        room["player_stats"][0]["event_choices"].append({"title": {"key": "BING_BONG.title"}})
        self.assertEqual(self.rows(room), {d: ["picked" if d == "BING_BONG" else "skipped"] for d in dolls})
        for option in ("RANDOM", "TAKE_SOME_TIME"):
            self.assertEqual(self.rows(self.event("DOLL_ROOM", option, got=["BING_BONG"])),
                             {"BING_BONG": ["granted"]})

    def test_random_event_relics_are_granted(self):
        for event, option in (("RELIC_TRADER", "TOP"), ("MUSEUM_OF_TORTURE", "CONTINUE"),
                              ("WELCOME_TO_WONGOS", "FEATURED_ITEM")):
            with self.subTest(event):
                got = self.visit(999, event, option, got=["PEAR"])
                self.assertEqual(got["PEAR"], ["granted"])


class EventChoiceTests(unittest.TestCase):
    """FB-75: run.event_visit and the all-players events tally."""

    @staticmethod
    def node(event, option, page="INITIAL", **stats):
        name = event[len("EVENT."):]
        return {"map_point_type": "unknown", "rooms": [{"model_id": event, "room_type": "event"}],
                "player_stats": [{"event_choices": [{"title": {"key": f"{name}.pages.{page}.options.{option}.title"}}],
                                  **stats}]}

    @staticmethod
    def parse(nodes):
        raw = minimal_run(1700000000, map_point_history=[nodes],
                          players=[{"character": "CHARACTER.IRONCLAD", "deck": [], "relics": []}])
        return run.parse_run_data(raw)

    def test_byrdonis_nest_take_and_eat_are_both_plain_options(self):
        got = self.parse([
            self.node("EVENT.BYRDONIS_NEST", "TAKE", cards_gained=[{"id": "CARD.BYRDONIS_EGG"}]),
            self.node("EVENT.BYRDONIS_NEST", "EAT", max_hp_gained=7)])
        self.assertEqual([visit[:3] for visit in got["events"]],
                         [["EVENT.BYRDONIS_NEST", "TAKE", ["card-CARD.BYRDONIS_EGG"]],
                          ["EVENT.BYRDONIS_NEST", "EAT", ["maxhp-7"]]])

    def test_later_pages_are_a_path_not_extra_visits(self):
        node = self.node("EVENT.X", "GO", gold_gained=50)
        node["player_stats"][0]["event_choices"].append({"title": {"key": "X.pages.NEXT.options.ON.title"}})
        self.assertEqual(self.parse([node])["events"], [["EVENT.X", "GO", ["gold_up"], [
            ["X.pages.INITIAL.options.GO.title", "INITIAL", "GO"],
            ["X.pages.NEXT.options.ON.title", "NEXT", "NEXT.ON"]]]])
        later = self.node("EVENT.X", "ON", page="NEXT")["player_stats"][0]
        self.assertEqual(run.event_visit(later)[:2], ["NEXT.ON", []])

    def test_seed_index_includes_direct_event_pickups_without_duplicating_rewards(self):
        waterfall, nest = "EVENT.WATERFALL_OF_OBVIOUS_SECRETS", "EVENT.BYRDONIS_NEST"
        dagger, egg, normal = "CARD.DINGY_DAGGER", "CARD.BYRDONIS_EGG", "CARD.STRIKE_IRONCLAD"
        raw = self.parse([
            self.node(waterfall, "BE_NICE", page="ENTER", cards_gained=[{"id": dagger}]),
            self.node(nest, "TAKE", cards_gained=[{"id": egg}, {"id": normal}, {"id": normal}],
                      card_choices=[{"card": {"id": normal}, "was_picked": True}]),
            self.node(waterfall, "BEAT_UP", page="ENTER"),
        ])
        index = handler.seed_entry(raw)
        self.assertEqual(index["g"], {
            dagger: [[0, "unknown", waterfall, 1]],
            egg: [[1, "unknown", nest, 1]],
            normal: [[1, "unknown", nest, 1]],
        })
        self.assertEqual(index["o"], {normal: [[1, "unknown", nest, 1]]})

    def test_normalizes_recorded_dialogue_without_discarding_the_original_keys(self):
        cases = (
            ("WATERFALL_OF_OBVIOUS_SECRETS", ("INITIAL.ENTER", "ENTER.BE_NICE"),
             [("", "ENTER"), ("ENTER", "ENTER.BE_NICE")]),
            ("MUSEUM_OF_TORTURE", ("INITIAL.CONTINUE", "LOCKED.CONTINUE", "DISPLAY.BREAK_OUT"),
             [("", "CONTINUE"), ("", "LOCKED.CONTINUE"), ("DISPLAY", "DISPLAY.BREAK_OUT")]),
            ("TINKER_TIME", ("INITIAL.CHOOSE_CARD_TYPE", "CHOOSE_CARD_TYPE.POWER", "CHOOSE_RIDER.CURIOUS"),
             [("", "CHOOSE_CARD_TYPE"), ("CHOOSE_CARD_TYPE", "CHOOSE_CARD_TYPE.POWER"),
              ("CHOOSE_RIDER", "CHOOSE_RIDER.CURIOUS")]),
            ("TRIAL", ("INITIAL.REJECT", "REJECT.ACCEPT", "MERCHANT.GUILTY"),
             [("INITIAL", "REJECT"), ("REJECT", "REJECT.ACCEPT"), ("MERCHANT", "MERCHANT.GUILTY")]),
            ("DOLL_ROOM", ("INITIAL.EXAMINE", "BING_BONG", "new-mod:choice"),
             [("INITIAL", "EXAMINE"), ("DOLL", "BING_BONG"), ("RECORDED", "new-mod:choice.title")]),
            ("ABYSSAL_BATHS", ("INITIAL.IMMERSE", "ALL.LINGER", "ALL.LINGER", "ALL.EXIT_BATHS"),
             [("INITIAL", "IMMERSE"), ("ALL", "ALL.LINGER"), ("ALL.2", "ALL.LINGER"), ("ALL.3", "ALL.EXIT_BATHS")]),
            ("COLOSSAL_FLOWER", ("INITIAL.REACH_DEEPER_1", "REACH_DEEPER_1.EXTRACT_CURRENT_PRIZE_2"),
             [("INITIAL", "REACH_DEEPER_1"), ("REACH_DEEPER_1", "REACH_DEEPER_1.EXTRACT_CURRENT_PRIZE_2")]),
            ("ENDLESS_CONVEYOR", ("ALL.CAVIAR", "ALL.CLAM_ROLL", "GRAB_SOMETHING_OFF_THE_BELT.LEAVE"),
             [("ALL", "ALL.CAVIAR"), ("ALL.2", "ALL.CLAM_ROLL"), ("ALL.3", "GRAB_SOMETHING_OFF_THE_BELT.LEAVE")]),
            ("ENDLESS_CONVEYOR", ("INITIAL.OBSERVE_CHEF",), [("ALL", "OBSERVE_CHEF")]),
            ("SLIPPERY_BRIDGE", ("INITIAL.HOLD_ON_0", "HOLD_ON_0.HOLD_ON_1", "INITIAL.OVERCOME"),
             [("INITIAL", "HOLD_ON_0"), ("HOLD_ON_0", "HOLD_ON_0.HOLD_ON_1"), ("HOLD_ON_1", "OVERCOME")]),
            ("TABLET_OF_TRUTH", ("INITIAL.DECIPHER_1", "DECIPHER_1.DECIPHER", "DECIPHER.GIVE_UP"),
             [("INITIAL", "DECIPHER_1"), ("DECIPHER_1", "DECIPHER_1.DECIPHER"), ("DECIPHER_2", "DECIPHER.GIVE_UP")]),
            ("THE_LANTERN_KEY", ("INITIAL.KEEP_THE_KEY", "KEEP_THE_KEY.FIGHT"),
             [("INITIAL", "KEEP_THE_KEY"), ("", "KEEP_THE_KEY.FIGHT")]),
        )
        for name, path, expected in cases:
            with self.subTest(name=name, path=path):
                keys = [f"{name}.pages.{step.replace('.', '.options.', 1)}.title" if "." in step
                        else f"{step}.title" for step in path]
                choices = [{"title": {"key": key}} for key in keys]
                history = run.event_visit({"event_choices": choices}, f"EVENT.{name}")[2]
                self.assertEqual([raw for raw, _, _ in history], keys)
                self.assertEqual([(stage, option) for _, stage, option in history], expected)

    def test_merges_choice_histories_and_legacy_visits_without_inflating_counts(self):
        event = "EVENT.ABYSSAL_BATHS"
        node = self.node(event, "IMMERSE", max_hp_gained=2)
        choices = node["player_stats"][0]["event_choices"]
        for option in ("LINGER", "EXIT_BATHS"):
            choices.append({"title": {"key": f"ABYSSAL_BATHS.pages.ALL.options.{option}.title"}})
        new = dict(self.parse([node]), won=True, floor=20)
        old = dict(new, won=False, events=[new["events"][0][:3]])
        total = handler.merge_stats(handler.tally([old], "a"), handler.tally([new, new], "b"))
        stage_tally = total["solo"]["picks"]["IRONCLAD"]["events"][event]
        self.assertEqual(stage_tally["v"], 3)
        self.assertEqual(stage_tally["h"], 2)
        self.assertEqual(stage_tally["s"], {
            "INITIAL": {"IMMERSE": [2, 2, {"maxhp-2": 2}]},
            "ALL": {"ALL.LINGER": [2, 2, {}]},
            "ALL.2": {"ALL.EXIT_BATHS": [2, 2, {}]},
        })
        asc = total["solo"]["ascPicks"]["3"]["picks"]["IRONCLAD"]["events"][event]
        self.assertEqual(asc, stage_tally)

    def test_ancients_and_choiceless_nodes_are_not_event_visits(self):
        ps = {"ancient_choice": [{"TextKey": "A"}],
              "event_choices": [{"title": {"key": "NEOW.pages.INITIAL.options.A.title"}}]}
        self.assertIsNone(run.event_visit(ps))
        self.assertIsNone(run.event_visit({"event_choices": []}))
        self.assertIsNone(run.event_visit({"event_choices": [{"title": {"key": "weird"}}]}))

    def test_stats_tally_visits_options_wins_and_grants_and_merge_adds_them(self):
        r = {"char": "IRONCLAD", "won": True, "mins": 30, "floors": 49, "events": [
            ["EVENT.BYRDONIS_NEST", "TAKE", ["card-CARD.BYRDONIS_EGG"]]]}
        lost = dict(r, won=False, events=[["EVENT.BYRDONIS_NEST", "EAT", ["maxhp-7"]]])
        total = handler.merge_stats(handler.tally([r], "a"), handler.tally([lost, r], "b"))
        nest = total["solo"]["picks"]["IRONCLAD"]["events"]["EVENT.BYRDONIS_NEST"]
        self.assertEqual(nest["v"], 3)
        self.assertEqual(nest["o"]["TAKE"], [2, 2, {"card-CARD.BYRDONIS_EGG": 2}])
        self.assertEqual(nest["o"]["EAT"], [1, 0, {"maxhp-7": 1}])

    def test_only_a_total_counted_from_empty_is_marked_as_having_events(self):
        self.assertEqual(handler.empty_stats()["eventsVersion"], handler.EVENTS_VERSION)

    def test_an_ancient_recorded_as_only_the_relic_taken_is_not_an_offer(self):
        loc = lambda picked: [{"floor": 17, "type": "ancient", "enc": "EVENT.PAEL", "picked": picked}]
        old = {"char": "IRONCLAD", "won": True, "relicsOffered": {"RELIC.PAELS_GROWTH": loc(True)}}
        whole = {"char": "IRONCLAD", "won": True, "relicsOffered": {
            "RELIC.PAELS_GROWTH": loc(False), "RELIC.PAELS_EYE": loc(True), "RELIC.PAELS_HORN": loc(False)}}
        relics = handler.tally([old, whole], "a")["solo"]["picks"]["IRONCLAD"]["relics"]
        self.assertEqual(relics["RELIC.PAELS_GROWTH"], [1, 1, 0, 0, 1, 1, 1, 1, 0, 0])  # only the whole offer is one; the old pick is obtained
        self.assertEqual(relics["RELIC.PAELS_EYE"], [1, 1, 0, 0, 1, 0, 0, 0, 0, 0])

    def test_catalog_is_checked_in_and_names_byrdonis_nest_options(self):
        cat = json.loads(run._EVENT_CATALOG_FILE.read_text(encoding="utf-8"))
        nest = cat["EVENT.BYRDONIS_NEST"]
        self.assertEqual(sorted(nest["initial"]), ["EAT", "TAKE"])
        self.assertFalse(nest["conditional"] or nest["random_offer"] or nest["random_outcome"])
        self.assertTrue(cat["EVENT.RELIC_TRADER"]["random_offer"])


class ActPickTests(unittest.TestCase):
    TIMELINE = [{"act": 1, "type": "monster"}, {"act": 1, "type": "boss"},
                {"act": 2, "type": "monster"}, {"act": 2, "type": "boss"},
                {"act": 3, "type": "monster"}, {"act": 3, "type": "boss"}]

    def run_doc(self, won=True, **offered):
        loc = lambda floor, picked, kind="card": {"floor": floor, "type": kind, "enc": "E", "picked": picked}
        return {"char": "IRONCLAD", "won": won, "asc": 5, "mins": 30, "floor": 40, "timeline": self.TIMELINE,
                "cardsOffered": {"CARD.A": [loc(0, True), loc(2, False)], "CARD.B": [loc(1, True)],
                                 "CARD.C": [loc(5, True)], "CARD.D": [loc(99, True)]},
                "relicsOffered": {"RELIC.X": [loc(3, False, "boss")]}, **offered}

    def acts(self, runs):
        return handler.tally(runs, "a")["solo"]["actPicks"]

    def test_offers_go_to_their_floors_act_boss_rewards_to_the_next_and_the_last_are_dropped(self):
        acts = self.acts([self.run_doc()])
        self.assertEqual(sorted(acts), ["1", "2", "3"])
        cards = lambda act: acts[act]["picks"]["IRONCLAD"]["cards"]
        self.assertEqual(cards("1"), {"CARD.A": [1, 1, 0, 0, 1, 0, 0, 0, 0, 0]})
        self.assertEqual(cards("2"), {"CARD.A": [0, 0, 0, 0, 1, 1, 0, 0, 0, 0], "CARD.B": [1, 1, 0, 0, 1, 0, 0, 0, 0, 0]})
        self.assertEqual(acts["3"]["picks"]["IRONCLAD"]["relics"], {"RELIC.X": [0, 0, 0, 0, 1, 1, 0, 0, 0, 0]})
        everything = [c for a in acts.values() for c in a["picks"]["IRONCLAD"]["cards"]]
        self.assertNotIn("CARD.C", everything)  # reward after the last boss
        self.assertNotIn("CARD.D", everything)  # floor not in the timeline
        overall = handler.tally([self.run_doc()], "a")["solo"]["picks"]["IRONCLAD"]["cards"]
        self.assertIn("CARD.C", overall)  # still in the overall tallies

    def test_a_run_counts_once_per_act_and_by_cohort(self):
        acts = self.acts([self.run_doc(won=False), self.run_doc()])
        self.assertEqual(acts["2"]["picks"]["IRONCLAD"]["cards"]["CARD.A"], [0, 0, 0, 0, 2, 1, 0, 0, 0, 0])
        self.assertEqual(acts["1"]["asc"]["5"]["IRONCLAD"]["cards"]["CARD.A"], [2, 1, 0, 0, 2, 0, 0, 0, 0, 0])
        self.assertEqual(list(acts["1"]["asc"]), ["5"])

    def test_merge_adds_acts_and_needs_the_version(self):
        a, b = handler.tally([self.run_doc()], "a"), handler.tally([self.run_doc()], "b")
        total = handler.merge_stats(a, b)
        self.assertEqual(total["solo"]["actPicks"]["1"]["picks"]["IRONCLAD"]["cards"]["CARD.A"][0], 2)
        self.assertEqual(total["solo"]["actPicks"]["1"]["asc"]["5"]["IRONCLAD"]["cards"]["CARD.A"][0], 2)
        old = handler.empty_stats()
        del old["actPickVersion"]
        handler.merge_stats(old, b)
        self.assertNotIn("actPicks", old["solo"])  # not complete: waits for a recount
        self.assertEqual(old["solo"]["picks"]["IRONCLAD"]["cards"]["CARD.A"][0], 1)

    def test_split_takes_the_acts_out_and_the_stored_totals_keep_their_old_layout(self):
        total = handler.tally([self.run_doc()], "a")
        acts = handler.split_acts(total)
        self.assertNotIn("actPickVersion", total)
        self.assertNotIn("actPicks", total["solo"])
        self.assertEqual(set(total["solo"]), set(handler._empty_mode()) | {"ascPicks"})
        self.assertEqual(acts["actPickVersion"], handler.ACT_PICK_VERSION)
        self.assertEqual(sorted(acts["solo"]["actPicks"]), ["1", "2", "3"])
        self.assertEqual(acts["multi"], {"actPicks": {}})

    def test_an_upload_adds_to_both_files_once_and_never_starts_a_missing_acts_file(self):
        store = handler.DirStore(Path(tempfile.mkdtemp()))
        delta = lambda: handler.tally([self.run_doc()], "a")
        handler._update_stats(store, delta())
        self.assertIsNone(store.get(handler.ACTS_KEY))
        store.put(handler.ACTS_KEY, handler._pack(handler.empty_acts()), {}, None)
        handler._update_stats(store, delta())
        handler._update_stats(store, delta())
        stats, acts = (handler._unpack(store.get(k)[0]) for k in (handler.STATS_KEY, handler.ACTS_KEY))
        self.assertEqual(stats["solo"]["picks"]["IRONCLAD"]["cards"]["CARD.A"][0], 3)
        self.assertNotIn("actPicks", stats["solo"])
        self.assertEqual(acts["solo"]["actPicks"]["1"]["picks"]["IRONCLAD"]["cards"]["CARD.A"][0], 2)

    def test_a_total_counted_from_empty_carries_the_version(self):
        self.assertEqual(handler.empty_stats()["actPickVersion"], handler.ACT_PICK_VERSION)

    def test_cohorts_sum_to_the_overall_picks(self):
        runs = [self.run_doc(), dict(self.run_doc(won=False), asc=0), dict(self.run_doc(), mode="dread")]
        solo = handler.tally(runs, "a")["solo"]
        total: dict = {}
        for grouped in solo["ascPicks"].values():
            handler._merge_picks(total, grouped["picks"])
        self.assertEqual(total, solo["picks"])


class RosterTotalsTests(Uploads, unittest.TestCase):
    def runs(self):
        return [
            minimal_run(1700000001, ascension=10),                                   # A10 standard win
            minimal_run(1700000002, ascension=10, win=False),                        # a loss
            minimal_run(1700000003, ascension=5, game_mode="dread"),                  # a dread win
            minimal_run(1700000004, ascension=10, game_mode="dread"),                 # a10 dread win
            minimal_run(1700000005, ascension=10, game_mode="daily"),                 # won, not a10 standard/dread
            minimal_run(1700000006, ascension=2, win=False,
                        players=[{"character": "CHARACTER.SILENT", "deck": [], "relics": []}]),
        ]

    def entry(self):
        return self.store.index()[0]

    def check(self, e):
        self.assertEqual((e["wins"], e["a10"], e["dread"], e["last"]), (4, 2, 2, 1700000006))
        self.assertEqual(e["chars"], {"IRONCLAD": [10, 1], "SILENT": [None, 0]})

    def test_upload_fills_totals_and_later_upload_keeps_other_months(self):
        self.ingest(body_of(*self.runs()))
        self.check(self.entry())
        # A new month: the older month's tally comes from the summary, not a re-read.
        self.ingest(body_of(minimal_run(1710000000, ascension=7)), now=NOW + 120)
        e = self.entry()
        self.assertEqual((e["runs"], e["wins"], e["last"]), (7, 5, 1710000000))
        self.assertEqual(e["chars"]["IRONCLAD"], [10, 1])
        self.assertIn("2024-03", self.store.profile()["tally"])

    def test_profile_from_before_tallies_reads_months_once(self):
        self.ingest(body_of(*self.runs()))
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        del doc["tally"]
        self.store.put(handler.blob_key(slug), handler._pack(doc), {}, etag)
        self.ingest(body_of(minimal_run(1710000000, ascension=7)), now=NOW + 120)
        self.assertEqual(self.entry()["wins"], 5)
        self.assertEqual(set(self.store.profile()["tally"]), set(self.store.profile()["months"]))

    def test_rebuild_and_reindex_fill_totals_and_keep_updated(self):
        self.ingest(body_of(*self.runs()))
        players, etag = handler._read_index(self.store)
        for p in players:
            for k in ("wins", "a10", "dread", "last", "chars"):
                del p[k]
        self.store.put(handler.INDEX_KEY, handler._pack({"v": 1, "players": players}), {}, etag)
        self.assertEqual(handler.reindex_players(self.store), 1)
        self.check(self.entry())
        self.assertEqual(self.entry()["updated"], int(NOW))

        players, etag = handler._read_index(self.store)
        for p in players:
            del p["chars"]
        self.store.put(handler.INDEX_KEY, handler._pack({"v": 1, "players": players}), {}, etag)
        handler.rebuild_profile(self.store, STEAM_ID, now=NOW + 500)
        self.check(self.entry())
        self.assertEqual(self.entry()["updated"], int(NOW))  # nothing dropped: not re-stamped

    def test_removing_a_player_still_works(self):
        self.ingest(body_of(*self.runs()))
        self.assertEqual(len(self.store.index()), 1)
        handler.remove_profile(self.store, "mrbean")
        self.assertEqual(self.store.index(), [])

    def test_removing_runs_updates_the_tally(self):
        self.ingest(body_of(*self.runs()))
        handler.remove_runs(self.store, "mrbean", [1700000004])
        e = self.entry()
        self.assertEqual((e["wins"], e["dread"], e["a10"], e["last"]), (3, 1, 1, 1700000006))
        self.assertEqual(e["chars"]["IRONCLAD"], [10, 1])


class LowWinsTests(Uploads, unittest.TestCase):
    """The roster's "low" figure: won standard-mode runs below asc 10."""

    def test_month_tally_low_by_mode_and_ascension(self):
        runs = [{"ts": 1, "won": True, "mode": m, "asc": a, "char": "C"}
                for m in ("standard", "daily", "blitz", "custom", "dread") for a in (0, 9, 10)]
        runs.append({"ts": 2, "won": False, "mode": "standard", "asc": 3, "char": "C"})   # lost
        runs.append({"ts": 3, "won": True, "mode": "standard", "asc": None, "char": "C"})  # no asc
        runs.append({"ts": 4, "won": True, "mode": "standard", "asc": "5", "char": "C"})   # string asc
        runs.append({"ts": 5, "won": True, "char": "C"})                                   # no mode
        t = handler.month_tally(runs)
        self.assertEqual(t["low"], 2)  # standard asc 0 and 9 only
        self.assertEqual(handler.month_tally([])["low"], 0)

    def test_run_totals_sums_low(self):
        self.assertEqual(handler.run_totals([{"low": 2}, {"low": 3}, {}])["low"], 5)

    def test_tallies_for_recomputes_only_tallies_without_the_current_version(self):
        self.ingest(body_of(minimal_run(1700000001, ascension=3), minimal_run(1710000000, ascension=4)))
        slug = self.store.index()[0]["slug"]
        known = {"2023-11": {"wins": 1, "a10": 0, "low": 5, "dread": 0, "last": 1, "chars": {}},   # old: no version
                 "2024-03": {"v": handler.TALLY_VERSION, "wins": 9, "a10": 0, "low": 0, "dread": 0, "last": 1, "chars": {}}}
        out = handler._tallies_for(self.store, slug, ["2023-11", "2024-03"], known)
        self.assertEqual(out["2023-11"]["low"], 1)         # recomputed from the month file
        self.assertIs(out["2024-03"], known["2024-03"])    # a current-version tally is reused

    def test_upload_uses_fresh_tally_for_its_month_and_publishes_low(self):
        self.ingest(body_of(minimal_run(1700000001, ascension=3), minimal_run(1710000000, ascension=4)))
        self.assertEqual(self.store.index()[0]["low"], 2)
        self.assertEqual(self.store.profile()["tally"]["2024-03"]["low"], 1)
        # Strip low from the stored tallies; an upload into 2024-03 refreshes that month and the
        # other month (missing low) is recomputed.
        slug, etag, doc = handler._read_profile(self.store, STEAM_ID)
        for t in doc["tally"].values():
            del t["low"], t["v"]
        self.store.put(handler.blob_key(slug), handler._pack(doc), {}, etag)
        self.ingest(body_of(minimal_run(1710000005, ascension=10), minimal_run(1710000006, ascension=0)),
                    now=NOW + 120)
        self.assertEqual(self.store.index()[0]["low"], 3)
        self.assertEqual({m: t["low"] for m, t in self.store.profile()["tally"].items()},
                         {"2023-11": 1, "2024-03": 2})


class CountingStore(MemStore):
    """MemStore that records which keys were fetched with a body."""
    def __init__(self):
        super().__init__()
        self.gets = []

    def get(self, key):
        self.gets.append(key)
        return super().get(key)


class PutOverTests(unittest.TestCase):
    def test_a_new_key_is_written_without_reading_anything(self):
        store = CountingStore()
        handler._put_over(store, "k", b"one")
        self.assertEqual((store.gets, store.objects["k"][0]), ([], b"one"))

    def test_overwrite_reads_only_the_etag_never_the_body(self):
        store = CountingStore()
        store.put("k", b"one", {}, None)
        handler._put_over(store, "k", b"two")
        self.assertEqual((store.gets, store.objects["k"][0]), ([], b"two"))

    def test_a_write_that_loses_a_race_is_retried_on_the_new_etag(self):
        class Racy(CountingStore):
            raced = False
            def etag(self, key):
                tag = super().etag(key)
                if not self.raced:  # someone else replaces it between our HEAD and our put
                    self.raced = True
                    super().put(key, b"theirs", {}, tag)
                return tag
        store = Racy()
        store.put("k", b"one", {}, None)
        handler._put_over(store, "k", b"two")
        self.assertEqual((store.gets, store.objects["k"][0]), ([], b"two"))

    def test_dir_store_etag_matches_get(self):
        with tempfile.TemporaryDirectory() as d:
            store = handler.DirStore(d)
            self.assertIsNone(store.etag("a/b"))
            store.put("a/b", b"one", {}, None)
            self.assertEqual(store.etag("a/b"), store.get("a/b")[2])
            handler._put_over(store, "a/b", b"two")
            self.assertEqual(store.get("a/b")[0], b"two")
            self.assertEqual([k for k, _ in store.list_modified("a/")], ["a/b"])


class CrashAfterMonthWriteTests(Uploads, unittest.TestCase):
    """A crash after the month file is written (tally raised in tonight's alarm) must not leave the
    profile half-published: the retry sees duplicates, and still finishes summary, index, seeds, stats."""

    def test_retry_after_crash_in_tally_completes_the_profile(self):
        auth = self.authorize()
        key = auth["fields"]["key"]
        self.store.put(key, body_of(minimal_run(1700000001), minimal_run(1700000002)), {}, None)
        with patch.object(handler, "tally", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.process(key)
        self.assertEqual(len(self.store.months(self.store.slug())), 1)  # month file landed
        self.assertEqual(self.store.profile()["months"], {})  # summary did not
        res = self.process(key)
        self.assertEqual((res["status"], res["added"], res["duplicates"], res["repaired"]), ("done", 0, 2, 2))
        self.assertEqual(sum(len(v) for v in self.store.profile()["months"].values()), 2)
        self.assertEqual(res["total"], 2)
        self.assertEqual([p["runs"] for p in self.store.index()], [2])
        self.assertEqual(sorted(e["t"] for e in self.store.json(handler.seeds_key(self.store.slug()))["runs"]),
                         [1700000001, 1700000002])
        self.assertEqual(self.stats()["allRuns"], 2)
        # a third delivery changes nothing and counts nothing twice
        again = self.process(key)
        self.assertNotIn("repaired", again)
        self.assertEqual(self.stats()["allRuns"], 2)


class CrashRepairRaceTests(Uploads, unittest.TestCase):
    def crashed(self):
        key = self.authorize()["fields"]["key"]
        self.store.put(key, body_of(minimal_run(1700000001), minimal_run(1700000002)), {}, None)
        with patch.object(handler, "tally", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.process(key)
        return key

    def test_a_missing_profile_summary_is_created_with_the_stored_runs(self):
        key = self.crashed()
        self.store.delete(handler.blob_key(self.store.slug()))  # first upload: no summary at all
        res = self.process(key)
        self.assertEqual((res["added"], res["repaired"], res["total"]), (0, 2, 2))
        self.assertEqual(self.stats()["allRuns"], 2)
        self.assertEqual(len(self.store.runs()), 2)

    def test_the_run_is_counted_once_when_another_invocation_publishes_it_first(self):
        key = self.crashed()
        slug = self.store.slug()
        bkey = handler.blob_key(slug)
        store = self.store
        real_put, state = store.put, {"raced": False}

        def racing_put(k, data, metadata, if_match):
            if k == bkey and not state["raced"]:
                state["raced"] = True
                other = handler._unpack(store.get(bkey)[0])
                other["months"] = {m: [1700000001, 1700000002] for m in {handler.month_of(1700000001)}}
                real_put(bkey, handler._pack(other), {}, store.get(bkey)[2])
            return real_put(k, data, metadata, if_match)
        store.put = racing_put
        res = self.process(key)
        self.assertTrue(state["raced"])
        self.assertEqual(res["total"], 2)
        self.assertNotIn("repaired", res)
        counted = self.stats()["allRuns"] if handler.STATS_KEY in store.objects else 0
        self.assertEqual(counted, 0)  # the invocation that published them counts them, not this one


class SeedsUnchangedTests(unittest.TestCase):
    def test_no_put_when_the_merge_adds_nothing(self):
        store = MemStore()
        entry = {"t": 1700000001, "seed": "abc"}
        handler._update_seeds(store, "mrbean", [entry])
        self.assertEqual(store.puts, 1)
        handler._update_seeds(store, "mrbean", [entry])
        self.assertEqual(store.puts, 1)
        handler._update_seeds(store, "mrbean", [{"t": 1700000002, "seed": "def"}])
        self.assertEqual(store.puts, 2)
        handler._update_seeds(store, "mrbean", [{**entry, "seed": "changed"}])  # a replaced run still writes
        self.assertEqual(store.puts, 3)


class DigestListingTests(unittest.TestCase):
    def test_results_outside_the_day_are_never_fetched(self):
        store = CountingStore()
        store.clock = NOW - 5 * 86400
        store.put(handler.result_key("old" * 6), handler._pack({"status": "done", "slug": "x"}), {}, None)
        store.clock = NOW
        store.put(handler.result_key("new" * 6), handler._pack({"status": "failed", "error": "bad_body"}), {}, None)
        store.gets.clear()
        handler.build_digest(store, NOW + 3600)
        self.assertEqual([k for k in store.gets if k.startswith("users/_uploads/")],
                         [handler.result_key("new" * 6)])


class RestartsStayPrivateEndToEnd(Uploads, unittest.TestCase):
    """The rule, through the entry point the mod's upload takes: fight attempts the player
    quit and replayed are kept in the private log and change nothing public. Each case uploads a
    run whose log has the retry and the same run with a log that never had one, into two stores,
    and the public month, the records and the showcase's peaks must be the same."""

    TS = 1700000001
    KEYS = ("restart", "attempt", "withheld", "left_turn", "left_hp")  # "abandoned" is also the game's own end.abandoned

    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(REPO / "tools" / "power_curve"))
        import test_derive_telemetry
        self.t = test_derive_telemetry

    def death(self, q, f):
        t = self.t
        return [{**t.ev(q, "hit", by="E0", t="P", total=99, blk=0, unb=99, ovk=0), "f": f},
                {**t.ev(q + 1, "hp", c="P", d=-80, hp=0), "f": f}, {**t.ev(q + 2, "die", c="P", stop=False), "f": f}]

    def run_doc(self, floors, *, win=True, multiplayer=False):
        nodes = [{"map_point_type": "monster", "rooms": [{"model_id": "ENCOUNTER.X", "turns_taken": 1}]}
                 for _ in range(floors)] + [{}, {}]
        extra = {"win": win, "map_point_history": [nodes]}
        if multiplayer:
            base = multiplayer_run(self.TS)
            extra["players"] = base["players"]
            for node in nodes[:floors]:
                node["player_stats"] = [{"player_id": p["id"], "current_hp": 70, "max_hp": 80, "damage_taken": 10}
                                        for p in base["players"]]
        return minimal_run(self.TS, **extra)

    def upload(self, events, **kw):
        """A fresh store with this run ingested: (store, month json, private log)."""
        self.store = MemStore()
        floors = kw.pop("floors", 1)
        self.ingest(body_of({**self.run_doc(floors, **kw), "telemetry": {"v": 3, "log": events}}))
        month = self.store.json(handler.month_key("mrbean", handler.month_of(self.TS)))
        return self.store, month, self.store.json(handler.telemetry_key(STEAM_ID, self.TS))

    def assertSamePublic(self, retried, clean, **kw):
        a_store, a_month, a_private = self.upload(retried, **kw)
        b_store, b_month, b_private = self.upload(clean, **kw)
        self.assertEqual(a_month, b_month)
        self.assertTrue(a_month["runs"][0].get("measured"), "the fixture must publish a row to compare")
        for key in self.KEYS:
            self.assertNotIn(f'"{key}"', json.dumps(a_month))
        import showcase
        slot = 1 if kw.get("multiplayer") else None
        self.assertEqual(showcase.turn_peaks(a_private, slot), showcase.turn_peaks(b_private, slot))
        # The private log keeps every attempt, restarts included; the clean one has none to keep.
        self.assertEqual(len(a_private["log"]), len(retried))
        self.assertGreater(len(a_private["log"]), len(b_private["log"]))
        return a_month

    def test_a_retried_fight_makes_the_month_of_a_run_that_never_retried(self):
        t = self.t
        retried = (t.attempt(0, 0, finish=False) + [t.restart(100, 0, 1)]
                   + t.attempt(101, 1, number=2, finish=False) + [t.restart(200, 1, 2)] + t.attempt(201, 2, number=3))
        month = self.assertSamePublic(retried, t.attempt(201, 0))
        self.assertEqual(month["runs"][0]["records"]["events"], len(t.attempt(201, 0)))

    def test_the_published_records_name_the_fight_as_if_no_retry_happened(self):
        t = self.t
        first = t.attempt(0, 0, hp1=70)
        retried = first + t.attempt(100, 1, finish=False) + [t.restart(200, 1, 1)] + t.attempt(201, 2, number=2)
        clean = first + t.attempt(201, 1)
        month = self.assertSamePublic(retried, clean, floors=2)
        rec = month["runs"][0]["records"]
        fights = {rec[k]["fight"] for k in ("damageInTurn", "blockInTurn") if rec.get(k)}
        self.assertTrue(fights <= {0, 1}, fights)

    def test_a_cut_attempt_carrying_the_only_marker_still_keeps_the_earlier_attempt_private(self):
        t = self.t
        big = {**t.ev(50, "hit", by="P", t="E0", total=1000, ovk=0, card="STRIKE"), "q": 50}
        log = (t.attempt(0, 0, finish=False) + [big]
               + t.attempt(100, 1, number=2, finish=False) + [t.restart(150, 0, 1)]
               + t.attempt(200, 2, enc="ENCOUNTER.Z"))
        _, month, _ = self.upload(log, floors=3)
        self.assertNotEqual(((month["runs"][0].get("records") or {}).get("largestHit") or {}).get("n"), 1000)
        import records
        self.assertNotEqual(((records.records({"v": 3, "log": log}, 0) or {}).get("largestHit") or {}).get("n"), 1000)

    def test_a_busy_private_log_leaves_public_state_untouched_and_a_retry_publishes(self):
        t = self.t
        self.store = MemStore()
        self.ingest_error = None
        orig = self.store.put
        busy = {"on": True}

        def put(key, data, metadata, if_match):
            if busy["on"] and "telemetry" in key:
                raise handler.StoreConflict()
            return orig(key, data, metadata, if_match)
        self.store.put = put
        body = body_of({**self.run_doc(1), "telemetry": {"v": 3, "log": t.attempt(101, 0)}})
        with self.assertRaises(handler.IngestError) as caught:
            self.ingest(body)
        self.assertEqual(caught.exception.status, 503)
        month_key = handler.month_key("mrbean", handler.month_of(self.TS))
        self.assertIsNone(self.store.get(month_key))
        busy["on"] = False
        result = self.process(self.last_key)
        self.assertEqual(result["added"], 1)
        self.assertIn(handler.month_of(self.TS), self.store.json(handler.blob_key("mrbean"))["months"])
        self.assertIsNotNone(self.store.get(month_key))

    def test_a_completed_attempt_replayed_to_a_death_without_a_marker(self):
        t = self.t
        retried = t.attempt(0, 0, hp1=50) + t.attempt(100, 1, number=2, finish=False) + self.death(150, 1)
        clean = t.attempt(100, 0, finish=False) + self.death(150, 0)
        self.assertSamePublic(retried, clean, win=False)

    def test_a_late_marker_for_the_first_attempt_never_marks_the_final_death(self):
        t = self.t
        retried = (t.attempt(0, 0, hp1=50) + t.attempt(100, 1, number=2, finish=False) + self.death(150, 1)
                   + [t.restart(300, 0, 1)])
        clean = t.attempt(100, 0, finish=False) + self.death(150, 0)
        self.assertSamePublic(retried, clean, win=False)

    def test_a_fight_the_mod_never_marked_is_cut_from_the_public_and_kept_in_the_private_log(self):
        t = self.t
        retried = t.attempt(0, 0, finish=False) + t.attempt(100, 1)
        clean = t.attempt(100, 1)  # what gamma published for it: the raw fight index is not changed here
        _, a_month, a_private = self.upload(retried)
        _, b_month, _ = self.upload(clean)
        self.assertEqual(a_month, b_month)
        self.assertEqual(len(a_private["log"]), len(retried))  # nothing is dropped from the private copy

    def test_multiplayer_and_support_flags_of_an_abandoned_attempt_add_nothing(self):
        t = self.t
        abandoned = t.attempt(0, 0, finish=False)
        abandoned[0]["a"]["support"] = 1
        abandoned.append({"q": 90, "f": 0, "t": 1, "k": "action0", "a": {"sourceSlot": 1}})
        abandoned.append({"q": 91, "f": 0, "t": 1, "k": "energy+", "a": {"sourceSlot": 0, "targetSlot": 1, "n": 4}})
        retried = abandoned + [t.restart(100, 0, 1)] + t.attempt(101, 1, number=2)
        self.assertSamePublic(retried, t.attempt(101, 0), multiplayer=True)

    def test_a_retry_after_an_interrupted_upload_still_writes_the_private_log(self):
        t = self.t
        events = t.attempt(0, 0, finish=False) + [t.restart(100, 0, 1)] + t.attempt(101, 1, number=2)
        store = MemStore()
        body = body_of({**self.run_doc(1), "telemetry": {"v": 3, "log": events}})
        key = handler.telemetry_key(STEAM_ID, self.TS)
        real_put = store.put

        def failing_put(k, data, metadata, if_match):
            if k == key and not getattr(store, "failed", False):
                store.failed = True
                raise handler.IngestError(503, "busy", "interrupted")
            return real_put(k, data, metadata, if_match)

        self.store = store
        with patch.object(store, "put", side_effect=failing_put):
            auth = self.authorize()
            store.put(auth["fields"]["key"], body, {}, None)
            with self.assertRaises(handler.IngestError):
                self.process(auth["fields"]["key"])
        self.assertIsNone(store.get(key))
        # The private log goes first: nothing public was written, so the retry publishes normally.
        self.assertIsNone(store.get(handler.month_key("mrbean", handler.month_of(self.TS))))
        self.process(auth["fields"]["key"])
        self.assertEqual(len(store.json(key)["log"]), len(events))
        self.assertIsNotNone(store.get(handler.month_key("mrbean", handler.month_of(self.TS))))

    def test_a_partial_reupload_never_shortens_the_private_log(self):
        t = self.t
        events = t.attempt(0, 0, finish=False) + [t.restart(100, 0, 1)] + t.attempt(101, 1, number=2)
        self.store = MemStore()
        run = self.run_doc(1)
        self.ingest(body_of({**run, "telemetry": {"v": 3, "log": events}}))
        self.ingest(body_of({**run, "telemetry": {"v": 3, "log": events[:20]}}), now=NOW + 120)
        self.assertEqual(len(self.store.json(handler.telemetry_key(STEAM_ID, self.TS))["log"]), len(events))
        self.ingest(body_of({**run, "telemetry": {"v": 3, "log": events + t.attempt(300, 2, number=3)}}), now=NOW + 240)
        self.assertGreater(len(self.store.json(handler.telemetry_key(STEAM_ID, self.TS))["log"]), len(events))

    def stale_month(self, mutate):
        """Rewrite the stored month the way an older reading left it."""
        key = handler.month_key("mrbean", handler.month_of(self.TS))
        got = self.store.get(key)
        doc = handler._unpack(got[0])
        for r in doc["runs"]:
            mutate(r)
        self.store.put(key, handler._pack(doc), {}, got[2])

    def stored_run(self):
        return self.store.runs()[0]

    def test_the_backfill_replaces_numbers_and_records_an_older_reading_published(self):
        import rebuild_profiles
        t = self.t
        retried = t.attempt(0, 0, finish=False) + [t.restart(100, 0, 1)] + t.attempt(101, 1, number=2)
        _, clean_month, _ = self.upload(t.attempt(101, 0))
        want = clean_month["runs"][0]
        self.upload(retried)

        def contaminate(r):
            r["measured"] = [{"floor": 1, "draw": 99, "taken": 999}]
            r["records"] = {"damageInTurn": {"n": 999, "fight": 0, "turn": 1, "enc": "X"}}
        self.stale_month(contaminate)
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(done["added"], 1)
        got = self.stored_run()
        self.assertEqual((got["measured"], got["records"]), (want["measured"], want["records"]))

    def test_the_backfill_clears_what_the_corrected_reading_no_longer_finds(self):
        import rebuild_profiles
        t = self.t
        # Only an abandoned attempt, then a quit with no retry: nothing in it may be public.
        self.upload(t.attempt(0, 0, finish=False) + [t.restart(100, 0, 1)])
        self.assertNotIn("measured", self.stored_run())
        self.stale_month(lambda r: r.update(measured=[{"floor": 1, "draw": 9, "taken": 5}],
                                            records={"damageInTurn": {"n": 50, "fight": 0, "turn": 1, "enc": "X"}}))
        dry = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", dry_run=True, redo=True)
        self.assertEqual((dry["added"], dry["cleared"]), (1, 1))
        self.assertIn("measured", self.stored_run())  # a dry run writes nothing
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual((done["added"], done["cleared"], done["unreadable"]), (1, 1, 1))
        got = self.stored_run()
        self.assertNotIn("measured", got)
        self.assertNotIn("records", got)
        again = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(again["added"], 0)

    def test_the_backfill_leaves_a_run_with_an_older_summary_log_alone(self):
        import rebuild_profiles
        self.store = MemStore()
        self.ingest(body_of({**self.run_doc(1), "telemetry": TelemetryTests.TELEMETRY}))
        self.stale_month(lambda r: r.update(measured=[{"floor": 1}]))
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual((done["runs"], done["added"]), (0, 0))
        self.assertEqual(self.stored_run()["measured"], [{"floor": 1}])

    def test_a_log_that_raises_keeps_what_the_run_published_and_is_counted(self):
        import rebuild_profiles
        t = self.t
        self.upload(t.attempt(101, 0))
        self.stale_month(lambda r: r.update(measured=[{"floor": 1, "draw": 9}]))
        with patch.object(handler.measured, "measured", side_effect=ValueError("boom")):
            done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual((done["errors"], done["added"], done["cleared"]), (1, 0, 0))
        self.assertEqual(self.stored_run()["measured"], [{"floor": 1, "draw": 9}])

    def test_a_month_that_keeps_losing_to_uploads_is_counted_not_hidden(self):
        import rebuild_profiles
        t = self.t
        self.upload(t.attempt(101, 0))
        self.stale_month(lambda r: r.update(measured=[{"floor": 1, "draw": 9}]))
        orig = self.store.put

        def busy(key, data, metadata, if_match):
            if "/2" in key and key.startswith("users/"):
                raise handler.StoreConflict()
            return orig(key, data, metadata, if_match)
        self.store.put = busy
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(done["exhausted"], 1)

    def add_run_without_a_log(self):
        key = handler.month_key("mrbean", handler.month_of(self.TS))
        got = self.store.get(key)
        doc = handler._unpack(got[0])
        doc["runs"].append({**doc["runs"][0], "ts": self.TS + 1})
        self.store.put(key, handler._pack(doc), {}, got[2])

    def test_a_run_with_no_log_is_never_asked_for(self):
        import rebuild_profiles
        self.upload(self.t.attempt(101, 0))
        self.add_run_without_a_log()
        asked = []
        orig = self.store.get
        self.store.get = lambda k: (asked.append(k), orig(k))[1]
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(done["runs"], 1)
        self.assertEqual([k for k in asked if k.startswith("telemetry/")],
                         [handler.telemetry_key(STEAM_ID, self.TS)])

    def test_a_mix_of_runs_with_and_without_a_log_gives_the_same_summary(self):
        import rebuild_profiles
        self.upload(self.t.attempt(101, 0))
        self.stale_month(lambda r: r.update(measured=[{"floor": 1, "draw": 9}]))
        self.add_run_without_a_log()
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(done, {"runs": 1, "added": 1, "unreadable": 0, "cleared": 0, "errors": 0, "exhausted": 0,
                                "restored": 0, "kept": 0, "keptRuns": {}})
        by_ts = {r["ts"]: r for r in self.store.runs()}
        self.assertNotEqual(by_ts[self.TS]["measured"], [{"floor": 1, "draw": 9}])
        self.assertEqual(by_ts[self.TS + 1]["measured"], [{"floor": 1, "draw": 9}])  # no log: left alone, never cleared

    def test_a_profile_with_no_logs_reads_no_month(self):
        import rebuild_profiles
        self.upload(self.t.attempt(101, 0))
        for k in [k for k in self.store.objects if k.startswith("telemetry/")]:
            del self.store.objects[k]
        asked = []
        orig = self.store.get
        self.store.get = lambda k: (asked.append(k), orig(k))[1]
        done = rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)
        self.assertEqual(done, {"runs": 0, "added": 0, "unreadable": 0, "cleared": 0, "errors": 0, "exhausted": 0,
                                "restored": 0, "kept": 0, "keptRuns": {}})
        self.assertEqual(asked, [handler.blob_key("mrbean")])

    def test_a_listing_that_fails_raises_instead_of_meaning_no_logs(self):
        import rebuild_profiles
        self.upload(self.t.attempt(101, 0))
        self.store.list = MagicMock(side_effect=OSError("denied"))
        with self.assertRaises(OSError):
            rebuild_profiles.rederive_measured(self.store, STEAM_ID, "mrbean", redo=True)


# ---------------------------------------------------------------------------
# The digest's Health section (health.py)
# ---------------------------------------------------------------------------

class FakeLogs:
    """A CloudWatch Logs client: each group's events, served `page` at a time with a next token."""
    def __init__(self, groups, page=2, broken=()):
        self.groups, self.page, self.broken, self.calls = groups, page, set(broken), []

    def filter_log_events(self, **kw):
        self.calls.append(kw)
        if kw["logGroupName"] in self.broken:
            raise RuntimeError("AccessDenied")
        events = self.groups[kw["logGroupName"]]
        start = int(kw.get("nextToken", 0))
        chunk = events[start:start + self.page]
        out = {"events": [{"message": m} for m in chunk]}
        if start + self.page < len(events):
            out["nextToken"] = str(start + self.page)
        return out


def failed_line(key, **extra):
    return json.dumps({key: "ValueError", "detail": "x", **extra})


class QuietFailureTests(unittest.TestCase):
    def test_only_failed_and_warning_keys_of_json_lines_count(self):
        keys = health.failure_keys
        self.assertEqual(keys(failed_line("index_update_failed", steamId="76561198000000001")), ["index_update_failed"])
        self.assertEqual(keys(json.dumps({"warning": "slow"}) + "\n"), ["warning"])
        self.assertEqual(keys(json.dumps({"failed": "raw/x", "error": "t"})), [])  # failure_handler's own line
        self.assertEqual(keys(json.dumps({"added": 1, "nested": {"x_failed": 1}})), [])
        self.assertEqual(keys("START RequestId: abc"), [])
        self.assertEqual(keys("{not json"), [])
        self.assertEqual(keys("[1, 2]"), [])

    def test_counts_are_grouped_by_name_across_groups_and_pages(self):
        logs = FakeLogs({"/a": [failed_line("stats_update_failed"), "START x", failed_line("stats_update_failed"),
                                failed_line("analytics_failed"), json.dumps({"warning": "w"})],
                         "/b": [failed_line("stats_update_failed")]}, page=2)
        [r] = health.quiet_failures(logs, [("Ingest", "/a"), ("Mod", "/b")], NOW)
        self.assertTrue(r["flag"])
        self.assertEqual(r["text"], "check this - stats_update_failed x3 (Ingest/Mod), analytics_failed x1 (Ingest), "
                                    "warning x1 (Ingest)")
        self.assertEqual(len([c for c in logs.calls if c["logGroupName"] == "/a"]), 3)  # paginated
        self.assertEqual(logs.calls[0]["endTime"] - logs.calls[0]["startTime"], 24 * 3600 * 1000)

    def test_nothing_failed_is_a_plain_unflagged_line(self):
        logs = FakeLogs({"/a": ["START x", "END x"]})
        self.assertEqual(health.quiet_failures(logs, [("Ingest", "/a")], NOW),
                         [health.row("Failed quietly", "none in the last 24 hours")])

    def test_an_unreadable_group_is_named_and_the_others_still_count(self):
        logs = FakeLogs({"/a": [failed_line("views_failed")], "/b": []}, broken=["/b"])
        rows = health.quiet_failures(logs, [("Ingest", "/a"), ("Mod", "/b")], NOW)
        self.assertEqual([r["flag"] for r in rows], [True, True])
        self.assertIn("views_failed x1", rows[0]["text"])
        self.assertIn("Mod logs could not be read (RuntimeError)", rows[1]["text"])

    def test_a_page_cap_or_time_budget_is_said_not_hidden(self):
        logs = FakeLogs({"/a": [failed_line("x_failed")] * 10}, page=1)
        rows = health.quiet_failures(logs, [("Ingest", "/a")], NOW, pages=3)
        self.assertIn("x_failed x3", rows[0]["text"])
        self.assertIn("Ingest logs only partly read", rows[1]["text"])
        ticks = iter([0, 0, 100, 100, 100])
        rows = health.quiet_failures(FakeLogs({"/a": [failed_line("x_failed")] * 10}, page=1),
                                     [("Ingest", "/a")], NOW, budget_s=5, clock=lambda: next(ticks))
        self.assertTrue(any("only partly read" in r["text"] for r in rows))

    def test_group_spec_parses_labels_and_names(self):
        self.assertEqual(health.parse_groups("Ingest=/aws/lambda/a-b,Mod=/aws/lambda/c,,bad"),
                         [("Ingest", "/aws/lambda/a-b"), ("Mod", "/aws/lambda/c")])
        self.assertEqual(health.parse_groups(""), [])


class NightlyJobRowTests(unittest.TestCase):
    STALE = " If it runs out, home page and Hall of Fame numbers go stale."

    def rows(self, *lines):
        logs = FakeLogs({"/b": [l if isinstance(l, str) else json.dumps(l) for l in lines]})
        return health.quiet_failures(logs, [("Benchmark", "/b")], NOW)

    def nightly(self, *lines):
        quiet, *rest = self.rows(*lines)
        self.assertEqual(quiet, health.row("Failed quietly", "none in the last 24 hours"))
        return rest

    def expect(self, *texts):
        return [health.row("Nightly stats job", f"check this - {t}.{self.STALE}", True) for t in texts]

    def publish(self, took, has=450):
        return {"benchmark_time_high_failed": "publish", "publish_s": took, "reserve_s": has, "resume": 0}

    def resumes(self, n):
        return {"benchmark_time_high_failed": "resumes", "resume": n}

    def memory(self, peak, limit=3008):
        return {"benchmark_memory_high_failed": "uploads read", "peak_mb": peak, "limit_mb": limit, "resume": 0}

    def test_the_last_step_row_shows_the_longest_time(self):
        self.assertEqual(self.nightly(self.publish(280), self.publish(312.4), self.publish(290)),
                         self.expect("its last step took 5.2 of the 7.5 minutes it has"))

    def test_the_restart_row_shows_the_most_restarts(self):
        self.assertEqual(self.nightly(self.resumes(4), self.resumes(5), self.resumes(4)),
                         self.expect("it had to restart itself 5 of the 8 times it can"))
        import benchmark
        self.assertEqual(health.NIGHTLY_MAX_RESUMES, benchmark.MAX_RESUMES)

    def test_the_memory_row_shows_the_highest_peak(self):
        self.assertEqual(self.nightly(self.memory(2290), self.memory(2300), self.memory(2299)),
                         self.expect("it used 2,300 of its 3,008 MB of memory"))

    def test_all_three_and_other_failures_stay_apart(self):
        quiet, *rest = self.rows(self.publish(312), self.resumes(4), self.memory(2300), failed_line("views_failed"),
                                 {"benchmark_time_report_failed": "OSError"})
        self.assertEqual(quiet["text"], "check this - benchmark_time_report_failed x1 (Benchmark), "
                                        "views_failed x1 (Benchmark)")
        self.assertEqual(len(rest), 3)

    def test_no_warning_means_no_row(self):
        self.assertEqual(self.nightly("START x", {"benchmark_publish_s": 400, "resume": 7},
                                      {"benchmark_memory": "uploads read", "peak_mb": 2900, "resume": 0}), [])

    def test_a_missing_or_malformed_figure_gives_a_row_without_numbers(self):
        for bad in (None, "312", True, -1, 0, float("nan"), float("inf"), 10 ** 400, [1]):
            with self.subTest(bad=bad):
                self.assertEqual(
                    self.nightly(self.publish(bad), self.resumes(bad), self.memory(bad)),
                    self.expect("its last step is close to running out of time",
                                "it is close to the most times it can restart itself",
                                "it is close to running out of memory"))
        self.assertEqual(self.nightly(self.publish(312, 0), self.memory(2300, None)),
                         self.expect("its last step is close to running out of time",
                                     "it is close to running out of memory"))
        for line in ({"benchmark_time_high_failed": "publish"}, {"benchmark_memory_high_failed": None}):
            self.assertEqual(len(self.nightly(line)), 1)
        for value in ("odd", None, ["publish"], {}):
            self.assertEqual(self.nightly({"benchmark_time_high_failed": value}),
                             self.expect("it is close to running out of time"))

    def test_a_usable_line_wins_over_a_malformed_one(self):
        self.assertEqual(self.nightly(self.publish("x"), self.publish(312)),
                         self.expect("its last step took 5.2 of the 7.5 minutes it has"))


class BudgetHealthTests(unittest.TestCase):
    ACCOUNT = "111111111111"

    def check_budget(self, actual, forecast=None, limit="3"):
        client = MagicMock()
        spend = {}
        if actual is not None:
            spend["ActualSpend"] = {"Amount": actual}
        if forecast is not None:
            spend["ForecastedSpend"] = {"Amount": forecast}
        client.describe_budget.return_value = {"Budget": {"BudgetLimit": {"Amount": limit}, "CalculatedSpend": spend}}
        [result] = health.budget_rows(self.ACCOUNT, "prod-kill-switch", client, sleep=lambda s: None)
        client.describe_budget.assert_called_once_with(AccountId=self.ACCOUNT, BudgetName="prod-kill-switch")
        return result

    def test_text_and_thresholds(self):
        self.assertEqual(self.check_budget("0.99", "1.58"),
                         health.row("Kill-switch budget", "$0.99 of $3.00 (33%), forecast $1.58 (figures lag by up to a day)"))
        self.assertFalse(self.check_budget("2.09", "2.39")["flag"])  # just under 70% and 80%
        self.assertTrue(self.check_budget("2.10", "2.39")["flag"])   # actual at exactly 70%
        self.assertFalse(self.check_budget("1", "2.37")["flag"])     # forecast at 79%
        self.assertTrue(self.check_budget("1", "2.40")["flag"])      # forecast at exactly 80%
        self.assertTrue(self.check_budget("1", "2.43")["flag"])      # forecast at 81%
        self.assertTrue(self.check_budget("1", "3")["flag"])         # forecast at 100%
        self.assertTrue(self.check_budget("1", "3.50")["flag"])      # forecast over the limit

    def test_the_flagged_text_is_short(self):
        self.assertEqual(self.check_budget("2.57", "2.21")["text"],
                         "check this - $2.57 of $3.00 (86%). At $3.00 uploads stop on prod. "
                         "Undo steps: docs/architecture.md.")
        self.assertEqual(self.check_budget("2.57")["text"], self.check_budget("2.57", "2.21")["text"])
        self.assertEqual(self.check_budget("1", "2.43")["text"],
                         "check this - $1.00 of $3.00 (33%), forecast $2.43. At $3.00 uploads stop on prod. "
                         "Undo steps: docs/architecture.md.")

    def test_a_forecast_below_the_actual_spend_is_left_out(self):
        self.assertEqual(self.check_budget("0.99", "0.98")["text"], "$0.99 of $3.00 (33%) (figures lag by up to a day)")
        self.assertEqual(self.check_budget("0.99", "0.99")["text"],
                         "$0.99 of $3.00 (33%), forecast $0.99 (figures lag by up to a day)")

    def test_no_forecast_is_shown_and_does_not_flag(self):
        self.assertEqual(self.check_budget("0.99"), health.row("Kill-switch budget", "$0.99 of $3.00 (33%), no forecast yet (figures lag by up to a day)"))
        self.assertTrue(self.check_budget("2.10")["flag"])

    def test_missing_actual_and_bad_limit_are_flagged_separately(self):
        missing = self.check_budget(None, "1")
        self.assertTrue(missing["flag"])
        self.assertIn("no actual spend", missing["text"])
        for limit in ("0", "nope", "-1"):
            bad = self.check_budget("1", None, limit)
            self.assertTrue(bad["flag"])
            self.assertIn("limit", bad["text"])

    def test_api_error_retries_a_bounded_number_of_times_then_flags(self):
        client = MagicMock()
        client.describe_budget.side_effect = PermissionError()
        [result] = health.budget_rows(self.ACCOUNT, "b", client, tries=3, sleep=lambda s: None)
        self.assertEqual(client.describe_budget.call_count, 3)
        self.assertTrue(result["flag"])
        self.assertIn("PermissionError", result["text"])

    def test_one_failed_try_then_success(self):
        client = MagicMock()
        client.describe_budget.side_effect = [TimeoutError(), {"Budget": {
            "BudgetLimit": {"Amount": "3"}, "CalculatedSpend": {"ActualSpend": {"Amount": "0.5"}}}}]
        [result] = health.budget_rows(self.ACCOUNT, "b", client, sleep=lambda s: None)
        self.assertFalse(result["flag"])

    def test_unknown_account_is_flagged(self):
        [result] = health.budget_rows("", "b", MagicMock())
        self.assertTrue(result["flag"])


class ModLogHealthTests(Uploads, unittest.TestCase):
    def mod_run(self, ts, version="0.0.19", **log):
        extra = {"slay_my_stats_mod": {"version": version}}
        if log:
            extra["slay_my_stats_mod"]["logHealth"] = {"v": 1, **log}
        return minimal_run(ts, **extra)

    def stored_result(self):
        [key] = self.store.list("users/_uploads/")
        return handler._unpack(self.store.get(key)[0])

    def test_an_upload_tallies_its_mod_runs_by_version(self):
        self.ingest(body_of(
            self.mod_run(1700000001),
            self.mod_run(1700000002, recorderFatal="boom"),
            self.mod_run(1700000003, hookFailures={"OnCombat": {"n": 2}}, truncated=True),
            self.mod_run(1700000004, version="0.0.20", incompleteFights=[0]),
            minimal_run(1700000005)))  # not from the mod: not counted
        self.assertEqual(self.stored_result()["logHealth"], {
            "0.0.19": {"runs": 3, "logHealth": 2, "hookFailures": 1, "recorderFatal": 1, "truncated": 1, "cut": 0},
            "0.0.20": {"runs": 1, "logHealth": 1, "hookFailures": 0, "recorderFatal": 0, "truncated": 0, "cut": 0}})

    def test_a_cut_off_log_is_counted(self):
        parsed = {"logHealth": {"v": 1}, "logCut": {"0": "err"}}
        self.assertEqual(health.run_flags(parsed)["cut"], 1)
        self.assertEqual(health.run_flags({})["cut"], 0)
        self.assertEqual(health.run_flags({"logHealth": {"v": 1, "truncated": False}})["truncated"], 0)

    def test_a_copy_sent_again_is_not_counted_twice(self):
        body = body_of(self.mod_run(1700000001, recorderFatal="boom"))
        self.ingest(body)
        self.ingest(body, now=NOW + 120)
        results = [handler._unpack(self.store.get(k)[0]) for k in sorted(self.store.list("users/_uploads/"))]
        self.assertEqual(sorted("logHealth" in r for r in results), [False, True])  # only the first copy added runs

    def test_plain_site_uploads_add_no_key(self):
        self.ingest(body_of(minimal_run(1700000001)))
        self.assertNotIn("logHealth", self.stored_result())

    def test_the_digest_adds_the_days_results_and_old_results_still_work(self):
        self.store.clock = NOW
        self.ingest(body_of(self.mod_run(1700000001, recorderFatal="x"), self.mod_run(1700000002)))
        self.ingest(body_of(minimal_run(1700000009)), now=NOW + 120, name="Mr. Bean!")
        [first] = [k for k in self.store.list("users/_uploads/")][:1]
        old = {"status": "done", "slug": "old", "name": "Old", "added": 1, "total": 1}  # before logHealth existed
        self.store.put(handler.result_key("o" * 16), handler._pack(old), {}, None)
        bad = {"status": "done", "slug": "bad", "added": 0, "logHealth": {"0.0.19": "junk", 7: {}, "0.0.18": {"runs": "x", "cut": True}}}
        self.store.put(handler.result_key("b" * 16), handler._pack(bad), {}, None)
        data = {}
        handler.build_digest(self.store, NOW + 3600, data=data)
        self.assertEqual(data["log_health"]["0.0.19"]["runs"], 2)
        self.assertEqual(data["log_health"]["0.0.19"]["recorderFatal"], 1)
        self.assertEqual(data["log_health"]["0.0.18"]["runs"], 0)

    def test_rows_per_version_flag_over_ten_percent_with_five_runs(self):
        base = dict.fromkeys(health.LOG_FIELDS, 0)
        rows = health.mod_log_rows({
            "0.0.19": {**base, "runs": 10, "cut": 1},                       # exactly 10%: fine
            "0.0.20": {**base, "runs": 10, "cut": 2, "hookFailures": 1},    # 20% cut
            "0.0.21": {**base, "runs": 5, "recorderFatal": 1},              # 20% recorder
            "0.0.22": {**base, "runs": 4, "cut": 4}})                       # too few runs to judge
        by = {r["label"]: r for r in rows}
        self.assertEqual([r["label"] for r in rows], ["Mod 0.0.22 logs", "Mod 0.0.21 logs", "Mod 0.0.20 logs", "Mod 0.0.19 logs"])
        self.assertFalse(by["Mod 0.0.19 logs"]["flag"])
        self.assertTrue(by["Mod 0.0.20 logs"]["flag"])
        self.assertIn("20% of logs cut off", by["Mod 0.0.20 logs"]["text"])
        self.assertIn("2 log cut off, 1 with hook failures", by["Mod 0.0.20 logs"]["text"])
        self.assertTrue(by["Mod 0.0.21 logs"]["flag"])
        self.assertFalse(by["Mod 0.0.22 logs"]["flag"])
        self.assertEqual(health.mod_log_rows({}), [health.row("Mod logs", "no mod runs yesterday")])
        self.assertEqual(health.mod_log_rows(None), [health.row("Mod logs", "no mod runs yesterday")])


class RebuildRecordTests(unittest.TestCase):
    def test_the_record_sums_failures_across_passes_by_code(self):
        summary = {"passes": [{"rebuilt": 40, "failed": [{"slug": "a", "message": "m"}, {"slug": "b", "message": "m"}],
                               "errors": {"would_drop": 1, "invoke_failed": 1}},
                              {"rebuilt": 40, "failed": [{"slug": "a", "message": "m"}], "errors": {"would_drop": 1}}],
                   "stats": {"players": 40}, "elapsedSeconds": 91.5}
        rec = health.rebuild_record(summary, 1_800_000_000.4, False)
        self.assertEqual(rec, {"at": 1_800_000_000, "dryRun": False, "players": 40, "failed": 3,
                               "codes": {"would_drop": 2, "invoke_failed": 1}, "seconds": 91.5, "stats": True})

    def test_rows_say_when_how_many_and_flag_failures(self):
        rec = {"at": 1_800_000_000, "dryRun": False, "players": 40, "failed": 3,
               "codes": {"would_drop": 2, "invoke_failed": 1}, "seconds": 91.5, "stats": True}
        [r] = health.rebuild_rows(rec)
        self.assertTrue(r["flag"])
        self.assertEqual(r["text"], "check this - 15 Jan 2027 08:00 UTC, 40 players, 3 failed (would_drop x2, invoke_failed x1), took 91.5s")
        [r] = health.rebuild_rows({**rec, "failed": 0, "codes": {}, "seconds": 12.0})
        self.assertEqual((r["flag"], r["text"]), (False, "15 Jan 2027 08:00 UTC, 40 players, 0 failed, took 12s"))
        [r] = health.rebuild_rows({**rec, "failed": 0, "codes": {}, "stats": False})
        self.assertIn("site stats not recounted", r["text"])
        [r] = health.rebuild_rows({**rec, "failed": 0, "codes": {}, "statsError": "StoreConflict"})
        self.assertTrue(r["flag"])
        self.assertIn("stats recount failed (StoreConflict)", r["text"])
        self.assertEqual(health.rebuild_rows(None), [health.row("Last profile rebuild", "no rebuild recorded yet")])

    def handler_run(self, passes, event=None, store=None, stats=None):
        store = store or MemStore()
        with patch.object(handler, "known_ids", return_value=frozenset()), \
                patch.object(handler, "_get_store", return_value=store), \
                patch.object(handler, "_rebuild_targets", return_value=["1", "2"]), \
                patch.object(handler, "_rebuild_pass", side_effect=passes), \
                patch.object(handler, "_worker_client"), \
                patch.object(handler, "recount_stats", side_effect=stats or (lambda *a, **k: {"players": 2})), \
                contextlib.redirect_stdout(io.StringIO()):
            return store, handler.rebuild_handler(event or {"all": True}, None)

    def test_a_rebuild_keeps_its_record_in_the_data_store(self):
        ok = {"rebuilt": 2, "failed": [{"slug": "p", "message": "m"}], "errors": {"would_drop": 1}}
        store, out = self.handler_run([ok, {"rebuilt": 2, "failed": []}])
        rec = store.json(health.REBUILD_KEY)
        self.assertEqual((rec["players"], rec["failed"], rec["codes"], rec["stats"]), (2, 1, {"would_drop": 1}, True))
        self.assertEqual(rec["seconds"], out["elapsedSeconds"])

    def test_a_record_that_cannot_be_written_never_fails_the_rebuild(self):
        class Broken(MemStore):
            def put(self, key, data, metadata, if_match):
                raise OSError("denied")
        out = self.handler_run([{"rebuilt": 1, "failed": []}, {"rebuilt": 1, "failed": []}], store=Broken())[1]
        self.assertEqual(out["passes"][0]["rebuilt"], 1)

    def test_a_failed_stats_recount_is_recorded_then_raised(self):
        def boom(*a, **k):
            raise handler.StoreConflict()
        store = MemStore()
        with self.assertRaises(handler.StoreConflict):
            self.handler_run([{"rebuilt": 1, "failed": []}, {"rebuilt": 1, "failed": []}], store=store, stats=boom)
        self.assertEqual(store.json(health.REBUILD_KEY)["statsError"], "StoreConflict")

    def test_a_pass_counts_failures_by_the_workers_error_code(self):
        results = {"1": {"error": "would_drop", "slug": "a", "message": "would remove 2"},
                   "2": {"error": "would_drop", "message": "x"}, "3": {"error": "invoke_failed", "message": "t"},
                   "4": {"error": "no_profile"}, "5": {"slug": "e", "runs": 1}}
        with patch.object(handler, "_worker_client"), \
                patch.object(handler, "_invoke_worker", side_effect=lambda sid, *a, **k: dict(results[sid])), \
                contextlib.redirect_stdout(io.StringIO()):
            out = handler._rebuild_pass(sorted(results), False, 2)
        self.assertEqual(out["errors"], {"would_drop": 2, "invoke_failed": 1})
        self.assertEqual((out["rebuilt"], len(out["failed"])), (1, 3))


class ScheduledJobTests(unittest.TestCase):
    def test_a_digest_record_older_than_30_hours_means_a_missed_day(self):
        [r] = health.digest_missed({"at": NOW - 31 * 3600}, NOW)
        self.assertTrue(r["flag"])
        self.assertIn("yesterday's digest did not run", r["text"])

    def test_a_recent_or_absent_record_shows_nothing(self):
        self.assertEqual(health.digest_missed({"at": NOW - 24 * 3600}, NOW), [])
        self.assertEqual(health.digest_missed({"at": NOW - 30 * 3600}, NOW), [])
        self.assertEqual(health.digest_missed(None, NOW), [])

    def test_the_pick_model_file_is_flagged_when_not_replaced_in_36_hours(self):
        self.assertEqual(health.freshness_rows(NOW - 5 * 3600, NOW), [health.row("Pick model file", "updated 5 h ago")])
        [r] = health.freshness_rows(NOW - 50 * 3600, NOW)
        self.assertTrue(r["flag"])
        self.assertIn("last updated 50 h ago", r["text"])
        self.assertTrue(health.freshness_rows(None, NOW)[0]["flag"])


class HealthDigestTests(Uploads, unittest.TestCase):
    ENV = {"HEALTH_LOG_GROUPS": "Ingest=/a,Mod=/b", "HEALTH_PICKS_FRESHNESS": "1"}

    def setUp(self):
        super().setUp()
        self.store.clock = NOW

    def section(self, logs=None, uploads=None, **env):
        logs = logs or FakeLogs({"/a": [], "/b": []})
        with patch.dict(os.environ, {**self.ENV, **env}):
            return handler.health_section(self.store, NOW, "2026-12-18", uploads or {}, logs_client=logs)

    def test_every_check_runs_and_the_rows_collect(self):
        self.store.objects[health.PICKS_KEY] = (b"x", NOW - 3600, "e", {})
        data = self.section()
        labels = [r["label"] for r in data["rows"]]
        self.assertEqual(labels, ["Failed quietly", "Upload stalls", "Mod logs", "Last profile rebuild", "Pick model file", "Health checks"])
        self.assertEqual(data["flagged"], 0)

    def test_budget_row_comes_first_and_reaches_the_digest(self):
        failure = health.row("Kill-switch budget", "could not read", True)
        with patch.object(health, "budget_rows", return_value=[failure]) as read:
            with patch.dict(os.environ, {**self.ENV, "KILL_SWITCH_BUDGET_NAME": "prod-kill-switch"}):
                data = handler.health_section(self.store, NOW, "2026-12-18", {}, account="111111111111",
                                              logs_client=FakeLogs({"/a": [], "/b": []}))
        read.assert_called_once_with("111111111111", "prod-kill-switch")
        self.assertEqual(data["rows"][0], failure)

    def test_the_account_id_comes_from_the_function_arn(self):
        ctx = MagicMock(invoked_function_arn="arn:aws:lambda:us-west-2:111111111111:function:digest")  # secrets-ok: fake account id
        self.assertEqual(handler._account_id(ctx), "111111111111")
        self.assertEqual(handler._account_id(None), "")

    def test_the_checks_own_s3_requests_are_counted_in_one_line(self):
        data = self.section()
        by = {r["label"]: r for r in data["rows"]}
        # Data store: rebuild record get, digest record get, picks listing = 3.
        self.assertEqual(by["Health checks"], health.row("Health checks", "used 3 S3 requests"))
        self.assertFalse(by["Health checks"]["flag"])

    def test_the_counting_store_counts_every_call_kind_and_passes_results_through(self):
        inner = MemStore()
        c = health.CountingStore(inner)
        c.put("k", b"v", {}, None)
        self.assertEqual(c.get("k")[0], b"v")
        c.etag("k"); c.list("k"); c.list_modified("k"); c.delete("k")
        self.assertEqual(c.requests, 6)
        self.assertEqual(inner.objects, {})
        self.assertEqual(health.requests_row(c, health.CountingStore(inner))["text"], "used 6 S3 requests")

    def test_the_digest_builds_with_no_access_log_bucket_and_never_reads_the_log_store(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ACCESS_LOG_BUCKET", None)
            os.environ.pop("S3_ACCESS_LOG_PREFIX", None)
            with patch.object(handler, "S3Store", side_effect=AssertionError("log store opened")):
                data = self.section()
        self.assertFalse(any(r["label"].startswith("S3 requests") for r in data["rows"]))
        self.assertIn("Health checks", [r["label"] for r in data["rows"]])

    def test_old_s3_day_records_are_left_alone_and_never_shown(self):
        old = "analytics/health/s3-2026-12-17.json.gz"
        self.store.objects[old] = (health._pack({"day": "2026-12-17", "total": 9, "estimate": 2}), NOW, "e", {})
        data = self.section()
        self.assertIn(old, self.store.objects)
        self.assertFalse(any("S3 requests" in r["label"] or "2026-12-17" in r["text"] for r in data["rows"]))

    def test_without_the_environment_the_log_checks_are_left_out(self):
        with patch.dict(os.environ, {}, clear=False):
            for k in self.ENV:
                os.environ.pop(k, None)
            data = handler.health_section(self.store, NOW, "2026-12-18", {})
        self.assertEqual([r["label"] for r in data["rows"]], ["Mod logs", "Last profile rebuild", "Health checks"])

    def test_a_check_that_fails_says_so_and_the_rest_still_run(self):
        logs = FakeLogs({})  # a group the fake doesn't know: KeyError inside
        with patch.object(health, "mod_log_rows", side_effect=ValueError("x")):
            data = self.section(logs=logs)
        by = {r["label"]: r for r in data["rows"]}
        self.assertEqual(by["Mod logs"]["text"], "could not run: ValueError")
        self.assertIn("could not be read (KeyError)", data["rows"][0]["text"])
        self.assertGreaterEqual(data["flagged"], 2)
        self.assertIn("Mod logs could not run: ValueError", health.text_section(data)[1])

    def test_a_missed_digest_and_a_stale_picks_file_flag(self):
        self.store.put(health.DIGEST_KEY, health._pack({"at": NOW - 40 * 3600}), {}, None)
        data = self.section()
        texts = " | ".join(r["text"] for r in data["rows"])
        self.assertIn("yesterday's digest did not run", texts)
        self.assertIn("Pick model file", [r["label"] for r in data["rows"] if r["flag"]])

    def test_the_plain_text_says_all_clear_or_how_many_to_check(self):
        clear = health.summary([health.row("A", "fine")])
        self.assertEqual(health.text_section(clear), ("Health", "All clear."))
        bad = health.summary([health.row("A", "fine"), health.row("B", "check this - 3x", True), health.row("C", "could not run: X", True)])
        self.assertEqual(health.text_section(bad)[1].split("\n"),
                         ["2 to check.", "- B: check this - 3x", "- C could not run: X  <- check this"])

    def test_the_email_carries_the_section_and_notes_flags_in_the_subject(self):
        run = CutoffsDigestTests.run_digest
        with patch.object(handler, "health_section", return_value=health.summary(
                [health.row("Kill-switch budget", "check this - over", True)])):
            subject, text, html = run(self)
        self.assertTrue(subject.endswith(" | health: check this"))
        self.assertIn("\nHealth\n------\n1 to check.\n- Kill-switch budget: check this - over", text)
        self.assertIn("1 to check", html)
        self.assertLess(text.index("Health\n------"), text.index("Site total") + 100)

    def test_a_clear_section_adds_nothing_to_the_subject_and_the_run_is_recorded_after_sending(self):
        run = CutoffsDigestTests.run_digest
        self.store.objects[health.PICKS_KEY] = (b"x", NOW, "e", {})
        with patch.object(handler, "health_section", return_value=health.summary([health.row("Mod logs", "no mod runs yesterday")])):
            subject, text, html = run(self)
        self.assertNotIn("health:", subject)
        self.assertIn("All clear", html)
        self.assertEqual(self.store.json(health.DIGEST_KEY)["at"], int(datetime(2026, 12, 15, 8, 0, tzinfo=CHICAGO).timestamp()))

    def test_a_failure_in_the_whole_section_still_sends_the_email(self):
        run = CutoffsDigestTests.run_digest
        with patch.object(handler, "health_section", side_effect=RuntimeError("x")):
            subject, text, html = run(self)
        self.assertIn("Health could not run: RuntimeError", text)
        self.assertTrue(subject.endswith(" | health: check this"))

    def test_html_rows_mark_the_ones_to_check(self):
        out = digest_html.render({"day": "2026-12-18", "players": [], "held_unnamed": 0, "rejected_unnamed": 0,
                                  "failed": [], "held_ids": [], "rejected_why": [], "added": 0, "total_runs": 0,
                                  "total_players": 0}, [], None, "example.com",
                                 health=health.summary([health.row("A", "fine"), health.row("B", "could not run: X", True)]))
        self.assertIn("1 to check", out)
        self.assertIn("could not run: X", out)
        self.assertIn(">check this</span>", out)


class _Colours(HTMLParser):
    """Every text chunk of an HTML page with the text colour it is drawn in (None: the default)."""
    def __init__(self):
        super().__init__()
        self.open, self.found = [], []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "meta"):
            return
        style = dict(attrs).get("style") or ""
        own = re.search(r"(?:^|;)color:(#[0-9a-fA-F]+)", style)
        self.open.append(own[1] if own else (self.open[-1] if self.open else None))

    def handle_endtag(self, tag):
        self.open.pop()

    def handle_data(self, data):
        self.found.append((data, self.open[-1] if self.open else None))


def colour_of(html: str, text: str):
    """The colour of the first text chunk that is exactly `text`."""
    parser = _Colours()
    parser.feed(html)
    return next(colour for chunk, colour in parser.found if chunk == text)


class HealthHeadingTests(unittest.TestCase):
    def test_all_clear_only_with_no_rows_to_show(self):
        quiet = health.summary([health.row("A", "fine")])
        warned = health.summary([health.row("Upload stalls", "2", warn=True)])
        self.assertEqual(health.text_section(quiet)[1], "All clear.")
        self.assertEqual(health.text_section(warned)[1].split("\n"), ["Nothing urgent.", "- Upload stalls: 2"])
        self.assertNotIn("All clear", digest_html._health(warned))
        self.assertIn("All clear", digest_html._health(quiet))


class WarningColourTests(unittest.TestCase):
    def test_every_line_needing_attention_has_the_one_colour(self):
        up = {"day": "2026-12-30", "added": 1, "total_runs": 1, "total_players": 1, "held_unnamed": 1,
              "rejected_unnamed": 3, "rejected_why": ["modded"], "failed": ["process_failed"], "held_ids": ["CARD.A-B"],
              "players": [{"slug": "a", "name": "a", "added": 1, "uploads": 1, "via": "site", "new": False,
                           "held": 4, "rejected": 2}],
              "card_data_version": "v1", "newest_snapshot": "v1", "newer_builds": [["v2", 1]]}
        rows = health.summary([health.row("Kill-switch budget", "check this - over", True),
                               health.row("Spirenet", "behind", warn=True), health.row("Upload stalls", "none")])
        views_ = {"day": "2026-12-30", "views": 1, "visitors": 1, "loads": 1, "pages": {"/": 1}, "partial": "partial: stopped"}
        html = digest_html.render(up, [], (views_, []), "slay.test", alerts=["ALERT LINE"], health=rows)
        for text in ("ALERT LINE", "Players with no profile yet: 1 run(s), all held.",
                     "Players with no profile yet: 3 runs rejected.", "Rejected because of: modded",
                     "Failed uploads: 1 (process_failed)", "Held: content the game data doesn't have",
                     "Card data NOT current", "These builds have no snapshot (stable v1).", "1 to check",
                     "Kill-switch budget", "check this - over", "Spirenet", "behind", "4", "2",
                     "2026-12-30 partial: stopped"):
            with self.subTest(text=text):
                self.assertEqual(colour_of(html, text), digest_html.WARN)
        self.assertNotEqual(colour_of(html, "Uploads"), digest_html.WARN)
        self.assertNotIn("Upload stalls", html)   # a healthy row is left out
        self.assertNotIn("#a12a2a", html)


class DigestPhoneWidthTests(unittest.TestCase):
    """The email on a 390px phone, where mail apps give no media queries to lean on."""

    def render(self):
        up = {"day": "2026-12-30", "added": 900, "total_runs": 24457, "total_players": 85, "held_unnamed": 0,
              "rejected_unnamed": 3, "rejected_why": [], "failed": [], "held_ids": [], "players": []}
        snap = {"versions": {"v0.0.22": dict.fromkeys(snapshots.CLASSES, 17)}, "cases": [], "casesTotal": 0,
                "trouble": dict.fromkeys(snapshots.TROUBLE, 17)}
        views_ = {"day": "2026-12-30", "views": 94, "visitors": 12, "loads": 404, "pages": {"/u/<player>": 38}}
        return digest_html.render(up, [], (views_, []), "slay.test", snap)

    def test_the_tiles_are_in_two_rows_with_the_note_on_its_own_line(self):
        html = self.render()
        rows = [re.findall(r'<td width="(\d+)%"', row) for row in
                re.findall(r'<table role="presentation" data-tiles[^>]*><tr>(.*?)</tr></table>', html)]
        self.assertEqual(rows, [["33", "33", "33"], ["50", "50"]])
        for note in ("runs · 85 players", "12 visitors"):
            self.assertIn(f">{note}</div>", html)

    def test_nothing_is_wider_than_the_phone(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("no playwright")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.set_content(self.render())
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
                gaps = page.evaluate("""[...document.querySelectorAll('[data-tiles] tr')].flatMap(row => {
                    const boxes = [...row.children].filter((_, i) => i % 2 == 0).map(td => td.getBoundingClientRect());
                    return boxes.slice(1).map((box, i) => Math.round(box.left - boxes[i].right)); })""")
                self.assertEqual(gaps, [8, 8, 8])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
