#!/usr/bin/env python3
# ruff: file-ignore[assert]
import contextlib
import json
import logging
import math
import os
import re
import sys
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from functools import partial, singledispatch
from pathlib import Path
from typing import Protocol

import bluepysnap
import bluepysnap.frame_report
import bluepysnap.input
import brian2
import brian2.units
import click
import h5py
import libsonata
import numpy as np
import pandas as pd
from entitysdk import Client, ProjectContext, models
from entitysdk.models.activity import Activity
from entitysdk.staging import stage_simulation
from entitysdk.token_manager import TokenFromFunction
from entitysdk.types import ActivityStatus
from entitysdk.utils.store import LocalAssetStore
from obi_auth import get_token
from obi_auth.typedef import AuthMode, DeploymentEnvironment
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from obi_one.db_sdk.registration.simulation_result import register_simulation_results

REQUIRED_PATH = click.Path(exists=True, readable=True, dir_okay=False, resolve_path=True)
L = logging.getLogger(__name__)
KNOWN_UNITS = {u for u in dir(brian2.units) if not u.startswith("_")}

# SONATA expresses times (`dt`, `delay`, `duration`) in milliseconds but frequencies in hertz,
# so anything combining the two has to convert first.
MILLISECONDS_PER_SECOND = 1000.0

# Wall-clock seconds between two lines of `SimulationProgress`.
PROGRESS_REPORT_PERIOD_SECONDS = 2.0

# Population types of a Brian2 circuit (`sonata_brian2` page of the SONATA extension).
BRIAN2_POINT = "brian2_point"
VIRTUAL = "virtual"


class NetworkOperation(BaseModel):
    """Operations to apply to the brian2.Network after an event fires."""

    add: list
    remove: list


class EventHandler(Protocol):
    """Protocol for event-driven simulation interventions."""

    @property
    def at(self) -> list[float]:
        """Times (in ms) at which this handler should fire."""

    def __call__(self, t: float, net: "Brian2Network") -> NetworkOperation:
        """Execute the event. Return objects to add/remove from the network."""


class Event(BaseModel):
    at: float  # time at which the simulation calls the Event (in ms)
    # function to call at time `at`; parameters are the time being called, and the network
    # returns NetworkOperation
    func: Callable[[float, "Brian2Network"], NetworkOperation]


class EdgeSynapses(BaseModel):
    """Synapses built from the edges of one edge population.

    Either the population's own synapses, between two `brian2_point` populations, or those
    that deliver replayed spikes: copies of some of its edges.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    edge_population: str
    synapses: brian2.Synapses
    # Synapse `k` copies circuit edge `edge_ids[k]`, which is how a connection override finds
    # it; None when synapse `k` is edge `k`, as for the population's own synapses.
    edge_ids: np.ndarray | None
    # The synaptic weights as the circuit defines them. Connection overrides scale these rather
    # than the current weights, so one override never compounds another.
    synapse_weights: brian2.Quantity

    def indices(self, edge_ids: np.ndarray) -> np.ndarray:
        """The indices of the synapses that copy `edge_ids`."""
        if self.edge_ids is None:
            return edge_ids
        return np.flatnonzero(np.isin(self.edge_ids, edge_ids))


class Brian2Network(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    # One NeuronGroup, spike monitor and, if recorded, state monitor per `brian2_point`
    # population, by population name.
    neurons: dict[str, brian2.NeuronGroup]
    synapses: list[EdgeSynapses]
    spike_monitors: dict[str, brian2.SpikeMonitor]
    state_monitors: dict[str, brian2.StateMonitor]
    inputs: list
    replay_synapses: list[EdgeSynapses]
    report_id_mappings: dict[str, np.ndarray]
    events: list[Event]


def _point_populations(circuit: bluepysnap.Circuit) -> list[str]:
    """The `brian2_point` node populations; any other node population must be `virtual`."""
    config = circuit.to_libsonata
    point = []
    for name in sorted(circuit.nodes.population_names):
        population_type = config.node_population_properties(name).type
        if population_type == BRIAN2_POINT:
            point.append(name)
        elif population_type != VIRTUAL:
            msg = (
                f"Node population `{name}` has type `{population_type}`; a Brian2 circuit has "
                f"`{BRIAN2_POINT}` and `{VIRTUAL}` populations only"
            )
            raise RuntimeError(msg)
    if not point:
        msg = f"A Brian2 circuit needs a `{BRIAN2_POINT}` population"
        raise RuntimeError(msg)
    return point


def _node_ids(simulation: bluepysnap.Simulation, node_set: str, population: str) -> np.ndarray:
    """The ids of the nodes of `population` in `node_set`.

    A node set that filters on a property `population` lacks selects none of its nodes, as in
    bluepysnap's queries over the whole circuit: e.g. an `mtype` node set and a virtual
    population.
    """
    nodes = simulation.circuit.nodes[population].to_libsonata
    ids = simulation.node_sets[node_set].get_ids(nodes, raise_missing_property=False)
    return np.asarray(ids, dtype=np.int64)


class CurrentStimulator(ABC):
    def __init__(self, config: libsonata.SimulationConfig.InputBase) -> None:
        """Ibid."""
        if config.compartment_set:
            msg = "`compartment_set` not supported"
            raise RuntimeError(msg)
        self.config = config

    def get_node_ids(self, simulation: bluepysnap.Simulation, population_name: str) -> np.ndarray:
        """Return the ids of the neurons of `population_name` that this stimulus applies to."""
        if self.config.node_set == "All":
            return np.arange(simulation.circuit.nodes[population_name].size)
        return _node_ids(simulation, self.config.node_set, population_name)

    def get_currents(self, dt: float, simulation_length: float) -> brian2.TimedArray:
        """Uses `_get_currents` to create a TimedArray to be used for simulation."""
        v = self._get_currents(dt, simulation_length)
        return brian2.TimedArray(v * brian2.units.nA, dt=dt * brian2.units.ms)

    @abstractmethod
    def _get_currents(self, dt: float, simulation_length: float) -> np.ndarray:
        """Get array of current values to be injected.

        Starts at t=0, each array element is the value at that time, the timestep is `dt`.
        """


class Linear(CurrentStimulator):
    """A continuous linear injection of current."""

    def _get_currents(self, dt: float, simulation_length: float) -> np.ndarray:
        n_total = math.ceil(simulation_length / dt) + 1
        ret = np.zeros(n_total, dtype=np.float32)
        n_delay = math.ceil(self.config.delay / dt)
        if self.config.delay + self.config.duration <= simulation_length:
            n_ramp = math.ceil((self.config.delay + self.config.duration) / dt) + 1
            amp_end = self.config.amp_end
        else:
            n_ramp = math.ceil((simulation_length - self.config.delay) / dt) + 1
            amp_end = self.config.amp_start + (
                simulation_length - self.config.delay
            ) / self.config.duration * (self.config.amp_end - self.config.amp_start)

        n_ramp = min(n_ramp, n_total - n_delay)
        ret[n_delay : (n_delay + n_ramp)] = np.linspace(self.config.amp_start, amp_end, n_ramp)
        return ret


class Pulse(CurrentStimulator):
    """Series of current pulse injections."""

    def _get_currents(self, dt: float, simulation_length: float) -> np.ndarray:
        n_total = math.ceil(simulation_length / dt) + 1
        ret = np.zeros(n_total, dtype=np.float32)

        n_delay = math.ceil(self.config.delay / dt)
        n_end = min(math.ceil((self.config.delay + self.config.duration) / dt), n_total)
        pulse_samples = math.ceil(self.config.width / dt)
        # `frequency` is in hertz, so a pulse train repeats every 1000 / frequency milliseconds.
        period_samples = math.ceil(MILLISECONDS_PER_SECOND / (self.config.frequency * dt))

        for start in range(n_delay, n_end, period_samples):
            end = min(start + pulse_samples, n_end)
            ret[start:end] = self.config.amp_start

        return ret


class Sinusoidal(CurrentStimulator):
    """A generated sinusoidal current."""

    def _get_currents(self, dt: float, simulation_length: float) -> np.ndarray:
        assert dt == self.config.dt, f"simulation dt: {dt} != input dt: {self.config.dt}"

        n_total = math.ceil(simulation_length / dt) + 1
        ret = np.zeros(n_total, dtype=np.float32)

        n_delay = math.ceil(self.config.delay / dt)
        n_end = min(math.ceil((self.config.delay + self.config.duration) / dt), n_total)

        # `frequency` is in hertz, so the time axis has to be seconds rather than milliseconds.
        t_seconds = np.arange(n_end - n_delay) * dt / MILLISECONDS_PER_SECOND
        ret[n_delay:n_end] = self.config.amp_start * np.sin(
            2 * np.pi * self.config.frequency * t_seconds
        )

        return ret


@singledispatch
def _create_input(conf: libsonata.SimulationConfig.InputBase) -> CurrentStimulator:
    """Fallback for unknown inputs."""
    msg = f"Unsupported input config: {type(conf)}"
    raise RuntimeError(msg)


STIMULATION_TYPES = {
    libsonata.SimulationConfig.Linear: Linear,
    libsonata.SimulationConfig.Pulse: Pulse,
    libsonata.SimulationConfig.Sinusoidal: Sinusoidal,
}

for type_, klass in STIMULATION_TYPES.items():
    _create_input.register(type_, klass)


def _convert_to_known_unit(v: str) -> brian2.Unit | int:
    """Convert a string unit to the brian2 equivalent."""
    if v == "1":  # unitless is `1` in brian2
        return int(v)
    if v not in KNOWN_UNITS:
        msg = f"Expecting a known brian2 unit, got: `{v}`"
        raise RuntimeError(msg)
    return getattr(brian2.units, v)


class NeuronParams(BaseModel):
    model: str = ""
    method: str = ""
    threshold: str = ""
    reset: str = ""
    refractory: str = ""

    @field_validator("model", mode="before")
    @classmethod
    def convert_list(cls, v: str | list) -> str:
        if isinstance(v, list):
            return "\n".join(v)
        return v


class FloatUnit(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    value: float
    unit: brian2.Unit | int

    def get(self) -> brian2.Quantity:
        return brian2.Quantity(self.value * self.unit)

    @model_validator(mode="before")
    @classmethod
    def convert(cls, v: tuple | list) -> dict:
        if not isinstance(v, (tuple, list)):
            msg = f"Unexpected FloatingUnit: `{v}`"
            raise TypeError(msg)
        return {"value": v[0], "unit": _convert_to_known_unit(v[1])}


def _convert_units(v: dict[str, str]) -> dict[str, brian2.Unit | int]:
    return {k: _convert_to_known_unit(unit) for k, unit in v.items()}


class NeuronTemplate(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    params: NeuronParams
    namespace: dict[str, FloatUnit] = {}
    # Per-node parameters, read from `/0/dynamics_params/<name>` of the nodes file.
    dynamics_params: dict[str, brian2.Unit | int] = {}
    initial: dict[str, FloatUnit] = {}

    @field_validator("dynamics_params", mode="before")
    @classmethod
    def convert_units(cls, v: dict[str, str]) -> dict[str, brian2.Unit | int]:
        return _convert_units(v)

    @model_validator(mode="after")
    def check_per_node_parameters(self) -> "NeuronTemplate":
        if both := sorted(set(self.dynamics_params) & set(self.namespace)):
            msg = f"Per-node parameters {both} must not also be in the template's `namespace`"
            raise ValueError(msg)
        return self


class SynapseParams(BaseModel):
    model: str = ""
    on_pre: str = ""
    delay: FloatUnit | None = None


class SynapseTemplate(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    params: SynapseParams
    # Per-edge values, read from `/0/dynamics_params/<name>` of the edges file, or `/0/<name>`
    # in circuits written before `dynamics_params` (e.g. the `/0/w` of FlyWire). `delay` is read
    # from the standard `/0/delay`.
    dynamics_params: dict[str, brian2.Unit | int] = {}

    @model_validator(mode="before")
    @classmethod
    def rename_dynamics(cls, v: dict) -> dict:
        """`dynamics` is the earlier name of `dynamics_params`."""
        if isinstance(v, dict) and "dynamics" in v:
            if "dynamics_params" in v:
                msg = "A synapse template has `dynamics_params` or `dynamics`, not both"
                raise ValueError(msg)
            v = {**v, "dynamics_params": v["dynamics"]}
            del v["dynamics"]
        return v

    @field_validator("dynamics_params", mode="before")
    @classmethod
    def convert_units(cls, v: dict[str, str]) -> dict[str, brian2.Unit | int]:
        return _convert_units(v)


def _template_path(models_dir: str, template: str) -> Path:
    """The file of a `json:<name>` model template: `<models_dir>/<name>.json`."""
    prefix, _, name = template.partition(":")
    if prefix != "json" or not name or re.search(r"[/\\]", name) or ".." in name:
        msg = f"Expecting a model template `json:<name>` naming a file, got `{template}`"
        raise RuntimeError(msg)
    if not models_dir:
        msg = f"No `point_neuron_models_dir` to find the model template `{template}` in"
        raise RuntimeError(msg)
    return Path(models_dir) / f"{name}.json"


def _population_template(
    population: libsonata.NodePopulation | libsonata.EdgePopulation,
) -> str:
    """The model template of a population, which is the same for all its nodes or edges."""
    if "model_template" in population.enumeration_names:
        templates = set(population.enumeration_values("model_template"))
    else:
        templates = set(population.get_attribute("model_template", population.select_all()))
    if len(templates) != 1:
        msg = f"Population `{population.name}` needs one model template, found: {sorted(templates)}"
        raise RuntimeError(msg)
    return next(iter(templates))


def _get_close_spikes(ids: np.ndarray, times: np.ndarray, window: float) -> np.ndarray:
    """Return mask of spikes where the same cell has another spike within `window`.

    Only the 2nd spike will be marked as `close`
    """
    order = np.lexsort((times, ids))
    ids_sorted = ids[order]
    times_sorted = times[order]

    mask = np.zeros(len(ids), dtype=bool)
    mask[1:] = (ids_sorted[:-1] == ids_sorted[1:]) & (np.diff(times_sorted) <= window)

    result_mask = np.empty(len(ids), dtype=bool)
    result_mask[order] = mask
    return result_mask


def _edge_values(
    edge_pop: libsonata.EdgePopulation, name: str, selection: libsonata.Selection
) -> np.ndarray:
    """The values of the template's per-edge `name` for the edges in `selection`."""
    if name != "delay" and name in edge_pop.dynamics_attribute_names:
        return edge_pop.get_dynamics_attribute(name, selection)
    return edge_pop.get_attribute(name, selection)


def _build_synapses(
    source: brian2.NeuronGroup | brian2.SpikeGeneratorGroup,
    target: brian2.NeuronGroup,
    synapse_template: SynapseTemplate,
    edge_pop: libsonata.EdgePopulation,
    selection: libsonata.Selection,
) -> brian2.Synapses:
    """Create, connect, and configure a brian2.Synapses object from an edge population.

    Args:
        source: The presynaptic group (NeuronGroup or SpikeGeneratorGroup).
        target: The postsynaptic NeuronGroup.
        synapse_template: Template defining synapse model, on_pre, delay, and dynamics_params.
        edge_pop: The libsonata EdgePopulation to read connectivity and attributes from.
        selection: The libsonata Selection specifying which edges to instantiate.

    Returns:
        A fully configured brian2.Synapses object.
    """
    src = edge_pop.source_nodes(selection).flatten()
    tgt = edge_pop.target_nodes(selection).flatten()

    # Note: brian2 allows multiple synapses between two neurons, but all blocks
    # need to have the same connection count (ie: `syn.connect(..., n=2)`
    # for 2 connections; thus, one would have to group the src, tgt connections by
    # count, and then parameterize them that way.
    # For now, we only support single connections.
    assert not pd.DataFrame({"src": src, "tgt": tgt}).duplicated().any(), (
        "Multiple synapses per connection, not currently supported"
    )

    syn = brian2.Synapses(
        source,
        target,
        model=synapse_template.params.model,
        on_pre=synapse_template.params.on_pre,
    )

    syn.connect(i=np.array(src, np.int64), j=np.array(tgt, np.int64))
    syn.pre.delay = (
        0.0 * brian2.units.ms
        if synapse_template.params.delay is None
        else synapse_template.params.delay.get()
    )

    # Per-edge values, including a per-edge `delay`, replace the template's.
    for name, unit in synapse_template.dynamics_params.items():
        setattr(syn, name, _edge_values(edge_pop, name, selection) * unit)

    return syn


def _replayed_spikes(
    name: str, input_: bluepysnap.input.SynapseReplay, population_name: str, dt: float
) -> tuple[np.ndarray, np.ndarray]:
    """The node ids and times of the spikes of `population_name` that input `name` replays.

    Spike times are absolute: those outside `[delay, delay + duration)` are dropped, as are the
    spikes of a node closer than `dt` to its previous one.
    """
    spikes = input_.reader[population_name].get_dict()
    ids, times = spikes["node_ids"], spikes["timestamps"]
    start, stop = input_.delay, input_.delay + input_.duration
    in_window = (start <= times) & (times < stop)
    ids, times = ids[in_window], times[in_window]
    if not len(times):
        # E.g. spike times written relative to the input's start, which older runners shifted.
        L.warning(
            "Input `%s`: no spikes of `%s` in [%s, %s) ms.", name, population_name, start, stop
        )

    mask = np.invert(_get_close_spikes(ids, times, window=dt))
    L.debug(
        "Removing %d spikes of %d since they overlap within window dt=%f",
        len(mask) - np.sum(mask),
        len(mask),
        dt,
    )
    ids, times = ids[mask], times[mask]

    L.info(
        "Replaying %d spikes from population `%s`, node_set: `%s`",
        len(times),
        population_name,
        input_.node_set,
    )
    return ids, times


def _get_spike_replay(
    simulation: bluepysnap.Simulation,
    name: str,
    input_: bluepysnap.input.SynapseReplay,
    neurons: dict[str, brian2.NeuronGroup],
    synapse_templates: dict[str, SynapseTemplate],
) -> tuple[list[brian2.Group], list[EdgeSynapses]]:
    """Create SpikeGeneratorGroups from a spike file and the network connectivity.

    The spikes of each population of the file are delivered through every edge population
    that leaves it, to the targets in the input's `node_set`. Spike times are absolute: those
    outside `[delay, delay + duration)` are dropped.

    Unfortunately, a new set of synapses needs to be created, and
    network connectivity needs to be recreated - one cannot piggy-back on the
    existing network. They are returned with the edges they copy, so that connection
    overrides can reach them as they reach the network's own synapses.
    """
    circuit = simulation.circuit
    objects: list[brian2.Group] = []
    replays: list[EdgeSynapses] = []
    for population_name in sorted(input_.reader.get_population_names()):
        if population_name not in circuit.nodes.population_names:
            msg = f"Spike file population `{population_name}` is not a node population"
            raise RuntimeError(msg)

        ids, times = _replayed_spikes(name, input_, population_name, simulation.run.dt)
        generator = None
        for edge_name in sorted(circuit.edges.population_names):
            edges = circuit.edges[edge_name]
            if edges.source.name != population_name:
                continue
            edge_pop = edges.to_libsonata
            target_ids = _node_ids(simulation, input_.node_set, edges.target.name)
            selection = edge_pop.efferent_edges(np.unique(ids)) & edge_pop.afferent_edges(
                target_ids
            )
            if not selection:
                continue

            if generator is None:
                generator = brian2.SpikeGeneratorGroup(
                    circuit.nodes[population_name].size,
                    indices=ids,
                    times=times * brian2.units.ms,
                )
                objects.append(generator)

            synapses = _build_synapses(
                source=generator,
                target=neurons[edges.target.name],
                synapse_template=synapse_templates[edge_name],
                edge_pop=edge_pop,
                selection=selection,
            )
            objects.append(synapses)
            replays.append(
                EdgeSynapses(
                    edge_population=edge_name,
                    synapses=synapses,
                    # `_build_synapses` connects the edges in the order `flatten` lists them.
                    edge_ids=selection.flatten(),
                    synapse_weights=synapses.w[:].copy(),
                )
            )

    return objects, replays


class Inputs:
    def __init__(self, simulation: bluepysnap.Simulation) -> None:
        """Ibid."""
        self.simulation = simulation
        # `injectors` need the `I_inj` variable in the template, and require that
        # the equations of NeuronGroup includes changes
        self._injectors = {
            name: _create_input(input_)
            for name, input_ in self.simulation.inputs.items()
            if type(input_) in STIMULATION_TYPES
        }

    def warn_unselected(self, point_populations: list[str]) -> None:
        """Warn of each injection whose node set holds no point neuron, so injects nothing.

        E.g. a node set of virtual nodes only: they have no membrane to inject into.
        """
        for name, injection in self._injectors.items():
            if not any(
                injection.get_node_ids(self.simulation, population).size
                for population in point_populations
            ):
                L.warning(
                    "Input `%s`: node set `%s` holds no point neuron, so it injects no current.",
                    name,
                    injection.config.node_set,
                )

    def update_model_and_get_stims(
        self, model: str, population_name: str, neuron_count: int
    ) -> tuple[str, dict, dict]:
        """Update model from template with requirements for Inputs.

        Strategy is to create "injectors" which are `brian2.TimedArray`'s with the values
        that are played to the particular neurons.  The neurons use an `indicator` which
        is a boolean mask where `True` is set if the particular neuron is set.

        Thus, the memory usage is O(Neurons_count + simulation_duration / dt) per input
        """
        if "I_inj" not in model:
            msg = f"Missing `I_inj` in equations: {model}; needed for current injection"
            raise RuntimeError(msg)

        model = re.sub(r".*I_inj\s*:\s*amp.*", "", model)

        lines = []
        objs = {}
        indicators = {}
        seen_node_set = {}
        injection_sum = "\nI_inj = 0 * amp"
        for i, injection in enumerate(self._injectors.values()):
            if injection.config.node_set in seen_node_set:
                objs[
                    f"stim{seen_node_set[injection.config.node_set]}"
                ].values += injection.get_currents(  # ruff: ignore[pandas-use-of-dot-values]
                    self.simulation.dt, self.simulation.run.tstop
                ).values
                continue

            idx = injection.get_node_ids(self.simulation, population_name)
            if not idx.size:
                continue

            injection_sum += f" + I_inj{i}"
            lines.extend(
                (
                    f"I_inj{i} = stim{i}(t) * is_stimulated{i} : amp",
                    f"is_stimulated{i} : 1",
                )
            )
            mask = np.zeros((neuron_count,), dtype=bool)
            mask[idx] = True
            indicators[f"is_stimulated{i}"] = mask
            objs[f"stim{i}"] = injection.get_currents(self.simulation.dt, self.simulation.run.tstop)
            seen_node_set[injection.config.node_set] = i

        model += "\n" + "\n".join(lines) + injection_sum + ": amp\n"

        return model, objs, indicators


def _get_non_current_inputs(
    simulation: bluepysnap.Simulation,
    neurons: dict[str, brian2.NeuronGroup],
    synapse_templates: dict[str, SynapseTemplate],
) -> tuple[list[brian2.Group], list[EdgeSynapses]]:
    """Filter inputs that are known from the SONATA config, return simulatable brian objects."""
    inputs = []
    replay_synapses = []
    for name, input_ in simulation.inputs.items():
        if isinstance(input_, bluepysnap.input.SynapseReplay):
            objects, replays = _get_spike_replay(
                simulation, name, input_, neurons, synapse_templates
            )
            inputs += objects
            replay_synapses += replays
        elif isinstance(input_, libsonata.SimulationConfig.Poisson):
            pass
        elif type(input_) not in STIMULATION_TYPES:
            msg = f"Input {name} of type: `{type(input_)}` is not currently supported."
            raise RuntimeError(msg)

    return inputs, replay_synapses


def _soma_reports(
    simulation: bluepysnap.Simulation,
) -> dict[str, libsonata.SimulationConfig.Report]:
    """The enabled soma reports of `simulation`, which are the only reports supported.

    They record `brian2_point` populations: a report whose `cells` selects virtual nodes is
    refused. A report without `cells` records the point neurons of the simulation's `node_set`,
    which may hold virtual nodes too.
    """
    circuit = simulation.circuit
    # libsonata gives a report without `cells` the simulation's `node_set`, so only the JSON
    # tells whether the report names its own.
    report_cells = {
        name: report.get("cells")
        for name, report in json.loads(simulation.to_libsonata.expanded_json)
        .get("reports", {})
        .items()
    }
    point = _point_populations(circuit)
    virtual = [name for name in circuit.nodes.population_names if name not in point]
    reports = {}
    for name, report in simulation.reports.items():
        if not isinstance(report, bluepysnap.frame_report.SomaReport):
            msg = f"`{type(report)}` report type not handled, named {name}"
            raise TypeError(msg)
        config = report.to_libsonata
        if config.sections != libsonata.SimulationConfig.Report.Sections.soma:
            msg = f"only sections == `soma` is supported, found: `{config.sections}`"
            raise RuntimeError(msg)
        if config.variable_name != "v":
            msg = "`variable_name`s other than `v` are not supported"
            raise RuntimeError(msg)
        if config.dt != simulation.run.dt:
            msg = "`dt` other than simulation.run.dt are not supported"
            raise RuntimeError(msg)
        if not config.enabled:
            L.warning("Skipping report: `%s` since not enabled", name)
            continue
        if (cells := report_cells.get(name)) and (
            recorded := [p for p in virtual if _node_ids(simulation, cells, p).size]
        ):
            msg = f"Report `{name}` records the virtual population(s) {recorded}"
            raise RuntimeError(msg)
        reports[name] = config
    return reports


def _report_node_ids(
    simulation: bluepysnap.Simulation,
    config: libsonata.SimulationConfig.Report,
    population_name: str,
) -> np.ndarray:
    """The ids of the nodes of `population_name` that a report records, sorted."""
    if node_set := config.cells or simulation.to_libsonata.node_set:
        return np.sort(_node_ids(simulation, node_set, population_name))
    return np.arange(simulation.circuit.nodes[population_name].size)


def _get_reports(
    simulation: bluepysnap.Simulation, neurons: dict[str, brian2.NeuronGroup]
) -> tuple[dict[str, brian2.StateMonitor], dict[str, np.ndarray]]:
    """Get voltage reports: one StateMonitor per population, of the neurons any report records."""
    reports = _soma_reports(simulation)
    monitors = {}
    id_mappings = {}
    for population_name, group in neurons.items():
        ids = np.unique(
            np.concatenate(
                [np.empty(0, dtype=np.int64)]
                + [_report_node_ids(simulation, c, population_name) for c in reports.values()]
            )
        )
        if not ids.size:
            continue
        id_mapping = np.zeros(ids[-1] + 1, dtype=np.min_scalar_type(ids[-1]))
        id_mapping[ids] = np.arange(len(ids))
        monitors[population_name] = brian2.StateMonitor(group, ["v"], record=ids)
        id_mappings[population_name] = id_mapping
    return monitors, id_mappings


def _write_spikes(
    filepath: Path,
    spikes: dict[str, tuple[np.ndarray, np.ndarray]],
    sorting: str = "by_time",
    unit: str = "ms",
) -> Path:
    """Write spikes to an HDF5 file, one group per population.

    Args:
        filepath: Path to the HDF5 file to be created or overwritten.
        spikes: `(timestamps, node_ids)` of the spikes, by node population name.
        sorting: Sorting of the spikes. Can be "none", "by_id", or "by_time".
        unit: Unit of the timestamps.
    """
    string_dtype = h5py.special_dtype(vlen=str)
    sorting_dict = {"none": 0, "by_id": 1, "by_time": 2}
    sorting_type = h5py.enum_dtype(sorting_dict)
    sorting_value = sorting_dict[sorting]

    with h5py.File(filepath, "w") as h5f:
        h5f.create_group("spikes")
        for population_name, (timestamps, node_ids) in spikes.items():
            L.info("Writing %d spikes of `%s` to %s", len(timestamps), population_name, filepath)
            assert len(timestamps) == len(node_ids)
            if sorting == "by_time":
                idx = np.argsort(timestamps)
            elif sorting == "by_id":
                idx = np.argsort(node_ids)
            else:
                idx = np.arange(len(timestamps))

            gpop_spikes = h5f.create_group(f"/spikes/{population_name}")
            gpop_spikes.attrs.create("sorting", data=sorting_value, dtype=sorting_type)
            dtimestamps = gpop_spikes.create_dataset(
                "timestamps", data=np.asarray(timestamps)[idx], dtype=np.double
            )
            dtimestamps.attrs.create("units", data=unit, dtype=string_dtype)
            gpop_spikes.create_dataset("node_ids", data=np.asarray(node_ids)[idx], dtype=np.uint64)

    return filepath


def _create_neurons(
    simulation: bluepysnap.Simulation, inputs: Inputs
) -> dict[str, brian2.NeuronGroup]:
    """Create one NeuronGroup per `brian2_point` population of the SONATA simulation config.

    `virtual` populations get no NeuronGroup: they only emit replayed spikes.
    *All* neurons are loaded, not just the ones in the simulation_config::node_set
    """
    circuit = simulation.circuit
    config = circuit.to_libsonata
    neurons = {}
    for population_name in _point_populations(circuit):
        population = circuit.nodes[population_name].to_libsonata
        L.info("Loading neuron population: `%s`, with %d ids", population_name, population.size)

        template_path = _template_path(
            config.node_population_properties(population_name).point_neuron_models_dir,
            _population_template(population),
        )
        template = NeuronTemplate.model_validate_json(template_path.read_text())

        model, stims, indicators = inputs.update_model_and_get_stims(
            template.params.model, population_name, population.size
        )

        group = brian2.NeuronGroup(
            N=population.size,
            name=population_name,
            model=model,
            method=template.params.method,
            threshold=template.params.threshold,
            reset=template.params.reset,
            refractory=template.params.refractory,
            namespace={**{k: v.get() for k, v in template.namespace.items()}, **stims},
        )

        selection = population.select_all()
        for name, unit in template.dynamics_params.items():
            setattr(group, name, population.get_dynamics_attribute(name, selection) * unit)

        for name, value in template.initial.items():
            setattr(group, name, value.get())

        # After the template's own initial values, not before: a template that specifies `v`
        # would otherwise overwrite this, leaving the simulation config's Initial Voltage with
        # no effect.
        group.v = simulation.conditions.v_init * brian2.units.mV

        for name, value in indicators.items():
            setattr(group, name, value)

        neurons[population_name] = group

    return neurons


def _create_synapses(
    circuit: bluepysnap.Circuit, neurons: dict[str, brian2.NeuronGroup]
) -> tuple[list[EdgeSynapses], dict[str, SynapseTemplate]]:
    """Create the synapses of the circuit, and return the synapse template of each population.

    The edges between `brian2_point` populations are all instantiated; those that leave a
    `virtual` population only carry replayed spikes, see `_get_spike_replay`.
    """
    config = circuit.to_libsonata
    synapses = []
    templates = {}
    for edge_name in sorted(circuit.edges.population_names):
        edges = circuit.edges[edge_name]
        edge_pop = edges.to_libsonata
        source, target = edges.source.name, edges.target.name
        if target not in neurons:
            msg = (
                f"Edge population `{edge_name}` ends on `{target}`, which is not a "
                f"`{BRIAN2_POINT}` population"
            )
            raise RuntimeError(msg)

        template_path = _template_path(
            config.edge_population_properties(edge_name).point_neuron_models_dir,
            _population_template(edge_pop),
        )
        templates[edge_name] = SynapseTemplate.model_validate_json(template_path.read_text())

        if source not in neurons:
            L.info(
                "Edge population `%s` leaves virtual `%s`: only replayed spikes use it",
                edge_name,
                source,
            )
            continue

        L.info("Loading synapses: `%s` with %d synapses", edge_name, edge_pop.size)
        syn = _build_synapses(
            source=neurons[source],
            target=neurons[target],
            synapse_template=templates[edge_name],
            edge_pop=edge_pop,
            selection=edge_pop.select_all(),
        )
        synapses.append(
            EdgeSynapses(
                edge_population=edge_name,
                synapses=syn,
                edge_ids=None,
                # A copy: `w[:]` is a view, which would follow the overrides it is meant to
                # anchor.
                synapse_weights=syn.w[:].copy(),
            )
        )

    return synapses, templates


class ConnectionOverride:
    def __init__(
        self, config: libsonata.SimulationConfig.ConnectionOverride, sim_config_path: Path
    ) -> None:
        """Ibid."""
        if config.spont_minis is not None:
            msg = "connection_overrides::spont_minis is not supported"
            raise RuntimeError(msg)
        if config.synapse_configure is not None:
            msg = "connection_overrides::synapse_configure is not supported"
            raise RuntimeError(msg)
        if config.modoverride is not None:
            msg = "connection_overrides::modoverride is not supported"
            raise RuntimeError(msg)
        if config.neuromodulation_dtc is not None:
            msg = "connection_overrides::neuromodulation_dtc is not supported"
            raise RuntimeError(msg)
        if config.neuromodulation_strength is not None:
            msg = "connection_overrides::neuromodulation_strength is not supported"
            raise RuntimeError(msg)

        self.config = config
        self.sim_config_path = sim_config_path

    @property
    def at(self) -> list[float]:
        """Time at which the override should start, in ms."""
        return [self.config.delay]

    def __call__(self, _t: float, net: Brian2Network) -> NetworkOperation:
        L.debug(
            "Connection override(%s): %s -> %s: weight: %s, synapse_delay_override: %s",
            self.config.name,
            self.config.source,
            self.config.target,
            self.config.weight,
            self.config.synapse_delay_override,
        )
        simulation = bluepysnap.Simulation(self.sim_config_path)
        circuit = simulation.circuit

        # The synapses of every edge population between `source` and `target`, including the
        # copies that deliver replayed spikes.
        for edge_name in circuit.edges.population_names:
            synapses = [
                s for s in (*net.synapses, *net.replay_synapses) if s.edge_population == edge_name
            ]
            if not synapses:
                continue
            edges = circuit.edges[edge_name]
            src_ids = _node_ids(simulation, self.config.source, edges.source.name)
            tgt_ids = _node_ids(simulation, self.config.target, edges.target.name)
            if not (src_ids.size and tgt_ids.size):
                continue
            edge_ids = edges.to_libsonata.connecting_edges(src_ids, tgt_ids).flatten()
            for s in synapses:
                self._apply(s.synapses, s.synapse_weights, s.indices(edge_ids))

        return NetworkOperation(add=[], remove=[])

    def _apply(
        self, synapses: brian2.Synapses, weights: brian2.Quantity, indices: np.ndarray
    ) -> None:
        """Override the synapses at `indices`, whose circuit weights are `weights`."""
        if self.config.weight is not None:
            # SONATA's `weight` is a factor on each synapse's own weight, not a weight: 0
            # disconnects, and 1 restores the circuit's weight whatever came before.
            synapses.w[indices] = self.config.weight * weights[indices]

        if self.config.synapse_delay_override is not None:
            synapses.delay[indices] = self.config.synapse_delay_override * brian2.units.ms


class InputPoisson:
    def __init__(self, config: libsonata.SimulationConfig.Poisson, sim_config_path: Path) -> None:
        """Ibid."""
        if config.compartment_set:
            msg = "`compartment_set` not supported"
            raise RuntimeError(msg)
        self.config = config
        self.sim_config_path = sim_config_path
        # the __call__should happen twice, once to create the stimuli (at `delay`),
        # and once to stop it (at `delay + duration`)
        self._inputs = []

    @property
    def at(self) -> list[float]:
        """Time at which the Poisson stimulus should start and end, in ms."""
        return [self.config.delay, self.config.delay + self.config.duration]

    def __call__(self, t: float, net: Brian2Network) -> NetworkOperation:
        if not self._inputs:
            L.debug(
                "Adding InputPoisson: %s: rate: %f weight: %f",
                self.config.node_set,
                self.config.rate,
                self.config.weight,
            )
            assert self.config.delay <= t <= self.config.delay + self.config.duration
            simulation = bluepysnap.Simulation(self.sim_config_path)

            # a stimulus without duration is added and removed before it could ever run
            for population_name, group in net.neurons.items():
                node_ids = _node_ids(simulation, self.config.node_set, population_name)
                if not node_ids.size or self.config.duration <= 0:
                    continue
                # One Poisson source per targeted neuron, wired one-to-one onto it. A
                # PoissonInput can only target a contiguous range of neurons, and one per range
                # costs seconds and memory each: FlyWire's olfactory node set alone has 2,220
                # ranges.
                sources = brian2.PoissonGroup(
                    node_ids.size, rates=self.config.rate * brian2.units.Hz
                )
                kicks = brian2.Synapses(
                    sources,
                    group,
                    on_pre="v_post += weight",
                    namespace={"weight": self.config.weight * brian2.units.mV},
                )
                kicks.connect(i=np.arange(node_ids.size), j=node_ids)
                self._inputs.extend((sources, kicks))

            return NetworkOperation(add=list(self._inputs), remove=[])

        assert self.config.delay + self.config.duration <= t
        L.debug(
            "Removing InputPoisson: %s: (delay: %s, duration: %s): rate: %f weight: %f",
            self.config.node_set,
            self.config.delay,
            self.config.duration,
            self.config.rate,
            self.config.weight,
        )
        ret = NetworkOperation(add=[], remove=self._inputs)
        self._inputs = []
        return ret


def _gather_connection_overrides(simulation: bluepysnap.Simulation) -> list[Event]:
    """Get `connection_overrides` SONATA configuration blocks and make Events."""
    ret = []

    for connection_override in simulation.to_libsonata.connection_overrides():
        co = ConnectionOverride(connection_override, Path(simulation._simulation_config_path))  # ruff: ignore[private-member-access]
        ret.extend(Event(at=at, func=co) for at in co.at)

    return ret


def _gather_poisson(simulation: bluepysnap.Simulation) -> list[Event]:
    ret = []
    for input_ in simulation.inputs.values():
        if isinstance(input_, libsonata.SimulationConfig.Poisson):
            pi = InputPoisson(input_, Path(simulation._simulation_config_path))  # ruff: ignore[private-member-access]
            ret.extend(Event(at=at, func=pi) for at in pi.at)

    return ret


def _build_brian2_network(simulation: bluepysnap.Simulation) -> Brian2Network:
    """Create a Brian2 network from a SONATA configuration."""
    brian2.defaultclock.dt = simulation.run.dt * brian2.units.ms
    brian2.seed(simulation.run.random_seed)

    current_inputs = Inputs(simulation)
    current_inputs.warn_unselected(_point_populations(simulation.circuit))
    events = _gather_connection_overrides(simulation) + _gather_poisson(simulation)

    neurons = _create_neurons(simulation, current_inputs)

    synapses, synapse_templates = _create_synapses(simulation.circuit, neurons)

    spike_monitors = {name: brian2.SpikeMonitor(group) for name, group in neurons.items()}

    state_monitors, report_id_mappings = _get_reports(simulation, neurons)

    inputs, replay_synapses = _get_non_current_inputs(simulation, neurons, synapse_templates)

    return Brian2Network(
        neurons=neurons,
        synapses=synapses,
        spike_monitors=spike_monitors,
        state_monitors=state_monitors,
        inputs=inputs,
        replay_synapses=replay_synapses,
        report_id_mappings=report_id_mappings,
        events=events,
    )


def _write_soma_report(
    h5f: h5py.File,
    population_name: str,
    node_ids: np.ndarray,
    values: np.ndarray,
    unit: brian2.units.Unit,
    start: float,
    end: float,
    dt: float,
) -> None:
    """Write the soma report of one population in SONATA format, to the open report file.

    SONATA reports are end-exclusive: libsonata reads frames at `start + k * dt` for `t < end`,
    so a window holds `(end - start) / dt` frames. Both ends are rounded to the nearest sample
    rather than floored and ceiled, since e.g. `0.3 / 0.1 == 2.9999999999999996`, and the
    mapping records the times of the frames actually written.
    """
    first = round(start / dt)
    last = min(round(end / dt), values.shape[1])
    values = values[:, first:last]
    string_dtype = h5py.special_dtype(vlen=str)
    g = h5f.create_group(f"/report/{population_name}")
    g.create_dataset("data", data=values.T / unit, dtype=np.float32).attrs.create(
        "units", data=str(unit), dtype=string_dtype
    )
    mapping = h5f.create_group(f"/report/{population_name}/mapping")
    mapping.create_dataset("node_ids", data=node_ids, dtype=np.uint64)
    mapping.create_dataset("index_pointers", data=np.arange(values.shape[0] + 1), dtype=np.uint64)
    mapping.create_dataset("element_ids", data=np.zeros(values.shape[0]), dtype=np.uint32)
    mapping.create_dataset("time", data=(first * dt, last * dt, dt), dtype=np.double).attrs.create(
        "units", data="ms", dtype=string_dtype
    )


def _write_reports(simulation: bluepysnap.Simulation, net: Brian2Network) -> None:
    """Write all reports configured in `simulation`, one group per population in each file."""
    L.debug("Writing reports")
    output_dir = Path(simulation.output.output_dir)
    output_dir.mkdir(exist_ok=True, parents=True)

    L.info("Neurons spiked %d times", sum(len(m.i[:]) for m in net.spike_monitors.values()))
    Path(simulation.output.spikes_file).parent.mkdir(exist_ok=True, parents=True)
    _write_spikes(
        filepath=simulation.output.spikes_file,
        spikes={
            name: (monitor.t[:] / brian2.units.ms, monitor.i[:])
            for name, monitor in net.spike_monitors.items()
        },
    )

    for config in _soma_reports(simulation).values():
        Path(config.file_name).parent.mkdir(exist_ok=True, parents=True)
        with h5py.File(config.file_name, "w") as h5f:
            for population_name, monitor in net.state_monitors.items():
                ids = _report_node_ids(simulation, config, population_name)
                if not ids.size:
                    continue
                _write_soma_report(
                    h5f,
                    population_name,
                    ids,
                    monitor.v[net.report_id_mappings[population_name][ids], :],
                    unit=brian2.units.mV,
                    start=config.start_time,
                    end=min(config.end_time, simulation.run.tstop),
                    dt=simulation.run.dt,
                )


class SimulationProgress:
    """Print the simulation's progress the way neurodamus does.

    A line such as `[t=450.00] Completed 45% ETA: 0:00:12` goes to stdout at most every
    `period` seconds of wall time, and always once the end is reached. The run is split into
    one `network.run` per interval between events, and brian2 reports each of those as a
    fraction of its own interval, so this is handed to every one of them as their `report`
    and turns that fraction back into the time through the whole simulation.

    Each update is a line of its own, where neurodamus redraws one with a carriage return:
    the job log is read a line at a time, so a redrawn line would only show up once the next
    update had started it.
    """

    def __init__(self, tstop: float, period: float) -> None:
        """Ibid."""
        self.tstop = tstop
        self.period = period
        self._wall_start = time.monotonic()
        self._last_report = -math.inf

    def __call__(
        self,
        _elapsed: brian2.Quantity,
        completed: float,
        start: brian2.Quantity,
        duration: brian2.Quantity,
    ) -> None:
        """Brian2's `report` callable, called at the start, end and every report period."""
        now = time.monotonic()
        t = float((start + completed * duration) / brian2.units.ms)
        if t <= 0:
            # Building and compiling what runs from t=0 can take longer than simulating it, and
            # would otherwise inflate the first estimates of the time remaining.
            self._wall_start = now
            return

        finished = math.isclose(t, self.tstop) or t > self.tstop
        if not finished and now - self._last_report < self.period:
            return

        self._last_report = now
        remaining = 0.0 if finished else (now - self._wall_start) * (self.tstop / t - 1)
        print(  # ruff: ignore[print]
            f"[t={t:5.2f}] Completed {t * 100 / self.tstop:2.0f}% "
            f"ETA: {timedelta(seconds=int(remaining))}",
            flush=True,
        )


def run_sonata_brian2_trial(
    simulation_config_path: Path, *, profile: bool = False
) -> Brian2Network:
    """Run the simulation of `simulation_config_path`, write its outputs, return the network."""
    simulation = bluepysnap.Simulation(simulation_config_path)

    brian2.start_scope()
    net = _build_brian2_network(simulation)

    network = brian2.Network(
        *net.neurons.values(),
        *(s.synapses for s in net.synapses),
        *net.spike_monitors.values(),
        *net.inputs,
        *net.state_monitors.values(),
    )

    L.info(
        "Running simulation with `%s` backend",
        brian2.prefs.codegen.target,
    )

    L.info("Running simulation")

    # A stable sort: events due at the same time keep their config order, as in neurodamus.
    queue = deque(sorted(net.events, key=lambda event: event.at))

    progress = SimulationProgress(simulation.run.tstop, period=PROGRESS_REPORT_PERIOD_SECONDS)
    current_t = 0.0
    while current_t < simulation.run.tstop:
        next_t = min(queue[0].at, simulation.run.tstop) if queue else simulation.run.tstop
        network.run(
            (next_t - current_t) * brian2.units.ms,
            profile=profile,
            report=progress,
            report_period=progress.period * brian2.units.second,
        )
        current_t = next_t

        while queue and queue[0].at <= current_t:
            event = queue.popleft()
            ops = event.func(current_t, net)
            if ops.add:
                network.add(*ops.add)
            if ops.remove:
                network.remove(*ops.remove)

    _write_reports(simulation, net)

    if profile:
        print(brian2.profiling_summary(net=network))  # ruff: ignore[print]
    return net


@click.group()
def cli() -> None:
    pass


@cli.command()
@click.option("--simulation-path", type=REQUIRED_PATH)
@click.option("--profile", is_flag=True, help="Turn on internal brian2 profiling")
@click.option("-v", "--verbose", count=True, help="Increase verbosity (-v for INFO, -vv for DEBUG)")
def sonata_simulation(
    simulation_path: str,
    verbose: int,
    *,
    profile: bool,
) -> None:

    log_level = [logging.WARNING, logging.INFO, logging.DEBUG][min(verbose, 2)]
    logging.basicConfig(level=log_level, force=True)
    if verbose > 1:
        brian2.BrianLogger.log_level_debug()

    run_sonata_brian2_trial(Path(simulation_path), profile=profile)


def _init_entitysdk_client(
    virtual_lab_id: uuid.UUID,
    project_id: uuid.UUID,
    environment: str,
    persistent_token_id: str,
) -> Client:
    project_context = ProjectContext(
        virtual_lab_id=virtual_lab_id,
        project_id=project_id,
    )
    token_manager = TokenFromFunction(
        partial(
            get_token,
            environment=DeploymentEnvironment(environment),
            auth_mode=AuthMode.persistent_token,
            persistent_token_id=persistent_token_id,
        ),
    )
    local_store = None
    if "LOCAL_STORE_PREFIX" in os.environ:
        local_store = LocalAssetStore(prefix=Path(os.environ["LOCAL_STORE_PREFIX"]))

    return Client(
        project_context=project_context,
        environment=environment,
        token_manager=token_manager,
        local_store=local_store,
    )


@contextlib.contextmanager
def activity_wrapper(
    entitysdk_client: Client,
    activity_id: uuid.UUID,
    activity_type: type[Activity],
) -> Generator[None, None, None]:
    """Ensure that the activity status is updated correctly in entitycore."""

    def _update_activity_status(attrs: dict) -> None:
        """Update activity status."""
        entitysdk_client.update_entity(
            entity_id=activity_id,
            entity_type=activity_type,
            attrs_or_entity=attrs,
        )

    _update_activity_status({"status": ActivityStatus.running})
    try:
        yield
    except Exception:
        _update_activity_status({"status": ActivityStatus.error, "end_time": datetime.now(tz=UTC)})
        raise  # re-raise the exception so that it can be handled by the job wrapper
    else:
        _update_activity_status({"status": ActivityStatus.done, "end_time": datetime.now(tz=UTC)})


def sonata_main(
    *,
    client: Client,
    simulation_id: uuid.UUID,
    simulation_execution_id: uuid.UUID,
    workdir: Path,
    profile: bool,
) -> None:
    L.info("Loading simulation %s", simulation_id)
    model = client.get_entity(entity_id=simulation_id, entity_type=models.Simulation)
    simulation_config_file = stage_simulation(
        client=client,
        model=model,
        output_dir=workdir,
        circuit_config_path=None,
        override_results_dir=workdir,
    )

    with activity_wrapper(
        entitysdk_client=client,
        activity_id=simulation_execution_id,
        activity_type=models.SimulationExecution,
    ):
        run_sonata_brian2_trial(simulation_config_file, profile=profile)

    L.info("Registering simulation result")
    L.info("Uploading assets for simulation")
    simulation_config = libsonata.SimulationConfig.from_file(simulation_config_file)

    simulation_result = register_simulation_results(
        client=client,
        simulation_id=simulation_id,
        spike_report_file=Path(simulation_config.output.spikes_file),
        voltage_report_files=[
            Path(simulation_config.report(name).file_name)
            for name in simulation_config.list_report_names
        ],
        name="Simulation result",
        description="Simulation result",
    )
    assert simulation_result.id

    L.info("Updating simulation execution")
    client.update_entity(
        entity_id=simulation_execution_id,
        entity_type=models.SimulationExecution,
        attrs_or_entity={
            "used_ids": [simulation_id],
            "generated_ids": [simulation_result.id],
            "end_time": datetime.now(UTC),
            "status": ActivityStatus.done,
        },
    )

    L.info("Process completed!")


@cli.command()
@click.option("--virtual-lab-id", type=click.UUID)
@click.option("--project-id", type=click.UUID)
@click.option("--simulation-id", type=click.UUID)
@click.option("--simulation-execution-id", type=click.UUID)
@click.option("--profile", is_flag=True, help="Turn on internal brian2 profiling")
@click.option("-v", "--verbose", count=True, help="Increase verbosity (-v for INFO, -vv for DEBUG)")
def sonata_simulation_task(
    virtual_lab_id: uuid.UUID,
    project_id: uuid.UUID,
    simulation_id: uuid.UUID,
    simulation_execution_id: uuid.UUID,
    *,
    profile: bool,
    verbose: int,
) -> None:

    log_level = [logging.WARNING, logging.INFO, logging.DEBUG][min(verbose, 2)]
    logging.basicConfig(level=log_level, force=True)
    # This module's own messages say which phase a job is in - on FlyWire, staging, building and
    # compiling the network take about a minute before simulated time starts to move - so they
    # go to stdout, at INFO at least, next to the progress lines. Everything else keeps
    # `log_level`, on stderr.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    L.addHandler(handler)
    L.propagate = False
    L.setLevel(min(log_level, logging.INFO))
    if verbose > 1:
        brian2.BrianLogger.log_level_debug()

    client = _init_entitysdk_client(
        virtual_lab_id=virtual_lab_id,
        project_id=project_id,
        environment=os.environ["DEPLOYMENT"],
        persistent_token_id=os.environ["PERSISTENT_TOKEN_ID"],
    )

    with tempfile.TemporaryDirectory(delete=False) as tmpdir:
        sonata_main(
            client=client,
            simulation_id=simulation_id,
            simulation_execution_id=simulation_execution_id,
            workdir=Path(tmpdir),
            profile=profile,
        )


if __name__ == "__main__":
    cli()
