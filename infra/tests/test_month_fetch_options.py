"""Every fetch of a month file in js/ and site/ asks the server ("no-cache" or "reload") and adds no ?v= key.

Month files are kept by browsers for a year, so a reader without this shows old runs. A source check, so it
runs where the browser test (test_month_revalidate.py) is skipped.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# A template literal naming a file by a variable inside a player's folder: a month file.
ADDRESS = re.compile(r"`(?:/users/\$\{[^`}]*\}|\$\{base\})/\$\{[^`}]*\}\.json\.gz[^`]*`")
ASKS = r'cache:\s*"(?:no-cache|reload)"'


def problems(source):
    """(month addresses found, what is wrong with them)."""
    found, wrong = 0, []
    for m in ADDRESS.finditer(source):
        found += 1
        before, after = source[:m.start()], source[m.end():]
        if "?" in m[0]:
            wrong.append(f"{m[0]} carries a query")
        if re.match(r"\s*,\s*\{\s*" + ASKS, after):
            continue
        name = re.search(r"const (\w+) = $", before)
        if name:   # seeds.js: the address is named first, then fetched
            calls = re.findall(rf"fetch\({name[1]}\b([^)]*)\)", after)
            if calls and all(re.search(ASKS, c) for c in calls):
                continue
        elif re.search(r"downloadMonths\(\w+\.map\(\w+ => $", before):   # boot.js: the options are in TRIES
            tries = re.search(r"const TRIES = \[(.*?)\];", source, re.S)
            options = re.findall(r"\{[^{}]*\}", re.sub(r"//.*", "", tries[1])) if tries else []
            if options and all(re.search(ASKS, o) for o in options):
                continue
        wrong.append(f'{m[0]} is fetched without cache "no-cache" or "reload"')
    return found, wrong


class MonthFetches(unittest.TestCase):
    def test_every_month_fetch_asks_the_server(self):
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
        for source in ('fetch(`/users/${slug}/${month}.json.gz`)',
                       'fetch(`${base}/${month}.json.gz?v=1`, { cache: "no-cache" })',
                       'const url = `/users/${s}/${m}.json.gz`;\nfetch(url);',
                       'downloadMonths(n.map(m => `/users/${s}/${m}.json.gz`)); const TRIES = [{}, { cache: "reload" }];'):
            self.assertTrue(problems(source)[1], source)


if __name__ == "__main__":
    unittest.main()
