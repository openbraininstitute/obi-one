---
tags:
  - circuit-simulation
---

# NEST Point Neuron Simulations

NEST simulations in OBI-ONE run point neuron networks from a SONATA-extension circuit (`target_simulator: "NEST"`, defined by the [`sonata_nest`](https://sonata-extension.readthedocs.io/) spec). Node populations are `nest_point` / `virtual`, edge populations are `nest_chemical`, and `/0/model_type` of a node population equals its `type`. NEST and NESTML are optional: install them with `pip install obi-one[nest]`. NEST needs no SONATA/HDF5 support, since `libsonata` reads the network files and the network is built through PyNEST. The code lives in `obi_one/scientific/library/simulation/nest/`.

## Loader

`NestSonataNetwork` reads the simulation and circuit configs through `libsonata` and mirrors the stock `nest.SonataNetwork` API:

```python
from obi_one.scientific.library.simulation.nest.simulate_nest import NestSonataNetwork

net = NestSonataNetwork("simulation_config.json")
net.BuildNetwork()         # Create() + Connect()
net.add_spike_recorders()  # one spike_recorder per non-virtual population
net.Simulate()             # runs for run.tstop ms
```

- **Point neurons** are created per model template with its `params`, then the per-node `dynamics_params` from the nodes file.
- **Virtual populations** get no NEST nodes. Each `synapse_replay` input delivers the spikes of every population in its spike file through the edge populations whose source is that population, to the targets in the input's `node_set` (as for the other simulators). The source can be a virtual population or a simulated one, whose spikes are then replayed through its own edges on top of its activity.
- **Replay** creates one `spike_train_injector` per input, population and source node that has spikes in `[delay, delay + duration)`; the spike times are not shifted. The injectors are in `NestSonataNetwork.replay_collections`. An input whose node set contains no node of the populations those edges reach raises a `ValueError`. One whose spiking nodes have no edge to a node of its node set, which depends on the edges and so cannot be refused at generation, or that has no spikes in the window, logs a warning and delivers nothing.
- **Synapses** get the template's `model` and `params`, then per-edge `syn_weight`/`delay`, then per-edge `dynamics_params` (e.g. `U`, `u`, `tau_rec`, `tau_fac`, `receptor_type`). Edges are connected with one `nest.Connect` call per template, passing the per-edge values as arrays.
- **Current clamps**: `linear`, `pulse` and `sinusoidal` inputs inject their current (nA in the config, pA in NEST) into the `nest_point` nodes of their `node_set` through a `dc_generator`, `step_current_generator` or `ac_generator`. Times are rounded to steps of `run.dt`, and a window that starts before the second step starts there. Currents on the same node add up. NEST's `izhikevich` model has no membrane capacitance and adds an injected current (pA) to dV/dt (mV/ms) as it is, so a clamp reaches its nodes with weight `1 / C_m`, read per node from the node attribute `/0/C_m` (pF, written by sonata-simplify). A clamp on `izhikevich` nodes without `/0/C_m` raises a `ValueError`; other models get the current unscaled.
- **Reports**: enabled soma reports of `v` are recorded with one `multimeter` per population and written to the report's `file_name` as SONATA soma reports, readable with `libsonata.SomaReportReader`. `run_simulation` runs NEST one minimum delay past `tstop` after the spikes are collected, because a multimeter delivers its samples that late; the spike report keeps only the spikes up to `tstop`.
- **Connection overrides**: `weight` is a factor on the circuit weight of each synapse, including the synapses of the spike replays, so overrides do not compound. `synapse_delay_override` replaces the delay, and `delay` is the time at which the override takes effect (a multiple of `run.dt`): the simulation is split there. `run.tstop` must be a multiple of `run.dt`, or the run raises a `ValueError`. Other fields are errors.
- **Spikes at 0 ms** are replayed one step of `run.dt` later: NEST's `spike_train_injector` cannot emit a spike at 0 ms, so the injectors are created with `shift_now_spikes`. Every other spike time is kept, so a node's spikes at 0 ms and in the first step arrive in the same step: `[0.0, 0.05, 0.1]` with `run.dt` 0.1 delivers three spikes' input at once.
- **Initial voltage**: an explicit `conditions.v_init` sets every nest_point node's `V_m` after creation (matching NEURON-shaped configs). Without it, NEST keeps the model's resting potential.
- **Ignored**: the top-level `node_set` (NEST always simulates every nest_point node; use report `cells` or input `node_set` for subsets — a warning is logged when that set does not cover every nest_point node, or when it cannot be resolved), other `conditions` keys, `run.spike_threshold`, `run.integration_method`, `run.nsteps_block` and `represents_physical_electrode` log a warning and are ignored. `represents_physical_electrode`, which every generated input sets, is reported once per run with the names of its inputs.
- **Templates** are read as `<point_neuron_models_dir>/<model_template>.json`. The directory is set on each population in the circuit config, or once under `components` as a default for populations without their own (libsonata resolves the default). Node and edge populations that share a directory must use distinct template names. The names in `params` and `dynamics_params` must be parameters of the NEST model (`nest.GetDefaults(<model>)` lists them). Before any node or synapse is created, the loader raises a `ValueError` that names the population, the template, the model and the unknown names.

`run_simulation(simulation_config, num_threads=1, nestml_cache_dir=None)` does all of the above and returns `SimulationResults`: the spikes of every non-virtual population in the config's `output.spikes_file`, as a SONATA spike report, and the soma reports.

## Simulation campaigns

NEST simulation campaigns are configured with `NestCircuitSimulationScanConfig` (or `NestCircuitSimulationSingleConfig` for a single coordinate) in `obi_one/scientific/tasks/generate_simulations/config/nest/`, the NEST counterpart of the Brian2 config. It emits a `simulation_config.json` with `target_simulator: "NEST"` and `run.dt` 0.025 ms, and is served at `/generated/nest-circuit-simulation-scan-config-generate-grid`. Generating a campaign does not need NEST; running one does. Generation refuses a Duration that is not a multiple of `run.dt`, which the runner would stop on after launch. The circuit must have a `nest_point` population, and no node populations other than `nest_point` and `virtual` ones.

The config reuses the shared blocks, restricted to what the runner executes:

| Kind | Blocks |
| --- | --- |
| Stimuli | `ConstantCurrentClampSomaticStimulus`, `LinearCurrentClampSomaticStimulus`, `MultiPulseCurrentClampSomaticStimulus`, `SimulationDtSinusoidalCurrentClampSomaticStimulus`, and the seven spike stimuli (`synapse_replay`) |
| Recordings | `SomaVoltageRecording`, `TimeWindowSomaVoltageRecording`, each on its own Timestep (0.025 ms records every step) |
| Synaptic manipulations | `ConnectSynapticManipulation`, `DisconnectSynapticManipulation`, `ScaleWeightSynapticManipulation` |
| Neuron sets | point and virtual neuron sets, and `AllPopulationNeurons` (every neuron, of every population) |

`SinusoidalCurrentClampSomaticStimulus` is not offered, because NEST samples a sinusoid on the simulation timestep and would ignore its Timestep. Noise, Ornstein-Uhlenbeck, threshold-relative, voltage clamp and electric field stimuli have no NEST module in the spec. The simulation's neuron set is hidden, because NEST simulates every point neuron. The initial voltage is offered as for NEURON (default -80 mV): the runner sets every point neuron's `V_m` to it before the simulation starts.

Every untargeted block falls back to `"Default: All Point Neurons"`, except two sources, which the config declares in `default_blocks` and the form shows as their defaults. The virtual populations of a simplified circuit are its projections: they stay silent unless spikes are replayed from them, and all external input reaches the point neurons through them.

- The source of a spike stimulus defaults to `"Default: All Virtual Neurons"`. On a circuit without a virtual population, a spike stimulus has to name its source.
- The presynaptic set of a synaptic manipulation defaults to `"Default: All Neurons"`, every neuron of every population. An untargeted Disconnect, Connect or Scale weight therefore acts on every synapse onto its postsynaptic set, the projections as well as the recurrent synapses. Naming a point neuron set restricts it to the recurrent synapses, and a virtual one to the projections. A manipulation of a projection acts on its synapses only while spikes are replayed from it.

Neither default reads the circuit. In the service, generation stages only a circuit's nodes and node sets, so nothing at generation can depend on the edges.

Generation refuses, before anything is written, what the runner would refuse once launched:

- a circuit whose `target_simulator` is set and is not `NEST`. Every simulation configuration makes this check against its own simulator, so the NEURON, Brian2 and LearningEngine configurations refuse a NEST circuit;
- a circuit with populations other than `nest_point` and `virtual`, or without a `nest_point` population;
- a recording whose Timestep is not a multiple of 0.025 ms;
- a synaptic manipulation timed between two steps;
- a pulse longer than its period;
- a current clamp whose neuron set contains no `nest_point` neuron;
- a neuron set, used by any stimulus, recording or synaptic manipulation, that resolves to no neuron. The runner would fail on a node set filtering on an attribute the circuit lacks, and do nothing with an empty one. A simplified circuit keeps the node sets of the circuit it came from, such as `Excitatory = {"synapse_class": "EXC"}`, but not the attributes they filter on, so the message names those attributes;
- recordings over the memory limit.

The connection override and pulse checks call the runner's own parsing (`connection_overrides.parse_overrides`, `current_clamps.pulse_steps`), and the recording frames come from `soma_reports.Frames`, so generation and the runner agree.

Each recording has its own multimeter, sampled on its own Timestep over its own window, and NEST holds every sample until the run ends. Generation adds up neurons x frames over the recordings and refuses more than `MAX_NEST_RECORDED_SAMPLES` (4e7). The limit was measured with `simulate_nest` on circuits of unconnected neurons: about 104 bytes of peak memory per sample, so 4e7 samples take 4.2 GB of the job's 8 GB. A recording without a neuron set records every point neuron; a smaller neuron set, a shorter window or a coarser Timestep records fewer samples.

The config adds a hook to `BaseSimulationScanConfig`, which the other simulators keep as a no-op: `validate_sonata_config`, called by the generation task once the inputs, reports and connection overrides are assembled. The presynaptic set of the synaptic manipulations carries the `SYNAPTIC_MANIPULATION_SOURCE` reference tag; only the NEST config gives it a default, so the other simulators keep theirs.

`examples/obi_one/scientific/tasks/generate_simulations/NEST/nest_circuit_simulation.ipynb` is a worked example. It builds a campaign with these blocks for the NEST export of a simplified circuit (by default the newest export written by `run_simplification_local.ipynb`), generates the SONATA config, shows a refusal at generation, and runs the simulation with `run_simulation`.

## Simulation execution task

`circuit_simulation_nest_machine` is the launch-system task for NEST simulations, alongside the neurodamus and `brian2` machine tasks. It is selected when the simulation's (or circuit's) `target_simulator` is `NEST`. It stages the circuit and simulation config (reusing the neuron staging helper), calls `run_simulation` with one NEST thread per CPU in `JOB_CPUS` (one thread when it is unset), and registers the spike report and the soma reports as a `SimulationResult`. It is built on the shared `SimulationExecutionTask`, which the neuron execution tasks also subclass; each subclass only provides circuit staging and the simulator-specific run step. NEST ignores `OMP_NUM_THREADS` and starts on one thread, so the loader sets `nest.local_num_threads` when it resets the kernel. The thread count is also the number of virtual processes, which NEST uses to seed its random number streams, so a model with random elements gives different results on a different number of CPUs. The kernel is seeded from the simulation config's `run.random_seed` plus one, because NEST rejects a seed of 0; a negative seed raises `ValueError`. With the same seed and the same number of CPUs, a random model repeats its spikes. It is billed with the `NEST_CIRCUIT_SIMULATION` service subtype. It has no dedicated `image_type`: launch-system runs it on the default `python_3_12_compiler` image, and its dependencies are `launch_scripts/launch_task_for_single_config_asset/dependencies/nest.txt` (`obi-one[nest]`, with `nest-simulator` and `nestml` from PyPI). A source-built NEST executor image is planned but not connected yet.

## Progress

While simulated time advances, `NestSonataNetwork.Simulate` prints its progress to stdout in the form neurodamus and the Brian2 runner use, so the platform shows a running NEST simulation's percentage as it does for the others:

```
[t=250.00] Completed 25% ETA: 0:00:31
```

A line is printed at most every two seconds of wall time, and always at the end, by the `SimulationProgress` of `obi_one/scientific/library/simulation/progress.py`, which the Brian2 runner shares. PyNEST has no callback during a run, so NEST runs in about 100 chunks (`PROGRESS_CHUNKS`), with `nest.Run` within a `nest.RunManager`, and is also split where a connection override takes effect. Each chunk is a whole number of minimum delays, so it ends where one of NEST's update slices ends: the nodes draw their random numbers in the same order as in a single run, and the spikes and reports are the same. Chunks ending within a slice would change the results of random models such as `pp_psc_delta`. The time remaining leaves out NEST's first preparation, which builds its connection tables. NEST logs two INFO messages per run, so its messages below WARNING are hidden while it runs (`nest.verbosity`, from NEST 3.10); warnings still show. One is NEST's warning that a run is not a whole number of minimum delays: the runs on either side of an override that takes effect off that grid each log it, so with several such overrides it appears a few more times than with one run per override, for the same results.

## NESTML custom models

A template whose `model` is `nestml:<name>` references `<point_neuron_models_dir>/<name>.nestml`. On first use the loader runs NESTML to generate and compile a NEST extension module, installs it and creates nodes with the generated model. Modules are cached by source hash under the `nestml_cache_dir` given to `NestSonataNetwork` or `run_simulation`, by default `<circuit>/.nestml_cache/`. The simulation execution task passes `<coordinate_output_root>/nestml_cache`, because the staged circuit can be a read-only asset mount on the launch-system executors. The host needs `cmake`, `make` and a C++ compiler. Build failures raise `NestmlBuildError` with the path to the build output. Co-generated plastic (STDP) neuron/synapse pairs are not supported yet.

NESTML builds against the NEST in the environment, using the `nest-config` of `nest.build_info['prefix']`. A source build or conda NEST has a valid prefix and is used as it is. The PyPI `nest-simulator` wheel runs NEST, but its `nest-config` and `build_info['prefix']` point into the temporary directory the wheel was built in, and it uses the pre-C++11 `std::string` ABI. For the wheel, `nestml_build.nest_prefix` writes a `nest-config` wrapper next to the build output that sets the compiler (`CXX`, else `c++`), the include path, no libraries and the ABI flag, and passes every other option to the wheel's `nest-config`. The wheel therefore works for local testing, and needs a C++ compiler, CMake and the Boost and GSL headers on the host. See [nest-simulator#3762](https://github.com/nest/nest-simulator/issues/3762#issuecomment-4448756028) and [nestml#1384](https://github.com/nest/nestml/issues/1384) for the upstream reports; the ABI mismatch is not reported there. obi-one does not check for Boost or GSL headers; the environment must provide them. Models whose ODEs have no analytic solution (e.g. AdEx) are integrated with GSL and need its headers. Custom NESTML models in the cloud are planned but untested: the default executor image installs the PyPI wheel and may lack the headers a NESTML build needs.
