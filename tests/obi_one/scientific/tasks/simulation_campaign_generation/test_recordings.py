"""How recording blocks become the ``reports`` section of the generated SONATA config."""

import typing
from typing import get_args

import pytest
from pydantic import ValidationError

from obi_one.core.exception import OBIONEError
from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.neuron_sets.id import (
    BiophysicalPopulationIDNeuronSet,
    VirtualPopulationIDNeuronSet,
)
from obi_one.scientific.blocks.recordings.soma import (
    SomaVoltageRecording,
    TimeWindowSomaVoltageRecording,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationSingleConfig,
)
from obi_one.scientific.unions_and_references.recordings import (
    Brian2RecordingUnion,
    IonChannelModelRecordingUnion,
    NestRecordingUnion,
    RecordingUnion,
)
from obi_one.scientific.unions_and_references.simulations import (
    SIMULATION_GENERATION_SINGLE_CONFIGS,
)

from tests.obi_one.scientific.tasks.simulation_campaign_generation.conftest import (
    BIOPHYSICAL_POPULATION,
    DEFAULT_BIOPHYSICAL_NODE_SET,
    VIRTUAL_POPULATION,
    build_config,
    generate,
    union_member_names,
)

# Brian2 and learning-engine configs expose no recordings at all, so they are out of scope here.
CONFIGS_WITH_RECORDINGS = sorted(
    (
        config_class
        for config_class in get_args(SIMULATION_GENERATION_SINGLE_CONFIGS)
        if "recordings" in config_class.model_fields
    ),
    key=lambda config_class: config_class.__name__,
)

SOMA_REPORT_SHAPE = {
    "sections": "soma",
    "type": "compartment",
    "compartments": "center",
    "variable_name": "v",
    "unit": "mV",
}


class TestUnionCoverage:
    def test_every_recording_in_the_circuit_union_is_exercised(self):
        assert union_member_names(RecordingUnion) == {
            "MorphologyLocationVoltageRecording",
            "SomaVoltageRecording",
            "TimeWindowMorphologyLocationVoltageRecording",
            "TimeWindowSomaVoltageRecording",
        }

    def test_ion_channel_configs_add_a_variable_recording(self):
        """``IonChannelVariableRecording`` is reachable only from the database-backed config."""
        assert union_member_names(IonChannelModelRecordingUnion) == {
            "IonChannelVariableRecording",
            "SomaVoltageRecording",
            "TimeWindowSomaVoltageRecording",
        }

    @pytest.mark.parametrize("config_class", CONFIGS_WITH_RECORDINGS, ids=lambda cls: cls.__name__)
    def test_morphology_location_recordings_need_a_morphology_locations_dictionary(
        self, config_class
    ):
        """A config may only offer the recording if it has locations for it to reference.

        The reference is mandatory, so a config without a ``morphology_locations`` dictionary
        leaves the user no way to fill it. The ion channel configuration is the case this
        guards: it builds its circuit from the selected channel models, so it declares no
        morphology locations to record from.
        """
        recordings_union = get_args(config_class.model_fields["recordings"].annotation)[1]
        offers_morphology_locations = "MorphologyLocationVoltageRecording" in union_member_names(
            recordings_union
        )

        assert offers_morphology_locations == ("morphology_locations" in config_class.model_fields)

    def test_brian2_uses_the_simulation_timestep_recordings(self):
        """Brian2 rejects a report whose dt differs from the simulation's, so it gets its own."""
        assert union_member_names(Brian2RecordingUnion) == {
            "SimulationDtSomaVoltageRecording",
            "SimulationDtTimeWindowSomaVoltageRecording",
        }

    def test_nest_offers_the_soma_recordings_with_a_timestep_of_their_own(self):
        """NEST samples a report every whole number of steps, so a Timestep of its own works.

        The simulation-timestep variants share their titles, so offering them too would list two
        entries the form cannot tell apart; a Timestep of 0.025 ms records every step.
        """
        assert union_member_names(NestRecordingUnion) == {
            "SomaVoltageRecording",
            "TimeWindowSomaVoltageRecording",
        }

    def test_the_variants_a_simulator_offers_have_distinct_titles(self):
        """The form tells the offered recordings apart by their titles."""
        for union in (NestRecordingUnion, Brian2RecordingUnion):
            members = typing.get_args(typing.get_args(union)[0])
            titles = [member.title for member in members]
            assert len(titles) == len(set(titles))


class TestSomaVoltageRecording:
    def test_report_shape(self, circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Voltage": SomaVoltageRecording()},
        )

        result = generate(config, tmp_path)

        assert result.reports["Voltage"] == {
            "cells": DEFAULT_BIOPHYSICAL_NODE_SET,
            **SOMA_REPORT_SHAPE,
            "dt": 0.1,
            "start_time": 0.0,
            "end_time": 100.0,
        }

    def test_end_time_follows_the_simulation_length(self, circuit, tmp_path):
        """A plain soma recording spans the whole simulation."""
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Voltage": SomaVoltageRecording()},
            initialize={"simulation_length": 400.0},
        )

        result = generate(config, tmp_path)

        assert result.reports["Voltage"]["end_time"] == pytest.approx(400.0)

    def test_custom_timestep(self, circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Voltage": SomaVoltageRecording(dt=0.5)},
        )

        result = generate(config, tmp_path)

        assert result.reports["Voltage"]["dt"] == pytest.approx(0.5)

    def test_explicit_neuron_set_is_recorded_from(self, circuit, tmp_path):
        target = BiophysicalPopulationIDNeuronSet(
            population=BIOPHYSICAL_POPULATION,
            neuron_ids=NamedTuple(name="target", elements=[0, 1]),
        )
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={
                "Target": target,
                "Voltage": lambda: SomaVoltageRecording(neuron_set=target.ref),
            },
        )

        result = generate(config, tmp_path)

        assert result.reports["Voltage"]["cells"] == "Target"


class TestTimeWindowSomaVoltageRecording:
    def test_window_bounds_are_used_verbatim(self, circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Window": TimeWindowSomaVoltageRecording(start_time=20.0, end_time=60.0)},
        )

        result = generate(config, tmp_path)

        assert result.reports["Window"]["start_time"] == pytest.approx(20.0)
        assert result.reports["Window"]["end_time"] == pytest.approx(60.0)

    def test_window_does_not_extend_to_the_simulation_length(self, circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Window": TimeWindowSomaVoltageRecording(start_time=0.0, end_time=10.0)},
            initialize={"simulation_length": 500.0},
        )

        result = generate(config, tmp_path)

        assert result.reports["Window"]["end_time"] == pytest.approx(10.0)

    def test_sweeping_one_bound_is_accepted(self):
        recording = TimeWindowSomaVoltageRecording(start_time=[0.0, 10.0], end_time=100.0)

        assert recording.start_time == [0.0, 10.0]

    def test_a_swept_bound_reaching_the_other_is_refused(self):
        with pytest.raises(ValidationError, match=r"\(100.0 to 100.0 ms\)"):
            TimeWindowSomaVoltageRecording(start_time=[0.0, 100.0], end_time=100.0)

    def test_a_backwards_window_is_a_validation_error(self):
        with pytest.raises(ValidationError, match="End time must be later than start time"):
            TimeWindowSomaVoltageRecording(start_time=60.0, end_time=20.0)


class TestReportsSection:
    def test_several_recordings_produce_independent_reports(self, circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={
                "Whole run": SomaVoltageRecording(),
                "First window": TimeWindowSomaVoltageRecording(start_time=0.0, end_time=10.0),
            },
        )

        result = generate(config, tmp_path)

        assert set(result.reports) == {"Whole run", "First window"}

    def test_no_recordings_yields_an_empty_reports_section(self, circuit_config, tmp_path):
        result = generate(circuit_config(), tmp_path)

        assert result.reports == {}

    def test_a_config_without_a_recordings_field_still_gets_an_empty_section(
        self, learning_engine_config, tmp_path
    ):
        """Learning Engine configs expose no recordings, but the SONATA key is still emitted."""
        config = learning_engine_config()
        assert not hasattr(config, "recordings")

        result = generate(config, tmp_path)

        assert result.reports == {}

    def test_recording_from_a_virtual_neuron_set_is_rejected(self, circuit, tmp_path):
        """There is nothing to record on a virtual population."""
        virtual = VirtualPopulationIDNeuronSet(
            population=VIRTUAL_POPULATION,
            neuron_ids=NamedTuple(name="virtual", elements=[0, 1]),
        )
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks={"Virtual": virtual, "Voltage": SomaVoltageRecording()},
        )
        config.recordings["Voltage"].neuron_set = config.neuron_sets["Virtual"].ref

        with pytest.raises(OBIONEError, match="should be non-virtual"):
            generate(config, tmp_path)
