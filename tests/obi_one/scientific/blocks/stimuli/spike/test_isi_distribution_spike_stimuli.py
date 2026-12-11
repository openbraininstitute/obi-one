from unittest.mock import MagicMock

import h5py
import pytest

from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.exponential import ExponentialDistribution
from obi_one.scientific.blocks.distributions.gamma import GammaDistribution
from obi_one.scientific.blocks.neuron_sets.deprecated import IDNeuronSet
from obi_one.scientific.blocks.stimuli.spike.isi_distribution import (
    InterSpikeIntervalDistributionSpikeStimulus,
)
from obi_one.scientific.blocks.timestamps.regular import RegularTimestamps
from obi_one.scientific.blocks.timestamps.single import SingleTimestamp
from obi_one.scientific.unions_and_references.distributions import AllDistributionsReference
from obi_one.scientific.unions_and_references.neuron_sets import VirtualNeuronSetReference
from obi_one.scientific.unions_and_references.timestamps import TimestampsReference


def _set_block_name(block: object, name: str) -> None:
    block._block_name = name


def _make_isi_distribution_stimulus(
    *,
    duration: float = 25.0,
    resample_each_repetition: bool = False,
) -> InterSpikeIntervalDistributionSpikeStimulus:
    stimulus = InterSpikeIntervalDistributionSpikeStimulus(
        distribution=AllDistributionsReference(
            block_dict_name="distributions",
            block_name="constant_dist",
        ),
        source_neuron_set=VirtualNeuronSetReference(
            block_dict_name="neuron_sets",
            block_name="test_neurons",
        ),
        timestamps=TimestampsReference(
            block_dict_name="timestamps",
            block_name="test_timestamps",
        ),
        duration=duration,
        resample_each_repetition=resample_each_repetition,
    )
    _set_block_name(stimulus, "test_stimulus")
    return stimulus


def _patch_distribution_ref(
    monkeypatch: pytest.MonkeyPatch,
    stimulus: InterSpikeIntervalDistributionSpikeStimulus,
    distribution: object,
) -> None:
    def _distribution_block(_ref_self: object) -> object:
        return distribution

    monkeypatch.setattr(type(stimulus.distribution), "block", property(_distribution_block))


def _patch_source_neuron_set_ref(
    monkeypatch: pytest.MonkeyPatch,
    stimulus: object,
    neuron_set: object,
) -> None:
    def _source_block(_ref_self: object) -> object:
        return neuron_set

    monkeypatch.setattr(type(stimulus.source_neuron_set), "block", property(_source_block))


def _patch_timestamps_ref(
    monkeypatch: pytest.MonkeyPatch,
    stimulus: object,
    timestamps: object,
) -> None:
    def _timestamps_block(_ref_self: object) -> object:
        return timestamps

    monkeypatch.setattr(type(stimulus.timestamps), "block", property(_timestamps_block))


def _patch_neuron_set_methods(
    monkeypatch: pytest.MonkeyPatch,
    neuron_set: object,
    *,
    neuron_ids: list[int],
    population: str = "test_pop",
) -> None:
    def _get_neuron_ids(_self: object, _circuit: object) -> dict[str, list[int]]:
        return {population: neuron_ids}

    def _get_populations(_self: object, _circuit: object) -> list[str]:
        return [population]

    monkeypatch.setattr(type(neuron_set), "get_neuron_ids", _get_neuron_ids)
    monkeypatch.setattr(type(neuron_set), "get_populations", _get_populations)


def _patch_resolved_timestamps(
    monkeypatch: pytest.MonkeyPatch,
    values: list[float],
) -> None:
    mock_timestamps_block = MagicMock()
    mock_timestamps_block.enumerate_non_negative_offset_timestamps.return_value = [
        (idx, value) for idx, value in enumerate(values)
    ]
    mock_timestamps_block.timestamps.return_value = values

    def _resolve_timestamps(_ref: object, _default: object) -> object:
        return mock_timestamps_block

    monkeypatch.setattr(
        "obi_one.scientific.blocks.stimuli.stimulus.resolve_timestamps_ref_to_timestamps_block",
        _resolve_timestamps,
    )


class TestGenerateSpikeTrainFromInterSpikeIntervalDistribution:
    def test_constant_distribution_basic_case(self):
        dist = FloatConstantDistribution(value=10.0)
        spikes = (
            InterSpikeIntervalDistributionSpikeStimulus._generate_spike_train_from_distribution(
                dist,
                duration=35.0,
            )
        )
        assert spikes == [10.0, 20.0, 30.0]

    def test_returned_spike_times_strictly_increasing(self):
        dist = ExponentialDistribution(scale=5.0, random_seed=42)
        spikes = (
            InterSpikeIntervalDistributionSpikeStimulus._generate_spike_train_from_distribution(
                dist,
                duration=50.0,
            )
        )
        assert all(spikes[i] < spikes[i + 1] for i in range(len(spikes) - 1))

    def test_returned_spike_times_all_less_than_duration(self):
        dist = GammaDistribution(shape=2.0, scale=3.0, random_seed=42)
        spikes = (
            InterSpikeIntervalDistributionSpikeStimulus._generate_spike_train_from_distribution(
                dist,
                duration=25.0,
            )
        )
        assert all(s < 25.0 for s in spikes)

    def test_non_positive_intervals_raise_value_error(self):
        mock_dist = MagicMock()
        mock_dist.sample.return_value = [-1.0]

        with pytest.raises(ValueError, match="Inter-spike intervals must be positive"):
            InterSpikeIntervalDistributionSpikeStimulus._generate_spike_train_from_distribution(
                mock_dist,
                duration=10.0,
            )


class TestInterSpikeIntervalDistributionSpikeStimulus:
    def test_generated_spike_file_has_correct_structure(self, tmp_path, monkeypatch):
        neuron_set = IDNeuronSet(neuron_ids=NamedTuple(name="test", elements=[0, 1, 2]))
        distribution = FloatConstantDistribution(value=10.0)
        timestamps = SingleTimestamp(start_time=0.0)
        stimulus = _make_isi_distribution_stimulus(
            duration=25.0,
            resample_each_repetition=False,
        )

        _patch_distribution_ref(monkeypatch, stimulus, distribution)
        _patch_source_neuron_set_ref(monkeypatch, stimulus, neuron_set)
        _patch_timestamps_ref(monkeypatch, stimulus, timestamps)
        _patch_neuron_set_methods(monkeypatch, neuron_set, neuron_ids=[0, 1, 2])
        _patch_resolved_timestamps(monkeypatch, [5.0, 45.0])

        stimulus.generate_spikes(
            circuit=MagicMock(),
            spike_file_directory=tmp_path,
            source_neuron_set=neuron_set,
        )

        spike_file = tmp_path / f"{stimulus.block_name}_spikes.h5"
        assert spike_file.exists()

        with h5py.File(spike_file, "r") as f:
            assert "/spikes/test_pop/timestamps" in f
            assert "/spikes/test_pop/node_ids" in f
            assert f["/spikes/test_pop/timestamps"].attrs["units"] == "ms"
            actual = sorted(f["/spikes/test_pop/timestamps"][:].tolist())

        expected = sorted([15.0, 25.0, 55.0, 65.0] * 3)
        assert actual == expected

    def test_resample_each_repetition_false_reuses_relative_pattern(
        self,
        tmp_path,
        monkeypatch,
    ):
        neuron_set = IDNeuronSet(neuron_ids=NamedTuple(name="test", elements=[0, 1, 2]))
        distribution = FloatConstantDistribution(value=10.0)
        timestamps = SingleTimestamp(start_time=0.0)
        stimulus = _make_isi_distribution_stimulus(
            duration=25.0,
            resample_each_repetition=False,
        )

        _patch_distribution_ref(monkeypatch, stimulus, distribution)
        _patch_source_neuron_set_ref(monkeypatch, stimulus, neuron_set)
        _patch_timestamps_ref(monkeypatch, stimulus, timestamps)
        _patch_neuron_set_methods(monkeypatch, neuron_set, neuron_ids=[0, 1, 2])
        _patch_resolved_timestamps(monkeypatch, [0.0, 50.0])

        stimulus.generate_spikes(
            circuit=MagicMock(),
            spike_file_directory=tmp_path,
            source_neuron_set=neuron_set,
        )

        spike_file = tmp_path / f"{stimulus.block_name}_spikes.h5"
        with h5py.File(spike_file, "r") as f:
            timestamps_out = sorted(f["/spikes/test_pop/timestamps"][:].tolist())

        first_rep = [t for t in timestamps_out if t < 25.0]
        second_rep = [t - 50.0 for t in timestamps_out if 50.0 <= t < 75.0]
        assert first_rep == second_rep

    def test_resample_each_repetition_true_regenerates_pattern(
        self,
        tmp_path,
        monkeypatch,
    ):
        neuron_set = IDNeuronSet(neuron_ids=NamedTuple(name="test", elements=[0, 1, 2]))
        distribution = ExponentialDistribution(scale=5.0, random_seed=42)
        timestamps = SingleTimestamp(start_time=0.0)
        stimulus = _make_isi_distribution_stimulus(
            duration=25.0,
            resample_each_repetition=True,
        )

        _patch_distribution_ref(monkeypatch, stimulus, distribution)
        _patch_source_neuron_set_ref(monkeypatch, stimulus, neuron_set)
        _patch_timestamps_ref(monkeypatch, stimulus, timestamps)
        _patch_neuron_set_methods(monkeypatch, neuron_set, neuron_ids=[0, 1, 2])
        _patch_resolved_timestamps(monkeypatch, [0.0, 50.0])

        stimulus.generate_spikes(
            circuit=MagicMock(),
            spike_file_directory=tmp_path,
            source_neuron_set=neuron_set,
        )

        spike_file = tmp_path / f"{stimulus.block_name}_spikes.h5"
        with h5py.File(spike_file, "r") as f:
            timestamps_out = f["/spikes/test_pop/timestamps"][:].tolist()

        first_rep = sorted(t for t in timestamps_out if t < 25.0)
        second_rep = sorted(t - 50.0 for t in timestamps_out if 50.0 <= t < 75.0)
        assert first_rep != second_rep

    def test_default_distribution_is_exponential_isi(self, monkeypatch):
        stimulus = _make_isi_distribution_stimulus()
        stimulus.distribution = None

        mock_generate = MagicMock(return_value=[10.0])
        monkeypatch.setattr(
            InterSpikeIntervalDistributionSpikeStimulus,
            "_generate_spike_train_from_distribution",
            mock_generate,
        )

        _patch_resolved_timestamps(monkeypatch, [0.0])

        stimulus.generate_spikes_by_gid([0])

        distribution = mock_generate.call_args.args[0]
        assert isinstance(distribution, ExponentialDistribution)
        assert distribution.scale == 50.0  # ruff: ignore[float-equality-comparison]

    @pytest.mark.parametrize("resample_each_repetition", [False, True])
    def test_timestamp_offset_is_applied_once(self, monkeypatch, resample_each_repetition):
        """Spikes land at timestamp + offset + relative spike time, for every repetition."""
        stimulus = _make_isi_distribution_stimulus(
            duration=25.0, resample_each_repetition=resample_each_repetition
        )
        stimulus.timestamp_offset = 10.0
        _patch_distribution_ref(monkeypatch, stimulus, FloatConstantDistribution(value=20.0))
        _patch_timestamps_ref(
            monkeypatch,
            stimulus,
            RegularTimestamps(start_time=100.0, interval=50.0, number_of_repetitions=2),
        )

        spikes_by_gid = stimulus.generate_spikes_by_gid([0])

        # A constant 20 ms interval gives one spike at 20 ms within the 25 ms duration
        assert sorted(spikes_by_gid[0]) == [130.0, 180.0]


class TestSpikeStimulusIndexingConvention:
    def test_node_ids_follow_current_indexing_convention(self, tmp_path, monkeypatch):
        neuron_set = IDNeuronSet(neuron_ids=NamedTuple(name="test", elements=[5, 10, 15]))
        distribution = FloatConstantDistribution(value=10.0)
        timestamps = SingleTimestamp(start_time=0.0)
        stimulus = _make_isi_distribution_stimulus()

        _patch_distribution_ref(monkeypatch, stimulus, distribution)
        _patch_source_neuron_set_ref(monkeypatch, stimulus, neuron_set)
        _patch_timestamps_ref(monkeypatch, stimulus, timestamps)
        _patch_neuron_set_methods(monkeypatch, neuron_set, neuron_ids=[5, 10, 15])
        _patch_resolved_timestamps(monkeypatch, [0.0])

        stimulus.generate_spikes(
            circuit=MagicMock(),
            spike_file_directory=tmp_path,
            source_neuron_set=neuron_set,
        )

        spike_file = tmp_path / f"{stimulus.block_name}_spikes.h5"
        with h5py.File(spike_file, "r") as f:
            node_ids = sorted(set(f["/spikes/test_pop/node_ids"][:].tolist()))

        assert node_ids == [5, 10, 15]
