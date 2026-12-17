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

## Resource estimation for the deferred jobs (implemented)

`trigger_asset_generation_task` (`app/endpoints/circuit_helpers.py`) sizes the asset-generation job for its circuit when it is submitted, which covers `/generate-assets` and the callback after validation. The estimator is `app/services/resource_estimation/circuit_registration_jobs.py`:

- The size is the total number of chemical and electrical synapses from the circuit metrics, virtual and external sources included. The entity's `number_synapses` only counts synapses between non-virtual neurons and would underestimate circuits like rCA1 (0.8G of 9.9G).
- Memory, time and extra disk come from the registration part of the circuit extraction model (`estimate_registration_resources`, `estimate_registration_storage_gb`, see `projects/benchmarks/resource_estimation_updates.md`). It was benchmarked with validation, upload and asset generation as one step, so it is on the safe side for the asset job alone.
- The previous fixed allocation (2 cores, 16 GB, 1 h) is the minimum. The time limit is the estimated time plus 1 h, so 2 h or more for any circuit with synapses.
- If the circuit's synapses cannot be counted, the job gets the fixed minimum with a logged warning, instead of the callback failing and no job being started.
- The validation job keeps its fixed allocation (1 core, 8 GB, 30 minutes), which manual tests showed to be sufficient for most circuits.
- Circuits beyond the largest machine (currently 32 cores and 244 GB), 24 h or 200 GB of extra disk get those limits and a logged warning for each instead of an error, since a callback has no user waiting for one.
- `submit_circuit_validation_job` and `submit_circuit_asset_generation_job` take a `JobResources` argument whose defaults are the fixed values, since `obi_one/db_sdk` must not import `app`.

Open points:

- The registration model is only measured up to about 730M synapses. Root circuits like nbS1 or rCA1 (about 10G) are extrapolated and capped.
- A benchmark of the asset-generation job alone would allow a smaller estimate. Both jobs now log the time and peak memory of their steps with `BenchmarkTracker`, which only records after `start_tracking()` (so not in the API, where the memory it reads would be process-wide) (`[BENCHMARK]` lines and a `[BENCHMARK SUMMARY]` at the end): validation as a whole, and asset generation per step (staging, connectivity matrix, plots, overview images, compression). Each step is logged when it finishes, so a job killed at its time limit still shows the finished ones. The circuit's synapse count and the allocated resources are logged by the service when it submits the asset job. A first data point: compressing an rCA1 slice (11.75 GB edge file) took more than the previous 1 h limit.
- The compression is single-threaded gzip at the highest level (`folder_compression/task.py`), so more cores do not speed it up. A lower compression level or parallel compression would.
- The task-side callback (use case 2) would reuse the same estimate.
- Task resources themselves are still estimated at submit time from the task config; moving validation and assets out of the task should simplify that estimate.
