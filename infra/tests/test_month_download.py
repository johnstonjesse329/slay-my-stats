"""loadRuns (site/boot.js): a month file that stalls or fails gets a backup request."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
SRC = (Path(__file__).resolve().parents[2] / "site" / "boot.js").read_text(encoding="utf-8")

# Fake timers and fetch on a virtual clock, so a 30 s wait takes no time and nothing
# depends on the machine. plans[month] lists what each try for it does (the first try is a
# HEAD and then a GET, each backup a GET):
#   headReq: the HEAD: {silent, status, noEtag}; by default it answers at once with an ETag,
#   head: ms until the GET's headers (none: never), status,
#   at: ms of each body piece, stall: the body never ends, error: it breaks off,
#   noBody: a browser without resp.body,
#   getTag: the GET's ETag header (by default the HEAD's version; null: none).
HARNESS = r"""
const { plans, src, seed, listed } = JSON.parse(require("fs").readFileSync(0, "utf8"));
let now = 0, nextId = 0;
const timers = new Map();
const add = (fn, ms, every) => { timers.set(++nextId, { fn, at: now + ms, every }); return nextId; };
const setTimeout_ = (fn, ms) => add(fn, ms), setInterval_ = (fn, ms) => add(fn, ms, ms);
const clear = id => timers.delete(id);
// Half way, or a seeded spread (mulberry32) where the waits have to differ.
let state = seed;
Math.random = seed === undefined ? () => 0.5 : () => {
  let t = state = state + 0x6D2B79F5 | 0;
  t = Math.imul(t ^ t >>> 15, t | 1);
  t ^= t + Math.imul(t ^ t >>> 7, t | 61);
  return ((t ^ t >>> 14) >>> 0) / 4294967296;
};

let unhandled = 0;
process.on("unhandledRejection", () => unhandled++);
const calls = [], signals = [], heads = [], headSignals = [];
// Both requests of one try share its abort signal, and so its plan.
const planOf = new Map(), tried = {};
// The fresh summary asked for when a month is missing: `listed` is the months it names (null: unreadable).
const summaries = [];
function fakeFetch(url, opts) {
  if (url === "/users/a.json.gz") {
    const { signal, ...options } = opts;
    summaries.push(options);
    const months = listed && Object.fromEntries(listed.map(m => [m, [1]]));
    return Promise.resolve({ ok: !!listed, status: listed ? 200 : 500, json: async () => ({ months }) });
  }
  const month = url.match(/(\d{4}-\d\d)\.json/)[1];
  const { signal, ...options } = opts;
  if (!planOf.has(signal)) {
    tried[month] = (tried[month] || 0) + 1;
    planOf.set(signal, plans[month][tried[month] - 1] || {});
  }
  const plan = planOf.get(signal);
  const after = (ms, fn) => new Promise((ok, fail) => {
    const gone = () => fail(new Error("aborted"));
    if (signal.aborted) return gone();
    signal.addEventListener("abort", gone);
    if (ms !== undefined) setTimeout_(() => { try { ok(fn()); } catch (e) { fail(e); } }, ms);
  });
  if (options.method === "HEAD") {
    const head = plan.headReq || {}, status = head.status || 200;
    heads.push({ month, url, t: now, options });
    headSignals.push(signal);
    const headers = { get: name => name === "ETag" && !head.noEtag ? `W/"tag-${month}"` : null };
    return after(head.silent ? undefined : 0, () => ({ status, ok: status < 300, body: null, headers }));
  }
  calls.push({ month, url, t: now, options });
  signals.push(signal);
  const start = now, status = plan.status || 200;
  const bytes = new TextEncoder().encode(JSON.stringify({ runs: [{ id: month + " é☃" }] }));
  const at = plan.at || [0];
  const count = at.length + (plan.stall || plan.error ? 1 : 0);
  const size = Math.ceil(bytes.length / count);
  let n = 0;
  const reader = { read: () => {
    if (n < at.length) {
      const i = n++;
      return after(start + at[i] - now, () => ({ done: false, value: bytes.slice(i * size, (i + 1) * size) }));
    }
    if (plan.error) return after(0, () => { throw new Error("network"); });
    return plan.stall ? after() : after(0, () => ({ done: true }));
  } };
  const whole = () => after(start + at[at.length - 1] - now, () => new TextDecoder().decode(bytes));
  const call = calls[calls.length - 1];
  const cancel = () => { call.cancelled = true; return Promise.reject(new Error("cancel")); };
  const tag = plan.getTag === undefined ? `"tag-${month}"` : plan.getTag;
  return after(plan.silent ? undefined : plan.head || 0, () => ({
    headers: { get: name => name === "ETag" ? tag : null },
    status, ok: status < 300, body: plan.noBody ? null : { getReader: () => reader, cancel }, text: whole,
  }));
}

const load = new Function("fetch", "setTimeout", "setInterval", "clearInterval",
  src + "\nreturn loadRuns;")(fakeFetch, setTimeout_, setInterval_, clear);
const months = Object.fromEntries(Object.keys(plans).map(m => [m, [1]]));
let out;
load("a", { months }).then(runs => { out = { runs: runs.map(r => r.id) }; }, e => { out = { error: e.message }; });

(async () => {
  while (!out) {
    await new Promise(setImmediate);
    if (out) break;
    const [id, t] = [...timers].sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
    now = t.at;
    if (now > 300000) { out = { error: "never ended" }; break; }
    if (t.every) t.at += t.every; else timers.delete(id);
    t.fn();
  }
  await new Promise(done => setImmediate(() => setImmediate(done)));
  const intervals = [...timers.values()].filter(t => t.every).length;
  calls.forEach((c, i) => { c.aborted = signals[i].aborted; });
  heads.forEach((h, i) => { h.aborted = headSignals[i].aborted; });
  console.log(JSON.stringify({ ...out, calls, heads, summaries, intervals, unhandled, end: now }));
})();
"""

STALL = {"at": [100], "stall": True}
SILENT = {"silent": True}
ASK = {"cache": "no-cache"}
PLAIN = {}   # default caching: the address names the version
HEAD = {"method": "HEAD", "cache": "no-store"}
OMIT = {"cache": "reload", "credentials": "omit"}
RELOAD = {"cache": "reload"}


def load(plans, seed=None, listed=()):
    """listed: the months a re-fetched summary names; None when it can't be read."""
    src = re.search(r"  async function loadRuns\(.*?(?=^  main\(\);)", SRC, re.S | re.M)[0]
    out = subprocess.run([NODE, "-e", HARNESS], input=json.dumps({"plans": plans, "src": src, "seed": seed,
                                          "listed": None if listed is None else list(listed)}),
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    return json.loads(out.stdout)


def run(month):
    return month + " é☃"


@unittest.skipUnless(NODE, "node is not installed")
class MonthDownload(unittest.TestCase):
    def finished(self, plans, requests, listed=()):
        out = load(plans, listed=listed)
        self.assertNotEqual(out.get("error"), "never ended", out)
        self.assertEqual({m: sum(c["month"] == m for c in out["calls"]) for m in plans}, requests, out)
        self.assertEqual((out["intervals"], out["unhandled"]), (0, 0), out)
        return out

    def check(self, plans, months, requests, listed=()):
        out = self.finished(plans, requests, listed)
        self.assertEqual(out.get("runs"), [run(m) for m in months], out)
        return out

    def fails(self, plans, requests, listed=()):
        out = self.finished(plans, requests, listed)
        self.assertIn("error", out)
        return out

    def test_one_request_per_month_and_month_order(self):
        # The later month arrives first, in pieces that split the multi-byte characters.
        out = self.check({"2026-02": [{"at": [0]}], "2026-01": [{"at": list(range(100, 3100, 100))}]},
                         ["2026-01", "2026-02"], {"2026-01": 1, "2026-02": 1})
        self.assertEqual([c["options"] for c in out["calls"]], [PLAIN, PLAIN])
        self.assertEqual([h["options"] for h in out["heads"]], [HEAD, HEAD])
        self.assertEqual(out["summaries"], [])

    def test_the_backup_of_a_stalled_month_wins(self):
        out = self.check({"2026-01": [{}], "2026-02": [STALL, {}]},
                         ["2026-01", "2026-02"], {"2026-01": 1, "2026-02": 2})
        self.assertEqual(out["calls"][2]["options"], OMIT)
        self.assertTrue(4100 <= out["calls"][2]["t"] <= 5500, out)
        self.assertTrue(out["calls"][1]["aborted"], out)

    def test_a_first_request_that_recovers_wins_over_its_backup(self):
        out = self.check({"2026-01": [{"at": [100, 8000]}, SILENT]}, ["2026-01"], {"2026-01": 2})
        self.assertEqual([c["aborted"] for c in out["calls"]], [True, True])  # the winner's after the fact
        self.assertEqual(out["end"], 8000)

    def test_a_long_stall_that_heals_still_loads(self):
        self.check({"2026-01": [{"at": [100, 13100]}, SILENT]}, ["2026-01"], {"2026-01": 2})
        self.check({"2026-01": [{"at": [100, 29000]}, SILENT]}, ["2026-01"], {"2026-01": 2})

    def test_files_sent_one_after_another_get_no_backup(self):
        def turn(n):
            return [{"head": 0, "at": list(range(n * 10000 + 2000, n * 10000 + 10001, 2000))}]
        self.check({"2026-01": turn(0), "2026-02": turn(1), "2026-03": turn(2)},
                   ["2026-01", "2026-02", "2026-03"], {"2026-01": 1, "2026-02": 1, "2026-03": 1})

    def test_the_first_byte_may_take_longer(self):
        self.check({"2026-01": [{"head": 14000, "at": [14000]}]}, ["2026-01"], {"2026-01": 1})
        out = self.check({"2026-01": [SILENT, {}]}, ["2026-01"], {"2026-01": 2})
        self.assertTrue(15000 < out["calls"][1]["t"] <= 16500, out)

    def test_a_refusal_without_credentials_gets_one_more_with_them(self):
        for status in (403, 404):
            out = self.check({"2026-01": [STALL, {"status": status}, {}]}, ["2026-01"], {"2026-01": 3})
            self.assertEqual([c["options"] for c in out["calls"]], [PLAIN, OMIT, RELOAD])

    def test_a_backup_never_empties_a_month_the_first_request_still_owes(self):
        self.check({"2026-01": [{"at": [100, 13000]}, {"status": 404}, {"status": 404}]},
                   ["2026-01"], {"2026-01": 3})

    def test_a_month_deleted_meanwhile_is_dropped_after_one_recheck(self):
        for status in (403, 404):
            out = self.check({"2026-01": [{"status": status}], "2026-02": [{}]},
                             ["2026-02"], {"2026-01": 1, "2026-02": 2}, listed=["2026-02"])
            self.assertEqual(out["summaries"], [ASK])
            self.assertEqual(out["end"], 2000)

    def test_a_missing_month_the_summary_still_lists_is_an_error(self):
        for status in (403, 404):
            gone = [{"status": status}] * 3
            out = self.fails({"2026-01": gone, "2026-02": [{}]}, {"2026-01": 3, "2026-02": 3},
                             listed=["2026-01", "2026-02"])
            self.assertEqual(out["summaries"], [ASK, ASK])
            out = self.fails({"2026-01": gone, "2026-02": [{}]}, {"2026-01": 1, "2026-02": 1}, listed=None)
            self.assertEqual(out["summaries"], [ASK])

    def test_a_failed_first_request_is_backed_up_at_once(self):
        out = self.check({"2026-01": [{"at": [1000], "error": True}, {}]}, ["2026-01"], {"2026-01": 2})
        self.assertEqual(out["calls"][1]["t"], 1000)
        self.check({"2026-01": [{"status": 500}, {"at": [10], "error": True}, {}]},
                   ["2026-01"], {"2026-01": 3})

    def test_after_a_failed_first_request_only_credentials_can_say_missing(self):
        plans = {"2026-01": [{"status": 500}, {"status": 404}, {"status": 404}]}
        self.check(plans, [], {"2026-01": 3})
        self.fails({"2026-01": plans["2026-01"] + [{"status": 404}] * 2}, {"2026-01": 5}, listed=["2026-01"])
        self.fails({"2026-01": [{"status": 500}, {"status": 404}, {"status": 500}]}, {"2026-01": 3})

    def test_three_failures_are_an_error_and_stop_the_other_months(self):
        out = self.fails({"2026-01": [{"status": 500}] * 4, "2026-02": [STALL, {}]},
                         {"2026-01": 3, "2026-02": 1})
        self.assertTrue(out["calls"][1]["aborted"], out)

    def test_silence_after_some_bytes_is_an_error_after_30_seconds(self):
        out = self.fails({"2026-01": [SILENT, SILENT], "2026-02": [STALL, SILENT]}, {"2026-01": 2, "2026-02": 2})
        self.assertTrue(30000 < out["end"] <= 31000, out)
        self.assertTrue(all(c["aborted"] for c in out["calls"]), out)

    def test_nothing_ever_arriving_is_an_error_after_60_seconds(self):
        out = self.fails({"2026-01": [SILENT, SILENT]}, {"2026-01": 2})
        self.assertTrue(60000 < out["end"] <= 61000, out)

    def test_a_frozen_connection_backs_every_month_up_together(self):
        # One backup's bytes must not put off another month's.
        months = [f"2026-{n:02}" for n in range(1, 9)]
        plans = {m: [STALL, {"head": 20 + 30 * i, "at": [60 + 90 * i]}] for i, m in enumerate(months)}
        for seed in (1, 2, 3):
            out = load(plans, seed)
            self.assertEqual(out.get("runs"), [run(m) for m in months], out)
            backups = [c["t"] for c in out["calls"] if c["options"] == OMIT]
            self.assertEqual(len(backups), len(months), out)
            self.assertLessEqual(max(backups) - min(backups), 500 + 600, (seed, sorted(backups)))
            self.assertGreater(len(set(backups)), 1, "the waits should differ")

    def test_the_body_of_a_refused_request_is_cancelled(self):
        for status in (403, 404, 500):
            out = self.finished({"2026-01": [{"status": status}, {}]},
                                {"2026-01": 2 if status == 500 else 1})
            self.assertTrue(out["calls"][0].get("cancelled"), out)

    def test_the_get_names_the_version_the_head_gave(self):
        out = self.check({"2026-01": [{}]}, ["2026-01"], {"2026-01": 1})
        self.assertEqual(out["heads"][0]["url"], "/users/a/2026-01.json.gz")
        self.assertEqual(out["calls"][0]["url"], "/users/a/2026-01.json.gz?v=tag-2026-01")

    def test_a_get_of_another_version_is_replaced_by_a_reload_of_the_plain_address(self):
        out = self.check({"2026-01": [{"getTag": '"newer"'}]}, ["2026-01"], {"2026-01": 2})
        self.assertEqual([(c["url"], c["options"]) for c in out["calls"]],
                         [("/users/a/2026-01.json.gz?v=tag-2026-01", PLAIN), ("/users/a/2026-01.json.gz", RELOAD)])
        self.assertTrue(out["calls"][0].get("cancelled"), out)

    def test_a_get_of_the_heads_version_or_without_an_etag_is_kept(self):
        for tag in ('"tag-2026-01"', 'W/"tag-2026-01"', None):
            self.check({"2026-01": [{"getTag": tag}]}, ["2026-01"], {"2026-01": 1})

    def test_a_head_without_an_etag_is_followed_by_a_revalidating_get(self):
        out = self.check({"2026-01": [{"headReq": {"noEtag": True}}]}, ["2026-01"], {"2026-01": 1})
        self.assertEqual((out["calls"][0]["url"], out["calls"][0]["options"]), ("/users/a/2026-01.json.gz", ASK))

    def test_a_silent_head_is_backed_up_and_aborted(self):
        out = self.check({"2026-01": [{"headReq": {"silent": True}}, {}]}, ["2026-01"], {"2026-01": 1})
        self.assertEqual(out["calls"][0]["options"], OMIT)
        self.assertTrue(15000 < out["calls"][0]["t"] <= 16500, out)
        self.assertTrue(out["heads"][0]["aborted"], out)

    def test_a_refused_head_is_a_missing_month(self):
        for status in (403, 404):
            out = self.check({"2026-01": [{"headReq": {"status": status}}], "2026-02": [{}]},
                             ["2026-02"], {"2026-01": 0, "2026-02": 2}, listed=["2026-02"])
            self.assertEqual(out["summaries"], [ASK])

    def test_a_failed_head_is_backed_up_at_once(self):
        out = self.check({"2026-01": [{"headReq": {"status": 500}}, {}]}, ["2026-01"], {"2026-01": 1})
        self.assertEqual((out["calls"][0]["options"], out["calls"][0]["t"]), (OMIT, 0))

    def test_a_browser_without_a_body_stream(self):
        self.check({"2026-01": [{"noBody": True}]}, ["2026-01"], {"2026-01": 1})
        # It reports no progress, so a slow download is not taken for a stall.
        self.check({"2026-01": [{"noBody": True, "at": [45000]}]}, ["2026-01"], {"2026-01": 1})


if __name__ == "__main__":
    unittest.main()
