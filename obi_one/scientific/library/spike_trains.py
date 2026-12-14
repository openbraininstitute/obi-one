"""Vectorised spike train generation shared by the spike stimulus blocks."""

import numpy as np


def draw_poisson_spike_trains(
    rng: np.random.Generator,
    n_trains: int,
    rate_hz: float,
    start_time: float,
    duration: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Draw independent homogeneous Poisson spike trains over [start_time, start_time + duration).

    Draws each train's spike count, then places that many spikes uniformly in the window, which
    gives the same process as summing exponential intervals without a Python loop per spike.

    Returns:
        The spike times in ms, grouped by train but unsorted within it, and the index of the train
        each spike belongs to.
    """
    counts = rng.poisson(rate_hz * duration / 1000.0, size=n_trains)
    train_ids = np.repeat(np.arange(n_trains), counts)
    times = start_time + rng.uniform(0.0, duration, size=train_ids.size)
    return times, train_ids


def add_spike_trains(
    spikes_by_gid: dict[int, list[float]],
    source_gids: list[int],
    times: np.ndarray,
    train_ids: np.ndarray,
) -> None:
    """Append each train's spike times, sorted, to its gid's list.

    ``times`` must be grouped by train, in increasing ``train_ids`` order.

    Raises:
        ValueError: If ``train_ids`` is not in increasing order.
    """
    if np.any(train_ids[1:] < train_ids[:-1]):
        msg = "Spike times must be grouped by train, in increasing train_ids order."
        raise ValueError(msg)
    counts = np.bincount(train_ids, minlength=len(source_gids))
    ends = np.cumsum(counts)
    starts = ends - counts
    for gid, start, end in zip(source_gids, starts, ends, strict=True):
        if end > start:
            spikes_by_gid[gid].extend(np.sort(times[start:end]).tolist())
