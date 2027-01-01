import gzip
import inspect
import json

import pytest

import check_published as cp
import daily_data_check as ddc
import fast_json
import scoped_check

ODD = ["NaN", "-Infinity", "123456789012345678901234567890", "18446744073709551616", "-9223372036854775809",
       "1e400", '"\\ud800"']


@pytest.mark.parametrize("text", ODD)
@pytest.mark.parametrize("as_bytes", [False, True])
def test_what_orjson_would_change_or_refuse_comes_from_json(text, as_bytes, tmp_path, monkeypatch):
    monkeypatch.setenv(fast_json.COUNT_FILE, str(tmp_path / "count"))
    before = fast_json.fallbacks
    doc = f'{{"a": {text}}}'
    got = fast_json.loads(doc.encode() if as_bytes else doc)["a"]
    want = json.loads(text)
    assert type(got) is type(want) and repr(got) == repr(want)
    assert fast_json.fallbacks == before + 1 and (tmp_path / "count").read_bytes() == b"."


def test_plain_documents_are_not_a_fallback_and_work_without_orjson(monkeypatch):
    before = fast_json.fallbacks
    assert fast_json.loads('{"a": [1.5, "é"]}') == {"a": [1.5, "é"]}
    assert fast_json.fallbacks == before
    monkeypatch.setattr(fast_json, "orjson", None)
    assert fast_json.loads(b'{"a": 1}') == {"a": 1} and fast_json.fallbacks == before + 1


def test_bad_bytes_still_raise():
    with pytest.raises(ValueError):
        fast_json.loads(b'{"a": "\xff"}')


def test_the_readers_use_it(tmp_path):
    path = tmp_path / "x.json.gz"
    with gzip.open(path, "wb") as f:
        f.write(b'{"n": 123456789012345678901234567890}')
    for read in (cp.read_gz, scoped_check.read_gz):
        assert read(path)["n"] == 123456789012345678901234567890
    for reader in (cp.raw_runs, scoped_check.starts, ddc.late_runs):
        assert "fast_json.loads" in inspect.getsource(reader)
    assert "json fallbacks" in inspect.getsource(ddc.run)
