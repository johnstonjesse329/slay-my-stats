"""Every reader of a month file in js/ and site/ goes through fetchMonth (site/boot.js), or is one of the
two "reload" backups there, and adds no ?v= key of its own.

Month files are kept by browsers for a year, so a plain fetch of one shows old runs. A source check, so it
runs where the browser test (test_month_revalidate.py) is skipped.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# A template literal naming a file by a variable inside a player's folder: a month file.
ADDRESS = re.compile(r"`(?:/users/\$\{[^`}]*\}|\$\{base\})/\$\{[^`}]*\}\.json\.gz[^`]*`")


def tries_are_right(source):
    """boot.js: the first try is fetchMonth, every other one a "reload" fetch."""
    tries = re.search(r"const TRIES = \[(.*?)\];", source, re.S)
    if not tries:
        return False
    body = re.sub(r"//.*", "", tries[1])
    calls = re.findall(r"=> (fetch\w*)\(url, (\{[^{}]*\})\)", body)
    return (len(calls) == body.count("=>") > 0 and calls[0][0] == "fetchMonth"
            and all(name == "fetch" and re.search(r'cache:\s*"reload"', options) for name, options in calls[1:])
            and len(calls) <= 3)


def problems(source):
    """(month addresses found, what is wrong with them)."""
    found, wrong = 0, []
    for m in ADDRESS.finditer(source):
        found += 1
        before, after = source[:m.start()], source[m.end():]
        if "?" in m[0]:
            wrong.append(f"{m[0]} carries a query")
        if re.search(r"\bfetchMonth\($", before):
            continue
        name = re.search(r"const (\w+) = $", before)
        if name:   # seeds.js: the address is named first, then fetched
            if re.search(rf"\bfetchMonth\({name[1]}\b", after) and not re.search(rf"\bfetch\({name[1]}\b", after):
                continue
        elif re.search(r"downloadMonths\(\w+\.map\(\w+ => $", before):   # boot.js: the requests are in TRIES
            if tries_are_right(source):
                continue
        wrong.append(f"{m[0]} is not fetched with fetchMonth")
    return found, wrong


class MonthFetches(unittest.TestCase):
    def test_every_month_reader_goes_through_fetch_month(self):
        found, wrong = 0, []
        for path in sorted([*(REPO / "js").glob("*.js"), *(REPO / "site").glob("*.js")]):
            source = path.read_text(encoding="utf-8")
            n, bad = problems(source)
            found += n
            wrong += [f"{path.name}: {b}" for b in bad]
            if re.search(r"\.json\.gz\?v=", source):
                wrong.append(f"{path.name}: a .json.gz address with ?v=")
        self.assertEqual(wrong, [])
        self.assertEqual(found, 4, "the readers this check knows: run-detail.js, partners.js, seeds.js, boot.js")

    def test_it_notices_a_plain_or_keyed_fetch(self):
        months = "downloadMonths(n.map(m => `/users/${s}/${m}.json.gz`)); "
        first = "(url, signal) => fetchMonth(url, { signal }), "
        for source in ('fetch(`/users/${slug}/${month}.json.gz`)',
                       'fetch(`/users/${slug}/${month}.json.gz`, { cache: "no-cache" })',
                       'fetchMonth(`${base}/${month}.json.gz?v=1`)',
                       'const url = `/users/${s}/${m}.json.gz`;\nfetch(url);',
                       months + 'const TRIES = [(url, signal) => fetch(url, { signal }), ];',
                       months + "const TRIES = [" + first + "(url, signal) => fetch(url, { signal })];"):
            self.assertTrue(problems(source)[1], source)
        good = months + "const TRIES = [" + first + '(url, signal) => fetch(url, { cache: "reload", signal })];'
        self.assertEqual(problems(good), (1, []))


if __name__ == "__main__":
    unittest.main()
