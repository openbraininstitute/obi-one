# Circuit simulation memory campaign

Measures the peak memory of neurodamus simulations in the simulation image and fits the terms of `MemoryModel` in `app/services/resource_estimation/circuit_simulation.py`. Rerun it when neurodamus, NEURON or the image change, or when simulations gain a feature, to see whether the estimate still covers them. The model and the meaning of each term are described in `docs/circuit-simulation-resources.md`, and the original measurements in `docs/circuit-simulation-memory-measurements.md`.

## Requirements

- Docker, with at least 32 GB for the Docker VM (`--max-gb` defaults to 24 GB of runs at once), and the image `ghcr.io/openbraininstitute/neurodamus:<version>`. Runs where the VM swapped are discarded.
- obi-one's venv: `../../../.venv/bin/python`.
- About 20 GB of disk for the two circuits, downloaded once from entitycore (`obi_auth` login). To reuse a copy, link it as `<workdir>/circuits/slice` or `<workdir>/circuits/sscx`.

## Use

```bash
cd projects/benchmarks/circuit_simulation_memory
../../../.venv/bin/python memory_campaign.py all --profile quick     # about a third of the runs
../../../.venv/bin/python memory_campaign.py all                     # every run
../../../.venv/bin/python memory_campaign.py all --image 4.3.0 4.4.0 # compare images
```

With 4 runs at once on 20 cores, `quick` (24 runs) takes about 1 h and `full` (55 runs) about 2 h. The longest runs are those with full replay and LFP, up to about 35 min each. The `smoke` profile (2 tiny runs) checks the setup in a minute.

The steps can also be run one by one:

| Command | What it does |
|---|---|
| `prepare` | Downloads the circuits. Compiles their mechanisms in each image with `neurodamus-compile-mods`, as launch-system does. Records the image's neurodamus, NEURON and libsonata versions. |
| `run` | Runs every experiment not yet done, each in its own container, side by side within `--max-gb`. Appends each result to `results.jsonl`, so it can be stopped and resumed. |
| `fit` | Fits the model on the runs of each image. Writes `report_<image>.md` and `model_<image>.json`: the fitted `MemoryModel` fields, in GiB, and the image's `neurodamus_version`. |
| `apply` | Writes `model_<image>.json` of one `--image` into the `MemoryModel` defaults, in their units (`MIB`, `KIB`, `BYTE`), and into the values of the constants table of `docs/circuit-simulation-resources.md`. |

Everything goes in `--workdir`, by default `~/.cache/obi-one/circuit-simulation-memory`. The image defaults to the neurodamus version that obi-one pins in `launch_scripts/.../neurodamus_image.txt`. The launch-system runtime of cluster jobs may run another one; pass it with `--image`.

## What is measured

Each run simulates random cells of a circuit, as obi-one writes the config, and launches neurodamus as launch-system does (`mpirun -n R special -mpi -python init.py`). Its peak is the anonymous and shared memory of the container's cgroup, what the OOM killer counts, minus its baseline. The peak is reached while neurodamus sets up the simulation, so the runs are short: 20 ms with no or 5% replay, 100 ms otherwise, 1 and 3 s in `check_tstop*`, which check it. The measurements behind this are in the comment on `SHORT_TSTOP` in `experiments.py`. Shorten a run only if it then peaks as the longer one did, within the noise of repeated runs (2–4%). Two circuits are used:
- `rCA1-SLICE-L0.90-THICK300`: 19k synapses per cell, 92% from CA3.
- `nbS1-HEX0-L4`: 2.4k synapses per cell.

| Runs (`experiments.py`) | Fit |
|---|---|
| `ranks_r*`: 1 to 16 ranks | `per_rank_gb` |
| `slice_n*`, `sscx_n*`: rCA1 against SSCX cells | `per_cell_gb`, `per_synapse_gb` |
| `*_replay*`: 5% to 100% of the virtual sources replayed | `per_replayed_synapse_gb`, per replayed connection |
| `spikes_k*_r*`: 1 and 50 spikes per CA3 source | `per_replay_spike_per_rank_gb`, from one rank's exact peak (VmHWM) at 16 ranks, not fitted |
| `lfp_*`: 16 to 1,024 electrodes, summed and per cell | `lfp_weights_factor`, `per_rank_with_lfp_gb` |
| `nrn_*`: NEURON instead of CoreNEURON | all of them |
| `check_*`: reports, 1 and 3 s runs, larger runs | not fitted; checked against the model |

The terms are estimated in stages, each from the runs made for it:
1. The rank term: the slope of the `ranks_r*` series.
2. The spike term: one rank's peak.
3. The LFP terms: each LFP run less the same run without LFP.
4. With those fixed, the cell, synapse and replay terms: non-negative least squares on relative errors.

The report gives the standard error of the terms measured on their own. Without a stage's runs, its terms are fitted with the others.

## Reading the report

- **Verdict:** whether the current `MemoryModel` covers every run within `peak_memory_safety_factor`, and the worst run against it.
- **Terms:** each field, current against fitted, with its standard error where it is measured on its own. A change within one or two standard errors is noise: the LFP terms are small against the runs' peaks, and repeated runs differ by 2–4%.
- **Nodes:** those the current and the fitted models give to simulations run on staging.
- **Runs:** every run against both models.

To update obi-one, run `apply --image <image>`; see the `circuit-simulation-memory-model` skill in `.claude/skills/` for the rest.

To check a new feature, add runs that use it to `experiments.py`: with `fit=False` if it should stay within the model, with `fit=True` and a new term in `FIELDS` of `memory_campaign.py` if it has a cost of its own. Then rerun `run` and `fit`; the runs already done are kept.

## Limits

- **One machine, up to 16 ranks.** The per-rank terms are extrapolated to the 176–192 ranks of the cluster nodes, and the inter-node MPI buffers are not measured.
- **Two circuits.** The floor `per_cell_floor_gb` covers circuits whose cells cost more.
