from collections import defaultdict

import numpy as np
import pytest

from obi_one.scientific.library import spike_trains
from obi_one.scientific.library.spike_trains import (
    add_spike_trains,
    draw_poisson_spike_trains,
    poisson_spike_chunks,
)


class TestDrawPoissonSpikeTrains:
    def test_spikes_are_inside_the_window_and_grouped_by_train(self):
        rng = np.random.default_rng(0)
        times, train_ids = draw_poisson_spike_trains(
            rng, n_trains=50, rate_hz=20.0, start_time=100.0, duration=500.0
        )
        assert times.size == train_ids.size
        assert np.all((times >= 100.0) & (times < 600.0))
        assert np.all(np.diff(train_ids) >= 0)
        assert train_ids.max() < 50

    def test_mean_count_matches_rate(self):
        rng = np.random.default_rng(1)
        _, train_ids = draw_poisson_spike_trains(
            rng, n_trains=2000, rate_hz=10.0, start_time=0.0, duration=2000.0
        )
        counts = np.bincount(train_ids, minlength=2000)
        assert counts.mean() == pytest.approx(20.0, rel=0.05)

    @pytest.mark.parametrize(
        ("n_trains", "duration"),
        [(0, 100.0), (10, 0.0)],
    )
    def test_no_spikes(self, n_trains, duration):
        rng = np.random.default_rng(0)
        times, train_ids = draw_poisson_spike_trains(
            rng, n_trains=n_trains, rate_hz=10.0, start_time=0.0, duration=duration
        )
        assert times.size == 0
        assert train_ids.size == 0


class TestAddSpikeTrains:
    def test_trains_are_sorted_and_mapped_to_their_gid(self):
        spikes_by_gid = defaultdict(list)
        times = np.array([3.0, 1.0, 2.0, 9.0, 7.0])
        train_ids = np.array([0, 0, 0, 2, 2])
        add_spike_trains(spikes_by_gid, [10, 20, 30], times, train_ids)
        assert dict(spikes_by_gid) == {10: [1.0, 2.0, 3.0], 30: [7.0, 9.0]}

    def test_appends_to_existing_trains(self):
        spikes_by_gid = defaultdict(list, {10: [0.5]})
        add_spike_trains(spikes_by_gid, [10], np.array([2.0, 1.0]), np.array([0, 0]))
        assert spikes_by_gid[10] == [0.5, 1.0, 2.0]

    def test_no_gids(self):
        spikes_by_gid = defaultdict(list)
        add_spike_trains(spikes_by_gid, [], np.array([]), np.array([], dtype=int))
        assert dict(spikes_by_gid) == {}

    def test_ungrouped_train_ids_raise(self):
        spikes_by_gid = defaultdict(list)
        with pytest.raises(ValueError, match="grouped by train"):
            add_spike_trains(spikes_by_gid, [10, 20], np.array([1.0, 2.0]), np.array([1, 0]))


def test_one_slice_maps_spikes_to_each_window():
    # 4000 expected spikes, far below MAX_SPIKES_PER_CHUNK: one slice spans both windows and the gap
    chunks = list(poisson_spike_chunks(np.random.default_rng(0), 100, 20.0, [0.0, 2000.0], 1000.0))
    times, sources = chunks[0]

    assert len(chunks) == 1
    assert np.all(np.diff(times) >= 0)
    assert np.all(((times >= 0) & (times < 1000)) | ((times >= 2000) & (times < 3000)))
    assert np.sum(times < 1000) == pytest.approx(2000, rel=0.1)
    assert np.sum(times >= 2000) == pytest.approx(2000, rel=0.1)
    assert sources.min() >= 0
    assert sources.max() < 100


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(spike_trains, "MAX_SPIKES_PER_CHUNK", 1000)


@pytest.mark.usefixtures("small_chunks")
class TestPoissonSpikeChunks:
    def test_chunks_are_bounded_and_time_ordered(self):
        # 100 sources x 20 Hz x 2 windows of 1 s: 4000 expected spikes
        chunks = list(
            poisson_spike_chunks(np.random.default_rng(0), 100, 20.0, [2000.0, 0.0], 1000.0)
        )
        times = np.concatenate([chunk_times for chunk_times, _ in chunks])
        sources = np.concatenate([chunk_sources for _, chunk_sources in chunks])

        assert len(chunks) == 4
        assert all(chunk_times.size < 1200 for chunk_times, _ in chunks)
        assert np.all(np.diff(times) >= 0)
        assert np.all(((times >= 0) & (times < 1000)) | ((times >= 2000) & (times < 3000)))
        assert sources.min() >= 0
        assert sources.max() < 100
        assert times.size == pytest.approx(4000, rel=0.1)

    def test_overlapping_windows_stay_time_ordered(self):
        chunks = poisson_spike_chunks(np.random.default_rng(0), 100, 20.0, [0.0, 500.0], 1000.0)
        times = np.concatenate([chunk_times for chunk_times, _ in chunks])

        assert np.all(np.diff(times) >= 0)
        # Both windows cover [500, 1000): twice the spikes there
        assert np.sum(times >= 1000) * 2 == pytest.approx(
            np.sum((times >= 500) & (times < 1000)), rel=0.15
        )

    def test_overlapping_windows_keep_chunks_bounded(self):
        # 10 windows open at once, 100 sources x 20 Hz: 20 spikes/ms where they all overlap
        starts = list(np.arange(10.0))
        chunks = list(poisson_spike_chunks(np.random.default_rng(0), 100, 20.0, starts, 1000.0))

        assert all(chunk_times.size < 1200 for chunk_times, _ in chunks)
        assert sum(chunk_times.size for chunk_times, _ in chunks) == pytest.approx(20000, rel=0.05)

    def test_keep_probability_thins_by_time_since_window_start(self):
        def keep_first_half(time_since_window_start):
            return (time_since_window_start < 500.0).astype(float)

        chunks = poisson_spike_chunks(
            np.random.default_rng(0), 100, 20.0, [1000.0], 1000.0, keep_first_half
        )
        times = np.concatenate([chunk_times for chunk_times, _ in chunks])

        assert times.size > 0
        assert np.all((times >= 1000.0) & (times < 1500.0))

    @pytest.mark.parametrize(
        ("n_sources", "window_starts", "duration"),
        [(0, [0.0], 100.0), (10, [], 100.0), (10, [0.0], 0.0)],
    )
    def test_no_chunks(self, n_sources, window_starts, duration):
        rng = np.random.default_rng(0)
        assert list(poisson_spike_chunks(rng, n_sources, 10.0, window_starts, duration)) == []
