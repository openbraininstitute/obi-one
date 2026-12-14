"""Times as whole steps of a NEST simulation; importable without NEST."""

import math


def steps_of(time: float, dt: float, name: str = "The time") -> int:
    """The number of *dt* steps in *time*, both in ms.

    Raises:
        ValueError: *time* is not a whole number of steps, within floating-point error.
    """
    steps = round(time / dt)
    if not math.isclose(steps * dt, time, rel_tol=1e-9, abs_tol=1e-9):
        msg = f"{name} ({time} ms) must be a multiple of {dt} ms."
        raise ValueError(msg)
    return steps
