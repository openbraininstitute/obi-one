# Deferred circuit validation and asset generation — design notes

Status: ideas only, except the SDK path (`register_circuit_with_remote_validation` and `customize_circuit_with_remote_validation`), which is implemented.
The task-side parts below are tracked in a separate ticket.

## Goal

Move SONATA validation and generated-asset creation (compressed circuit, connectivity matrices, plots, images) out of the process that registers a circuit.
Registration only creates a `draft` circuit and uploads the SONATA folder.
Validation and asset generation then run as separate launch-system jobs, which move the circuit to `active` or `disqualified`.

This serves two use cases:

1. SDK users registering or customizing circuits (which are not subject to the 2 GB per-file limit of the endpoints, see Known Limitations in `circuit-customization-spec.md`) who want the same lifecycle as the endpoints: a `draft` circuit validated by the full remote validation job, with assets generated afterwards, instead of validation and asset generation in the calling process.
2. Tasks that register circuits (extraction, simplification, synapse parameterization, synaptome, EM synapse mapping), where in-process validation and asset generation make resource estimation for the task harder.

## How the existing chain works

- `POST /declared/circuit/register` registers a draft and calls `trigger_validation_task` with the default `generate_assets_on_success=True`.
- That adds a `job_on_success` callback to the launch-system validation job, which POSTs to `/declared/circuit/{id}/generate-assets`.
- `POST /declared/circuit/{id}/validate` forwards its `generate_assets` query parameter (default `false`, since it is mainly meant for re-validation) as `generate_assets_on_success`.
- Both endpoints only accept `draft` circuits for validation unless `force=true`.

## Use case 1: external SDK users (implemented)

`obi_one.db_sdk.registration.circuit.remote.register_circuit_with_remote_validation`:

1. Calls `register_circuit` with `lifecycle_status="draft"`, `skip_validation=True` and `skip_additional_assets=True`.
   Files go directly to entitycore through entitysdk, so the 2 GB limit does not apply.
2. Calls `POST /declared/circuit/{id}/validate?generate_assets=true` through a caller-supplied `httpx.Client`.

The `generate_assets` query parameter of `/validate` was added for this.
Compressed (`.gz`) and uncompressed circuits are both accepted.
If the validate request fails the draft remains; the error names the circuit and the retry URL.

`obi_one.db_sdk.registration.circuit.customize.customize_circuit_with_remote_validation` does the same for customization: it runs the Layer 1 checks and stages the parent with the overrides in the calling process, then calls `register_circuit_with_remote_validation` on the merged circuit.

Why an `httpx.Client` and not a URL: entitysdk (0.22.2) keeps its token manager private (`Client._token_manager`) and has no public accessor.
Once entitysdk exposes one, the function could take `obi_one_api_url` and keep `obi_one_client` as an optional override.

Why not call `trigger_validation_task` directly from the SDK: it needs an authenticated launch-system client (not publicly exposed), the compute cell, the API URL, and the repo and version used to pick the job's code ref.
It would also bypass the draft-only check of `/validate`.

## Use case 2: tasks (not implemented)

### Why not an obi-one client inside the task

Tasks only receive an entitysdk `db_client` (persistent-token auth) from `launch_task_for_single_config_asset/main.py`.
There is no API URL, launch-system client or compute cell in the task environment, so a task cannot easily call the service.

### Proposed: success callback on the task job

- The task registers its circuits as `draft` (same flags as above) and links them to its activity via `generated=`.
- `submit_task_job` attaches an additional `job_on_success` callback, only for task types that produce circuits (mark them with a flag on the task definition).
  Like the failure callback, it carries only static values known at submit time: `activity_id`, `task_type` and the project headers.
- A new endpoint, for example `POST /declared/task/callback/circuit-validation?activity_id=...`, resolves the circuits from the activity.
  A new endpoint is needed because the circuit ID does not exist when the callback is built, whereas `/validate` takes a `circuit_id`.
- For each draft circuit in `generated`, the endpoint calls `trigger_validation_task(generate_assets_on_success=True)`.

Each scan coordinate is launched as its own task, so each gets its own callback and its own validation and asset chain.
Simplification is the exception: one task registers one circuit per selected algorithm, so its single callback starts several validation jobs.

Verified: `circuit_extraction`, `synapse_parameterization`, `circuit_simplification`, `build_synaptome` and `em_synapse_mapping` pass the circuit IDs as `generated=` when finalizing the activity.
Not verified: that the activity is finalized before the job's success event fires.

### Open questions

- **Local runs:** notebooks and examples run tasks without the service, so no callback fires and a draft would stay draft.
  The task needs a switch between deferred and in-process mode (for example a launch-script input).
- **Draft gating:** simulations are rejected on draft circuits and customization needs an active parent.
  Check that nothing in the task pipelines assumes a freshly registered circuit is immediately active.
- **Job fan-out:** large scans produce many validation and asset jobs.
- **Silent callback failure:** a failed callback leaves the circuit in `draft` with no signal.
  Recovery is a manual `POST /validate?generate_assets=true`; consider recording the failure on the activity.
- **Repeated I/O:** the asset job re-stages the circuit to build the compressed archive, while the task still uploads the SONATA folder.

## Resource estimation for the deferred jobs

The validation job is currently fixed at 1 core, 8 GB and 30 minutes, and the asset-generation job at 2 cores, 16 GB and 1 hour (`launch_jobs.py`).
Large circuits will need more, so these jobs should be sized individually.

- Estimation does not happen when the callback is built, but when it fires.
  The task callback endpoint runs after the task finished, when the circuit exists with its `number_neurons`, `number_synapses`, `scale` and assets.
  The `/generate-assets` callback likewise runs after validation, so the asset job is sized at its own submission.
- Put the estimators next to the existing ones: `app/services/resource_estimation/circuit_validation.py` and `circuit_asset_generation.py`, each taking the `Circuit` entity and returning cores, memory and time limit.
- Add an optional `resources` parameter to `submit_circuit_validation_job` and `submit_circuit_asset_generation_job` (defaults keep the current values), since `obi_one/db_sdk` must not import `app`.
- Compute the resources in `trigger_validation_task` and `trigger_asset_generation_task` (`app/endpoints/circuit_helpers.py`), so `/register`, `/validate`, `/generate-assets` and the task callback all benefit.
- Reuse a shared CPU/memory preset helper instead of adding another one. Two exist already: the public `get_required_cpu_memory_combo` in `circuit_extraction.py` and the private `_get_required_cpu_memory_combo` in `circuit_simplification.py`, which differ slightly (strict vs. non-strict memory comparison, per-CPU memory). Merge them into a shared module first.
- The scaling of validation and asset-generation memory and time with circuit size is not known yet.
  Expect placeholder constants that need calibration on a real large circuit, as in the simplification estimator.
- No preset may fit a very large circuit; a callback has no user waiting for an error, so define a failure path (leave as draft with a logged reason, or mark disqualified).
- Task resources themselves are still estimated at submit time from the task config; moving validation and assets out of the task should simplify that estimate.
