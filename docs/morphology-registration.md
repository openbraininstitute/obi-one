---
tags:
  - contribute-and-fix-data
---

# Morphology Registration

`POST /declared/register-morphology-with-calculated-metrics` validates an uploaded neuron file (`.swc`, `.h5`, `.asc`), converts it to the other supported formats, computes morphometrics, and registers a `CellMorphology` entity with its assets.

## Request

The request is `multipart/form-data` with two fields:

- `file`: the neuron file. The extension is case-insensitive and the size limit is 128 MB. Only the base name of the file is kept, so a client that sends a path (`dir/cell.swc`, `C:\dir\cell.swc`) gets `cell.swc`; it names the original asset and, without its extension, the converted ones. A base name without a usable stem (`..swc`, `.cell.swc`, `dir\.swc`, ` .swc`), longer than 255 bytes in UTF-8, or with a control character, a line or paragraph separator or an invisible format character (such as a bidirectional override, which can make a name display with another extension; the zero-width joiner and non-joiner are allowed) is rejected with a 400. The name is only used for the entity and its assets: the files are written to disk under a fixed name.
- `metadata`: required JSON object. Unknown fields are rejected with a 422, so that a misspelled field is not silently ignored. `species_id` and `strain_id` are deprecated: they are accepted, as on `main`, and ignored with a logged warning, since a morphology's species and strain are those of its subject, given as `subject_id`.

| `metadata` field | Notes |
| --- | --- |
| `cell_morphology_protocol_id`, `subject_id`, `brain_region_id` | Required, as entitycore requires them for a cell morphology. A missing or malformed id is rejected with a 422 by request validation, before the upload is saved; an unknown one is rejected with a 422 before the file is processed |
| `name` | Defaults to `Morphology: <file name without extension>` |
| `description`, `authorized_public`, `published_in`, `repair_pipeline_state`, `experiment_date`, `contact_email` | Copied to the entity |
| `license_id` | Optional. Resolved, like the required references, before the file is processed; a malformed or unknown id is rejected with a 422. A lookup of any reference that fails (e.g. a network error) is a 500 `DATABASE_CLIENT_ERROR` |
| `brain_location` | `[x, y, z]` or `{"x": …, "y": …, "z": …}`, also accepted as `location` (the name core-web-app sends); both names together are rejected with a 422. Any other length, or a coordinate that is not a finite number (including `true`, `"1"`, `NaN` and `Infinity`), is rejected with a 422 |
| `project_id`, `virtual_lab_id` | Accepted, as core-web-app sends them, and ignored: the project and virtual lab come from the request headers. A value that is not a UUID is rejected with a 422 |
| `single_point_soma_by_ext` | Whether to convert the soma to a single point, per target extension (`.swc`, `.h5` or `.asc`), merged over the defaults `{".swc": true, ".h5": false, ".asc": false}`. Any other key is rejected with a 422, and so is `true` for `.h5` or `.asc`: morphio cannot read a single-point soma back from those formats, and the morphometrics are computed on the `.h5` |
| `store_if_invalid` | See below. A request control, not stored on the entity |

Invalid metadata (malformed JSON, wrong types, an unknown `repair_pipeline_state`) is rejected with a 422.

## Storing morphologies that fail validation

Some morphology files cannot be parsed, converted or analysed, or have no soma.
By default these are rejected outright, so there is no way to store them.

Send `store_if_invalid: true` in the `metadata` form field to register them anyway:

```json
{"cell_morphology_protocol_id": "<protocol id>", "name": "My morphology", "store_if_invalid": true}
```

With the opt-in, a file whose problem is intrinsic to the file itself is registered with `lifecycle_status = disqualified`, and the original upload is kept as an asset.
This covers files morphio cannot parse, files that parse but cannot be converted (an unsupported soma type, or a soma contour that does not outline an area, such as fewer than three distinct points or points on a line, which cannot be converted to an `.swc` soma), and files on which the morphometrics fail with a NeuroM or morphio error.
Any other error during the analysis is a server error (500), whatever the flag.
It also covers files without a soma (`Morphology validation failed: <file> has no soma`): the soma morphometrics are meaningless without one, and morph-tool writes a single-point soma for them with NaN coordinates, which morphio cannot read back on every platform.
Only the original file is kept: no converted files and no morphometrics are registered.

## Response

| Field | Notes |
| --- | --- |
| `lifecycle_status` | `active` when validation passed, `disqualified` when it did not |
| `validation_error` | The reason validation failed; `null` on success |
| `measurement_entity_id` | `null` for disqualified morphologies (no morphometrics) |

Note that with the opt-in a failed morphology returns **200**, not 422.
Callers must read `lifecycle_status` rather than treating any 2xx as a valid morphology.

The flag applies when the failure is a property of the file (a 422): it cannot be parsed, converted or analysed, or it has no soma.
Everything else is still an error regardless of the flag:

- empty uploads, files over the size limit, unsupported file extensions and unusable file names → 400 `INVALID_REQUEST`, bad requests rather than bad morphologies, with `details` `null`; the 422s and other server errors have a list of `{type, loc, msg}` as `details`, except for a `DATABASE_CLIENT_ERROR`, which has no `details`, and an entity left behind after a failed step, described below
- invalid metadata or an unknown referenced entity → 422
- system errors during conversion or analysis → 500 (507 for a full disk), since these are server problems rather than anything wrong with the uploaded file

Each converted file is read back and must have the sections and points of the upload, because morph-tool does not report a failed `.swc` or `.asc` write and would leave a truncated file. A file that was not written completely is a server error (507 when less than 1 MiB is free on its disk), and nothing is registered.

## Failures after the entity is registered

If the entity is registered but its assets or morphometrics cannot be stored, the entity is deleted again and the request fails with the error of the failed step (a 500, or a 507 for a full disk).
If the entity cannot be deleted either, a warning is logged and the response keeps the message, code and status of the failed step (507 for a full disk), with the entity's id in `details` as `{"entity_id": …}` (added to `details` when they already are an object), so that it can be removed. Other callers of the registration helpers in `obi_one.db_sdk.registration.morphology`, such as skeletonization, get a `MorphologyNotDeletedError` with the `entity_id`, chained from the error of the failed step. This is always the case for a morphology registered with `authorized_public: true`, since entitycore lets only service maintainers delete a public entity; morphologies are private unless it is sent.

## Validation endpoint

`POST /declared/test-neuron-file` validates an uploaded neuron file and returns `morph_archive.zip` with its conversion to the other formats, named after the upload (`cell_42.h5` and `cell_42.asc` for `cell_42.swc`).

## Morphology metrics endpoints

The metrics endpoints compute metrics of a morphology already registered:

- `GET /declared/neuron-morphology-metrics/{cell_morphology_id}`: NeuroM metrics of the SWC asset, all of them or those given in `requested_metrics`.
- `GET /declared/neuron-morphology-metrics/{cell_morphology_id}/measurement-kinds`: the morphometrics of the asset in `morphology_format` (`swc` by default, `h5` or `asc`, case-insensitive), without registering them.
- `POST /declared/neuron-morphology-metrics/{cell_morphology_id}/register`: the morphometrics of the `.h5` asset, registered as a measurement annotation.

Each one uses the asset with label `morphology` and the content type of the format, whatever the stored file name.

| Failure | Response |
| --- | --- |
| No morphology with this id, or one the user cannot see | 404 `NOT_FOUND`, with `details` `null` |
| No asset in the format | 400 `INVALID_REQUEST` |
| The asset cannot be loaded or analysed, including a metric that needs a soma (`circularity`, `length_fraction_above_soma`) for a morphology without one, and `circularity` for a morphology whose points do not span an area on the xy plane (fewer than three distinct projected points, or all on a line) | 422 `INVALID_REQUEST` |
| An entitysdk call fails | 500 `DATABASE_CLIENT_ERROR` |

entitysdk reports every failed request as the same error, caused by the HTTP error when the database answered: only a 404 from the database is a 404, and any other failure is a 500 with the original error.
