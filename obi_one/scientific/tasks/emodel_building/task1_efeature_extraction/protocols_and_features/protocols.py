"""Ephys protocol models, one class per protocol.

The hierarchy has three levels:

* :class:`Protocol` — the base, holding the fields every protocol shares
  (amplitudes, feature selection).
* a *shape* intermediate per BluePyEfe eCode class (:class:`StepShapeProtocol`,
  :class:`SAHPShapeProtocol`, …). The stimulus shape decides which timing
  parameters exist, so each intermediate fixes ``ecode_class`` and declares
  exactly the timing fields its eCode reads — ``stim_start``/``stim_end`` for a plain
  step, all four for sAHP, ``stim_start`` alone for a ramp, none at all for SpikeRec.
  A protocol therefore has no timing field it cannot use, and the schema tells
  the frontend which inputs to render without a separate list.
* a concrete class per protocol (:class:`IDRestProtocol`, :class:`IVProtocol`,
  …), which fixes ``protocol_name`` and narrows ``features`` to its own
  feature union.

Everything is declared statically here rather than read from BluePyEfe at
runtime: the eCode-to-shape mapping is mirrored from ``bluepyefe.ecode.eCodes``
and the feature classes live in :mod:`.efeatures`. That keeps the schema (and
so the UI) buildable without BluePyEfe's unreleased ``features_per_ecode``
branch installed.

The same eCode can back protocols with very different feature sets — IDrest,
IV and APWaveform are all ``Step`` — which is why the feature set belongs to
the concrete protocol rather than to the shape.
"""

import abc
from typing import Annotated, Any, ClassVar, get_args

from pydantic import Discriminator, Field, PositiveFloat

from obi_one.core.base import OBIBaseModel
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.library.entity_property_types import (
    ElectricalCellRecordingMappedProperties,
    MappedPropertiesGroup,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.constants import (
    INHERIT_NOTE,
    SPIKE_DETECTION_THRESHOLD_DESCRIPTION,
    SPIKE_DETECTION_THRESHOLD_TITLE,
    TRACE_RESAMPLING_TIMESTEP_DESCRIPTION,
    TRACE_RESAMPLING_TIMESTEP_TITLE,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features import (  # ruff: ignore[line-too-long]
    efeatures,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.efeatures import (  # ruff: ignore[line-too-long]
    EFeature,
)


class Protocol(OBIBaseModel, abc.ABC):
    """Base class for every ephys protocol.

    Subclasses supply the static description of the protocol through class
    variables; instances carry only what the user can edit.

    Protocol-level stimulus timing (``stim_start``/``stim_end``/``stim_mid``/``stim_mid_2``) may be
    user-specified; when left at ``0.0``, each recording's own timing is taken from
    its ``recording_summary`` (detected from the NWB file), or detected by bluepyefe
    when the summary has none. bluepyefe cannot detect the ``required_timing`` keys:
    they must come from the config or the summary.

    Per-feature eFEL detection knobs (spike_detection_threshold,
    trace_resampling_timestep, stim_start, stim_end) live on :class:`EFeature` and
    override the global-level settings.
    """

    # -- static description, set by the shape intermediate / concrete class ---

    protocol_name: ClassVar[str] = ""
    """Name of the BluePyEfe protocol name class implementing this stimulus shape."""

    name_aliases: ClassVar[tuple[str, ...]] = ()
    """Other stimulus names bluepyefe reads as this protocol's eCode (see ``eCodes`` in
    ``bluepyefe.ecode``), matched like ``protocol_name``."""

    ecode_class: ClassVar[str] = ""
    """BluePyEfe eCode class of the stimulus shape, fixed by the shape intermediate."""

    amplitude_targeted: ClassVar[bool] = True
    """Whether the eCode's ``in_target`` compares an amplitude (nA, or % of rheobase).

    ``SpikeRec`` matches the gap ``delta`` (ms) between its current pulses instead, in
    absolute and relative mode alike: its ``extraction_amplitudes`` are pulse gaps.
    """

    required_timing: ClassVar[tuple[str, ...]] = ()
    """bluepyefe timing keys the eCode does not detect: without them bluepyefe fails
    or falls back to fixed default times."""

    # ------------------------------------------------------------------
    # Extraction amplitudes (nA, or % of rheobase in relative mode)
    # ------------------------------------------------------------------
    extraction_amplitudes: tuple[tuple[float, bool], ...] = Field(
        default=(),
        title="Extraction amplitudes",
        description=(
            "Amplitudes to extract from this protocol, each paired with a boolean"
            " marking whether it is used for validation. In nA, offered by the"
            " ``AmplitudesByProtocol`` property of"
            " ``/declared/mapped-electrical-cell-recording-properties``; when the"
            " settings' ``amplitude_mode`` is ``relative``, in % of each recording's"
            " rheobase instead, offered by ``RelativeAmplitudesByProtocol``."
        ),
        json_schema_extra={
            SchemaKey.PROPERTY_GROUP: MappedPropertiesGroup.ELECTRICAL_CELL_RECORDINGS,
            SchemaKey.PROPERTY: ElectricalCellRecordingMappedProperties.AMPLITUDES_BY_PROTOCOL,
            SchemaKey.UNITS: Units.NANOAMPS,
        },
    )

    # ------------------------------------------------------------------
    # Features — keyed by eFEL feature name
    # ------------------------------------------------------------------
    features: tuple[EFeature, ...] = Field(
        default=(),
        title="Features",
        description=(
            "eFEL features valid for this protocol. Concrete protocols narrow this"
            " to their own feature union, so it can only hold features the protocol"
            " can actually extract."
        ),
    )

    spike_detection_threshold: float | None = Field(
        default=None,
        title=SPIKE_DETECTION_THRESHOLD_TITLE,
        description=f"{SPIKE_DETECTION_THRESHOLD_DESCRIPTION} {INHERIT_NOTE}",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_OPTIONAL,
            SchemaKey.UNITS: Units.MILLIVOLTS,
        },
    )
    trace_resampling_timestep: PositiveFloat | None = Field(
        default=None,
        title=TRACE_RESAMPLING_TIMESTEP_TITLE,
        description=f"{TRACE_RESAMPLING_TIMESTEP_DESCRIPTION} {INHERIT_NOTE}",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_OPTIONAL,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    def efel_settings_overrides(self) -> dict:
        """Return this protocol's own eFEL setting overrides (only what it sets).

        Unset (``None``) values are omitted so the extraction task can cascade
        feature > protocol > global.
        """
        overrides: dict[str, float | bool] = {}
        if self.spike_detection_threshold is not None:
            overrides["Threshold"] = self.spike_detection_threshold
        if self.trace_resampling_timestep is not None:
            overrides["interp_step"] = self.trace_resampling_timestep
        return overrides

    def stim_timing(self) -> dict:
        """Return user-set stimulus timing, keyed as bluepyefe eCode metadata.

        Maps the shape's ``stim_start``/``stim_end``/``stim_mid``/``stim_mid_2`` to
        bluepyefe's ``ton``/``toff``/``tmid``/``tmid2``; 0.0 values are omitted, so the
        timing of each recording's summary applies instead.
        """
        mapping = {
            "stim_start": "ton",
            "stim_end": "toff",
            "stim_mid": "tmid",
            "stim_mid_2": "tmid2",
        }
        timing: dict[str, float] = {}
        for attr, key in mapping.items():
            value = getattr(self, attr, 0.0)
            if value:
                timing[key] = value
        return timing


def _timing_field(title: str, description: str) -> Any:
    """Build a stimulus-timing field (ms); 0.0 means each recording's detected timing."""
    return Field(
        default=0.0,
        title=title,
        description=description,
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )


def stim_start_field() -> Any:
    """Stimulus onset, declared by shapes whose eCode reads ``stim_start``."""
    return _timing_field(
        "Stimulus onset (stim_start)",
        "Stimulus onset time (ms). Set to 0 to use the time detected in each recording.",
    )


def stim_end_field() -> Any:
    """Stimulus end, declared by shapes whose eCode reads ``stim_end``."""
    return _timing_field(
        "Stimulus end (stim_end)",
        "Stimulus end time (ms). Set to 0 to use the time detected in each recording.",
    )


def stim_mid_field() -> Any:
    """First mid-transition, declared by two-step shapes."""
    return _timing_field(
        "Mid-transition 1 (stim_mid)",
        "First mid-transition point for two-step protocols (ms). Set to 0 to use the time"
        " detected in each recording.",
    )


def stim_mid_2_field() -> Any:
    """Second mid-transition, declared by the sAHP shape."""
    return _timing_field(
        "Mid-transition 2 (stim_mid_2)",
        "Second mid-transition point for two-step protocols (ms). Set to 0 to use the time"
        " detected in each recording.",
    )


def _features_field(feature_classes: tuple[type[EFeature], ...]) -> Any:
    """Build a protocol's ``features`` field, defaulting to all of its features.

    Each concrete protocol narrows the annotation to its own feature union, so
    the tuple the UI fills in can only contain features that protocol can
    extract.
    """
    return Field(
        default_factory=lambda: tuple(cls() for cls in feature_classes),
        title="Features",
        description=(
            "eFEL features valid for this protocol. Each carries its own"
            " ``extract`` flag, weight, tolerance and eFEL setting overrides."
        ),
    )


# ---------------------------------------------------------------------------
# Shape intermediates — one per BluePyEfe eCode class.
#
# Mirrors the eCode registry at bluepyefe/ecode/__init__.py; the shape decides
# which timing parameters BluePyEfe reads from config_data.
# ---------------------------------------------------------------------------


class StepShapeProtocol(Protocol, abc.ABC):
    """Single rectangular step (``Step`` eCode): onset and end only."""

    ecode_class: ClassVar[str] = "Step"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


class SAHPShapeProtocol(Protocol, abc.ABC):
    """Two-step with a short depolarising pulse (``SAHP`` eCode): 4 timing points."""

    ecode_class: ClassVar[str] = "SAHP"

    stim_start: float = stim_start_field()
    stim_mid: float = stim_mid_field()
    stim_mid_2: float = stim_mid_2_field()
    stim_end: float = stim_end_field()


class RampShapeProtocol(Protocol, abc.ABC):
    """Linearly rising stimulus (``Ramp`` eCode): only the onset is configurable."""

    ecode_class: ClassVar[str] = "Ramp"
    required_timing: ClassVar[tuple[str, ...]] = ("ton",)

    stim_start: float = stim_start_field()


class HyperDePolShapeProtocol(Protocol, abc.ABC):
    """Hyperpolarising then depolarising step (``HyperDePol`` eCode): 3 timing points."""

    ecode_class: ClassVar[str] = "HyperDePol"
    required_timing: ClassVar[tuple[str, ...]] = ("ton", "tmid", "toff")

    stim_start: float = stim_start_field()
    stim_mid: float = stim_mid_field()
    stim_end: float = stim_end_field()


class DeHyperPolShapeProtocol(Protocol, abc.ABC):
    """Depolarising then hyperpolarising step (``DeHyperPol`` eCode): 3 timing points."""

    ecode_class: ClassVar[str] = "DeHyperPol"
    required_timing: ClassVar[tuple[str, ...]] = ("ton", "tmid", "toff")

    stim_start: float = stim_start_field()
    stim_mid: float = stim_mid_field()
    stim_end: float = stim_end_field()


class NegCheopsShapeProtocol(Protocol, abc.ABC):
    """Negative triangular ramps (``NegCheops`` eCode); inner ramp times are not exposed."""

    ecode_class: ClassVar[str] = "NegCheops"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


class PosCheopsShapeProtocol(Protocol, abc.ABC):
    """Positive triangular ramps (``PosCheops`` eCode); inner ramp times are not exposed."""

    ecode_class: ClassVar[str] = "PosCheops"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


class SpikeRecShapeProtocol(Protocol, abc.ABC):
    """Train of short suprathreshold pulses (``SpikeRec`` eCode): timing is not configurable."""

    ecode_class: ClassVar[str] = "SpikeRec"
    # ``in_target`` matches ``delta``, the ms gap between pulses, not an amplitude.
    amplitude_targeted: ClassVar[bool] = False

    extraction_amplitudes: tuple[tuple[float, bool], ...] = Field(
        default=(),
        title="Extraction pulse gaps",
        description=(
            "Gaps (ms) between the current pulses of the sweeps to extract, each paired"
            " with a boolean marking whether it is used for validation. bluepyefe matches"
            " SpikeRec sweeps on this gap, not on an amplitude, in absolute and relative"
            " mode alike. Offered by the ``AmplitudesByProtocol`` (and"
            " ``RelativeAmplitudesByProtocol``) property of"
            " ``/declared/mapped-electrical-cell-recording-properties``."
        ),
        json_schema_extra={
            SchemaKey.PROPERTY_GROUP: MappedPropertiesGroup.ELECTRICAL_CELL_RECORDINGS,
            SchemaKey.PROPERTY: ElectricalCellRecordingMappedProperties.AMPLITUDES_BY_PROTOCOL,
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    # SpikeRec exposes no configurable stimulus timing.


class SineSpecShapeProtocol(Protocol, abc.ABC):
    """Chirp / resonance stimulus (``SineSpec`` eCode)."""

    ecode_class: ClassVar[str] = "SineSpec"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


class PinkNoiseShapeProtocol(Protocol, abc.ABC):
    """Pink-noise stimulus (``PinkNoise`` eCode)."""

    ecode_class: ClassVar[str] = "PinkNoise"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


class CapCheckShapeProtocol(Protocol, abc.ABC):
    """Capacitance-check pulse (``CapCheck`` eCode)."""

    ecode_class: ClassVar[str] = "CapCheck"

    stim_start: float = stim_start_field()
    stim_end: float = stim_end_field()


# ---------------------------------------------------------------------------
# Concrete protocols — Step shape
# ---------------------------------------------------------------------------


class IDRestProtocol(StepShapeProtocol):
    """IDrest — long depolarising step used for the firing-pattern features."""

    protocol_name: ClassVar[str] = "IDrest"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class IDThreshProtocol(StepShapeProtocol):
    """IDthresh — near-rheobase step, normally the rheobase-search protocol."""

    protocol_name: ClassVar[str] = "IDthresh"
    name_aliases: ClassVar[tuple[str, ...]] = ("IDthres",)
    features: tuple[efeatures.IDThreshFeatureUnion, ...] = _features_field(
        efeatures.IDTHRESH_FEATURES
    )


class IVProtocol(StepShapeProtocol):
    """IV — subthreshold step used for input resistance and sag."""

    protocol_name: ClassVar[str] = "IV"
    features: tuple[efeatures.IVFeatureUnion, ...] = _features_field(efeatures.IV_FEATURES)


class APWaveformProtocol(StepShapeProtocol):
    """APWaveform — short suprathreshold step used for spike-shape features."""

    protocol_name: ClassVar[str] = "APWaveform"
    features: tuple[efeatures.APWaveformFeatureUnion, ...] = _features_field(
        efeatures.APWAVEFORM_FEATURES
    )


class FirePatternProtocol(StepShapeProtocol):
    """FirePattern — long depolarising step for sustained firing."""

    protocol_name: ClassVar[str] = "FirePattern"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class SpontaneousProtocol(StepShapeProtocol):
    """Spontaneous — no injected current; spiking features on the resting trace."""

    protocol_name: ClassVar[str] = "Spontaneous"
    name_aliases: ClassVar[tuple[str, ...]] = (
        "SponNoHold30",
        "SponHold30",
        "SpontNoHold30",
        "SpontHold30",
    )
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class SpontAPsProtocol(StepShapeProtocol):
    """SpontAPs — spontaneous action potentials."""

    protocol_name: ClassVar[str] = "SpontAPs"
    name_aliases: ClassVar[tuple[str, ...]] = ("SponAPs",)
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class DeltaProtocol(StepShapeProtocol):
    """Delta — short step used as a generic depolarising probe."""

    protocol_name: ClassVar[str] = "Delta"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class StartHoldProtocol(StepShapeProtocol):
    """StartHold — holding-current step at the start of a recording."""

    protocol_name: ClassVar[str] = "StartHold"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class StartNoHoldProtocol(StepShapeProtocol):
    """StartNoHold — start-of-recording step without holding current."""

    protocol_name: ClassVar[str] = "StartNoHold"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class GenericStepProtocol(StepShapeProtocol):
    """Step — generic rectangular step for recordings with no more specific name."""

    protocol_name: ClassVar[str] = "Step"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


# ---------------------------------------------------------------------------
# Concrete protocols — SAHP shape
# ---------------------------------------------------------------------------


class SAHPProtocol(SAHPShapeProtocol):
    """sAHP — two-step protocol probing the slow afterhyperpolarisation."""

    protocol_name: ClassVar[str] = "sAHP"
    features: tuple[efeatures.SAHPFeatureUnion, ...] = _features_field(efeatures.SAHP_FEATURES)


class IDHyperpolProtocol(SAHPShapeProtocol):
    """IDhyperpol — hyperpolarising variant of the sAHP shape."""

    protocol_name: ClassVar[str] = "IDhyperpol"
    features: tuple[efeatures.SAHPFeatureUnion, ...] = _features_field(efeatures.SAHP_FEATURES)


class IRHyperpolProtocol(SAHPShapeProtocol):
    """IRhyperpol — input-resistance hyperpolarising protocol."""

    protocol_name: ClassVar[str] = "IRhyperpol"
    features: tuple[efeatures.SAHPFeatureUnion, ...] = _features_field(efeatures.SAHP_FEATURES)


class IDDepolProtocol(SAHPShapeProtocol):
    """IDdepol — depolarising variant of the sAHP shape; elicits spiking."""

    protocol_name: ClassVar[str] = "IDdepol"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class IRDepolProtocol(SAHPShapeProtocol):
    """IRdepol — input-resistance depolarising protocol; elicits spiking."""

    protocol_name: ClassVar[str] = "IRdepol"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


# ---------------------------------------------------------------------------
# Concrete protocols — Ramp shape
# ---------------------------------------------------------------------------


class RampProtocol(RampShapeProtocol):
    """Ramp — linearly rising current used to find the AP threshold."""

    protocol_name: ClassVar[str] = "Ramp"
    features: tuple[efeatures.APWaveformFeatureUnion, ...] = _features_field(
        efeatures.APWAVEFORM_FEATURES
    )


class APThresholdProtocol(RampShapeProtocol):
    """APThreshold — ramp to the first spike."""

    protocol_name: ClassVar[str] = "APThreshold"
    name_aliases: ClassVar[tuple[str, ...]] = ("APThresh", "AP_thresh")
    features: tuple[efeatures.APWaveformFeatureUnion, ...] = _features_field(
        efeatures.APWAVEFORM_FEATURES
    )


# ---------------------------------------------------------------------------
# Concrete protocols — one per remaining shape
# ---------------------------------------------------------------------------


class HyperDePolProtocol(HyperDePolShapeProtocol):
    """HyperDePol — hyperpolarising step followed by a depolarising one."""

    protocol_name: ClassVar[str] = "HyperDePol"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class DeHyperPolProtocol(DeHyperPolShapeProtocol):
    """DeHyperPol — depolarising step followed by a hyperpolarising one."""

    protocol_name: ClassVar[str] = "DeHyperPol"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class NegCheopsProtocol(NegCheopsShapeProtocol):
    """negCheops — negative triangular ramp series."""

    protocol_name: ClassVar[str] = "negCheops"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class PosCheopsProtocol(PosCheopsShapeProtocol):
    """posCheops — positive triangular ramp series."""

    protocol_name: ClassVar[str] = "posCheops"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class SpikeRecProtocol(SpikeRecShapeProtocol):
    """SpikeRec — train of short suprathreshold pulses."""

    protocol_name: ClassVar[str] = "SpikeRec"
    features: tuple[efeatures.SpikeRecFeatureUnion, ...] = _features_field(
        efeatures.SPIKEREC_FEATURES
    )


class SineSpecProtocol(SineSpecShapeProtocol):
    """sineSpec — chirp stimulus used to probe subthreshold resonance."""

    protocol_name: ClassVar[str] = "sineSpec"
    features: tuple[efeatures.IDThreshFeatureUnion, ...] = _features_field(
        efeatures.IDTHRESH_FEATURES
    )


class PinkNoiseProtocol(PinkNoiseShapeProtocol):
    """pinkNoise — suprathreshold pink-noise current injection."""

    protocol_name: ClassVar[str] = "pinkNoise"
    features: tuple[efeatures.IDRestFeatureUnion, ...] = _features_field(efeatures.IDREST_FEATURES)


class CapCheckProtocol(CapCheckShapeProtocol):
    """capCheck — short pulse used to check the capacitance compensation."""

    protocol_name: ClassVar[str] = "capCheck"
    features: tuple[efeatures.SubthresholdFeatureUnion, ...] = _features_field(
        efeatures.SUBTHRESHOLD_FEATURES
    )


ProtocolUnion = Annotated[
    IDRestProtocol
    | IDThreshProtocol
    | IVProtocol
    | APWaveformProtocol
    | FirePatternProtocol
    | SpontaneousProtocol
    | SpontAPsProtocol
    | DeltaProtocol
    | StartHoldProtocol
    | StartNoHoldProtocol
    | GenericStepProtocol
    | SAHPProtocol
    | IDHyperpolProtocol
    | IRHyperpolProtocol
    | IDDepolProtocol
    | IRDepolProtocol
    | RampProtocol
    | APThresholdProtocol
    | HyperDePolProtocol
    | DeHyperPolProtocol
    | NegCheopsProtocol
    | PosCheopsProtocol
    | SpikeRecProtocol
    | SineSpecProtocol
    | PinkNoiseProtocol
    | CapCheckProtocol,
    Discriminator("type"),
]


# Concrete protocol classes, longest ``protocol_name`` first.
_PROTOCOL_CLASSES: tuple[type[Protocol], ...] = tuple(
    sorted(
        get_args(get_args(ProtocolUnion)[0]),
        key=lambda cls: len(cls.protocol_name),
        reverse=True,
    )
)

# ``(lowercase name, protocol class)`` for every protocol name and alias, longest name
# first — used to map a recording's stimulus name to the matching protocol class.
_PROTOCOL_NAMES: tuple[tuple[str, type[Protocol]], ...] = tuple(
    sorted(
        (
            (name.lower(), cls)
            for cls in _PROTOCOL_CLASSES
            for name in (cls.protocol_name, *cls.name_aliases)
        ),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


def protocol_class_for(stimulus_name: str) -> type[Protocol] | None:
    """Return the ``Protocol`` subclass matching a recording's stimulus name.

    Mirrors BluePyEfe's lookup: the protocol whose ``protocol_name`` or one of whose
    ``name_aliases`` is a case-insensitive substring of the stimulus name wins, longest
    name first (so ``"IDthresh_250"`` resolves to ``IDThreshProtocol``, not
    ``IDRestProtocol``, and ``"SponAPs"`` to ``SpontAPsProtocol``). Returns ``None``
    when no protocol matches.
    """
    lowered = stimulus_name.lower()
    return next((cls for name, cls in _PROTOCOL_NAMES if name in lowered), None)


def protocol_class_name_for(stimulus_name: str) -> str | None:
    """Return the name of the ``Protocol`` subclass matching a recording's stimulus name.

    See :func:`protocol_class_for`.
    """
    cls = protocol_class_for(stimulus_name)
    return cls.__name__ if cls is not None else None


def protocol_class_by_type(type_name: str) -> type[Protocol] | None:
    """Return the ``Protocol`` subclass named ``type_name`` (e.g. ``"IVProtocol"``)."""
    return next((cls for cls in _PROTOCOL_CLASSES if cls.__name__ == type_name), None)
