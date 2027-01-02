"""
tools/rebuild_scope.py -- Decide which profiles a deploy's rebuild has to re-parse.

A rebuild re-reads every stored raw upload of a profile. Most parser bumps and game-data
additions touch only a few of them, so a profile is rebuilt only when it can be affected,
and is rebuilt whenever this module cannot tell. What each profile was last built with is
its "built" stamp in the summary (users/<slug>.json.gz) next to "parser":

    {"parser": 21, "built": {"known": <sha256 of the known-ID table>,
                             "held": [every ID / "BUILD.x" a run was held for], "capped": false}}

The summary is the last thing a rebuild writes for a profile (infra/lambda/ingest/handler.py
rebuild_profile), so a rebuild that stops part-way leaves the old stamp and is rebuilt again.

Rebuild a profile when:
  * it has no complete stamp, or no readable summary          -> "stamp"
  * its parser is older than the target and the steps between (p+1..target) are not all
    declared in PARSER_SCOPES, or one of its raw objects matches a declared scope  -> "parser"
  * the known-ID table changed and the change was not purely additive (anything removed, or an
    added build/event kind that can newly hold runs), or the profile's table is not the one
    this run knows the contents of                           -> "catalog"
  * the change was additive and the profile's held IDs meet the added ones (or its held list
    hit its cap)                                              -> "ids"
  * an ID runs are held off-game for (built["offgame"]) is now in the known-ID or the
    run-ID table                                              -> "ids"
Every other profile is skipped: its stamp is moved to the target (parser, table digest) with
the same conditional write an upload's summary write races with, so a profile that changed
since it was read is rebuilt instead. A profile already at the target is left alone.

HOW TO DECLARE A SCOPE when you bump run.PARSER_VERSION: add an entry for the new version to
PARSER_SCOPES, saying which raw uploads the change can alter. Read the diff of run.py first;
list only what you proved. Every step must be declared (a test enforces it): a scope, or {"all": "<reason>"} when every
profile has to be rebuilt. At runtime an "all" entry and a missing entry both mean every profile.
Also read the diff of infra/lambda/ingest/handler.py: a bump that changes what rebuild_profile
derives (month files, tallies, held logic) is not limited to the raw uploads run.py reads, so it
must not be scoped.
    "handler_unchanged"  True only when you checked that the same bump leaves what the handler
                    derives alone. Missing or False = the step counts as undeclared: everyone.
    "label"         the words the deploy line shows
    "raw_suffix"    only raw objects whose key ends with this (".mod.ndjson.gz": mod uploads);
                    omit for any raw object
    "line_contains" only objects with a run line containing this text; omit for any line
A profile whose raw objects match no declared scope is not re-parsed. A raw object that cannot
be read counts as a match.
"""

import json
from dataclasses import dataclass, field

import handler

# Every parser step from FIRST_DECLARED_STEP up to run.PARSER_VERSION must have an entry here (a test fails
# otherwise): either a scope, or {"all": "<why every profile has to be rebuilt>"}.
FIRST_DECLARED_STEP = 21

PARSER_SCOPES = {
    # 21: the installed game version is read from the run's top-level "installed_game_version", which only
    # mod uploads (.mod.ndjson.gz) carry; a run line without that key parses exactly as at 20.
    # handler.py is untouched in that commit (git diff 3316495^..3316495 -- infra/lambda/ingest/handler.py is empty).
    21: {"label": "mod uploads", "raw_suffix": ".mod.ndjson.gz", "line_contains": "installed_game_version",
         "handler_unchanged": True},
    # 22: runs are never held for their game version any more (handler.unknown_ids, counts_since) and
    # rebuild_profile tags every run's versionStatus, so every profile's derived files can change.
    22: {"all": "the build hold was removed and rebuild_profile changed (versionStatus tags, counts_since), so every profile's derived data can change"},  # beta-info-ok: the reason names the tag, reads nothing
    # 23: a help call with a "src" (the bot-pick log) is kept as "call" and gets "followedCall"; the new help kinds and
    # "bot_health" are kept; only mod uploads whose help log holds a "src" can parse differently.
    # handler.py is untouched (git diff bb9a34a -- infra/lambda/ingest/handler.py is empty).
    23: {"label": "mod uploads with bot picks", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"src\"",
         "handler_unchanged": True},
    # 24: shop calls with a src are judged against every purchase and "card_select" entries are kept and judged; only mod
    # uploads whose help log holds a "src" can parse differently. handler.py is untouched (git diff 798dd98 -- infra/lambda/ingest/handler.py is empty).
    24: {"label": "mod uploads with bot picks", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"src\"",
         "handler_unchanged": True},
    # 25: a merged shop visit's "taken" no longer guesses purchases from the stock shrinking when the run file lists that
    # shop's cards, and a card / grid screen with an empty "taken" gets no "followed" verdict; only mod uploads with a help
    # log can parse differently. handler.py is untouched in this commit.
    25: {"label": "mod uploads with a help log", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"help\"",
         "handler_unchanged": True},
    # 26: a run whose raw help log has an explicit "asked" on a draft entry gets "helpEvery": true; only mod uploads with a help
    # log can parse differently. handler.py is untouched in this commit.
    26: {"label": "mod uploads with a help log", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"asked\"",
         "handler_unchanged": True},
    # 27: a help entry's "clicks" is kept only as a whole number (0 to MAX_HELP_CLICKS). No rebuild needed: new optional
    # field, old runs unchanged (no raw upload before this holds "clicks", so none matches this scope). handler.py is
    # untouched in this commit.
    27: {"label": "mod uploads with suggestion clicks", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"clicks\"",
         "handler_unchanged": True},
    # 28: "slay_my_stats_mod"."logHealth" is kept, sanitized, as the run's "logHealth", and the run's measured rows now skip a
    # fight whose log was cut off (a hook failure, a log that stops mid-fight with later floors played), leaving a "logCut"
    # note. Only a raw line that carries logHealth (mod v0.0.19 and later) parses differently: no older upload holds the key.
    # The log reading itself moved too (DERIVATION_VERSION 4), and that re-derives every stored log's measured rows with
    # rebuild_profiles.py --measured --all, which is what reaches an older mod's cut-off log. handler.py IS touched
    # (_measured_rows passes the run's logHealth and receives logCut; spool_upload stores it), but only for what one run's
    # measured rows derive: the month files, tallies and held logic that rebuild_profile derives are unchanged. handler_unchanged
    # promises exactly that (a profile whose raw lines match no scope may be advanced without re-parsing); the run fields
    # it adds (logHealth, logCut) come from a matched line or from the --measured --all re-read of the stored log.
    28: {"label": "mod uploads with log health", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"logHealth\"",
         "handler_unchanged": True},
    # 29: a shop visit's entries are sorted into rows (each asked entry its own, the others folded into one of them) and
    # judged per row, and entries that must not read as repeats get "apart"; only mod uploads with a shop help entry can
    # parse differently (the raw line is stored as the mod wrote it, compact JSON, so the needle is its "kind":"shop"; a
    # map entry's "shop" key does not match). handler.py is untouched and reads no run "help": the month files, tallies
    # and held logic rebuild_profile derives do not count help screens.
    29: {"label": "mod uploads with a shop", "raw_suffix": ".mod.ndjson.gz", "line_contains": "\"kind\":\"shop\"",
         "handler_unchanged": True},
    # 30: HP entering a floor, choose-a-card picks and the potions and relics held at a fight are read from the run's
    # map history, which every upload type carries.
    30: {"all": "HP entering a floor, choose-a-card picks and the potions and relics held at a fight can change in any run, from any upload type"},
    # 31 was never shipped; it is listed only so the range from 30 has no hole. The next parser change takes 33
    # with its own entry.
    31: {"all": "number 31 was never shipped; listed so the range from 30 has no hole"},
    # 32: records and measured rows are recomputed from the raw uploads' logs.
    32: {"all": "turn records and energy gained per fight are read from every run's mod log, so any profile can change"},
    # 33: undone turns are left out of the per-fight figures and records. Only a run whose mod log holds an undo
    # changes, but telling which needs the log itself, not a line or a file name.
    33: {"all": "undone turns are found by reading each run's mod log, so which profiles change is not known from the uploads"},
    # 34: shop, event and chest rows of relicsOffered are read differently (void and granted rows, more events).
    34: {"all": "shop, event and chest relic rows can change in any run, from any upload type"},
    # 35: shop card rows are read differently (void and reward rows, copies and free cards left out of cardsOffered).
    35: {"all": "shop card rows can change in any run with a shop, from any upload type"},
    # 36: the peak damage in a turn counts pet hits and damage with no dealer, stores what it is made of, and
    # whole-run overkill counts pet overkill (records.py). Only a run with an event log has records, so only an
    # upload with a "telemetry" line parses differently. handler.py is untouched.
    36: {"label": "uploads with a fight log", "line_contains": "\"telemetry\"", "handler_unchanged": True},
    # 37: Concoct's Poison is credited to who played Concoct (fight_hp.owners). Only a log that holds Concoct's power
    # reads differently, and only a multiplayer one can (the card is multiplayer only). handler.py is untouched.
    37: {"label": "uploads with Concoct in a fight log", "line_contains": "POWER.CONCOCT_POWER", "handler_unchanged": True},
    # 38: a floor is read from the finished fight whose turn count is the run file's turns_taken. The pinned
    # reading changed and DERIVATION_VERSION did not, so this rebuild from the raw uploads carries it.
    38: {"all": "which logs hold a second finished fight for one floor is only known by reading each run's mod log; "
               "also a multiplayer shop purchase booked as gold_lost is counted as bought, from any upload type"},
    # 39: what is left on a shelf counts the gold left as held, older multiplayer shops replay with the uploader's
    # ID, a row left "price_unknown" is judged from the whole visit (shop_balance.py), and in a solo run a potion
    # or relic the shop node does not list as bought is given, not bought. A shop visit the mod logged is read
    # from the log (mod uploads only, so "all" already covers it).
    39: {"all": "shop card and relic rows can change in any run with a shop, from any upload type; which logs hold "
               "a second finished fight for a floor is only known by reading them"},
    # 40: a measured row of an unsettled fight keeps only the figures its versions agree on, and a row whose log misses
    # damage drops "arrived" (measured.py). Only a run with an event log has rows, so only an upload with a "telemetry"
    # line parses differently. handler.py changes only what one run's rows derive (logUnsettled).
    40: {"label": "uploads with a fight log", "line_contains": "\"telemetry\"", "handler_unchanged": True},
    # 41: cardsLost entries and teammates' decks keep a card's TinkerTimeType / TinkerTimeRider. Only a run whose
    # line holds that prop parses differently. handler.py is untouched.
    41: {"label": "uploads with a rolled Mad Science", "line_contains": "TinkerTimeType", "handler_unchanged": True},
}

SIDECAR_KEY = "analytics/deploy/profile-rebuild-known-ids.json.gz"


def scopes_between(old: int, target: int, scopes: dict | None = None):
    """The scopes covering parser steps old+1..target: [] when there is nothing to do, None when
    any step is undeclared (every profile)."""
    scopes = PARSER_SCOPES if scopes is None else scopes
    found = []
    for step in range(old + 1, target + 1):
        if step not in scopes or scopes[step].get("handler_unchanged") is not True:
            return None
        found.append(scopes[step])
    return found


def undeclared_steps(current: int, scopes: dict | None = None) -> list[str]:
    """What is wrong with the declarations for steps FIRST_DECLARED_STEP..current (empty when all are declared)."""
    scopes = PARSER_SCOPES if scopes is None else scopes
    problems = []
    for step in range(FIRST_DECLARED_STEP, current + 1):
        entry = scopes.get(step)
        if not isinstance(entry, dict):
            problems.append(f"parser step {step} has no entry in PARSER_SCOPES: declare a scope "
                            f"(with handler_unchanged True) or {{\"all\": \"<reason a full rebuild is needed>\"}}")
        elif "all" in entry:
            if not (isinstance(entry["all"], str) and entry["all"].strip()):
                problems.append(f"parser step {step}: the \"all\" entry needs a non-empty reason")
        elif entry.get("handler_unchanged") is not True:
            problems.append(f"parser step {step}: a scope needs handler_unchanged True (or use {{\"all\": \"<reason>\"}})")
    return problems


def step_all_reason(step: int, scopes: dict | None = None) -> str | None:
    """Why a step rebuilds every profile, or None when it is a usable scope."""
    scopes = PARSER_SCOPES if scopes is None else scopes
    entry = scopes.get(step)
    if not isinstance(entry, dict):
        return "no scope declared"
    if "all" in entry:
        return str(entry["all"])
    if entry.get("handler_unchanged") is not True:
        return "scope lacks handler_unchanged"
    return None


def raw_matches(store, steam_id: str, found: list) -> bool:
    """Whether any raw upload of the player matches any scope (a read or decompress error matches)."""
    keys = [k for k in sorted(store.list(f"raw/{steam_id}/")) if handler.RAW_KEY_RE.match(k)]
    for key in keys:
        wanted = [s for s in found if s.get("raw_suffix") is None or key.endswith(s["raw_suffix"])]
        if not wanted:
            continue
        needles = [s.get("line_contains") for s in wanted]
        if None in needles:
            return True
        try:
            got = store.get(key)
            if got is None:
                continue
            for line in handler.iter_upload_lines(got[0]):
                text = line if isinstance(line, bytes) else line.encode()
                if any(n.encode() in text for n in needles):
                    return True
        except Exception:  # noqa: BLE001 -- an unreadable object is treated as affected
            return True
    return False


def catalog_added(old_ids, new_ids) -> set | None:
    """The IDs a new known-ID table adds when that is all it does (the old IDs all still there, and
    nothing added that changes which runs are held beyond the added names themselves); else None.
    A first BUILD.* entry, a build older than the oldest listed, or a first EVENT.* entry changes how
    runs are checked (handler.unknown_ids), so those are not additive."""
    if old_ids is None or new_ids is None:
        return None
    old, new = set(old_ids), set(new_ids)
    if not old <= new:
        return None
    added = new - old
    old_builds = [k[len("BUILD."):] for k in old if k.startswith("BUILD.")]
    new_builds = [k[len("BUILD."):] for k in added if k.startswith("BUILD.")]
    if new_builds:
        if not old_builds or min(map(handler._version_key, new_builds)) < min(map(handler._version_key, old_builds)):
            return None
    if any(k.startswith("EVENT.") for k in added) and not any(k.startswith("EVENT.") for k in old):
        return None
    return added


@dataclass
class Decision:
    steam_id: str
    slug: str | None
    action: str  # "rebuild" | "skip"
    reason: str  # stamp | parser | ids | catalog | forced | current
    etag: str | None = None
    doc: dict | None = None
    from_parser: int | None = None
    labels: tuple = ()


@dataclass
class Context:
    target_parser: int
    new_hash: str | None
    new_ids: frozenset | None
    old_hash: str | None = None  # the table the sidecar says the stamps last moved to
    old_ids: frozenset | None = None
    scopes: dict = field(default_factory=lambda: PARSER_SCOPES)
    run_ids: frozenset = frozenset()  # the second table of real content (modded.run_ids)


def stamp_of(doc) -> tuple[int, dict] | None:
    """(parser, built) when the summary carries a complete stamp, else None."""
    if not isinstance(doc, dict) or doc.get("v", 1) < 2:
        return None
    built, parser = doc.get("built"), doc.get("parser")
    if (not isinstance(parser, int) or isinstance(parser, bool) or not isinstance(built, dict)
            or not isinstance(built.get("known"), str) or not isinstance(built.get("held"), list)
            or not isinstance(built.get("capped"), bool)):
        return None
    return parser, built


def decide(store, steam_id: str, slug: str | None, ctx: Context) -> Decision:
    """Whether to rebuild one profile. Reads the summary first and the raw objects after, so an upload
    that lands in between moves the summary's etag and the skip's conditional write fails."""
    got = store.get(handler.blob_key(slug)) if slug else None
    doc = handler._unpack(got[0]) if got else None
    etag = got[2] if got else None
    stamp = stamp_of(doc)
    if stamp is None or ctx.new_hash is None:
        return Decision(steam_id, slug, "rebuild", "stamp", etag, doc)
    parser, built = stamp
    base = dict(steam_id=steam_id, slug=slug, etag=etag, doc=doc, from_parser=parser)
    labels = ()
    if parser != ctx.target_parser:
        found = scopes_between(parser, ctx.target_parser, ctx.scopes) if parser < ctx.target_parser else None
        if found is None:
            return Decision(action="rebuild", reason="parser", labels=("all",), **base)
        if found and raw_matches(store, steam_id, found):
            return Decision(action="rebuild", reason="parser", labels=tuple(s.get("label", "?") for s in found), **base)
        labels = tuple(s.get("label", "?") for s in found)
    if any(i in ctx.run_ids or i in (ctx.new_ids or ()) for i in built.get("offgame") or ()):
        return Decision(action="rebuild", reason="ids", **base)
    if built["known"] != ctx.new_hash:
        added = catalog_added(ctx.old_ids, ctx.new_ids) if built["known"] == ctx.old_hash else None
        if added is None:
            return Decision(action="rebuild", reason="catalog", **base)
        if built["capped"] or added & set(built["held"]):
            return Decision(action="rebuild", reason="ids", **base)
    return Decision(action="skip", reason="current" if (parser, built["known"]) == (ctx.target_parser, ctx.new_hash) else "advance",
                    labels=labels, **base)


def advance(store, decision: Decision, ctx: Context) -> bool:
    """Move a skipped profile's stamp to the target without re-parsing. False when nothing needed writing;
    raises handler.StoreConflict when the summary changed since it was read (the caller rebuilds it)."""
    if decision.reason == "current":
        return False
    doc = dict(decision.doc)
    doc["parser"] = ctx.target_parser
    doc["built"] = {**doc["built"], "known": ctx.new_hash}
    store.put(handler.blob_key(decision.slug), handler._pack(doc), {}, decision.etag)
    return True


def read_sidecar(store) -> tuple[str | None, frozenset | None]:
    """(digest, IDs) of the table the stamps last moved to; (None, None) when absent or unreadable."""
    try:
        got = store.get(SIDECAR_KEY)
        doc = handler._unpack(got[0]) if got else None
        if isinstance(doc, dict) and isinstance(doc.get("digest"), str) and isinstance(doc.get("ids"), list):
            return doc["digest"], frozenset(doc["ids"])
    except Exception:  # noqa: BLE001 -- unreadable means unknown, which rebuilds
        pass
    return None, None


def write_sidecar(store, digest: str, ids) -> None:
    handler._put_over(store, SIDECAR_KEY, handler._pack({"digest": digest, "ids": sorted(ids)}))


def summary_line(decisions: list, target: int) -> str:
    """`rebuild: N of M profiles (parser 20->21 scope mod uploads: K; new IDs: J; stale/missing stamp: L)`."""
    rebuild = [d for d in decisions if d.action == "rebuild"]
    by = lambda reason: sum(1 for d in rebuild if d.reason == reason)  # noqa: E731
    olds = [d.from_parser for d in decisions if d.from_parser is not None and d.from_parser < target]
    labels = sorted({label for d in decisions for label in d.labels})
    parts = []
    if olds:
        parts.append(f"parser {min(olds)}->{target} scope {', '.join(labels) or '?'}: {by('parser')}")
    elif by("parser"):
        parts.append(f"parser: {by('parser')}")
    parts.append(f"new IDs: {by('ids')}")
    if by("catalog"):
        parts.append(f"catalog changed: {by('catalog')}")
    parts.append(f"stale/missing stamp: {by('stamp')}")
    return f"rebuild: {len(rebuild)} of {len(decisions)} profiles ({'; '.join(parts)})"
