from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Annotated, Any, ClassVar, cast

from pydantic import (
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PrivateAttr,
    model_validator,
)

from obi_one.core.block import Block
from obi_one.core.block_subunit.complex_variable_holder import DurationVoltageCombination
from obi_one.core.exception import ConfigValidationError
from obi_one.core.parametric_multi_values import FloatRange
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.blocks.timestamps.single import SingleTimestamp
from obi_one.scientific.library.constants import (
    DEFAULT_PULSE_STIMULUS_LENGTH_MILLISECONDS,
    DEFAULT_SIMULATION_LENGTH_MILLISECONDS,
    DEFAULT_STIMULUS_LENGTH_MILLISECONDS,
    MIN_NON_NEGATIVE_FLOAT_VALUE,
    MIN_TIMESTEP_MILLISECONDS,
    SIMULATION_TIMESTEP_MILLISECONDS,
    nyquist_frequency_hz,
)
from obi_one.scientific.unions_and_references.combined_neuron_sets import (
    NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
    NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION,
    resolve_neuron_set_ref_to_node_set,
)
from obi_one.scientific.unions_and_references.morphology_locations import (
    MorphologyLocationsReference,
)
from obi_one.scientific.unions_and_references.timestamps import (
    TimestampsReference,
    resolve_timestamps_ref_to_timestamps_block,
)

# Could be in Stimulus class rather than repeated in SomaticStimulus and SpikeStimulus
# But for now this keeps it below the other Block references in get_populationthe GUI
# Eventually we can make the GUI always show the Block references at the top
_TIMESTAMPS_OFFSET_FIELD = Field(
    default=0.0,
    title="Timestamp offset",
    description="The offset of the stimulus relative to each timestamp in milliseconds (ms).",
    json_schema_extra={
        SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
        SchemaKey.UNITS: Units.MILLISECONDS,
    },
)


class StimulusGroup(StrEnum):
    """Headings the stimulus types are listed under when one is added."""

    ABSOLUTE_CURRENT_CLAMP = "Current clamp (absolute)"
    THRESHOLD_CURRENT_CLAMP = "Current clamp (% of threshold current)"
    HOLDING_CURRENT_CLAMP = "Current clamp (holding current)"
    ABSOLUTE_CONDUCTANCE_CLAMP = "Conductance clamp (absolute)"
    INPUT_CONDUCTANCE_CLAMP = "Conductance clamp (% of input conductance)"
    SPIKE_REPLAY = "Spike replay"


class BaseStimulus(Block, ABC):
    _default_node_set: str = PrivateAttr(default="All")
    _default_timestamps: TimestampsReference = PrivateAttr(default=SingleTimestamp(start_time=0.0))  # ty:ignore[invalid-assignment]
    _simulation_timestep: PositiveFloat = PrivateAttr(default=SIMULATION_TIMESTEP_MILLISECONDS)

    @abstractmethod
    def _generate_config(self) -> dict:
        pass


class StimulusWithTimestamps(BaseStimulus):
    timestamps: TimestampsReference | None = Field(
        default=None,
        title="Timestamps",
        description="Timestamps at which the stimulus is applied.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [TimestampsReference.__name__],
        },
    )

    timestamp_offset: float | list[float] = _TIMESTAMPS_OFFSET_FIELD

    def _offset_timestamps(self) -> list[float]:
        timestamps_block = resolve_timestamps_ref_to_timestamps_block(
            self.timestamps,
            self._default_timestamps,  # ty:ignore[invalid-argument-type]
        )

        offset_timestamps = [
            offset_timestamp
            for _, offset_timestamp in timestamps_block.enumerate_non_negative_offset_timestamps(
                self.timestamp_offset  # ty:ignore[invalid-argument-type]
            )
        ]

        return offset_timestamps

    def _generate_config(self) -> dict:
        sonata_config = {}

        for (
            t_ind,
            offset_timestamp,
        ) in enumerate(self._offset_timestamps()):
            sonata_config[self.block_name + "_" + str(t_ind)] = (
                self._single_timestamp_stimulus_config(offset_timestamp)  # ty:ignore[unresolved-attribute]
            )
        return sonata_config


class StimulusWithDuration(BaseStimulus):
    duration: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=DEFAULT_STIMULUS_LENGTH_MILLISECONDS,
        title="Duration",
        description="Time duration in milliseconds for how long input is activated.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )


class ContinuousStimulusWithoutTimestamps(BaseStimulus):
    neuron_set: NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION | MorphologyLocationsReference | None = (
        Field(
            default=None,
            title="Target",
            description=(
                "Neuron set or morphology-location rule to which the stimulus is applied."
            ),
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
                SchemaKey.REFERENCE_TYPES: [
                    *NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
                    MorphologyLocationsReference.__name__,
                ],
                SchemaKey.PARAMETER_ORDER_PRIORITY: 100,
            },
        )
    )

    _materialized_compartment_set_name: str | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def infer_morphology_locations_target_reference_type(cls, data: Any) -> Any:
        """Keep frontend references unambiguous when Target points at morphology locations."""
        if not isinstance(data, dict):
            return data

        target = data.get("neuron_set")
        if (
            isinstance(target, dict)
            and "type" not in target
            and target.get("block_dict_name") == "morphology_locations"
        ):
            data = data.copy()
            data["neuron_set"] = {
                **target,
                "type": MorphologyLocationsReference.__name__,
            }

        return data

    def set_materialized_compartment_set_target(self, name: str) -> None:
        self._materialized_compartment_set_name = name

    def _target_entry(self) -> dict[str, Any]:
        if self._materialized_compartment_set_name is not None:
            return {"compartment_set": self._materialized_compartment_set_name}

        neuron_set = cast("NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION | None", self.neuron_set)
        return {
            "node_set": resolve_neuron_set_ref_to_node_set(
                neuron_set,
                self._default_node_set,
            )
        }

    _represents_physical_electrode: bool = PrivateAttr(default=False)
    """Default is False. If True, the signal will be implemented \
    using a NEURON IClamp mechanism. The IClamp produce an \
    electrode current which is not included in the calculation of \
    extracellular signals, so this option should be used to \
    represent a physical electrode. If the noise signal represents \
    synaptic input, represents_physical_electrode should be set to \
    False, in which case the signal will be implemented using a \
    MembraneCurrentSource mechanism, which is identical to IClamp, \
    but produce a membrane current, which is included in the \
    calculation of the extracellular signal."""

    def config(
        self,
        default_node_set: str = "All",
        default_timestamps: TimestampsReference | None = None,
        simulation_timestep: PositiveFloat | None = None,
    ) -> dict:
        self._default_node_set = default_node_set
        if default_timestamps is None:
            self._default_timestamps = SingleTimestamp(start_time=0.0)  # ty:ignore[invalid-assignment]
        else:
            self._default_timestamps = default_timestamps
        if simulation_timestep is not None:
            self._simulation_timestep = simulation_timestep

        return self._generate_config()


class ContinuousStimulus(
    ContinuousStimulusWithoutTimestamps, StimulusWithTimestamps, StimulusWithDuration
):
    pass


class ConstantCurrentClampSomaticStimulus(ContinuousStimulus):
    """A constant current injection at a fixed absolute amplitude."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.ABSOLUTE_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Constant current clamp (absolute)"

    _module: str = "linear"
    _input_type: str = "current_clamp"

    amplitude: float | list[float] | FloatRange = Field(
        default=0.1,
        description="The injected current. Given in nanoamps.",
        title="Amplitude",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "amp_start": self.amplitude,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class RelativeConstantCurrentClampSomaticStimulus(ContinuousStimulus):
    """A constant current injection at a percentage of each cell's threshold current."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.THRESHOLD_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Constant current clamp (relative)"

    _module: str = "relative_linear"
    _input_type: str = "current_clamp"

    percentage_of_threshold_current: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=10.0,
        title="Percentage of threshold current",
        description="The percentage of a cell's threshold current to inject when the stimulus \
                    activates.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.PERCENT,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "percent_start": self.percentage_of_threshold_current,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class LinearCurrentClampSomaticStimulus(ContinuousStimulus):
    """A current injection which changes linearly in absolute ampltude over time."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.ABSOLUTE_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Linear current clamp (absolute)"

    _module: str = "linear"
    _input_type: str = "current_clamp"

    amplitude_start: float | list[float] = Field(
        default=0.1,
        title="Start amplitude",
        description="The amount of current initially injected when the stimulus activates. "
        "Given in nanoamps.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )
    amplitude_end: float | list[float] = Field(
        default=0.2,
        title="End amplitude",
        description="If given, current is interpolated such that current reaches this value when "
        "the stimulus concludes. Otherwise, current stays at 'Start Amplitude'. Given in nanoamps.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "amp_start": self.amplitude_start,
            "amp_end": self.amplitude_end,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class RelativeLinearCurrentClampSomaticStimulus(ContinuousStimulus):
    """A current injection which changes linearly over time as a percentage of each cell's \
    threshold current.
    """

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.THRESHOLD_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Linear current clamp (relative)"

    _module: str = "relative_linear"
    _input_type: str = "current_clamp"

    percentage_of_threshold_current_start: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=10.0,
        description="The percentage of a cell's threshold current to inject "
        "when the stimulus activates.",
        title="Percentage of threshold current (start)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.PERCENT,
        },
    )
    percentage_of_threshold_current_end: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=100.0,
        description="If given, the percentage of a cell's threshold current is interpolated such "
        "that the percentage reaches this value when the stimulus concludes.",
        title="Percentage of threshold current (end)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.PERCENT,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "percent_start": self.percentage_of_threshold_current_start,
            "percent_end": self.percentage_of_threshold_current_end,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class NormallyDistributedCurrentClampSomaticStimulus(ContinuousStimulus):
    """Normally distributed current injection with a mean absolute amplitude."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.ABSOLUTE_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Normally distributed current clamp (absolute)"

    _module: str = "noise"
    _input_type: str = "current_clamp"

    mean_amplitude: float | list[float] = Field(
        default=0.01,
        description="The mean value of current to inject. Given in nanoamps (nA).",
        title="Mean amplitude",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )
    variance: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=0.01,
        description="The variance around the mean of current to inject using a \
                    normal distribution.",
        title="Variance",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS_SQUARED,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "mean": self.mean_amplitude,
            "variance": self.variance,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class RelativeNormallyDistributedCurrentClampSomaticStimulus(ContinuousStimulus):
    """Normally distributed current injection around a mean percentage of each cell's \
    threshold current.
    """

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.THRESHOLD_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Normally distributed current clamp (relative)"

    _module: str = "noise"
    _input_type: str = "current_clamp"

    mean_percentage_of_threshold_current: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=0.01,
        description="The mean value of current to inject as a percentage of a cell's \
                    threshold current.",
        title="Percentage of threshold current (mean)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.PERCENT,
        },
    )
    variance: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=0.01,
        description="The variance around the mean of current to inject using a \
                    normal distribution.",
        title="Variance",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS_SQUARED,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "mean_percent": self.mean_percentage_of_threshold_current,
            "variance": self.variance,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class MultiPulseCurrentClampSomaticStimulus(ContinuousStimulus):
    """A series of current pulses injected at a fixed frequency, each with a fixed absolute \
    amplitude and temporal width.
    """

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.ABSOLUTE_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Multi pulse current clamp (absolute)"

    _module: str = "pulse"
    _input_type: str = "current_clamp"

    amplitude: float | list[float] = Field(
        default=0.1,
        description="The amount of current initially injected when each pulse activates. "
        "Given in nanoamps (nA).",
        title="Amplitude",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )
    width: (
        Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]
        | list[Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]]
    ) = Field(
        default=DEFAULT_PULSE_STIMULUS_LENGTH_MILLISECONDS,
        description="The length of time each pulse lasts. Given in milliseconds (ms).",
        title="Pulse width",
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
        description="The frequency of pulse trains. Given in Hertz (Hz).",
        title="Pulse frequency",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.HERTZ,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "amp_start": self.amplitude,
            "width": self.width,
            "frequency": self.frequency,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


# The docstring is the block's description in the UI, so it stays user-facing and matches
# SinusoidalCurrentClampSomaticStimulus's. Why this variant exists: Brian2 plays the signal
# through a TimedArray clocked by the integration timestep and rejects any other interval, so
# the signal is sampled at the simulation timestep rather than at a Timestep of its own.
class SimulationDtSinusoidalCurrentClampSomaticStimulus(ContinuousStimulus):
    """A sinusoidal current injection with a fixed frequency and maximum absolute amplitude."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.ABSOLUTE_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Sinusoidal current clamp (absolute)"

    _module: str = "sinusoidal"
    _input_type: str = "current_clamp"

    maximum_amplitude: float | list[float] = Field(
        default=0.1,
        description="The maximum (and starting) amplitude of the sinusoid. Given in nanoamps (nA).",
        title="Maximum amplitude",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )
    frequency: (
        Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]
        | list[Annotated[NonNegativeFloat, Field(ge=MIN_NON_NEGATIVE_FLOAT_VALUE)]]
    ) = Field(
        default=1.0,
        description="The frequency of the waveform. Given in Hertz (Hz).",
        title="Frequency",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.HERTZ,
        },
    )

    @property
    def signal_timestep(self) -> PositiveFloat:
        """Timestep at which the sinusoid is sampled, in milliseconds (ms)."""
        return self._simulation_timestep

    def _check_frequency_against_timestep(self) -> None:
        """Reject a frequency the signal timestep is too coarse to represent.

        The bound cannot be a field constraint, because the timestep is not a property of the
        block: this class takes it from the simulation, and
        :class:`SinusoidalCurrentClampSomaticStimulus` from a parameter of its own. So it is
        checked here, once the timestep that will actually be used is known.
        """
        timestep = self.signal_timestep
        maximum_frequency = nyquist_frequency_hz(timestep)
        if self.frequency >= maximum_frequency:  # ty:ignore[unsupported-operator]
            msg = (
                f"Stimulus '{self.block_name}': a frequency of {self.frequency} Hz cannot be "
                f"represented at a timestep of {timestep} ms, which can only carry frequencies "
                f"below {maximum_frequency} Hz. Lower the frequency, or shorten the timestep."
            )
            raise ConfigValidationError(msg)

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        self._check_frequency_against_timestep()
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "amp_start": self.maximum_amplitude,
            "frequency": self.frequency,
            "dt": self.signal_timestep,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class SinusoidalCurrentClampSomaticStimulus(SimulationDtSinusoidalCurrentClampSomaticStimulus):
    """A sinusoidal current injection with a fixed frequency and maximum absolute amplitude."""

    title: ClassVar[str] = "Sinusoidal current clamp (absolute)"

    dt: (
        Annotated[NonNegativeFloat, Field(ge=MIN_TIMESTEP_MILLISECONDS)]
        | list[Annotated[NonNegativeFloat, Field(ge=MIN_TIMESTEP_MILLISECONDS)]]
    ) = Field(
        default=0.025,
        description="Timestep of generated signal in milliseconds (ms).",
        title="Timestep",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    @property
    def signal_timestep(self) -> PositiveFloat:
        """Timestep at which the sinusoid is sampled, in milliseconds (ms)."""
        return self.dt  # ty:ignore[invalid-return-type]


class SubthresholdCurrentClampSomaticStimulus(ContinuousStimulus):
    """A subthreshold current injection at a percentage below each cell's threshold current."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.THRESHOLD_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Subthreshold current clamp (relative)"

    _module: str = "subthreshold"
    _input_type: str = "current_clamp"

    percentage_below_threshold: float | list[float] = Field(
        default=0.1,
        description="A percentage adjusted from 100 of a cell's threshold current. \
                        E.g. 20 will apply 80\\% of the threshold current. Using a negative \
                            value will give more than 100. E.g. -20 will inject 120\\% of the \
                                threshold current.",
        title="Percentage below threshold",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.PERCENT,
        },
    )

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "percent_less": self.percentage_below_threshold,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class HyperpolarizingCurrentClampSomaticStimulus(ContinuousStimulus):
    """A hyperpolarizing current injection that brings each cell to its base membrane voltage, \
    using the holding current pre-defined for each cell.
    """

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: StimulusGroup.HOLDING_CURRENT_CLAMP,
    }

    title: ClassVar[str] = "Hyperpolarizing current clamp"

    _module: str = "hyperpolarizing"
    _input_type: str = "current_clamp"

    def _single_timestamp_stimulus_config(self, offset_timestamp: NonNegativeFloat) -> dict:
        stim_dict = {
            "delay": offset_timestamp,
            "duration": self.duration,
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return stim_dict


class SEClampSomaticStimulus(ContinuousStimulusWithoutTimestamps):
    """A voltage clamp injection with three levels at different voltages, at most one SEClamp \
    stimulus per location.
    """

    title: ClassVar[str] = "Single electrode voltage clamp 3 levels somatic stimulus"

    _module: str = "seclamp"
    _input_type: str = "voltage_clamp"

    level1_duration: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=DEFAULT_SIMULATION_LENGTH_MILLISECONDS / 4,
        title="Level 1 duration",
        description="Duration 1 of SEClamp stimulus (in ms)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    level1_voltage: float | list[float] = Field(
        default=-80.0,
        title="Level 1 voltage",
        description="Amplitude 1 of SEClamp stimulus (in mV)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLIVOLTS,
        },
    )

    level2_duration: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=DEFAULT_SIMULATION_LENGTH_MILLISECONDS / 2,
        title="Level 2 duration",
        description="Duration 2 of SEClamp stimulus (in ms)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    level2_voltage: float | list[float] = Field(
        default=0.0,
        title="Level 2 voltage",
        description="Amplitude 2 of SEClamp stimulus (in mV)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLIVOLTS,
        },
    )

    level3_duration: NonNegativeFloat | list[NonNegativeFloat] = Field(
        default=DEFAULT_SIMULATION_LENGTH_MILLISECONDS / 4,
        title="Level 3 duration",
        description="Duration 3 of SEClamp stimulus (in ms)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    level3_voltage: float | list[float] = Field(
        default=-80.0,
        title="Level 3 voltage",
        description="Amplitude 3 of  SEClamp stimulus (in mV)",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLIVOLTS,
        },
    )

    def _generate_config(self) -> dict:
        sonata_config = {}
        sonata_config[self.block_name] = {
            # cannot have any delay with SEClamp, so timestamps are used in duration_levels
            "delay": 0,
            "duration": self.level1_duration + self.level2_duration + self.level3_duration,  # ty:ignore[unsupported-operator]
            "voltage": self.level1_voltage,
            "duration_levels": [0, self.level1_duration, self.level2_duration],
            "voltage_levels": [self.level1_voltage, self.level2_voltage, self.level3_voltage],
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return sonata_config


class MultiLevelSEClampSomaticStimulus(ContinuousStimulusWithoutTimestamps):
    """A voltage clamp injection with multiple levels at different voltages, at most one SEClamp \
    stimulus per location.
    """

    title: ClassVar[str] = "Single electrode voltage clamp multiple levels somatic stimulus"

    _module: str = "seclamp"
    _input_type: str = "voltage_clamp"

    duration_voltage: list[DurationVoltageCombination] = Field(
        min_length=1,
        title="Voltage levels and durations",
        description="A list of duration and voltage combinations for the SEClamp stimulus. "
        "The first duration starts at time 0, "
        "and each subsequent duration starts when the previous one ends.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.VOLTAGE_DURATION,
        },
    )

    def _generate_config(self) -> dict:
        sonata_config = {}
        sonata_config[self.block_name] = {
            # cannot have any delay with SEClamp, so timestamps are used in duration_levels
            "delay": 0,
            "duration": sum(combination.duration for combination in self.duration_voltage),  # ty:ignore[no-matching-overload]
            "voltage": self.duration_voltage[0].voltage,
            # converts durations into starting times for each level,
            # with the first level starting at time 0
            "duration_levels": [0]
            + [combination.duration for combination in self.duration_voltage[:-1]],
            "voltage_levels": [combination.voltage for combination in self.duration_voltage],
            **self._target_entry(),
            "module": self._module,
            "input_type": self._input_type,
            "represents_physical_electrode": self._represents_physical_electrode,
        }
        return sonata_config
