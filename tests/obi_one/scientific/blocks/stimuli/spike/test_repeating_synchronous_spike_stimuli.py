import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.scientific.blocks.stimuli.spike.repeating_synchronous import (
    FrequencyRepeatingSynchronousSpikeStimulus,
    IntervalRepeatingSynchronousSpikeStimulus,
)
from obi_one.scientific.blocks.timestamps.regular import RegularTimestamps
from obi_one.scientific.unions_and_references.timestamps import TimestampsReference


def _timestamps(start_time, number_of_repetitions, interval):
    ref = TimestampsReference(block_name="test")
    ref.block = RegularTimestamps(
        start_time=start_time, number_of_repetitions=number_of_repetitions, interval=interval
    )
    return ref


class TestFrequencyRepeatingSynchronousSpikeStimulus:
    def test_all_gids_spike_together_at_the_frequency(self):
        stim = FrequencyRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(100.0, 1, 1000.0), frequency=20.0, number_of_repetitions=4
        )
        result = stim.generate_spikes_by_gid([0, 1])
        expected = [100.0, 150.0, 200.0, 250.0]
        assert result[0] == pytest.approx(expected)
        assert result[1] == pytest.approx(expected)

    def test_repeats_from_each_timestamp_with_offset(self):
        stim = FrequencyRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 2, 1000.0),
            timestamp_offset=10.0,
            frequency=100.0,
            number_of_repetitions=3,
        )
        result = stim.generate_spikes_by_gid([3])
        assert result[3] == pytest.approx([10.0, 20.0, 30.0, 1010.0, 1020.0, 1030.0])


class TestIntervalRepeatingSynchronousSpikeStimulus:
    def test_spikes_every_interval_for_each_repetition(self):
        stim = IntervalRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 1, 1000.0),
            inter_spike_interval=30.0,
            number_of_repetitions=3,
        )
        assert stim.generate_spikes_by_gid([0])[0] == pytest.approx([0.0, 30.0, 60.0])

    def test_zero_repetitions_send_no_spikes(self):
        stim = IntervalRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 1, 1000.0),
            inter_spike_interval=30.0,
            number_of_repetitions=0,
        )
        assert stim.generate_spikes_by_gid([0])[0] == []

    def test_too_many_spikes_raises(self):
        stim = IntervalRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 1, 1000.0),
            inter_spike_interval=1.0,
            number_of_repetitions=600_000,
        )
        with pytest.raises(ConfigValidationError, match="maximum"):
            stim.generate_spikes_by_gid(list(range(10)))

    def test_interval_must_be_positive(self):
        with pytest.raises(ValueError, match="greater than 0"):
            IntervalRepeatingSynchronousSpikeStimulus(inter_spike_interval=0.0)


class TestRepeatedTrainsOverlap:
    def test_rejects_trains_reaching_the_next_timestamp(self):
        stim = IntervalRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 3, 100.0),
            inter_spike_interval=100.0,
            number_of_repetitions=2,
        )
        with pytest.raises(ConfigValidationError, match="reach the next timestamp"):
            stim.generate_spikes_by_gid([0])

    def test_accepts_trains_ending_before_the_next_timestamp(self):
        stim = IntervalRepeatingSynchronousSpikeStimulus(
            timestamps=_timestamps(0.0, 2, 100.0),
            inter_spike_interval=30.0,
            number_of_repetitions=3,
        )
        assert stim.generate_spikes_by_gid([0])[0] == pytest.approx([0, 30, 60, 100, 130, 160])
