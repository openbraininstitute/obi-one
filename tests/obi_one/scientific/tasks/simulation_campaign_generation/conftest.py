"""Shared fixtures for the simulation generation tests.

The tests in this package drive ``GenerateSimulationTask`` directly rather than through a scan.
A ``SingleConfig`` is assembled by hand (``empty_config`` -> ``set``/``add`` ->
``fill_block_references_and_names``), pointed at a temporary output directory, and executed. That
keeps every test a black-box check of "config in, SONATA artefacts out", so the suite survives a
refactor of the task's internals.
"""

import copy
import inspect
import json
import shutil
import typing
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import libsonata
import pytest
from bluepysnap import Circuit as SnapCircuit

from obi_one.core.block_reference import BlockReference
from obi_one.core.info import Info
from obi_one.scientific.blocks.morphology_locations.clustered import (
    ClusteredGroupedMorphologyLocations,
    ClusteredMorphologyLocations,
    ClusteredPathDistanceMorphologyLocations,
)
from obi_one.scientific.blocks.morphology_locations.path_distance import (
    PathDistanceMorphologyLocations,
)
from obi_one.scientific.blocks.morphology_locations.per_neuron_explicit import (
    NeuronMorphologyLocationPoint,
    PerNeuronExplicitMorphologyLocations,
)
from obi_one.scientific.blocks.morphology_locations.random import (
    RandomGroupedMorphologyLocations,
    RandomMorphologyLocations,
)
from obi_one.scientific.blocks.stimuli.stimulus import ConstantCurrentClampSomaticStimulus
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.memodel_circuit import (
    MEModelCircuit,
    MEModelWithSynapsesCircuit,
)
from obi_one.scientific.tasks.generate_simulations.config.brian2.brian2_circuit import (
    Brian2CircuitSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.learning_engine.le_circuit import (
    LearningEngineCircuitSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_me_model import (
    MEModelSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_me_model_with_synapses import (  # ruff: ignore[line-too-long]
    MEModelWithSynapsesCircuitSimulationSingleConfig,
)
from obi_one.scientific.tasks.generate_simulations.task.task import GenerateSimulationTask
from obi_one.scientific.unions_and_references.stimuli import CircuitStimulusUnion

from tests.utils import CIRCUIT_DIR, SINGLE_NEURON_CIRCUIT_DIR

# A biophysical circuit with 10 neurons in `S1nonbarrel_neurons` plus the `VPM` and `POm` virtual
# populations -- enough to exercise biophysical, virtual and multi-population neuron sets.
MULTI_POPULATION_CIRCUIT_PATH = CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json"

# A circuit with detailed morphologies, needed by the morphology-location blocks.
MORPHOLOGY_CIRCUIT_PATH = CIRCUIT_DIR / "nbS1-O1-E2Sst-maxNsyn-HEX0-L5" / "circuit_config.json"

# A single-neuron circuit, used for the ME-model configs.
SINGLE_NEURON_CIRCUIT_PATH = (
    SINGLE_NEURON_CIRCUIT_DIR / "SingleNeuronCircuit__top_nodes_dim6__IDX0" / "circuit_config.json"
)

# The synthetic FlyWire-style point circuit: one `brian2_point` population `drosophila` with 3
# neurons and a `sugar` node set covering neurons 0 and 1.
POINT_CIRCUIT_PATH = (
    Path(__file__).parents[2] / "library" / "simulation" / "data" / "circuit_config.json"
)

BIOPHYSICAL_POPULATION = "S1nonbarrel_neurons"
VIRTUAL_POPULATION = "VPM"
POINT_POPULATION = "drosophila"

DEFAULT_BIOPHYSICAL_NODE_SET = "Default: All Biophysical Neurons"
DEFAULT_VIRTUAL_NODE_SET = "Default: All Virtual Neurons"
DEFAULT_POINT_NODE_SET = "Default: All Point Neurons"

# One block of each circuit morphology-location type, small enough to generate quickly.
SMALL_MORPHOLOGY_LOCATIONS = {
    "RandomMorphologyLocations": RandomMorphologyLocations(
        random_seed=0, number_of_locations=3, section_types=(3, 4)
    ),
    "RandomGroupedMorphologyLocations": RandomGroupedMorphologyLocations(
        random_seed=0, number_of_locations=4, n_groups=2, section_types=(3, 4)
    ),
    "ClusteredMorphologyLocations": ClusteredMorphologyLocations(
        random_seed=0, number_of_locations=4, n_clusters=2, section_types=(3, 4)
    ),
    "ClusteredGroupedMorphologyLocations": ClusteredGroupedMorphologyLocations(
        random_seed=0, number_of_locations=4, n_clusters=2, n_groups=2, section_types=(3, 4)
    ),
    "PathDistanceMorphologyLocations": PathDistanceMorphologyLocations(
        random_seed=0, number_of_locations=3, section_types=(3, 4)
    ),
    "ClusteredPathDistanceMorphologyLocations": ClusteredPathDistanceMorphologyLocations(
        random_seed=0, number_of_locations=4, n_clusters=2, section_types=(3, 4)
    ),
    "PerNeuronExplicitMorphologyLocations": PerNeuronExplicitMorphologyLocations(
        locations=(
            NeuronMorphologyLocationPoint(node_id=0, section_id=0, offset=0.0),
            NeuronMorphologyLocationPoint(node_id=1, section_id=1, offset=0.5),
        )
    ),
}

NOT_COUNTED = {"number_synapses": 0, "number_synapses_in_replay": 0, "number_spikes_in_replay": 0}


def union_member_names(union: Any) -> set[str]:
    """The block class names a discriminated block union accepts."""
    inner = typing.get_args(union)[0]
    if inspect.isclass(inner):
        # A single-member "union" annotates the class directly.
        return {inner.__name__}
    return {cls.__name__ for cls in typing.get_args(inner) if inspect.isclass(cls)}


def union_block_class(name: str, *unions: Any) -> type:
    """Return the block class registered under ``name`` in one of ``unions``."""
    for union in unions:
        inner = typing.get_args(union)[0]
        candidates = [inner] if inspect.isclass(inner) else typing.get_args(inner)
        for cls in candidates:
            if inspect.isclass(cls) and cls.__name__ == name:
                return cls
    msg = f"No block class {name!r} in the given unions"
    raise LookupError(msg)


def reference_types_in(annotation: Any) -> set[type]:
    """Every ``BlockReference`` subclass reachable inside a field annotation.

    References are nested to varying depths: directly in a union (``SomeReference | None``), one
    union deeper, and inside the tuple-of-tuples that ``CombinedBaseNeuronSet.combined_with``
    uses. The search is fully recursive so no field shape is silently missed.
    """
    if inspect.isclass(annotation) and issubclass(annotation, BlockReference):
        return {annotation}
    return {found for arg in typing.get_args(annotation) for found in reference_types_in(arg)}


def reference_field_names(block_class: type) -> list[str]:
    """Names of the fields on ``block_class`` that hold a block reference."""
    return [
        name
        for name, field_info in block_class.model_fields.items()
        if reference_types_in(field_info.annotation)
    ]


# The node set names a generated SONATA config can refer to, by the key each section uses.
NODE_SET_REFERENCE_KEYS = ("node_set", "cells", "source", "target")


@dataclass
class GeneratedSimulation:
    """Everything a generation run wrote to disk, already parsed."""

    directory: Path
    sonata_config: dict
    node_sets: dict
    compartment_sets: dict | None

    @property
    def inputs(self) -> dict:
        return self.sonata_config["inputs"]

    @property
    def reports(self) -> dict:
        return self.sonata_config["reports"]

    @property
    def conditions(self) -> dict:
        return self.sonata_config["conditions"]

    def referenced_node_sets(self) -> set[str]:
        """Every node set name the generated config points at, from all its sections."""
        sections = [
            self.sonata_config.get("inputs", {}).values(),
            self.sonata_config.get("reports", {}).values(),
            self.sonata_config.get("connection_overrides", []),
            self.conditions.get("modifications", []),
        ]
        names = {
            entry[key]
            for section in sections
            for entry in section
            for key in NODE_SET_REFERENCE_KEYS
            if key in entry
        }
        if "node_set" in self.sonata_config:
            names.add(self.sonata_config["node_set"])
        return names

    def dangling_node_sets(self) -> set[str]:
        """Referenced node set names that were never written to ``node_sets.json``."""
        return self.referenced_node_sets() - set(self.node_sets)

    def resolved_node_set_ids(self, name: str, circuit_path: Path, population: str) -> list[int]:
        """The neuron IDs a written node set selects, resolved the way the simulator does.

        Node set definitions are written symbolically wherever SONATA can express them, so the
        IDs cannot simply be read back out of the file. neurodamus loads this file with
        ``libsonata.NodeSets.from_file`` and calls ``materialize`` once per node population;
        this does the same, which makes it an end-to-end check of the written definition.
        """
        node_sets = libsonata.NodeSets.from_file(str(self.directory / "node_sets.json"))
        nodes = SnapCircuit(str(circuit_path)).nodes[population].to_libsonata
        return node_sets.materialize(name, nodes).flatten().tolist()


@dataclass
class RecordedCall:
    """A single method call captured by :class:`FakeDBClient`."""

    method: str
    kwargs: dict


@dataclass
class FakeDBClient:
    """Records the entitysdk calls the task makes, without touching a database.

    ``GenerateSimulationTask`` only ever calls ``update_entity`` and ``upload_file`` on the
    client, and only when one is supplied, so a recorder is enough to pin the persistence
    behaviour. The one read is a circuit from entitycore's LFP recording arrays, checked
    against that circuit; the tests that exercise it serve the arrays themselves.
    """

    calls: list[RecordedCall] = field(default_factory=list)

    def update_entity(self, **kwargs: Any) -> None:
        self.calls.append(RecordedCall(method="update_entity", kwargs=kwargs))

    def upload_file(self, **kwargs: Any) -> None:
        self.calls.append(RecordedCall(method="upload_file", kwargs=kwargs))

    def calls_to(self, method: str) -> list[RecordedCall]:
        return [call for call in self.calls if call.method == method]

    def uploaded_labels(self) -> list[str]:
        return [call.kwargs["asset_label"] for call in self.calls_to("upload_file")]


@dataclass
class _StubEntity:
    """Stands in for the registered ``entitysdk`` Simulation entity."""

    id: str = "00000000-0000-0000-0000-000000000000"


def build_config(
    config_class: type,
    *,
    circuit: Any,
    blocks: dict[str, Any] | None = None,
    initialize: dict[str, Any] | None = None,
    root_blocks: dict[str, Any] | None = None,
) -> Any:
    """Assemble a SingleConfig without going through a scan.

    ``blocks`` maps the name a block is registered under to the block itself, applied in insertion
    order. A value may also be a callable taking no arguments and returning the block; it is
    invoked at add time, which is how a block gets to reference the ``.ref`` of one added before
    it (``.ref`` only exists once ``add`` has run). ``initialize`` supplies extra keyword arguments
    for the config's ``Initialize`` block.
    """
    config = config_class.empty_config()
    config.set(
        Info(campaign_name="Test campaign", campaign_description="Test description"),
        name="info",
    )

    for name, block_or_factory in (blocks or {}).items():
        block = block_or_factory() if callable(block_or_factory) else block_or_factory
        config.add(block, name=name)

    for name, block in (root_blocks or {}).items():
        config.set(block, name=name)

    config.set(
        config_class.Initialize(
            circuit=circuit,
            **{"simulation_length": 100.0, **(initialize or {})},
        ),
        name="initialize",
    )

    config.fill_block_references_and_names()
    return config


def generate(
    config: Any,
    tmp_path: Path,
    *,
    db_client: Any = None,
    entity_cache: bool = False,
    subdirectory: str = "0",
) -> GeneratedSimulation:
    """Run ``GenerateSimulationTask`` on ``config`` and parse everything it wrote."""
    coordinate_root = tmp_path / subdirectory
    coordinate_root.mkdir(parents=True, exist_ok=True)

    config.idx = 0
    config.scan_output_root = tmp_path
    config.coordinate_output_root = coordinate_root
    if db_client is not None:
        config.set_single_entity(_StubEntity())

    GenerateSimulationTask(config=config).execute(db_client=db_client, entity_cache=entity_cache)

    return read_generated(coordinate_root)


def locations_config(circuit, locations, *, neuron_set=None, name="Locations"):
    """A config whose only stimulus is a clamp on the morphology locations ``locations``."""
    blocks: dict = {}
    if neuron_set is not None:
        blocks["Cell"] = neuron_set
    blocks[name] = locations
    blocks["Clamp"] = lambda: ConstantCurrentClampSomaticStimulus(
        neuron_set=locations.ref, amplitude=0.2, duration=50.0
    )
    return build_config(CircuitSimulationSingleConfig, circuit=circuit, blocks=blocks)


def read_generated(coordinate_root: Path) -> GeneratedSimulation:
    """Parse the artefacts a generation run left in ``coordinate_root``."""
    compartment_sets_path = coordinate_root / "compartment_sets.json"

    return GeneratedSimulation(
        directory=coordinate_root,
        sonata_config=json.loads((coordinate_root / "simulation_config.json").read_text()),
        node_sets=json.loads((coordinate_root / "node_sets.json").read_text()),
        compartment_sets=(
            json.loads(compartment_sets_path.read_text())
            if compartment_sets_path.exists()
            else None
        ),
    )


@pytest.fixture
def circuit():
    """A 10-neuron biophysical circuit with virtual VPM/POm populations."""
    return Circuit(name="N_10__top_nodes_dim6", path=str(MULTI_POPULATION_CIRCUIT_PATH))


@pytest.fixture
def morphology_circuit():
    """A circuit with detailed morphologies, for morphology-location targeting."""
    return Circuit(name="nbS1-O1-E2Sst-maxNsyn-HEX0-L5", path=str(MORPHOLOGY_CIRCUIT_PATH))


@pytest.fixture
def me_model_circuit():
    """A single-neuron circuit for the ME-model config."""
    return MEModelCircuit(name="me_model", path=str(SINGLE_NEURON_CIRCUIT_PATH))


@pytest.fixture
def me_model_with_synapses_circuit():
    """A single-neuron circuit with synapses for the ME-model-with-synapses config."""
    return MEModelWithSynapsesCircuit(
        name="me_model_with_synapses", path=str(SINGLE_NEURON_CIRCUIT_PATH)
    )


def copy_point_circuit(
    directory: Path, *, target_simulator: str | None, nest: bool = False
) -> Circuit:
    """Copy the drosophila point circuit into ``directory``, declaring ``target_simulator``.

    ``None`` drops the declaration. ``nest`` relabels the nodes and edges with the NEST types.
    """
    shutil.copytree(POINT_CIRCUIT_PATH.parent, directory)
    path = directory / POINT_CIRCUIT_PATH.name
    sonata = json.loads(path.read_text())
    sonata.pop("target_simulator")
    if target_simulator is not None:
        sonata["target_simulator"] = target_simulator
    if nest:
        sonata["networks"]["nodes"][0]["populations"][POINT_POPULATION]["type"] = "nest_point"
        for edge_population in sonata["networks"]["edges"][0]["populations"].values():
            edge_population["type"] = "nest_chemical"
    path.write_text(json.dumps(sonata))
    return Circuit(name=directory.name, path=str(path))


@pytest.fixture
def point_circuit():
    """The synthetic drosophila point-neuron circuit, a Brian2 circuit."""
    return Circuit(name="drosophila", path=str(POINT_CIRCUIT_PATH))


@pytest.fixture
def undeclared_point_circuit(tmp_path):
    """The drosophila point circuit with no ``target_simulator``, accepted by every config."""
    return copy_point_circuit(tmp_path / "drosophila", target_simulator=None)


@pytest.fixture
def learning_engine_point_circuit(tmp_path):
    """The drosophila point circuit, declared as a LearningEngine circuit."""
    return copy_point_circuit(tmp_path / "drosophila", target_simulator="LearningEngine")


@pytest.fixture
def db_client():
    """A recording stand-in for an entitysdk client."""
    return FakeDBClient()


@pytest.fixture
def circuit_config(circuit):
    """Factory building a ``CircuitSimulationSingleConfig`` on the biophysical circuit."""

    def _build(**kwargs):
        return build_config(CircuitSimulationSingleConfig, circuit=circuit, **kwargs)

    return _build


@pytest.fixture
def me_model_config(me_model_circuit):
    """Factory building an ``MEModelSimulationSingleConfig``."""

    def _build(**kwargs):
        return build_config(MEModelSimulationSingleConfig, circuit=me_model_circuit, **kwargs)

    return _build


@pytest.fixture
def me_model_with_synapses_config(me_model_with_synapses_circuit):
    """Factory building an ``MEModelWithSynapsesCircuitSimulationSingleConfig``."""

    def _build(**kwargs):
        return build_config(
            MEModelWithSynapsesCircuitSimulationSingleConfig,
            circuit=me_model_with_synapses_circuit,
            **kwargs,
        )

    return _build


@pytest.fixture
def brian2_config(point_circuit):
    """Factory building a ``Brian2CircuitSimulationSingleConfig``."""

    def _build(**kwargs):
        return build_config(Brian2CircuitSimulationSingleConfig, circuit=point_circuit, **kwargs)

    return _build


@pytest.fixture
def learning_engine_config(learning_engine_point_circuit):
    """Factory building a ``LearningEngineCircuitSimulationSingleConfig``."""

    def _build(**kwargs):
        return build_config(
            LearningEngineCircuitSimulationSingleConfig,
            circuit=learning_engine_point_circuit,
            **kwargs,
        )

    return _build


@pytest.fixture(scope="session")
def generations() -> dict[tuple, tuple[Any, GeneratedSimulation]]:
    """The configs generated so far in the session, with their results, by key."""
    return {}


@pytest.fixture
def generated_once(
    generations: dict[tuple, tuple[Any, GeneratedSimulation]],
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[Callable[[tuple, Callable[[], Any]], tuple[Any, GeneratedSimulation]]]:
    """Generate the config ``build()`` returns once per session, and share it under ``key``.

    Several sweeps generate the very same config only to check different parts of it, and
    generation is what these tests spend their time on. Each test gets its own copy of the
    result. The config cannot be deep-copied, so it is shared, and a test that changes it fails.
    """
    handed_out: dict[tuple, dict] = {}

    def get(key: tuple, build: Callable[[], Any]) -> tuple[Any, GeneratedSimulation]:
        if key not in generations:
            config = build()
            generations[key] = (config, generate(config, tmp_path_factory.mktemp("generated")))
        config, result = generations[key]
        handed_out.setdefault(key, config.model_dump(mode="json"))
        return config, copy.deepcopy(result)

    yield get

    changed = [
        key
        for key, dump in handed_out.items()
        if generations[key][0].model_dump(mode="json") != dump
    ]
    assert not changed, f"The test changed the shared configs {changed}"


@pytest.fixture
def untargeted_stimulus(generated_once, circuit):
    """The shared generation of a config whose only block is the stimulus ``name``, at defaults."""

    def get(name: str) -> tuple[Any, GeneratedSimulation]:
        return generated_once(
            ("untargeted stimulus", name),
            lambda: build_config(
                CircuitSimulationSingleConfig,
                circuit=circuit,
                blocks={"Stim": union_block_class(name, CircuitStimulusUnion)()},
            ),
        )

    return get


@pytest.fixture
def generated_locations(generated_once, morphology_circuit):
    """The shared generation of ``locations_config`` for ``SMALL_MORPHOLOGY_LOCATIONS[name]``."""

    def get(name: str) -> tuple[Any, GeneratedSimulation]:
        return generated_once(
            ("morphology locations", name),
            lambda: locations_config(
                morphology_circuit, SMALL_MORPHOLOGY_LOCATIONS[name].model_copy(deep=True)
            ),
        )

    return get
