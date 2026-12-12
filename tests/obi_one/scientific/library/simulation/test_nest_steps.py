"""Tests for `steps_of`, which the NEST runner and the NEST config generation share."""

import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys

import pytest

from obi_one.scientific.library.simulation.nest.steps import steps_of


@pytest.mark.parametrize(
    ("time", "dt", "expected"),
    [(20.1, 0.025, 804), (20.025, 0.025, 801), (1000.0, 0.025, 40000), (0.0, 0.1, 0)],
)
def test_a_time_on_a_step_despite_rounding(time, dt, expected):
    assert steps_of(time, dt) == expected


def test_a_time_between_two_steps():
    with pytest.raises(ValueError, match=r"run.tstop \(20.01 ms\) must be a multiple of 0.025 ms"):
        steps_of(20.01, 0.025, "run.tstop")


def test_importing_it_does_not_import_nest():
    """The config generation uses it, where neither NEST nor NESTML may be installed."""
    script = """
import sys
import obi_one.scientific.library.simulation.nest.steps
loaded = [m for m in ("nest", "pynestml") if m in sys.modules]
assert not loaded, loaded
"""
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-c", script],
        check=True,
    )
