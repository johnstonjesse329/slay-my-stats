"""
Browser check of the tables on a phone, in WebKit (the iPhone's engine) at 375, 390 and 430 px, and of the Cards and
Relics table row names on wider screens (WIDE, the same engine). Local only: it starts
its own preview server (like tools/check_overflow.py) and never touches a live site.

    python tools/check_phone_tables.py [--pages cards,relics,...] [--all] [--plant NAME] [-v]

PAGES below is the one list of pages with tables. Those marked enforced fail the check; --all also opens the rest
and prints their faults as NOTE lines without failing. Each page is scrolled to its end as it opens; a long list's
further batches are not loaded.

What fails, one line each ("FAIL <width> <page> <view> <what>: <detail>"):
  row name         a body row, or a picture in a favorites grid, with no name a reader can see (card art carries its own)
  picture size     the pictures of one table's first column differ in size, or a row has none while others do
  doubled line     a cell draws its bottom line twice, or a pinned cell sits in a collapsed-border table
  partial line     a line between rows that stops short of the table's width; in a favorites grid, any line across
                   it (cells' and halves' borders at one height) that does
  character line   a favorites character heading whose icon, name and run count are not on one line
  divider          a vertical line after the name column while nothing is scrolled under it
  sort arrow       the arrow is on another line than its heading's word
  column gap       two columns' text closer than GAP px
  control edge     a search box or switch above a table whose left or right edge is not the table's
  decimals         percentages in one column with different numbers of decimals
  figure weight    a pick table's figure columns in different font weights or sizes
  figure align     a pick table figure whose right edge is not its heading's (1px), or that leaves its cell
  figure room      a percentage column too narrow for "100.0%"
  heading cut      a heading's text outside its cell
  no rows          a pick table with no body rows
  view button      a VIEWS button that is missing, hidden or not pressed after the click
  box edge         text in a Cards or Relics panel (.chart-box) closer than INSET px to the panel's side edge
  row version      a row that shows a version range or a run count under its name
  sideways scroll  the Cards table is wider than its scroller
  word break       a Cards or Relics name (favorites or table) broken inside a word that fits its column; every
                   card and relic name in the game data is tried. The words in TOO_WIDE are a NOTE.

The wider pass opens Cards and Relics once each, resizes to every WIDE size and has one rule:
  name cut         a table row name on screen (not the favorites above) is clipped, ellipsed, outside its cell or broken inside a word; every card
                   and relic name in the game data is tried in the first row. Also fails with no names to read.

Each visible figure heading of a pick table is also clicked, and the headings read again for "sort arrow"
(wrapped or missing) and "heading cut".

--plant NAME breaks the page on purpose (PLANTS) to show the matching line appears. Exit 1 on a failure, 2 when it
cannot run, 0 when clean.
"""
import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from preview_server import ROOT, start_server, stop_server, pinned_slug, OVERFLOW_PROFILE   # noqa: E402
import check_overflow as co                                                                 # noqa: E402
import check_sibling_pages as sp                                                            # noqa: E402

WIDTHS = ((375, 812), (390, 844), (430, 932))
# Tablet to just past the last width the Cards table tightens at (dashboard.css).
WIDE = ((701, 900), (768, 1024), (901, 800), (1024, 768), (1151, 800), (1280, 720), (1501, 900))
GAP = 5
INSET = 12
# name: (path after the server's address, enforced). "{p}" is the profile.
PAGES = {
    "cards": ("/u/{p}#cards", True),
    "relics": ("/u/{p}#relics", True),
    "overview": ("/u/{p}#overview", False),
    "runs": ("/u/{p}#runs", False),
    "events": ("/u/{p}#events", False),
    "seeds": ("/u/{p}#seeds", False),
    "partners": ("/u/{p}#partners", False),
    "players": ("/players", False),
    "op-runs": ("/op-runs", False),
    "hall-of-fame": ("/hall-of-fame", False),
}
# Views of a page: (name, the buttons to press).
VIEWS = {
    "cards": [(f"{v}/{w}", [f"#cards-view-{v}", f"#cards-who-{w}"]) for v in ("rewards", "shops") for w in ("you", "all")],
    "relics": [(w, [f"#relics-table-who-{w}"]) for w in ("you", "all")],
}
PICK_TABLES = {"cards": "cards-table-main", "relics": "relics-table"}


# Words wider than the Cards name column and its spill at 375px: no room left short of covering the Offered figures.
TOO_WIDE = {"table": {"Metamorphosis", "Enlightenment"}}
# Every name in the game data is put into the first favorite and the first table row; a word split over two lines is
# a fault, unless TOO_WIDE lists it.
WORDS_JS = r"""
([page, names, tooWide, wide]) => {
  const out = [], seen = new Set();
  const root = document.querySelector(`#page-${page}`);
  const shown = e => e.getClientRects().length > 0;
  const textNode = el => [...el.childNodes].find(n => n.nodeType === 3 && n.nodeValue.trim());
  const room = el => {
    const fav = el.closest(".fav-text");
    if (fav) return fav.clientWidth;
    const td = el.closest("td"), s = getComputedStyle(td);
    return td.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)
      + (el.closest(".relics-name") ? 1.2 * parseFloat(getComputedStyle(document.documentElement).fontSize) : 0);
  };
  // Wide screens: is this name hidden in part, or outside its cell? One line per table, with a count.
  const cuts = new Set();
  const cut = el => {
    const box = el.closest("td"), edge = box.getBoundingClientRect();
    const range = document.createRange(); range.selectNodeContents(el);
    const hidden = [el, box].some(e => getComputedStyle(e).overflowX !== "visible" && e.scrollWidth > e.clientWidth + 1)
      || el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1;
    if (!hidden && ![...range.getClientRects()].some(r => r.width && (r.left < edge.left - 1 || r.right > edge.right + 1))) return;
    cuts.add(el.textContent.trim());
  };
  const check = (el, node) => {
    if (wide) cut(el);
    for (const m of node.nodeValue.matchAll(/[^\s-]+-?/g)) {
      const r = document.createRange(); r.setStart(node, m.index); r.setEnd(node, m.index + m[0].length);
      const tops = new Set([...r.getClientRects()].filter(b => b.width > 0.5).map(b => Math.round(b.top / 6)));
      const rects = [...r.getClientRects()].filter(b => b.width > 0.5);
      if (tops.size < 2 || rects[rects.length - 1].top - rects[0].top < 6) continue;
      const probe = document.createElement("span");
      probe.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap;hyphens:manual";
      probe.textContent = m[0]; el.appendChild(probe);
      const width = probe.getBoundingClientRect().width; probe.remove();
      const kind = el.closest(".fav-text") ? "favorites" : "table", fits = !(page === "cards" && (tooWide[kind] || []).includes(m[0]));
      const key = `${kind} ${m[0]}`;
      if (!seen.has(key)) { seen.add(key); out.push([fits ? "word break" : "wide word", `${kind} "${m[0]}": ${width.toFixed(1)}px in ${room(el).toFixed(1)}px`]); }
    }
  };
  const all = [...root.querySelectorAll(".fav-name, tbody .relics-name .cards-title-block, tbody .relics-name:not(:has(.cards-title-block))")].filter(e => shown(e) && textNode(e) && !(wide && e.matches(".fav-name")));
  all.forEach(el => check(el, textNode(el)));
  [all.find(e => e.matches(".fav-name")), all.find(e => !e.matches(".fav-name"))].filter(Boolean).forEach(el => {
    const node = textNode(el), old = node.nodeValue;
    for (const name of names) { node.nodeValue = name; check(el, node); }
    node.nodeValue = old;
  });
  if (wide && !all.some(e => !e.matches(".fav-name"))) out.push(["name cut", "table: no names to read"]);
  if (cuts.size) out.push(["name cut", `table: ${cuts.size} names cut or out of their cell, first "${[...cuts][0]}"`]);
  return out;
}
"""


def game_names(page_name):
    data = json.loads((ROOT / f"{page_name[:-1]}_data.json").read_text(encoding="utf-8"))
    names = sorted({v["title"] for v in data.values() if isinstance(v, dict) and v.get("title")})
    if not names:
        raise RuntimeError(f"no {page_name} names in the game data")
    return names


def _style(css):
    return "document.head.appendChild(Object.assign(document.createElement('style'), {textContent: '%s'}))" % css


# Plants that must be in place before the view buttons are pressed.
EARLY_PLANTS = {"button"}
PLANTS = {
    "divider": _style("#page-{page} tbody td:first-child { box-shadow: inset -1px 0 0 red !important; }"),
    "doubled": _style("#page-{page} tbody td { box-shadow: inset 0 -1px 0 red !important; }"),
    "arrow": _style("#page-{page} .sort-mark { white-space: normal !important; } #page-{page} .sort-arrow { display: block !important; }"),
    "decimals": "const c = [...document.querySelectorAll('#page-{page} tbody td.relics-num')].find(td => td.getClientRects().length && /^[0-9.]+%$/.test(td.textContent.trim())); if (c) c.textContent = '12.345%'",
    "version": "document.querySelector('#page-{page} tbody td:first-child').append(' v0.1 3 runs')",
    "sideways": _style("#cards-table-main { min-width: 600px !important; }"),
    "align": _style("#page-{page} table td.relics-num { padding-right: 6px !important; }"),
    "room": _style("#page-{page} table td.relics-num { padding-inline: 1.2rem !important; }"),
    "cut": _style("#page-{page} thead th.cards-num { white-space: nowrap !important; letter-spacing: 8px !important; }"),
    "rows": "document.querySelectorAll('#page-{page} table tbody tr').forEach(tr => tr.remove())",
    "button": _style("#cards-who-all, #relics-table-who-all { display: none !important; }"),
    "name": "document.querySelector('#page-{page} tbody .relics-name').childNodes.forEach(n => { if (n.nodeType === 3) n.textContent = ''; else if (n.className === 'cards-title-block') n.textContent = ''; })",
    "gap": "document.querySelectorAll('#page-{page} tbody td.cards-key span').forEach(s => { s.style.position = 'relative'; s.style.left = '-40px'; })",
    "ellipsis": _style("#cards-table-main td.cards-name-cell { overflow: hidden !important; text-overflow: ellipsis !important; white-space: nowrap !important; }"),
    "picture": "const e = document.querySelector('#page-{page} #{page}-tbody, #{page}-tbody').querySelectorAll('tr')[2].querySelector('.cardface, .fav-pic'); e.style.width = '20px'; e.style.height = '20px'",
}

SCAN_JS = r"""
([GAP, INSET]) => {
  const out = [], shown = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
  const add = (what, detail) => { if (!out.some(o => o[0] === what && o[1].split(":")[0] === detail.split(":")[0])) out.push([what, detail]); };
  const inkRects = el => {
    const rects = [], walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n; (n = walk.nextNode());) {
      if (!n.textContent.trim() || !shown(n.parentElement) || n.parentElement.closest("[role=tooltip], .card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .vh")) continue;
      const r = document.createRange(); r.selectNodeContents(n);
      rects.push(...[...r.getClientRects()].filter(b => b.width));
    }
    return rects;
  };
  const px = v => parseFloat(v) || 0;
  const xLine = (s, side) => px(s[`border${side}Width`]) > 0 && s[`border${side}Style`] !== "none" && !/, 0\)$/.test(s[`border${side}Color`]);
  const inset = s => (s.boxShadow === "none" ? [] : s.boxShadow.split(/,(?![^(]*\))/)).filter(p => p.includes("inset"))
    .map(p => p.replace(/rgba?\([^)]*\)/, "").trim().split(/\s+/).filter(t => /px$|^0$/.test(t)).map(px));
  const tables = [...document.querySelectorAll("table")].filter(t => shown(t) && !t.parentElement.closest("table"));
  tables.forEach(table => {
    const id = table.id || table.className.split(" ").pop() || "table";
    const collapse = getComputedStyle(table).borderCollapse === "collapse";
    const rows = [...table.querySelectorAll(":scope > * > tr:not(.table-more)")].filter(shown);
    const tbox = table.getBoundingClientRect();
    const scroller = table.closest(".pivot-wrap");
    const scrolled = scroller ? scroller.scrollLeft > 1 : false;
    if (table.id === "cards-table-main" && scroller && scroller.scrollWidth > scroller.clientWidth + 1)
      add("sideways scroll", `${id}: ${scroller.scrollWidth}px in ${scroller.clientWidth}px`);
    const pics = new Map();
    let withoutPic = [];
    rows.forEach((tr, i) => {
      const body = tr.parentElement.tagName !== "THEAD";
      const cells = [...tr.cells].filter(shown);
      if (!cells.length) return;
      const first = cells[0], label = `${id} row ${i}`;
      const firstInk = inkRects(first);
      if (body) {
        const box = first.getBoundingClientRect();
        const isLabelRow = !table.classList.contains("fav-card-table");
        if (isLabelRow && cells.length > 1 && !first.querySelector("img") && !firstInk.length) add("row name", `${label}: the first cell is empty`);
        else if (isLabelRow && firstInk.some(r => r.right > box.right + (first.querySelector(".relics-name") ? 20 : 1) || r.left < box.left - 1)) add("row name", `${label}: "${first.innerText.trim().slice(0, 40)}" runs out of its cell`);
        else if (isLabelRow && first.querySelector("img, .fav-pic, .cards-thumb-wrap") && !firstInk.length) add("row name", `${label}: a picture with no name`);
        const pic = first.querySelector(".cardface, .cards-thumb, .cards-thumb-missing, .fav-pic");
        if (isLabelRow && !table.classList.contains("fav-card-table")) {
          if (pic && shown(pic)) { const r = pic.getBoundingClientRect(); pics.set(`${Math.round(r.width)}x${Math.round(r.height)}`, label); }
          else withoutPic.push(label);
        }
      }
      tr.querySelectorAll(".fav-item").forEach(item => {
        if (!shown(item) || !item.closest(".fav-card-table") || !item.querySelector(".fav-pic")) return;
        const name = item.querySelector(".fav-name");
        if (!shown(name)) add("row name", `${id} favorites: a picture with no name (${item.getAttribute("aria-label")?.slice(0, 40)})`);
        else if (name.scrollHeight > name.clientHeight + 1) add("row name", `${id} cut: "${name.textContent}" is cut off`);
      });
      let lined = 0, any = false;
      cells.forEach((cell, c) => {
        const s = getComputedStyle(cell), sh = inset(s), r = cell.getBoundingClientRect();
        const border = xLine(s, "Bottom"), shadow = sh.some(v => v[1] < 0);
        if (border && shadow) add("doubled line", `${id}: ${label} cell ${c} has a border and an inset shadow below`);
        if (collapse && s.position === "sticky" && c === 0 && (border || shadow)) add("doubled line", `${id} pinned: ${label} is pinned in a collapsed-border table`);
        if (border || xLine(s, "Top") || shadow) { lined += r.width; any = true; }
        if (!scrolled && (c === 0 || c === 1)) {
          const x = c === 0 ? (xLine(s, "Right") || sh.some(v => v[0] < 0)) : (xLine(s, "Left") || sh.some(v => v[0] > 0));
          if (x && cells.length > 2) add("divider", `${id}: ${label} cell ${c} draws a vertical line`);
        }
      });
      const rowWidth = cells.reduce((w, c) => w + c.getBoundingClientRect().width, 0);
      if (any && lined < Math.min(tbox.width, Math.max(rowWidth, tbox.width)) - 2 && lined > 0 && getComputedStyle(tr).display !== "table-row")
        add("partial line", `${id}: ${label} draws ${Math.round(lined)} of ${Math.round(tbox.width)}px`);
      else if (any && getComputedStyle(tr).display === "grid" && lined < tbox.width - 2)
        add("partial line", `${id}: ${label} draws ${Math.round(lined)} of ${Math.round(tbox.width)}px`);
      if (!table.classList.contains("fav-card-table")) {
        const inks = cells.map(inkRects);
        for (let c = 1; c < cells.length; c++) {
          if (!inks[c - 1].length || !inks[c].length) continue;
          const gap = Math.min(...inks[c].map(r => r.left)) - Math.max(...inks[c - 1].map(r => r.right));
          if (gap < GAP - 0.5) add("column gap", `${id} columns ${c - 1}/${c}: ${label} leaves ${gap.toFixed(1)}px`);
        }
      }
    });
    if (table.classList.contains("fav-card-table")) {
      // Lines by height: the widths of everything drawing one there must add up to the grid's.
      const lines = new Map();
      table.querySelectorAll("th, td, .fav-half").forEach(el => {
        if (!shown(el)) return;
        const s = getComputedStyle(el), r = el.getBoundingClientRect(), sh = inset(s);
        const at = [];
        if (xLine(s, "Top")) at.push(r.top);
        if (xLine(s, "Bottom") || sh.some(v => v[1] < 0)) at.push(r.bottom - 1);
        at.forEach(y => lines.set(Math.round(y), (lines.get(Math.round(y)) || 0) + r.width));
      });
      lines.forEach((w, y) => {
        if (w < tbox.width - 4) add("partial line", `${id} favorites y${y}: a line ${Math.round(w)} of ${Math.round(tbox.width)}px wide`);
      });
      table.querySelectorAll("th.fav-char").forEach(th => {
        const runs = th.querySelector(".fav-runs");
        if (!shown(th) || !runs) return;
        const icon = th.querySelector("img"), label = th.querySelector(".char-label");
        const parts = [icon && icon.getBoundingClientRect(), inkRects(label)[0], inkRects(runs)[0]].filter(Boolean);
        if (Math.max(...parts.map(r => r.top)) >= Math.min(...parts.map(r => r.bottom)))
          add("character line", `${id} "${label.textContent.trim()}": icon, name and run count are not on one line`);
      });
    }
    if (pics.size > 1) add("picture size", `${id}: ${[...pics].map(([k, v]) => `${k} (${v})`).join(", ")}`);
    if (pics.size && withoutPic.length) add("picture size", `${id} missing: ${withoutPic.length} rows with no picture, first ${withoutPic[0]}`);
    table.querySelectorAll("thead th").forEach(th => {
      if (!shown(th)) return;
      const walk = document.createTreeWalker(th, NodeFilter.SHOW_TEXT), chars = [];
      for (let n; (n = walk.nextNode());) [...n.textContent].forEach((ch, k) => {
        if (!ch.trim()) return;
        const r = document.createRange(); r.setStart(n, k); r.setEnd(n, k + 1);
        chars.push([ch, r.getBoundingClientRect()]);
      });
      const at = chars.findIndex(([ch]) => ch === "\u25be" || ch === "\u25b4");
      if (at > 0) {
        const a = chars[at][1], w = chars[at - 1][1], mid = (a.top + a.bottom) / 2;
        if (mid < w.top || mid > w.bottom) add("sort arrow", `${id}: "${th.textContent.trim()}" wraps the arrow`);
      }
    });
    const heads = table.querySelector("thead tr:last-child");
    if (heads) [...heads.cells].forEach((th, c) => {
      const tds = rows.filter(tr => tr.parentElement.tagName === "TBODY").map(tr => tr.cells[c]).filter(shown);
      const decimals = new Set(tds.map(td => td.textContent.trim().match(/^\d+(?:\.(\d+))?%$/)).filter(Boolean).map(m => (m[1] || "").length));
      if (decimals.size > 1) add("decimals", `${id} column "${th.textContent.trim()}": ${[...decimals].join(" and ")}`);
    });
    table.querySelectorAll("thead th").forEach(th => {
      if (!shown(th)) return;
      const box = th.getBoundingClientRect();
      if (inkRects(th).some(r => r.left < box.left - 1 || r.right > box.right + 1))
        add("heading cut", `${id} "${th.textContent.trim()}": text leaves its cell`);
    });
    if (/^(cards-table-main|relics-table)$/.test(id)) {
      const bodyRows = rows.filter(tr => tr.parentElement.tagName === "TBODY");
      if (!bodyRows.length) add("no rows", `${id}: no body rows`);
      if (heads) [...heads.cells].forEach((th, c) => {
        if (!shown(th) || !th.classList.contains("cards-num")) return;
        const name = th.textContent.trim(), headInk = inkRects(th);
        const headRight = Math.max(...headInk.map(r => r.right));
        let percent = null;
        bodyRows.forEach(tr => {
          const td = tr.cells[c];
          if (!shown(td)) return;
          const ink = inkRects(td), box = td.getBoundingClientRect();
          if (!ink.length) return;
          const left = Math.min(...ink.map(r => r.left)), right = Math.max(...ink.map(r => r.right));
          if (headInk.length && Math.abs(right - headRight) > 1)
            add("figure align", `${id} column "${name}": figure ends ${(right - headRight).toFixed(1)}px from its heading`);
          if (left < box.left - 1 || right > box.right + 1) add("figure align", `${id} cell "${name}": figure leaves its cell`);
          if (!percent && /^[0-9.]+%$/.test(td.textContent.trim())) percent = td;
        });
        if (!percent) return;
        const walk = document.createTreeWalker(percent, NodeFilter.SHOW_TEXT);
        let node = walk.nextNode();
        while (node && !node.textContent.includes("%")) node = walk.nextNode();
        const was = node.textContent;
        node.textContent = "100.0%";
        const s = getComputedStyle(percent), box = percent.getBoundingClientRect();
        const range = document.createRange(); range.selectNodeContents(node);
        const need = range.getBoundingClientRect().width, have = box.width - px(s.paddingLeft) - px(s.paddingRight);
        node.textContent = was;
        if (need > have + 0.5) add("figure room", `${id} column "${name}": 100.0% needs ${need.toFixed(1)}px of ${have.toFixed(1)}px`);
      });
      const styles = new Set(rows.slice(0, 40).flatMap(tr => [...tr.querySelectorAll("td.relics-num")].filter(shown))
        .map(td => { const s = getComputedStyle(td.querySelector("span") || td); return `${s.fontWeight} ${s.fontSize}`; }));
      if (styles.size > 1) add("figure weight", `${id}: ${[...styles].join(", ")}`);
      const dated = rows.map(tr => tr.cells[0]).find(td => /v\d+\.\d+|\d+ runs?\b/.test(td.innerText));
      if (dated) add("row version", `${id}: "${dated.innerText.replace(/\s+/g, " ").slice(0, 60)}"`);
    }
    // Search boxes and switches beside the table share its edges.
    const holder = table.closest(".edge-fade") || scroller || table;
    const edge = holder.getBoundingClientRect();
    [...holder.parentElement.children].forEach(el => {
      if (!shown(el) || !el.matches("input, .roster-seg")) return;
      const r = el.getBoundingClientRect();
      if (Math.abs(r.left - edge.left) > 1.5 || Math.abs(r.right - edge.right) > 1.5)
        add("control edge", `${id} ${el.id || el.className}: ${Math.round(r.left)}-${Math.round(r.right)}, table ${Math.round(edge.left)}-${Math.round(edge.right)}`);
    });
  });
  document.querySelectorAll("#page-cards .chart-box, #page-relics .chart-box").forEach(panel => {
    if (!shown(panel)) return;
    const box = panel.getBoundingClientRect();
    const walk = document.createTreeWalker(panel, NodeFilter.SHOW_ELEMENT);
    for (let el = panel; el; el = walk.nextNode()) {
      const own = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
      if (!own.length || !shown(el) || el.closest("[role=tooltip], .card-tooltip-wrap, .relic-tooltip-wrap, .node-tooltip, .vh, option")) continue;
      // Text scrolled out of a sideways scroller is not on screen: cut each rect to what its ancestors show.
      let lo = -Infinity, hi = Infinity;
      for (let a = el; a !== panel; a = a.parentElement) {
        if (getComputedStyle(a).overflowX === "visible") continue;
        const r = a.getBoundingClientRect();
        lo = Math.max(lo, r.left); hi = Math.min(hi, r.right);
      }
      own.forEach(n => {
        const range = document.createRange(); range.selectNodeContents(n);
        [...range.getClientRects()].forEach(r => {
          const left = Math.max(r.left, lo), right = Math.min(r.right, hi);
          if (right <= left) return;
          const inset = Math.min(left - box.left, box.right - right);
          if (inset < INSET - 0.5) add("box edge", `${panel.closest("#page-cards, #page-relics").id}: "${n.textContent.trim().slice(0, 30)}" is ${inset.toFixed(1)}px inside its panel`);
        });
      });
    }
  });
  return { faults: out, tables: tables.length };
}
"""


def scroll_through(page):
    height = page.evaluate("() => document.documentElement.scrollHeight")
    for y in range(0, min(height, 12000), 600):
        page.evaluate("y => window.scrollTo(0, y)", y)
        page.wait_for_timeout(40)
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(300)


# A click scrolls its heading into view; columns under the pinned name would read as overlaps.
UNSCROLL_JS = "() => document.querySelectorAll('.pivot-wrap').forEach(e => { e.scrollLeft = 0; })"


def click_headings(page, name, plant):
    """Sort by each visible figure heading in turn; return the heading faults each sort shows."""
    heads = page.locator(f"#{PICK_TABLES[name]} thead tr:last-child th.cards-num")
    faults = []
    for i in range(heads.count()):
        if not heads.nth(i).is_visible():
            continue
        heads.nth(i).click()
        page.wait_for_timeout(300)
        page.mouse.move(0, 0)
        page.evaluate(UNSCROLL_JS)
        if plant and plant not in EARLY_PLANTS:
            page.evaluate(f"() => {{ {PLANTS[plant].replace('{page}', name)} }}")
        text = heads.nth(i).text_content().strip()
        if not any(mark in text for mark in "\u25be\u25b4"):
            faults.append(("sort arrow", f"{PICK_TABLES[name]}: \"{text}\" shows no arrow after a click"))
        found = page.evaluate(SCAN_JS, [GAP, INSET])["faults"]
        faults += [[f[0], f"sorted by {text}, {f[1]}"] for f in found if f[0] in ("sort arrow", "heading cut", "column gap")]
    return faults


def check_page(browser, base, slug, size, name, plant, verbose):
    path, enforced = PAGES[name]
    label = f"{size[0]}"
    viewport = (size[0], size[1], 2, True)
    fails = []
    if path.startswith("/u/"):
        ctx, page, errors = co.open_profile(browser, base, slug, viewport, path[path.index("#"):], False, on_page=sp.fixtures_on)
    else:
        ctx, page, errors = co.new_context(browser, viewport), None, []
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e).splitlines()[0][:160]))
        page.goto(base + path, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("load")
        if name in VIEWS:
            page.wait_for_selector(f"#page-{name}[data-ready]", state="attached", timeout=30000)
        co.settle(page, 1200)
        if plant in EARLY_PLANTS:
            page.evaluate(f"() => {{ {PLANTS[plant].replace('{page}', name)} }}")
        for view, buttons in VIEWS.get(name, [("-", [])]):
            for button in buttons:
                found_button = page.locator(button)
                if not found_button.count() or not found_button.is_visible():
                    fails.append((label, name, view, "view button", f"{button} is missing or hidden"))
                    continue
                found_button.click()
                page.wait_for_timeout(300)
                if found_button.get_attribute("aria-pressed") != "true":
                    fails.append((label, name, view, "view button", f"{button} is not pressed after the click"))
            scroll_through(page)
            page.mouse.move(0, 0)
            if plant and plant not in EARLY_PLANTS:
                page.evaluate(f"() => {{ {PLANTS[plant].replace('{page}', name)} }}")
            found = page.evaluate(SCAN_JS, [GAP, INSET])
            if verbose:
                print(f"read {label} {name} {view}: {found['tables']} tables")
            if not found["tables"] and enforced:
                fails.append((label, name, view, "no table", "nothing to read"))
            faults = found["faults"]
            if name in PICK_TABLES:
                if not page.locator(f"#{PICK_TABLES[name]}").is_visible():
                    faults.append(["no rows", f"{PICK_TABLES[name]}: not on screen"])
                faults += page.evaluate(WORDS_JS, [name, game_names(name), {k: sorted(v) for k, v in TOO_WIDE.items()}, False])
                faults += click_headings(page, name, plant)
            seen = set()
            for what, detail in faults:
                if (what, detail) not in seen:
                    seen.add((what, detail))
                    fails.append((label, name, view, what, detail))
        fails += [(label, name, "-", "script error", e) for e in errors[:3]]
    finally:
        ctx.close()
    return fails


def check_wide(browser, base, slug, name, plant, verbose):
    """The "name cut" rule at every WIDE size, on one load of the page: a resize redraws the table."""
    path = PAGES[name][0]
    ctx, page, errors = co.open_profile(browser, base, slug, (*WIDE[0], 1, False), path[path.index("#"):], False,
                                        on_page=sp.fixtures_on)
    fails = []
    try:
        page.wait_for_load_state("load")
        page.wait_for_selector(f"#page-{name}[data-ready]", state="attached", timeout=30000)
        co.settle(page, 1200)
        for width, height in WIDE:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(500)
            if plant:
                page.evaluate(f"() => {{ {PLANTS[plant].replace('{page}', name)} }}")
            found = page.evaluate(WORDS_JS, [name, game_names(name), {}, True])
            if verbose:
                print(f"read {width} {name} wide: {len(found)} faults")
            # A broken word is this rule too; on these widths no word is allowed to be too wide.
            fails += [(f"{width}", name, "wide", "name cut", detail if what == "name cut" else f"broken word, {detail}")
                      for what, detail in found]
        fails += [(f"{WIDE[0][0]}", name, "wide", "script error", e) for e in errors[:3]]
    finally:
        ctx.close()
    return fails


def main():
    ap = argparse.ArgumentParser(description="Check the tables on a phone (local only).")
    ap.add_argument("--base", help="use this already running local server (localhost / 127.0.0.1 only)")
    ap.add_argument("--profile", help=f"profile slug (default: {OVERFLOW_PROFILE})")
    ap.add_argument("--pages", help="comma list of PAGES names (default: the enforced ones)")
    ap.add_argument("--all", action="store_true", help="every page; unenforced faults print as NOTE")
    ap.add_argument("--engine", choices=("webkit", "chromium"), default="webkit")
    ap.add_argument("--plant", choices=sorted(PLANTS), help="break the page on purpose first")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.base and urlsplit(args.base).hostname not in ("localhost", "127.0.0.1"):
        sys.exit(f"check_phone_tables: refusing {args.base}: only localhost / 127.0.0.1 is allowed")
    if not args.base and not (ROOT / "dist" / "index.html").exists():
        print("check_phone_tables: no dist/ here; run python build_site.py first", file=sys.stderr)
        return 2
    names = args.pages.split(",") if args.pages else [n for n, (_, on) in PAGES.items() if on or args.all]
    proc, found = None, []
    try:
        from playwright.sync_api import sync_playwright
        if args.base:
            base = args.base.rstrip("/")
        else:
            proc, base = start_server()
        slug = args.profile or pinned_slug(OVERFLOW_PROFILE)
        with sync_playwright() as p:
            browser = getattr(p, args.engine).launch()
            try:
                for size in WIDTHS:
                    for name in names:
                        found += check_page(browser, base, slug, size, name, args.plant, args.verbose)
                for name in [n for n in names if n in PICK_TABLES]:
                    found += check_wide(browser, base, slug, name, args.plant, args.verbose)
            finally:
                browser.close()
    except Exception as exc:   # no verdict: not a pass
        print(f"check_phone_tables: could not finish ({type(exc).__name__}): {str(exc).splitlines()[0][:300]}", file=sys.stderr)
        return 2
    finally:
        stop_server(proc)
    failed = 0
    for label, name, view, what, detail in found:
        enforced = PAGES[name][1] and what != "wide word"
        failed += enforced
        print(f"{'FAIL' if enforced else 'NOTE'} {label} {name} {view} {what}: {detail}".encode("ascii", "backslashreplace").decode())
    print(f"check_phone_tables: {len(WIDTHS)} phone and {len(WIDE)} wide widths, {len(names)} pages, {failed} failed, {len(found) - failed} noted")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
