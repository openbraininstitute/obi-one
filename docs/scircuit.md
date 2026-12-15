---
tags:
  - circuit-simulation
---

# Small Circuit Simulations

Small circuit simulations in OBI-ONE simulate networks of interconnected neurons using SONATA circuit format. A "small circuit" is defined as a circuit containing up to 20 biophysical neurons.

## Overview

Circuit simulations model networks of neurons with their synaptic connections, allowing you to study network dynamics, connectivity patterns, and emergent behaviors. Unlike single cell simulations, circuit simulations include:

- **Multiple neurons**: Networks of interconnected biophysical neurons
- **Synaptic connections**: Edges between neurons with synaptic mechanisms
- **Neuron sets**: Flexible selection of which neurons to simulate
- **Synaptic manipulations**: Ability to modify synaptic properties during simulation

## Key Components

### CircuitSimulationSingleConfig

The `CircuitSimulationSingleConfig` class (located in `obi_one/scientific/tasks/generate_simulations/config/base.py`) is used to configure circuit simulations. It includes:

- **Circuit**: A SONATA circuit to simulate (can be `Circuit` or `CircuitFromID`)
- **Neuron Sets**: Dictionary of neuron sets defining which neurons to include
- **Node Set**: Reference to the specific neuron set to simulate (must be biophysical)
- **Synaptic Manipulations**: Optional modifications to synaptic properties
- **Parameter Modifications**: Optional modifications to neuron and channel parameters (MEModel only)
- **Simulation Parameters**: Duration, timestep, initial voltage, extracellular calcium
- **Stimuli**: Various stimulus types that can be applied to the network
- **Recordings**: Voltage and other electrophysiological recordings

### Circuit Class

The `Circuit` class (`obi_one/scientific/library/circuit.py`) represents a SONATA circuit:

- **Path**: Points to a SONATA circuit configuration file
- **Node Populations**: Groups of neurons (biophysical, point neurons, virtual)
- **Edge Populations**: Synaptic connections between populations
- **Node Sets**: Predefined or custom sets of neurons
- **Connectivity Matrix**: Optional connectivity matrix for analysis

### GenerateSimulationTask

The `GenerateSimulationTask` class (`obi_one/scientific/tasks/generate_simulations/task/task.py`) handles circuit simulation configuration:

1. **Resolves the circuit**: Loads circuit from path or entity database
2. **Initializes SONATA config**: Sets up simulation parameters (duration, timestep, conditions)
3. **Configures synaptic mechanisms**: Adds ProbAMPANMDA_EMS and ProbGABAAB_EMS mechanisms
4. **Resolves neuron sets**: Processes neuron set definitions and writes node_sets.json
5. **Adds inputs**: Configures stimuli (current clamp, spike trains, etc.)
6. **Adds reports**: Configures recordings (voltage traces, spikes)
7. **Adds manipulations**: Applies synaptic manipulations if specified
8. **Writes simulation config**: Generates simulation_config.json in SONATA format

### Simulation Execution

Circuit simulations use the same execution backend as single cell simulations (`obi_one/scientific/library/simulation_execution.py`):

- **BlueCelluLab Backend**: Primary simulation backend using NEURON
- **MPI Support**: Distributed execution across multiple processes, one per two cells, at most one per CPU: the task passes `available_cpus()` (`obi_one/utils/process.py`) to `run_simulation`, which is the launch-system's `JOB_CPUS`, or the CPUs the process may run on when it is unset, as in local runs
- **Cell Distribution**: Automatically distributes neurons across MPI ranks
- **Result Gathering**: Collects voltage traces and spikes from all ranks

## Circuit Scale Classification

Circuits are automatically classified by size (`obi_one/scientific/tasks/circuit_extraction.py`):

- **Single**: 1 neuron
- **Pair**: 2 neurons  
- **Small**: 3-20 neurons (`_MAX_SMALL_MICROCIRCUIT_SIZE = 20`)
- **Microcircuit**: >20 neurons

Small circuits (≤20 neurons) are optimized for rapid testing and development, while larger circuits require more computational resources.

## Configuration Structure

A typical circuit simulation configuration includes:

```python
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.blocks.neuron_sets.deprecated import AllNeurons
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationSingleConfig,
)

config = CircuitSimulationSingleConfig(
    initialize=CircuitSimulationSingleConfig.Initialize(
        circuit=CircuitFromID(id="..."),
        node_set=NeuronSetReference(block_dict_name="neuron_sets", block_name="All Biophys"),
        simulation_length=3000.0,  # ms
        v_init=-80.0,  # mV
        extracellular_calcium_concentration=1.1,  # mM
        random_seed=1
    ),
    neuron_sets={
        "All Biophys": AllNeurons(sample_percentage=100.0, sample_seed=1)
    },
    stimuli={...},
    recordings={...},
    synaptic_manipulations={...},
    parameter_modifications={...},
    timestamps={...}
)
```

## Key Parameters

### Initialize Block

- **circuit**: Circuit to simulate (can be `Circuit` or `CircuitFromID`)
- **node_set**: Neuron set reference specifying which neurons to simulate (must be biophysical)
- **simulation_length**: Duration in milliseconds (default: 1000.0 ms)
- **v_init**: Initial membrane potential in millivolts (default: -80.0 mV)
- **extracellular_calcium_concentration**: Extracellular calcium concentration in mM (default: 1.1 mM)
- **random_seed**: Random seed for reproducibility
- **timestep**: Simulation time step in ms (default: 0.025 ms)
- **spike_location**: Location for spike detection - "soma" or "AIS" (default: "soma")
- **simulator**: `NEURON` (default) or `CORENEURON`, written to the SONATA config's `target_simulator`. LFP recordings need CoreNEURON, and electric field stimuli need NEURON.

### Neuron Sets

Neuron sets define which neurons participate in the simulation:

- **AllNeurons**: All biophysical neurons in the circuit
- **IDNeuronSet**: Specific neurons by ID
- **PropertyNeuronSet**: Neurons matching specific properties
- **PredefinedNeuronSet**: Predefined sets from the circuit
- **CombinedNeuronSet**: Logical combinations of other sets

The `initialize.node_set` must reference a biophysical neuron set.

### Synaptic Mechanisms

Circuit simulations automatically include synaptic mechanisms:

- **ProbAMPANMDA_EMS**: Excitatory AMPA/NMDA synapses with single vesicle minis
- **ProbGABAAB_EMS**: Inhibitory GABA-A/B synapses with single vesicle minis

These mechanisms support:
- Initial depletion state
- Single vesicle mini events
- Probabilistic release

### Synaptic Manipulations

Optional modifications to synaptic properties:

- **ScaleWeightSynapticManipulation**: Scale the weight (conductance) of every synapse between two neuron sets

Manipulations are applied as `connection_overrides` in the SONATA config.

### Parameter Modifications

Modifications to neuron and channel parameters for MEModel circuits:

#### BySectionListNeuronalParameterModification
Modify ion channel RANGE variables (e.g., conductances) with different values for different section lists.
- **Neuron Set**: Target neurons for modification
- **Variable Name**: Name of the RANGE variable (e.g., `gCa_HVAbar_Ca_HVA2`)
- **Section List Modifications**: Dictionary mapping section lists to values (e.g., `{"somatic": 0.1, "axonal": 0.2}`)

#### ByNeuronNeuronalParameterModification
Modify ion channel GLOBAL variables that apply to the entire neuron.
- **Neuron Set**: Target neurons for modification
- **Variable Name**: Name of the GLOBAL variable (e.g., `ena_NaTg`)
- **New Value**: New value for the variable

Both modification types generate SONATA `conditions.modifications` entries:
- **section_list**: Applies modification to specific section lists (RANGE variables)
- **configure_all_sections**: Applies modification to all sections (GLOBAL variables or `all` section list)

### Stimuli

Various stimulus types for network activation:

- **Current clamp stimuli**: Constant, linear, sinusoidal, etc.
- **Spike-based stimuli**: Poisson, synchronous, sinusoidal Poisson
- **Targeted stimuli**: Can target specific neuron sets

### Recordings

Recordings capture network activity:

- **SomaVoltageRecording**: Voltage traces from soma
- **TimeWindowSomaVoltageRecording**: Voltage within specific time windows
- **SummedExtracellularElectrodeArrayRecordingBlock** / **TimeWindowSummedExtracellularElectrodeArrayRecordingBlock**: Extracellular signal (LFP) per electrode, summed over the recorded neurons (SONATA `"method": "sum"`), for the full experiment or a time window
- **ExtracellularElectrodeArrayRecordingBlock** / **TimeWindowExtracellularElectrodeArrayRecordingBlock**: Each recorded neuron's contribution to the extracellular signal (LFP) per electrode, for the full experiment or a time window. Not offered by circuit simulations for now (left out of their recordings union), as its output grows with the number of neurons
- **Spike detection**: Automatic spike detection and recording

#### SummedExtracellularElectrodeArrayRecordingBlock

Records the extracellular signal seen by each electrode of a recording array, summed over the recorded neurons: one trace per electrode for each population of the neuron set. Only available for circuit simulations, since the signal is computed from a weight matrix covering the whole circuit. It is offered at every circuit scale. `TimeWindowSummedExtracellularElectrodeArrayRecordingBlock` records only between its Start time and End time.

- **Extracellular Recording Array**: ID of a `SimulatableExtracellularRecordingArray` entity, built for the circuit being simulated by `CreateExtracellularRecordingArrayTask`. Generation refuses an array built for another circuit.
- **Neuron Set**: Neurons contributing to the signal
- **Timestep**: Interval between recorded samples in ms (default 0.1 ms, at least 0.025 ms)

`CreateExtracellularRecordingArrayTask` builds the circuit 50 cells per MPI process at a time and computes the weights 2,000 segments at a time, so its memory barely grows with the circuit or the array. The weights file holds 8 bytes per segment and electrode, and the task asks for disk to fit it, assuming 1,000 segments per cell, up to the 200 GB a task can have: about 23 million cells × electrodes, such as 10,000 cells with 2,300 electrodes. Its time limit allows 4 s per cell in each process: microcircuits need under 1 s, but nbS1-O1 (211,712 cells) needs about 3 s, as its morphologies are read from a 12.6 GB container over S3.

The block emits a SONATA report of type `lfp` whose `electrodes_file` is named after the array, `<array id>.h5`, and generation links the array to the Simulation entity through its `recording_arrays`:

```json
"reports": {
  "LFPRecording": {
    "cells": "AllBiophysical",
    "type": "lfp",
    "sections": "all",
    "unit": "V",
    "dt": 0.1,
    "start_time": 0.0,
    "end_time": 100.0,
    "electrodes_file": "9f8ac5a5-4b6c-4e57-9a2f-2e3f7d0b1c44.h5",
    "method": "sum"
  }
}
```

Nothing is downloaded at generation. The weight matrix (the array's `electrode_array_weight_matrix` asset) holds a weight per electrode for every segment of the circuit, so it can be large, and generation has no use for it. It is fetched when the simulation is run: entitysdk's `stage_simulation` downloads the matrix of every array linked to the Simulation, identifies which report each belongs to by the file name, and rewrites `electrodes_file` to point at the staged copy. That is why the file is named after the array and not after the report: `stage_simulation` reads the array's id back out of the name to match each report to an array linked to the Simulation, so any other name fails staging.

The signal the simulation records is registered on its SimulationResult as an `lfp_report` asset, apart from the voltage reports: the run reads the simulation config to tell which of its output files are lfp reports.

LFP reports always record the membrane current (`i_membrane`), so unlike compartment reports they take no `variable_name`.

LFP recordings need CoreNEURON, since neurodamus computes LFP reports only under CoreNEURON, as the SONATA spec also requires. A simulation with one must choose `CORENEURON` as its simulator in the Initialize block, and generation refuses an LFP recording under `NEURON` rather than switching simulator behind the user's back. Both simulators run through the same launch tasks.

Report names and targets keep their whitespace, such as the web app's `Recording 0` and the default `Default: All Biophysical Neurons`. CoreNEURON reads them from `report.conf`, a whitespace-separated file, so neurodamus replaces the whitespace there and renames each report's file back afterwards ([neurodamus#590](https://github.com/openbraininstitute/neurodamus/pull/590)). Older neurodamus versions abort on such names.

Electric field stimuli need NEURON: they are applied through NEURON's `extracellular` mechanism, which CoreNEURON cannot simulate, so generation refuses them under `CORENEURON`. A simulation therefore cannot have both an LFP recording and an electric field stimulus.

The weight matrix's scaling factors are in V/nA, as the SONATA spec defines them, so the recorded LFP is in volts. The report says so with `"unit": "V"`, which neurodamus passes on to label the output file. Left unset, libsonata defaults every report's unit to `mV`, and the file would claim millivolts.

## Running Simulations

### Using GenerateSimulationTask

```python
from obi_one.scientific.tasks.generate_simulations.task.task import GenerateSimulationTask

task = GenerateSimulationTask(config=config)
task.execute(db_client=db_client, entity_cache=False)
```

The task generates:
- `simulation_config.json`: SONATA simulation configuration
- `node_sets.json`: Custom node set definitions
- Circuit staging: Downloads and stages circuit files if using `CircuitFromID`

### Direct Execution

After generating the simulation config:

```python
from obi_one.scientific.library.simulation_execution import run

run(
    simulation_config="path/to/simulation_config.json",
    simulator="bluecellulab",
    save_nwb=True
)
```

## Output

Simulation outputs include:

- **Voltage traces**: Time-series voltage data for all recorded neurons
- **Spike times**: Detected action potentials for all neurons
- **NWB files**: Neurodata Without Borders format for standardized data storage
- **Reports**: Various analysis reports generated by BlueCelluLab
- **Spike files**: HDF5 files with spike times by population

## Differences from Single Cell Simulations

| Feature | Single Cell (MEModel) | Circuit Simulation |
|---------|----------------------|---------------------|
| Neurons | 1 | Multiple (network) |
| Synapses | Optional (MEModelWithSynapses) | Always present |
| Neuron Sets | Not applicable | Required |
| Synaptic Mechanisms | Optional | Always enabled |
| Connectivity | None | Full network connectivity |
| Stimuli | Direct to cell | Can target neuron sets |
| Output | Single cell traces | Network-wide activity |

## Examples

See the examples directory for notebook examples:

- `examples/obi_one/scientific/tasks/generate_simulations/NEURON/circuit/` - Small circuit simulation examples
- `examples/obi_one/scientific/tasks/generate_simulations/` - Circuit simulation configuration examples
