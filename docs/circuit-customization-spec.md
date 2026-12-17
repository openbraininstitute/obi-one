# Circuit Customization — Development Spec

## Overview

Allow users to create **customized circuits** by uploading modified components (edges, e-models, mechanisms, nodes, node sets) as overrides to an existing parent circuit. The system creates a new circuit entity, stages the merged result, validates it asynchronously, and transitions its lifecycle status accordingly.

## Architecture

```
User uploads overrides
        │
        ▼
┌─────────────────────────────────────────────────────────┐
│  POST /declared/circuit/customize  (obi-one API)        │
│                                                         │
│  1. Fetch parent circuit from entitycore                │
│  2. Layer 1 sync validations:                           │
│     • Edge HDF5 structure + no NaN/Inf                  │
│     • HOC begintemplate/endtemplate                      │
│     • MOD NEURON block presence                         │
│     • Node HDF5 structure                               │
│     • Node sets JSON validity                           │
│     • HOC↔MOD cross-check (mechanisms referenced exist) │
│     • Nodes↔HOC consistency                             │
│     • New MOD must not be synapse (no NET_RECEIVE)      │
│  3. Stage parent (symlinks) + overlay overrides         │
│  4. register_circuit(...) on the merged directory:      │
│     • Compute metadata (get_circuit_size, properties)   │
│     • Create Circuit entity (lifecycle_status=draft)    │
│     • Create derivation link (circuit_customization)    │
│     • Upload merged dir as sonata_circuit asset         │
│     • Generate sync assets (node_stats, network_stats,  │
│       circuit_visualization)                            │
│     • No compressed archive: staged tree is symlinks,   │
│       so the asset job builds it from a full copy       │
│  5. Submit validation job to launch-system              │
│                                                         │
│  Returns: { circuit_id, status: "draft" }               │
└─────────────────────────────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────────────────────────────┐
│  Validation Task  (runs in Docker container via         │
│  launch-system orchestrator)                            │
│                                                         │
│  Image: obi-one (pre-built with NEURON, bluecellulab,  │
│         bluepysnap, entitysdk)                          │
│  Entry: launch_scripts/launch_circuit_validation/main.py│
│                                                         │
│  1. Stage merged circuit from entitycore (EFS/S3)       │
│  2. Compile MOD files with nrnivmodl (if present)       │
│  3. Validate HOC loading with bluecellulab              │
│  4. Validate morphology/emodel paths exist              │
│  5. Run obi_one.utils.circuit.run_validation()          │
│  6. Subset checks against parent (if customization):    │
│     • New populations must not be biophysical           │
│     • Content subset of parent (morphologies, emodels)  │
│  7. Update lifecycle_status:                            │
│     • 0 fatal errors → active                          │
│     • ≥1 fatal errors → disqualified                   │
│                                                         │
│  On success: launch-system fires callback →             │
│  POST /declared/circuit/{id}/generate-assets            │
└─────────────────────────────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────────────────────────────┐
│  Asset Generation Task (async, re-launchable)           │
│                                                         │
│  Generates:                                             │
│  • compressed_sonata_circuit                            │
│  • circuit_connectivity_matrices                        │
│  Does NOT affect lifecycle_status                       │
└─────────────────────────────────────────────────────────┘
```

## Simulation Gate

The simulation launch endpoint checks `lifecycle_status == active` before allowing a circuit to be simulated. Circuits in `draft` or `disqualified` state are rejected with a clear error.

## API Endpoint

```
POST /declared/circuit/customize
Content-Type: multipart/form-data

Form fields:
  parent_circuit_id: UUID (required)
  name: str (required)
  description: str (optional)
  emodel_population_manifest: str (optional, JSON mapping filename → population; required for a HOC file unless the biophysical populations share a single model directory)

File fields (at least one required):
  edges_files: list[UploadFile]       — Edge population H5 files
  emodel_files: list[UploadFile]      — HOC e-model files
  mechanism_files: list[UploadFile]   — MOD mechanism files
  node_files: list[UploadFile]        — Node population H5 files
  node_sets_file: UploadFile          — SONATA nodeset JSON
  circuit_config_file: UploadFile     — circuit_config.json override
```

### Placing a node sets override

An uploaded node sets file is always made effective — it never ends up staged but
unreferenced:

| Situation | What happens |
|---|---|
| Upload uses the filename the config references | That file is replaced |
| Upload uses another name, or the circuit has no node sets file | The file is added and `node_sets_file` is repointed at it |
| A `circuit_config.json` override was also uploaded | That config is authoritative: it must reference the uploaded file, otherwise HTTP 422 |

Repointing rewrites the staged `circuit_config.json` as a fresh file rather than
editing it in place, since staging may leave it as a symlink into the parent
circuit's storage.

## Lifecycle Status Values

| Status | Meaning |
|--------|---------|
| `draft` | Entity created, validation pending or in progress |
| `active` | Validation passed, circuit is simulatable |
| `disqualified` | Validation failed (inspect logs via returned `job_id` → `GET /declared/task/{job_id}/stream`) |

Note: entitysdk v0.18.0 only has `draft` and `active`. The `disqualified` value exists in entitycore but needs to be added to the SDK.

## Job logs (validation / asset generation)

Register, customize, validate, and generate-assets responses include a launch-system
`job_id` when a job was submitted. Launch-system is not reachable outside the AWS
network; use the existing obi-one proxies (same path the GUI uses):

```
GET /declared/task/{job_id}
GET /declared/task/{job_id}/stream
```

Standalone `POST .../validate` and `POST .../generate-assets` return HTTP 500 if
job submission fails (no silent success without a `job_id`).

SONATA structural checks go through `obi_one.utils.circuit.run_validation()`, which
applies OBI edge-property ignore rules and can return both FATAL errors and WARNINGs
(`raise_on_error=False` in the async validation task).

## Validation Details

### Layer 1 (Sync, at upload time)
Fast checks that reject immediately with HTTP 422:
- Edge files: valid HDF5, `edges` group, required columns
- HOC files: `.hoc` extension, `begintemplate`/`endtemplate` structure
- MOD files: `.mod` extension, `NEURON` block present
- Node files: valid HDF5, `nodes` group
- Node sets: valid JSON, SONATA expression syntax
- Cross-checks: HOC mechanisms available (built-in + provided MODs + parent), every `model_template` in uploaded nodes has a HOC file (uploaded or in the parent), unused HOC detected, new MODs must not have `NET_RECEIVE`
- When HOC or MOD files are uploaded, the cross-checks read the parent circuit's mechanisms, HOC files and model templates. If the parent cannot be read, the request fails with a 500 instead of running the cross-checks without the parent.

### Layer 2 (Async, in validation task)
Full circuit validation after merge:
- `nrnivmodl` compilation of MOD files
- `bluecellulab.Cell` instantiation per HOC template
- `obi_one.utils.circuit.run_validation()` structural checks (SNAP with OBI ignore rules)
- Morphology/emodel path existence (respects `alternate_morphologies` H5 format)
- Parent subset checks for customizations
- Relative paths resolved against circuit_config.json directory

## Key Files

| File | Purpose |
|------|---------|
| `app/endpoints/circuit_customization.py` | Upload endpoint, staging, job submission |
| `obi_one/utils/circuit_customization/validation.py` | Layer 1 validation and parent checks, shared by the endpoint and the SDK |
| `app/endpoints/circuit_registration.py` | Registration endpoint (parallel flow), generate-assets trigger |
| `obi_one/scientific/tasks/circuit_validation/task.py` | Async validation logic (Layer 2) |
| `obi_one/scientific/validations/emodels.py` | Shared HOC/MOD validation functions |
| `obi_one/utils/circuit_customization/staging.py` | Merge parent + overrides into staged directory |
| `obi_one/db_sdk/registration/circuit/customize.py` | SDK customization for overrides above the 2 GB upload limit |
| `launch_scripts/launch_circuit_validation/main.py` | Entry point for the validation Docker job |
| `launch_scripts/launch_circuit_validation/dependencies/bluecellulab.txt` | ``obi-one[bluecellulab]`` (job install on the neurodamus image; image itself is built from ``neurodamus_image.txt``) |
| `tests/integration/test_circuit_customization.py` | Integration tests |

## Executor Configuration

### Production (ECS)
- Image: launch-system ``python_3_12_openmpi5_neuron9_neurodamus`` (built from ``neurodamus_image.txt``); job deps from ``dependencies/bluecellulab.txt`` (``obi-one[bluecellulab]``)
- Job spec: `image_type: python_3_12_openmpi5_neuron9_neurodamus`, `ref: tag:<APP_VERSION>`
- Auth: `PERSISTENT_TOKEN_ID` via auth-manager

### Local Testing
- Same neurodamus image type when submitting through launch-system; for fully local runs, use a venv with ``obi-one`` installed
- Auth: reads `ENTITYCORE_ACCESS_TOKEN` when set (see launch script)

## Integration Tests

| Test | What it proves |
|------|----------------|
| `test_register_returns_draft` | Sync registration creates entity with `lifecycle_status=draft` |
| `test_assets_generated` | Sync assets (node_stats, network_stats, visualization) produced |
| `test_validation_completes` | Async validation transitions draft → active |
| `test_async_asset_generation` | generate-assets endpoint accepts request for active circuit |
| `test_alzheimer_customization` | Full customization bundle: modified HOC + edges + nodes → async validation completes |
| `test_bad_hoc_rejected` | Layer 1 sync rejection for malformed HOC |
| `test_new_synapse_mod_rejected` | Layer 1 sync rejection for new synapse MOD |
| `test_customized_circuit_has_derivation` | Derivation link (root_circuit_id) correctly set |
| `test_draft_circuit_rejected` | Simulation gate rejects non-active circuits |
| `test_valid_mod_accepted` | MOD+HOC customization passes sync validation |
| `test_mod_compilation_fails` | (xfail) Broken MOD passes Layer 1, fails async compilation |

## Known Limitations / Follow-ups

1. **entitysdk `disqualified`**: Not yet in the published package (v0.18.0). Needs a release. Currently patched in the local Docker image.
2. **Callback mechanism**: The local executor doesn't fire `job_on_success` callbacks. The `test_async_asset_generation` simulates this by calling the endpoint directly.
3. **Single container name**: The local executor reuses container name `obi_one` — only one validation job can run at a time. Production (ECS) doesn't have this limitation.
4. **Test circuit data**: The tiny N=10 test circuit has datatype warnings (float64 vs float32, int16 vs uint) from bluepysnap. These are tolerated as warnings, not fatal errors.
5. **Morphology SWC files**: The test circuit uses H5 morphologies (`alternate_morphologies.h5v1`) — individual SWC files are referenced in node properties but not physically present. This is expected for the compact test archive.
6. **2 GB per-file upload limit**: The infrastructure layer in front of the service rejects any single uploaded file larger than 2 GB.
The limit applies per file, not to the total request size.
This affects every endpoint that receives files as multipart form data, namely `POST /declared/circuit/register` (`circuit_archive`) and `POST /declared/circuit/customize` (edges, nodes, e-model, mechanism, node sets and circuit config files).
The limit is enforced before the request reaches the application, so the endpoints cannot return a descriptive error for it.
Circuits or override files with a single file above 2 GB cannot be registered or customized through these endpoints.
For registration, the SDK path is not affected: `register_circuit` uploads directly through entitysdk, and `obi_one.db_sdk.registration.circuit.remote.register_circuit_with_remote_validation` does the same but runs validation and asset generation as remote jobs, like the endpoint (see `circuit-deferred-validation.md`).
For customization, `obi_one.db_sdk.registration.circuit.customize.customize_circuit_with_remote_validation` runs the same Layer 1 checks and the staging in the calling process, for example a platform notebook or the sandbox.
It then registers the merged circuit as `draft` through `register_circuit_with_remote_validation`, so the files go directly to entitycore and the full validation and asset generation still run remotely.
Create the entitysdk client with `local_store=LocalAssetStore(prefix="/data")` there, so that the parent's files are symlinked from the mounted storage; otherwise the whole parent is downloaded.
The merged circuit, including the unchanged parent files, is uploaded in full, as with the endpoint.
