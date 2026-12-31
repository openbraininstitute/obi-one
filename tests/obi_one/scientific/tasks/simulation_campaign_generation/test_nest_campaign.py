"""The NEST campaign config generates what the NEST runner accepts, and refuses what it would not.

The NEST runner (``obi_one/scientific/library/simulation/nest/simulate_nest.py``) simulates
``nest_point`` populations and replays spikes from ``virtual`` ones. It accepts `linear`, `pulse`,
`sinusoidal` and `synapse_replay` inputs, soma voltage reports sampled every whole number of
steps, and connection overrides timed on a step. The circuit is the small SONATA-extension
circuit the runner's own tests build: population ``exc`` (4 ``nest_point`` neurons) and population
``input`` (2 ``virtual`` neurons), whose edges reach ``exc`` neurons 0 and 2.

Every config is generated as the service generates it: the scan's fill pass gives unset references
their declared defaults, then the generation task runs on the result.
"""

import json
import re
import shutil
import typing
from pathlib import Path
from unittest.mock import MagicMock

import libsonata
import numpy as np
import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.core.schema import SchemaKey
from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.neuron_sets.combined import (
    PointCombinedNeuronSet,
    VirtualCombinedNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.id import (
    PointPopulationIDNeuronSet,
    VirtualPopulationIDNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.population import (
    PointPopulationNeuronSet,
    VirtualPopulationNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.predefined import (
    PointPopulationPredefinedNeuronSet,
    VirtualPopulationPredefinedNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.property import (
    NeuronPropertyFilter,
    PointPopulationPropertyNeuronSet,
    VirtualPopulationPropertyNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.specific import (
    AllPointNeurons,
    AllPopulationNeurons,
    AllVirtualNeurons,
)
from obi_one.scientific.blocks.recordings.soma import (
    SomaVoltageRecording,
    TimeWindowSomaVoltageRecording,
)
from obi_one.scientific.blocks.stimuli.spike.fully_synchronous import FullySynchronousSpikeStimulus
from obi_one.scientific.blocks.stimuli.spike.poisson import PoissonSpikeStimulus
from obi_one.scientific.blocks.stimuli.spike.sinusoidal_poisson import (
    SinusoidalPoissonSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.stimulus import (
    ConstantCurrentClampSomaticStimulus,
    LinearCurrentClampSomaticStimulus,
    MultiPulseCurrentClampSomaticStimulus,
    SimulationDtSinusoidalCurrentClampSomaticStimulus,
)
from obi_one.scientific.blocks.synaptic_manipulations.connect_disconnect import (
    DisconnectSynapticManipulation,
    ScaleWeightSynapticManipulation,
)
from obi_one.scientific.blocks.timestamps.regular import RegularTimestamps
from obi_one.scientific.blocks.timestamps.single import SingleTimestamp
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.tasks.generate_simulations.config.nest.nest_circuit import (
    NestCircuitSimulationSingleConfig,
)
from obi_one.scientific.unions_and_references.combined_neuron_sets import (
    NestSimulationNeuronSetUnion,
)
from obi_one.scientific.unions_and_references.manipulations import SynapticManipulationsUnion
from obi_one.scientific.unions_and_references.recordings import NestRecordingUnion
from obi_one.scientific.unions_and_references.reference_tags import ReferenceTag
from obi_one.scientific.unions_and_references.stimuli import NestCircuitStimulusUnion

from tests.obi_one.scientific.library.simulation.nest._circuits import (
    read_soma_report,
    write_nest_circuit,
)
from tests.obi_one.scientific.tasks.simulation_campaign_generation.conftest import (
    FakeDBClient,
    build_config,
    generate as run_generation_task,
)

POINT_DEFAULT = "Default: All Point Neurons"
# The defaults the fill pass adds are named "Resolved Default: ..." in the generated config.
VIRTUAL_DEFAULT = "Resolved Default: All Virtual Neurons"
ALL_NEURONS_DEFAULT = "Resolved Default: All Neurons"
SIMULATION_LENGTH = 100.0


def write_circuit(directory: Path) -> Circuit:
    """The runner tests' NEST circuit, with input synapses strong enough to make exc 0 fire."""
    paths = write_nest_circuit(directory, input_weight=1000.0)
    return Circuit(name="nest", path=str(paths.circuit_config))


@pytest.fixture(scope="module")
def nest_circuit(tmp_path_factory):
    """``write_circuit``, shared by the module: tests must not change its files."""
    return write_circuit(tmp_path_factory.mktemp("circuit"))


@pytest.fixture
def own_nest_circuit(tmp_path):
    """``write_circuit``, for a test that changes its files."""
    return write_circuit(tmp_path / "circuit")


def nest_config(circuit: Circuit | CircuitFromID, **kwargs):
    return build_config(NestCircuitSimulationSingleConfig, circuit=circuit, **kwargs)


def generate(config, tmp_path: Path, **kwargs):
    """Fill the unset references as the scan does before the task runs, then generate."""
    config.fill_none_references()
    return run_generation_task(config, tmp_path, **kwargs)


def stage_nodes_only(circuit_config: Path, dest_dir: Path) -> Circuit:
    """Copy what ``stage_circuit_nodes`` stages: the config, the node sets and the node files."""
    dest_dir.mkdir(parents=True)
    source_dir = circuit_config.parent
    shutil.copy(circuit_config, dest_dir)
    shutil.copy(source_dir / "node_sets.json", dest_dir)
    for nodes in json.loads(circuit_config.read_text(encoding="utf-8"))["networks"]["nodes"]:
        relative = nodes["nodes_file"].removeprefix("$BASE_DIR/")
        (dest_dir / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source_dir / relative, dest_dir / relative)
    return Circuit(name="nodes only", path=str(dest_dir / circuit_config.name))


def spike_times(directory: Path) -> list[float]:
    spikes = libsonata.SpikeReader(str(directory / "output" / "spikes.h5"))["exc"].get()
    return [time for _, time in spikes]


def run_in_nest(directory: Path) -> None:
    simulate_nest = pytest.importorskip("obi_one.scientific.library.simulation.nest.simulate_nest")
    simulate_nest.run_simulation(directory / "simulation_config.json", num_threads=1)


def offered(union) -> set[str]:
    """The block classes a union offers, without the deprecated ones the form shows disabled."""
    members = typing.get_args(typing.get_args(union)[0]) or (typing.get_args(union)[0],)
    return {cls.__name__ for cls in members if "(deprecated)" not in (cls.title or "")}


class TestOfferedBlocks:
    """The form offers exactly the blocks the NEST runner executes; each is run below."""

    def test_stimuli(self):
        assert offered(NestCircuitStimulusUnion) == {
            "ConstantCurrentClampSomaticStimulus",
            "LinearCurrentClampSomaticStimulus",
            "MultiPulseCurrentClampSomaticStimulus",
            "SimulationDtSinusoidalCurrentClampSomaticStimulus",
            "PoissonSpikeStimulus",
            "FullySynchronousSpikeStimulus",
            "FrequencyRepeatingSynchronousSpikeStimulus",
            "IntervalRepeatingSynchronousSpikeStimulus",
            "SinusoidalPoissonSpikeStimulus",
            "InterSpikeIntervalDistributionSpikeStimulus",
            "SpikeTimeDistributionSpikeStimulus",
            "SpikeFileStimulus",
        }

    def test_recordings(self):
        assert offered(NestRecordingUnion) == {
            "SomaVoltageRecording",
            "TimeWindowSomaVoltageRecording",
        }

    def test_neuron_sets(self):
        """Spikes are replayed from the virtual populations, so they can be named as sources."""
        assert offered(NestSimulationNeuronSetUnion) == set(POINT_SETS) | set(VIRTUAL_SETS) | {
            "AllPopulationNeurons"
        }

    def test_manipulations(self):
        assert offered(SynapticManipulationsUnion) == {
            "ConnectSynapticManipulation",
            "DisconnectSynapticManipulation",
            "ScaleWeightSynapticManipulation",
        }


class TestCircuitValidation:
    def test_a_nest_circuit_is_accepted(self, nest_circuit, tmp_path):
        result = generate(nest_config(nest_circuit), tmp_path / "out")

        assert result.sonata_config["target_simulator"] == "NEST"
        assert result.sonata_config["run"]["dt"] == pytest.approx(0.025)

    def test_a_biophysical_circuit_is_refused(self, circuit, tmp_path):
        with pytest.raises(ConfigValidationError, match="'nest_point' and 'virtual'"):
            generate(nest_config(circuit), tmp_path)

    def test_a_brian2_circuit_is_refused(self, undeclared_point_circuit, tmp_path):
        """Refused by its population type even when it declares no ``target_simulator``."""
        with pytest.raises(ConfigValidationError, match="'brian2_point'"):
            generate(nest_config(undeclared_point_circuit), tmp_path / "out")

    def test_a_circuit_without_nest_point_neurons_is_refused(self):
        """Virtual neurons only replay spikes, so there would be nothing to simulate."""
        circuit = MagicMock()
        circuit.name = "projections"
        circuit.sonata_circuit.config = {"target_simulator": "NEST"}
        circuit.sonata_circuit.nodes.population_names = ["input"]
        circuit.sonata_circuit.nodes.__getitem__.return_value = MagicMock(type="virtual")
        config = NestCircuitSimulationSingleConfig.empty_config()

        with pytest.raises(
            ConfigValidationError,
            match=re.escape("needs a 'nest_point' population; the circuit has none."),
        ):
            config.validate_circuit(circuit)


class TestDefaultNeuronSets:
    def test_the_form_shows_the_declared_defaults(self):
        defaults = NestCircuitSimulationSingleConfig.model_json_schema()["reference_tag_defaults"]

        assert defaults[ReferenceTag.SPIKE_STIMULUS_SOURCE]["name"] == (
            "Default: All Virtual Neurons"
        )
        assert defaults[ReferenceTag.SYNAPTIC_MANIPULATION_SOURCE]["name"] == (
            "Default: All Neurons"
        )

    def test_untargeted_blocks_use_all_point_neurons(self, nest_circuit, tmp_path):
        config = nest_config(
            nest_circuit,
            blocks={
                "Clamp": ConstantCurrentClampSomaticStimulus(duration=10.0),
                "Voltage": SomaVoltageRecording(),
                "Disconnect": DisconnectSynapticManipulation(),
            },
        )

        result = generate(config, tmp_path / "out")

        assert result.sonata_config["node_set"] == POINT_DEFAULT
        assert result.inputs["Clamp_0"]["node_set"] == POINT_DEFAULT
        assert result.reports["Voltage"]["cells"] == POINT_DEFAULT
        (override,) = result.sonata_config["connection_overrides"]
        assert override["target"] == POINT_DEFAULT

    def test_an_untargeted_manipulation_acts_on_the_synapses_of_every_population(
        self, nest_circuit, tmp_path
    ):
        """All external input of a simplified circuit arrives through its virtual projections."""
        config = nest_config(nest_circuit, blocks={"Disconnect": DisconnectSynapticManipulation()})

        result = generate(config, tmp_path / "out")

        (override,) = result.sonata_config["connection_overrides"]
        assert override["source"] == ALL_NEURONS_DEFAULT
        populations = {
            result.node_sets[member]["population"]
            for member in result.node_sets[override["source"]]
        }
        assert populations == {"exc", "input"}

    def test_an_untargeted_spike_stimulus_replays_from_the_virtual_neurons(
        self, nest_circuit, tmp_path
    ):
        """The projections of a simplified circuit are silent unless spikes are replayed."""
        config = nest_config(nest_circuit, blocks={"Replay": PoissonSpikeStimulus(duration=50.0)})

        result = generate(config, tmp_path / "out")

        replay = result.inputs["Replay"]
        assert replay["module"] == "synapse_replay"
        assert replay["node_set"] == POINT_DEFAULT
        assert VIRTUAL_DEFAULT in result.node_sets
        spike_file = libsonata.SpikeReader(str(result.directory / replay["spike_file"]))
        assert spike_file.get_population_names() == ["input"]

    def test_an_untargeted_spike_stimulus_needs_a_virtual_population(
        self, own_nest_circuit, tmp_path
    ):
        """Without projections there is nothing to replay from by default: a source is named."""
        config_path = Path(own_nest_circuit.path)
        circuit_config = json.loads(config_path.read_text(encoding="utf-8"))
        networks = circuit_config["networks"]
        networks["nodes"] = [n for n in networks["nodes"] if "input" not in n["populations"]]
        networks["edges"] = [e for e in networks["edges"] if "input__exc" not in e["populations"]]
        config_path.write_text(json.dumps(circuit_config), encoding="utf-8")
        circuit = Circuit(name="recurrent", path=str(config_path))
        config = nest_config(circuit, blocks={"Replay": PoissonSpikeStimulus(duration=50.0)})

        with pytest.raises(ConfigValidationError, match="source neuron set has no population"):
            generate(config, tmp_path / "out")


class TestNodeOnlyStaging:
    """The service stages a circuit's nodes only, so generation must not open its edge files."""

    @pytest.fixture
    def staged(self, nest_circuit, monkeypatch):
        calls: list[dict] = []

        def _stage_circuit(_circuit_from_id, *, dest_dir, **kwargs):
            calls.append(kwargs)
            return stage_nodes_only(Path(nest_circuit.path), Path(dest_dir))

        monkeypatch.setattr(CircuitFromID, "stage_circuit", _stage_circuit)
        return calls

    def test_spike_stimuli_and_manipulations_generate(self, staged, tmp_path):
        inputs = VirtualPopulationNeuronSet(population="input")
        targets = PointPopulationNeuronSet(population="exc")
        config = nest_config(
            CircuitFromID(id_str="00000000-0000-0000-0000-000000000001"),
            blocks={
                "Inputs": inputs,
                "Targets": targets,
                "Untargeted": PoissonSpikeStimulus(duration=50.0),
                "Named": lambda: SinusoidalPoissonSpikeStimulus(
                    duration=50.0,
                    source_neuron_set=inputs.ref,
                    targeted_neuron_set=targets.ref,
                ),
                "Disconnect": DisconnectSynapticManipulation(),
            },
        )

        result = generate(config, tmp_path / "out", db_client=FakeDBClient())

        assert staged[0]["nodes_only"] is True
        staged_circuit = Circuit(
            name="staged",
            path=str(tmp_path / "out" / "0" / "sonata_circuit" / "circuit_config.json"),
        )
        assert not staged_circuit.has_staged_edges
        for name in ("Untargeted", "Named"):
            spike_file = libsonata.SpikeReader(
                str(result.directory / result.inputs[name]["spike_file"])
            )
            assert spike_file.get_population_names() == ["input"]
        (override,) = result.sonata_config["connection_overrides"]
        assert override["source"] == ALL_NEURONS_DEFAULT


class TestInitialVoltage:
    """The NEST runner sets every point neuron's ``V_m`` to ``conditions.v_init``, like NEURON."""

    def test_it_is_offered_with_the_neuron_default(self):
        field = NestCircuitSimulationSingleConfig.Initialize.model_fields["v_init"]

        assert field.default == pytest.approx(-80.0)
        assert not field.json_schema_extra.get(SchemaKey.UI_HIDDEN)

    def test_it_is_written_to_the_conditions(self, nest_circuit, tmp_path):
        result = generate(nest_config(nest_circuit), tmp_path / "out")

        assert result.sonata_config["conditions"]["v_init"] == pytest.approx(-80.0)

    def test_it_is_the_first_frame_of_a_voltage_report(self, nest_circuit, tmp_path):
        """The test circuit's neurons rest at -70 mV, so they start at -65 mV only from v_init."""
        config = nest_config(
            nest_circuit,
            blocks={"Voltage": SomaVoltageRecording(dt=0.1)},
            initialize={"simulation_length": SIMULATION_LENGTH, "v_init": -65.0},
        )
        result = generate(config, tmp_path / "out")
        run_in_nest(result.directory)

        _, times, data = read_soma_report(result.directory / "output" / "Voltage.h5", "exc")
        assert times[0] == pytest.approx(0.0)
        assert np.allclose(data[0], -65.0)
        assert np.all(data[-1] < -65.0)


class TestRefusedAtGeneration:
    """What the runner would refuse once launched is refused before anything is written."""

    def test_a_recording_timestep_that_is_not_a_multiple_of_the_simulation_one(
        self, nest_circuit, tmp_path
    ):
        config = nest_config(nest_circuit, blocks={"Voltage": SomaVoltageRecording(dt=0.03)})

        with pytest.raises(
            ConfigValidationError, match=re.escape("must be a multiple of 0.025 ms")
        ):
            generate(config, tmp_path / "out")

    def test_a_duration_between_two_steps(self, nest_circuit, tmp_path):
        """The runner stops on a run.tstop that is not a whole number of steps, after launch."""
        config = nest_config(nest_circuit, initialize={"simulation_length": 20.01})

        with pytest.raises(
            ConfigValidationError,
            match=re.escape(
                "The Duration of a NEST simulation (20.01 ms) must be a multiple of 0.025 ms"
            ),
        ):
            generate(config, tmp_path / "out")
        assert not (tmp_path / "out" / "0" / "simulation_config.json").exists()

    @pytest.mark.parametrize("simulation_length", [20.1, 20.025, 1000.0])
    def test_a_duration_on_a_step_despite_rounding(self, nest_circuit, tmp_path, simulation_length):
        config = nest_config(nest_circuit, initialize={"simulation_length": simulation_length})

        result = generate(config, tmp_path / "out")

        assert result.sonata_config["run"]["tstop"] == pytest.approx(simulation_length)

    def test_a_manipulation_between_two_steps(self, nest_circuit, tmp_path):
        at = SingleTimestamp(start_time=10.01)
        config = nest_config(
            nest_circuit,
            blocks={
                "At": at,
                "Disconnect": lambda: DisconnectSynapticManipulation(timestamps=at.ref),
            },
        )

        with pytest.raises(ConfigValidationError, match=re.escape("is not a multiple of 0.025 ms")):
            generate(config, tmp_path / "out")
        assert not (tmp_path / "out" / "0" / "simulation_config.json").exists()

    def test_a_pulse_longer_than_its_period(self, nest_circuit, tmp_path):
        config = nest_config(
            nest_circuit,
            blocks={
                "Pulse": MultiPulseCurrentClampSomaticStimulus(
                    width=30.0, frequency=50.0, duration=50.0
                )
            },
        )

        with pytest.raises(
            ConfigValidationError, match=re.escape("Stimulus 'Pulse_0': A pulse of 30.0 ms")
        ):
            generate(config, tmp_path / "out")

    @pytest.mark.parametrize(
        ("role", "message"),
        [
            ("clamp", "Stimulus 'Uses': its target"),
            ("recording", "Recording 'Uses': its neuron set"),
            ("spike target", "Stimulus 'Uses': its neuron set (target)"),
            ("manipulation target", "Synaptic manipulation 'Uses': its postsynaptic neuron set"),
            ("manipulation source", "Synaptic manipulation 'Uses': its presynaptic neuron set"),
        ],
    )
    def test_an_empty_neuron_set(self, nest_circuit, tmp_path, role, message):
        """The runner would record or act on nothing, so the set is refused wherever it is used."""
        nobody = PointPopulationNeuronSet(population="exc", sample_percentage=0.0)
        uses = {
            "clamp": lambda: ConstantCurrentClampSomaticStimulus(
                neuron_set=nobody.ref, duration=10.0
            ),
            "recording": lambda: SomaVoltageRecording(neuron_set=nobody.ref),
            "spike target": lambda: PoissonSpikeStimulus(
                targeted_neuron_set=nobody.ref, duration=10.0
            ),
            "manipulation target": lambda: DisconnectSynapticManipulation(
                postsynaptic_neuron_set=nobody.ref
            ),
            "manipulation source": lambda: DisconnectSynapticManipulation(
                presynaptic_neuron_set=nobody.ref
            ),
        }[role]
        config = nest_config(nest_circuit, blocks={"Nobody": nobody, "Uses": uses})

        with pytest.raises(
            ConfigValidationError, match=re.escape(f"{message} 'Nobody' resolves to no neuron.")
        ):
            generate(config, tmp_path / "out")

    def test_a_node_set_filtering_on_a_missing_attribute(self, own_nest_circuit, tmp_path):
        """A simplified circuit keeps node sets of its original whose attributes it dropped.

        The runner would fail on such a set, wherever it is used, once the simulation runs.
        """
        node_sets_path = Path(own_nest_circuit.path).parent / "node_sets.json"
        node_sets = json.loads(node_sets_path.read_text(encoding="utf-8"))
        node_sets["Excitatory"] = {"synapse_class": "EXC"}
        node_sets_path.write_text(json.dumps(node_sets), encoding="utf-8")
        excitatory = PointPopulationPredefinedNeuronSet(node_set="Excitatory", population="exc")
        config = nest_config(
            own_nest_circuit,
            blocks={
                "Excitatory": excitatory,
                "Voltage": lambda: SomaVoltageRecording(neuron_set=excitatory.ref),
            },
        )

        with pytest.raises(
            ConfigValidationError,
            match=re.escape(
                "Recording 'Voltage': its neuron set 'Excitatory' resolves to no neuron, because "
                "it filters on 'synapse_class', which no population of the circuit has."
            ),
        ):
            generate(config, tmp_path / "out")


class TestRunsInNest:
    """The generated config is accepted end-to-end by the NEST runner itself."""

    @staticmethod
    def _generate(
        circuit: Circuit,
        tmp_path: Path,
        *,
        disconnect_from: float | None = None,
        name_the_inputs: bool = True,
    ):
        ticks = RegularTimestamps(start_time=10.0, number_of_repetitions=8, interval=10.0)
        blocks = {
            "Ticks": ticks,
            "Replay": lambda: FullySynchronousSpikeStimulus(timestamps=ticks.ref),
            "Ramp": LinearCurrentClampSomaticStimulus(
                amplitude_start=0.0, amplitude_end=0.0, duration=10.0
            ),
            "Pulse": MultiPulseCurrentClampSomaticStimulus(amplitude=0.0, duration=10.0),
            "Sine": SimulationDtSinusoidalCurrentClampSomaticStimulus(
                maximum_amplitude=0.0, duration=10.0
            ),
            "Voltage": SomaVoltageRecording(dt=0.1),
            "VoltageStep": SomaVoltageRecording(dt=0.025),
            "Window": TimeWindowSomaVoltageRecording(dt=0.5, start_time=20.0, end_time=60.0),
            "Scale": ScaleWeightSynapticManipulation(weight_scaling=1.0),
        }
        if disconnect_from is not None:
            at = SingleTimestamp(start_time=disconnect_from)
            blocks["At"] = at
            if name_the_inputs:
                inputs = AllVirtualNeurons()
                blocks["Inputs"] = inputs
                blocks["Disconnect"] = lambda: DisconnectSynapticManipulation(
                    presynaptic_neuron_set=inputs.ref, timestamps=at.ref
                )
            else:
                blocks["Disconnect"] = lambda: DisconnectSynapticManipulation(timestamps=at.ref)
        config = nest_config(
            circuit, blocks=blocks, initialize={"simulation_length": SIMULATION_LENGTH}
        )
        result = generate(config, tmp_path)
        run_in_nest(result.directory)
        return result

    def test_every_block_reaches_the_runner(self, nest_circuit, tmp_path):
        result = self._generate(nest_circuit, tmp_path / "all")

        modules = {name: entry["module"] for name, entry in result.inputs.items()}
        assert modules == {
            "Replay": "synapse_replay",
            "Ramp_0": "linear",
            "Pulse_0": "pulse",
            "Sine_0": "sinusoidal",
        }
        # The replayed volleys reach exc 0 through the input edges and make it fire.
        assert spike_times(result.directory)

    def test_reports_keep_their_own_timestep_and_window(self, nest_circuit, tmp_path):
        result = self._generate(nest_circuit, tmp_path / "reports")
        output = result.directory / "output"

        node_ids, times, data = read_soma_report(output / "Voltage.h5", "exc")
        assert list(node_ids) == [0, 1, 2, 3]
        assert np.allclose(np.diff(times), 0.1)
        assert data.shape == (len(times), 4)

        _, step_times, _ = read_soma_report(output / "VoltageStep.h5", "exc")
        assert np.allclose(np.diff(step_times), 0.025)

        _, window_times, _ = read_soma_report(output / "Window.h5", "exc")
        assert window_times[0] == pytest.approx(20.0)
        assert window_times[-1] < 60.0
        assert np.allclose(np.diff(window_times), 0.5)

    def test_a_disconnect_silences_the_replay_from_its_time(self, nest_circuit, tmp_path):
        """Cutting the input edges at 45 ms stops the firing the replay drives after it.

        The input synapses have a 2 ms delay, so no replayed volley arrives after 47 ms.
        """
        full = spike_times(self._generate(nest_circuit, tmp_path / "full").directory)
        cut = spike_times(
            self._generate(nest_circuit, tmp_path / "cut", disconnect_from=45.0).directory
        )

        assert any(time > 50.0 for time in full)
        assert cut
        assert all(time < 50.0 for time in cut)

    def test_an_untargeted_disconnect_also_cuts_the_projections(self, nest_circuit, tmp_path):
        """Its default source is every neuron, so the replayed inputs are cut too."""
        cut = spike_times(
            self._generate(
                nest_circuit, tmp_path / "cut", disconnect_from=45.0, name_the_inputs=False
            ).directory
        )

        assert cut
        assert all(time < 50.0 for time in cut)


def _point_sets() -> dict:
    """Point sets on the test circuit, with the ``exc`` neurons each selects."""
    first, second = (
        PointPopulationIDNeuronSet(population="exc", neuron_ids=NamedTuple(name=n, elements=e))
        for n, e in (("first", [0, 1]), ("third", [2]))
    )
    return {
        "PointPopulationPropertyNeuronSet": (
            lambda: PointPopulationPropertyNeuronSet(
                population="exc",
                property_filter=NeuronPropertyFilter(
                    filter_dict={"model_template": ["iaf_psc_alpha_type1"]}
                ),
            ),
            {},
            [0, 1],
        ),
        "PointPopulationIDNeuronSet": (
            lambda: PointPopulationIDNeuronSet(
                population="exc", neuron_ids=NamedTuple(name="ids", elements=[0, 2])
            ),
            {},
            [0, 2],
        ),
        "PointPopulationNeuronSet": (
            lambda: PointPopulationNeuronSet(population="exc"),
            {},
            [0, 1, 2, 3],
        ),
        "AllPointNeurons": (AllPointNeurons, {}, [0, 1, 2, 3]),
        "PointPopulationPredefinedNeuronSet": (
            lambda: PointPopulationPredefinedNeuronSet(node_set="exc", population="exc"),
            {},
            [0, 1, 2, 3],
        ),
        "PointCombinedNeuronSet": (
            lambda: PointCombinedNeuronSet(
                base_neuron_set=first.ref, combined_with=((second.ref, "union"),)
            ),
            {"First": first, "Third": second},
            [0, 1, 2],
        ),
    }


def _virtual_sets() -> dict:
    """Virtual sets on the test circuit; each holds input 0, whose edge reaches exc 0."""
    first, second = (
        VirtualPopulationIDNeuronSet(population="input", neuron_ids=NamedTuple(name=n, elements=e))
        for n, e in (("first", [0]), ("second", [1]))
    )
    return {
        "VirtualPopulationPropertyNeuronSet": (
            lambda: VirtualPopulationPropertyNeuronSet(
                population="input",
                property_filter=NeuronPropertyFilter(filter_dict={"model_type": ["virtual"]}),
            ),
            {},
        ),
        "VirtualPopulationIDNeuronSet": (
            lambda: VirtualPopulationIDNeuronSet(
                population="input", neuron_ids=NamedTuple(name="ids", elements=[0])
            ),
            {},
        ),
        "VirtualPopulationNeuronSet": (lambda: VirtualPopulationNeuronSet(population="input"), {}),
        "AllVirtualNeurons": (AllVirtualNeurons, {}),
        "VirtualPopulationPredefinedNeuronSet": (
            lambda: VirtualPopulationPredefinedNeuronSet(node_set="input", population="input"),
            {},
        ),
        "VirtualCombinedNeuronSet": (
            lambda: VirtualCombinedNeuronSet(
                base_neuron_set=first.ref, combined_with=((second.ref, "union"),)
            ),
            {"First": first, "Second": second},
        ),
        "AllPopulationNeurons": (AllPopulationNeurons, {}),
    }


POINT_SETS = list(_point_sets())
VIRTUAL_SETS = [name for name in _virtual_sets() if name != "AllPopulationNeurons"]


class TestEveryNeuronSetRunsInNest:
    """Each neuron set the form offers generates and runs in NEST, in the role it is offered for."""

    @pytest.mark.parametrize("set_type", POINT_SETS)
    def test_a_point_set_as_clamp_target_and_recording(self, nest_circuit, tmp_path, set_type):
        factory, operands, expected = _point_sets()[set_type]
        made = {}  # A combined set references its operands, so it is made after them.
        config = nest_config(
            nest_circuit,
            blocks={
                **operands,
                "Set": lambda: made.setdefault("set", factory()),
                "Clamp": lambda: ConstantCurrentClampSomaticStimulus(
                    neuron_set=made["set"].ref, duration=10.0, amplitude=0.0
                ),
                "Voltage": lambda: SomaVoltageRecording(neuron_set=made["set"].ref, dt=1.0),
            },
            initialize={"simulation_length": 20.0},
        )

        result = generate(config, tmp_path / "out")
        run_in_nest(result.directory)

        node_ids, _, _ = read_soma_report(result.directory / "output" / "Voltage.h5", "exc")
        assert sorted(node_ids) == expected

    @pytest.mark.parametrize("set_type", [*VIRTUAL_SETS, "AllPopulationNeurons"])
    def test_a_virtual_set_as_spike_source(self, nest_circuit, tmp_path, set_type):
        factory, operands = _virtual_sets()[set_type]
        made = {}  # A combined set references its operands, so it is made after them.
        ticks = RegularTimestamps(start_time=5.0, number_of_repetitions=3, interval=10.0)
        config = nest_config(
            nest_circuit,
            blocks={
                **operands,
                "Ticks": ticks,
                "Set": lambda: made.setdefault("set", factory()),
                "Replay": lambda: FullySynchronousSpikeStimulus(
                    source_neuron_set=made["set"].ref, timestamps=ticks.ref
                ),
            },
            initialize={"simulation_length": 40.0},
        )

        result = generate(config, tmp_path / "out")
        run_in_nest(result.directory)

        assert spike_times(result.directory)

    def test_all_neurons_as_a_manipulation_source(self, nest_circuit, tmp_path):
        """Added through ``ScanConfig.add``, which looks its reference type up in the registry."""
        ticks = RegularTimestamps(start_time=5.0, number_of_repetitions=3, interval=10.0)
        everyone = AllPopulationNeurons()
        config = nest_config(
            nest_circuit,
            blocks={
                "Ticks": ticks,
                "Everyone": everyone,
                "Replay": lambda: FullySynchronousSpikeStimulus(timestamps=ticks.ref),
                "Cut": lambda: DisconnectSynapticManipulation(presynaptic_neuron_set=everyone.ref),
            },
            initialize={"simulation_length": 40.0},
        )

        result = generate(config, tmp_path / "out")
        run_in_nest(result.directory)

        assert not spike_times(result.directory)
