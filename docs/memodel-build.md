---
tags:
  - build-single-neuron-model
---

# ME-model Build

`MEModelBuildScanConfig` combines one cell morphology and one e-model into an `MEModel`, then calibrates and validates it with bluecellulab (optional extra: `pip install 'obi-one[bluecellulab]'`).

## Configuration

- **Info** (`info`): the campaign name and description become the ME-model's name and description.
- **Morphology** (`initialize.morphology`) and **E-model** (`initialize.emodel`): one of each. They are single entities, not scan dimensions, so a campaign builds one ME-model.

The ME-model gets its species, strain and brain region from the morphology, its m-types from the morphology and its e-types from the e-model.

## Entities

Generation registers a `memodel_build__campaign` TaskConfig and one `memodel_build__config` TaskConfig, linked by a `memodel_build__config_generation` TaskActivity. The build runs as a `memodel_build__execution` TaskActivity. Both TaskConfigs list the morphology and the e-model as inputs; the generation activity uses the campaign and the execution activity uses the config.

The task:

1. fetches the morphology and e-model, downloads their hoc, one morphology format (asc, else swc, else h5) and mechanisms via the entitysdk downloaders, and compiles the mechanisms;
2. calibrates holding current, rheobase and input resistance (starting from a holding current of 0 nA and a threshold current of 0.1 nA);
3. registers the `MEModel` with those currents and `validation_status=created`;
4. registers an `MEModelCalibrationResult`, then the m-type / e-type classifications and the creator `Contribution`, and writes the ME-model to the activity's `generated`;
5. runs the bluecellulab validations with the calibrated currents, registers one `ValidationResult` per validation (skipped checks, e.g. the AIS test on an axonless cell, are not registered), then sets `validation_status=done` when every test passed.

`done` means every validation test passed; when one fails the status stays `created`, and each `ValidationResult` says whether its test passed. The `thumbnail` entry is a figure, not a test, and does not count. Failures before the ME-model entity exists leave no ME-model. When any step after the ME-model entity exists fails, the ME-model stays with `validation_status=error` and the activity ends in error. A calibration registered before a later failure stays.

The standalone MEModel validation workflow (`obi_one/scientific/validations/memodel/workflow.py`) also manages the MEModel's `lifecycle_status`. When the downloaded model itself cannot be loaded (invalid `celsius`/`v_init` declarations in its HOC, `nrnivmodl` exits non-zero on its mechanisms, no `.asc` or `.swc` morphology, NEURON fails building the cell, or `check_simulator()` rejects the configuration), the MEModel is set to `disqualified` and the run fails. A missing `nrnivmodl`, download or calibration errors and bugs in obi-one never disqualify it. A later successful load sets a `disqualified` MEModel back to `active`, as circuit validation does for circuits; other statuses such as `draft` are left unchanged.

## Running

On the platform the build runs through the launch system, using the shared `neurodamus_image` dependencies and the `python_3_12_openmpi5_neuron9_neurodamus` executor image (same as simulation execution). That image provides `neurodamus-compile-mods`, which compiles the mechanisms with the shared mechanisms cache when one is available. A local run, such as the example notebook in `examples/obi_one/scientific/tasks/memodel_build/`, needs `obi-one[bluecellulab,bluerecording]` and `neurodamus-compile-mods` on the `PATH` (or in `/opt/obi/`), and raises `FileNotFoundError` otherwise.

Calibration and validation run in fresh Python processes, since NEURON loads mechanisms only once per process. The compiled mechanisms library is passed to those processes, which export it as `BLUECELLULAB_MOD_LIBRARY_PATH` in their own environment only.
