"""noteView in site/boot.js sends no page view from an automated browser (navigator.webdriver).

views.py can only go by the user agent, and Playwright's WebKit has an ordinary Safari one.
The real source runs under node.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

BOOT = Path(__file__).resolve().parents[2] / "site" / "boot.js"


def sent(webdriver):
    source = BOOT.read_text(encoding="utf-8")
    start = source.index('  let lastView = "";')
    note_view = source[start:source.index("\n  };\n", start) + 5]
    script = f"""
      const sent = [], window = {{}};
      Object.defineProperty(globalThis, "navigator", {{ value: {{ webdriver: {json.dumps(webdriver)} }} }});
      const location = {{ pathname: "/u/x/" }};
      const fetch = url => {{ sent.push(url); return Promise.resolve(); }};
      {note_view}
      window.noteView("cards");
      console.log(JSON.stringify(sent));
    """
    out = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, check=True, timeout=30)
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "needs node")
class PageViewPing(unittest.TestCase):
    def test_an_automated_browser_sends_nothing(self):
        self.assertEqual(sent(True), [])

    def test_a_visitor_sends_one_ping(self):
        self.assertEqual(sent(False), ["/seen.txt?p=%2Fu%2Fx&t=cards"])


if __name__ == "__main__":
    unittest.main()
