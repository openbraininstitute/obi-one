"""The progress of a simulation in its job log, printed the way neurodamus prints it.

The platform reads a running simulation's percentage from the last of these lines in its job
log, whichever simulator runs it.
"""

import math
import time
from datetime import timedelta

# Wall-clock seconds between two lines of `SimulationProgress`.
PROGRESS_REPORT_PERIOD_SECONDS = 2.0


class SimulationProgress:
    """Print the simulation's progress the way neurodamus does.

    A line such as `[t=450.00] Completed 45% ETA: 0:00:12` goes to stdout at most every
    `period` seconds of wall time, and always once the end is reached.

    Each update is a line of its own, where neurodamus redraws one with a carriage return:
    the job log is read a line at a time, so a redrawn line would only show up once the next
    update had started it.
    """

    def __init__(self, tstop: float, period: float) -> None:
        """Ibid."""
        self.tstop = tstop
        self.period = period
        self._wall_start = time.monotonic()
        self._last_report = -math.inf

    def update(self, t: float) -> None:
        """Report that the simulation has reached `t` ms.

        At `t <= 0` nothing is printed and the time remaining is measured from then on:
        building and compiling what runs from t=0 can take longer than simulating it, and
        would otherwise inflate the first estimates.
        """
        now = time.monotonic()
        if t <= 0:
            self._wall_start = now
            return

        finished = math.isclose(t, self.tstop) or t > self.tstop
        if not finished and now - self._last_report < self.period:
            return

        self._last_report = now
        remaining = 0.0 if finished else (now - self._wall_start) * (self.tstop / t - 1)
        print(  # ruff: ignore[print]
            f"[t={t:5.2f}] Completed {t * 100 / self.tstop:2.0f}% "
            f"ETA: {timedelta(seconds=int(remaining))}",
            flush=True,
        )
