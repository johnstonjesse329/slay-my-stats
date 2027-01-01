"""tools/uploads_audit.py on fixed in-memory uploads: no AWS."""
import json

import uploads_audit as ua

KNOWN = frozenset({"CARD.STRIKE", "CHARACTER.IRONCLAD"})
STEAM = "7" * 17
AT = 1_800_000_000.0
DONE = {"status": "done", "slug": "tester", "added": 1}


def run_of(ts, log=True, version="0.0.23", **mod):
    d = {"start_time": ts, "players": [{"character": "CHARACTER.IRONCLAD"}],
         "map_point_history": [[{}, {}, {}, {}]]}
    if log:
        d["telemetry"] = {"v": 3, "log": [{"k": "turn0"}]}
    if log or mod:
        d["slay_my_stats_mod"] = {"version": version, **mod}
    return d


def upload(uid, runs, route="mod", at=AT):
    return {"id": uid * 16, "steam": STEAM, "route": route, "at": at, "runs": runs, "unreadable": 0, "raw": True}


def key_of(uid, route="mod"):
    return f"raw/{STEAM}/20270101T000000Z-{uid * 16}{'.mod' if route == 'mod' else ''}.ndjson.gz"


def line(t, stream="s1", **body):
    return (t, "ProcessLogGroup", json.dumps(body), stream)


def log_doc(events=1):
    return ua.handler.clean_telemetry({"v": 3, "log": [{"k": "turn0"}] * events})


def report(uploads, results=None, served=None, stored=None, events=(), derived=(set(), False, False), **kw):
    results = {u["id"]: DONE for u in uploads} if results is None else results
    derive_fn = derived if callable(derived) else lambda *a: derived
    lines, flags = ua.audit(uploads, results, list(events), served or {}, stored or {}, [(AT - 60, "abc1234")],
                            known=KNOWN, derive_fn=derive_fn, **kw)
    return "\n".join(lines), flags


def one(run=None, rec=None, stored=True, **kw):
    """One mod upload of one saved run."""
    run = run or run_of(100)
    return report([upload("a", [run])], served={("tester", 100): {"ts": 100, **(rec or {})}},
                  stored={(STEAM, 100): log_doc()} if stored is True else stored or {}, **kw)


def case():
    uploads = [upload("a", [run_of(100)]), upload("c", [run_of(300, log=False)], "site")]
    results = {"a" * 16: DONE,
               "c" * 16: {"status": "done", "slug": "tester", "held": 1, "heldIds": ["CARD.STRIKE"]}}
    return uploads, results, {("tester", 100): {"ts": 100}, ("tester", 300): {"ts": 300}}, {}


def test_planted_faults_are_flagged():
    text, flags = report(*case())
    assert "WRONGLY HELD" in text
    assert "run 100: fight log (not stored)" in text
    assert flags == 2
    assert STEAM not in text


def test_complete_run_has_no_flag():
    text, flags = one(rec={"measured": [{"floor": 2}]}, derived=({2}, False, False))
    assert flags == 0, text


def test_stored_log_without_turn_figures_is_flagged():
    assert "turn figures (floors 2)" in one(derived=({2}, False, False))[0]


def test_same_input_same_text():
    first, second = report(*case()), report(*json.loads(json.dumps(case()[:2])), *case()[2:])
    assert first == second


def test_failed_upload_without_a_raw_file():
    events = [(AT - 5, "ModIngestLogGroup", json.dumps({"via": "mod", "status": 200, "uploadId": "b" * 16})),
              line(AT, key=key_of("b"), status="failed", error="no_runs")]
    text, flags = report([], events=events)
    assert "REFUSED/FAILED" in text and "no_runs (no raw file)" in text and flags == 1
    assert "nothing received" not in text
    assert "nothing received" in report([], events=events[:1])[0]


def test_unreadable_log_is_flagged():
    def broken(*a):
        raise KeyError("q")
    assert "log unreadable (KeyError)" in one(derived=broken)[0]
    assert "log unreadable (BadGzipFile)" in one(stored={(STEAM, 100): {"unreadable": "BadGzipFile"}})[0]


def test_derive_raises_on_a_log_it_cannot_read(monkeypatch):
    def broken(*a, **k):
        raise ValueError("bad log")
    monkeypatch.setattr(ua.handler.measured, "measured", broken)
    monkeypatch.setattr(ua.handler.run, "parse_run_data", lambda *a, **k: {"timeline": []})
    assert "log unreadable (ValueError)" in one(derived=ua.derive)[0]


def test_floors_are_excused_one_by_one():
    rec = {"measured": [{"floor": 2}], "logCut": {"floor": 5}, "logUnsettled": [4]}
    assert "turn figures (floors 3)" in one(rec=rec, derived=({2, 3, 4, 5}, False, True))[0]
    assert one(rec=rec, derived=({2, 4, 5}, False, True))[1] == 0


def test_loss_against_a_copy_outside_the_window():
    fuller = run_of(100, help=[{"floor": 1, "kind": "x"}])
    fuller["telemetry"]["log"] *= 3
    later = run_of(100, log=False)
    copies = {(STEAM, 100): [(AT - 999, "mod", fuller), (AT, "site", later)]}
    text, _ = report([upload("c", [later], "site")], served={("tester", 100): {"ts": 100}},
                     stored={(STEAM, 100): log_doc()}, copies=copies, derived=({2}, False, False))
    assert "fight log (stored copy is shorter), turn figures (floors 2), help" in text


def test_site_upload_gets_the_stored_log_check():
    text, _ = report([upload("c", [run_of(100, log=False)], "site")], served={("tester", 100): {"ts": 100}},
                     stored={(STEAM, 100): log_doc()}, derived=({2}, False, False))
    assert "turn figures" in text


def test_shop_log_dropped_by_a_site_copy_is_listed_not_flagged(monkeypatch):
    monkeypatch.setattr(ua, "settles_shops", lambda d, s: "shops" in ua.mod_block(d))
    copies = {(STEAM, 100): [(AT - 9, "mod", run_of(100, shops=[{}])), (AT, "site", run_of(100, log=False))]}
    text, flags = one(copies=copies, rec={})
    assert "shopLog dropped by a later site upload (current design)" in text and flags == 0, text
    copies[(STEAM, 100)].reverse()
    assert "shop data" in one(copies=copies)[0]


def test_mod_run_with_fights_and_no_log():
    run = run_of(100, log=False, shops=[])
    run["map_point_history"][0][1] = {"map_point_type": "monster"}
    assert "fight log (none sent or stored" in one(run, stored=False)[0]


def shop_run(**mod):
    run = run_of(100, **mod)
    run["map_point_history"][0][1] = {"map_point_type": "shop", "player_stats": [{}]}
    return run


def test_shop_visit_without_a_shop_log():
    assert "the mod sent no shop log" in one(shop_run())[0]
    assert one(shop_run(version="0.0.22"))[1] == 0
    assert one(shop_run(shops=[]))[1] == 0
    blitz = shop_run()
    blitz["game_mode"] = "blitz"
    assert one(blitz)[1] == 0
    fake = shop_run()
    fake["map_point_history"][0][1]["rooms"] = [{"model_id": "EVENT.FAKE_MERCHANT"}]
    assert one(fake)[1] == 0


def test_shop_log_that_used_no_visit():
    assert "shop log unused (2 visit(s)" in one(rec={"shopLog": {"used": 0, "fallback": 2}})[0]
    assert one(rec={"shopLog": {"used": 1, "fallback": 2}})[1] == 0


def test_refusals():
    events = [(AT, "ModIngestLogGroup", json.dumps({"via": "mod", "status": s, "code": c}))
              for s, c in ((429, "cooldown"), (401, "bad_ticket"), (503, "busy"))]
    text, flags = report([], events=events)
    assert flags == 2 and "429 cooldown x1" in text
    assert "MOD REQUESTS REFUSED: abc1234 401 bad_ticket x1" in text and "503 busy" in text


def test_release_time_is_when_the_code_went_live(tmp_path):
    def row(ts, sha, status="ok", failed=None):
        return json.dumps({"ts": ts, "stage": "prod", "commit": sha, "total_s": 150, "failed_step": failed, "steps": [
            {"step": "cdk deploy", "status": status, "seconds": 80},
            {"step": "cdk synth", "status": "ok", "seconds": 10, "within": "cdk deploy"},
            {"step": "dist upload", "status": "failed" if failed else "ok", "seconds": 20}]})
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join([row("2027-01-01T03:00:00+00:00", "a" * 8, failed="dist upload"),
                               row("2027-01-01T03:11:00+00:00", "b" * 8),
                               row("2027-01-01T03:20:00+00:00", "c" * 8, status="skipped")]), encoding="utf-8")
    rows = ua.cdk_deploys(path)
    assert [r[2] for r in rows] == ["a" * 7, "b" * 7]
    end = ua.prod_check.parse_ts("2027-01-01T03:11:00+00:00").timestamp()
    assert rows[1][1] == end - 20
    updates = [(end - 47, "ProcessFunction7E4ECD78"), (end - 30, "OtherFunction00000000")]
    assert ua.deploy_releases(rows, end - 100, end, updates)[-1] == (end - 47, "b" * 7)
    assert ua.deploy_releases(rows, end - 100, end, [])[-1] == (end - 20, "b" * 7)


def test_month_record_the_summary_does_not_list():
    text, flags = one(profiles={"tester": set()})
    assert "month record the profile summary does not list" in text and flags == 1
    assert one(profiles={"tester": {100}})[1] == 0


def test_rejection_belongs_to_its_own_upload():
    uploads = [upload("a", [run_of(100, log=False)], "site")]
    results = {"a" * 16: {**DONE, "rejected": 1}}

    def rejected(stream, uid):
        return [line(AT, stream, run_rejected=100, reason="no ascension"),
                line(AT + 1, "s1", key=key_of(uid, "site"), status="done", rejected=1)]
    assert "NOT ON PROFILE" not in report(uploads, results, events=rejected("s1", "a"))[0]
    assert "NOT ON PROFILE" in report(uploads, results, events=rejected("s2", "a"))[0]
    other = report(uploads, results, events=rejected("s1", "d"), received={"d" * 16})[0]
    assert "NOT ON PROFILE" in other


def test_time_is_when_the_object_arrived():
    up = ua.upload_of(key_of("a"), b"", at=AT + 599)
    assert up["at"] == AT + 599
    text, _ = report([up])
    assert f"last upload: tester (mod) {ua.clock(AT + 599)}" in text
    times = ua.raw_listing(type("S3", (), {"get_paginator": lambda s, n: type("P", (), {
        "paginate": lambda s, **k: [{"Contents": [{"Key": key_of("a"), "LastModified": type("D", (), {
            "timestamp": lambda s: AT + 599})()}]}]})()})())
    assert times == {key_of("a"): AT + 599}
