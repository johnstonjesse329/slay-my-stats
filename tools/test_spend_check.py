"""tools/spend_check.py and its wiring into release.py, with the AWS CLI and the release itself faked.

    python -m pytest tools/test_spend_check.py
"""
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release  # noqa: E402
import spend_check  # noqa: E402


@pytest.fixture
def fake(tmp_path, capsys):
    """release.main on a made-up site repo. `fake(spend, *argv)` -> (exit code, what ran, output)."""
    def go(spend, *argv):
        ran = []

        def read():
            if spend is None:
                raise RuntimeError("aws budgets describe-budget exit 254")
            return spend

        with mock.patch.object(spend_check, "read_spend", read), \
                mock.patch.object(release, "toplevel", lambda: tmp_path), \
                mock.patch.object(release, "settings", lambda repo: {"PROOF": True}), \
                mock.patch.object(release, "common_dir", lambda repo: tmp_path / ".git"), \
                mock.patch.object(release, "cmd_merge", lambda *a, **kw: ran.append("merge") or 0), \
                mock.patch.object(release, "cmd_undo", lambda *a, **kw: ran.append("undo") or 0):
            return release.main(list(argv)), ran, capsys.readouterr().out
    return go


def test_high_spend_stops(fake):
    rc, ran, out = fake(4.00, "merge", "a")
    assert (rc, ran) == (1, [])
    assert "$4.00" in out and "$5.00" in out and "ESTIMATE this release: $0.39" in out and "STOP" in out


def test_unreadable_stops(fake):
    rc, ran, out = fake(None, "merge", "a")
    assert (rc, ran) == (1, []) and "UNREADABLE" in out


def test_override_passes_and_is_logged(fake, tmp_path):
    rc, ran, _ = fake(4.00, "merge", "a", "--spend-ok", "hotfix")
    assert (rc, ran) == (0, ["merge"])
    assert "--spend-ok: hotfix" in (tmp_path / "local_data" / "deploy-logs" / "spend-ok.log").read_text(encoding="utf-8")


def test_undo_only_warns(fake):
    rc, ran, out = fake(4.00, "undo", "a")
    assert (rc, ran) == (0, ["undo"]) and "WARNING" in out


def test_low_spend_passes(fake):
    rc, ran, out = fake(3.00, "merge", "a")
    assert (rc, ran) == (0, ["merge"]) and "STOP" not in out


@pytest.mark.parametrize("argv, undo, stops", [
    ((), False, True), (("a",), False, True), (("--continue", "abcdef0"), False, False), ((), True, False),
])
def test_run_wiring(fake, argv, undo, stops):
    import detach
    ran = []
    runner = mock.Mock(cmd_run=lambda *a, **kw: ran.append("run") or 0)
    state = {"release": {"kind": "undo"}} if undo else {}
    with mock.patch.object(release, "_run", lambda: runner), mock.patch.object(detach, "inside", lambda: True), \
            mock.patch.object(release, "read_state", lambda repo: state):
        rc, _, _ = fake(4.00, "run", *argv)
    assert (rc, ran) == ((1, []) if stops else (0, ["run"]))


@pytest.mark.parametrize("release_state", [
    {"state": "active", "gamma_deployed_at": "2026-01-01T00:00:00Z"}, {"state": "deployed"},
])
def test_rerun_of_a_release_under_way_only_warns(fake, release_state):
    import detach
    ran = []
    runner = mock.Mock(cmd_run=lambda *a, **kw: ran.append("run") or 0)
    with mock.patch.object(release, "_run", lambda: runner), mock.patch.object(detach, "inside", lambda: True), \
            mock.patch.object(release, "read_state", lambda repo: {"release": release_state}):
        rc, _, out = fake(4.00, "run")
        assert (rc, ran) == (0, ["run"]) and "WARNING" in out
        rc, _, _ = fake(4.00, "run", "a")   # naming branches builds a new release
        assert (rc, ran) == (1, ["run"])


def test_read_spend_asks_only_sts_and_the_budget():
    calls = []

    def aws(args):
        calls.append(args)
        if args[0] == "sts":
            return "000000000000"
        return json.dumps({"Budget": {"CalculatedSpend": {"ActualSpend": {"Amount": "1.25", "Unit": "USD"}}}})

    assert spend_check.read_spend(aws) == 1.25
    assert [c[:2] for c in calls] == [["sts", "get-caller-identity"], ["budgets", "describe-budget"]]
    assert "us-east-1" in calls[1] and "slay-my-stats-kill-switch" in calls[1]
    with pytest.raises(RuntimeError):
        spend_check.read_spend(lambda args: "{}")
