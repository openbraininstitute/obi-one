"""Module with shared types."""

import os
from enum import StrEnum, auto

StrOrPath = str | os.PathLike[str]


class SimulationBackend(StrEnum):
    bluecellulab = auto()
    neurodamus = auto()


class ScanType(StrEnum):
    """How the parameters of a scan that hold several values are combined into coordinates.

    `grid`: every combination of their values. `coupled`: their values are paired by position,
    the first value of each in the first coordinate and so on, so they must all hold the same
    number of values.
    """

    grid = auto()
    coupled = auto()


class TaskType(StrEnum):
    """Task type identifiers."""

    # Task types supported for job submission (via the launch-system)
    circuit_extraction = auto()
    circuit_single_build = auto()
    circuit_simulation = auto()
    circuit_simulation_inait_machine = auto()
    circuit_simulation_neuron = auto()
    circuit_simulation_neurodamus_cluster = auto()
    circuit_simulation_neurodamus_machine = auto()
    circuit_simulation_brian2_machine = auto()
    circuit_simulation_nest_machine = auto()
    circuit_synaptic_physiology_assignment = auto()
    em_cell_mesh_conversion = auto()
    em_synapse_mapping = auto()
    efeature_extraction = auto()
    emodel_optimization = auto()
    emodel_validation = auto()
    extracellular_recording_weights_calculation = auto()
    ion_channel_fitting = auto()
    memodel_build = auto()
    ion_channel_model_simulation_execution = auto()
    single_neuron_simulation_execution = auto()
    single_neuron_synaptome_simulation_execution = auto()
    mesh_lod_generation = auto()
    morphology_skeletonization = auto()

    # Task types supported for local-only execution (via scan generation / direct dispatch)
    basic_connectivity_plots = auto()
    brian2_circuit_simulation = auto()
    nest_circuit_simulation = auto()
    connectivity_matrix_extraction = auto()
    electrophysiology_metrics = auto()
    folder_compression = auto()
    ion_channel_model_simulation = auto()
    learning_engine_circuit_simulation = auto()
    me_model_simulation = auto()
    me_model_with_synapses_circuit_simulation = auto()
    morphology_containerization = auto()
    morphology_decontainerization = auto()
    morphology_locations = auto()
    morphology_metrics = auto()
    circuit_simplification = auto()
    pd14_network_write = auto()
    memodel_validation = auto()
