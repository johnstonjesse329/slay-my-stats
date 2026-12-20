"""Skip the power curve tests that need ignored local game data when this checkout has none.

Without the data these modules crash at import; with only some of it the checkout is broken, which
must not pass quietly. See local_data.py for the inputs and the list of modules.
"""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("power_curve_local_data", Path(__file__).with_name("local_data.py"))
local_data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(local_data)

_STATE, _MISSING = local_data.status()


def _check_partial():
    if _STATE == "partial":
        raise pytest.UsageError(
            "power_curve: local game data is incomplete, missing: " + ", ".join(_MISSING)
            + " (restore them or remove the rest; a half-present set is not skipped)")


_check_partial()


def pytest_ignore_collect(collection_path, config):
    if _STATE == "absent" and collection_path.name in local_data.DATA_DEPENDENT:
        return True
    return None


def pytest_collection_finish(session):
    """A conftest below the rootdir is loaded after the header is printed, so the note goes out here."""
    if _STATE == "absent":
        tr = session.config.pluginmanager.get_plugin("terminalreporter")
        if tr is not None:
            tr.write_line(f"power_curve: {len(local_data.DATA_DEPENDENT)} test files not collected: "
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
    if _STATE == "absent" and module_path.name in local_data.DATA_DEPENDENT:
        return _NoLocalData.from_parent(parent, path=module_path)
    return None


def pytest_collection_modifyitems(config, items):
    if _STATE != "absent":
        return
    for item in items:
        tail = "::".join(item.nodeid.split("::")[-2:])
        if tail in local_data.DATA_DEPENDENT_TESTS.get(item.path.name, ()):
            item.add_marker(pytest.mark.skip(reason=f"no local game data ({', '.join(_MISSING)})"))
