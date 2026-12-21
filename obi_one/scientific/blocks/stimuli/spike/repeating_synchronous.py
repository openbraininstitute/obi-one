import abc
import itertools
from typing import Annotated, ClassVar

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat

from obi_one.core.exception import ConfigValidationError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.blocks.stimuli.spike.base import SpikeStimulus
from obi_one.scientific.library.constants import (
    MAX_REPEATING_SYNCHRONOUS_SPIKE_LIMIT,
    MIN_NON_NEGATIVE_FLOAT_VALUE,
)

MILLISECONDS_PER_SECOND = 1000.0


class RepeatingSynchronousSpikeStimulus(SpikeStimulus, abc.ABC):
    """All source neurons spike together a set number of times, at regular intervals."""

    number_of_repetitions: NonNegativeInt | list[NonNegativeInt] = Field(
        default=5,
        title="Repetitions",
        description="Number of times the source neurons spike together, from each timestamp.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.INT_PARAMETER_SWEEP,
        },
    )

    @abc.abstractmethod
    def inter_spike_interval_ms(self) -> float:
        """Time between two synchronous spikes, in milliseconds."""

    def generate_spikes_by_gid(self, source_gids: list[int]) -> dict[int, list[float]]:
        interval = self.inter_spike_interval_ms()
        repetitions = self.number_of_repetitions
        start_times = self._offset_timestamps()

        n_spikes = repetitions * len(start_times) * len(source_gids)
        if n_spikes > MAX_REPEATING_SYNCHRONOUS_SPIKE_LIMIT:  # ty:ignore[unsupported-operator]
            msg = (
                "Repeated synchronous spikes exceed the maximum of "
                f"{MAX_REPEATING_SYNCHRONOUS_SPIKE_LIMIT}!"
            )
            raise ConfigValidationError(msg)

        train_length = (repetitions - 1) * interval  # ty:ignore[unsupported-operator]
        sorted_starts = sorted(start_times)
        if repetitions and any(
            later - earlier <= train_length for earlier, later in itertools.pairwise(sorted_starts)
        ):
            msg = (
                f"Repeated synchronous spikes from one timestamp last {train_length} ms and reach"
                " the next timestamp: space the timestamps further apart or send fewer repetitions."
            )
            raise ConfigValidationError(msg)

        spike_times = [
            start + index * interval
            for start in start_times
            for index in range(repetitions)  # ty:ignore[invalid-argument-type]
        ]
        return {gid: list(spike_times) for gid in source_gids}


class FrequencyRepeatingSynchronousSpikeStimulus(RepeatingSynchronousSpikeStimulus):
    """All source neurons spike together a set number of times, at a fixed frequency."""

    title: ClassVar[str] = "Repeated synchronous spikes (frequency)"

    frequency: (
        Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]
        | list[Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]]
    ) = Field(
        default=10.0,
        title="Frequency",
        description="Frequency (Hz) at which the source neurons spike together.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.HERTZ,
        },
    )

    def inter_spike_interval_ms(self) -> float:
        """Time between two synchronous spikes, in milliseconds."""
        return MILLISECONDS_PER_SECOND / self.frequency  # ty:ignore[unsupported-operator]


class IntervalRepeatingSynchronousSpikeStimulus(RepeatingSynchronousSpikeStimulus):
    """All source neurons spike together a set number of times, at a fixed interval."""

    title: ClassVar[str] = "Repeated synchronous spikes (inter-spike interval)"

    inter_spike_interval: PositiveFloat | list[PositiveFloat] = Field(
        default=100.0,
        title="Inter-spike interval",
        description="Time in milliseconds between two spikes the source neurons send together.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    def inter_spike_interval_ms(self) -> float:
        """Time between two synchronous spikes, in milliseconds."""
        return self.inter_spike_interval  # ty:ignore[invalid-return-type]
