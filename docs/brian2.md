---
tags:
  - circuit-simulation
---

# Brian2 Point Neuron Simulations

Brian2 simulations in OBI-ONE run point neuron networks from a SONATA circuit, targeting the [Brian2](https://brian2.readthedocs.io/) simulator instead of NEURON. They are configured with `Brian2CircuitSimulationScanConfig` (or `Brian2CircuitSimulationSingleConfig` for a single coordinate), which emits a `simulation_config.json` with `target_simulator: "Brian2"`.

Campaign/config generation does not need the Brian2 Python package. Running a simulation does: install the optional extra with `make install-brian2` or `pip install 'obi-one[brian2]'`. Launch-system jobs use `launch_scripts/launch_brian2_simulation/dependencies/brian2.txt`.

The generated config is executed by `obi_one/scientific/library/simulation/brian2/simulate_brian2.py`, which translates the SONATA config into a Brian2 network.

## Overview

A Brian2 simulation differs from a NEURON circuit simulation in a few important ways:

- **Point neurons, not biophysical ones**: the circuit's `brian2_point` node populations take their neuron and synapse models from templates in `point_neuron_models_dir`. There are no morphologies, so nothing can be targeted per-compartment.
- **Virtual populations only replay spikes**: a circuit may also have `virtual` populations, such as the thalamic projections of a simplified circuit. They get no neurons; a spike stimulus replays their spikes through their edges.
- **One integration timestep**: everything the simulation samples or plays back is clocked by
  `run.dt`.

## Circuit

The runner reads circuits in the format of the SONATA extension's [Brian2 page](https://sonata-extension.readthedocs.io/en/latest/sonata_brian2.html): one or more `brian2_point` node populations, any number of `virtual` ones, and `brian2_synapse` edge populations, none of which ends on a virtual population. Each `brian2_point` population is one `NeuronGroup`, and each edge population between two of them one `Synapses`.

- A neuron template's `dynamics_params` are set per node, from the nodes file's `/0/dynamics_params/<name>`: a simplified circuit's adaptive exponential neurons take their capacitance, leak, reversal, threshold, reset and adaptation this way, while `namespace` holds the constants every node shares.
- A synapse template's `dynamics_params` (or `dynamics`, its earlier name) are set per edge, from `/0/dynamics_params/<name>` or, failing that, `/0/<name>`. Listing `delay` there reads each edge's delay from `/0/delay`; otherwise every synapse has the template's `delay`.
- Spikes are written per population, and so is a soma voltage report: one population group for each `brian2_point` population it records. A report whose `cells` names virtual nodes is refused; a report without `cells` records the point neurons of the simulation's `node_set`, which may hold virtual nodes too.

A Brian2 configuration refuses, before generating anything, a circuit with another population type, or with no `brian2_point` population, since the runner cannot build a network from it.

## Reused blocks

The Brian2 config composes the same blocks as the other simulation configurations, restricted to
what the runner can execute.

### Stimuli

| Block | SONATA module |
| --- | --- |
| `Brian2DirectPoissonStimulus` | `poisson` |
| `ConstantCurrentClampSomaticStimulus` | `linear` |
| `LinearCurrentClampSomaticStimulus` | `linear` |
| `MultiPulseCurrentClampSomaticStimulus` | `pulse` |
| `SimulationDtSinusoidalCurrentClampSomaticStimulus` | `sinusoidal` |
| `PoissonSpikeStimulus` and the other spike stimuli | `synapse_replay` |

The current injections are played into the neurons as a `TimedArray` and summed per target
neuron set. `Brian2DirectPoissonStimulus` instead kicks the membrane potential directly, bypassing
the circuit's synapses: every neuron in its target draws an independent Poisson train, from a
`brian2.PoissonGroup` with one source per targeted neuron, wired one-to-one onto it. Its cost
follows the size of the target, not how the target's node IDs are laid out. The spike stimuli
generate a spike file, which the runner replays through a `SpikeGeneratorGroup` wired with the
circuit's *own* connectivity: one generator per population of the file, connected through every edge population that leaves it.

A sinusoid has to be sampled fast enough to be represented, so
`SimulationDtSinusoidalCurrentClampSomaticStimulus` is refused when its frequency reaches the
Nyquist limit of the timestep it is sampled at — 20 kHz for Brian2's 0.025 ms. The limit is checked
when the configuration is generated rather than declared on the field, because the same block is
sampled at different timesteps in different simulations, and `SinusoidalCurrentClampSomaticStimulus`
sets its own with **Timestep**.

A spike stimulus's source neuron set says whose spikes are generated and replayed, and its target says who receives them: the runner keeps the edges leading out of the spiking neurons and into the target, so restricting the target narrows delivery without changing the spike trains. An unset target covers every point neuron, delivering to everything the source projects onto.

The source can be a virtual neuron set, which is how a simplified circuit's projections are driven: a `VirtualPopulationNeuronSet` on `VPM`, for instance. An unset source covers every point neuron, as on FlyWire, which has no virtual population; a simplified circuit's projections are reached only by naming them.

Spike times in the file are absolute, as the Brian2 page specifies: the runner replays the spikes between the input's `delay` and `delay + duration` and drops the others, rather than shifting them by `delay`. The spike stimuli write their spikes at the times they are due, with a `delay` of 0, so they are unaffected.

A `SpikeGeneratorGroup` fires a node at most once per time step, so the runner also drops a node's spike that comes less than `run.dt` after the last one it kept: a faster train is thinned to about one spike per `run.dt`. Spikes exactly `run.dt` apart are all replayed, whatever the rounding of their times.

Stimuli that scale with a cell's threshold current (the relative variants), noise, Ornstein-
Uhlenbeck, electric field and voltage clamp modules have no Brian2 counterpart and are not
offered.

Current amplitudes are nanoamps, as the blocks and SONATA's `current_clamp` inputs both describe
them. How much depolarisation that buys depends on the model's membrane resistance: against the
FlyWire model's 10 MΩ, 1 nA is worth about 10 mV.

### Recordings

| Block | Notes |
| --- | --- |
| `SimulationDtSomaVoltageRecording` | Full length of the experiment |
| `SimulationDtTimeWindowSomaVoltageRecording` | Restricted to a start and end time |

These are the counterparts of `SomaVoltageRecording` and `TimeWindowSomaVoltageRecording`, minus
the **Timestep** parameter. Brian2 samples its `StateMonitor` on the integration timestep and
rejects a report asking for any other interval, so the recording's sampling interval is the
simulation timestep rather than a parameter of its own. The same applies to the sinusoidal
stimulus, which is why `SimulationDtSinusoidalCurrentClampSomaticStimulus` has no Timestep either.

The blocks are named for this distinction rather than for Brian2: a `SimulationDt…` block is
clocked by the simulation timestep, and its counterpart adds an interval that can be set
independently. For recordings the two are separate branches of a shared `BaseRecording`,
`SimulationDtRecording` and `Recording`; `SinusoidalCurrentClampSomaticStimulus` instead derives
from `SimulationDtSinusoidalCurrentClampSomaticStimulus`. Nothing about the `SimulationDt…` blocks
is Brian2-specific, so any simulator with the same constraint can use them.

Only soma voltage (`variable_name: "v"`) is reported.

A recording holds the samples from its start time up to, but not including, its end time, so a window from 0 to 50 ms at 0.025 ms is 2,000 frames, as SONATA readers such as libsonata expect.
A start or end time between two samples is rounded to the nearest one, and the report's `mapping/time` gives the times of the frames actually written.

Recordings are held in memory until the run ends: the runner records the union of every recording's neurons at every timestep of the simulation, and a time window only applies when a recording is written.
Generation therefore refuses a configuration that would record more than 150,000,000 samples (recorded neurons × timesteps), which is what the Brian2 job's machine can hold alongside a whole-brain network.
At the 0.025 ms timestep that is 3,750 neurons for a full second, or every neuron of `FlyWire-v783-Brian2-LIF` for about 27 ms.
A recording without a neuron set records every neuron in the circuit, so on a whole-brain circuit it is refused for anything longer than that.

### Synaptic manipulations

| Block | Notes |
| --- | --- |
| `ConnectSynapticManipulation` | Restores the circuit's own weight of every synapse between two neuron sets |
| `DisconnectSynapticManipulation` | Sets that weight to zero |
| `ScaleWeightSynapticManipulation` | Multiplies that weight by a factor of zero or more |

All three become SONATA `connection_overrides`, applied part-way through the run at the timestamps the
block references. Brian2 honours a connection override's `weight` and `synapse_delay_override`,
and raises on `spont_minis`, `synapse_configure`, `modoverride` and the neuromodulation fields, which no manipulation block emits.

`weight` is a factor on each synapse's weight as the circuit defines it, not on its current value,
so overrides never compound: a Connect (weight 1) after a Disconnect (weight 0) restores the
circuit exactly, inhibitory signs included. `synapse_delay_override` replaces the delay outright.
The factor cannot be negative: the circuits carry inhibition in the sign of each synapse's weight, which a negative factor would flip.
Overrides due at the same time apply in the order of the blocks, as in neurodamus, so where two select the same synapse the later one sets its weight: scaling every synapse and then disconnecting one pathway leaves that pathway cut.
Overrides reach replayed spikes too: a spike stimulus delivers them through copies of the circuit's synapses, and an override changes each copy of the edges it selects as it changes the original.
An override selects edges in every edge population, so one whose presynaptic set is a virtual population acts on its projection. An untargeted manipulation's presynaptic set is every point neuron, so it leaves the projections as they are, unlike on NEST (see [Defaults](#defaults)).

### Neuron sets and timestamps

Neuron sets are restricted to the point and virtual neuron sets (`Brian2SimulationNeuronSetUnion`); the virtual ones are spike sources, and presynaptic sets of synaptic manipulations. Timestamps blocks are shared with the other simulation configurations and are referenced by the current injections and the synaptic manipulations.

The FlyWire converter (`projects/drosophila/drosophila_to_brian2_sonata.py`) names the circuits' predefined node sets after annotation values, alongside `All` and `sugar`. A value found in several annotation columns, such as `descending`, gets one node set, defined by the column that selects the most neurons: `super_class` (1,299 descending neurons) rather than `cell_sub_class` (5). The other definitions are reachable with a `PointPopulationPropertyNeuronSet` filtering on that column.

## Defaults

Every untargeted block — the simulation itself, recordings, stimuli and synaptic manipulations —
falls back to the same default neuron set, `"Default: All Point Neurons"`, which covers every
point neuron in the circuit. The generation task injects it into `neuron_sets` the first time
something needs it.

This differs from NEST on purpose. There, an unset spike source is every virtual neuron, and an
unset manipulation source every neuron, projections included. A Brian2 circuit may have no virtual
population at all, as FlyWire, whose spike stimuli replay point neurons, so Brian2 keeps the point
neurons as the default of both. On a simplified circuit the same campaign therefore gives different
results on the two simulators unless the sources are set: name a virtual neuron set, e.g. a
`VirtualPopulationNeuronSet` on `VPM`, as the source of a spike stimulus, or of a manipulation
meant to reach the projections.

`Brian2DirectPoissonStimulus` is worth targeting deliberately even so: left untargeted it drives
every point neuron in the circuit, which is rarely what a model calls for. On the FlyWire model
the 20-neuron `sugar` set is the natural target.

Like every simulation configuration, it also refuses a circuit whose `target_simulator` names another simulator, such as a NEST circuit: the job is dispatched on the simulation config's `target_simulator`, so it would reach a runner that cannot simulate the circuit. A circuit that declares no `target_simulator` is accepted, and NEURON and CoreNEURON count as the same simulator.

## Progress

While simulated time advances, `simulate_brian2.py` prints its progress to stdout in the same form as neurodamus, so a Brian2 job's log reads like a NEURON job's:

```
[t=250.00] Completed 25% ETA: 0:00:31
```

A line is printed at most every two seconds of wall time, and always once the simulation ends. The percentage is of the whole simulation, although the runner advances it with one `network.run` per interval between stimulus and manipulation events. The time remaining leaves out building and compiling the network, which happen before simulated time starts to move. Unlike neurodamus, each update is a line of its own rather than one redrawn with a carriage return, because the job log is read a line at a time.

On FlyWire, staging, building and compiling the network take about a minute before the first of those lines. So on the platform the runner's own messages (loading the neurons and synapses, writing the spikes, registering the result) also go to stdout, as `[INFO] ...` lines, whatever the verbosity.

## Worked example

`examples/obi_one/scientific/tasks/generate_simulations/Brian2/brian2_flywire_simulation.ipynb`
builds a campaign using every block listed above, stages the `FlyWire-v783-Brian2-LIF` circuit
(138,639 neurons, 15,091,983 synapses) from the database, generates the SONATA config, and runs it
through `simulate_brian2.py`'s `sonata-simulation` command.
