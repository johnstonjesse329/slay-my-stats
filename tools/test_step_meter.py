import inspect

import daily_data_check as ddc
import step_meter


def test_a_step_says_its_time_and_peak():
    said = []
    with step_meter.step(said.append, "rules", every=0.01):
        pass
    assert len(said) == 1 and said[0].startswith("step rules: ") and " s, peak " in said[0]


def test_the_check_times_its_steps():
    source = inspect.getsource(ddc)
    for name in ("download", "rules", "baseline"):
        assert f'step_meter.step(say, "{name}")' in source
