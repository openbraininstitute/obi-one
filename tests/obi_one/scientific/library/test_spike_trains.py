from collections import defaultdict

import numpy as np
import pytest

from obi_one.scientific.library.spike_trains import add_spike_trains, draw_poisson_spike_trains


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
