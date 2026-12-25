"""Screenshots of a proposed Hall of Fame page. A mock-up: the site itself is not changed.

Opens the served site's OP runs page (which loads the dashboard bundle), swaps its content for a
page drawn from tools/hall_of_fame_data.py's JSON with the site's own components and classes
(the showcase table and pager, roster-seg, the OP board's select, pill), and saves desktop and
iPhone 16 pictures. Fails if a page scrolls sideways or breaks a word across lines; the phone is
checked at 375 and 393 wide with every record picked.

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
.hof-feats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; align-items: start; }
.hof-feat { min-width: 0; }
.hof-feat h3 { margin: 0 0 8px; }
.hof-select { display: none; }
/* Three tables to a row: tighter cells than the home page's one full-width table. */
.hof-top .showcase-runs :is(td, th) { padding-left: 8px; padding-right: 8px; }
.hof-chips { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 22rem), 1fr)); gap: 8px; }
.hof-chips .pill { justify-content: space-between; gap: 0.75rem; }
.hof-chips .pill span:last-child { display: inline-flex; flex: none; }
.hof-under { display: none; }
@media (max-width: 1100px) { .hof-feats { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 700px) {
  .hof-select { display: block; margin: 0 0 12px; max-width: 100%; }
  .hof-feat h3, .hof-feat:not(.hof-shown) { display: none; }
  /* A record on a phone: the date goes under the player and the character is its head alone. */
  .hof-top .showcase-runs { table-layout: auto; }
  .hof-top .showcase-runs th { width: auto; }
  .hof-top .showcase-runs th:last-child, .hof-top .showcase-runs td.recent-meta, .hof-top .hof-word { display: none; }
  .hof-top .showcase-runs :is(td, th) { overflow-wrap: normal; white-space: nowrap; }
  .hof-top .showcase-runs td.showcase-figure { white-space: normal; }
  .hof-top .showcase-char-icon { margin-right: 0; }
  .hof-top .hof-under { display: block; }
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
  const who = r => `${icons[r.char] ? `<img class="showcase-char-icon" src="${icons[r.char]}" alt="">` : ""}<span style="color:${charColor(r.char)}">${fmtCharName(r.char)}</span>`;
  const date = ts => new Date(ts * 1000).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" });
  const row = r => `<tr>
      <td class="showcase-player"><a class="site-row-name" href="${href(r.slug, r.ts)}">${esc(r.name)}</a><span class="hof-under showcase-char">${who(r)}</span></td>
      <td class="showcase-char">${who(r)}</td>
      <td class="showcase-asc">A${r.asc}</td>
      <td class="recent-meta">${date(r.ts)}</td></tr>`;
  const topRow = (f, r) => `<tr>
      <td class="showcase-player"><a class="site-row-name" href="${href(r.slug, r.ts)}">${esc(r.name)}</a>${r.mp ? `<small class="showcase-run-mode">Multiplayer</small>` : ""}<small class="hof-under showcase-run-mode">${date(r.ts)}</small></td>
      <td class="showcase-char">${icons[r.char] ? `<img class="showcase-char-icon" src="${icons[r.char]}" alt="${fmtCharName(r.char)}">` : ""}<span class="hof-word" style="color:${charColor(r.char)}">${fmtCharName(r.char)}</span></td>
      <td class="showcase-asc">A${r.asc}</td>
      <td class="showcase-figure">${f.key === "fastest" ? clock(r.n) : fmtInt(r.n)}${r.card ? `<small class="showcase-run-mode">${esc(cardInfo(r.card)?.title || fmtCardLabel(r.card))}</small>` : ""}</td>
      <td class="recent-meta">${date(r.ts)}</td></tr>`;
  const head = ["Player", `<span class="hof-word">Character</span>`, "Ascension", "Figure", "When"].map(t => `<th scope="col">${t}</th>`).join("");
  const record = (f, i) => `<div class="hof-feat${i ? "" : " hof-shown"}" data-key="${f.key}">
      <h3>${esc(f.label)}</h3>
      <table class="showcase-runs"><thead><tr>${head}</tr></thead><tbody>${f.rows.map(r => topRow(f, r)).join("")}</tbody></table>
    </div>`;
  const feats = (title, key) => {
    const list = data.feats.filter(f => f.section === key);
    return `<section class="site-list showcase hof-top"><h2>${title}</h2>
      <select class="opb-sort hof-select" aria-label="${title}">${list.map(f => `<option value="${f.key}">${esc(f.label)}</option>`).join("")}</select>
      <div class="hof-feats">${list.map(record).join("")}</div></section>`;
  };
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
  document.querySelectorAll(".hof-select").forEach(select => select.addEventListener("change", () =>
    select.closest("section").querySelectorAll(".hof-feat").forEach(box => box.classList.toggle("hof-shown", box.dataset.key === select.value))));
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
  // A table wider than its column runs over its neighbour without widening the page.
  const spill = [...document.querySelectorAll(".hof-feat, .hof-flawless")].filter(box => box.getClientRects().length)
    .flatMap(box => [...box.querySelectorAll("table")].filter(t => t.getBoundingClientRect().width > box.getBoundingClientRect().width + 0.5)
      .map(t => `${box.dataset.key || "flawless"}: ${Math.round(t.getBoundingClientRect().width - box.getBoundingClientRect().width)}px`));
  return { broken, clipped, spill, scrollWidth: document.documentElement.scrollWidth, width: document.documentElement.clientWidth };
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
    selects = page.locator(".hof-select")
    if context_args.get("is_mobile"):
        size = page.viewport_size
        for width in (375, 393):
            page.set_viewport_size({"width": width, "height": size["height"]})
            for i in range(selects.count()):
                for key in selects.nth(i).locator("option").evaluate_all("all => all.map(o => o.value)"):
                    selects.nth(i).select_option(key)
                    found = page.evaluate(CHECK)
                    result["broken"] += [f"{word} ({key} at {width})" for word in found["broken"]]
                    result["clipped"] += found["clipped"]
                    result["spill"] += [f"{text} at {width}" for text in found["spill"]]
                    if found["scrollWidth"] > width:
                        result["scrollWidth"] = max(result["scrollWidth"], found["scrollWidth"])
                        result.setdefault("wide", []).append(f"{key} at {width}: {found['scrollWidth']}")
            page.set_viewport_size({"width": width, "height": size["height"]})
            print(f"{name}: every record checked at {width}")
        page.set_viewport_size(size)
        for i in range(selects.count()):
            selects.nth(i).select_option(index=0)
    result["tables_shown"] = page.locator(".hof-feat table:visible").count()
    result["missing_art"] = page.evaluate(
        "() => [...document.querySelectorAll('#main-content img')].filter(i => i.offsetParent && i.complete && !i.naturalWidth).map(i => i.src)")
    result["errors"] = errors
    page.screenshot(path=out / f"{name}.png", full_page=True)
    page.screenshot(path=out / f"{name}-top.png")
    context.close()
    print(f"{name}: {json.dumps(result, ensure_ascii=False)}")
    return not (result["broken"] or result["spill"] or errors or result.get("wide") or result["scrollWidth"] > result["width"]
                or result["tables_shown"] != (2 if context_args.get("is_mobile") else 8))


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
