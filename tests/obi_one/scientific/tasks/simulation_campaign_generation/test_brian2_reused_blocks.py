"""The Brian2 campaign config reuses the shared stimulus, recording and manipulation blocks.

The Brian2 runner (``obi_one/scientific/library/simulation/brian2/simulate_brian2.py``) only
accepts a subset of SONATA: current injections via `linear`/`pulse`/`sinusoidal`, a direct
`poisson` membrane kick, soma voltage reports sampled on the integration timestep, and
connection overrides carrying `weight`/`synapse_delay_override`. These tests pin the blocks the
config offers to that subset, and run a generated config through the real runner to prove it.
"""

import json
from pathlib import Path
from typing import get_args

import brian2.units
import numpy as np
import numpy.testing as npt
import pytest

import obi_one.scientific.library.simulation.brian2.simulate_brian2 as brian2_runner
from obi_one.core.info import Info
from obi_one.core.run_tasks import run_tasks_for_generated_scan
from obi_one.core.scan_generation import GridScanGenerationTask
from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.neuron_sets.id import PointPopulationIDNeuronSet
from obi_one.scientific.blocks.neuron_sets.predefined import PointPopulationPredefinedNeuronSet
from obi_one.scientific.blocks.recordings.soma import (
    SimulationDtSomaVoltageRecording,
    SimulationDtTimeWindowSomaVoltageRecording,
    SomaVoltageRecording,
    TimeWindowSomaVoltageRecording,
)
from obi_one.scientific.blocks.stimuli.brian2_poisson import Brian2DirectPoissonStimulus
from obi_one.scientific.blocks.stimuli.spike.fully_synchronous import FullySynchronousSpikeStimulus
from obi_one.scientific.blocks.stimuli.stimulus import (
    ConstantCurrentClampSomaticStimulus,
    LinearCurrentClampSomaticStimulus,
    MultiPulseCurrentClampSomaticStimulus,
    SimulationDtSinusoidalCurrentClampSomaticStimulus,
    SinusoidalCurrentClampSomaticStimulus,
)
from obi_one.scientific.blocks.synaptic_manipulations.connect_disconnect import (
    DisconnectSynapticManipulation,
    ScaleWeightSynapticManipulation,
)
from obi_one.scientific.blocks.timestamps.regular import RegularTimestamps
from obi_one.scientific.blocks.timestamps.single import SingleTimestamp
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.tasks.generate_simulations.config.brian2.brian2_circuit import (
    Brian2CircuitSimulationScanConfig,
)
from obi_one.scientific.unions_and_references.recordings import Brian2RecordingUnion

# The synthetic FlyWire-style point circuit: one `brian2_point` population `drosophila` (3
# neurons), with a `sugar` node set covering neurons 0 and 1.
CIRCUIT_CONFIG = (
    Path(__file__).parents[2] / "library" / "simulation" / "data" / "circuit_config.json"
)

POPULATION = "drosophila"

SIMULATION_LENGTH = 5.0


def _generate(tmp_path: Path) -> dict:
    """Generate a Brian2 campaign using one of every reusable block; return the SONATA config."""
    sim_conf = Brian2CircuitSimulationScanConfig.empty_config()
    sim_conf.set(Info(campaign_name="T", campaign_description="T"), name="info")

    neuron_set = PointPopulationPredefinedNeuronSet(node_set="sugar", population="drosophila")
    sim_conf.add(neuron_set, name="Sugar")

    timestamps = SingleTimestamp(start_time=0.0)
    sim_conf.add(timestamps, name="Start")

    sim_conf.add(Brian2DirectPoissonStimulus(neuron_set=neuron_set.ref), name="Poisson")
    sim_conf.add(
        ConstantCurrentClampSomaticStimulus(
            neuron_set=neuron_set.ref,
            timestamps=timestamps.ref,
            # Amplitudes are nanoamps. This synthetic circuit has a 1 ohm membrane
            # resistance against a 1 V threshold, so it takes amperes to make it spike.
            amplitude=1.2e10,
            duration=4.0,
        ),
        name="Constant",
    )
    sim_conf.add(
        LinearCurrentClampSomaticStimulus(
            neuron_set=neuron_set.ref, timestamps=timestamps.ref, duration=4.0
        ),
        name="Ramp",
    )
    sim_conf.add(
        MultiPulseCurrentClampSomaticStimulus(
            neuron_set=neuron_set.ref, timestamps=timestamps.ref, duration=4.0
        ),
        name="Pulse",
    )
    sim_conf.add(
        SimulationDtSinusoidalCurrentClampSomaticStimulus(
            neuron_set=neuron_set.ref, timestamps=timestamps.ref, duration=4.0
        ),
        name="Sine",
    )

    sim_conf.add(SimulationDtSomaVoltageRecording(neuron_set=neuron_set.ref), name="Voltage")
    sim_conf.add(
        SimulationDtTimeWindowSomaVoltageRecording(
            neuron_set=neuron_set.ref, start_time=0.0, end_time=SIMULATION_LENGTH
        ),
        name="VoltageWindow",
    )

    # Added first, so the Disconnect after it wins on the synapses both select.
    sim_conf.add(
        ScaleWeightSynapticManipulation(timestamps=timestamps.ref, weight_scaling=0.5),
        name="Scale",
    )
    sim_conf.add(
        DisconnectSynapticManipulation(
            presynaptic_neuron_set=neuron_set.ref,
            postsynaptic_neuron_set=neuron_set.ref,
            timestamps=timestamps.ref,
        ),
        name="Disconnect",
    )

    sim_conf.set(
        Brian2CircuitSimulationScanConfig.Initialize(
            circuit=Circuit(name="drosophila", path=str(CIRCUIT_CONFIG)),
            simulation_length=SIMULATION_LENGTH,
        ),
        name="initialize",
    )

    scan = GridScanGenerationTask(
        form=sim_conf.validated_config(),
        output_root=tmp_path / "scan",
        coordinate_directory_option="ZERO_INDEX",
    )
    scan.execute()
    run_tasks_for_generated_scan(scan)

    return json.loads((tmp_path / "scan" / "0" / "simulation_config.json").read_text())


@pytest.fixture(scope="module")
def sonata_config(tmp_path_factory) -> dict:
    return _generate(tmp_path_factory.mktemp("brian2_blocks"))


class TestOfferedBlocks:
    """The dt-less blocks Brian2 needs exist, and the shared ones kept their Timestep.

    Which blocks each Brian2 union contains is asserted next to its siblings, in
    ``test_stimuli.py``, ``test_recordings.py`` and ``test_manipulations.py``.
    """

    def test_recordings_have_no_timestep_of_their_own(self):
        for recording in get_args(get_args(Brian2RecordingUnion)[0]):
            assert "dt" not in recording.model_fields, recording.__name__

    def test_the_sinusoidal_stimulus_has_no_timestep_of_its_own(self):
        assert "dt" not in SimulationDtSinusoidalCurrentClampSomaticStimulus.model_fields

    def test_the_shared_blocks_keep_their_timestep(self):
        # The split that gave Brian2 its dt-less variants must not have taken `dt` away from the
        # blocks every other simulator uses.
        assert "dt" in SomaVoltageRecording.model_fields
        assert "dt" in TimeWindowSomaVoltageRecording.model_fields
        assert "dt" in SinusoidalCurrentClampSomaticStimulus.model_fields


class TestGeneratedConfig:
    """Every reused block reaches the generated SONATA config in a form the runner accepts."""

    def test_every_stimulus_is_emitted_with_a_supported_module(self, sonata_config):
        modules = {name: entry["module"] for name, entry in sonata_config["inputs"].items()}
        assert modules == {
            "Poisson": "poisson",
            "Constant_0": "linear",
            "Ramp_0": "linear",
            "Pulse_0": "pulse",
            "Sine_0": "sinusoidal",
        }

    def test_reports_are_sampled_on_the_simulation_timestep(self, sonata_config):
        # `_get_reports` raises on any report whose dt differs from `run.dt`, which is why the
        # Brian2 recordings do not expose a Timestep.
        assert set(sonata_config["reports"]) == {"Voltage", "VoltageWindow"}
        for report in sonata_config["reports"].values():
            assert report["dt"] == sonata_config["run"]["dt"]

    def test_sinusoidal_signal_is_sampled_on_the_simulation_timestep(self, sonata_config):
        # `Sinusoidal._get_currents` asserts the input dt equals the simulation dt.
        assert sonata_config["inputs"]["Sine_0"]["dt"] == sonata_config["run"]["dt"]

    def test_time_window_recording_keeps_its_window(self, sonata_config):
        assert sonata_config["reports"]["VoltageWindow"]["end_time"] == SIMULATION_LENGTH

    def test_manipulations_become_supported_connection_overrides(self, sonata_config):
        overrides = sonata_config["connection_overrides"]
        assert [(override["name"], override["weight"]) for override in overrides] == [
            ("Scale", 0.5),
            ("Disconnect", 0.0),
        ]
        for override in overrides:
            for unsupported in (
                "spont_minis",
                "synapse_configure",
                "modoverride",
                "neuromodulation_dtc",
                "neuromodulation_strength",
            ):
                assert unsupported not in override


class TestSpikeReplay:
    """A replayed spike train drives the neurons its target names.

    ``_get_spike_replay`` keeps the edges leading out of the spiking neurons and into the
    input's ``node_set``, which the generation task fills with the stimulus's target neuron set.
    So the target selects who *receives* the replay, and restricting it narrows delivery.
    """

    @staticmethod
    def _run_replay(tmp_path: Path, *, target: list[int] | None) -> dict[int, int]:
        sim_conf = Brian2CircuitSimulationScanConfig.empty_config()
        sim_conf.set(Info(campaign_name="T", campaign_description="T"), name="info")

        source = PointPopulationIDNeuronSet(
            population="drosophila", neuron_ids=NamedTuple(name="source", elements=[0])
        )
        sim_conf.add(source, name="Neuron0")

        target_ref = None
        if target is not None:
            targeted = PointPopulationIDNeuronSet(
                population="drosophila", neuron_ids=NamedTuple(name="target", elements=target)
            )
            sim_conf.add(targeted, name="Targeted")
            target_ref = targeted.ref

        # Twelve spikes a tenth of a millisecond apart: enough to push the postsynaptic
        # neurons over threshold before the membrane potential decays back.
        ticks = RegularTimestamps(start_time=0.0, number_of_repetitions=12, interval=0.1)
        sim_conf.add(ticks, name="Ticks")
        sim_conf.add(
            FullySynchronousSpikeStimulus(
                source_neuron_set=source.ref,
                targeted_neuron_set=target_ref,
                timestamps=ticks.ref,
            ),
            name="Replay",
        )
        sim_conf.set(
            Brian2CircuitSimulationScanConfig.Initialize(
                circuit=Circuit(name="drosophila", path=str(CIRCUIT_CONFIG)),
                simulation_length=SIMULATION_LENGTH,
            ),
            name="initialize",
        )

        scan = GridScanGenerationTask(
            form=sim_conf.validated_config(),
            output_root=tmp_path / "scan",
            coordinate_directory_option="ZERO_INDEX",
        )
        scan.execute()
        run_tasks_for_generated_scan(scan)

        net = brian2_runner.run_sonata_brian2_trial(
            tmp_path / "scan" / "0" / "simulation_config.json"
        )
        return {i: len(times) for i, times in net.spike_monitors[POPULATION].spike_trains().items()}

    def test_an_untargeted_replay_reaches_everything_the_source_projects_onto(self, tmp_path):
        spikes = self._run_replay(tmp_path, target=None)

        # No target means every point neuron, so both of neuron 0's postsynaptic partners fire.
        assert spikes[1] > 0
        assert spikes[2] > 0

    def test_a_restricted_target_narrows_delivery_to_that_neuron_set(self, tmp_path):
        spikes = self._run_replay(tmp_path, target=[1])

        # Only the edges into neuron 1 survive, so neuron 2 never hears the replay.
        assert spikes[1] > 0
        assert spikes[2] == 0


class TestUntargetedBlocks:
    """A block left without a target falls back to the simulation-wide default neuron set."""

    @staticmethod
    def _generate_untargeted(tmp_path: Path) -> dict:
        sim_conf = Brian2CircuitSimulationScanConfig.empty_config()
        sim_conf.set(Info(campaign_name="T", campaign_description="T"), name="info")

        sim_conf.add(Brian2DirectPoissonStimulus(), name="Poisson")
        sim_conf.add(
            ConstantCurrentClampSomaticStimulus(amplitude=1.2e10, duration=4.0),
            name="Constant",
        )
        sim_conf.add(SimulationDtSomaVoltageRecording(), name="Voltage")
        sim_conf.add(DisconnectSynapticManipulation(), name="Disconnect")

        sim_conf.set(
            Brian2CircuitSimulationScanConfig.Initialize(
                circuit=Circuit(name="drosophila", path=str(CIRCUIT_CONFIG)),
                simulation_length=SIMULATION_LENGTH,
            ),
            name="initialize",
        )

        scan = GridScanGenerationTask(
            form=sim_conf.validated_config(),
            output_root=tmp_path / "scan",
            coordinate_directory_option="ZERO_INDEX",
        )
        scan.execute()
        run_tasks_for_generated_scan(scan)

        return json.loads((tmp_path / "scan" / "0" / "simulation_config.json").read_text())

    def test_untargeted_blocks_use_the_simulation_default(self, tmp_path):
        sonata_config = self._generate_untargeted(tmp_path)
        simulation_default = "Default: All Point Neurons"

        # There is one default, and every reused block falls back to it -- which is what makes
        # the config's PointNeuronSetReference label unambiguous.
        assert sonata_config["node_set"] == simulation_default
        assert sonata_config["inputs"]["Poisson"]["node_set"] == simulation_default
        assert sonata_config["inputs"]["Constant_0"]["node_set"] == simulation_default
        assert sonata_config["reports"]["Voltage"]["cells"] == simulation_default
        (override,) = sonata_config["connection_overrides"]
        assert override["source"] == override["target"] == simulation_default


class TestRunsInBrian2:
    """The generated config is accepted end-to-end by the Brian2 runner itself."""

    def test_generated_config_runs(self, tmp_path):
        _generate(tmp_path)
        net = brian2_runner.run_sonata_brian2_trial(
            tmp_path / "scan" / "0" / "simulation_config.json"
        )

        # The current injections drive the stimulated `sugar` neurons (0 and 1) to spike...
        spikes = dict(net.spike_monitors[POPULATION].spike_trains().items())
        assert len(spikes[0]) > 0
        assert len(spikes[1]) > 0

        # ...and the soma voltage report was recorded over the two of them.
        assert POPULATION in net.state_monitors
        assert net.state_monitors[POPULATION].v.shape[0] == 2

        # The overrides apply in block order: every synapse is halved, then sugar -> sugar is cut.
        weights = np.asarray(net.synapses[0].synapses.w[:] / brian2.units.mV)
        sugar = np.isin(net.synapses[0].synapses.i[:], [0, 1]) & np.isin(
            net.synapses[0].synapses.j[:], [0, 1]
        )
        npt.assert_allclose(weights[sugar], 0.0)
        npt.assert_allclose(weights[~sugar], 125.0)
