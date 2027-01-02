"""A picture the browser holds as broken never breaks a chart (js/charts.js safeDrawPlugin).

The browser test draws real Chart.js charts in Playwright's Chromium and is skipped without it."""
import re
import unittest
from pathlib import Path

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "js" / "charts.js").read_text(encoding="utf-8")
REGISTER = "Chart.register(safeDrawPlugin);\n"


def plugin_code():
    """The plugin as charts.js has it, and its registration only if charts.js still registers it."""
    found = re.search(r"^const brokenImagesReported.*?^const safeDrawPlugin = .*?^};\n", SRC, re.S | re.M)
    return (found[0] if found else "") + (REGISTER if "\n" + REGISTER in SRC else "")


# Two charts: Chart.js drawing a broken point image, and a chart's own plugin drawing one.
DRAW = """async () => {
  const broken = new Image();
  await new Promise(done => { broken.onerror = done; broken.src = "data:image/png;base64,AAAA"; });
  const thrown = [];
  const attempt = fn => { try { return fn(); } catch (e) { thrown.push(e.name); } };
  const make = (extra) => {
    const canvas = document.body.appendChild(document.createElement("canvas"));
    return attempt(() => new Chart(canvas, {
      type: "line",
      data: { labels: [1, 2], datasets: [{ data: [1, 2], pointStyle: extra ? "circle" : broken }] },
      options: { animation: false, responsive: false },
      plugins: extra ? [{ id: "own", afterDraw: c => c.ctx.drawImage(broken, 0, 0, 10, 10) }] : [],
    }));
  };
  for (const chart of [make(false), make(true)]) if (chart) attempt(() => { chart.draw(); chart.draw(); });
  const ctx = document.querySelector("canvas").getContext("2d");
  const other = (() => { try { ctx.drawImage(null, 0, 0); } catch (e) { return e.name; } })();
  await new Promise(done => setTimeout(done, 100));
  return { thrown, other };
}"""


@unittest.skipUnless(sync_playwright, "Playwright required")
class InTheBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        try:
            cls.browser = cls.playwright.chromium.launch()
        except PlaywrightError:
            raise unittest.SkipTest("Playwright Chromium not available")
        cls.addClassCleanup(cls.browser.close)

    def draw(self, code):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(e.name))
        page.set_content("<!doctype html><body></body>")
        page.add_script_tag(path=str(ROOT / "vendor" / "chart.umd.js"))
        if code:
            page.add_script_tag(content=code)
        return page.evaluate(DRAW), errors

    def test_without_the_plugin_a_broken_image_throws(self):
        out, errors = self.draw("")
        self.assertIn("InvalidStateError", out["thrown"] + errors)

    def test_with_the_plugin_the_charts_draw_and_the_image_is_reported_once(self):
        out, errors = self.draw(plugin_code())
        self.assertEqual((out["thrown"], errors), ([], ["InvalidStateError"]))
        self.assertEqual(out["other"], "TypeError")  # any other error still throws


class EveryDrawIsOnAChart(unittest.TestCase):
    """The guard is on Chart.js contexts only, so a drawImage call anywhere new needs a look."""

    def test_only_the_known_chart_draws_call_drawimage(self):
        calls = {}
        for folder in ("js", "site"):
            for path in (ROOT / folder).rglob("*"):
                if path.suffix in (".js", ".html"):
                    n = len(re.findall(r"\.drawImage\s*\(", path.read_text(encoding="utf-8")))
                    if n:
                        calls[path.relative_to(ROOT).as_posix()] = n
        self.assertEqual(calls, {"js/charts.js": 1, "js/run-detail.js": 2},
                         "a new drawImage call: draw on a Chart.js chart's ctx, then count it here")

    def test_the_guard_is_registered_before_any_chart_is_built(self):
        self.assertLess(SRC.index(REGISTER), SRC.index("new Chart("))


if __name__ == "__main__":
    unittest.main()
