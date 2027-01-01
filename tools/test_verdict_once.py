import check_published as cp
import scoped_check


class Game:
    def __init__(self):
        self.asked = 0

    def holds(self, doc):
        self.asked += 1
        return bool(doc.get("held"))


def run(**more):
    return {"ascension": 0, "map_point_history": [[{}, {}, {}]], **more}


def test_a_copy_is_judged_once_per_job_and_again_for_new_data(monkeypatch):
    first, other = Game(), Game()
    monkeypatch.setattr(cp, "_GAME", first)
    doc, held = run(), run(held=True)
    with cp.once_per_copy():
        assert [cp.why_unpublishable(d) is None for d in (doc, doc, held, held)] == [True, True, False, False]
        assert first.asked == 2
        assert cp.why_unpublishable(run()) is None and first.asked == 3  # an equal copy is another object
        cp.use_game(other)
        assert cp.why_unpublishable(doc) is None and other.asked == 1  # other game data: asked again
    cp.why_unpublishable(doc)
    cp.why_unpublishable(doc)
    assert other.asked == 3  # outside a job nothing is kept


def test_both_kinds_of_job_keep_answers(monkeypatch):
    seen = []
    monkeypatch.setattr(cp, "published_runs", lambda *a: seen.append(cp._VERDICTS) or [])
    scoped_check._contribute(None, "a", [], set(), set())
    assert seen == [{}] and cp._VERDICTS is None
    assert hasattr(cp.check_player, "__wrapped__")
