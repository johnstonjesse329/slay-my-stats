from aws_cdk import (
    CfnOutput,
    CfnResource,
    Fn,
    Duration,
    RemovalPolicy,
    Stack,
    TimeZone,
    aws_certificatemanager as acm,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cloudwatch_actions,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_lambda_destinations as lambda_destinations,
    aws_logs as logs,
    aws_route53 as route53,
    aws_route53_targets as route53_targets,
    aws_budgets as budgets,
    aws_lambda_event_sources as lambda_event_sources,
    aws_s3 as s3,
    aws_s3_notifications as s3n,
    aws_scheduler as scheduler,
    aws_scheduler_targets as scheduler_targets,
    aws_ses as ses,
    aws_sns as sns,
    aws_sns_subscriptions as subscriptions,
    aws_ssm as ssm,
    custom_resources as cr,
)
import contextlib
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jsii
from aws_cdk import BundlingOptions, DockerImage, ILocalBundling
from constructs import Construct

from slay_my_stats.feedback_stack import TABLE_NAME as FEEDBACK_TABLE
from slay_my_stats.edge_alarms_stack import EDGE_ALARM_PREFIX, EDGE_ALARMS

INGEST_DIR = Path(__file__).resolve().parents[1] / "lambda" / "ingest"
# The handler parses uploads with the same run.py the local dashboard uses,
# so the two can't drift apart. It lives at the repo root, outside the asset
# folder, and gets copied in at synth time.
RUN_PY = Path(__file__).resolve().parents[2] / "run.py"
# Likewise the event-log reading the Keeping Up numbers come from, and the card costs
# it prices plays with, cut from the local game data (tools/build_measured_cards.py).
RELIC_ROLLS_PY = RUN_PY.with_name("relic_rolls.py")  # run.py imports it
CARD_VERSIONS = Path(__file__).resolve().parents[2] / "card_versions.json"  # the build each card was last changed in
RELIC_PRICES = Path(__file__).resolve().parents[2] / "relic_prices.json"  # shop list prices run.py judges shelves by
CARD_SHOP = RELIC_PRICES.with_name("card_shop.json")  # the cards a shop sells, which run.py splits a shop visit by
SHOP_PRICES_SEED = RUN_PY.with_name("shop_prices_seed.py")  # run.py imports it
SHOP_BALANCE = RUN_PY.with_name("shop_balance.py")  # run.py imports it
BUILDS_POLICY = Path(__file__).resolve().parents[2] / "tools" / "game_builds_policy.json"
DERIVE_PY = Path(__file__).resolve().parents[2] / "tools" / "power_curve" / "derive_telemetry.py"
FIGHT_HP_PY = DERIVE_PY.with_name("fight_hp.py")  # which HP loss counts; derive_telemetry imports it
CONCOCT_CHECKED = DERIVE_PY.with_name("concoct_checked.json")  # game versions fight_hp credits Concoct for
KEPT_PY = DERIVE_PY.with_name("kept.py")  # a fight without its undone turns; measured imports it
FIGHT_DEMAND_PY = DERIVE_PY.with_name("fight_demand.py")
POWER_DATA = Path(__file__).resolve().parents[2] / "power_data.json"
CARDS_PY = Path(__file__).resolve().parents[2] / "tools" / "build_measured_cards.py"
CARD_DATA = Path(__file__).resolve().parents[2] / "card_data.json"
RESOLVER_PY = Path(__file__).resolve().parents[2] / "tools" / "game_data_resolver.py"  # builds the per-build tables
# And which characters, cards, relics and events are core game content, so runs from mods or a
# newer patch are held back (tools/build_known_ids.py).
IDS_PY = Path(__file__).resolve().parents[2] / "tools" / "build_known_ids.py"
RELIC_DATA = Path(__file__).resolve().parents[2] / "relic_data.json"
# The second table of real content, run_ids.json (tools/build_run_ids.py), and what only it is cut from.
RUN_IDS_PY = Path(__file__).resolve().parents[2] / "tools" / "build_run_ids.py"
EXTRACT_IDS_PY = Path(__file__).resolve().parents[2] / "tools" / "extract_game_ids.py"
GAME_IDS = Path(__file__).resolve().parents[2] / "game_ids.json"
UNSETTLED_IDS = Path(__file__).resolve().parents[2] / "tools" / "unsettled_ids.json"
POTION_DATA = Path(__file__).resolve().parents[2] / "potion_data.json"
ENCHANTMENT_DATA = Path(__file__).resolve().parents[2] / "enchantments_data.json"
ENCOUNTER_SLOTS = Path(__file__).resolve().parents[2] / "encounter_slots.json"
# The game version the card data is from (gitignored, written by tools/refresh_game_data.py);
# the digest flags uploads from a newer build.
PROVENANCE = Path(__file__).resolve().parents[2] / "data_provenance.json"
RETIRED_IDS = Path(__file__).resolve().parents[2] / "tools" / "retired_ids.json"
EVENT_CATALOG = Path(__file__).resolve().parents[2] / "event_catalog.json"  # known events too
# The deck-synergy table the home page showcase names a run's synergies with: build_site.py's
# build_synergy(), written into the bundle (and so hashed through the files it is built from).
SYNERGY_SOURCES = [Path(__file__).resolve().parents[2] / name
                   for name in ("build_site.py", "tools/synergy_precision.py", "card_variants.json",
                                # the mod snapshot's archetype tables
                                *(f"tools/power_curve/{m}.py" for m in
                                  ("archetypes", "power_curve", "approaches", "gamma_curves")))]
# The daily pick model's trainer (infra/lambda/pick_model/train.py) and what its card table is built from.
# The mod's card-suggestion data, published beside the snapshot (mod_pack.py).
MOD_ADVICE = Path(__file__).resolve().parents[2] / "mod_advice.json"
PICK_DIR = Path(__file__).resolve().parents[1] / "lambda" / "pick_model"
PICK_CARDS_PY = Path(__file__).resolve().parents[2] / "tools" / "pick_model" / "cards.py"
PICK_SOLVES = PICK_CARDS_PY.with_name("solves.json")
# scikit-learn is the one dependency the trainer has, and Lambda has none of it. Pinned (with what it
# resolves to, as of 1.9.1) so the layer is the same on every deploy and isn't reinstalled for nothing.
PICK_LAYER_REQUIREMENTS = ["scikit-learn==1.9.1", "numpy==2.5.5", "scipy==1.18.1", "joblib==1.6.0",
                           "threadpoolctl==3.8.0", "narwhals==2.30.0", "cloudpickle==3.1.3"]
# Hand-written site pages: site/pages/<name>.html is served at /<name>.
# tools/deploy.py checks the names (build_site.site_pages()) before cdk
# runs; each page gets its own CloudFront behavior below.
SITE_PAGES = sorted(f.stem for f in (Path(__file__).resolve().parents[2] / "site" / "pages").glob("*.html"))
# Pages with a link per post under them: /whats-new/<post id> (build_site.POSTS_PAGE).
POST_PAGES = [name for name in ("whats-new",) if name in SITE_PAGES]


def _write_pick_cards(out_path: Path, synergy_json: Path, with_builds: bool = False) -> None:
    """The pick model's card table (tools/pick_model/cards.py) from the local game data and a mod
    synergy file already written to the bundle. Both the benchmark and the trainer read it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("pick_cards", PICK_CARDS_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # with_builds: one table per game build (the benchmark resolves a run's screens by its own build);
    # the trainer's bundle only needs the current one.
    mod.write(out_path, CARD_DATA, synergy_json, PICK_SOLVES, with_builds=with_builds)


# Every plain file _CopyIngestSources copies into the bundle. _ingest_asset_hash() hashes these same
# tuples, so a file added to the bundle can't be left out of the hash (a change to it alone would not
# redeploy the Lambda). Required files must exist; optional ones are skipped when absent.
INGEST_COPIED_REQUIRED = (RUN_PY, RELIC_ROLLS_PY, SHOP_PRICES_SEED, SHOP_BALANCE, RELIC_PRICES, CARD_SHOP, DERIVE_PY, FIGHT_HP_PY, CONCOCT_CHECKED, KEPT_PY, BUILDS_POLICY)
INGEST_COPIED_OPTIONAL = (CARD_VERSIONS, MOD_ADVICE, POWER_DATA)
INGEST_COPIED_TOOLS = (FIGHT_DEMAND_PY,)  # copied into tools/power_curve/


@jsii.implements(ILocalBundling)
class _CopyIngestSources:
    def try_bundle(self, output_dir: str, *, image=None, **_kwargs) -> bool:
        for src in sorted(INGEST_DIR.glob("*.py")):  # every module here ships
            shutil.copy(src, output_dir)
        for src in INGEST_COPIED_REQUIRED:  # run.py, its shop replay, relic prices and card shop table, the builds policy (information only: no run is left out by it)
            shutil.copy(src, output_dir)
        for src in INGEST_COPIED_OPTIONAL:  # card_versions (the stats' "since last change" tallies),
            if src.exists():  # the mod's advice file, power data: without one the Lambda reads none
                shutil.copy(src, output_dir)
        benchmark_dir = Path(output_dir) / "tools" / "power_curve"
        benchmark_dir.mkdir(parents=True, exist_ok=True)
        for src in INGEST_COPIED_TOOLS:
            shutil.copy(src, benchmark_dir)
        # Without game data the table is left out and the Lambda reads it as empty:
        # Card cost lines come out flat, nothing else is lost.
        if CARD_DATA.exists():
            import importlib.util
            spec = importlib.util.spec_from_file_location("build_measured_cards", CARDS_PY)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.write(Path(output_dir) / "measured_cards.json", CARD_DATA)
        # Same for the known IDs: without them nothing is held back.
        if CARD_DATA.exists() and RELIC_DATA.exists():
            import importlib.util
            spec = importlib.util.spec_from_file_location("build_known_ids", IDS_PY)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.write(Path(output_dir) / "known_ids.json")
            # Raises on a missing or empty kind, or an extraction older than the newest snapshot: the
            # bundle then fails rather than ship a partial table.
            sys.path.insert(0, str(RUN_IDS_PY.parent))
            spec = importlib.util.spec_from_file_location("build_run_ids", RUN_IDS_PY)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.write(Path(output_dir) / "run_ids.json")
        # The game version the digest compares uploads' builds with; null when unknown.
        version = None
        try:
            version = json.loads(PROVENANCE.read_text(encoding="utf-8")).get("gameVersion")
        except (OSError, ValueError, AttributeError):
            pass
        # The builds that have a game-data snapshot (game_builds/v*.json) and the newest of them: the
        # digest counts a run on a snapshotted build as covered even when it is newer than gameVersion.
        def _bkey(b):
            return tuple(int(n) for n in re.findall(r"\d+", b))
        snaps = sorted((p.stem for p in (PROVENANCE.parent / "game_builds").glob("v*.json")), key=_bkey)
        (Path(output_dir) / "game_version.json").write_text(
            json.dumps({"gameVersion": version if isinstance(version, str) else None,
                        "snapshots": snaps, "newest": snaps[-1] if snaps else None}), encoding="utf-8")
        # The same for the showcase's synergies: without power_data.json the rows have none.
        if POWER_DATA.exists() and CARD_DATA.exists():
            sys.path.insert(0, str(SYNERGY_SOURCES[0].parent))
            import build_site
            build_site.write_showcase_synergy(Path(output_dir) / "showcase_synergy.json")
            build_site.write_mod_synergy(Path(output_dir) / "mod_synergy.json")
            # The pick model's card table, which the benchmark reads to cut winning runs' reward screens
            # for the trainer (benchmark.PICK_CARDS_FILE). It was only in the trainer's own bundle, so the
            # benchmark logged pick_cards_unreadable, saved no screens and no model was ever published.
            _write_pick_cards(Path(output_dir) / "pick_cards.json", Path(output_dir) / "mod_synergy.json", with_builds=True)
        return True


# Bump when the shrink steps, the pip arguments or the validation in build_pick_layer change.
PICK_LAYER_BUILD_VERSION = "1"
_PICK_PIP_ARGS = ["--platform", "manylinux_2_28_x86_64", "--platform", "manylinux2014_x86_64",
                  "--python-version", "3.12", "--implementation", "cp", "--only-binary=:all:",
                  "--no-cache-dir", "--disable-pip-version-check"]


def pick_layer_key() -> str:
    """What the finished layer is a function of: requirements, pip target arguments, build version.
    Also the layer's CDK asset hash, so its identity changes exactly when these do."""
    import hashlib
    blob = json.dumps([PICK_LAYER_REQUIREMENTS, _PICK_PIP_ARGS, PICK_LAYER_BUILD_VERSION])
    return hashlib.sha256(blob.encode()).hexdigest()


def _tree_digest(root: Path) -> str:
    """sha256 over sorted relative paths and file bytes of a finished tree. Only the root MANIFEST.json
    is left out; a file of that name deeper in the tree is shipped, so it counts."""
    import hashlib
    h = hashlib.sha256()
    skip = root / "MANIFEST.json"
    for f in sorted(p for p in root.rglob("*") if p.is_file() and p != skip):
        h.update(f.relative_to(root).as_posix().encode() + b"\0")
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()


def _cache_entry_ok(entry: Path, key: str) -> bool:
    """True only for a complete entry; anything unreadable or malformed counts as corrupt."""
    try:
        manifest = json.loads((entry / "MANIFEST.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("key") != key:
            return False
        if not isinstance(manifest.get("digest"), str) or not (entry / "python").is_dir():
            return False
        return manifest["digest"] == _tree_digest(entry)
    except (OSError, ValueError):
        return False


@contextlib.contextmanager
def _key_lock(lock: Path, timeout: float = 1200.0):
    """An exclusive OS lock on <key>.lock, held across verify, evict, build, publish and copy for one
    cache key. The kernel drops it when the holder dies, so there is no stale-lock handling; the file
    itself is created once and never deleted."""
    import os
    import time
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + timeout
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"pick layer cache lock {lock.name} not released in {timeout:.0f}s")
                    time.sleep(0.5)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _install_pick_layer(output_dir: Path) -> None:
    """Linux wheels of the trainer's requirements into <output_dir>/python, shrunk to fit.
    Installed unpacked they are 257 MB, over Lambda's 250 MB for function and layers together;
    the packages' own test suites are the bulk of what can go (about 60 MB), and with the sources
    Cython compiled from they leave roughly 190 MB."""
    target = Path(output_dir) / "python"
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--target", str(target),
         *_PICK_PIP_ARGS, *PICK_LAYER_REQUIREMENTS],
        check=True)
    for tests in list(target.rglob("tests")):
        if tests.is_dir():
            shutil.rmtree(tests, ignore_errors=True)
    for pycache in list(target.rglob("__pycache__")):
        shutil.rmtree(pycache, ignore_errors=True)
    for pattern in ("*.pyx", "*.pxd", "*.pxi", "*.pyi", "*.c", "*.cpp", "*.h"):
        for f in target.rglob(pattern):
            f.unlink()
    # NumPy's headers are for compiling against it
    shutil.rmtree(target / "numpy" / "_core" / "include", ignore_errors=True)


def build_pick_layer(output_dir: str) -> None:
    """The pick layer into output_dir, from the persistent cache (SMS_PICK_LAYER_CACHE) when it holds
    a verified entry for the current key, else built (and cached when the env var is set).
    Everything for one key runs under its lock file, so a verifier never evicts an entry another
    process just published or is copying."""
    import os
    import tempfile
    cache_root = os.environ.get("SMS_PICK_LAYER_CACHE")
    if not cache_root:
        _install_pick_layer(Path(output_dir))
        return
    cache = Path(cache_root)
    cache.mkdir(parents=True, exist_ok=True)
    key = pick_layer_key()
    dest = cache / key
    with _key_lock(cache / f"{key}.lock"):
        if dest.exists():
            if _cache_entry_ok(dest, key):
                print(f"pick layer: cache hit {key[:12]}", flush=True)
                shutil.copytree(dest / "python", Path(output_dir) / "python", dirs_exist_ok=True)
                return
            print(f"pick layer: cache entry {key[:12]} failed verification; rebuilding", flush=True)
            shutil.rmtree(dest, ignore_errors=True)
        print(f"pick layer: cache miss {key[:12]}; building", flush=True)
        tmp = Path(tempfile.mkdtemp(prefix="build-", dir=cache))
        try:
            _install_pick_layer(tmp)
            manifest = {"key": key, "versions": PICK_LAYER_REQUIREMENTS,
                        "buildVersion": PICK_LAYER_BUILD_VERSION, "digest": _tree_digest(tmp)}
            (tmp / "MANIFEST.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
            try:
                os.rename(tmp, dest)  # onto an absent destination only
                tmp = None
            except OSError:
                # a writer that bypassed the lock got there first
                if not (dest.exists() and _cache_entry_ok(dest, key)):
                    raise
                print("pick layer: another build published first; using it", flush=True)
            shutil.copytree(dest / "python", Path(output_dir) / "python", dirs_exist_ok=True)
        finally:
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)


@jsii.implements(ILocalBundling)
class _BuildPickLayer:
    def try_bundle(self, output_dir: str, *, image=None, **_kwargs) -> bool:
        build_pick_layer(output_dir)
        return True


@jsii.implements(ILocalBundling)
class _CopyPickSources:
    def try_bundle(self, output_dir: str, *, image=None, **_kwargs) -> bool:
        for src in sorted(PICK_DIR.glob("*.py")):
            shutil.copy(src, output_dir)
        # The card table the trainer reads is cut from the local game data and the mod's synergy
        # table, like the ingest bundle's. Without game data it is left out and the function
        # logs that and stops, which leaves the last published picks.json.gz in place.
        if POWER_DATA.exists() and CARD_DATA.exists():
            import importlib.util
            sys.path.insert(0, str(SYNERGY_SOURCES[0].parent))
            import build_site
            out = Path(output_dir)
            build_site.write_mod_synergy(out / "synergy_in.json")
            _write_pick_cards(out / "pick_cards.json", out / "synergy_in.json")
            (out / "synergy_in.json").unlink()
        return True


def _pick_asset_hash() -> str:
    import hashlib
    h = hashlib.sha256()
    for p in (*sorted(PICK_DIR.glob("*.py")), PICK_CARDS_PY, PICK_SOLVES, CARD_DATA, POWER_DATA, *SYNERGY_SOURCES):
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()


def _ingest_asset_hash() -> str:
    import hashlib
    h = hashlib.sha256()
    for p in (*sorted(INGEST_DIR.glob("*.py")), *INGEST_COPIED_REQUIRED, *INGEST_COPIED_OPTIONAL,
              *INGEST_COPIED_TOOLS, CARDS_PY, CARD_DATA,
              IDS_PY, RELIC_DATA, RETIRED_IDS, EVENT_CATALOG, PROVENANCE,
              RUN_IDS_PY, EXTRACT_IDS_PY, GAME_IDS, UNSETTLED_IDS, POTION_DATA, ENCHANTMENT_DATA, ENCOUNTER_SLOTS,
              PICK_CARDS_PY, PICK_SOLVES, RESOLVER_PY,
              *sorted((RESOLVER_PY.parents[1] / "game_builds").glob("*.json")),  # the per-build card tables
              *SYNERGY_SOURCES):
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()


PROD_DATA_BUCKET = "slay-my-stats-data"  # prod's data bucket, which gamma reads (ids/, users/) for prod notes
STEAM_API_KEY_PARAM_NAME ="/slay-my-stats/steam-api-key"
# Signs prod's sign-in cookies (session.py). A SecureString created once by hand, like the
# Steam API key (README "Deploying"); replacing its value signs everyone out.
SESSION_KEY_PARAM_NAME = "/slay-my-stats/session-key"
# Gamma's twin of it: the same value as the context's gammaSessionSecret, which CloudFront's
# gate function still carries inline (it can't read Parameter Store).
GAMMA_SESSION_KEY_PARAM_NAME = "/slay-my-stats/gamma-session-key"
DOMAIN_NAME = "slay-my-stats.com"
# The ACM certificate and Route 53 hosted zone are created outside CDK and
# passed in as context ("certificateArn", "hostedZoneId"), which lives in the
# untracked infra/cdk.context.json so account-specific IDs stay out of the repo.
# The gamma stage has its own pair ("gammaCertificateArn", "gammaHostedZoneId"):
# a certificate for gamma.<domain> and the hosted zone that subdomain is
# delegated to.
# The certificate must be in us-east-1 -- CloudFront's control plane only looks
# there for certificates, regardless of what region the rest of this stack
# deploys to.
# Everything these services bill is covered by free tier at normal traffic,
# so any actual spend on them means the ingest path is being abused.
# The game mod's way in (POST /mod on the mod's own function) sends one run
# at a time as each one ends, so a few requests an hour per player is normal.
# Either of these in one window means something is wrong -- a mod stuck
# sending in a loop, or someone poking at it -- and emails the alert topic.
# Refusals are the 401s and 403s: a ticket Steam won't confirm, or (gamma) an
# address that isn't allowed.
MOD_REQUESTS_ALARM = (30, Duration.minutes(5))
MOD_REFUSALS_ALARM = (10, Duration.minutes(15))
# The site's own upload (POST /auth/upload, prod). Signed-out 401s are answered before the handler
# logs and never count. Two refusals an hour means the limit or the origin check is wrong (visitors
# sharing one edge address get 429 rate_limited), or a 5xx. A player's own double click
# (cooldown, conflict) is left out.
SITE_UPLOAD_REFUSALS_ALARM = (2, Duration.hours(1))
# What a failed prod invocation leaves in its function's log (checked against real prod events):
# an uncaught Python exception is one event "[ERROR] KeyError: ...\nTraceback (most recent call
# last)..."; a timeout or out-of-memory ends in a REPORT line with "Status: timeout" or
# "Status: error"; the runtime's own failures say "Runtime." (import errors) or "Runtime exited".
# The routine ERROR lines the code logs ("[ERROR]<TAB>time<TAB>request<TAB>run.help invariant
# broken ...") carry none of these, so they stay out. Nothing in the code logs a traceback it handled.
PROD_LAMBDA_ERROR_TERMS = ("Traceback (most recent call last)", "Status: error", "Status: timeout",
                      "Task timed out", "Runtime.", "Runtime exited")
PROD_ERRORS_METRIC = "ProdLambdaErrors"
# Throttled calls to prod functions (ingest/throttle_watch.py): the count it logs, the metric the
# filter makes of it and where it keeps its state.
PROD_THROTTLES_KEY = "prod_throttles"
PROD_THROTTLES_METRIC = "ProdThrottles"
THROTTLE_WATCH_PARAM_NAME = "/slay-my-stats/throttle-watch/watermark"

# Monthly runaway guard on Lambda + CloudWatch + S3 spend, per stage. Both budgets read the same
# account-wide figure. S3 request bursts and data rebuilds took a month near $3 while normal months
# run well under $1, so prod's cap is $5 and the test site's stays $3.
KILL_SWITCH_BUDGET_USD = 5
GAMMA_KILL_SWITCH_BUDGET_USD = 3
# The data bucket alarm: past its size (1.2 GB on 2026-12-22, about half of it old versions), under 5 GB.
DATA_BUCKET_ALARM_BYTES = 3 * 2**30
# Standing reserved-concurrency caps: the most copies of each function that run at once, and
# so what a flood of requests can cost. The account limit is 1,000 (raised from 10); Lambda
# keeps 100 of it unreserved. Gamma reserves 10 + 20 + 20 + 60 + 1 = 111 and prod one more (the
# throttle watch), 223 together, so both fit with plenty to spare.
PROCESS_CONCURRENCY = 10  # processing uploads: 1 GB, up to 5 minutes each, the costly one
MOD_CONCURRENCY = 20  # the game mod's uploads
INGEST_CONCURRENCY = 20  # the website's uploads
REBUILD_WORKERS = 60  # the rebuild worker's cap (tools/rebuild.py)
REBUILD_HEADROOM = 5  # the coordinator stays this far under it: calls right at the limit get throttled
assert 0 < REBUILD_HEADROOM < REBUILD_WORKERS
KILL_SWITCH_SERVICES = ["AWS Lambda", "AmazonCloudWatch", "Amazon Simple Storage Service"]

KILL_SWITCH_CODE = """
import os

import boto3

_lambda = boto3.client("lambda")


def lambda_handler(event, context):
    # Any message on the topic is a budget breach; there is nothing to parse.
    for name in os.environ["TARGET_FUNCTION_NAMES"].split(","):
        _lambda.put_function_concurrency(FunctionName=name, ReservedConcurrentExecutions=0)
        print("Throttled", name, "to 0 concurrency")
"""

# The site bucket only has /index.html at the root -- page URLs like
# /u/<slug> and /about have no matching object, so CloudFront needs to
# rewrite the request before it reaches S3. Done at the edge (not with S3
# error-document fallback) so the URL in the address bar stays as typed.
PAGE_URL_REWRITE_CODE = """
function handler(event) {
    var request = event.request;
    request.uri = "/index.html";
    return request;
}
"""

# Checked on every request, before CloudFront consults its cache.
STEAM_GATE_CODE = """
var crypto = require('crypto');
var ALLOWED_IDS = %s;
var SESSION_KEY = %s;
function handler(event) {
    var request = event.request;
    var cookie = request.cookies['__Host-gamma'];
    var token = cookie ? cookie.value : '';
    var m = token.match(/^(\\d{17})\\.(\\d{10})\\.([a-f0-9]{64})$/);
    var valid = false;
    if (m && ALLOWED_IDS.indexOf(m[1]) !== -1 && Number(m[2]) > Date.now() / 1000) {
        var signature = crypto.createHmac('sha256', SESSION_KEY).update(m[1] + '.' + m[2]).digest('hex');
        var diff = 0;
        for (var i = 0; i < 64; i++) diff |= signature.charCodeAt(i) ^ m[3].charCodeAt(i);
        valid = diff === 0;
    }
    // Signed out, only a page is worth sending to sign-in. A file (/app.js, /wp-config.php) or
    // a path part that starts with a dot (/.git/config, /.env, also sent as %%2e or %%252e) is
    // a script or a scanner, and gets its answer here: redirecting it would send a whole burst
    // on to the sign-in function, which is capped (INGEST_CONCURRENCY) and shares the account's concurrency with prod.
    // Profile names under /u/ may hold a dot, so those always count as pages.
    var uri = request.uri;
    var file = /\\.[^\\/.]+$/.test(uri) && !/\\.html$/i.test(uri) && uri.indexOf('/u/') !== 0;
    if (!valid && (file || /\\/(\\.|%%(25)*2e)/i.test(uri))) return {
        statusCode: 404,
        headers: { 'cache-control': { value: 'no-store' } }
    };
    if (!valid) return {
        statusCode: 302,
        headers: {
            location: { value: '/auth/login' },
            'cache-control': { value: 'no-store' }
        }
    };
%s    return request;
}
"""


def feedback_access(stack, role, read, write=()):
    """Let a function read and write only the feedback items of the given partitions (`env`).

    dynamodb:LeadingKeys holds every key a call names, and the indexes are partitioned on env
    too, so a Query on any index for another env is refused. The Null check closes the gap
    where a call names no key at all (ForAllValues would pass it).
    """
    table = stack.format_arn(service="dynamodb", resource="table", resource_name=FEEDBACK_TABLE)
    def allow(actions, envs, resources):
        role.add_to_principal_policy(iam.PolicyStatement(
            actions=actions, resources=resources,
            conditions={"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": list(envs)},
                        "Null": {"dynamodb:LeadingKeys": "false"}}))
    allow(["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:ConditionCheckItem"],
          read, [table, f"{table}/index/*"])
    if write:
        allow(["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"], write, [table])


class SlayMyStatsStack(Stack):
    """
    The whole site. stage="prod" is slay-my-stats.com; stage="gamma" is a
    second, separate copy at gamma.slay-my-stats.com for trying a deploy
    against real CloudFront before production sees it. Gamma has its own
    buckets, upload function and kill switch, and shares only the Steam API
    key. Its data bucket is deleted with the stack: nothing in it is real.
    Gamma answers only accounts in the "gammaAllowedSteamIds" context list.
    """

    def __init__(self, scope: Construct, construct_id: str, *, stage: str = "prod", **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        gamma = stage == "gamma"
        domain_name = f"gamma.{DOMAIN_NAME}" if gamma else DOMAIN_NAME
        # Bucket and budget names: slay-my-stats-data, slay-my-stats-gamma-data.
        name_prefix = "slay-my-stats-gamma" if gamma else "slay-my-stats"
        budget_name = f"{name_prefix}-kill-switch"

        def required_context(key: str) -> str:
            value = self.node.try_get_context(key)
            if not value:
                raise ValueError(f'Set "{key}" in infra/cdk.context.json (see README "Deploying").')
            return value

        certificate_arn = required_context("gammaCertificateArn" if gamma else "certificateArn")
        hosted_zone_id = required_context("gammaHostedZoneId" if gamma else "hostedZoneId")
        # Where failed uploads are emailed. Kept out of the repo with the rest.
        alert_email = required_context("alertEmail")
        # Required, not optional: a gamma deploy without it would be public.
        allowed_ids = required_context("gammaAllowedSteamIds") if gamma else []
        if gamma and not (isinstance(allowed_ids, list) and all(
                isinstance(sid, str) and len(sid) == 17 and sid.isascii() and sid.isdigit() for sid in allowed_ids)):
            raise ValueError('"gammaAllowedSteamIds" must be a nonempty list of SteamID64 strings.')
        session_key = required_context("gammaSessionSecret") if gamma else ""
        if gamma and not (isinstance(session_key, str) and len(session_key) >= 64):
            raise ValueError('"gammaSessionSecret" must be a random secret of at least 64 characters.')
        # CloudFront sends this on every request to the ingest Function URL, so the handler can tell
        # its CloudFront-Viewer-Address from one a direct caller made up (the per-address upload limit).
        origin_secret = required_context("originVerifySecret")
        if not (isinstance(origin_secret, str) and len(origin_secret) >= 32):
            raise ValueError('"originVerifySecret" must be a random secret of at least 32 characters.')
        # Only the owner resolves, reopens or backlogs feedback; other reviewers write and +1.
        owner_id = required_context("ownerSteamId")
        if not (isinstance(owner_id, str) and len(owner_id) == 17 and owner_id.isascii() and owner_id.isdigit()):
            raise ValueError('"ownerSteamId" must be a SteamID64 string.')
        if gamma and owner_id not in allowed_ids:
            raise ValueError('"ownerSteamId" must be one of "gammaAllowedSteamIds".')
        # The synthetic account tools/upload_check.py signs in as, which gamma does not hold to the
        # per-address upload limit. Optional, and never set on prod.
        upload_check_id = self.node.try_get_context("gammaUploadCheckSteamId") if gamma else None
        if upload_check_id is not None:
            if not (isinstance(upload_check_id, str) and len(upload_check_id) == 17
                    and upload_check_id.isascii() and upload_check_id.isdigit()):
                raise ValueError('"gammaUploadCheckSteamId" must be a SteamID64 string.')
            # The first individual account ID: anything at or above it can be a real player.
            if int(upload_check_id) >= 76561197960265728:  # secrets-ok: not an ID, a range bound
                raise ValueError('"gammaUploadCheckSteamId" must be synthetic, below the real account range.')
            if upload_check_id not in allowed_ids:
                raise ValueError('"gammaUploadCheckSteamId" must be one of "gammaAllowedSteamIds".')

        # mod/v1/: the mod's daily stats snapshot (mod_pack.py), served at mod/*.
        # users/<slug>.json.gz and users/<slug>/<YYYY-MM>.json.gz: each
        # player's profile summary and runs by month, plus the public
        # users/_index.json.gz list and users/_uploads/<id>.json.gz, each
        # upload's result for the page to poll. Private (CloudFront only
        # serves users/* and mod/*): ids/<steamid>.json.gz maps Steam IDs to slugs,
        # coop/<seed>.json.gz lists co-op copies by party Steam IDs (behind each
        # profile's public users/<slug>/_coop.json.gz links),
        # limits/ holds the upload rate limits, analytics/ a note per upload,
        # builds/registry.json the confirmed game versions (ingest/builds.py, grow-only),
        # and raw/<steamid>/ keeps every upload as sent, so profiles can be
        # rebuilt after a parser fix.
        # RETAIN: players' uploads live only here, so tearing the stack down
        # leaves the bucket behind. Standing the stack up again then needs it
        # imported or emptied and deleted by hand first. Prod is versioned, so an
        # overwritten or deleted upload or profile can be recovered for a month
        # (deleting a raw upload on purpose, as tools/remove_runs.py does, leaves it
        # recoverable for that month). Gamma is not: it is synced from prod, so a
        # backup would only cost storage. S3 cannot turn versioning off once it was
        # on, only suspend it (below); the rules keep expiring what it left behind.
        data_bucket = s3.Bucket(
            self, "DataBucket",
            bucket_name=f"{name_prefix}-data",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            removal_policy=RemovalPolicy.RETAIN,
            versioned=not gamma,
            # The upload page POSTs each upload straight here, with a
            # presigned form the ingest function hands out.
            cors=[s3.CorsRule(
                allowed_origins=[f"https://{domain_name}"],
                allowed_methods=[s3.HttpMethods.POST],
                allowed_headers=["*"],
            )],
            # Upload results are only read while the page waits for them.
            # No current object but these, the digest's rejected-run notes and its sent-email copies
            # expires: raw/, telemetry/ and the rest of analytics/ are kept for good; only old versions go
            # (rules below).
            lifecycle_rules=[
                s3.LifecycleRule(prefix="users/_uploads/", expiration=Duration.days(7)),
                # Why runs were rejected (rejects.PREFIX): only the next digest reads it.
                s3.LifecycleRule(prefix="analytics/snapshots/rejects/", expiration=Duration.days(7),
                                 noncurrent_version_expiration=Duration.days(1)),
                # Copies of the sent digest (health.DIGEST_SENT_PREFIX) hold names and comments.
                s3.LifecycleRule(prefix="analytics/health/digest-sent/", expiration=Duration.days(7),
                                 noncurrent_version_expiration=Duration.days(1)),
            ] + [
                # A month of old versions, except the rebuildable files in the rules below.
                s3.LifecycleRule(
                    prefix=prefix,
                    noncurrent_version_expiration=Duration.days(30),
                    expired_object_delete_marker=True,
                ) for prefix in ("users/", "mod/", "ids/", "coop/", "limits/", "analytics/", "raw/",
                                 "cache/", "telemetry/", "builds/")
            ] + [
                # A day for the big files rewritten on every upload or every night. Each can be
                # rebuilt (tools/rebuild.py --stats-only, the nightly benchmark), and a month of
                # full copies outgrew the uploads. Where two rules match, S3 uses the shorter one.
                s3.LifecycleRule(prefix=prefix, noncurrent_version_expiration=Duration.days(1))
                for prefix in ("users/_stats", "cache/benchmark-uploads", "cache/pick-screens")
            ] + [
                # A stats recount (tools/rebuild.py) writes one file per player here, then deletes it.
                # On a versioned bucket a delete leaves the old copy and a marker behind.
                s3.LifecycleRule(prefix="rebuild-tmp/", noncurrent_version_expiration=Duration.days(1),
                                 expired_object_delete_marker=True),
            ],
        )
        if gamma:
            # Versioning was on here once; leaving it out of the template would not stop it.
            data_bucket.node.default_child.versioning_configuration = s3.CfnBucket.VersioningConfigurationProperty(
                status="Suspended")

        # Built static site (index.html, js/*.js, dashboard.css, game art).
        site_bucket = s3.Bucket(
            self, "SiteBucket",
            bucket_name=f"{name_prefix}-site",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        certificate = acm.Certificate.from_certificate_arn(
            self, "SiteCertificate", certificate_arn,
        )

        # Reused for the default behavior and the page behaviors below (same
        # object, not several calls) so the distribution binds one S3 origin / one OAC
        # for the site bucket instead of standing up a duplicate.
        site_origin = origins.S3BucketOrigin.with_origin_access_control(site_bucket)

        # Rewrites page URLs to /index.html, the SPA shell, which then renders
        # the page client-side (site/boot.js). Associated only on the page
        # behaviors below, not the default one, so it never runs for
        # asset/image requests and doesn't burn function invocations.
        page_url_rewrite_fn = cloudfront.Function(
            self, "ProfileUrlRewriteFunction",
            runtime=cloudfront.FunctionRuntime.JS_2_0,
            code=cloudfront.FunctionCode.from_inline(
                STEAM_GATE_CODE % (json.dumps(allowed_ids), json.dumps(session_key), '    request.uri = "/index.html";\n')
                if gamma else PAGE_URL_REWRITE_CODE),
        )
        # Everything that isn't a page: assets, art and users/* data.
        gate_associations = [
            cloudfront.FunctionAssociation(
                function=cloudfront.Function(
                    self, "SteamGateFunction",
                    runtime=cloudfront.FunctionRuntime.JS_2_0,
                    code=cloudfront.FunctionCode.from_inline(STEAM_GATE_CODE % (json.dumps(allowed_ids), json.dumps(session_key), "")),
                ),
                event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
            ),
        ] if gamma else None
        # Gamma caches nothing at the edge, so a deploy shows at once with no invalidation (each
        # invalidated path counts against the account's 1,000 free a month, prod's included).
        # Browsers still follow the files' own Cache-Control. Prod caches and invalidates on deploy.
        site_cache_policy = (cloudfront.CachePolicy.CACHING_DISABLED if gamma
                             else cloudfront.CachePolicy.CACHING_OPTIMIZED)
        page_behavior = cloudfront.BehaviorOptions(
            origin=site_origin,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            cache_policy=site_cache_policy,
            function_associations=[
                cloudfront.FunctionAssociation(
                    function=page_url_rewrite_fn,
                    event_type=cloudfront.FunctionEventType.VIEWER_REQUEST,
                ),
            ],
        )

        # CloudFront's standard access logs. CloudFront only writes these with
        # ACLs on, hence BUCKET_OWNER_PREFERRED. A gamma stack's go with it;
        # tools/visit_sources.py summarizes them.
        log_bucket = s3.Bucket(
            self, "AccessLogBucket",
            bucket_name=f"{name_prefix}-access-logs",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_PREFERRED,
            removal_policy=RemovalPolicy.DESTROY if gamma else RemovalPolicy.RETAIN,
            auto_delete_objects=gamma,
            # S3 server access logs of the data bucket (below) land under s3-data/ and
            # are only kept for two weeks: they exist to tell who made which requests.
            lifecycle_rules=[s3.LifecycleRule(prefix="s3-data/", expiration=Duration.days(14))],
        )
        # S3's log delivery writes with a bucket policy (the CloudFront logs above use ACLs).
        log_bucket.add_to_resource_policy(iam.PolicyStatement(
            sid="S3ServerAccessLogsDelivery",
            principals=[iam.ServicePrincipal("logging.s3.amazonaws.com")],
            actions=["s3:PutObject"],
            resources=[log_bucket.arn_for_objects("s3-data/*")],
            conditions={
                "StringEquals": {"aws:SourceAccount": self.account},
                # The bucket's name, not its ARN attribute: the bucket waits for this
                # policy, so pointing back at it would be a circular dependency.
                "ArnLike": {"aws:SourceArn": f"arn:aws:s3:::{name_prefix}-data"},
            },
        ))
        data_cfn = data_bucket.node.default_child
        data_cfn.logging_configuration = s3.CfnBucket.LoggingConfigurationProperty(
            destination_bucket_name=log_bucket.bucket_name,
            log_file_prefix=f"s3-data/{stage}-data/",
        )
        data_cfn.node.add_dependency(log_bucket.policy)

        data_origin = origins.S3BucketOrigin.with_origin_access_control(data_bucket)

        distribution = cloudfront.Distribution(
            self, "Distribution",
            enable_logging=True,
            log_bucket=log_bucket,
            log_file_prefix="site/",
            domain_names=[domain_name],
            certificate=certificate,
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=site_origin,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=site_cache_policy,
                function_associations=gate_associations,
            ),
            additional_behaviors={
                "users/*": cloudfront.BehaviorOptions(
                    origin=data_origin,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    # Disabled outright, not just short-TTL: a viewer landing right
                    # after an upload must see that upload, not a cached miss.
                    cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                    function_associations=gate_associations,
                ),
                # The mod's snapshot: the same file for everyone, replaced once a day, so
                # prod caches it for as long as each file's own Cache-Control says.
                "mod/*": cloudfront.BehaviorOptions(
                    origin=data_origin,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    cache_policy=site_cache_policy,
                    function_associations=gate_associations,
                ),
                "u/*": page_behavior,
                # Exact paths, not "<name>*", so a page can't catch an asset
                # that starts with the same letters; the second is /<name>/.
                **{pattern: page_behavior for name in SITE_PAGES for pattern in (name, f"{name}/")},
                # Each What's new post's own link; boot.js shows the page at that post.
                **{f"{name}/*": page_behavior for name in POST_PAGES},
            },
        )

        hosted_zone = route53.HostedZone.from_hosted_zone_attributes(
            self, "HostedZone",
            hosted_zone_id=hosted_zone_id,
            zone_name=domain_name,
        )
        route53.ARecord(
            self, "SiteAliasRecord",
            zone=hosted_zone,
            target=route53.RecordTarget.from_alias(route53_targets.CloudFrontTarget(distribution)),
        )

        ingest_code = lambda_.Code.from_asset(
            str(INGEST_DIR),
            # Local-only bundling; the image is never pulled because
            # try_bundle always succeeds.
            bundling=BundlingOptions(
                image=DockerImage.from_registry("unused"),
                local=_CopyIngestSources(),
            ),
            # Hash the sources that end up in the bundle, including
            # run.py, so a parser change alone still redeploys.
            asset_hash=_ingest_asset_hash(),
        )

        # The site's /auth/* behind CloudFront (session.py): Steam sign-in, then per upload
        # the rate limits and a presigned POST for one new raw/ object (it never sees the
        # upload), and on prod the feedback notes. On gamma, sign-in and feedback are
        # GammaAuthFunction's and only /auth/upload comes here.
        ingest_log_group = logs.LogGroup(
            self, "IngestLogGroup",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        ingest_fn = lambda_.Function(
            self, "IngestFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=ingest_code,
            timeout=Duration.seconds(15),
            memory_size=256,
            log_group=ingest_log_group,
            reserved_concurrent_executions=INGEST_CONCURRENCY,
            environment={
                "DATA_BUCKET": data_bucket.bucket_name,
                # The website's way in only: /mod is the mod function's.
                "ENTRY": "site",
                # Sign-ins return here, and POSTs must come from here.
                "SITE_ORIGIN": f"https://{domain_name}",
                # Only the fingerprint: the header's value is checked against it, and the
                # secret itself stays out of the function's readable configuration.
                "ORIGIN_VERIFY_SHA256": hashlib.sha256(origin_secret.encode()).hexdigest(),
                # The Function URL is reachable directly, past CloudFront's
                # gate, so the handler checks the signed-in account itself.
                **({"ALLOWED_STEAM_IDS": ",".join(allowed_ids),
                    "SESSION_SECRET_PARAM_NAME": GAMMA_SESSION_KEY_PARAM_NAME,
                    "SESSION_SECRET_SHA256": hashlib.sha256(session_key.encode()).hexdigest(),
                    "GAMMA_ORIGIN": f"https://{domain_name}",
                    **({"UPLOAD_CHECK_STEAM_ID": upload_check_id} if upload_check_id else {})} if gamma else {
                    "SESSION_SECRET_PARAM_NAME": SESSION_KEY_PARAM_NAME,
                    # Feedback: prod writes and reads prod's notes only; only the owner is an admin.
                    "FEEDBACK_TABLE": FEEDBACK_TABLE, "FEEDBACK_ENV": "prod", "FEEDBACK_READ_ENVS": "prod",
                    "ADMIN_STEAM_IDS": owner_id,
                    "STEAM_API_KEY_PARAM_NAME": STEAM_API_KEY_PARAM_NAME}),
            },
        )
        # Read/write covers the limits, the slug lookup, and signing the
        # upload form (a presigned POST acts with this role's permissions).
        data_bucket.grant_read_write(ingest_fn)

        # Merges each upload into its player's profile, run by S3 as the
        # upload lands. It goes a month at a time, so only the months an
        # upload touches are ever in memory: 667 runs took 7.8 s and 155 MB
        # live, and the profile's size doesn't matter.
        process_log_group = logs.LogGroup(
            self, "ProcessLogGroup",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        # Lambda calls this directly (no queue, so nothing costs anything
        # while uploads work) once an upload has failed every retry, by error
        # or timeout: it tells the uploader's page, logs it, and emails you. The raw/
        # object is kept, so the upload can be processed again once whatever
        # broke is fixed.
        failure_log_group = logs.LogGroup(
            self, "ProcessFailureLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        failure_fn = lambda_.Function(
            self, "ProcessFailureFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.failure_handler",
            code=ingest_code,
            timeout=Duration.seconds(15),
            log_group=failure_log_group,
            environment={"DATA_BUCKET": data_bucket.bucket_name},
        )
        data_bucket.grant_read_write(failure_fn, "users/_uploads/*")
        # Prod emails you about each one. AWS sends a confirmation email first:
        # nothing arrives until the link in it is clicked. Gamma publishes to a
        # topic nobody subscribes to.
        alert_topic = sns.Topic(self, "AlertTopic")
        if not gamma:  # the test site never emails: its topic has no one on it
            alert_topic.add_subscription(subscriptions.EmailSubscription(alert_email))
        alert_topic.grant_publish(failure_fn)
        failure_fn.add_environment("ALERT_TOPIC_ARN", alert_topic.topic_arn)
        # S3 invokes this directly. No queue in between: Lambda polling one
        # costs SQS requests even while nothing is uploaded. How many copies
        # run at once is capped by PROCESS_CONCURRENCY, which is also the cost cap:
        # 1 GB for up to 5 minutes a run. The sign-in and per-IP limits in
        # authorize() gate every upload, and the kill switch below is the backstop.
        process_fn = lambda_.Function(
            self, "ProcessFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.process_handler",
            code=ingest_code,
            # A 20,000-run upload took ~50 s on a desktop; Lambda's CPU at this
            # size is slower. Only an upload that big ever runs this long.
            timeout=Duration.minutes(5),
            memory_size=1024,
            log_group=process_log_group,
            environment={"DATA_BUCKET": data_bucket.bucket_name},
            retry_attempts=2,
            on_failure=lambda_destinations.LambdaDestination(failure_fn),
            reserved_concurrent_executions=PROCESS_CONCURRENCY,
        )
        data_bucket.grant_read_write(process_fn)  # and delete: junk uploads aren't kept
        # Uploads arrive as form POSTs (presign_post); PUT is kept for writing
        # one by hand. A bucket-to-bucket copy is neither,
        # so copying uploads that were already processed doesn't run them again.
        for event in (s3.EventType.OBJECT_CREATED_POST, s3.EventType.OBJECT_CREATED_PUT):
            data_bucket.add_event_notification(
                event,
                s3n.LambdaDestination(process_fn),
                s3.NotificationKeyFilter(prefix="raw/"),
            )

        # CloudFormation can't create a SecureString with a real value baked
        # into the template, so the parameter itself is created out-of-band
        # via the AWS CLI -- CDK only imports it by name to grant read access.
        # Only the process function asks Steam for names.
        steam_api_key_param = ssm.StringParameter.from_secure_string_parameter_attributes(
            self, "SteamApiKeyParam",
            parameter_name=STEAM_API_KEY_PARAM_NAME,
        )
        steam_api_key_param.grant_read(process_fn)
        # kms.Alias.from_alias_name(...).grant_decrypt() is a documented CDK
        # no-op -- it can't resolve the alias to a real key ARN without a live
        # account lookup, so no grant is ever emitted. Build the alias ARN
        # from stack tokens instead (no lookup needed) and grant explicitly.
        process_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt"],
                resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
            )
        )
        process_fn.add_environment("STEAM_API_KEY_PARAM_NAME", STEAM_API_KEY_PARAM_NAME)

        # Rebuilding profiles and the site stats next to the data (tools/rebuild.py), where
        # an S3 round trip is ~10-20 ms, not ~90 ms from a laptop. Invoked by hand only: no
        # trigger, no URL. The worker rebuilds one player's profile; a function can't be
        # granted invoke on itself, so the coordinator is a second function that fans the
        # players out to it and then recounts the stats.
        rebuild_worker_log_group = logs.LogGroup(
            self, "RebuildWorkerLogGroup",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        rebuild_worker_fn = lambda_.Function(
            self, "RebuildWorkerFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.rebuild_worker_handler",
            code=ingest_code,
            timeout=Duration.minutes(5),
            # A heavy player's raw uploads unzip to hundreds of MB of JSON, some of it a
            # single 11 MB line. The rebuild keeps no telemetry in memory now, so the
            # heaviest player fits easily. 1,769 MB is where Lambda gives one full vCPU,
            # and the work is CPU-bound, so this costs about the same as less memory
            # running for longer.
            memory_size=1769,
            log_group=rebuild_worker_log_group,
            reserved_concurrent_executions=REBUILD_WORKERS,
            # Someone whose runs were all held gets a profile made from their raw
            # uploads, which asks Steam for their name: the process function's key.
            environment={"DATA_BUCKET": data_bucket.bucket_name,
                         "STEAM_API_KEY_PARAM_NAME": STEAM_API_KEY_PARAM_NAME},
        )
        data_bucket.grant_read_write(rebuild_worker_fn)
        steam_api_key_param.grant_read(rebuild_worker_fn)
        rebuild_worker_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt"],
                resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
            )
        )
        rebuild_log_group = logs.LogGroup(
            self, "RebuildLogGroup",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        rebuild_fn = lambda_.Function(
            self, "RebuildFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.rebuild_handler",
            code=ingest_code,
            timeout=Duration.minutes(15),
            memory_size=1769,  # merging the players' stat tallies is CPU; 1,769 MB is one full vCPU
            log_group=rebuild_log_group,
            reserved_concurrent_executions=1,  # the coordinator: one rebuild at a time
            environment={
                "DATA_BUCKET": data_bucket.bucket_name,
                "REBUILD_WORKER_FUNCTION": rebuild_worker_fn.function_name,
                # Workers in flight at once: a few under the worker function's own reserved
                # concurrency, which is the hard ceiling and leaves uploads' caps untouched.
                "REBUILD_PARALLEL": str(REBUILD_WORKERS - REBUILD_HEADROOM),
            },
        )
        data_bucket.grant_read_write(rebuild_fn)
        rebuild_worker_fn.grant_invoke(rebuild_fn)

        if not gamma:
            # Prod's sign-in key, and feedback's Steam names (looked up with the Web API key).
            ssm.StringParameter.from_secure_string_parameter_attributes(
                self, "SessionKeyParam", parameter_name=SESSION_KEY_PARAM_NAME,
            ).grant_read(ingest_fn)
            steam_api_key_param.grant_read(ingest_fn)
            ingest_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
                )
            )
            feedback_access(self, ingest_fn.role, read=("prod", "counter"), write=("prod", "counter"))

        # The game mod's way in: POST /mod, /mod/runs and /mod/feedback, open to any Steam
        # account. Same code as the ingest function, but a function of its
        # own, so it can be shut off alone without taking the website's
        # uploads with it (README "Mod uploads"):
        #   aws lambda put-function-concurrency --reserved-concurrent-executions 0
        # The kill switch below throttles it too. Its standing cap is MOD_CONCURRENCY;
        # to turn it back on after setting 0, restore the cap:
        #   aws lambda put-function-concurrency --function-name <fn> --reserved-concurrent-executions <cap>
        # It needs the key, to ask Steam whose ticket it was handed.
        mod_log_group = logs.LogGroup(
            self, "ModIngestLogGroup",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        mod_fn = lambda_.Function(
            self, "ModIngestFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=ingest_code,
            timeout=Duration.seconds(15),
            memory_size=256,
            log_group=mod_log_group,
            reserved_concurrent_executions=MOD_CONCURRENCY,
            environment={
                "DATA_BUCKET": data_bucket.bucket_name,
                "ENTRY": "mod",
                "STEAM_API_KEY_PARAM_NAME": STEAM_API_KEY_PARAM_NAME,
                "FEEDBACK_TABLE": FEEDBACK_TABLE,
                "FEEDBACK_ENV": stage,
                "FEEDBACK_ORIGIN": f"https://{domain_name}",
                "ADMIN_STEAM_IDS": owner_id,
                **({"ALLOWED_STEAM_IDS": ",".join(allowed_ids)} if gamma else {}),
            },
        )
        data_bucket.grant_read_write(mod_fn)
        feedback_access(self, mod_fn.role, read=(stage, "counter"), write=(stage, "counter"))
        steam_api_key_param.grant_read(mod_fn)
        mod_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt"],
                resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
            )
        )
        # The game calls it directly, not a browser: no CORS.
        mod_fn_url = mod_fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)

        # The handler logs one JSON line per request, marked "via": "mod" on
        # this path. Count them, and email when there are too many.
        from_mod = logs.FilterPattern.string_value("$.via", "=", "mod")
        mod_alarms = {
            "ModRequests": (from_mod, MOD_REQUESTS_ALARM, "Mod upload requests are coming in fast"),
            "ModRefusals": (
                # Refused or failing: 401, 403, any 5xx, and 429 unless it is the
                # mod's own 5-second cooldown (ordinary). 400 and 409 stay out.
                logs.FilterPattern.all(from_mod, logs.FilterPattern.any(
                    logs.FilterPattern.number_value("$.status", "=", 401),
                    logs.FilterPattern.number_value("$.status", "=", 403),
                    logs.FilterPattern.number_value("$.status", ">=", 500),
                    logs.FilterPattern.all(
                        logs.FilterPattern.number_value("$.status", "=", 429),
                        logs.FilterPattern.string_value("$.code", "!=", "cooldown")))),
                MOD_REFUSALS_ALARM, "Mod upload requests are being refused or failing",
            ),
        }
        # Prod only: gamma's mod traffic is testing.
        for name, (pattern, (threshold, period), what) in (mod_alarms.items() if not gamma else ()):
            metric = logs.MetricFilter(
                self, f"{name}Filter",
                log_group=mod_log_group,
                filter_pattern=pattern,
                metric_namespace=name_prefix,
                metric_name=name,
            ).metric(statistic="Sum", period=period)
            cloudwatch.Alarm(
                self, f"{name}Alarm",
                metric=metric,
                threshold=threshold,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                # No requests at all is the normal state, not missing data.
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=f"{what} on {domain_name}: {threshold} or more in "
                                  f"{period.to_minutes()} minutes. Details are in ModIngestLogGroup.",
            ).add_alarm_action(cloudwatch_actions.SnsAction(alert_topic))

        # The site's /auth/upload logs one JSON line per request too, marked "via": "site".
        # Prod only: gamma's smoke test and reviewers are testing.
        if not gamma:
            site_threshold, site_period = SITE_UPLOAD_REFUSALS_ALARM
            site_refusals = logs.MetricFilter(
                self, "SiteUploadRefusalsFilter",
                log_group=ingest_log_group,
                filter_pattern=logs.FilterPattern.all(
                    logs.FilterPattern.string_value("$.via", "=", "site"),
                    logs.FilterPattern.number_value("$.status", ">=", 400),
                    logs.FilterPattern.string_value("$.code", "!=", "cooldown"),
                    logs.FilterPattern.string_value("$.code", "!=", "conflict")),
                metric_namespace=name_prefix,
                metric_name="SiteUploadRefusals",
            ).metric(statistic="Sum", period=site_period)
            cloudwatch.Alarm(
                self, "SiteUploadRefusalsAlarm",
                metric=site_refusals,
                threshold=site_threshold,
                evaluation_periods=1,
                comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
                alarm_description=f"The site's /auth/upload is refusing signed-in players on {domain_name}: "
                                  f"{site_threshold} or more in {site_period.to_minutes()} minutes. "
                                  "Details are in IngestLogGroup.",
            ).add_alarm_action(cloudwatch_actions.SnsAction(alert_topic))

        # Every morning at 8 AM Central, an email (SES: HTML tables, plain text beside
        # them) of the day's uploads: who added how many runs, new players, failures,
        # the site's totals. It
        # reads the upload results the bucket already keeps for a week, so
        # nothing new is recorded. Prod only: gamma's uploads are testing.
        # Below them, the new feedback on prod and on gamma (Mondays: the open,
        # incoming and resolved counts), so feedback never sends an email of its own.
        # It also keeps the day's adoption numbers (players, by site and mod): a row
        # in the adoption table, kept for good, and the same as metrics for the dashboard.
        # Last, the page views: it counts the day's view pings in the access logs
        # (site/boot.js, views.py) and keeps the counts in analytics/views/.
        if not gamma:
            # One small row a day. Provisioned at 1/1, inside DynamoDB's always-free 25,
            # and kept if the stack is ever deleted.
            adoption_table = dynamodb.Table(
                self, "AdoptionTable",
                table_name="slay-my-stats-adoption",
                partition_key=dynamodb.Attribute(name="day", type=dynamodb.AttributeType.STRING),
                billing_mode=dynamodb.BillingMode.PROVISIONED,
                read_capacity=1, write_capacity=1,
                deletion_protection=True,
                # 35 days of restore history, like the feedback table; a few KB costs nothing.
                point_in_time_recovery=True,
                removal_policy=RemovalPolicy.RETAIN,
            )
            # The digest goes by SES, so it can carry HTML tables (SNS email is text only).
            # The domain is verified through its DKIM records in the hosted zone; while the
            # account is in the SES sandbox the recipient must be verified too, which sends
            # alert_email a one-time confirmation link. Alerts stay on SNS.
            digest_from = ses.EmailIdentity(
                self, "DigestDomainIdentity",
                identity=ses.Identity.public_hosted_zone(hosted_zone),
            )
            digest_to = ses.EmailIdentity(
                self, "DigestRecipientIdentity",
                identity=ses.Identity.email(alert_email),
            )
            digest_log_group = logs.LogGroup(
                self, "DigestLogGroup",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            )
            digest_fn = lambda_.Function(
                self, "DigestFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="handler.digest_handler",
                code=ingest_code,
                timeout=Duration.seconds(180),  # the Health section reads logs for up to ~65 s (health.py budgets)
                memory_size=256,
                log_group=digest_log_group,
                environment={"DATA_BUCKET": data_bucket.bucket_name, "SITE_DOMAIN": domain_name,
                             "ALERT_TOPIC_ARN": alert_topic.topic_arn, "FEEDBACK_TABLE": FEEDBACK_TABLE,
                             "FEEDBACK_DIGEST_SITES": f"prod=https://{DOMAIN_NAME}",
                             "ADOPTION_TABLE": adoption_table.table_name,
                             # Page views (views.py): the site's access logs, one day's at a time.
                             "ACCESS_LOG_BUCKET": log_bucket.bucket_name,
                             "ACCESS_LOG_PREFIX": f"site/{distribution.distribution_id}.",
                             # The Health section (health.py): the burst alarm is the kill-switch budget's spend.
                             "KILL_SWITCH_BUDGET_NAME": budget_name,
                             # The HTML email (digest_html.py); SNS text if SES refuses.
                             "DIGEST_FROM": f"digest@{domain_name}", "DIGEST_TO": alert_email},
            )
            digest_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["budgets:ViewBudget"],
                resources=[f"arn:{self.partition}:budgets::{self.account}:budget/{budget_name}"],
            ))
            digest_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ses:SendEmail"],
                resources=[digest_from.email_identity_arn, digest_to.email_identity_arn],
            ))
            adoption_table.grant(digest_fn, "dynamodb:PutItem")
            digest_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["cloudwatch:PutMetricData"], resources=["*"],  # it takes no resource
                conditions={"StringEquals": {"cloudwatch:namespace": name_prefix}},
            ))
            feedback_access(self, digest_fn.role, read=("prod",))
            data_bucket.grant_read(digest_fn, "users/*")
            data_bucket.grant_read(digest_fn, "analytics/*")
            data_bucket.grant_put(digest_fn, "analytics/views/*")
            data_bucket.grant_put(digest_fn, "analytics/health/*")  # its own last run
            data_bucket.grant_read(digest_fn, "mod/v1/picks.json.gz")  # its age: the pick model's daily refresh
            log_bucket.grant_read(digest_fn, "site/*")
            alert_topic.grant_publish(digest_fn)
            scheduler.Schedule(
                self, "DigestSchedule",
                schedule=scheduler.ScheduleExpression.cron(
                    minute="0", hour="8", time_zone=TimeZone.AMERICA_CHICAGO),
                target=scheduler_targets.LambdaInvoke(digest_fn),
                description=f"Daily upload digest for {domain_name}",
            )
            benchmark_fn = lambda_.Function(
                self, "BenchmarkFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="benchmark.refresh",
                code=ingest_code,
                # A run with an empty cache (first deploy, or after a parsing change) reads every
                # upload, which took over 5 minutes at 512 MB on 2026-12-01. Such a run holds every
                # upload's parsed runs at once and ran out of memory at 1024 MB on 2026-12-06. A full
                # read peaked at 810 MB at 20,400 runs on 2026-12-30, and a linear estimate reaches
                # 2048 MB near 50,000 runs. It hands off to a new invocation when a read runs short of time.
                timeout=Duration.minutes(15),
                memory_size=2048,
                environment={"DATA_BUCKET": data_bucket.bucket_name},
            )
            benchmark_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["s3:ListBucket"], resources=[data_bucket.bucket_arn],
            ))
            # A rebuild too long for one invocation invokes this function again (benchmark.hand_off).
            # Its own policy: in the role's default one the function would depend on its own ARN.
            iam.Policy(self, "BenchmarkSelfInvoke", roles=[benchmark_fn.role], statements=[iam.PolicyStatement(
                actions=["lambda:InvokeFunction"], resources=[benchmark_fn.function_arn],
            )])
            data_bucket.grant_read(benchmark_fn, "raw/*")
            data_bucket.grant_read(benchmark_fn, "ids/*")
            data_bucket.grant_read(benchmark_fn, "users/*")
            data_bucket.grant_read_write(benchmark_fn, "users/_fight-demand.json.gz")
            data_bucket.grant_read(benchmark_fn, "telemetry/*")  # the showcase's turn tabs
            data_bucket.grant_read_write(benchmark_fn, "users/_showcase.json.gz")
            data_bucket.grant_read_write(benchmark_fn, "users/_op-runs.json.gz")  # the OP runs page
            data_bucket.grant_read_write(benchmark_fn, "users/_hall.json.gz")  # the Hall of Fame page
            data_bucket.grant_read_write(benchmark_fn, "cache/benchmark-uploads.json.gz")  # parsed uploads
            data_bucket.grant_read_write(benchmark_fn, "mod/v1/*")  # the mod's snapshot
            # The mod's pick model (train.py), trained from the pick screens the benchmark just
            # saved and started by it, so it never reads a stale file. 2 GB for the boosted trees'
            # held-out passes (8 folds, 3 seeds), the 15 minutes' worth of Lambda's ceiling in case.
            pick_layer = lambda_.LayerVersion(
                self, "PickModelLayer",
                code=lambda_.Code.from_asset(
                    str(PICK_DIR),
                    bundling=BundlingOptions(image=DockerImage.from_registry("unused"), local=_BuildPickLayer()),
                    # The build inputs are the whole identity, not the folder it is built beside.
                    asset_hash=pick_layer_key(),
                ),
                compatible_runtimes=[lambda_.Runtime.PYTHON_3_12],
            )
            pick_log_group = logs.LogGroup(
                self, "PickModelLogGroup",
                retention=logs.RetentionDays.ONE_WEEK,
                removal_policy=RemovalPolicy.DESTROY,
            )
            pick_fn = lambda_.Function(
                self, "PickModelFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="train.handler",
                code=lambda_.Code.from_asset(
                    str(PICK_DIR),
                    bundling=BundlingOptions(image=DockerImage.from_registry("unused"), local=_CopyPickSources()),
                    asset_hash=_pick_asset_hash(),
                ),
                layers=[pick_layer],
                timeout=Duration.minutes(15),
                memory_size=2048,
                log_group=pick_log_group,
                environment={"DATA_BUCKET": data_bucket.bucket_name},
            )
            data_bucket.grant_read(pick_fn, "cache/pick-screens.json.gz")
            data_bucket.grant_write(pick_fn, "mod/v1/picks.json.gz")
            data_bucket.grant_write(pick_fn, "cache/pick-models/*")
            pick_fn.grant_invoke(benchmark_fn)
            benchmark_fn.add_environment("PICK_MODEL_FUNCTION", pick_fn.function_name)
            data_bucket.grant_read_write(benchmark_fn, "cache/pick-screens.json.gz")
            scheduler.Schedule(
                self, "BenchmarkSchedule",
                schedule=scheduler.ScheduleExpression.cron(
                    minute="30", hour="4", time_zone=TimeZone.AMERICA_CHICAGO),
                target=scheduler_targets.LambdaInvoke(benchmark_fn),
                description="Refresh the fight benchmark from production uploads",
            )
            # The digest's Health section counts what each function logged as failed quietly
            # (health.py): FilterLogEvents on exactly these log groups, nothing else.
            health_groups = {"Ingest": ingest_log_group, "Process": process_log_group, "Mod": mod_log_group,
                             "Rebuild": rebuild_log_group, "RebuildWorker": rebuild_worker_log_group,
                             "Benchmark": benchmark_fn.log_group, "PickModel": pick_log_group}
            spec = []  # "Label=<log group>,Label=<log group>", the names being tokens until deploy
            for n, (label, group) in enumerate(health_groups.items()):
                spec += [("," if n else "") + f"{label}=", group.log_group_name]
            digest_fn.add_environment("HEALTH_LOG_GROUPS", Fn.join("", spec))
            digest_fn.add_environment("HEALTH_PICKS_FRESHNESS", "1")
            digest_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["logs:FilterLogEvents"],
                resources=[g.log_group_arn for g in health_groups.values()],
            ))

        # No API Gateway: the handler checks the session itself, so a bare
        # public Function URL is enough and one less moving part. Pages reach
        # it through CloudFront's auth/ behaviors below, on the site's own
        # origin, so it needs no CORS.
        fn_url = ingest_fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)
        # CloudFront-Viewer-Address (the rate limit's address) is among the viewer headers this
        # policy forwards; the Host header isn't, since the Function URL answers only its own.
        # x-origin-verify vouches for that address (see viewer_ip in the handler).
        # Behaviors match in the order they're added, so gamma's auth/upload and auth/upload-report go before auth/*.
        def auth_behavior(path, url):
            distribution.add_behavior(
                path, origins.HttpOrigin(Fn.select(2, Fn.split("/", url)),
                                         custom_headers={"x-origin-verify": origin_secret}),
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
            )
        auth_behavior("auth/upload" if gamma else "auth/*", fn_url.url)
        if gamma:  # prod's auth/* already covers the upload page's stall report
            auth_behavior("auth/upload-report", fn_url.url)

        if gamma:
            auth_fn = lambda_.Function(
                self, "GammaAuthFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="handler.gamma_auth_handler",
                code=ingest_code,
                timeout=Duration.seconds(15),
                memory_size=256,
                environment={
                    "ALLOWED_STEAM_IDS": ",".join(allowed_ids),
                    "SESSION_SECRET_PARAM_NAME": GAMMA_SESSION_KEY_PARAM_NAME,
                    "SESSION_SECRET_SHA256": hashlib.sha256(session_key.encode()).hexdigest(),
                    "GAMMA_ORIGIN": f"https://{domain_name}",
                    "DATA_BUCKET": data_bucket.bucket_name,
                    "PROD_DATA_BUCKET": PROD_DATA_BUCKET,
                    "STEAM_API_KEY_PARAM_NAME": STEAM_API_KEY_PARAM_NAME,
                    # Feedback: gamma writes gamma notes and reads prod's too; only the
                    # owner is an admin.
                    "FEEDBACK_TABLE": FEEDBACK_TABLE,
                    "FEEDBACK_ENV": "gamma",
                    "FEEDBACK_READ_ENVS": "gamma,prod",
                    "ADMIN_STEAM_IDS": owner_id,
                },
            )
            auth_url = auth_fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)
            feedback_access(self, auth_fn.role, read=("gamma", "prod", "counter"), write=("gamma", "counter"))
            # Feedback shows authors and resolvers by Steam name, looked up with the Web API key
            # (Steam's public profile page is unreliable from AWS addresses).
            steam_api_key_param.grant_read(auth_fn)
            # Gamma's sign-in key (also read by the ingest function, which checks the session).
            gamma_key_param = ssm.StringParameter.from_secure_string_parameter_attributes(
                self, "GammaSessionKeyParam", parameter_name=GAMMA_SESSION_KEY_PARAM_NAME,
            )
            gamma_key_param.grant_read(auth_fn)
            gamma_key_param.grant_read(ingest_fn)
            ingest_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
                )
            )
            # Notes link their author's profile page, found by reading ids/<steam> and the profile
            # blob in the bucket of the note's own site (gamma's, or prod's for prod notes).
            # Read-only and only those prefixes: no ListBucket, _uploads or raw/.
            auth_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["s3:GetObject"],
                    resources=[f"arn:aws:s3:::{bucket}/{prefix}"
                               for bucket in (data_bucket.bucket_name, PROD_DATA_BUCKET)
                               for prefix in ("ids/*", "users/*")],
                )
            )
            auth_fn.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["kms:Decrypt"],
                    resources=[self.format_arn(service="kms", resource="alias", resource_name="aws/ssm")],
                )
            )

            auth_behavior("auth/*", auth_url.url)

        # Kill switch: budget breach -> SNS -> small Lambda that sets the ingest,
        # mod and process functions' reserved concurrency to 0, so every further
        # request or upload is throttled before it runs. Budgets only evaluate a few times a day, so
        # this bounds a sustained attack rather than stopping it instantly.
        # Undo manually by restoring each function's cap, not by deleting it (that would
        # remove the cost cap too): aws lambda put-function-concurrency --function-name <fn>
        # --reserved-concurrent-executions <cap>. A later deploy does not reset a
        # kill-switched function unless the cap value in this template changes.
        kill_switch_topic = sns.Topic(self, "KillSwitchTopic")
        kill_switch_topic.add_to_resource_policy(
            iam.PolicyStatement(
                actions=["sns:Publish"],
                principals=[iam.ServicePrincipal("budgets.amazonaws.com")],
                resources=[kill_switch_topic.topic_arn],
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            )
        )

        kill_switch_log_group = logs.LogGroup(
            self, "KillSwitchLogGroup",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )
        kill_switch_fn = lambda_.Function(
            self, "KillSwitchFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="index.lambda_handler",
            code=lambda_.Code.from_inline(KILL_SWITCH_CODE),
            timeout=Duration.seconds(10),
            memory_size=128,
            log_group=kill_switch_log_group,
            environment={"TARGET_FUNCTION_NAMES": ",".join(
                f.function_name for f in ((ingest_fn, mod_fn, process_fn, auth_fn) if gamma else (ingest_fn, mod_fn, process_fn)))},
        )
        kill_switch_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:PutFunctionConcurrency"],
                resources=[f.function_arn for f in ((ingest_fn, mod_fn, process_fn, auth_fn) if gamma else (ingest_fn, mod_fn, process_fn))],
            )
        )
        kill_switch_fn.add_event_source(lambda_event_sources.SnsEventSource(kill_switch_topic))

        # Prod only. CloudWatch's free tier is 10 alarm metrics per account, and an alarm on
        # metric math (or a Metrics Insights query) pays for every metric inside it, so each alarm
        # here watches one metric: the three log-metric alarms above, the two CloudFront ones
        # (edge_alarms_stack), and these five make all ten. LambdaErrors can't use Lambda's own
        # region-wide Errors metric: gamma's functions feed it too, and a gamma test paged the
        # owner. Instead a metric filter on each prod function's log group counts the failures
        # the function logged (PROD_LAMBDA_ERROR_TERMS) into one custom metric. That misses a failure
        # that leaves no log (a function that never ran, say), which Errors would have counted.
        # LambdaThrottles can't use Lambda's region-wide metric either, and a throttled call never
        # runs, so it leaves nothing in a log to count: every 5 minutes ThrottleWatch reads each
        # prod function's own Throttles and logs the count, 0 included. To put either alarm, LambdaErrors or
        # LambdaThrottles, back on Lambda's own region-wide metric, git revert the commit that moved
        # that alarm off it (the log filters for LambdaErrors, the throttle watch for LambdaThrottles)
        # and redeploy. Each alarm depends on its filters, so CloudFormation creates the filters first;
        # on a rollback the alarm reverts first and the filters are deleted after it.
        if not gamma:
            five = Duration.minutes(5)
            watch_log_group = logs.LogGroup(
                self, "ThrottleWatchLogGroup",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            )
            watch_fn = lambda_.Function(
                self, "ThrottleWatchFunction",
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler="throttle_watch.lambda_handler",
                code=ingest_code,
                timeout=Duration.seconds(60),
                memory_size=128,
                log_group=watch_log_group,
                reserved_concurrent_executions=1,  # one state, one run at a time
                # The next run makes up for a missed one.
                retry_attempts=0,
                max_event_age=Duration.minutes(5),
                environment={"WATERMARK_PARAM_NAME": THROTTLE_WATCH_PARAM_NAME},
            )
            watch_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["cloudwatch:GetMetricStatistics"], resources=["*"],  # it takes no resource
            ))
            watch_fn.add_to_role_policy(iam.PolicyStatement(
                actions=["ssm:GetParameter", "ssm:PutParameter"],
                resources=[self.format_arn(service="ssm", resource="parameter",
                                           resource_name=THROTTLE_WATCH_PARAM_NAME.lstrip("/"))],
            ))
            throttle_schedule = scheduler.Schedule(
                self, "ThrottleWatchSchedule",
                schedule=scheduler.ScheduleExpression.rate(five),
                target=scheduler_targets.LambdaInvoke(watch_fn, retry_attempts=0),
                description=f"Look for throttled prod functions on {domain_name}",
            )
            throttled = logs.MetricFilter(
                self, "ProdThrottlesFilter", log_group=watch_log_group,
                filter_pattern=logs.FilterPattern.number_value(f"$.{PROD_THROTTLES_KEY}", ">=", 0),
                metric_value=f"$.{PROD_THROTTLES_KEY}",
                metric_namespace=name_prefix, metric_name=PROD_THROTTLES_METRIC,
            )
            throttle_schedule.node.add_dependency(throttled)  # no run before its count is picked up
            # The alarm counts missing data as breaching: give it one 0 when it is created, so
            # the first deploy doesn't email before the watch has run.
            first_datapoint = cr.AwsCustomResource(
                self, "ProdThrottlesFirstDatapoint",
                install_latest_aws_sdk=False,
                on_create=cr.AwsSdkCall(
                    service="CloudWatch", action="putMetricData",
                    parameters={"Namespace": name_prefix,
                                "MetricData": [{"MetricName": PROD_THROTTLES_METRIC, "Value": 0}]},
                    physical_resource_id=cr.PhysicalResourceId.of("prod-throttles-first-datapoint"),
                ),
                policy=cr.AwsCustomResourcePolicy.from_statements([iam.PolicyStatement(
                    actions=["cloudwatch:PutMetricData"], resources=["*"],  # it takes no resource
                    conditions={"StringEquals": {"cloudwatch:namespace": name_prefix}},
                )]),
            )
            prod_log_groups = (ingest_log_group, mod_log_group, process_log_group, failure_log_group,
                               rebuild_log_group, rebuild_worker_log_group, kill_switch_log_group,
                               digest_log_group, pick_log_group, benchmark_fn.log_group, watch_log_group)
            prod_failures = [
                logs.MetricFilter(
                    self, f"ProdLambdaErrorsFilter{n}", log_group=group,
                    filter_pattern=logs.FilterPattern.any_term(*PROD_LAMBDA_ERROR_TERMS),
                    metric_namespace=name_prefix, metric_name=PROD_ERRORS_METRIC,
                ) for n, group in enumerate(prod_log_groups)]
            def feedback_metric(name):
                return cloudwatch.Metric(namespace="AWS/DynamoDB", metric_name=name, statistic="Sum",
                                         period=five, dimensions_map={"TableName": FEEDBACK_TABLE})
            bucket_size = cloudwatch.Metric(
                namespace="AWS/S3", metric_name="BucketSizeBytes", statistic="Maximum",
                period=Duration.days(1),
                dimensions_map={"BucketName": data_bucket.bucket_name, "StorageType": "StandardStorage"})
            # (name, metric, threshold, what)
            alarms = (
                ("LambdaErrors", prod_failures[0].metric(statistic="Sum", period=five), 1,
                 "A prod function is failing (an uncaught error, a timeout or out of memory)"),
                ("LambdaThrottles", throttled.metric(statistic="Sum", period=Duration.minutes(15)), 1,
                 "A prod function is being turned away (kill switch, a function's own cap or the account "
                 "limit), or the throttle watch stopped reporting,"),
                ("FeedbackWriteThrottles", feedback_metric("WriteThrottleEvents"), 1,
                 "Feedback can't be saved (table write capacity)"),
                ("FeedbackReadThrottles", feedback_metric("ReadThrottleEvents"), 1,
                 "Feedback can't be read (table read capacity)"),
                # S3 reports its size once a day. 24 MB on 2026-11-17, 1.2 GB on 2026-12-22 (about half
                # of it old versions). raw/ and telemetry/ grow about 14 MB a day; the free tier is 5 GB.
                ("DataBucketSize", bucket_size, DATA_BUCKET_ALARM_BYTES,
                 f"The data bucket is past {DATA_BUCKET_ALARM_BYTES // 2**30} GiB"),
            )
            for name, metric, threshold, what in alarms:
                alarm = cloudwatch.Alarm(
                    self, f"{name}Alarm", metric=metric, threshold=threshold, evaluation_periods=1,
                    comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                    # The throttle watch reports every run, so silence there is itself the problem.
                    treat_missing_data=(cloudwatch.TreatMissingData.BREACHING if name == "LambdaThrottles"
                                        else cloudwatch.TreatMissingData.NOT_BREACHING),
                    alarm_description=f"{what} on {domain_name}. Dashboard: {name_prefix}." + (
                        f" The function is named in log group {watch_log_group.log_group_name}."
                        if name == "LambdaThrottles" else ""),
                )
                alarm.add_alarm_action(cloudwatch_actions.SnsAction(alert_topic))
                if name == "LambdaErrors":
                    for f in prod_failures:
                        alarm.node.add_dependency(f)
                if name == "LambdaThrottles":
                    alarm.node.add_dependency(throttled, first_datapoint)

            # The dashboard: adoption and page views (from the morning digest), usage, and every alarm.
            day = Duration.days(1)
            def ours(name):
                return cloudwatch.Metric(namespace=name_prefix, metric_name=name,
                                         statistic="Maximum", period=day)
            all_alarms = [a for a in self.node.find_all() if isinstance(a, cloudwatch.Alarm)]
            all_alarms += [cloudwatch.Alarm.from_alarm_arn(
                self, f"Edge{n}", f"arn:aws:cloudwatch:us-east-1:{self.account}:alarm:{EDGE_ALARM_PREFIX}{n}")
                for n in EDGE_ALARMS]
            # Every graph is a time series: CloudWatch's bar view sums the whole range into one bar.
            graph = dict(width=6, height=6)
            hour = Duration.hours(1)
            def table_use(table, name):
                return cloudwatch.Metric(namespace="AWS/DynamoDB", metric_name=name, statistic="Sum",
                                         period=hour, dimensions_map={"TableName": table},
                                         label=f"{table} {name.replace('Consumed', '').replace('CapacityUnits', '')}")
            cloudwatch.Dashboard(
                self, "Dashboard", dashboard_name=name_prefix,
                start="-P14D",
                widgets=[
                    [cloudwatch.AlarmStatusWidget(title="Alarms", alarms=all_alarms, width=24, height=4)],
                    [cloudwatch.GraphWidget(title="Production CloudFront requests (per hour)", left=[
                        cloudwatch.Metric(namespace="AWS/CloudFront", metric_name="Requests",
                                          statistic="Sum", period=hour, region="us-east-1",
                                          dimensions_map={"DistributionId": distribution.distribution_id,
                                                          "Region": "Global"})], **graph)],
                    [cloudwatch.GraphWidget(title="Players (per day)", left=[
                        ours("ActivePlayersSite"), ours("ActivePlayersMod"), ours("NewPlayers")], **graph),
                     cloudwatch.GraphWidget(title="Total players", left=[ours("TotalPlayers")], **graph),
                     cloudwatch.GraphWidget(title="Runs added (per day)", left=[ours("RunsAdded")], **graph),
                     cloudwatch.GraphWidget(title="Feedback filed (per day)", left=[ours("FeedbackFiled")], **graph)],
                    [cloudwatch.GraphWidget(title="Page views and visitors (per day)", left=[
                        ours("PageViews"), ours("Visitors")], **graph),
                     cloudwatch.GraphWidget(title="What's New reactions (daily snapshot)", left=[
                         ours("WhatsNewReactions")], **graph)],
                    [cloudwatch.GraphWidget(title="Lambda invocations, all functions (per hour)", left=[
                        cloudwatch.Metric(namespace="AWS/Lambda", metric_name="Invocations",
                                          statistic="Sum", period=hour)], **graph),
                     cloudwatch.GraphWidget(title="DynamoDB capacity used (per hour)", left=[
                         table_use(t, m) for t in (FEEDBACK_TABLE, "slay-my-stats-adoption")
                         for m in ("ConsumedReadCapacityUnits", "ConsumedWriteCapacityUnits")], **graph),
                     cloudwatch.GraphWidget(title="Data bucket size", left=[bucket_size], **graph),
                     cloudwatch.GraphWidget(title="Data bucket objects", left=[cloudwatch.Metric(
                         namespace="AWS/S3", metric_name="NumberOfObjects", statistic="Maximum", period=day,
                         dimensions_map={"BucketName": data_bucket.bucket_name,
                                         "StorageType": "AllStorageTypes"})], **graph)],
                ],
            )

        # Separate from the account-wide budget so Route53's fixed zone fees
        # can't trip it. The filter is by service across the whole account, so
        # each stage's budget sees the same spend and they trip together, each
        # shutting off its own ingest function. No budget "actions" are used (just SNS notifications),
        # so this doesn't count toward the paid action-enabled budget tier.
        budgets.CfnBudget(
            self, "KillSwitchBudget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name=budget_name,
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(
                    amount=GAMMA_KILL_SWITCH_BUDGET_USD if gamma else KILL_SWITCH_BUDGET_USD, unit="USD",
                ),
                cost_filters={"Service": KILL_SWITCH_SERVICES},
            ),
            notifications_with_subscribers=[
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type="ACTUAL",
                        comparison_operator="GREATER_THAN",
                        threshold=100,
                        threshold_type="PERCENTAGE",
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            subscription_type="SNS",
                            address=kill_switch_topic.topic_arn,
                        ),
                    ],
                ),
            ],
        )

        if not gamma:
            # Keep this after the last function: the throttle watch is told every Lambda function
            # of the stack but itself, CDK's own provider functions too.
            watch_fn.add_environment("FUNCTION_NAMES", Fn.join(",", [
                r.ref for r in self.node.find_all()
                if isinstance(r, CfnResource) and r.cfn_resource_type == "AWS::Lambda::Function"
                and r.node.path != watch_fn.node.default_child.node.path]))

        CfnOutput(self, "SiteBucketName", value=site_bucket.bucket_name)
        CfnOutput(self, "DataBucketName", value=data_bucket.bucket_name)
        CfnOutput(self, "DistributionDomainName", value=distribution.distribution_domain_name)
        CfnOutput(self, "IngestFunctionUrl", value=fn_url.url)
        CfnOutput(self, "ModIngestFunctionUrl", value=mod_fn_url.url)
        CfnOutput(self, "RebuildFunctionName", value=rebuild_fn.function_name)
