"""The run page's Act maps draw each kind of road dot as one path (js/run-detail.js actMapSvg).

A picture per dot cost about 1 ms each to insert on an iPhone, nearly two thousand on a long run.

    infra\\.venv\\Scripts\\python.exe -m unittest tests.test_act_map_elements   (from infra/)
"""
import importlib.util
import json
import math
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")
SRC = (REPO / "js" / "run-detail.js").read_text(encoding="utf-8")
ART = REPO / "ui_icons" / "map"
ACTS = ("overgrowth", "underdocks", "hive", "glory")
PILLOW = importlib.util.find_spec("PIL") is not None


def cut(start, end):
    """run-detail.js from the line starting `start` up to and including `end`."""
    return re.search(rf"^{re.escape(start)}.*?{end}", SRC, re.S | re.M)[0]


def node(code):
    out = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def consts():
    return "\n".join((cut("const ACT_MAP_COLORS", r";$"), cut("const MAP_DOT_OUTLINE", r";$")))


def outline_and_colors():
    return node(consts() + "console.log(JSON.stringify([MAP_DOT_OUTLINE, ACT_MAP_COLORS]));")


# The node jitter is stubbed to nothing (gameRng always 0.5), so node positions are known exactly.
HARNESS = """
const DATA = { mapArt: new Proxy({}, { get: (_, key) => key + ".png" }) };
const gameRng = () => () => 0.5;
const encounterTipAttrs = () => "", fmtNodeLabel = String;
"""


def draw(m, bosses, coated=()):
    code = HARNESS + consts() + "\n" + "\n".join((
        cut("const ACT_MAP_SVG_OPEN", r";$"), cut("const MAP_NODE_KEYS", r";$"), cut("const MAP_TYPE_NAMES", r";$"), cut("function unknownRoom(", r"^}"),
        cut("function mapDotPath(", r"^}"), cut("function actMapSvg(", r"^}")))
    return node(code + f"console.log(JSON.stringify(actMapSvg({json.dumps(m)}, 'hive', {json.dumps(bosses)}, [], "
                       f"'SEED', new Set({json.dumps(list(coated))}))));")


ROWS, COLS = 16, 7


def fixed_map(two=False):
    """16 rows of three or four nodes over 7 columns, each joined to its neighbours above."""
    rows = {r: [(r + 2 * i) % COLS for i in range(3 + r % 2)] for r in range(1, ROWS)}
    nodes = []
    for r, cols in rows.items():
        for c in sorted(cols):
            if r + 1 < ROWS:
                near = sorted(rows[r + 1], key=lambda x: (abs(x - c), x))
                exits = [[r + 1, x] for x in near[:2]]
            else:
                exits = [[ROWS, 3]]
            nodes.append([r, c, ["Monster", "Elite", "RestSite", "Shop", "Unknown", "Treasure"][(r + c) % 6], exits])
    by_at = {(n[0], n[1]): n for n in nodes}
    at = nodes[0]
    path = [[0, 3], [at[0], at[1]]]
    while at[0] + 1 < ROWS:
        at = by_at[tuple(at[3][-1])]
        path.append([at[0], at[1]])
    path.append([ROWS, 3])
    m = {"act": 1, "w": COLS, "h": ROWS, "nodes": nodes, "path": path, "boss": [ROWS, 3]}
    if two:
        m["boss2"] = [ROWS + 1, 3]
        m["path"] = path + [[ROWS + 1, 3]]
    return m


def roads(m):
    """[(from, to, walked)] in drawn units, worked out here rather than by the page's code."""
    two = "boss2" in m
    squeeze = 0.9 if two else 1
    dx, dy = 1050 / m["w"], 2325 / (m["h"] - 1) * squeeze
    special = {(0, 3): (24, 824), tuple(m["boss"]): (-13, -1980 * squeeze + 153)}
    if two:
        special[tuple(m["boss2"])] = (-13, -2280 * squeeze + 153)
    at = lambda c: special.get(tuple(c)) or (c[1] * dx - 500 + 28, 740 - c[0] * dy + 28)
    walked = {(tuple(a), tuple(b)) for a, b in zip(m["path"], m["path"][1:])}
    pairs = [((0, 3), (1, n[1])) for n in m["nodes"] if n[0] == 1]
    pairs += [((n[0], n[1]), tuple(k)) for n in m["nodes"] for k in n[3]]
    if two:
        pairs.append((tuple(m["boss"]), tuple(m["boss2"])))
    return [(at(a), at(b), (tuple(a), tuple(b)) in walked) for a, b in pairs]


def expected_dots(m):
    """{kind: [(x, y, road angle in degrees)]}: a dot every 22 units along each road."""
    out = {"todo": [], "walked": []}
    for p, q, walked in roads(m):
        dist = math.dist(p, q)
        ux, uy = (q[0] - p[0]) / dist, (q[1] - p[1]) / dist
        out["walked" if walked else "todo"] += [
            (p[0] + ux * i * 22, p[1] + uy * i * 22, math.degrees(math.atan2(uy, ux)) + 90)
            for i in range(1, int(dist // 22) + 1)]
    return out


def dot_paths(svg):
    """{fill: [subpath vertices]} of the dot paths."""
    out = {}
    for fill, d in re.findall(r'<path class="act-map-dots" fill="#(\w+)" d="([^"]*)"/>', svg):
        subs = []
        for x, y, steps in re.findall(r"M(\S+) (\S+?)l([^Mz]+)z", d):
            pts = [(float(x), float(y))]
            nums = [float(v) for v in steps.split()]
            for i in range(0, len(nums), 2):
                pts.append((pts[-1][0] + nums[i], pts[-1][1] + nums[i + 1]))
            subs.append(pts)
        assert len(subs) == d.count("M"), "a subpath was not read"
        out[fill] = subs
    return out


def fit(pts, outline, k):
    """(x, y, degrees, flip, worst vertex error) of the outline placed on a drawn dot."""
    best = None
    for flip in (1, -1):
        src = [(px * flip * k, py * k) for px, py in outline]
        got = pts[::-1] if flip < 0 else pts
        n = len(src)
        a = (sum(p[0] for p in src) / n, sum(p[1] for p in src) / n)
        b = (sum(p[0] for p in got) / n, sum(p[1] for p in got) / n)
        pairs = [((s[0] - a[0], s[1] - a[1]), (g[0] - b[0], g[1] - b[1])) for s, g in zip(src, got)]
        r = math.atan2(sum(s[0] * g[1] - s[1] * g[0] for s, g in pairs), sum(s[0] * g[0] + s[1] * g[1] for s, g in pairs))
        cos, sin = math.cos(r), math.sin(r)
        x, y = b[0] - (a[0] * cos - a[1] * sin), b[1] - (a[0] * sin + a[1] * cos)
        err = max(math.dist((x + s[0] * cos - s[1] * sin, y + s[0] * sin + s[1] * cos), g) for s, g in zip(src, got))
        if best is None or err < best[4]:
            best = (x, y, math.degrees(r), flip, err)
    return best


def area(pts):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) / 2


def elements(svg):
    return len(re.findall(r"<[A-Za-z]", svg))


def images(svg):
    return svg.count("<image")


@unittest.skipUnless(NODE, "node is not installed")
class ActMapElements(unittest.TestCase):
    CASES = {"one boss": (False, ["ENCOUNTER.A_BOSS"], ()), "two bosses": (True, ["ENCOUNTER.A_BOSS", "ENCOUNTER.B_BOSS"], (3, 5))}

    def test_elements_grow_with_nodes_not_with_dots(self):
        for name, (two, bosses, coated) in self.CASES.items():
            with self.subTest(name):
                m = fixed_map(two)
                svg = draw(m, bosses, coated)
                n, visited, marked = len(m["nodes"]), len(m["path"]), len(coated)
                self.assertGreaterEqual(n, 45)
                # An image per node, visited circle and mark, plus the scroll, Ancient pair and boss pairs.
                self.assertLessEqual(images(svg), n + visited + marked + 7)
                # A node is g + image + title; a mark adds three more; 30 covers defs and the fixed pieces.
                self.assertLessEqual(elements(svg), 3 * n + visited + 3 * marked + 30)
                longer = draw({**m, "w": 2}, bosses, coated)
                more = draw({**m, "nodes": [[r, c, t, exits * 2] for r, c, t, exits in m["nodes"]]}, bosses, coated)
                for other in (longer, more):
                    self.assertGreater(sum(map(len, dot_paths(other).values())), sum(map(len, dot_paths(svg).values())))
                    self.assertEqual(elements(other), elements(svg))

    def test_one_path_per_kind_with_every_dot_in_place(self):
        outline, colors = outline_and_colors()
        flips = set()
        for name, (two, bosses, coated) in self.CASES.items():
            with self.subTest(name):
                m = fixed_map(two)
                svg = draw(m, bosses, coated)
                self.assertEqual(svg.count("<path"), 2)
                paths = dot_paths(svg)
                self.assertEqual(list(paths), [colors["hive"][1], colors["hive"][2]])   # todo under walked
                want = expected_dots(m)
                signs = {area(pts) > 0 for subs in paths.values() for pts in subs}
                self.assertEqual(len(signs), 1, "dots wind both ways, so overlapping ones would cancel")
                for kind, fill, k in (("todo", colors["hive"][1], 1), ("walked", colors["hive"][2], 1.2)):
                    self.assertEqual(len(paths[fill]), len(want[kind]))
                    for pts, (x, y, angle) in zip(paths[fill], want[kind]):
                        got_x, got_y, got_angle, flip, err = fit(pts, outline, k)
                        flips.add(flip)
                        self.assertLess(err, 0.15)
                        self.assertLess(math.dist((got_x, got_y), (x, y)), 3 * math.sqrt(2) + 0.1)   # the jitter
                        self.assertLess(abs((got_angle - angle + 180) % 360 - 180), 30)              # the turn
        self.assertEqual(flips, {1, -1})

    def test_no_path_for_a_kind_with_no_dots(self):
        m = fixed_map()
        svg = draw({**m, "path": []}, [])
        self.assertEqual(svg.count("<path"), 1)

    def test_the_first_dots_sit_where_the_images_did(self):
        outline, colors = outline_and_colors()
        paths = dot_paths(draw(fixed_map(), ["ENCOUNTER.A_BOSS"]))
        for kind, fill, k in (("todo", colors["hive"][1], 1), ("walked", colors["hive"][2], 1.2)):
            for i, (pts, (x, y, angle, flip)) in enumerate(zip(paths[fill], FROZEN_DOTS[kind], strict=False)):
                with self.subTest(f"{kind} {i}"):
                    got_x, got_y, got_angle, got_flip, _ = fit(pts, outline, k)
                    self.assertLess(math.dist((got_x, got_y), (x, y)), 0.15)
                    self.assertLess(abs((got_angle - angle + 180) % 360 - 180), 1.5)
                    self.assertEqual(got_flip, flip)

    def test_the_maps_random_layout_is_unchanged(self):
        """Every dot takes from the same random stream as the node tilts and circles; these are the
        figures of the drawing that had an image per dot."""
        m = fixed_map()
        svg = draw(m, ["ENCOUNTER.A_BOSS"])
        self.assertEqual(re.findall(r'opacity="0.95" transform="([^"]*)"', svg)[-2:], FROZEN_CIRCLES)
        self.assertEqual(re.findall(r"<g  transform=\"translate\([^)]*\) rotate\(([^)]*)\)", svg)[-3:], FROZEN_TILTS)


FROZEN_CIRCLES = ['translate(128.0 -1402.0) rotate(166)', 'translate(278.0 -1557.0) rotate(171)']
FROZEN_TILTS = ['-4.3', '-1.3', '1.6']
# (x, y, degrees, flip) of the first dots of each kind, from the drawing that had an image per dot.
FROZEN_DOTS = {
    "todo": [(4.0, 809.7, -54.1, -1), (-10.7, 803.1, -65.9, -1), (-35.3, 788.8, -55.5, -1), (-52.9, 777.4, -67.7, -1)],
    "walked": [(5.6, 815.4, -53.0, 1), (-17.3, 807.8, -62.9, 1), (-35.0, 796.6, -74.4, -1), (-58.6, 790.6, -76.1, -1)],
}


@unittest.skipUnless(NODE, "node is not installed")
@unittest.skipUnless(PILLOW, "Pillow is not installed")
class DotMatchesArt(unittest.TestCase):
    def need(self, *names):
        missing = [n for n in names if not (ART / n).is_file()]
        if missing:
            self.skipTest(f"map art not in ui_icons/map: {', '.join(missing)}")

    def test_outline_matches_the_picture(self):
        from PIL import Image, ImageDraw
        self.need("dot_hive_walked.png")
        outline, _ = outline_and_colors()
        alpha = Image.open(ART / "dot_hive_walked.png").convert("RGBA").getchannel("A")
        ss = 8
        big = Image.new("L", (alpha.width * ss, alpha.height * ss), 0)
        unit = big.width / 16   # the picture spans -8..8
        ImageDraw.Draw(big).polygon([((x + 8) * unit, (y + 8) * unit) for x, y in outline], fill=255)
        drawn = big.resize(alpha.size, Image.BOX)
        inked = [abs(a - b) for a, b in zip(alpha.tobytes(), drawn.tobytes()) if a or b]
        self.assertLess(sum(inked) / len(inked) / 255, 0.06)

    def test_fill_colours_are_the_pictures(self):
        from PIL import Image
        self.need(*(f"dot_{act}_{kind}.png" for act in ACTS for kind in ("todo", "walked")))
        _, colors = outline_and_colors()
        for act in ACTS:
            for kind, i in (("todo", 1), ("walked", 2)):
                with self.subTest(f"{act} {kind}"):
                    im = Image.open(ART / f"dot_{act}_{kind}.png").convert("RGBA")
                    data = im.tobytes()
                    solid = {bytes(data[j:j + 3]).hex().upper() for j in range(0, len(data), 4) if data[j + 3] == 255}
                    self.assertEqual(solid, {colors[act][i]})


if __name__ == "__main__":
    unittest.main()
