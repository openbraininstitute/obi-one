"""Vectorised spike train generation shared by the spike stimulus blocks."""

import bisect
from collections.abc import Callable, Iterable, Iterator

import numpy as np

# Expected spikes drawn per chunk, over all overlapping windows. Bounds the temporary arrays.
MAX_SPIKES_PER_CHUNK = 500_000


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
    train_ids = np.repeat(np.arange(n_trains, dtype=np.int32), counts)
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


def poisson_spike_chunks(
    rng: np.random.Generator,
    n_sources: int,
    rate_hz: float,
    window_starts: Iterable[float],
    duration: float,
    keep_probability: Callable[[np.ndarray], np.ndarray] | None = None,
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Yield Poisson spikes of ``n_sources`` sources in time-ordered chunks.

    Each source spikes at ``rate_hz`` in every window ``[start, start + duration)``. Time is cut
    into slices of at most about ``MAX_SPIKES_PER_CHUNK`` expected spikes, counting every open
    window; the spikes of each slice are drawn, sorted and yielded before the next slice is drawn.

    Args:
        rng: Random number generator.
        n_sources: Number of spike sources.
        rate_hz: Spike rate of each source.
        window_starts: Start times of the windows, in ms.
        duration: Duration of each window, in ms.
        keep_probability: Thinning: keeps each spike with this probability, given its time since
            its window start.

    Yields:
        Spike times in ms and the index of their source, sorted by time within and across chunks.
    """
    starts = sorted(window_starts)
    if n_sources == 0 or duration <= 0 or not starts:
        return
    open_windows = max(
        index + 1 - bisect.bisect_right(starts, start - duration)
        for index, start in enumerate(starts)
    )
    slice_duration = MAX_SPIKES_PER_CHUNK / (n_sources * rate_hz / 1000.0 * open_windows)
    begin, end = starts[0], starts[-1] + duration
    for index in range(int(np.ceil((end - begin) / slice_duration))):
        slice_start = begin + index * slice_duration
        slice_end = min(begin + (index + 1) * slice_duration, end)
        overlaps = [
            (start, max(slice_start, start), min(slice_end, start + duration)) for start in starts
        ]
        pieces = [
            draw_thinned_poisson_spikes(
                rng, n_sources, rate_hz, start, (low, high), keep_probability
            )
            for start, low, high in overlaps
            if low < high
        ]
        if pieces:
            times, sources = (
                pieces[0] if len(pieces) == 1 else map(np.concatenate, zip(*pieces, strict=True))
            )
            by_time = np.argsort(times)
            yield times[by_time], sources[by_time]


def draw_thinned_poisson_spikes(
    rng: np.random.Generator,
    n_sources: int,
    rate_hz: float,
    window_start: float,
    interval: tuple[float, float],
    keep_probability: Callable[[np.ndarray], np.ndarray] | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Draw the spikes of one window that fall in ``interval``, thinned by ``keep_probability``."""
    low, high = interval
    times, sources = draw_poisson_spike_trains(
        rng, n_sources, rate_hz, start_time=low, duration=high - low
    )
    if keep_probability is None:
        return times, sources
    keep = rng.uniform(size=times.size) <= keep_probability(times - window_start)
    return times[keep], sources[keep]
