---
tags:
  - circuit-simplification
---

# Circuit Simplification

Circuit simplification produces a reduced, simulatable SONATA circuit from a biophysically detailed parent circuit using the [sonata-simplify](https://github.com/openbraininstitute/sonata-simplify) pipeline (optional extra: `pip install 'obi-one[simplification]'`, which pulls `sonata-simplify>=0.4.0`; bluecellulab comes in as a sonata-simplify dependency). The selected algorithm registers one derived `Circuit` entity, linked to the parent by a `circuit_simplification` derivation.
The parent's publications are linked to it as `component_source` (used to generate the circuit); papers that only apply the parent (`application`) are left out.

## Key Components

### CircuitSimplificationScanConfig

The `CircuitSimplificationScanConfig` class (located in `obi_one/scientific/tasks/circuit_simplification/config.py`) is UI-enabled and configures the simplification. It includes:

- **Initialize**: the parent `Circuit` entity, and an optional **Target Neuron Set** reference. The pipeline uses as many worker processes as the launch system allocated (`JOB_CPUS`), or 1 when run locally.
- **Neuron Sets**: a dictionary of biophysical neuron set blocks (e.g. by e-type or m-type via property neuron sets) that the target neuron set can reference. Without a target neuron set all biophysical neurons are simplified. A target neuron set is only accepted when the selected algorithm supports partial simplification (currently `single_compartment`); otherwise config validation fails.
- **Algorithm**: one simplification algorithm block, chosen from the list of supported algorithms. A campaign runs exactly one algorithm; the registered output circuit is named `<parent>__<campaign>__<algorithm>`. Scannable options of the algorithm (such as `filter_poles`) still expand into one config per value, and every config runs the same algorithm.

### Supported algorithms

The available algorithm blocks map to a base algorithm in sonata-simplify plus an optional exporter (`ALGORITHM_EXPORT_MAP` in `obi_one/scientific/tasks/circuit_simplification/algorithms/metadata.py`):

- `single_compartment` — reduces each biophysical cell to a single compartment with Rössert synaptic correction filters; output stays NEURON-compatible. Options: `filter_poles` (1-4, scannable; 1 and 2 use dedicated ProbFilt mods, 3-4 the zero-padded 5-pole mods), `filter_method` (`timedomain` or the faster passive `impedance` approximation) and `strict_filters` (default on, so failed filter fits fail the task instead of falling back to pass-through filters). The task does not compile mechanisms: sonata-simplify compiles the circuit's own, together with BlueCelluLab's bundled MOD files ([`ConductanceSource`](https://github.com/openbraininstitute/BlueCelluLab/blob/2.6.112/bluecellulab/data/mod/ConductanceSource.mod), [`InhPoissonStim`](https://github.com/openbraininstitute/BlueCelluLab/blob/2.6.112/bluecellulab/data/mod/InhPoissonStim.mod), [`MembraneCurrentSource`](https://github.com/openbraininstitute/BlueCelluLab/blob/2.6.112/bluecellulab/data/mod/MembraneCurrentSource.mod), [`TTXDynamicsSwitch`](https://github.com/openbraininstitute/BlueCelluLab/blob/2.6.112/bluecellulab/data/mod/TTXDynamicsSwitch.mod), [`vecevent`](https://github.com/openbraininstitute/BlueCelluLab/blob/2.6.112/bluecellulab/data/mod/vecevent.mod)). Circuits rarely ship `TTXDynamicsSwitch`, and without it the filter probes cannot block sodium channels with TTX.
- `lif_nest`, `adex_nest`, `adex_brian2`, `izhikevich_nest`, `glif_nest`, `gif_nest` — convert cells to point-neuron models and export the circuit to the SONATA-extension NEST format (`nest_format="sonata-extension"`, populations of type `nest_point` and `nest_chemical`) or to Brian2 SONATA format. LIF, AdEx, GLIF and GIF export to conductance-based NEST models (`iaf_cond_alpha`, `aeif_cond_alpha`, `glif_cond`, `gif_cond_exp`), Izhikevich to `izhikevich`. LIF and GLIF exported to the current-based `iaf_psc_alpha` and `glif_psc` before: these need each synaptic conductance turned into a current at the resting potential (`g × |E_rev − V_rest|`), which overestimates excitation and underestimates inhibition near threshold, so the same circuit fires less with the conductance-based models.
- `neuron_reduce` — impedance-based morphology reduction to reduced multi-compartment ME-models (Amsalem et al. 2020); NEURON output.
- `neat_reduction` (experimental) — NEAT compartment reduction preserving transfer impedance at selected fit locations; NEURON output.

`neuron_reduce` and `neat_reduction` need the `reduction` extra of sonata-simplify, which is installed in the launch environment (`circuit_simplification.in`) but not in the default local install.

Each output circuit is smoke-checked for BluePySnap loadability before registration, and registration validates it against bluepysnap's SONATA schemas, NEURON, NEST and Brian2 circuits alike. Validation ignores a missing `model_template` or `dynamics_params` on structural circuits, without e-models, but not on `nest_point` and `brian2_point` populations: these cannot be simulated without `model_template` and fail validation without it, as bluepysnap requires. They are checked on their own, so in a circuit that mixes them with structural populations, the structural ones stay exempt. A simulator in `SIMULATORS_WITHOUT_SONATA_VALIDATION` would skip that validation, for when bluepysnap has no schema for its population types; the set is empty. Since sonata-simplify 0.4.0, NEST and Brian2 exports keep the source's descriptive node fields (`x/y/z`, `mtype`, `etype`, `layer`, `synapse_class`, ...) and its node sets, and drop the detailed-model ones such as `morphology`, so registration builds their connectivity matrix and plots as for NEURON circuits. When nodes have none of the default attributes, as in NEST circuits exported with older versions (only `model_type`, `model_template` and `dynamics_params`), the connectivity matrix extraction stores `model_template` as their node table, and the connectivity plots treat the missing `synapse_class` as "N/A" and leave out what needs node positions: the x-y network plot and the within-100 µm connection probabilities. Reading these circuits needs `libsonata>=0.3.1`. The simulator-specific output (`target_simulator` in the exported `circuit_config.json`, defaulting to NEURON) determines the registered entity's target simulator. For provenance, the versions of `obi-one`, `sonata-simplify` and `bluecellulab` are appended to the registered circuit's description and written, together with the algorithm parameters, to `simplification_provenance.json` next to the output `circuit_config.json`.

Registration sets `has_morphologies` from the `morphology` node field, leaving out point and virtual populations. A NEST or Brian2 export that keeps the field, because a node set filters on it, is therefore not reported as having morphologies, whatever its `components` say.

Resource estimation (`app/services/resource_estimation/circuit_simplification.py`) sizes filter (`single_compartment`), morphological-reduction (`neuron_reduce`, `neat_reduction`) and point-neuron algorithms on separate tiers.

## Local Notebook

Open `examples/obi_one/scientific/tasks/circuit_simplification/run_simplification_local.ipynb` using a kernel with the optional simplification dependencies installed (`make install-simplification`). The notebook defaults to a local circuit and does not authenticate or register remote entities. Each run writes into a fresh directory under `obi-output/circuit_simplification/` outside the repository, leaving previous runs and input circuits unchanged.

Set `OBI_SIMPLIFICATION_CIRCUIT` to use a different local circuit and `SIMPLIFICATION_ALGORITHM=neat_reduction` to exercise NEAT. The optional direct exports and simulator checks are disabled by default; enable `RUN_EXPORTS` explicitly. The Brian2 export keeps `virtual` populations, such as thalamic inputs. Staging access and remote registration are separate opt-in settings.
