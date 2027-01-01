"""Parsing for the data checks' readers: orjson where it gives what json would, json everywhere else.

orjson raises on NaN, Infinity and a lone surrogate, but turns an integer past 64 bits into a float without
saying so, so a document with 19 digits in a row is never given to it. Every fall back is counted, in this
process (`fallbacks`) and, with SMST_JSON_FALLBACKS naming a file, as one byte of that file, so worker
processes count too. Parse only: nothing is written with orjson."""
from __future__ import annotations

import json
import os

try:
    import orjson
except ImportError:
    orjson = None

COUNT_FILE = "SMST_JSON_FALLBACKS"
DIGITS = bytes(48 if 48 <= c <= 57 else 32 for c in range(256))  # every digit to "0", the rest to a space
LONG = b"0" * 19  # the shortest run of digits that can pass 64 bits
fallbacks = 0


def _count() -> None:
    global fallbacks
    fallbacks += 1
    path = os.environ.get(COUNT_FILE)
    if path:
        try:
            with open(path, "ab") as f:
                f.write(b".")
        except OSError:
            pass


def loads(data):
    """json.loads of a str, or of UTF-8 bytes."""
    if orjson is not None:
        try:
            raw = data.encode() if isinstance(data, str) else data
            if LONG not in raw.translate(DIGITS):
                return orjson.loads(raw)
        except Exception:  # noqa: BLE001 - whatever it is, json decides
            pass
    _count()
    return json.loads(data if isinstance(data, str) else data.decode("utf-8"))
