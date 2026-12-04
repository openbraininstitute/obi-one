from collections import defaultdict
from typing import ClassVar

from obi_one.scientific.blocks.stimuli.spike.base import SpikeStimulus


class FullySynchronousSpikeStimulus(SpikeStimulus):
    """Spikes sent at the same time from all neurons in the source neuron set to the neurons \
    they connect to in the target neuron set. With repeated timestamps (such as Regular \
    Timestamps), keep the stimulus duration short enough that repetitions do not overlap.
    """

    title: ClassVar[str] = "Fully synchronous spikes"

    def generate_spikes_by_gid(self, source_gids: list[int]) -> dict[int, list[float]]:
        spike_times = self._offset_timestamps()
        spikes_by_gid: dict[int, list[float]] = defaultdict(list)
        for gid in source_gids:
            spikes_by_gid[gid] = list(spike_times)
        return spikes_by_gid
