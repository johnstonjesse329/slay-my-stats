"""The mod's pick model, trained daily from the benchmark's pick screens.

Reads cache/pick-screens.json.gz (pick_screens.py: the winning OP, Hype and Mid runs' reward screens; held-out checks use OP and Hype only),
fits the gradient-boosted trees the mod scores an offer with, and publishes mod/v1/picks.json.gz (and keeps a private copy, cache/pick-models/<built>.json.gz).
Inputs are only what the mod knows on a reward screen: character, ascension, act, floor, deck, offer.
screen_rows is mirrored line for line by the mod's PickModel.cs, and the trees are exported as plain
node lists it walks, so the feature order here is part of the file's contract.

    python train.py --screens pick-screens.json.gz --cards pick_cards.json --out picks.json.gz

Numpy and scikit-learn only (the layer carries them); it copies the few store lines it needs rather
than importing the ingest package, so this folder ships on its own.
"""
import argparse
import collections as C
import gzip
import json
import os
import sys
import time
import warnings
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier as GB

warnings.filterwarnings("ignore")

SCREENS_KEY = "cache/pick-screens.json.gz"
PICKS_KEY = "mod/v1/picks.json.gz"
ARCHIVE_PREFIX = "cache/pick-models/"  # a private copy of every published model, named by its `built`; never served
CARDS_FILE = Path(__file__).with_name("pick_cards.json")
MIN_RUNS = 30  # fewer winning runs than this and the model would be noise: nothing is published
M = 8  # prior smoothing: a card's table counts as this many picks at the overall rate
TP, TS = 0.65, 0.55  # a sure pick / sure skip: the model's chance on the screen at least this
BAR = 0.66  # the right-call rate a character's calls must reach, which the mod reads
MIN_SCREENS = 10  # weighted held-out screens a gate needs; 20 switched off Defect at 11 of 11 right (owner, 2026-12-04)
VERSION = 1
EARLY_STOPPING = False  # only the equivalence check against the prototype sets this to "auto"

FEAT = ["ascension", "act", "floor", "n_offered", "cost", "upgraded", "added", "plan_n", "fits", "copies", "deck_def", "deck_util", "deck_dmg", "deck_other", "deck_powers", "deck_attacks", "deck_skills", "same_kind", "same_type", "feeders", "users", "feeders_all", "users_all", "n_up", "max_level", "character", "type", "rarity", "kind", "p_card", "p_card_act", "p_card_fit"]
SFEAT = ["pmax", "psum", "pmean", "nfit", "nrare", "ncopy", "ascension", "act", "floor", "n_offered", "added", "plan_n", "deck_def", "deck_util", "deck_dmg", "deck_other", "deck_powers", "deck_attacks", "deck_skills", "n_up", "max_level", "character"]
CHARS = ["DEFECT", "FOOL", "IRONCLAD", "NECROBINDER", "REGENT", "SILENT"]
PK = {"p_card": ["ch", "card"], "p_card_act": ["ch", "card", "act"], "p_card_fit": ["ch", "card", "fits"]}
KEY_BASE = {"ch": 8, "card": 1 << 20, "act": 64, "fits": 2}  # the radix of each table key column
UNK = dict(t=0, r=0, c=-1, k=0, m=[], u=[])


def code(lst, x):
    return lst.index(x) if x in lst else 0


class Cards:
    """The bundled card table: pick_cards.json {"cards": {id: [type, rarity, cost, kind, makes, uses]}, "generic": [...]}."""

    def __init__(self, doc):
        self.table = {k: dict(t=v[0], r=v[1], c=v[2], k=v[3], m=v[4], u=v[5]) for k, v in doc["cards"].items()}
        self.raw = doc["cards"]
        self.generic = doc["generic"]
        self.g = set(self.generic)

    def __call__(self, cid):
        return self.table.get(cid, UNK)


def screen_rows(s, card, G):
    """Feature rows for one screen."""
    deck = [c for c, _ in s["deck"]]
    nb = [c for c in deck if card(c)["r"] != 1]
    mk = C.Counter(); us = C.Counter(); al = C.Counter(); mka = C.Counter(); usa = C.Counter()
    for c in nb:
        a = card(c); m = set(a["m"]); u = set(a["u"])
        for k in m: mka[k] += 1
        for k in u: usa[k] += 1
        for k in m - G: mk[k] += 1
        for k in u - G: us[k] += 1
        for k in (m | u) - G: al[k] += 1
    cand = [(al[k], k) for k in mk if k in us]
    plan_n, plan_key = max(cand) if cand else (0, None)
    kinds = C.Counter(card(c)["k"] for c in nb); types = C.Counter(card(c)["t"] for c in nb)
    base = dict(ascension=s["ascension"], act=s["act"], floor=s["floor"], n_offered=len(s["offered"]), added=len(nb), plan_n=plan_n,
                deck_def=kinds[1], deck_util=kinds[2], deck_dmg=kinds[3], deck_other=kinds[0], deck_powers=types[3], deck_attacks=types[1], deck_skills=types[2],
                n_up=sum(1 for _, l in s["deck"] if l > 0), max_level=max([l for _, l in s["deck"]], default=0), character=code(CHARS, s["character"]))
    rows = []
    for cid, lvl, picked in s["offered"]:
        a = card(cid); m = set(a["m"]); u = set(a["u"])
        rows.append(dict(base, card=cid, picked=int(picked), cost=a["c"], upgraded=int(lvl > 0), fits=int(plan_key is not None and plan_key in (m | u)), copies=deck.count(cid),
                         same_kind=kinds[a["k"]], same_type=types[a["t"]], feeders=sum(mk[k] for k in u - G), users=sum(us[k] for k in m - G),
                         feeders_all=sum(mka[k] for k in u), users_all=sum(usa[k] for k in m), type=a["t"], rarity=a["r"], kind=a["k"]))
    return rows


class Rows:
    """The offers as columns; rows stay in screen order, so a screen is one run of rows."""

    def __init__(self, cols, n):
        self.c = cols
        self.n = n

    def take(self, mask):
        return Rows({k: v[mask] for k, v in self.c.items()}, int(mask.sum()))


def build_rows(runs, card, G, names=None):
    """names: the card ids already numbered (a list, extended here), so rows built apart share one numbering."""
    rows = []
    sid = 0  # one id per screen over the whole file; a screen with no offer has no rows
    for ri, r in enumerate(runs):
        for s in r["screens"]:
            s = dict(s, character=r["character"], ascension=r["ascension"])
            for x in screen_rows(s, card, G):
                rows.append(dict(x, run=ri, wt=r["wt"], ch=r["character"], screen=sid))
            sid += 1
    names = [] if names is None else names
    index = {n: i for i, n in enumerate(names)}
    for x in rows:
        if x["card"] not in index:
            index[x["card"]] = len(names)
            names.append(x["card"])
    cols = {n: np.array([x[n] for x in rows], dtype=np.float64) for n in FEAT if n not in PK}
    cols["picked"] = np.array([x["picked"] for x in rows], dtype=np.float64)
    cols["wt"] = np.array([x["wt"] for x in rows], dtype=np.float64)
    cols["run"] = np.array([x["run"] for x in rows], dtype=np.int64)
    top = np.array([bool(r.get("top", True)) for r in runs])
    cols["top"] = top[cols["run"]] if len(rows) else np.zeros(0, dtype=bool)
    cols["screen"] = np.array([x["screen"] for x in rows], dtype=np.int64)
    cols["ch"] = np.array([code(CHARS, x["ch"]) for x in rows], dtype=np.int64)
    cols["cardi"] = np.array([index[x["card"]] for x in rows], dtype=np.int64)
    return Rows(cols, len(rows)), names


def keys_of(r, names, keys):
    """One integer per row for the table's key columns."""
    k = np.zeros(r.n, dtype=np.int64)
    for name in keys:
        col = {"ch": r.c["ch"], "card": r.c["cardi"], "act": r.c["act"].astype(np.int64), "fits": r.c["fits"].astype(np.int64)}[name]
        base = KEY_BASE[name]
        k = k * base + col
    return k


def table(tr, names, keys):
    """{key: (sum of weights, sum of weighted picks)} over the training rows."""
    k = keys_of(tr, names, keys)
    u, inv = np.unique(k, return_inverse=True)
    return u, np.bincount(inv, weights=tr.c["wt"]), np.bincount(inv, weights=tr.c["picked"] * tr.c["wt"])


def prior(tr, te, names, keys):
    b = np.average(tr.c["picked"], weights=tr.c["wt"])
    u, wt, wp = table(tr, names, keys)
    p = (wp + M * b) / (wt + M)
    kt = keys_of(te, names, keys)
    pos = np.searchsorted(u, kt).clip(0, len(u) - 1)
    return np.where(u[pos] == kt, p[pos], b)


def gb(depth, iters, seed=0):
    # early_stopping off: scikit-learn turns it on above 10,000 rows, which would stop the trees early and differently
    return GB(max_depth=depth, learning_rate=0.06 if depth == 4 else 0.05, max_iter=iters, min_samples_leaf=25 if depth == 4 else 30,
              l2_regularization=1.0, random_state=seed, early_stopping=EARLY_STOPPING)


def matrix(r, cols, extra):
    return np.column_stack([extra[n] if n in extra else r.c[n] for n in cols])


def bounds(r):
    """Start of each screen's rows, and the screen ids, in order."""
    s = r.c["screen"]
    start = np.flatnonzero(np.r_[True, s[1:] != s[:-1]]) if len(s) else np.array([], dtype=np.int64)
    return start, s[start]


def screens_of(r, pc, extra):
    """One row of features per screen: the model's best chance, its sum and mean, and the deck's state."""
    start, sid = bounds(r)
    c = r.c
    nrare = np.add.reduceat((c["rarity"] == 4).astype(np.float64), start)
    n = np.diff(np.r_[start, r.n])
    st = dict(pmax=np.maximum.reduceat(pc, start), psum=np.add.reduceat(pc, start), nfit=np.add.reduceat(c["fits"], start), nrare=nrare,
              ncopy=np.maximum.reduceat(c["copies"], start))
    st["pmean"] = st["psum"] / n
    for name in SFEAT:
        if name not in st:
            st[name] = c[name][start]
    out = dict(wt=c["wt"][start], took=np.maximum.reduceat(c["picked"], start), ch=c["ch"][start], sid=sid, start=start, n=n)
    return out, np.column_stack([st[x] for x in SFEAT])


def fit(tr, names, seed=0):
    """(card model, skip model), the skip model trained on honest inner-fold card scores."""
    uniq, first = np.unique(tr.c["run"], return_index=True)
    order = uniq[np.argsort(first)]  # runs by first appearance
    inner = np.empty(tr.n, dtype=np.int64)
    lookup = {r: i % 5 for i, r in enumerate(order)}
    inner = np.array([lookup[r] for r in tr.c["run"]])
    extra = {n: np.zeros(tr.n) for n in PK}
    for n, k in PK.items():
        for i in range(5):
            extra[n][inner == i] = prior(tr.take(inner != i), tr.take(inner == i), names, k)
    X = matrix(tr, FEAT, extra)
    pc = np.zeros(tr.n)
    for i in range(5):
        pc[inner == i] = gb(4, 200, seed).fit(X[inner != i], tr.c["picked"][inner != i], sample_weight=tr.c["wt"][inner != i]).predict_proba(X[inner == i])[:, 1]
    cm = gb(4, 250, seed).fit(X, tr.c["picked"], sample_weight=tr.c["wt"])
    st, SX = screens_of(tr, pc, extra)
    sm = gb(3, 200, seed).fit(SX, 1 - st["took"], sample_weight=st["wt"])
    return cm, sm


def predict(cm, sm, tr, te, names):
    extra = {n: prior(tr, te, names, k) for n, k in PK.items()}
    pc = cm.predict_proba(matrix(te, FEAT, extra))[:, 1]
    st, SX = screens_of(te, pc, extra)
    return pc, st, sm.predict_proba(SX)[:, 1]


def held_out(df, names, top):
    """Each top run (OP, Hype) scored by models that never saw it: 8 folds by run, 3 seeds, averaged. The other
    runs (Mid wins) are in every training fold and are never scored. top: one bool per run."""
    pc = np.zeros(df.n)
    ps = {}
    for seed in (0, 1, 2):
        by_run = np.full(len(top), -1)
        by_run[top] = np.random.RandomState(seed).permutation(int(top.sum())) % 8
        fold = by_run[df.c["run"]]
        for k in range(8):
            tr = df.take(fold != k)
            cm, sm = fit(tr, names, seed)
            p, st, s = predict(cm, sm, tr, df.take(fold == k), names)
            pc[fold == k] += p / 3
            for sid, v in zip(st["sid"], s):
                ps[sid] = ps.get(sid, 0.0) + v / 3
    return pc, ps


def wmedian(x, w):
    """The weighted median: the first value where the weights up to it reach half the total."""
    o = np.argsort(x, kind="stable")
    cw = np.cumsum(w[o])
    return float(x[o][np.searchsorted(cw, cw[-1] / 2)])


def gates(df, pc, ps):
    """(gate, share right, tiers, tierRight): the per-character sure-call record, the overall right-call rate, and the
    confidence bars. The suggestion on every screen is the sure call where the character's gate is on, else the model's best
    guess (Skip when its skip chance is at least the best card's); 3 bars for a sure call, else 2 when max(best card, skip)
    reaches tiers.likely (the weighted median of that on the screens that are not sure calls), else 1."""
    start, sid = bounds(df)
    n = np.diff(np.r_[start, df.n])
    wt = df.c["wt"][start]; took = np.maximum.reduceat(df.c["picked"], start); ch = df.c["ch"][start]
    pmax = np.maximum.reduceat(pc, start)
    best = np.array([int(df.c["picked"][a + int(np.argmax(pc[a:a + m]))]) for a, m in zip(start, n)])
    psv = np.array([ps[s] for s in sid])
    ok_all = np.where(psv >= pmax, 1 - took, best)
    gate = {}
    for i, name in enumerate(CHARS):
        x = ch == i
        a = x & (pmax >= TP); b = x & (psv >= TS) & (pmax < TP)
        gate[name] = dict(pick=[int(wt[a].sum()), round(float(np.average(best[a], weights=wt[a])), 3) if a.any() else 0],
                          skip=[int(wt[b].sum()), round(float(np.average(1 - took[b], weights=wt[b])), 3) if b.any() else 0])
    # the mod's GateOn: right at least BAR of the time over at least MIN_SCREENS screens
    on_pick = np.array([gate[c]["pick"][1] >= BAR and gate[c]["pick"][0] >= MIN_SCREENS for c in CHARS])[ch]
    on_skip = np.array([gate[c]["skip"][1] >= BAR and gate[c]["skip"][0] >= MIN_SCREENS for c in CHARS])[ch]
    sure_pick = (pmax >= TP) & on_pick
    sure_skip = (pmax < TP) & (psv >= TS) & on_skip
    sure = sure_pick | sure_skip
    conf = np.maximum(pmax, psv)
    likely = round(wmedian(conf[~sure], wt[~sure]), 3) if (~sure).any() else 0.5
    bars = np.where(sure, 3, np.where(conf >= likely, 2, 1))
    right = np.where(sure_pick, best, np.where(sure_skip, 1 - took, ok_all))
    tier_right = {}
    for name, x in [("ALL", np.ones(len(ch), dtype=bool))] + [(c, ch == i) for i, c in enumerate(CHARS)]:
        row = {}
        for b in (3, 2, 1):
            m = x & (bars == b)
            row[str(b)] = [round(float(wt[m].sum()), 1), round(float(np.average(right[m], weights=wt[m])), 3) if m.any() else 0]
        tier_right[name] = row
    return gate, float(np.average(ok_all, weights=wt)), dict(likely=likely), tier_right


def trees(m):
    out = []
    for it in m._predictors:
        out.append([[int(x["feature_idx"]) if not x["is_leaf"] else -1, float(x["num_threshold"]) if not x["is_leaf"] else float(x["value"]), int(x["left"]), int(x["right"])]
                    for x in it[0].nodes])
    return dict(base=float(np.ravel(m._baseline_prediction)[0]), trees=out)


def train(doc, cards_doc):
    """(the picks.json document, held-out numbers) from a pick-screens document."""
    cards = Cards(cards_doc)
    G = cards.g
    runs = doc["runs"]
    df, names = build_rows(runs, cards, G)
    top = np.array([bool(r.get("top", True)) for r in runs])
    pc, ps = held_out(df, names, top)
    scored = df.c["top"].astype(bool)
    gate, right, tiers, tier_right = gates(df.take(scored), pc[scored], ps)
    cm, sm = fit(df, names)
    assert not any(bool(x["is_categorical"]) for it in cm._predictors for x in it[0].nodes)
    base = float(np.average(df.c["picked"], weights=df.c["wt"]))
    inv_ch = {i: c for i, c in enumerate(CHARS)}
    pri = {}
    for n, keys in PK.items():
        u, wt, wp = table(df, names, keys)
        rows = {}
        for k, w, p in zip(u, wt, wp):
            parts = []
            for name in reversed(keys):
                b = KEY_BASE[name]
                parts.append(int(k % b)); k //= b
            parts.reverse()
            label = [inv_ch[v] if name == "ch" else names[v] if name == "card" else v for name, v in zip(keys, parts)]
            rows[tuple(label)] = [int(w), int(p)]
        pri[n] = {"|".join(map(str, k)): v for k, v in sorted(rows.items())}
    model = dict(v=VERSION, built=int(doc["built"]), runs=len(runs), features=FEAT, skipFeatures=SFEAT, chars=CHARS, generic=cards.generic, rare=4, basic=1,
                 cards=cards.raw, prior=dict(m=M, base=base, tables=pri), card=trees(cm), skip=trees(sm), sure=dict(pick=TP, skip=TS), gate=gate,
                 bar=BAR, minScreens=MIN_SCREENS, tiers=tiers, tierRight=tier_right)
    return model, dict(right_call=round(right, 4), offers=df.n, screens=int(len(set(df.c["screen"]))))


def encode(model):
    return gzip.compress(json.dumps(model, separators=(",", ":")).encode("utf-8"), mtime=0)


def read_json(path):
    raw = Path(path).read_bytes()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def handler(event, context):
    """Daily, after the benchmark wrote the screens: train, then replace mod/v1/picks.json.gz."""
    import boto3
    s3 = boto3.client("s3")
    bucket = os.environ["DATA_BUCKET"]
    if not CARDS_FILE.exists():  # bundled without game data: nothing to read cards from
        print(json.dumps({"pick_model": "skipped", "why": "no pick_cards.json in the bundle"}))
        return
    try:
        raw = s3.get_object(Bucket=bucket, Key=SCREENS_KEY)["Body"].read()
    except s3.exceptions.NoSuchKey:
        print(json.dumps({"pick_model": "skipped", "why": "no pick screens yet"}))
        return
    doc = json.loads(gzip.decompress(raw))
    runs = sum(1 for r in doc.get("runs", []) if r.get("top", True))  # the runs it is checked against
    if runs < MIN_RUNS:
        print(json.dumps({"pick_model": "skipped", "why": "too few runs", "runs": runs}))
        return
    start = time.time()
    model, held = train(doc, json.loads(CARDS_FILE.read_text(encoding="utf-8")))
    data = encode(model)
    # A private copy under its own name, so a suggestion recorded with this `built` can be re-scored with the exact model.
    s3.put_object(Bucket=bucket, Key=f"{ARCHIVE_PREFIX}{model['built']}.json.gz", Body=data, ContentType="application/json", ContentEncoding="gzip")
    # Same headers as the rest of mod/v1 (mod_pack.py): the mod fetches it from the CDN.
    s3.put_object(Bucket=bucket, Key=PICKS_KEY, Body=data, ContentType="application/json", ContentEncoding="gzip",
                  CacheControl="public, max-age=3600")
    print(json.dumps({"pick_model": "published", "runs": runs, **held, "gate": model["gate"], "tiers": model["tiers"], "bytes": len(data), "seconds": round(time.time() - start)}))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--screens", required=True)
    p.add_argument("--cards", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    model, held = train(read_json(a.screens), read_json(a.cards))
    data = encode(model)
    Path(a.out).write_bytes(data)
    print(json.dumps({"runs": model["runs"], **held, "gate": model["gate"], "tiers": model["tiers"], "tierRight": model["tierRight"], "bytes": len(data)}))


if __name__ == "__main__":
    main()
