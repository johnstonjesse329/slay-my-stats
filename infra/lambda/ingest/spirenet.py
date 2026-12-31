"""The digest's "Spirenet" Health row: is the spirenet version the mod ships behind the newest
release?

Two anonymous GETs, one attempt each. The newest release is the tag in the address that
github.com's releases/latest redirects to (not the GitHub API, whose rate limit is shared by
everyone on a Lambda IP). The shipped version is read from the mod's botnet_manifest.json.
Anything unreadable raises, so health.run_check reports the check as not run; a failure never
reads as up to date.
"""
import json
import re
import urllib.request

import health

LATEST_URL = "https://github.com/YuuLuo/spirenet/releases/latest"
MANIFEST_URL = ("https://raw.githubusercontent.com/johnstonjesse329/slay-my-stats-mod/main/"
                "SlayMyStatsCode/BotNet/botnet_manifest.json")
USER_AGENT = "slay-my-stats"
TIMEOUT_S = 8
MAX_BYTES = 1024 * 1024

_VERSION = re.compile(r"v([0-9]{1,9}(?:\.[0-9]{1,9})*)")
_TAG_URL = re.compile(r"/releases/tag/([^/?#]+)$")
_NETWORK = re.compile(r"spirenet (\S+)")


class SpirenetError(Exception):
    pass


def parse_version(text: str) -> tuple[int, ...]:
    """"v2.10" as (2, 10). Trailing zeros are dropped, so v2 and v2.0 compare equal."""
    m = _VERSION.fullmatch(text)
    if not m:
        raise SpirenetError("unreadable version")
    parts = [int(p) for p in m[1].split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _open(urlopen, url: str):
    return urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=TIMEOUT_S)


def latest_release(urlopen) -> str:
    """The newest release's tag, e.g. "v2.2"."""
    with _open(urlopen, LATEST_URL) as resp:
        m = _TAG_URL.search(resp.geturl())
    if not m:
        raise SpirenetError("no release tag in the address")
    return m[1]


def shipped_version(urlopen) -> str:
    """The version the mod ships, e.g. "v2.1", from the manifest's "network" field."""
    with _open(urlopen, MANIFEST_URL) as resp:
        manifest = json.loads(resp.read(MAX_BYTES))
    m = _NETWORK.fullmatch(manifest["network"])
    if not m:
        raise SpirenetError("unreadable network field")
    return m[1]


def rows(urlopen=None) -> list[dict]:
    urlopen = urlopen or urllib.request.urlopen
    newest, shipped = latest_release(urlopen), shipped_version(urlopen)
    new, ours = parse_version(newest), parse_version(shipped)
    if new > ours:
        text = f"the mod ships {shipped}, {newest} is out"
    elif new == ours:
        text = f"up to date ({newest})"
    else:
        text = f"the mod ships {shipped}, newest release is {newest}"
    return [health.row("Spirenet", text, warn=new > ours)]
