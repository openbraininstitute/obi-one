---
name: circuit-simulation-memory-model
description: Re-measure the memory of neurodamus simulations and re-fit obi-one's circuit simulation MemoryModel (app/services/resource_estimation/circuit_simulation.py), e.g. for a new neurodamus/NEURON version or simulation image, or a new simulation feature that may cost memory. Use when asked whether the memory or node estimate of circuit simulations still holds, or to update its constants.
---

# Re-fitting the circuit simulation memory model

The estimator sizes neurodamus jobs with `MemoryModel` in `app/services/resource_estimation/circuit_simulation.py`. Its constants were measured in the simulation image; `docs/circuit-simulation-resources.md` explains each one. The tool in `projects/benchmarks/circuit_simulation_memory/` re-measures them: read its `README.md` first.

## Before running

- **Image:** use the `neurodamus==` pin in `launch_scripts/launch_task_for_single_config_asset/dependencies/neurodamus_image.txt` (the default), or the tag the user names. Cluster jobs run launch-system's runtime image, whose neurodamus may differ; ask if unsure. `docker pull ghcr.io/openbraininstitute/neurodamus:<tag>`.
- **Docker memory:** check it with `docker info --format '{{.MemTotal}}'`. `--max-gb` must stay below it, at most about 75%. Runs that swapped are discarded and must be redone with less at once.
- **Circuits:** they are downloaded once into `~/.cache/obi-one/circuit-simulation-memory/circuits/` (about 20 GB, needs an `obi_auth` login). An existing copy can be linked there instead.
- **Ask before long runs:** `quick` takes about 1 h and `full` about 2 h with 4 jobs, and both keep the machine busy. Say so and confirm.

## Steps

All from `projects/benchmarks/circuit_simulation_memory/` with `P=../../../.venv/bin/python`.

1. `$P memory_campaign.py all --profile smoke --image <tag>`: checks the image, the mechanisms and the runner in a minute. If compiling the mechanisms fails, look for `neurodamus-compile-mods` or `nrnivmodl` changes in the new image.
2. `$P memory_campaign.py all --profile quick --image <tag>`: a first verdict.
3. If the verdict or a term changed, or before changing any constant: `$P memory_campaign.py all --image <tag>`, the full profile. Completed runs are kept, so it resumes.
4. To compare with the version obi-one uses now, run the same profile with `--image <old tag> <new tag>`. `fit` writes one report per image.

## Reading the report (`<workdir>/report_<tag>.md`)

- **Verdict:** if the worst run exceeds `peak_memory_safety_factor` against the current model, simulations can run out of memory, so the constants must change.
- **Terms:** a change within one or two standard errors is noise. The LFP terms are small against the peaks, and repeated runs differ by 2–4%. Terms without an error come from the joint fit of cell, synapse and replay; trust their changes only on the full profile.
- **Nodes:** whether the change matters for real simulations.
- **Runs:** a single run far from the others (`/ fitted`) usually means it was disturbed: swap, or too many runs at once. Rerun it: delete its line from `results.jsonl` and run `run` again.

## Updating obi-one

Only from a full profile of the new image.
1. `$P memory_campaign.py apply --image <tag>`: writes the fitted terms and `neurodamus_version` (the image's neurodamus) into the `MemoryModel` defaults and the values of the constants table of `docs/circuit-simulation-resources.md`. It leaves `peak_memory_safety_factor`, `reserved_node_memory_fraction`, `per_cell_floor_gb` and `per_uncounted_cell_gb` alone. Check `git diff`: every fitted value and the version must have changed as in the report's Terms table.
2. In `docs/circuit-simulation-resources.md`, update by hand what `apply` does not: the sentence on the fit (runs, versions) above the table, the "How it was obtained" cells whose ranges or versions changed, and the "What it gives" numbers.
3. Add a section to `docs/circuit-simulation-memory-measurements.md`: image, versions, date, the Terms and Nodes tables of the report, the worst run.
4. Run `make lint-app` and `make test-file FILE=tests/app/services/test_circuit_simulation.py`. Its node counts (for example the CA1 job's 2 nodes) are real cases: if one changes, check it against the report's Nodes table and say so in the PR; do not just edit the expectation.
5. Change `peak_memory_safety_factor` only if the worst run against the fitted model exceeds about 1.1. It covers the fit's error and the runs' noise.

## A new feature

If a simulation feature may cost memory (a report type, a synapse model, a neurodamus option), add runs that use it to `experiments.py`:
- `fit=False` if it should stay within the model (a check);
- `fit=True` with a new term in `FIELDS`, `UNITS` and `SOURCES` of `memory_campaign.py`, and a field in `MemoryModel`, its term in `MemoryModel`'s methods and in `nodes()` of `memory_campaign.py`, and a row in the constants table, if it has a cost of its own.

Give new runs 100 ms (the default), and shorten them only after a run at the shorter length peaks within 2–4% of the 100 ms one (see `SHORT_TSTOP` in `experiments.py`). Then `run` and `fit`; only the new runs are run. When neurodamus stops creating some synapses (as neurodamus PR 602, skipping unreplayed virtual connections, does), the synapse term still fits, because `run_one.py` counts the synapses neurodamus reports creating. What obi-one records in `number_synapses` must then be the synapses created too.

## Don't

- Run several profiles or images at once beyond `--max-gb`: the memory measured is per container, but swap invalidates it.
- Lower a constant from the quick profile alone.
- Edit `results.jsonl` except to remove runs to redo.
