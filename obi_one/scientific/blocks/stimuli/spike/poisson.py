from collections import defaultdict
from typing import Annotated, ClassVar

import numpy as np
from pydantic import Field, NonNegativeFloat

from obi_one.core.exception import ConfigValidationError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.blocks.stimuli.spike.base import SpikeStimulus
from obi_one.scientific.library.constants import (
    DEFAULT_STIMULUS_LENGTH_MILLISECONDS,
    MAX_POISSON_SPIKE_LIMIT,
    MAX_SIMULATION_LENGTH_MILLISECONDS,
    MIN_NON_NEGATIVE_FLOAT_VALUE,
)
from obi_one.scientific.library.spike_trains import add_spike_trains, draw_poisson_spike_trains


class PoissonSpikeStimulus(SpikeStimulus):
    """Spike times drawn from a Poisson process with a given frequency.

    Sent from all neurons in the source neuron set to efferently connected

    When using repeated resolved_timestamps (i.e. Regular Timestamps), stimulus durations
    should be small enough such that stimulus periods do not overlap across
    repetitions of the same stimulus.
    """

    title: ClassVar[str] = "Poisson spikes (efferent)"

    duration: (
        Annotated[NonNegativeFloat, Field(le=MAX_SIMULATION_LENGTH_MILLISECONDS)]
        | list[Annotated[NonNegativeFloat, Field(le=MAX_SIMULATION_LENGTH_MILLISECONDS)]]
    ) = Field(
        default=DEFAULT_STIMULUS_LENGTH_MILLISECONDS,
        title="Duration",
        description="Time duration in milliseconds for how long input is activated.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )
    frequency: (
        Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]
        | list[Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]]
    ) = Field(
        default=1.0,
        title="Frequency",
        description="Mean frequency (Hz) of the Poisson input.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.HERTZ,
        },
    )
    random_seed: int | list[int] = Field(
        default=0,
        title="Random seed",
        description="Seed for the random number generator to ensure "
        "reproducibility of the spike generation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.INT_PARAMETER_SWEEP,
        },
    )

    def generate_spikes_by_gid(self, source_gids: list[int]) -> dict[int, list[float]]:
        rng = np.random.default_rng(self.random_seed)

        if (
            self.duration
            * 1e-3  # ty:ignore[unsupported-operator]
            * len(source_gids)
            * self.frequency
            * len(self._offset_timestamps())
            > MAX_POISSON_SPIKE_LIMIT
        ):
            msg = (
                f"Poisson input exceeds maximum allowed nunmber of spikes "
                f"({MAX_POISSON_SPIKE_LIMIT})!"
            )
            raise ConfigValidationError(msg)

        spikes_by_gid: dict[int, list[float]] = defaultdict(list)
        for start_time in self._offset_timestamps():
            times, train_ids = draw_poisson_spike_trains(
                rng,
                n_trains=len(source_gids),
                rate_hz=self.frequency,  # ty:ignore[invalid-argument-type]
                start_time=start_time,
                duration=self.duration,  # ty:ignore[invalid-argument-type]
            )
            add_spike_trains(spikes_by_gid, source_gids, times, train_ids)
        return spikes_by_gid
