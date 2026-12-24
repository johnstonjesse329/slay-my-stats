"""Screenshots of a proposed Hall of Fame page. A mock-up: the site itself is not changed.

Opens the served site's OP runs page (which loads the dashboard bundle), swaps its content for a
page drawn from tools/hall_of_fame_data.py's JSON with the site's own components and classes
(opBoardTileHtml, rs-tile, the showcase table and pager, roster-seg, pill), and saves desktop and
iPhone 16 pictures. Fails if the phone page scrolls sideways or breaks a word across lines.

    python build_site.py
    python tools/serve_site.py --port 0 --port-file PORT_FILE     (in the background)
    python tools/hall_of_fame_data.py
    python tools/hall_of_fame_mockup.py --port-file PORT_FILE
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent

# Layout only: every colour, type size and control comes from the site's stylesheets.
CSS = """
.hof-feats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 24px 16px; }
.hof-feat { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.hof-feat .rs-tiles { margin-top: 0; justify-content: flex-start; }
#op-runs .hof-feat .opb-grid { grid-template-columns: minmax(0, 1fr); }
.hof-chips { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 22rem), 1fr)); gap: 8px; }
.hof-chips .pill { justify-content: space-between; gap: 0.75rem; }
.hof-chips .pill span:last-child { display: inline-flex; flex: none; }
.hof-under { display: none; }
@media (max-width: 1100px) { .hof-feats { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 700px) {
  .hof-feat .opb-relics, .hof-feat .opb-cards { display: none; }
  /* Four columns break a long name inside the word: the character goes under the player, as the showcase
     table does with its synergies on a phone. */
  .hof-flawless .showcase-runs { table-layout: auto; }
  .hof-flawless .showcase-runs th { width: auto; }
  .hof-flawless .showcase-runs th:nth-child(2), .hof-flawless .showcase-runs td.showcase-char { display: none; }
  .hof-flawless .showcase-runs :is(td, th) { overflow-wrap: normal; white-space: nowrap; }
  .hof-flawless .hof-under { display: block; }
}
"""

DRAW = """data => {
  const esc = s => escapeHtml(String(s));
  const href = (slug, ts) => `/u/${encodeURIComponent(slug)}` + (ts ? `#detail/${ts}` : "");
  const clock = mins => { const s = Math.round(mins * 60); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const icons = Object.fromEntries(data.chars.map(c => [c, charIconUrl(c)]));
  const feat = f => `<div class="hof-feat">
      <div class="rs-tiles"><div class="rs-tile">
        <span class="rs-big"><b>${f.key === "fastest" ? clock(f.n) : fmtInt(f.n)}</b>${f.card ? `<span class="rs-label">${esc(cardInfo(f.card)?.title || fmtCardLabel(f.card))}</span>` : ""}</span>
        <span class="rs-name">${esc(f.label)}</span>
      </div></div>
      <div class="opb-grid">${opBoardTileHtml(f.run).replaceAll('loading="lazy"', 'loading="eager"')}</div>
    </div>`;
  const feats = (title, key) => `<h2>${title}</h2><div class="hof-feats">${data.feats.filter(f => f.section === key).map(feat).join("")}</div>`;
  const who = r => `${icons[r.char] ? `<img class="showcase-char-icon" src="${icons[r.char]}" alt="">` : ""}<span style="color:${charColor(r.char)}">${fmtCharName(r.char)}</span>`;
  const row = r => `<tr>
      <td class="showcase-player"><a class="site-row-name" href="${href(r.slug, r.ts)}">${esc(r.name)}</a><span class="hof-under showcase-char">${who(r)}</span></td>
      <td class="showcase-char">${who(r)}</td>
      <td class="showcase-asc">A${r.asc}</td>
      <td class="recent-meta">${new Date(r.ts * 1000).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" })}</td></tr>`;
  const total = data.flawless.length;
  const seg = ["All runs", "Solo", "Multiplayer"].map((t, i) => `<button type="button" class="roster-seg-btn" aria-pressed="${!i}">${t}</button>`).join("");
  const chip = p => `<a class="pill" href="${href(p.slug)}"><span>${esc(p.name)}</span><span>${data.chars.map(c =>
      `<img class="char-icon" src="${icons[c]}" alt="${fmtCharName(c)}">`).join("")}</span></a>`;

  document.getElementById("player-name").textContent = "Hall of Fame";
  document.title = "Hall of Fame — Slay My Stats";
  document.querySelectorAll(".site-browse a, .site-links a").forEach(a => a.removeAttribute("aria-current"));
  document.getElementById("main-content").innerHTML = `<section class="site-page"><div id="op-runs">
      ${feats("All-time", "all")}
      ${feats("Since the mod started logging fights", "mod")}
      <section class="site-list showcase hof-flawless">
        <h2>Flawless final boss</h2>
        <div class="showcase-mode-filter"><div class="roster-seg" role="group" aria-label="Mode">${seg}</div></div>
        <table class="showcase-runs"><thead><tr>${["Player", "Character", "Ascension", "When"].map(t => `<th scope="col">${t}</th>`).join("")}</tr></thead>
          <tbody>${data.flawless.slice(0, 10).map(row).join("")}</tbody></table>
        <div class="showcase-pager"><button type="button" disabled>Prev</button><span>1–${Math.min(10, total)} of ${fmtInt(total)}</span><button type="button"${total > 10 ? "" : " disabled"}>Next</button></div>
      </section>
      <h2>A10 on every character</h2>
      <div class="hof-chips">${data.a10.map(chip).join("")}</div>
    </div></section>`;
}"""

# Every visible word that sits on more than one line, text cut off with an ellipsis, and the page's width.
CHECK = """() => {
  const broken = [], clipped = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node; (node = walk.nextNode());) {
    const box = node.parentElement;
    if (!box.closest("#main-content, #player-head") || box.closest("[hidden], .cardface") || !box.getClientRects().length) continue;
    for (const m of node.textContent.matchAll(/[^\\s\\-\\u2013\\u2014/]+/g)) {
      const range = document.createRange();
      range.setStart(node, m.index);
      range.setEnd(node, m.index + m[0].length);
      const tops = [...range.getClientRects()].filter(r => r.width > 0.5).map(r => r.top);
      if (tops.length && Math.max(...tops) - Math.min(...tops) > 4) broken.push(m[0]);
    }
    if (getComputedStyle(box).textOverflow === "ellipsis" && box.scrollWidth > box.clientWidth) clipped.push(node.textContent);
  }
  return { broken, clipped, scrollWidth: document.documentElement.scrollWidth, width: document.documentElement.clientWidth };
}"""


def shoot(browser, context_args, url, data, out, name):
    context = browser.new_context(locale="en-US", **context_args)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url + "/op-runs")
    page.wait_for_selector("#op-runs .opb-tile")
    page.wait_for_load_state("networkidle")
    page.add_style_tag(content=CSS)
    page.evaluate(DRAW, data)
    page.wait_for_load_state("networkidle")
    page.wait_for_function("() => [...document.images].every(i => i.complete || i.loading === 'lazy')")
    page.evaluate("() => document.fonts.ready")
    page.wait_for_timeout(1000)
    result = page.evaluate(CHECK)
    result["missing_art"] = page.evaluate(
        "() => [...document.querySelectorAll('#main-content img')].filter(i => i.offsetParent && i.complete && !i.naturalWidth).map(i => i.src)")
    result["errors"] = errors
    page.screenshot(path=out / f"{name}.png", full_page=True)
    page.screenshot(path=out / f"{name}-top.png")
    context.close()
    print(f"{name}: {json.dumps(result, ensure_ascii=False)}")
    return not (result["broken"] or errors or result["scrollWidth"] > result["width"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port-file", type=Path, required=True)
    ap.add_argument("--data", type=Path, default=ROOT / "output" / "hall-of-fame" / "data.json")
    ap.add_argument("--out", type=Path, default=ROOT / "output" / "hall-of-fame")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port_file.read_text(encoding='utf-8').strip()}"
    data = json.loads(args.data.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        chromium = p.chromium.launch()
        ok = shoot(chromium, {"viewport": {"width": 1920, "height": 1080}}, url, data, args.out, "desktop")
        phone = {k: v for k, v in p.devices["iPhone 16"].items() if k != "default_browser_type"}
        try:
            browser = p.webkit.launch()
            print("phone engine: webkit")
        except Exception as e:  # webkit is not installed everywhere
            browser = chromium
            print(f"phone engine: chromium (webkit unavailable: {str(e).splitlines()[0]})")
        ok = shoot(browser, phone, url, data, args.out, "phone") and ok
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
