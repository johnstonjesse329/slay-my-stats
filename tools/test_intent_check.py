"""tools/intent_check.py: spec validation, UI classification, and the runner against a tiny local page.

    python tools/test_intent_check.py      (infra\\.venv\\Scripts\\python.exe has Playwright; without it the browser tests skip)

No network, no AWS. The browser tests serve one static page with http.server and run real Chromium.
"""
import copy
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))
import intent_check as ic  # noqa: E402

REAL_RUN = subprocess.run  # some tests replace subprocess.run

try:
    import playwright.sync_api  # noqa: F401
    HAVE_PW = True
except ImportError:
    HAVE_PW = False

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def good():
    return {"branch": "feat/both-view", "summary": "Both view shows per-character cards",
            "acceptance": ["Both shows one card per character"],
            "checks": [{"name": "both view", "path": "/u/{player}", "ready_when": "#ready",
                        "steps": [{"click": "#go"}],
                        "expect": [{"selector": ".char-card", "min": 2, "new": True},
                                   {"selector": ".legacy", "absent": True}]}]}


class Validate(unittest.TestCase):
    def problems(self, mutate=None, branch="feat/both-view"):
        o = good()
        if mutate:
            mutate(o)
        return ic.validate_spec(o, branch)

    def has(self, mutate, text, branch="feat/both-view"):
        probs = self.problems(mutate, branch)
        self.assertTrue(any(text in p for p in probs), probs)

    def test_good_spec_is_valid(self):
        self.assertEqual(self.problems(), [])

    def test_a_request_expectation_needs_a_regex_and_one_of_min_max(self):
        def one(**e):
            return lambda o: o["checks"][0].update(expect=[{"new": True, **e}])
        self.assertEqual(self.problems(one(request=r"^/users/{player}/\d{4}-\d{2}$", min=1)), [])
        self.assertEqual(self.problems(one(request="x", max=0)), [])
        self.has(one(request="(", min=1), "not a valid regular expression")
        self.has(one(request="", min=1), "non-empty regular expression")
        self.has(one(request="x"), "exactly one of min, max")
        self.has(one(request="x", min=1, max=2), "exactly one of min, max")
        self.has(one(request="x", min=-1), "min must be a non-negative integer")
        self.has(one(request="x", count=1), "unknown key 'count'")
        self.has(one(request="x", min=1, selector="#a"), "unknown key 'selector'")

    def test_a_chart_updates_expectation_needs_a_selector_and_one_of_min_max(self):
        def one(**e):
            return lambda s: s["checks"][0].__setitem__("expect", [{**e, "new": True}])
        self.assertEqual(self.problems(one(chart_updates="#c", max=3)), [])
        self.assertEqual(self.problems(one(chart_updates="#c", min=0)), [])
        self.has(one(chart_updates="", min=1), "css selector of a canvas")
        self.has(one(chart_updates="#c"), "exactly one of min, max")
        self.has(one(chart_updates="#c", min=1, max=2), "exactly one of min, max")
        self.has(one(chart_updates="#c", max=-1), "max must be a non-negative integer")
        self.has(one(chart_updates="#c", max=True), "max must be a non-negative integer")
        self.has(one(chart_updates="#c", count=1), "unknown key 'count'")
        self.has(one(chart_updates="#c", max=1, selector="#a"), "unknown key 'selector'")

    def test_rederive_is_an_optional_boolean(self):
        self.assertEqual(self.problems(lambda o: o.update(rederive=True)), [])
        self.assertEqual(self.problems(lambda o: o.update(rederive=False)), [])
        self.has(lambda o: o.update(rederive="yes"), "rederive must be true or false")
        self.has(lambda o: o.update(rederive=1), "rederive must be true or false")
        self.has(lambda o: o.update(rederived=True), "unknown key 'rederived'")

    def test_reparse_takes_upload_stamps_only_and_needs_rederive(self):
        name = "20260101T000000Z"
        good = {"uploads": [name]}
        self.assertEqual(self.problems(lambda o: o.update(rederive=True, reparse=good)), [])
        self.has(lambda o: o.update(reparse=good), "reparse needs")
        for bad in ({"uploads": []}, {"uploads": ["raw/1/" + name]}, {"uploads": [name + "-AAAAAAAAAAAAAAAA.mod.ndjson.gz"]},
                    {"uploads": [name + "-AAAAAAAAAAAAAAAA"]}, {"uploads": [name + "\n"]}, {"uploads": name}, {}):
            self.has(lambda o: o.update(rederive=True, reparse=bad), "reparse.uploads must be")
        self.has(lambda o: o.update(rederive=True, reparse=[name]), "reparse must be")
        self.has(lambda o: o.update(rederive=True, reparse={**good, "all": True}), "unknown key 'all'")
        self.assertEqual(ic.reparse_uploads({"reparse": good}), [name])
        self.assertEqual(ic.reparse_uploads({}), [])

    def test_hold_months_schema(self):
        def add(v):
            return lambda o: o["checks"][0].update(hold_months=v)
        for v in (True, False):
            obj = good()
            add(v)(obj)
            self.assertEqual(ic.validate_spec(obj, obj["branch"]), [])
        for v in ("true", 1, None):
            self.has(add(v), "hold_months must be true or false")

    def test_engine_is_chromium_or_webkit_and_swipe_is_chromium_only(self):
        def add(v, **more):
            return lambda o: o["checks"][0].update(engine=v, **more)
        for v in ("chromium", "webkit"):
            self.assertEqual(self.problems(add(v)), [])
        for v in ("firefox", "WebKit", "", None, True):
            self.has(add(v), "engine must be one of chromium, webkit")
        swipe = {"touch": True, "steps": [{"swipe": "#a"}]}
        self.assertEqual(self.problems(add("chromium", **swipe)), [])
        self.has(add("webkit", **swipe), "swipe is Chromium only")

    def test_patch_runs_schema(self):
        def add(v):
            return lambda o: o["checks"][0].update(patch_runs=v)
        self.assertEqual(self.problems(add({"mod": "SpeedX", "which": "newest"})), [])
        self.has(add({"mod": "SpeedX", "which": "newest", "x": 1}), "unknown key 'x'")
        self.has(add({"mod": "bad mod", "which": "newest"}), "patch_runs.mod")
        self.has(add({"which": "newest"}), "patch_runs.mod")
        self.has(add({"mod": "SpeedX", "which": "oldest"}), "patch_runs.which")
        self.has(add({"mod": "SpeedX"}), "patch_runs.which")
        self.has(add("SpeedX"), "patch_runs must be")
        rolls = {"relic_rolls": [{"floor": 9}], "which": "linked", "with": "bob"}
        self.has(add({**rolls, "relic_rolls": []}), "patch_runs.relic_rolls")
        self.has(add({**rolls, "with": "b ob"}), "patch_runs.with")
        self.has(add({**rolls, "which": "newest"}), "patch_runs.which")
        self.has(add({**rolls, "mod": "SpeedX"}), "mod")

    def test_hall_stub_schema(self):
        def add(v):
            return lambda o: o["checks"][0].update(hall_stub=v)
        self.assertEqual(self.problems(add({"v": 1, "feats": {}})), [])
        for bad in ("x", {}, {"feats": []}):
            self.has(add(bad), "hall_stub is the users/_hall.json.gz document")
        self.has(add({"feats": {}, "feat": {}}), "unknown key 'feat'")

    def test_fight_demand_stub_schema(self):
        def add(v):
            return lambda o: o["checks"][0].update(fight_demand_stub=v)
        good_stub = {"encounters": {"E": {}}, "cuts": {"run": {}}}
        self.assertEqual(self.problems(add(good_stub)), [])
        for bad in ("x", {}, {"encounters": {"E": {}}}, {**good_stub, "cuts": {}}, {**good_stub, "ratings": {"a": 1}}):
            self.has(add(bad), "fight_demand_stub is the fight figures")

    def test_slug(self):
        self.assertEqual(ic.branch_slug("Feat/Both_View--2"), "feat-both-view-2")
        self.assertEqual(ic.spec_path("feat/both-view"), "intent-checks/feat-both-view.json")

    def test_typos_are_errors(self):
        self.has(lambda o: o.update(sumary="x"), "unknown key 'sumary'")
        self.has(lambda o: o["checks"][0].update(redy_when="#x"), "unknown key 'redy_when'")
        self.has(lambda o: o["checks"][0]["steps"].append({"clik": "#x"}), "unknown key 'clik'")
        self.has(lambda o: o["checks"][0]["expect"][0].update(selectr="x"), "unknown key 'selectr'")
        self.has(lambda o: o["checks"][0]["expect"].append({"selector": "a", "cnt": 1}), "exactly one operator")

    def test_branch_must_match(self):
        self.has(lambda o: None, "must be exactly 'other'", branch="other")

    def test_missing_ready_when(self):
        self.has(lambda o: o["checks"][0].pop("ready_when"), "ready_when is required")

    def test_needs_a_new_expectation(self):
        self.has(lambda o: o["checks"][0]["expect"][0].pop("new"), 'at least one expectation must carry "new"')

    def test_needs_checks_and_expectations(self):
        self.has(lambda o: o.update(checks=[]), "checks must be a non-empty list")
        self.has(lambda o: o["checks"][0].update(expect=[]), "at least one expectation")

    def test_operator_rules(self):
        for bad in ({"selector": "a", "count": -1}, {"selector": "a", "count": True}, {"selector": "a", "min": "2"},
                    {"selector": "a", "absent": False}, {"selector": "a", "text": ""}, {"selector": "a", "attr": ["x"]},
                    {"selector": "", "count": 1}, {"selector": "a", "count": 1, "min": 1}, {"selector": "a"}):
            probs = self.problems(lambda o, b=bad: o["checks"][0]["expect"].append(b))
            self.assertTrue(probs, bad)
        for ok in ({"selector": "a", "count": 0}, {"selector": "a", "visible": True}, {"selector": "a", "text": "x"},
                   {"selector": "a", "attr": ["href", "/x"]}, {"selector": "a", "max": 3, "new": False}):
            self.assertEqual(self.problems(lambda o, b=ok: o["checks"][0]["expect"].append(b)), [], ok)

    def test_step_rules(self):
        self.has(lambda o: o["checks"][0]["steps"].append({"select": ["#s"]}), "select needs [selector, text]")
        self.has(lambda o: o["checks"][0]["steps"].append({"click": "a", "wait_for": "b"}), "exactly one of")
        self.assertEqual(self.problems(lambda o: o["checks"][0]["steps"].extend(
            [{"select": ["#s", "v"]}, {"fill": ["#f", "t"]}, {"wait_for": "#w"}])), [])

    def test_scroll_step_rules(self):
        add = lambda v: (lambda o: o["checks"][0]["steps"].append({"scroll": v}))
        self.assertEqual(self.problems(add(["#list", 40])), [])
        for bad in ("#list", ["#list"], ["#list", 0], ["#list", -5], ["#list", True], ["#list", 1.5],
                    ["#list", "40"], ["", 40], [3, 40], ["#list", 40, 1]):
            self.has(add(bad), "scroll needs [selector, pixels]")

    def test_swipe_step_rules(self):
        def add(value, touch=True):
            def mutate(o):
                o["checks"][0]["steps"].append({"swipe": value})
                if touch:
                    o["checks"][0]["touch"] = True
            return mutate
        self.assertEqual(self.problems(add("#x")), [])
        self.has(add(""), "swipe needs a selector string")
        self.has(add(["#x", 120]), "swipe needs a selector string")
        self.has(add("#x", touch=False), 'swipe needs "touch": true')

    def test_topmost_takes_only_literal_true(self):
        add = lambda v: (lambda o: o["checks"][0]["expect"].append({"selector": "a", "topmost": v}))
        self.assertEqual(self.problems(add(True)), [])
        for bad in (False, 1, "true", None):
            self.has(add(bad), "topmost must be true")

    def test_style_takes_a_css_property_and_a_value(self):
        add = lambda v: (lambda o: o["checks"][0]["expect"].append({"selector": "a", "style": v}))
        self.assertEqual(self.problems(add(["font-size", "24px"])), [])
        for bad in ("24px", ["font-size"], ["font-size", ""], ["", "24px"], ["fontSize", "24px"],
                    ["font-size", 24], ["font-size", "24px", "x"]):
            self.has(add(bad), "style must be [css-property, computed value]")

    def test_path_and_viewport(self):
        self.has(lambda o: o["checks"][0].update(path="u/x"), "path must be a string starting with /")
        self.has(lambda o: o["checks"][0].update(path="/u/{who}"), "{player} placeholder")
        self.has(lambda o: o["checks"][0].update(viewport=[0, 5]), "viewport")
        self.assertEqual(self.problems(lambda o: o["checks"][0].update(viewport=[390, 844])), [])

    def test_load_spec_reports_bad_json(self):
        obj, probs = ic.load_spec("{nope", "x")
        self.assertIsNone(obj)
        self.assertIn("not valid JSON", probs[0])


def sh(cwd, *args):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert p.returncode == 0, f"{args}: {p.stderr}"
    return p.stdout.strip()


class UiFilesChanged(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.r = Path(self.tmp.name)
        sh(self.r, "git", "init", "-q", "-b", "main")
        for f in ("js/a.js", "js/old.js", "docs/d.md", "tools/x.py", "dashboard.css"):
            self.put(f, f * 20)
        self.commit("base")
        sh(self.r, "git", "checkout", "-q", "-b", "feat")

    def put(self, name, text):
        f = self.r / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def commit(self, msg):
        sh(self.r, "git", "add", "-A")
        sh(self.r, "git", "commit", "-qm", msg)
        return sh(self.r, "git", "rev-parse", "HEAD")

    def changed(self):
        return ic.ui_files_changed(self.r, "main", "HEAD")

    def test_docs_and_tools_are_not_ui(self):
        self.put("docs/d.md", "changed")
        self.put("tools/x.py", "changed")
        self.put("intent-checks/feat.json", "{}")
        self.commit("c")
        self.assertEqual(self.changed(), [])

    def test_a_js_edit_is_ui(self):
        self.put("js/a.js", "changed")
        self.commit("c")
        self.assertEqual(self.changed(), ["js/a.js"])

    def test_a_deletion_counts(self):
        (self.r / "js" / "old.js").unlink()
        self.commit("c")
        self.assertEqual(self.changed(), ["js/old.js"])

    def test_a_rename_counts_both_sides(self):
        sh(self.r, "git", "mv", "js/a.js", "docs/a.js")      # out of the UI tree
        self.commit("c")
        self.assertEqual(self.changed(), ["js/a.js"])
        sh(self.r, "git", "mv", "docs/d.md", "js/d.md")      # into it
        self.commit("c2")
        self.assertEqual(self.changed(), ["js/a.js", "js/d.md"])

    def test_diff_is_from_the_merge_base(self):
        sh(self.r, "git", "checkout", "-q", "main")
        self.put("js/a.js", "main moved")
        self.commit("main moves")
        sh(self.r, "git", "checkout", "-q", "feat")
        self.put("docs/d.md", "x")
        self.commit("c")
        self.assertEqual(self.changed(), [])


class UiPathsCoverBuild(unittest.TestCase):
    def test_every_root_path_the_build_opens_is_covered_or_excluded(self):
        seen = set()
        for f in ("build_site.py", "run.py"):
            for m in re.finditer(r'_HERE / "([^"]+)"((?: / "[^"]+")*)', (ROOT / f).read_text(encoding="utf-8")):
                seen.add("/".join([m.group(1)] + re.findall(r'"([^"]+)"', m.group(2))))
        self.assertGreater(len(seen), 20)
        for path in sorted(seen):
            covered = ic.is_ui_path(path) or ic.is_ui_path(path + "/")
            excluded = path.split("/")[0] in ic.UI_EXCLUDED or path in ic.UI_EXCLUDED
            self.assertTrue(covered or excluded, f"{path} is read by the build but is in neither UI_PATHS nor UI_EXCLUDED")

    def test_the_build_modules_are_ui(self):
        for f in ("build_site.py", "run.py", "dashboard.css", "js/render-helpers.js", "site/boot.js", "vendor/chart.umd.js"):
            self.assertTrue(ic.is_ui_path(f), f)
        for f in ("tools/release.py", "infra/x.py", "docs/development.md", "intent-checks/a.json", "output/a.png", "tools/test_x.py"):
            self.assertFalse(ic.is_ui_path(f), f)


class WaitForSha(unittest.TestCase):
    def test_polls_identity_until_equal(self):
        seq = iter(["a" * 40, RuntimeError("down"), "b" * 40])

        def read():
            v = next(seq)
            if isinstance(v, Exception):
                raise v
            return v
        t = [0.0]
        ok, seen = ic.wait_for_sha(read, "b" * 40, 5, say=lambda m: None, sleep=lambda s: t.__setitem__(0, t[0] + s),
                                   clock=lambda: t[0])
        self.assertTrue(ok)

    def test_gives_up_at_the_deadline(self):
        t = [0.0]
        ok, seen = ic.wait_for_sha(lambda: "a" * 40, "b" * 40, 1, say=lambda m: None,
                                   sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertFalse(ok)
        self.assertIn("aaaaaaa", seen)


PAGE = """<!doctype html><html><body>
<div id="ready" hidden>loaded</div>
<ul id="cards"><li class="card" data-k="a">Alpha</li><li class="card" data-k="b">Beta</li></ul>
<button id="go" onclick="document.getElementById('cards').insertAdjacentHTML('beforeend','<li class=char-card>Ironclad</li><li class=char-card>Silent</li>')">go</button>
<select id="s"><option value="x">X</option><option value="y">Y</option></select>
<div id="box" style="height:60px;overflow:auto;scroll-behavior:smooth"><div style="height:600px">tall</div></div>
<div id="flat" style="height:60px;overflow:auto">short</div>
<div id="clear" style="width:200px;height:30px"><span style="display:block;width:100%;height:100%">child</span></div>
<div style="position:relative;width:200px;height:30px"><div id="under" style="height:30px">under</div>
<div id="lid" style="position:absolute;left:100px;top:0;width:100px;height:30px;background:red"></div></div>
<div style="width:200px;border:1px solid;border-radius:12px;overflow:hidden"><div id="round" style="height:44px">r</div></div>
<div id="empty" style="width:200px;height:0"></div>
<script>setTimeout(function(){document.getElementById('ready').hidden=false;},50);</script>
</body></html>"""
NEVER_READY = PAGE.replace("setTimeout(", "var _=(").replace(",50);", ",50);")


class Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (PAGE if "/never" not in self.path else PAGE.replace('id="ready"', 'id="nope"')).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class Runner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for name, v in (("EXPECT_TIMEOUT_MS", 400), ("READY_TIMEOUT_MS", 700)):
            p = mock.patch.object(ic, name, v)
            p.start()
            self.addCleanup(p.stop)

    def spec(self, expect, steps=None, path="/p/{player}", ready="#ready"):
        c = {"name": "t", "path": path, "ready_when": ready, "expect": expect}
        if steps:
            c["steps"] = steps
        return {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}

    def run_it(self, expect, **kw):
        base = kw.pop("baseline", False)
        return ic.run_spec([self.spec(expect, **kw)], self.url, baseline=base)

    def test_each_operator_passes_and_fails(self):
        cases = [({"selector": ".card", "count": 2}, True), ({"selector": ".card", "count": 3}, False),
                 ({"selector": ".card", "min": 2}, True), ({"selector": ".card", "min": 3}, False),
                 ({"selector": ".card", "max": 2}, True), ({"selector": ".card", "max": 1}, False),
                 ({"selector": ".nothing", "absent": True}, True), ({"selector": ".card", "absent": True}, False),
                 ({"selector": "#cards", "visible": True}, True), ({"selector": "#hidden-none", "visible": True}, False),
                 ({"selector": ".card", "text": "Beta"}, True), ({"selector": ".card", "text": "Gamma"}, False),
                 ({"selector": ".card", "attr": ["data-k", "b"]}, True), ({"selector": ".card", "attr": ["data-k", "z"]}, False)]
        for exp, want in cases:
            r = self.run_it([exp])
            self.assertEqual(r.ok, want, (exp, r.failures))

    def test_style_reads_the_first_match_and_a_wrong_value_fails(self):
        r = self.run_it([{"selector": "#cards", "style": ["display", "block"]}])
        self.assertTrue(r.ok, r.failures)
        for sel, want, seen in (("#cards", "flex", "display 'block'"), ("#missing", "block", "(no match)")):
            r = self.run_it([{"selector": sel, "style": ["display", want]}])
            self.assertFalse(r.ok, sel)
            self.assertIn(seen, r.failures[0])

    def test_topmost_uncovered_and_descendant_hits_pass(self):
        r = self.run_it([{"selector": "#clear", "topmost": True}])   # every point lands on the child
        self.assertTrue(r.ok, r.failures)
        r = self.run_it([{"selector": "#round", "topmost": True}])   # a parent's rounded corners are not a cover
        self.assertTrue(r.ok, r.failures)

    def test_topmost_covered_names_the_cover_and_point(self):
        r = self.run_it([{"selector": "#under", "topmost": True}])
        self.assertFalse(r.ok)
        self.assertRegex(r.failures[0], r"covered by div#lid at \(\d+, \d+\)")

    def test_topmost_needs_a_visible_match_with_a_size(self):
        for sel in ("#missing", "#empty"):
            r = self.run_it([{"selector": sel, "topmost": True}])
            self.assertFalse(r.ok, sel)
            self.assertIn("no visible match", r.failures[0])

    def test_scroll_moves_at_once_and_fails_when_it_cannot(self):
        seen = []
        orig = ic.evaluate

        def spy(page, e, **kw):
            seen.append(page.locator("#box").evaluate("el => el.scrollTop"))
            return orig(page, e, **kw)
        with mock.patch.object(ic, "evaluate", spy):
            r = self.run_it([{"selector": "#box", "visible": True}], steps=[{"scroll": ["#box", 200]}])
        self.assertTrue(r.ok, r.failures)
        self.assertEqual(seen, [200])   # despite scroll-behavior: smooth
        for sel, why in (("#flat", "did not move"), ("#missing", "step")):
            r = self.run_it([{"selector": "#cards", "visible": True}], steps=[{"scroll": [sel, 20]}])
            self.assertFalse(r.ok, sel)
            self.assertIn(why, r.failures[0])

    def test_swipe_drags_a_finger_up_and_fails_off_screen_or_missing(self):
        spec = self.spec([{"selector": "#cards", "visible": True}], steps=[{"swipe": "#go"}])
        spec["checks"][0].update(touch=True, viewport=[390, 600])
        seen = []
        orig = ic.evaluate

        def spy(page, e, **kw):
            seen.append(page.evaluate("() => scrollY"))
            return orig(page, e, **kw)
        tall = PAGE.replace("</body>", '<div id="far" style="margin-top:2000px">far</div></body>')
        with mock.patch.object(ic, "evaluate", spy), mock.patch(__name__ + ".PAGE", tall):
            r = ic.run_spec([spec], self.url)
            self.assertTrue(r.ok, r.failures)
            self.assertGreater(seen[0], 0)   # the page scrolled under the finger
            for sel, why in (("#far", "off screen"), ("#missing", "step")):
                spec["checks"][0]["steps"] = [{"swipe": sel}]
                r = ic.run_spec([spec], self.url)
                self.assertFalse(r.ok, sel)
                self.assertIn(why, r.failures[0])

    def test_tap_on_a_target_below_the_fold_opens_its_box(self):
        # The site's own tooltip script: a title opens only on the tap it sees, and not right after a scroll.
        js = "".join((ROOT / "js" / f).read_text(encoding="utf-8") for f in ("popup-place.js", "tooltip.js"))
        page = PAGE.replace("</body>", '<style>.chart-tooltip { position: fixed }</style>'
                            '<div id="far" style="margin-top:2000px" title="Far words">far</div>'
                            '<script>window.Chart = { defaults: { plugins: { tooltip: {} } }, instances: {} };</script>'
                            f"<script>{js}</script></body>")
        spec = self.spec([{"selector": ".chart-tooltip.tip-live", "text": "Far words"}], steps=[{"tap": "#far"}])
        spec["checks"][0].update(touch=True, viewport=[390, 600])
        with mock.patch(__name__ + ".PAGE", page):
            r = ic.run_spec([spec], self.url)
        self.assertTrue(r.ok, r.failures)

    def test_failure_line_carries_url_selector_operator_expected_observed(self):
        r = self.run_it([{"selector": ".card", "count": 3}])
        line = r.failures[0]
        for part in (self.url + "/p/zed", ".card", "count", "expected 3", "observed 2", "feat-x: t"):
            self.assertIn(part, line)

    def test_steps_run_before_expectations(self):
        steps = [{"click": "#go"}, {"select": ["#s", "y"]}, {"wait_for": ".char-card"}]
        r = self.run_it([{"selector": ".char-card", "count": 2}], steps=steps)
        self.assertTrue(r.ok, r.failures)

    def test_never_ready_is_inconclusive_not_a_pass(self):
        r = ic.run_spec([self.spec([{"selector": ".nothing", "absent": True}], path="/never")], self.url)
        self.assertFalse(r.ok)
        self.assertTrue(r.inconclusive)
        self.assertIn("inconclusive", r.failures[0])
        self.assertIn("never reached its loaded state", r.failures[0])

    def test_a_failing_step_fails(self):
        r = self.run_it([{"selector": "#cards", "visible": True}], steps=[{"click": "#missing"}])
        self.assertFalse(r.ok)
        self.assertIn("step", r.failures[0])

    def test_screenshot_only_on_failure_unless_asked(self):
        with tempfile.TemporaryDirectory() as d:
            ic.run_spec([self.spec([{"selector": ".card", "count": 2}])], self.url, shots_dir=d)
            self.assertEqual(list(Path(d).glob("*.png")), [])
            r = ic.run_spec([self.spec([{"selector": ".card", "count": 9}])], self.url, shots_dir=d)
            self.assertEqual(len(list(Path(d).glob("*fail.png"))), 1)
            self.assertEqual(len(r.shots), 1)
            ic.run_spec([self.spec([{"selector": ".card", "count": 2}])], self.url, shots_dir=d, keep_shots=True)
            self.assertEqual(len(list(Path(d).glob("*ok.png"))), 1)

    def test_baseline_semantics(self):
        # a new expectation must fail; an old one must pass
        r = self.run_it([{"selector": ".char-card", "min": 1, "new": True}, {"selector": ".card", "count": 2}], baseline=True)
        self.assertTrue(r.ok, r.failures)
        # a new expectation that already passes proves nothing
        r = self.run_it([{"selector": ".card", "count": 2, "new": True}], baseline=True)
        self.assertFalse(r.ok)
        self.assertIn("already passes on the baseline", r.failures[0])
        # an old expectation that fails on the baseline is reported
        r = self.run_it([{"selector": ".char-card", "min": 1}], baseline=True)
        self.assertFalse(r.ok)
        self.assertIn("fails on the baseline", r.failures[0])
        # the same spec on the real build: new expectations must pass
        r = self.run_it([{"selector": ".char-card", "min": 1, "new": True}])
        self.assertFalse(r.ok)

    def test_baseline_never_ready_and_failed_step_are_inconclusive(self):
        r = ic.run_spec([self.spec([{"selector": ".x", "min": 1, "new": True}], path="/never")], self.url, baseline=True)
        self.assertTrue(r.inconclusive and not r.ok)
        r = self.run_it([{"selector": ".char-card", "min": 1, "new": True}], steps=[{"click": "#absent-button"}], baseline=True)
        self.assertTrue(r.inconclusive and not r.ok)

    def test_player_comes_from_the_spec_else_the_default(self):
        s = self.spec([{"selector": ".card", "count": 2}])
        del s["player"]
        seen = []
        orig = ic._run_check
        with mock.patch.object(ic, "_run_check", lambda page, chk, url, *a: (seen.append(url), orig(page, chk, url, *a))[1]):
            ic.run_spec([s], self.url, player_default="dflt")
        self.assertTrue(seen[0].endswith("/p/dflt"), seen)


HALL_HTML = """<!doctype html><html><body><div id="r" hidden></div><script>
const show = t => { const r = document.getElementById('r'); r.textContent = t; r.hidden = false; };
if (location.pathname === '/asks') fetch('/users/_hall.json.gz', {cache: 'no-cache'}).then(r => r.json()).then(d => show(d.feats.k));
else show('stubbed');
</script></body></html>"""


class HallPage(Quiet):
    def do_GET(self):
        body = HALL_HTML.encode()
        self.send_response(404 if self.path.startswith("/users/") else 200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class HallStubBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HallPage)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_it(self, path):
        c = {"name": "t", "path": path, "ready_when": "#r", "hall_stub": {"feats": {"k": "stubbed"}},
             "expect": [{"selector": "#r", "text": "stubbed"}]}
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "checks": [c]}
        with mock.patch.object(ic, "EXPECT_TIMEOUT_MS", 400):
            return ic.run_spec([spec], self.url)

    def test_the_page_gets_the_specs_document(self):
        self.assertEqual(self.run_it("/asks").failures, [])

    def test_a_page_that_never_asks_fails(self):
        res = self.run_it("/silent")  # its expectation would pass: only the missing request fails it
        self.assertTrue(res.inconclusive)
        self.assertTrue(any("never requested" in f for f in res.failures), res.failures)


# As site/boot.js: the catalog's fight figures, replaced by the live file's when it loads.
DEMAND_HTML = """<!doctype html><html><body><script>
(async () => {
  let demand = "none";
  if (location.pathname !== "/silent") demand = (await (await fetch("/catalog.0a1b2c.json")).json()).fightDemand.from;
  let live = "none";
  if (location.pathname === "/live") live = (await (await fetch("/users/_fight-demand.json.gz")).json()).from || "?";
  document.body.insertAdjacentHTML("beforeend", "<p id=r>catalog " + demand + ", live " + live + "</p>");
})();
</script></body></html>"""


class DemandPage(Quiet):
    def do_GET(self):
        if self.path.endswith((".json", ".json.gz")):
            kind, body = "application/json", json.dumps({"fightDemand": {"from": "bundle"}, "from": "server"}).encode()
        else:
            kind, body = "text/html", DEMAND_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class DemandStubBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DemandPage)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_it(self, path, text):
        c = {"name": "t", "path": path, "ready_when": "#r",
             "fight_demand_stub": {"encounters": {"E": {}}, "cuts": {"run": {}}, "from": "stub"},
             "expect": [{"selector": "#r", "text": text}]}
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "checks": [c]}
        with mock.patch.object(ic, "EXPECT_TIMEOUT_MS", 400):
            return ic.run_spec([spec], self.url)

    def test_neither_the_bundles_figures_nor_the_live_ones_reach_the_page(self):
        self.assertEqual(self.run_it("/live", "catalog stub, live stub").failures, [])
        self.assertEqual(self.run_it("/local", "catalog stub, live none").failures, [])

    def test_a_page_whose_catalog_was_not_replaced_fails(self):
        res = self.run_it("/silent", "catalog none")  # its expectation would pass: only the missing catalog fails it
        self.assertTrue(res.inconclusive)
        self.assertTrue(any("catalog.json was not replaced" in f for f in res.failures), res.failures)


class Engines(unittest.TestCase):
    """Which browser a check runs in, with a stand-in Playwright."""

    def run_engines(self, *engines, missing=()):
        launched, used = [], []

        class Page:
            def on(self, *a):
                pass

        class Browser:
            def __init__(self, name):
                self.name, self.closed = name, False

            def new_context(self, **kw):
                return mock.Mock(new_page=lambda: (used.append(self.name), Page())[1])

            def close(self):
                self.closed = True

        class Engine:
            def __init__(self, name):
                self.name = name

            def launch(self):
                if self.name in missing:
                    raise RuntimeError("Executable doesn't exist")
                launched.append(Browser(self.name))
                return launched[-1]

        pw = mock.MagicMock()
        pw.return_value.__enter__.return_value = mock.Mock(chromium=Engine("chromium"), webkit=Engine("webkit"))
        spec = good()
        base = spec["checks"][0]
        spec["checks"] = [{**base, **({"engine": e} if e else {})} for e in engines]
        with mock.patch.object(ic, "_need_playwright", lambda: pw), mock.patch.object(ic, "_run_check", lambda *a: None):
            res = ic.run_spec([spec], "http://127.0.0.1:1")
        return res, [b.name for b in launched], used, all(b.closed for b in launched)

    def test_each_engine_used_starts_once_and_runs_its_own_checks(self):
        res, launched, used, closed = self.run_engines(None, "webkit", "chromium", "webkit")
        self.assertEqual((launched, used, closed, res.passed),
                         (["chromium", "webkit"], ["chromium", "webkit", "chromium", "webkit"], True, 4))

    def test_an_unused_engine_is_not_started(self):
        self.assertEqual(self.run_engines(None, None)[1], ["chromium"])
        self.assertEqual(self.run_engines("webkit")[1], ["webkit"])

    def test_a_missing_engine_is_an_error_never_a_pass(self):
        with self.assertRaisesRegex(ic.IntentError, "webkit did not start.*playwright install webkit"):
            self.run_engines("webkit", missing=("webkit",))


class NoPlaywright(unittest.TestCase):
    def test_missing_playwright_is_an_error_never_a_skip(self):
        with mock.patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}):
            with self.assertRaisesRegex(ic.IntentError, "Playwright is not installed"):
                ic.run_spec([good()], "http://127.0.0.1:1")


class Cookie(unittest.TestCase):
    def test_cookie_is_minted_from_the_main_checkout_context_and_never_needs_argv(self):
        with tempfile.TemporaryDirectory() as d:
            main = Path(d) / "main"
            (main / "infra").mkdir(parents=True)
            sh(main, "git", "init", "-q")
            (main / "infra" / "cdk.context.json").write_text(json.dumps({"gammaAllowedSteamIds": ["123"], "gammaSessionSecret": "s"}))
            c = ic.gamma_cookie(main)
            self.assertRegex(c, r"^123\.\d+\.[0-9a-f]{64}$")
            (main / "infra" / "cdk.context.json").unlink()
            with self.assertRaises(ic.IntentError):
                ic.gamma_cookie(main)


class ServeLocalRefusals(unittest.TestCase):
    def test_refuses_loudly_when_inputs_are_missing(self):
        with tempfile.TemporaryDirectory() as d:
            sh(d, "git", "init", "-q")
            with self.assertRaisesRegex(ic.IntentError, "missing tools/preview.py"):
                with ic.serve_local(d):
                    pass


class Rederive(unittest.TestCase):
    """serve_local's "rederive" option: a scratch copy re-derived with the worktree's own code, then removed."""

    def setUp(self):
        import gzip
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.main, self.wt, self.scratch = self.base / "main", self.base / "wt", self.base / "scratch"
        data = self.main / "local_data"
        (data / "users" / "pat").mkdir(parents=True)
        (data / "ids").mkdir()
        (data / "telemetry" / "111").mkdir(parents=True)
        self.wt.mkdir()
        (data / "users" / "pat.json.gz").write_bytes(b"profile")
        (data / "users" / "pat" / "2026-12.json.gz").write_bytes(b"month")
        (data / "users" / "other.json.gz").write_bytes(b"someone else")
        (data / "users" / "_index.json.gz").write_bytes(b"index")
        (data / "telemetry" / "111" / "1.json.gz").write_bytes(b"log")
        with gzip.open(data / "ids" / "111.json.gz", "wt", encoding="utf-8") as f:
            f.write('{"slug": "pat"}')
        self.calls = []
        self.during = None
        for target, value in (("main_checkout", lambda wt: self.main), ("_python", lambda main: "py")):
            p = mock.patch.object(ic, target, value)
            p.start()
            self.addCleanup(p.stop)
        self.outcome = (0, '{"runs": 3, "added": 3, "unreadable": 0, "cleared": 0, "errors": 0, "exhausted": 0}\n', "")
        p = mock.patch.object(ic.subprocess, "run", side_effect=self.fake_run)
        p.start()
        self.addCleanup(p.stop)

    def fake_run(self, cmd, **kw):
        self.calls.append((cmd, kw))
        dest = Path(cmd[4])
        self.during = sorted(str(x.relative_to(dest)).replace(os.sep, "/") for x in dest.rglob("*") if x.is_file())
        code, out, err = self.outcome
        return subprocess.CompletedProcess(cmd, code, out, err)

    def run_derive(self, label="branch", slug="feat-x"):
        with ic.rederived_users(self.wt, "pat", slug, label, scratch_root=self.scratch) as users:
            self.users = users
            self.existed = users.is_dir()
        return self.calls[-1]

    def test_a_scratch_copy_is_derived_with_the_worktrees_code_and_removed(self):
        cmd, kw = self.run_derive("baseline")
        self.assertEqual(kw["cwd"], self.wt.resolve())
        self.assertEqual(cmd[4:], [str(self.scratch / "feat-x" / "baseline"), "111", "pat", str(self.main)])
        self.assertEqual(cmd[3], str(self.wt.resolve()))  # the code that reads the logs is this worktree's own
        self.assertEqual(self.during, ["telemetry/111/1.json.gz", "users/_index.json.gz", "users/pat.json.gz",
                                       "users/pat/2026-12.json.gz"])
        self.assertTrue(self.existed)
        self.assertEqual(self.users, self.scratch / "feat-x" / "baseline" / "users")
        self.assertFalse((self.scratch / "feat-x" / "baseline").exists())
        self.assertEqual(sorted(p.name for p in (self.main / "local_data" / "users").iterdir()),
                         ["_index.json.gz", "other.json.gz", "pat", "pat.json.gz"])  # the main checkout is only read

    def test_branch_and_baseline_each_get_their_own_folder_and_code(self):
        other = self.base / "baseline-wt"
        other.mkdir()
        self.run_derive("branch")
        with ic.rederived_users(other, "pat", "feat-x", "baseline", scratch_root=self.scratch):
            pass
        (c1, k1), (c2, k2) = self.calls
        self.assertNotEqual(c1[4], c2[4])
        self.assertEqual((k1["cwd"], k2["cwd"]), (self.wt.resolve(), other.resolve()))
        self.assertEqual(c2[3], str(other.resolve()))

    def test_a_stale_scratch_folder_is_replaced_not_reused(self):
        old = self.scratch / "feat-x" / "branch"
        old.mkdir(parents=True)
        (old / "stale.txt").write_text("x")
        self.run_derive()
        self.assertNotIn("stale.txt", self.during)

    def test_a_failed_or_partial_rederivation_is_an_error_and_cleans_up(self):
        for outcome in ((1, "", "Traceback boom"), (0, "not json", ""), (0, '{"runs": 0, "errors": 0, "exhausted": 0}', ""),
                        (0, '{"runs": 5, "errors": 1, "exhausted": 0}', ""), (0, '{"runs": 5, "errors": 0, "exhausted": 2}', "")):
            self.outcome = outcome
            with self.assertRaisesRegex(ic.IntentError, "rederive"):
                self.run_derive()
            self.assertFalse((self.scratch / "feat-x" / "branch").exists(), outcome)

    def test_missing_data_is_an_error(self):
        with self.assertRaisesRegex(ic.IntentError, "no local ids"):
            with ic.rederived_users(self.wt, "nobody", "feat-x", "branch", scratch_root=self.scratch):
                pass
        with self.assertRaisesRegex(ic.IntentError, "scratch folder"):
            with ic.rederived_users(self.wt, "pat", "feat-x", "branch", scratch_root=self.base / "no-drive" / "scratch"):
                pass

    def test_reparse_copies_only_the_listed_uploads_and_hands_them_to_the_worktree(self):
        data = self.main / "local_data"
        (data / "raw" / "111").mkdir(parents=True)
        (data / "coop").mkdir()
        (data / "coop" / "s.json.gz").write_bytes(b"seed")
        one, two = "20260101T000000Z", "20260102T000000Z"
        full = one + "-AAAAAAAAAAAAAAAA.mod.ndjson.gz"
        for name in (full, two + "-BBBBBBBBBBBBBBBB.ndjson.gz"):
            (data / "raw" / "111" / name).write_bytes(b"raw")
        with ic.rederived_users(self.wt, "pat", "feat-x", "branch", scratch_root=self.scratch,
                                reparse=[one]):
            pass
        cmd, _ = self.calls[-1]
        self.assertEqual(cmd[-1], full)
        self.assertEqual([p for p in self.during if p.startswith(("raw/", "coop/"))], ["coop/s.json.gz", "raw/111/" + full])
        self.assertIn("ids/111.json.gz", self.during)

    def refused_upload(self, message):
        with self.assertRaisesRegex(ic.IntentError, message):
            with ic.rederived_users(self.wt, "pat", "feat-x", "branch", scratch_root=self.scratch,
                                    reparse=["20260101T000000Z"]):
                pass
        self.assertEqual(self.calls, [])

    def test_a_missing_upload_is_refused_before_anything_runs(self):
        self.refused_upload(r"no raw upload 20260101T000000Z for pat. Copy .*local_data")

    def test_two_uploads_with_one_stamp_are_refused(self):
        raw = self.main / "local_data" / "raw" / "111"
        raw.mkdir(parents=True)
        for name in ("20260101T000000Z-AAAAAAAAAAAAAAAA.ndjson.gz", "20260101T000000Z-BBBBBBBBBBBBBBBB.mod.ndjson.gz"):
            (raw / name).write_bytes(b"raw")
        self.refused_upload(r"2 raw uploads of pat start 20260101T000000Z")

    def test_held_or_rejected_runs_refuse_the_reparse_with_the_counts(self):
        """The real REDERIVE script, against stand-ins for the worktree's modules."""
        stubs = self.base / "stubs"
        stubs.mkdir()
        (stubs / "preview.py").write_text("ROOT = None\ndef sync_inputs(*a): pass\ndef borrowed_names(m): return [[]]\n")
        (stubs / "rebuild_profiles.py").write_text("def rederive_measured(*a, **k): return {'runs': 1}\n")
        name = "20260101T000000Z-AAAAAAAAAAAAAAAA.ndjson.gz"

        def run(**counts):
            got = {"status": "done", "slug": "pat", "added": 3, "duplicates": 0, **counts}
            (stubs / "handler.py").write_text(f"def DirStore(root): pass\ndef process_upload(*a, **k): return {got!r}\n")
            return REAL_RUN([sys.executable, "-B", "-c", ic.REDERIVE, str(stubs), "root", "111", "pat", "main", name],
                                  cwd=stubs, capture_output=True, text=True)

        self.assertEqual(run(held=0, rejected=0).returncode, 0)
        for held, rejected in ((2, 0), (0, 1)):
            p = run(held=held, rejected=rejected)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(f"20260101T000000Z left runs out: {held} held, {rejected} rejected", p.stderr)
            self.assertNotIn("AAAAAAAAAAAAAAAA", p.stderr)

    def test_serve_local_serves_the_scratch_users_only_when_asked(self):
        seen = []

        @__import__("contextlib").contextmanager
        def fake_serve(wt, players, startup_s, users=None):
            seen.append(users)
            yield "http://x"
        with mock.patch.object(ic, "_serve_local", fake_serve), \
                mock.patch.object(ic, "SCRATCH_ROOT", self.scratch):
            with ic.serve_local(self.wt, ["pat"]) as url:
                self.assertEqual(url, "http://x")
            with ic.serve_local(self.wt, ["pat"], rederive=True, slug="feat-x", label="branch") as url:
                self.assertTrue(seen[-1].is_dir())
        self.assertIsNone(seen[0])
        self.assertEqual(seen[1], self.scratch / "feat-x" / "branch" / "users")
        self.assertEqual(len(self.calls), 1)  # a plain run never re-derives




class PatchedRuns(unittest.TestCase):
    DOC = {"runs": [{"ts": 5, "mods": [{"id": "A", "version": "2"}]}, {"ts": 9}, {"ts": 7}]}

    def test_patches_newest_run_only_and_leaves_the_original(self):
        orig = copy.deepcopy(self.DOC)
        out = ic.patch_month(self.DOC, "SpeedX")
        self.assertEqual(self.DOC, orig)
        self.assertEqual(out["runs"][1]["mods"], [{"id": "SpeedX", "version": "1.0"}])
        self.assertEqual(out["runs"][0], orig["runs"][0])
        self.assertEqual(out["runs"][2], orig["runs"][2])

    def test_keeps_other_mods_and_does_not_duplicate(self):
        doc = {"runs": [{"ts": 1, "mods": [{"id": "A", "version": "2"}, {"id": "SpeedX", "version": "0.1"}]}]}
        mods = ic.patch_month(doc, "SpeedX")["runs"][0]["mods"]
        self.assertEqual(mods, [{"id": "A", "version": "2"}, {"id": "SpeedX", "version": "1.0"}])

    def test_tie_takes_the_last(self):
        out = ic.patch_month({"runs": [{"ts": 3}, {"ts": 3}]}, "M")
        self.assertNotIn("mods", out["runs"][0])
        self.assertIn("mods", out["runs"][1])

    def test_no_run_raises(self):
        for doc in ({"runs": []}, {}, []):
            with self.assertRaises(ic.PatchError):
                ic.patch_month(doc, "M")
        with self.assertRaises(ic.PatchError):
            ic.patch_month(self.DOC, "M", "oldest")

    def test_newest_month_is_sorted_and_empty_raises(self):
        self.assertEqual(ic.newest_month({"months": {"2026-02": [1], "2025-12": [2], "2026-11": [3]}}), "2026-11")
        for s in ({}, {"months": {}}, {"runs": []}):
            with self.assertRaises(ic.PatchError):
                ic.newest_month(s)

    def test_linked_run_is_the_newest_shared_with_only_that_player(self):
        coop = {"runs": {"5": {"with": [{"slug": "bob"}]}, "9": {"with": [{"slug": "bob"}, {"slug": "cy"}]},
                         "7": {"with": [{"slug": "bob"}]}, "8": {"with": [{"slug": "cy"}]}}}
        self.assertEqual(ic.linked_ts(coop, "bob"), 7)
        with self.assertRaises(ic.PatchError):
            ic.linked_ts(coop, "dee")
        out = ic.patch_rolls(self.DOC, 7, [{"floor": 9}])
        self.assertEqual([r.get("relicRolls") for r in out["runs"]], [None, None, [{"floor": 9}]])
        self.assertNotIn("relicRolls", self.DOC["runs"][2])
        self.assertIsNone(ic.patch_rolls(self.DOC, 6, [{"floor": 9}]))

    def test_route_lets_head_through_and_patches_the_get(self):
        page = mock.Mock()
        page.context.request.get.return_value.body.return_value = json.dumps({"months": {"2026-02": [1]}}).encode()
        state = ic._patch_runs_route(page, "http://h/p/zed", "zed", {"mod": "SpeedX", "which": "newest"})
        answer = page.route.call_args[0][1]

        head = mock.Mock()
        head.request.method, head.request.url = "HEAD", "http://h/users/zed/2026-02.json.gz"
        answer(head)
        head.fallback.assert_called_once_with()
        head.fetch.assert_not_called()
        head.fulfill.assert_not_called()
        self.assertEqual(state, {"applied": 0, "error": None})

        get = mock.Mock()
        get.request.method, get.request.url = "GET", "http://h/users/zed/2026-02.json.gz?v=abc"
        get.fetch.return_value.status = 200
        get.fetch.return_value.body.return_value = ic.encode_gz(self.DOC)
        answer(get)
        self.assertEqual(state, {"applied": 1, "error": None})
        runs = json.loads(get.fulfill.call_args.kwargs["body"])["runs"]
        self.assertEqual(runs[1]["mods"], [{"id": "SpeedX", "version": "1.0"}])

    def test_gz_round_trip(self):
        self.assertEqual(json.loads(ic.gunzip_if_needed(ic.encode_gz(self.DOC))), self.DOC)
        self.assertEqual(ic.gunzip_if_needed(b'{"a":1}'), b'{"a":1}')


PROFILE_HTML = """<!doctype html><html><body><div id="r" hidden></div><script>
fetch('/users/zed.json.gz').then(r=>r.json()).then(async s=>{
  const ms=Object.keys(s.months).sort(); let n=0;
  for (const m of ms){const d=await (await fetch('/users/zed/'+m+'.json.gz')).json();
    n+=d.runs.filter(r=>(r.mods||[]).some(x=>x.id==='SpeedX')).length;}
  document.getElementById('r').textContent=String(n); document.getElementById('r').hidden=false;});
</script></body></html>"""


class ProfileServer(http.server.BaseHTTPRequestHandler):
    FILES = {"/users/zed.json.gz": {"months": {"2026-01": [1], "2026-02": [2, 3]}},
             "/users/zed/2026-01.json.gz": {"runs": [{"ts": 1}]},
             "/users/zed/2026-02.json.gz": {"runs": [{"ts": 2}, {"ts": 3}]}}
    EMPTY = False

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/p/"):
            body, ctype, enc = PROFILE_HTML.encode(), "text/html", None
        elif path in self.FILES:
            doc = dict(self.FILES[path])
            if self.EMPTY and "runs" in doc:
                doc["runs"] = []
            body, ctype, enc = ic.encode_gz(doc), "application/json", "gzip"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if enc:
            self.send_header("Content-Encoding", enc)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class PatchedRunsBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProfileServer)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for name, v in (("EXPECT_TIMEOUT_MS", 400), ("READY_TIMEOUT_MS", 1500)):
            p = mock.patch.object(ic, name, v)
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, patch, count):
        c = {"name": "t", "path": "/p/{player}", "ready_when": "#r", "expect": [{"selector": "#r", "text": str(count)}]}
        if patch:
            c["patch_runs"] = patch
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}
        return ic.run_spec([spec], self.url)

    def test_exactly_one_run_gets_the_mod(self):
        self.assertEqual(self.run_it({"mod": "SpeedX", "which": "newest"}, 1).failures, [])
        self.assertEqual(self.run_it(None, 0).failures, [])

    def test_no_run_to_patch_fails_loudly(self):
        ProfileServer.EMPTY = True
        self.addCleanup(setattr, ProfileServer, "EMPTY", False)
        res = self.run_it({"mod": "SpeedX", "which": "newest"}, 1)
        self.assertTrue(any("patch_runs" in f for f in res.failures), res.failures)


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class RequestsBrowser(PatchedRunsBrowser):
    """PROFILE_HTML asks for the summary and each of its two months at plain addresses."""
    MONTHS = r"^/users/{player}/\d{4}-\d{2}\.json\.gz$"

    def run_requests(self, baseline=False, **e):
        c = {"name": "t", "path": "/p/{player}", "ready_when": "#r", "expect": [e]}
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}
        return ic.run_spec([spec], self.url, baseline=baseline)

    def test_min_and_max_count_the_requests(self):
        for e in ({"min": 2}, {"max": 2}):
            self.assertEqual(self.run_requests(request=self.MONTHS, **e).failures, [])
        self.assertEqual(self.run_requests(request=r"\.json\.gz\?v=", max=0).failures, [])
        for e in ({"min": 3}, {"max": 1}):
            failures = self.run_requests(request=self.MONTHS, **e).failures
            self.assertEqual(len(failures), 1, failures)
            self.assertIn(f"request {self.MONTHS}", failures[0])
            self.assertIn("observed 2", failures[0])
            self.assertNotIn("2026-01", failures[0])   # the pattern and the count, never what matched

    def test_a_new_one_that_passes_on_the_baseline_proves_nothing(self):
        res = self.run_requests(baseline=True, request=self.MONTHS, min=1, new=True)
        self.assertTrue(any("already passes" in f for f in res.failures), res.failures)

    test_exactly_one_run_gets_the_mod = test_no_run_to_patch_fails_loudly = None   # the parent's own tests


CHART_PAGE = """<!doctype html><html><body><p id="r">ok</p>
<canvas id="c" width="100" height="60"></canvas><canvas id="bare" width="10" height="10"></canvas><div id="div"></div>
<script src="/chart.js"></script><script>
const make = (C = Chart, id = 'c') => new C(document.getElementById(id), {type: 'line',
  data: {labels: [1], datasets: [{data: [1]}]}, options: {responsive: false, animation: false}});
BODY
</script></body></html>"""
# Each page's script, and what it leaves on #c.
CHART_BODIES = {
    # 1 (built) + 2 + destroyed, then a subclass: 1 (built) + 1 = 5. this, arguments and the return value pass through.
    "counts": """let a = make(); a.update(); a.update('none'); a.destroy();
        class Sub extends Chart { update(mode) { return super.update(mode); } }
        const b = make(Sub); if (b.update('none') !== undefined || Chart.getChart(b.canvas) !== b)
          document.getElementById('r').textContent = 'changed';""",
    "late": """const a = make(); setTimeout(() => a.update('none'), 300);
        setTimeout(() => { const i = new Image(); i.onload = i.onerror = () => a.update('none'); i.src = '/slow.png'; }, 100);""",
    "tamper": """const a = make(); a.update();
        for (const k of Object.getOwnPropertyNames(window).filter(k => k.startsWith('__intentCharts'))) {
          try { window[k] = () => ({found: true, canvas: true, hooked: true, count: 0, chart: true}); } catch (e) {}
          try { delete window[k]; } catch (e) {}
          try { Object.defineProperty(window, k, {value: null}); } catch (e) {}
        }
        window.__chartUpdates = 0; window.chartUpdates = {c: 0};""",
    "nochart": "",
    "silent": """window.Chart = class { static getChart() { return {}; } update() {} };""",
    "busy": "const a = make(); setInterval(() => a.update('none'), 100);",
    "destroyed": "make().destroy();",
    # 1 (built), then its box is widened: Chart.js resizes it with an update of its own.
    "responsive": """const box = document.createElement('div'); box.style.cssText = 'width:200px;height:100px';
        const cv = document.getElementById('c'); cv.before(box); box.append(cv);
        new Chart(cv, {type: 'line', data: {labels: [1], datasets: [{data: [1]}]},
          options: {responsive: true, maintainAspectRatio: false, animation: false}});
        setTimeout(() => { box.style.width = '300px'; }, 200);""",
}
NO_GLOBAL = CHART_PAGE.replace('<script src="/chart.js"></script>', "").replace("BODY", "")


class ChartServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        name, ctype = self.path.split("/")[-1], "text/html"
        if name == "chart.js":
            body, ctype = (Path(ic.__file__).resolve().parents[1] / "vendor" / "chart.umd.js").read_bytes(), "text/javascript"
        elif name == "slow.png":
            time.sleep(0.9)
            body, ctype = b"", "image/png"
        elif name == "noglobal":
            body = NO_GLOBAL.encode()
        else:
            body = CHART_PAGE.replace("BODY", CHART_BODIES.get(name, "")).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class ChartUpdatesBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ChartServer)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_page(self, page, baseline=False, selector="#c", **e):
        c = {"name": "t", "path": "/" + page, "ready_when": "#r", "expect": [{"chart_updates": selector, **e}]}
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}
        return ic.run_spec([spec], self.url, baseline=baseline)

    def test_counts_every_chart_on_the_canvas_including_subclasses(self):
        for e in ({"min": 5}, {"max": 5}):
            self.assertEqual(self.run_page("counts", **e).failures, [])
        for e, seen in (({"min": 6}, "#c min expected 6, observed 5"), ({"max": 4}, "#c max expected 4, observed 5")):
            res = self.run_page("counts", **e)
            self.assertEqual(len(res.failures), 1, res.failures)
            self.assertIn(f"chart_updates {seen}", res.failures[0])
            self.assertFalse(res.inconclusive)

    def test_waits_for_late_updates_and_requests_in_flight(self):
        self.assertEqual(self.run_page("late", min=3).failures, [])
        self.assertEqual(self.run_page("late", max=3).failures, [])

    def test_the_pages_own_script_cannot_change_the_count(self):
        self.assertIn("observed 2", self.run_page("tamper", max=1).failures[0])
        self.assertEqual(self.run_page("tamper", min=2).failures, [])

    CASES = (
        ("counts", "#gone", "the canvas is not on the page"),
        ("counts", "#div", "not a canvas"),
        ("counts", "#bare", "no chart was ever built on it"),
        ("nochart", "#c", "no chart was ever built on it"),
        ("noglobal", "#c", "the count hook did not install"),
        ("silent", "#c", "a chart is on it but no update was counted"),
    )

    def test_a_count_that_cannot_be_measured_is_never_a_pass(self):
        for page, selector, why in self.CASES:
            for e in ({"max": 9}, {"min": 0}):
                res = self.run_page(page, selector=selector, **e)
                self.assertEqual(len(res.failures), 1, (page, res.failures))
                self.assertIn(why, res.failures[0])
                self.assertIn(f"expected {list(e.values())[0]}, observed 0", res.failures[0])
                self.assertFalse(res.ok)

    def test_on_the_baseline_those_are_inconclusive_not_an_expected_failure(self):
        for page, selector, why in self.CASES:
            res = self.run_page(page, baseline=True, selector=selector, max=9, new=True)
            self.assertTrue(res.inconclusive and not res.ok, (page, res.failures))
            self.assertIn(why, res.failures[0])

    def test_a_destroyed_chart_has_no_count(self):
        for baseline in (False, True):
            for e in ({"max": 9}, {"min": 1}):
                res = self.run_page("destroyed", baseline=baseline, **e, new=True)
                self.assertEqual(len(res.failures), 1, res.failures)
                self.assertIn("observed 1: no live chart is on the canvas (it was destroyed", res.failures[0])
                self.assertEqual(res.inconclusive, baseline)

    def test_a_selector_is_measured_once_per_check(self):
        with ic._need_playwright()() as pw:
            browser = pw.chromium.launch()
            try:
                for name, later in (("counts", "Chart.getChart(document.getElementById('c')).update('none')"),
                                    ("nochart", "new Chart(document.getElementById('c'), {type: 'line', data: {datasets: []}})")):
                    page = browser.new_page()
                    charts = ic.ChartUpdates(page, self.url)
                    page.goto(f"{self.url}/{name}")

                    def judge(op):
                        try:
                            return charts.evaluate({"chart_updates": "#c", op: 5})[3]
                        except ic.CountError as ex:
                            return str(ex).split("observed ")[1]
                    first = judge("max")
                    page.evaluate(later)   # the page moves on between the two expectations
                    self.assertEqual(judge("min"), first, name)
                    page.close()
            finally:
                browser.close()

    def test_a_responsive_chart_counts_its_own_resize(self):
        for e in ({"min": 2}, {"max": 2}):
            self.assertEqual(self.run_page("responsive", **e).failures, [])

    def test_a_page_that_never_goes_quiet_is_inconclusive(self):
        with mock.patch.object(ic, "QUIET_CAP_S", 1.5):
            for baseline in (False, True):
                res = self.run_page("busy", baseline=baseline, max=999, new=True)
                self.assertTrue(res.inconclusive and not res.ok, res.failures)
                self.assertIn("not quiet within", res.failures[0])

    def test_baseline_semantics(self):
        self.assertEqual(self.run_page("counts", baseline=True, max=2, new=True).failures, [])
        self.assertIn("already passes", self.run_page("counts", baseline=True, max=5, new=True).failures[0])


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class HeldMonthsBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Server(ProfileServer):
            def do_GET(self):
                if not self.path.startswith("/p/"):
                    return super().do_GET()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(("<p id=load>Loading</p>" + PROFILE_HTML).encode())
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for name, v in (("EXPECT_TIMEOUT_MS", 400), ("READY_TIMEOUT_MS", 900), ("STALL_PENDING_S", 0.4)):
            p = mock.patch.object(ic, name, v)
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, hold, ready="#load", expect=None):
        c = {"name": "t", "path": "/p/{player}", "ready_when": ready,
             "expect": [expect or {"selector": "#r", "text": "0"}]}
        if hold is not None:
            c["hold_months"] = hold
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}
        return ic.run_spec([spec], self.url)

    def test_month_files_stay_unanswered_only_when_asked(self):
        hidden = {"selector": "#r[hidden]", "count": 1}
        self.assertEqual(self.run_it(True, expect=hidden).failures, [])
        self.assertFalse(self.run_it(True, ready="#r").ok)
        self.assertEqual(self.run_it(False, ready="#r").failures, [])
        self.assertEqual(self.run_it(None, ready="#r").failures, [])

    def test_a_held_month_is_not_a_stalled_download(self):
        with mock.patch.object(ic, "READY_TIMEOUT_MS", 1500):
            res = self.run_it(True, ready="#r")
        self.assertEqual((res.ok, res.inconclusive, res.retries), (False, True, 0), res.failures)


class StallServer(ProfileServer):
    """ProfileServer whose profile summary can be held (by an event), dropped or answered 500."""
    plan: list = []      # one entry per summary request, in order: "hold", "drop", "slow", "500"; past the end: served
    loads = 0
    release = threading.Event()
    html = None          # served for /p/ instead of PROFILE_HTML
    files: dict = {}     # path -> "hold" or "500", every time

    def do_GET(self):
        path = self.path.split("?")[0]
        cls = StallServer
        if path.startswith("/p/"):
            cls.loads += 1
        how = cls.plan.pop(0) if path == "/users/zed.json.gz" and cls.plan else cls.files.get(path)
        if path.startswith("/p/") and cls.html:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(cls.html.encode())
            return
        if how == "drop":
            return
        if how == "500":
            self.send_response(500)
            self.end_headers()
            return
        if how in ("hold", "slow"):
            cls.release.wait(10 if how == "hold" else 0.5)
            if how == "hold":
                return
        super().do_GET()


@unittest.skipUnless(HAVE_PW, "Playwright is not installed here (use infra\\.venv\\Scripts\\python.exe)")
class StalledDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StallServer)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for name, v in (("EXPECT_TIMEOUT_MS", 300), ("READY_TIMEOUT_MS", 900), ("STALL_PENDING_S", 0.4)):
            p = mock.patch.object(ic, name, v)
            p.start()
            self.addCleanup(p.stop)
        StallServer.loads, StallServer.release = 0, threading.Event()
        self.addCleanup(StallServer.release.set)

    def run_it(self, plan, ready="#r", text="0", html=None, files=None, **kw):
        StallServer.plan, StallServer.html, StallServer.files = list(plan), html, files or {}
        c = {"name": "t", "path": "/p/{player}", "ready_when": ready, "expect": [{"selector": "#r", "text": text}]}
        spec = {"branch": "feat/x", "summary": "s", "acceptance": ["a"], "player": "zed", "checks": [c]}
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            res = ic.run_spec([spec], self.url, **kw)
        return res, [x for x in out.getvalue().splitlines() if x.startswith("RETRY ")]

    def test_one_stall_is_retried_and_leaves_only_a_pass(self):
        with tempfile.TemporaryDirectory() as d:
            res, lines = self.run_it(["hold"], shots_dir=d)
            self.assertEqual(sorted(p.name for p in Path(d).glob("*.png")), ["feat-x--t--stalled.png"])
        self.assertEqual((res.ok, res.failures, res.checks, res.passed, res.retries, StallServer.loads),
                         (True, [], 1, 1, 1, 2))
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r"^RETRY feat-x: t: \S+/p/zed: /users/zed\.json\.gz had not arrived after \d+ s; "
                                   r"loading the page once more$")

    def test_a_second_stall_is_inconclusive_and_names_the_file(self):
        res, lines = self.run_it(["hold", "hold"])
        self.assertEqual((res.ok, res.inconclusive, res.passed, len(res.failures), StallServer.loads, len(lines)),
                         (False, True, 0, 1, 2, 1))
        self.assertIn("second try: /users/zed.json.gz had not arrived", res.failures[0])

    def test_a_dropped_or_very_slow_download_is_retried(self):
        caught = PROFILE_HTML.replace("hidden=false;});", "hidden=false;}).catch(()=>{});")   # as the site does
        res, lines = self.run_it(["drop"], html=caught)
        self.assertEqual((res.ok, StallServer.loads), (True, 2), res.failures)
        self.assertIn("failed to download", lines[0])
        StallServer.loads = 0
        with mock.patch.object(ic, "STALL_SLOW_S", 0.3):
            res, lines = self.run_it(["slow"], ready="#nope")
        self.assertEqual(StallServer.loads, 2)
        self.assertIn("to arrive", lines[0])

    def test_nothing_else_is_retried(self):
        for plan, kw, inconclusive in (([], {"ready": "#nope"}, True), ([], {"text": "7"}, False), (["500"], {}, True)):
            StallServer.loads = 0
            res, lines = self.run_it(plan, **kw)
            self.assertEqual((res.ok, res.inconclusive, res.retries, StallServer.loads, lines),
                             (False, inconclusive, 0, 1, []), (plan, kw, res.failures))

    def test_the_pages_own_cancel_and_an_optional_file_are_not_stalls(self):
        cancel = "<div id=r hidden></div><script>fetch('/users/own.json.gz',{signal:AbortSignal.timeout(100)}).catch(()=>{});"
        optional = "<div id=r hidden></div><script>fetch('/users/_fight-demand.json.gz')"
        for html, held in ((cancel + "throw Error('bug')</script>", "/users/own.json.gz"),
                           (cancel + "</script>", "/users/own.json.gz"),
                           (optional + "</script>", "/users/_fight-demand.json.gz")):
            StallServer.loads = 0
            res, lines = self.run_it([], html=html, files={held: "hold"})
            self.assertEqual((res.inconclusive, res.retries, StallServer.loads, lines), (True, 0, 1, []), html)

    def test_a_page_error_or_a_5xx_switches_the_retry_off_but_a_404_does_not(self):
        def page(first):
            return PROFILE_HTML.replace("<script>", "<script>" + first, 1)
        other = page("fetch('/users/opt.json.gz');")
        for kw in ({"html": page("setTimeout(()=>{throw Error('bug')});")},
                   {"html": other, "files": {"/users/opt.json.gz": "500"}}):
            StallServer.loads = 0
            res, lines = self.run_it(["hold"], **kw)
            self.assertEqual((res.inconclusive, StallServer.loads, lines), (True, 1, []), kw)
        StallServer.loads = 0
        res, lines = self.run_it(["hold"], html=other)   # opt.json.gz is a 404 here
        self.assertEqual((res.ok, res.retries, StallServer.loads, len(lines)), (True, 1, 2, 1), res.failures)


if __name__ == "__main__":
    unittest.main()
