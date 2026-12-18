"""Plain-text descriptions of the protocol each MEModel validation actually ran.

They are stored as ``ValidationResult.description`` so the platform can show what was
run instead of a fixed text per validation name. Parametric validations are
described from the objects they run; the custom tests describe themselves next to
``run()`` and share its constants.

A description is built as a ``ValidationDescription`` (a summary, labelled parameters
and the pass condition) and stored as text with one line per part, so it reads like a
small table wherever line breaks are kept.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from bluecellulab.stimulus.factory import IDRestTimings
from bluecellulab.validation.base import ValidationTest
from bluecellulab.validation.criterion import Criterion, EqualTo, GreaterThan, IsFalse
from bluecellulab.validation.measurement import EfelMeasurement, Measurement
from bluecellulab.validation.parametric_validation import ParametricValidation
from bluecellulab.validation.protocol import Protocol, SequenceProtocol, StepProtocol


def end_sentence(text: str) -> str:
    """End a line with a period, so lines still read well if line breaks are lost."""
    return text if text.endswith((".", "!", "?")) else f"{text}."


@dataclass
class ValidationDescription:
    """What a validation runs and when it passes.

    Attributes:
        summary: One sentence saying what the test does.
        parameters: Labelled values of the protocol, in display order.
        condition: When the test passes.
    """

    summary: str
    parameters: list[tuple[str, str]] = field(default_factory=list)
    condition: str = ""

    def to_text(self) -> str:
        """Render as plain text: the summary, one ``Label: value`` line each, the condition."""
        lines = [
            self.summary,
            *(f"{label}: {value}" for label, value in self.parameters),
            self.condition,
        ]
        return "\n".join(end_sentence(line) for line in lines if line)


def format_current(amplitude_na: float) -> str:
    """Format a current in nA with enough digits for per-model currents."""
    return f"{amplitude_na:.4g} nA"


def format_duration(duration_ms: float) -> str:
    """Format a duration in ms."""
    return f"{duration_ms:g} ms"


def format_rheobase_percentage(percentage: float) -> str:
    """Format an amplitude given as a percentage of rheobase."""
    return f"{percentage:g}% of rheobase"


def format_setting(value: object) -> str:
    """Format an eFEL setting, dropping trailing zeros from numbers."""
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def holding_parameter(holding_current: float) -> tuple[str, str]:
    """Describe the holding current a protocol is applied on top of."""
    return ("Holding current", format_current(holding_current) if holding_current else "none")


def describe_location(section: str) -> str:
    """Name the injection site in words when it is the soma."""
    return "the soma" if section.startswith("soma") else section


def step_type(amplitude: float) -> str:
    """Name a step by its direction."""
    return "hyperpolarizing step" if amplitude < 0 else "depolarizing step"


def describe_step_protocol(protocol: StepProtocol, holding_current: float) -> ValidationDescription:
    """Describe an IDRest-style step protocol."""
    if protocol.amplitude is not None:
        amplitude = format_current(protocol.amplitude)
        signed_amplitude = protocol.amplitude
    else:
        amplitude = format_rheobase_percentage(protocol.threshold_percentage)
        signed_amplitude = protocol.threshold_percentage
    parameters = [("Type", step_type(signed_amplitude))]
    if protocol.add_hypamp:
        parameters.append(holding_parameter(holding_current))
    delay = IDRestTimings.PRE_DELAY.value
    duration = IDRestTimings.DURATION.value
    post_delay = IDRestTimings.POST_DELAY.value
    parameters += [
        ("Amplitude", amplitude),
        ("Delay", format_duration(delay)),
        ("Duration", format_duration(duration)),
        ("Post-delay", format_duration(post_delay)),
        ("Total duration", format_duration(delay + duration + post_delay)),
    ]
    return ValidationDescription(
        summary=(
            f"Runs the model with a step of {amplitude} in {describe_location(protocol.section)}"
        ),
        parameters=parameters,
    )


def describe_phase(
    protocol: SequenceProtocol, duration: float, amplitude: float, *, measured: bool
) -> str:
    """Describe one phase of a sequence protocol."""
    if protocol.amplitude_mode != "amplitude":
        value = f"at {format_rheobase_percentage(amplitude)}"
    elif protocol.add_hypamp and not amplitude:
        value = "with no added current"
    else:
        value = f"at {format_current(amplitude)}"
    return f"{format_duration(duration)} {value}{' (measured)' if measured else ''}"


def describe_sequence_protocol(
    protocol: SequenceProtocol,
    holding_current: float,
    *,
    mark_measured: bool = True,
) -> ValidationDescription:
    """Describe a multi-phase protocol, phase by phase.

    Args:
        protocol: The protocol to describe.
        holding_current: Holding current in nA applied when the protocol adds it.
        mark_measured: Whether to mark the phase the measurement is taken from.
    """
    if protocol.add_hypamp:
        parameters = [holding_parameter(holding_current)]
    else:
        parameters = [("Amplitudes", "total injected current, including any holding")]
    if protocol.pre_delay:
        parameters.append(("Delay", format_duration(protocol.pre_delay)))
    for index, (duration, amplitude) in enumerate(protocol.phases):
        measured = mark_measured and index == protocol.measurement_phase
        parameters.append(
            (f"Phase {index + 1}", describe_phase(protocol, duration, amplitude, measured=measured))
        )
    if protocol.post_delay:
        parameters.append(("Post-delay", format_duration(protocol.post_delay)))
    total = protocol.pre_delay + sum(duration for duration, _ in protocol.phases)
    parameters.append(("Total duration", format_duration(total + protocol.post_delay)))
    return ValidationDescription(
        summary=(
            f"Runs the model with a {len(protocol.phases)}-phase protocol in "
            f"{describe_location(protocol.section)}"
        ),
        parameters=parameters,
    )


def describe_protocol(
    protocol: Protocol,
    holding_current: float,
    *,
    mark_measured: bool = True,
) -> ValidationDescription | None:
    """Describe a BlueCelluLab protocol, or return None for unknown protocol types."""
    if isinstance(protocol, StepProtocol):
        return describe_step_protocol(protocol, holding_current)
    if isinstance(protocol, SequenceProtocol):
        return describe_sequence_protocol(protocol, holding_current, mark_measured=mark_measured)
    return None


def describe_measurement(measurement: Measurement) -> str:
    """Name what is measured, including non-default eFEL settings."""
    if isinstance(measurement, EfelMeasurement):
        text = f"the eFEL feature {measurement.feature_name}"
        if measurement.efel_settings:
            settings = ", ".join(
                f"{key}={format_setting(value)}" for key, value in measurement.efel_settings.items()
            )
            text += f" ({settings})"
        return text
    return "the measured value"


def describe_criterion(measurement: Measurement, criterion: Criterion) -> str:
    """Describe the pass condition, or return "" for unknown criterion types."""
    measured = describe_measurement(measurement)
    if isinstance(criterion, GreaterThan):
        return f"Passes if {measured} is greater than {criterion.threshold:g}."
    if isinstance(criterion, EqualTo):
        return f"Passes if {measured} equals {criterion.expected:g}."
    if isinstance(criterion, IsFalse):
        return f"Passes if {measured} is false."
    return ""


class DescribedValidationTest(ABC):
    """Base for validation tests that describe the protocol they run."""

    @abstractmethod
    def describe(self, holding_current: float) -> ValidationDescription:
        """Describe the protocol and pass condition.

        Args:
            holding_current: Holding current in nA applied to the cell for this run.
        """


class UndescribedValidationTestError(ValueError):
    """Raised when a validation test cannot be described.

    An empty description makes the platform show its default text for the
    validation name, which may describe a different protocol than the one run.
    """


def describe_test(test: ValidationTest, holding_current: float) -> str:
    """Describe a validation test as the text stored on its ValidationResult.

    The OBI-One tests describe themselves through ``DescribedValidationTest``. Other
    tests can provide a fixed ``description`` property, either a ``ValidationDescription``
    or a string used as is. Otherwise parametric validations are described from their
    protocol and criterion.

    Args:
        test: The validation test to describe.
        holding_current: Holding current in nA applied to the cell for this run.

    Raises:
        UndescribedValidationTestError: If the test has no description and is not
            a parametric validation whose protocol and criterion can both be described.
    """
    if isinstance(test, DescribedValidationTest):
        text = test.describe(holding_current).to_text()
    else:
        description = getattr(test, "description", None)
        if isinstance(description, ValidationDescription):
            text = description.to_text()
        elif isinstance(description, str):
            text = description
        else:
            text = describe_parametric_validation(test, holding_current)
    if text:
        return text
    message = (
        f"Validation test {test.name!r} has no description. Give it a `description` "
        "that says which protocol it runs and when it passes."
    )
    raise UndescribedValidationTestError(message)


def describe_parametric_validation(test: ValidationTest, holding_current: float) -> str:
    """Describe a parametric validation, or return "" if it isn't one or can't be described."""
    if not isinstance(test, ParametricValidation):
        return ""
    protocol = describe_protocol(test.protocol, holding_current)
    condition = describe_criterion(test.measurement, test.criterion)
    if protocol is None or not condition:
        return ""
    protocol.condition = condition
    return protocol.to_text()
