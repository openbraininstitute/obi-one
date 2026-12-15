from collections.abc import Iterator
from typing import Annotated, ClassVar

import numpy as np
from pydantic import Field, NonNegativeFloat

from obi_one.core.exception import ConfigValidationError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.blocks.stimuli.spike.base import ChunkedSpikeStimulus
from obi_one.scientific.library.constants import (
    DEFAULT_STIMULUS_LENGTH_MILLISECONDS,
    MAX_POISSON_SPIKE_LIMIT,
    MAX_SIMULATION_LENGTH_MILLISECONDS,
    MIN_NON_NEGATIVE_FLOAT_VALUE,
)
from obi_one.scientific.library.spike_trains import poisson_spike_chunks


class PoissonSpikeStimulus(ChunkedSpikeStimulus):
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

    def expected_number_of_spikes(self, n_sources: int) -> float:
        return (
            self.duration
            * 1e-3  # ty:ignore[unsupported-operator]
            * n_sources
            * self.frequency
            * len(self._offset_timestamps())
        )

    def spike_chunks(self, n_sources: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        if self.expected_number_of_spikes(n_sources) > MAX_POISSON_SPIKE_LIMIT:
            msg = (
                f"Poisson input exceeds maximum allowed number of spikes "
                f"({MAX_POISSON_SPIKE_LIMIT})!"
            )
            raise ConfigValidationError(msg)

        return poisson_spike_chunks(
            np.random.default_rng(self.random_seed),
            n_sources,
            rate_hz=self.frequency,  # ty:ignore[invalid-argument-type]
            window_starts=self._offset_timestamps(),
            duration=self.duration,  # ty:ignore[invalid-argument-type]
        )
