---
tags:
  - contribute-and-fix-data
---

# Morphology Registration

`POST /declared/register-morphology-with-calculated-metrics` validates an uploaded neuron file (`.swc`, `.h5`, `.asc`), converts it to the other supported formats, computes morphometrics, and registers a `CellMorphology` entity with its assets.

## Request

The request is `multipart/form-data` with two fields:

- `file`: the neuron file. The extension is case-insensitive and the size limit is 128 MB.
- `metadata`: optional JSON object, `{}` by default.

| `metadata` field | Notes |
| --- | --- |
| `cell_morphology_protocol_id` | Required. A missing or unknown protocol is rejected with a 422 before the file is processed |
| `name` | Defaults to `Morphology: <file name without extension>` |
| `description`, `authorized_public`, `published_in`, `repair_pipeline_state` | Copied to the entity |
| `subject_id`, `brain_region_id`, `license_id` | Resolved to entities. An id that does not exist is left unset |
| `brain_location` | `[x, y, z]`. Any other length is rejected with a 422 |
| `single_point_soma_by_ext` | Whether to convert the soma to a single point, per extension (for example `{".swc": true}`) |
| `store_if_invalid` | See below. A request control, not stored on the entity |

Invalid metadata (malformed JSON, wrong types, an unknown `repair_pipeline_state`) is rejected with a 422.

## Storing morphologies that fail validation

Some morphology files cannot be parsed or converted.
By default these are rejected outright, so there is no way to store them.

Send `store_if_invalid: true` in the `metadata` form field to register them anyway:

```json
{"cell_morphology_protocol_id": "<protocol id>", "name": "My morphology", "store_if_invalid": true}
```

With the opt-in, a file whose problem is intrinsic to the file itself is registered with `lifecycle_status = disqualified`, and the original upload is kept as an asset.
This covers both files morphio cannot parse and files that parse but cannot be converted (an unsupported soma type, for example).
Format conversion, morphometrics and mesh generation are then skipped, because none of them can run on a file that could not be processed.

## Response

| Field | Notes |
| --- | --- |
| `lifecycle_status` | `active` when validation passed, `disqualified` when it did not |
| `validation_error` | The reason validation failed; `null` on success |
| `measurement_entity_id` | `null` for disqualified morphologies (no morphometrics) |

Note that with the opt-in a failed morphology returns **200**, not 422.
Callers must read `lifecycle_status` rather than treating any 2xx as a valid morphology.

The flag applies when the failure is a property of the file (a 422): morphio cannot parse it, or it parses but cannot be converted.
Everything else is still an error regardless of the flag:

- empty uploads, files over the size limit and unsupported file extensions → 400, bad requests rather than bad morphologies
- invalid metadata or an unknown protocol → 422
- system errors during conversion (a full disk, for example) → 500, since these are server problems rather than anything wrong with the uploaded file

## Failures after the entity is registered

If the entity is registered but its assets or morphometrics cannot be stored, the entity is deleted again and the request fails with a 500, so no incomplete morphology is left behind.
If the entity cannot be deleted either, the 500 response includes its `entity_id` in `details`, so that it can be removed.
