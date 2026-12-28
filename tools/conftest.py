"""Skip the power curve tests that need ignored local game data when this checkout has none.

Without the data those modules crash at import; with only some of it the checkout is broken, which
must not pass quietly. See local_game_data.py for the inputs and the list of modules. The hooks live
here, not in tools/power_curve/, and match by path.
"""
import importlib.util
import os
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("local_game_data", Path(__file__).with_name("local_game_data.py"))
local_data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(local_data)

_STATE, _MISSING = local_data.status()
_ROOT = local_data.ROOT


@pytest.fixture(autouse=True)
def _progress_in_a_temp_folder(tmp_path_factory, monkeypatch):
    """No test writes a progress record (tools/progress.py) to the real folder."""
    monkeypatch.setenv("SMS_PROGRESS_DIR", str(tmp_path_factory.mktemp("progress")))
    monkeypatch.delenv("SMS_PROGRESS_PARENT", raising=False)


def _key(path):
    """Repo-relative, forward-slash, case-folded path (case-insensitive on Windows), or None outside the repo."""
    try:
        rel = Path(os.path.normcase(str(Path(path).resolve()))).relative_to(os.path.normcase(str(_ROOT)))
    except ValueError:
        return None
    return rel.as_posix()


_DATA_DEPENDENT = {k.lower() for k in local_data.DATA_DEPENDENT}
_DATA_DEPENDENT_TESTS = {k.lower(): v for k, v in local_data.DATA_DEPENDENT_TESTS.items()}
_ignored = []

if _STATE == "partial":
    raise pytest.UsageError(
        "power_curve: local game data is incomplete, missing: " + ", ".join(_MISSING)
        + " (restore them or remove the rest; a half-present set is not skipped)")


def pytest_ignore_collect(collection_path, config):
    if _STATE == "absent" and _key(collection_path) in _DATA_DEPENDENT:
        _ignored.append(collection_path)
        return True
    return None


def pytest_collection_finish(session):
    """This conftest is loaded after the header is printed, so the note goes out here."""
    if _STATE == "absent" and _ignored:
        tr = session.config.pluginmanager.get_plugin("terminalreporter")
        if tr is not None:
            tr.write_line(f"power_curve: {len(_ignored)} test files not collected: "
                          f"no local game data ({', '.join(_MISSING)})")


class _NoLocalData(pytest.Module):
    """Stands in for a data-dependent module named explicitly on the command line (pytest does not
    consult pytest_ignore_collect for those): one skipped item instead of an import crash."""

    def collect(self):
        yield _SkippedItem.from_parent(self, name="no_local_game_data")


class _SkippedItem(pytest.Item):
    def runtest(self):
        pytest.skip(f"no local game data ({', '.join(_MISSING)})")

    def reportinfo(self):
        return self.path, None, "no local game data"


def pytest_pycollect_makemodule(module_path, parent):
    if _STATE == "absent" and _key(module_path) in _DATA_DEPENDENT:
        return _NoLocalData.from_parent(parent, path=module_path)
    return None


def pytest_collection_modifyitems(config, items):
    if _STATE != "absent":
        return
    for item in items:
        wanted = _DATA_DEPENDENT_TESTS.get(_key(item.path), ())
        if "::".join(item.nodeid.split("::")[-2:]) in wanted:
            item.add_marker(pytest.mark.skip(reason=f"no local game data ({', '.join(_MISSING)})"))
