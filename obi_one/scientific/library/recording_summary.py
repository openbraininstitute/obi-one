"""Summary of the current-clamp stimuli of an ``ElectricalCellRecording``.

:class:`RecordingSummary` is the versioned JSON stored as the recording's
``recording_summary`` asset (one ``application/json`` file). entitycore does not
validate it: this module owns the format, documented in
``docs/recording-summary.md``. It is computed once from the NWB file — at ingest,
in a backfill, on request, or by the e-feature extraction task for a recording that
has none — so that nothing before extraction needs to read the NWB file.

Protocols are keyed by the *raw* names found in the file (not the ``Protocol``
subclass names); callers map them with ``protocol_class_name_for`` when reading,
so the mapping is not frozen at write time.

Amplitude and timing keys follow the names bluepyefe writes to
``extracted_features.json`` and reads from its files metadata: ``amp`` is always the
amplitude extraction targets are matched on, ``long_amp`` the long step of the sAHP
family and ``amp2`` the second step of HyperDePol/DeHyperPol; ``ton``, ``t1`` to ``t4``
(Cheops), ``tmid``, ``tmid2`` and ``toff`` are the stimulus times. SpikeRec is the
exception: bluepyefe matches its targets on ``delta``, the gap (ms) between its current
pulses, so its ``amp`` is only the pulse height.
"""

import importlib.metadata
import logging
import math
import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from obi_one.scientific.library.electrical_cell_recording_properties import (
    TIMING_KEYS,
    ecode_class_for,
    read_protocols_from_nwb,
    read_recording_amplitudes,
)

L = logging.getLogger(__name__)

RECORDING_SUMMARY_FILE_NAME = "recording_summary.json"

# Default eFEL settings of the rheobases: the e-feature extraction's global defaults
# (``Settings().global_efel_settings()``), so that by default the stored rheobases are the
# ones bluepyefe computes during extraction.
RHEOBASE_EFEL_SETTINGS: dict[str, float | bool] = {
    "Threshold": -20.0,
    "strict_stiminterval": True,
    "interp_step": 0.025,
}

# Key of the second step, per eCode with one.
_SECOND_STEP_KEYS = {"SAHP": "long_amp", "HyperDePol": "amp2", "DeHyperPol": "amp2"}

# Step-shaped protocols recorded without a current step: their sweeps can only show
# spontaneous firing at the holding current, never a rheobase.
_NO_STEP_PROTOCOL_CLASSES = frozenset(
    {"SpontaneousProtocol", "SpontAPsProtocol", "StartHoldProtocol", "StartNoHoldProtocol"}
)

# How far (nA) a sweep bluepyefe reads may be from every stored amplitude before the
# summary is reported as inconsistent: the extraction task's absolute tolerance.
_AMPLITUDE_CHECK_TOLERANCE = 0.01
_AMPLITUDE_DECIMALS = 3
# SpikeRec pulse gaps are rounded to 0.01 ms.
_DELTA_DECIMALS = 2


# Every stimulus time a protocol can store, in stimulus order.
_TIMING_FIELDS = ("ton", "t1", "t2", "t3", "t4", "tmid", "tmid2", "toff")


def _exclude_none(value: object) -> bool:
    return value is None


def _times_field(description: str) -> Any:
    return Field(default=None, min_length=1, exclude_if=_exclude_none, description=description)


class Units(BaseModel):
    """Units of the values in a :class:`RecordingSummary`."""

    model_config = ConfigDict(extra="forbid")

    current: Literal["nA"] = "nA"
    time: Literal["ms"] = "ms"


class ProtocolSummary(BaseModel):
    """Distinct amplitudes and stimulus times of one protocol, across its sweeps.

    Amplitudes are in nA relative to the holding current, sorted and rounded to
    0.001 nA; times are in ms from the start of the sweep. The lists are not paired
    sweep by sweep. A timing key is present when it was detected on at least one
    sweep; it has several values when the protocol's sweeps differ.

    ``rheobase`` is set for step protocols only (see :func:`gives_rheobase`): it is
    left out of the JSON for any other protocol and for a step protocol bluepyefe could
    not read, and ``null`` for a step protocol whose sweeps never fire. ``delta`` is set
    for SpikeRec only.
    """

    model_config = ConfigDict(extra="forbid")

    amp: list[float] = Field(min_length=1)
    """The amplitude extraction targets are matched on: the step level for
    ``Step``, the short middle step for the sAHP family, the first step for
    HyperDePol/DeHyperPol, the peak for ramp/posCheops/sineSpec, the trough for
    negCheops and the largest deviation for pinkNoise/capCheck. For SpikeRec, the
    pulse height, which targets are not matched on (see ``delta``)."""

    amp2: list[float] | None = Field(default=None, exclude_if=_exclude_none)
    """HyperDePol/DeHyperPol only: the second step."""

    long_amp: list[float] | None = Field(default=None, exclude_if=_exclude_none)
    """sAHP family only: the long step around the short one."""

    ton: list[float] | None = _times_field("Stimulus onset.")
    t1: list[float] | None = _times_field("End of the first triangle (Cheops).")
    t2: list[float] | None = _times_field("Start of the second triangle (Cheops).")
    t3: list[float] | None = _times_field("End of the second triangle (Cheops).")
    t4: list[float] | None = _times_field("Start of the third triangle (Cheops).")
    tmid: list[float] | None = _times_field("Start of the second step (two-step eCodes).")
    tmid2: list[float] | None = _times_field("End of the short middle step (sAHP family).")
    toff: list[float] | None = _times_field("Stimulus end (not stored for ramps).")

    delta: list[float] | None = Field(default=None, min_length=1, exclude_if=_exclude_none)
    """SpikeRec only: the gap (ms) between the current pulses of each sweep with several
    pulses, as bluepyefe computes it (the mean gap of the sweep, rounded to 0.01 ms).
    bluepyefe matches SpikeRec targets on it, in absolute and relative mode alike."""

    rheobase: float | None = None
    """Step protocols only: the cell's rheobase (nA) from this protocol's sweeps alone,
    the smallest amplitude whose sweep fires at least one spike (bluepyefe ``absolute``
    strategy, with :attr:`RecordingSummary.rheobase_efel_settings`, read with the stored
    timing). ``None`` when no sweep fires; ``<= 0`` when a sweep fires without current
    injected (bluepyefe then cannot use the cell)."""

    # No return annotation: pydantic would then give the model a generic object schema.
    @model_serializer(mode="wrap")
    def _omit_unset_rheobase(self, handler: SerializerFunctionWrapHandler):  # ruff: ignore[missing-return-type-private-function]
        """Leave ``rheobase`` out unless it was set, so that ``null`` means "no sweep fires"."""
        data = handler(self)
        if "rheobase" not in self.model_fields_set:
            data.pop("rheobase", None)
        return data

    def targets(self) -> list[float]:
        """The values extraction matches targets on: ``delta`` (ms) if set, else ``amp`` (nA)."""
        return self.delta if self.delta is not None else self.amp

    def timing(self) -> dict[str, list[float]]:
        """The stored timing keys with their values."""
        return {key: values for key in _TIMING_FIELDS if (values := getattr(self, key)) is not None}

    def single_timing(self) -> dict[str, float] | None:
        """Timing to give bluepyefe for this protocol, one value per key.

        ``{}`` when no timing is stored, and ``None`` when a key has several values
        (the sweeps differ): bluepyefe takes one timing per protocol and file, so it
        must then detect the timing itself.
        """
        timing = self.timing()
        if any(len(values) != 1 for values in timing.values()):
            return None
        return {key: values[0] for key, values in timing.items()}


class GeneratedBy(BaseModel):
    """The software that computed a :class:`RecordingSummary`."""

    model_config = ConfigDict(extra="forbid")

    name: str = "obi-one"
    version: str
    """See :func:`obi_one_version`."""


def obi_one_version() -> str:
    """The version of the obi-one computing a summary.

    In the deployed service, its ``APP_VERSION`` (``git describe`` of the build): the
    release tag (``2026.12.12``), or the tag, the commits since it and the commit
    (``2026.12.12-16-g7566f659c``). Elsewhere, the installed package's version: a
    release, or a ``.dev`` version for unreleased code.
    """
    if app_version := os.environ.get("APP_VERSION"):
        return app_version
    try:
        return importlib.metadata.version("obi-one")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


class RecordingSummary(BaseModel):
    """Versioned summary of one recording's current-clamp stimuli.

    Attributes:
        generated_by: the software that computed it (optional: a summary written by
            hand has none). Not used when reading.
        protocols: raw file protocol name -> :class:`ProtocolSummary`, with the
            rheobase of each step protocol.
        rheobase_efel_settings: the eFEL settings the rheobases were computed with
            (default :data:`RHEOBASE_EFEL_SETTINGS`). Extraction compares them with its
            own: bluepyefe recomputes the rheobases with those.
    """

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    generated_by: GeneratedBy | None = Field(default=None, exclude_if=_exclude_none)
    units: Units = Field(default_factory=Units)
    rheobase_efel_settings: dict[str, float | bool] = Field(
        default_factory=lambda: dict(RHEOBASE_EFEL_SETTINGS)
    )
    protocols: dict[str, ProtocolSummary] = Field(default_factory=dict)

    def rheobase_for(self, protocol_classes: Collection[str]) -> float | None:
        """The cell's rheobase (nA) when computed from the sweeps of ``protocol_classes``.

        ``protocol_classes`` are ``Protocol`` subclass names (e.g.
        ``"IDThreshProtocol"``). Like bluepyefe's ``absolute`` strategy over several
        protocols, this is the smallest of their rheobases. ``None`` when none of them
        fires, or when that smallest one is not positive: bluepyefe then drops the
        cell from relative extraction.
        """
        values = [
            protocol.rheobase
            for raw_name, protocol in self.protocols.items()
            if protocol.rheobase is not None and _class_name(raw_name) in protocol_classes
        ]
        if not values or min(values) <= 0:
            return None
        return min(values)


def _class_name(raw_name: str) -> str | None:
    from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.protocols import (  # ruff: ignore[line-too-long, import-outside-top-level]
        protocol_class_name_for,
    )

    return protocol_class_name_for(raw_name)


def relative_amplitudes_by_class(
    summaries: Mapping[str, RecordingSummary | None],
    rheobase_protocols: Collection[str],
    *,
    round_decimals: int = 1,
) -> dict[str, list[float]]:
    """Return ``{protocol_class_name: [% of rheobase, ...]}`` unioned across recordings.

    Each recording's amplitudes are divided by that recording's own rheobase from
    ``rheobase_protocols`` (``Protocol`` subclass names, see
    :meth:`RecordingSummary.rheobase_for`), so a value is offered when at least one
    recording has a sweep there. Recordings without a summary or a usable rheobase
    are skipped. Values are rounded to ``round_decimals`` decimal places (default 1
    → 0.1%). SpikeRec's pulse gaps (ms, ``delta``) are offered unchanged: bluepyefe
    matches them in relative mode too.
    """
    combined: dict[str, set[float]] = {}
    for summary in summaries.values():
        rheobase = summary.rheobase_for(rheobase_protocols) if summary else None
        if summary is None or rheobase is None:
            continue
        for raw_name, protocol in summary.protocols.items():
            class_name = _class_name(raw_name)
            if class_name is None:
                continue
            values = (
                protocol.delta
                if protocol.delta is not None
                else (
                    round(100.0 * amplitude / rheobase, round_decimals)
                    for amplitude in protocol.amp
                )
            )
            combined.setdefault(class_name, set()).update(values)
    return {name: sorted(values) for name, values in combined.items()}


def rheobase_protocol_classes(summaries: Mapping[str, RecordingSummary | None]) -> list[str]:
    """``Protocol`` subclass names with a positive rheobase in at least one recording."""
    return sorted(
        {
            class_name
            for summary in summaries.values()
            if summary is not None
            for raw_name, protocol in summary.protocols.items()
            if protocol.rheobase is not None
            and protocol.rheobase > 0
            and (class_name := _class_name(raw_name))
        }
    )


def timing_by_class(
    summaries: Mapping[str, RecordingSummary | None],
) -> dict[str, dict[str, list[float]]]:
    """Return ``{protocol_class_name: {timing_key: [ms, ...]}}`` unioned across recordings."""
    combined: dict[str, dict[str, set[float]]] = {}
    for summary in summaries.values():
        if summary is None:
            continue
        for raw_name, protocol in summary.protocols.items():
            class_name = _class_name(raw_name)
            if class_name is None:
                continue
            for key, values in protocol.timing().items():
                combined.setdefault(class_name, {}).setdefault(key, set()).update(values)
    return {
        name: {key: sorted(values) for key, values in timing.items()}
        for name, timing in combined.items()
    }


def gives_rheobase(protocol_class: type) -> bool:
    """Whether a ``Protocol`` subclass's sweeps can give a rheobase.

    True for the ``Step`` eCode (the only one bluepyefe counts spikes for), except the
    protocols recorded without a current step (spontaneous and hold protocols).
    """
    return (
        getattr(protocol_class, "ecode_class", None) == "Step"
        and protocol_class.__name__ not in _NO_STEP_PROTOCOL_CLASSES
    )


def step_protocols(protocol_names: Collection[str]) -> list[str]:
    """The step protocols among ``protocol_names`` that have a rheobase, sorted.

    These are the protocols whose ``Protocol`` class :func:`gives_rheobase`.
    """
    from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.protocols import (  # ruff: ignore[line-too-long, import-outside-top-level]
        protocol_class_for,
    )

    selected = []
    for name in sorted(protocol_names):
        cls = protocol_class_for(name)
        if cls is not None and gives_rheobase(cls):
            selected.append(name)
    return selected


def _protocol_summary(name: str, values: Mapping) -> ProtocolSummary:
    ecode = ecode_class_for(name) or ""
    second_key = _SECOND_STEP_KEYS.get(ecode)
    second = {second_key: values["secondary"]} if second_key and values["secondary"] else {}
    keys = TIMING_KEYS.get(ecode, ())
    timing = {key: times for key, times in values.get("timing", {}).items() if key in keys}
    return ProtocolSummary(amp=values["matchable"], **second, **timing)


def _read_with_bluepyefe(
    nwb_path: Path,
    protocol_name: str,
    timing: Mapping[str, float],
    efel_settings: dict,
) -> list | None:
    """The bluepyefe recordings of one protocol, read as extraction does; ``None`` on error."""
    from bluepyefe.cell import Cell  # ruff: ignore[import-outside-top-level]

    cell = Cell(name=nwb_path.stem)
    entry = {"protocol_name": protocol_name, **timing, "filepath": str(nwb_path)}
    try:
        cell.read_recordings(
            protocol_data=[entry],
            protocol_name=protocol_name,
            recording_reader=None,
            efel_settings=efel_settings,
        )
    except Exception as e:  # ruff: ignore[blind-except]
        L.warning("bluepyefe could not read the %s sweeps of %s: %s", protocol_name, nwb_path, e)
        return None
    return cell.recordings


def _check_amplitudes(
    nwb_path: Path, protocol_name: str, amplitudes: list[float], recordings: list
) -> None:
    """Warn when a sweep bluepyefe reads matches none of the stored amplitudes.

    Uses bluepyefe's own target matching (``in_target`` in absolute mode, so the short
    step for the sAHP family) with the extraction task's absolute tolerance.
    """
    unmatched = [
        rec
        for rec in recordings
        if not any(
            rec.in_target(amplitude, _AMPLITUDE_CHECK_TOLERANCE, absolute_amplitude=True)
            for amplitude in amplitudes
        )
    ]
    if unmatched:
        matched_key = "amp2" if ecode_class_for(protocol_name) == "SAHP" else "amp"
        values = sorted(
            {round(float(getattr(rec, matched_key)), _AMPLITUDE_DECIMALS) for rec in unmatched}
        )
        L.warning(
            "bluepyefe reads %d %s sweeps of %s at %s nA, not among the summary's amplitudes"
            " %s: check the detected timing",
            len(unmatched),
            protocol_name,
            nwb_path,
            values,
            amplitudes,
        )


def _spikerec_summary(recordings: list) -> ProtocolSummary | None:
    """SpikeRec's pulse heights and gaps, from its bluepyefe ``recordings``.

    bluepyefe gives a sweep with a single pulse no gap (NaN), so no target can match
    it; ``None`` when no sweep has several pulses.
    """
    deltas = sorted(
        {
            round(float(rec.delta), _DELTA_DECIMALS)
            for rec in recordings
            if rec.delta is not None and math.isfinite(rec.delta)
        }
    )
    if not deltas:
        return None
    heights = sorted(
        {round(float(rec.amp - rec.hypamp), _AMPLITUDE_DECIMALS) for rec in recordings}
    )
    return ProtocolSummary(amp=heights, delta=deltas)


def _absolute_rheobase(recordings: list, protocol_name: str) -> float | None:
    """The ``absolute`` rheobase of bluepyefe ``recordings``, before bluepyefe drops a 0 nA one."""
    from bluepyefe.cell import Cell  # ruff: ignore[import-outside-top-level]
    from bluepyefe.rheobase import (  # ruff: ignore[import-outside-top-level]
        compute_rheobase_absolute,
    )

    cell = Cell(name=protocol_name)
    cell.recordings = recordings
    compute_rheobase_absolute(cell, [protocol_name])
    return None if cell.rheobase is None else round(float(cell.rheobase), _AMPLITUDE_DECIMALS)


def compute_recording_summary(
    nwb_path: Path,
    *,
    efel_settings: dict | None = None,
) -> RecordingSummary:
    """Compute the :class:`RecordingSummary` of a local NWB file.

    1. Amplitudes and stimulus timing of every current-clamp protocol in the file,
       detected per sweep (see ``read_recording_amplitudes``).
    2. Each protocol with a single timing is read once with bluepyefe using that
       timing, as extraction will read it, and a warning is logged for any sweep
       amplitude that is not among the stored ones.
    3. Each step protocol's rheobase is computed from those bluepyefe recordings
       (``absolute`` strategy, ``efel_settings``, default
       :data:`RHEOBASE_EFEL_SETTINGS`). A step protocol whose sweeps differ in timing
       is read without timing, as extraction then reads it. One bluepyefe cannot read
       gets no rheobase, and a warning is logged.
    4. Each SpikeRec protocol is read with bluepyefe for its pulse gaps
       (:func:`_spikerec_summary`).
    """
    protocol_names = read_protocols_from_nwb(nwb_path)
    protocols = {
        name: _protocol_summary(name, values)
        for name, values in read_recording_amplitudes(nwb_path, protocol_names).items()
        if values["matchable"]
    }
    settings = RHEOBASE_EFEL_SETTINGS if efel_settings is None else efel_settings
    steps = set(step_protocols(protocols))
    for name, protocol in sorted(protocols.items()):
        timing = protocol.single_timing()
        if name not in steps and not timing:
            continue
        recordings = _read_with_bluepyefe(nwb_path, name, timing or {}, settings)
        if timing and recordings:
            _check_amplitudes(nwb_path, name, protocol.amp, recordings)
        # Left unset when bluepyefe read no sweep: ``None`` means that none fires.
        if name in steps and recordings:
            protocol.rheobase = _absolute_rheobase(recordings, name)
    for name in sorted(protocol_names):
        if ecode_class_for(name) != "SpikeRec":
            continue
        recordings = _read_with_bluepyefe(nwb_path, name, {}, settings)
        if recordings and (spikerec := _spikerec_summary(recordings)) is not None:
            protocols[name] = spikerec
    return RecordingSummary(
        generated_by=GeneratedBy(version=obi_one_version()),
        protocols=protocols,
        rheobase_efel_settings=dict(settings),
    )
