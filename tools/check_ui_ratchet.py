"""
Stops the number of hand-built UI patterns from growing: each file's count of each signal below may stay
or fall, never rise above tools/ui_ratchet_baseline.json (a file with no entry has a baseline of 0).

    python tools/check_ui_ratchet.py                        # check (exit 1 when a count rose)
    python tools/check_ui_ratchet.py --update               # lower the baseline to today's counts
    python tools/check_ui_ratchet.py --allow FILE:SIGNAL    # raise one entry, on purpose (repeatable)
    python tools/check_ui_ratchet.py --init                 # write the first baseline

Static and text-based: no browser, and a count never depends on line numbers or function scopes. Lines that
are only comments are not counted. The CSS signals read .css files and <style> blocks of page bodies, with
the @media parsing and phone-block definition of tools/check_styles.py.
"""
import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import check_styles  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASELINE = "tools/ui_ratchet_baseline.json"
SOURCES = ("js/*.js", "site/*.js", "run.py", "site/pages/*.html", "build_site.py", "dashboard.css", "site/*.css")

# signal -> (what it counts, what to reuse instead)
SIGNALS = {
    "table": ("a new table", "the existing table and panel classes in dashboard.css and the renderer that already draws them"),
    "sort-header": ("a hand-built sortable header", "the existing sortable table classes, or .roster-seg to pick the order"),
    "native-title": ("a native title= tooltip (no touch support)", "the data-tip tooltip (js/tooltip.js)"),
    "matchmedia-px": ("matchMedia with a raw px width", "isPhone() / PHONE_MQ (js/data.js)"),
    "phone-hide": ("display:none in a phone block (a desktop/phone parity gap)", "a layout that keeps the content on phones"),
    "own-box": ("a rule that draws its own box (border + radius + padding)", ".pill, .roster-seg or an existing panel class"),
}

TABLE_RE = re.compile(r"<table\b|createElement\(\s*[\"']table[\"']\s*\)")
SORT_RE = re.compile(r"data-sort[\w-]*|dataset\.sort\w*"
                     r"|[\u2191\u2193\u2195\u21c5\u25b2\u25bc]"
                     r"|\\u(?:219[135]|21[cC]5|25[bB][2cC])"
                     r"|&(?:uarr|darr|#(?:8593|8595|8597|8645|9650|9660)|#[xX](?:219[135]|21[cC]5|25[bB][2cC]));")
TITLE_RE = re.compile(r"(?<![-\w.$])title=(?=[\"'\\$])|(?<!document)\.title\s*=(?!=)|setAttribute\(\s*[\"']title[\"']")
MATCHMEDIA_RE = re.compile(r"matchMedia\(")
STYLE_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.S | re.I)


def _blank(text):
    return re.sub(r"[^\n]", " ", text)


def strip_comments(text, suffix):
    """Comment lines replaced by spaces, offsets and line breaks kept. Only comments that start a line are
    taken out of code, so a "/*" or "//" inside a string is left alone."""
    if suffix == ".css":
        return check_styles._blank_comments(text)
    if suffix == ".html":
        return re.sub(r"<!--.*?-->", lambda m: _blank(m.group(0)), text, flags=re.S)
    if suffix == ".py":
        return re.sub(r"(?m)^[ \t]*#.*$", lambda m: _blank(m.group(0)), text)
    text = re.sub(r"(?ms)^[ \t]*/\*.*?\*/", lambda m: _blank(m.group(0)), text)
    return re.sub(r"(?m)^[ \t]*//.*$", lambda m: _blank(m.group(0)), text)


def css_rules(css):
    """(in a phone block, [(property, value, offset)]) for every rule of comment-free CSS."""
    stack, start = [], 0  # stack entries: (narrow, declarations)
    for i, ch in enumerate(css):
        if ch not in "{};":
            continue
        chunk = css[start:i]
        if ch == "{":
            narrow = check_styles._prelude_is_narrow(" ".join(chunk.split())) or bool(stack and stack[-1][0])
            stack.append((narrow, []))
        else:
            m = re.match(r"\s*([a-z-]+)\s*:\s*(.+?)\s*$", chunk, flags=re.S)
            if m and stack:
                value = m.group(2).replace("!important", "").strip()
                stack[-1][1].append((m.group(1), value, start + m.start(1)))
            if ch == "}" and stack:
                yield stack.pop()
        start = i + 1


def _css_hits(css):
    """signal -> offsets, for the two signals read from CSS rules."""
    hide, box = [], []
    for narrow, decls in css_rules(css):
        if narrow:
            hide += [at for p, v, at in decls if p == "display" and v == "none"]
        border = [at for p, v, at in decls
                  if p in ("border", "border-width", "border-style") and not re.match(r"(?:0|none)\b", v)]
        radius = any(p == "border-radius" and v != "0" for p, v, _ in decls)
        padding = any(p.startswith("padding") and v != "0" for p, v, _ in decls)
        if border and radius and padding:
            box.append(border[0])
    return {"phone-hide": hide, "own-box": box}


def _matchmedia_hits(text):
    hits = []
    for m in MATCHMEDIA_RE.finditer(text):
        depth, end = 1, m.end()
        while end < len(text) and depth and text[end] != "\n":
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        if re.search(r"(?:width)[^,;]*?(?<![\w{])\d+(?:\.\d+)?px", text[m.end():end]):
            hits.append(m.start())
    return hits


def scan_text(text, suffix):
    """signal -> line numbers of its occurrences in one file's text."""
    text = strip_comments(text, suffix)
    hits = {"table": [m.start() for m in TABLE_RE.finditer(text)],
            "sort-header": [m.start() for m in SORT_RE.finditer(text)],
            "native-title": [m.start() for m in TITLE_RE.finditer(text)],
            "matchmedia-px": _matchmedia_hits(text)}
    if suffix == ".css":
        hits.update(_css_hits(text))
    elif suffix == ".html":
        only_style = list(_blank(text))
        for m in STYLE_RE.finditer(text):
            only_style[m.start(1):m.end(1)] = check_styles._blank_comments(m.group(1))
        hits.update(_css_hits("".join(only_style)))
    return {s: sorted(text.count("\n", 0, at) + 1 for at in ats) for s, ats in hits.items() if ats}


def scan(root):
    """"file:signal" -> line numbers, over every source file."""
    found = {}
    for pattern in SOURCES:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            for signal, lines in scan_text(path.read_text(encoding="utf-8", errors="replace"), path.suffix).items():
                found[f"{rel}:{signal}"] = lines
    return found


def _write(path, counts):
    body = json.dumps({k: v for k, v in counts.items() if v}, indent=0, sort_keys=True)
    path.write_text(body + "\n", encoding="utf-8", newline="\n")


COMMIT_NOTE = f"check_ui_ratchet: commit {BASELINE} with the change"


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description="Hand-built UI patterns may not grow.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--init", action="store_true", help="write the first baseline")
    g.add_argument("--update", action="store_true", help="lower the baseline to the current counts")
    g.add_argument("--allow", action="append", metavar="FILE:SIGNAL", help="raise one entry to the current count")
    args = ap.parse_args(argv)
    path = root / BASELINE
    found = scan(root)
    counts = {k: len(v) for k, v in found.items()}
    if args.init:
        if path.exists():
            print(f"check_ui_ratchet: {BASELINE} exists; use --update or --allow", file=sys.stderr)
            return 1
        _write(path, counts)
        print(f"check_ui_ratchet: wrote {BASELINE}")
        return 0
    if not path.exists():
        print(f"check_ui_ratchet: {BASELINE} is missing (--init writes it)", file=sys.stderr)
        return 1
    base = json.loads(path.read_text(encoding="utf-8"))
    if args.allow:
        for key in args.allow:
            if key.rpartition(":")[2] not in SIGNALS or key not in counts:
                print(f"check_ui_ratchet: nothing to allow for {key!r} (FILE:SIGNAL, as printed)", file=sys.stderr)
                return 1
            base[key] = counts[key]
        _write(path, base)
        print(f"check_ui_ratchet: allowed {', '.join(args.allow)}")
        print(COMMIT_NOTE)
        return 0
    if args.update:
        _write(path, {k: min(v, counts.get(k, 0)) for k, v in base.items()})
        print(COMMIT_NOTE)
    over = sorted(k for k, n in counts.items() if n > base.get(k, 0))
    for key in over:
        rel, _, signal = key.rpartition(":")
        what, instead = SIGNALS[signal]
        print(f"  {key}: {counts[key]}, baseline {base.get(key, 0)} -- {what}\n"
              f"    lines {', '.join(map(str, found[key]))}\n"
              f"    reuse: {instead}", file=sys.stderr)
    if over:
        print(f"check_ui_ratchet: {len(over)} count(s) rose. Reuse what exists, or raise one on purpose with "
              "python tools/check_ui_ratchet.py --allow FILE:SIGNAL", file=sys.stderr)
        return 1
    if args.update:
        print("check_ui_ratchet: baseline lowered, OK")
    elif any(counts.get(k, 0) < v for k, v in base.items()):
        print("check_ui_ratchet: OK; some counts fell, run with --update to lock them in")
    else:
        print("check_ui_ratchet: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
