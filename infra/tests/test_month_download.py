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
# depends on the machine. plans[month] lists what each request for it does:
#   head: ms until the headers (none: never), status,
#   at: ms of each body piece, stall: the body never ends, error: it breaks off,
#   noBody: a browser without resp.body.
HARNESS = r"""
const { plans, src } = JSON.parse(require("fs").readFileSync(0, "utf8"));
let now = 0, nextId = 0;
const timers = new Map();
const add = (fn, ms, every) => { timers.set(++nextId, { fn, at: now + ms, every }); return nextId; };
const setTimeout_ = (fn, ms) => add(fn, ms), setInterval_ = (fn, ms) => add(fn, ms, ms);
const clear = id => timers.delete(id);
Math.random = () => 0.5;

let unhandled = 0;
process.on("unhandledRejection", () => unhandled++);
const calls = [], signals = [];
function fakeFetch(url, opts) {
  const month = url.match(/(\d{4}-\d\d)\.json/)[1];
  const nth = calls.filter(c => c.month === month).length;
  const { signal, ...options } = opts;
  calls.push({ month, t: now, options });
  signals.push(signal);
  const plan = plans[month][nth] || {};
  const after = (ms, fn) => new Promise((ok, fail) => {
    const gone = () => fail(new Error("aborted"));
    if (signal.aborted) return gone();
    signal.addEventListener("abort", gone);
    if (ms !== undefined) setTimeout_(() => { try { ok(fn()); } catch (e) { fail(e); } }, ms);
  });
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
  return after(plan.silent ? undefined : plan.head || 0, () => ({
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
  console.log(JSON.stringify({ ...out, calls, intervals, unhandled, end: now }));
})();
"""

STALL = {"at": [100], "stall": True}
SILENT = {"silent": True}
OMIT = {"cache": "reload", "credentials": "omit"}
RELOAD = {"cache": "reload"}


def load(plans):
    src = re.search(r"  async function loadRuns\(.*?(?=^  main\(\);)", SRC, re.S | re.M)[0]
    out = subprocess.run([NODE, "-e", HARNESS], input=json.dumps({"plans": plans, "src": src}),
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    return json.loads(out.stdout)


def run(month):
    return month + " é☃"


@unittest.skipUnless(NODE, "node is not installed")
class MonthDownload(unittest.TestCase):
    def finished(self, plans, requests):
        out = load(plans)
        self.assertNotEqual(out.get("error"), "never ended", out)
        self.assertEqual({m: sum(c["month"] == m for c in out["calls"]) for m in plans}, requests, out)
        self.assertEqual((out["intervals"], out["unhandled"]), (0, 0), out)
        return out

    def check(self, plans, months, requests):
        out = self.finished(plans, requests)
        self.assertEqual(out.get("runs"), [run(m) for m in months], out)
        return out

    def fails(self, plans, requests):
        out = self.finished(plans, requests)
        self.assertIn("error", out)
        return out

    def test_one_request_per_month_and_month_order(self):
        # The later month arrives first, in pieces that split the multi-byte characters.
        out = self.check({"2026-02": [{"at": [0]}], "2026-01": [{"at": list(range(100, 3100, 100))}]},
                         ["2026-01", "2026-02"], {"2026-01": 1, "2026-02": 1})
        self.assertEqual([c["options"] for c in out["calls"]], [{}, {}])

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
            self.assertEqual([c["options"] for c in out["calls"]], [{}, OMIT, RELOAD])

    def test_a_backup_never_empties_a_month_the_first_request_still_owes(self):
        self.check({"2026-01": [{"at": [100, 13000]}, {"status": 404}, {"status": 404}]},
                   ["2026-01"], {"2026-01": 3})

    def test_a_missing_month_is_empty_with_one_request(self):
        for status in (403, 404):
            self.check({"2026-01": [{"status": status}], "2026-02": [{}]},
                       ["2026-02"], {"2026-01": 1, "2026-02": 1})

    def test_a_failed_first_request_is_backed_up_at_once(self):
        out = self.check({"2026-01": [{"at": [1000], "error": True}, {}]}, ["2026-01"], {"2026-01": 2})
        self.assertEqual(out["calls"][1]["t"], 1000)
        self.check({"2026-01": [{"status": 500}, {"at": [10], "error": True}, {}]},
                   ["2026-01"], {"2026-01": 3})

    def test_after_a_failed_first_request_only_credentials_can_say_missing(self):
        self.check({"2026-01": [{"status": 500}, {"status": 404}, {"status": 404}]}, [], {"2026-01": 3})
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

    def test_bytes_during_the_wait_put_off_the_backup(self):
        # The wait starts at 4500 ms and ends at 4850; the other month moves in between.
        out = self.check({"2026-01": [STALL, {}], "2026-02": [{"at": [100, 4700]}]},
                         ["2026-01", "2026-02"], {"2026-01": 2, "2026-02": 1})
        self.assertTrue(8700 < out["calls"][2]["t"] <= 10000, out)

    def test_the_body_of_a_refused_request_is_cancelled(self):
        for status in (403, 404, 500):
            out = self.finished({"2026-01": [{"status": status}, {}]},
                                {"2026-01": 2 if status == 500 else 1})
            self.assertTrue(out["calls"][0].get("cancelled"), out)

    def test_a_browser_without_a_body_stream(self):
        self.check({"2026-01": [{"noBody": True}]}, ["2026-01"], {"2026-01": 1})
        # It reports no progress, so a slow download is not taken for a stall.
        self.check({"2026-01": [{"noBody": True, "at": [45000]}]}, ["2026-01"], {"2026-01": 1})


if __name__ == "__main__":
    unittest.main()
