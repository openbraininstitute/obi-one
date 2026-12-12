---
tags:
  - circuit-simulation
---

# Grid and Coupled Scans

Any Block parameter given as a list is a scanned parameter. A scan type sets how the values of the scanned parameters are combined into coordinates, one single config per coordinate:

| Scan type | Coordinates | Example: `amplitude = [0.1, 0.2, 0.3]`, `duration = [10, 20, 30]` |
| --- | --- | --- |
| `grid` (default) | every combination of the values (`GridScanGenerationTask`) | 9 |
| `coupled` | values paired by position: the first value of every scanned parameter, then the second, and so on (`CoupledScanGenerationTask`) | 3 |

In a coupled scan every scanned parameter must hold the same number of values. A list with one value is a scanned parameter too, so it does not combine with longer lists; give a value that stays the same in every coordinate as a single value, not a list.

## The `scan_type` field

Every scan config has a `scan_type` field: `"grid"`, `"coupled"`, or `null` (the default) when it names none. It is hidden in the UI schema; the web app sets it with its own toggle.

`ScanGenerationTask.from_config(config, ...)` builds the task of the config's scan type, a grid when it names none. The API and config validation build every scan this way. A task class can still be used directly, as notebooks do:

| Task | Config's `scan_type` | Result |
| --- | --- | --- |
| `CoupledScanGenerationTask(form=config)` | `null` | a coupled scan; the task's copy of the config records `"coupled"` |
| `CoupledScanGenerationTask(form=config)` | `"coupled"` | a coupled scan |
| `CoupledScanGenerationTask(form=config)` | `"grid"` | refused: set `scan_type` or use `from_config` |
| `GridScanGenerationTask(form=config)` | `null` | a grid; the task's copy records `"grid"` |
| `GridScanGenerationTask(form=config)` | `"coupled"` | refused |

The task fills in a shallow copy, so the config passed in keeps `null`; its blocks are shared with the copy and still get their references filled in place. Read what a scan produced from the task (`scan.form.campaign`, `scan.single_configs`), not from the config passed in.

The default is `null` and not `grid` so that a config which never named a scan type, including one saved to JSON and loaded back, can still be run with either task class.

## API

The generate endpoints (`/generated/*-generate-grid*`), `POST /declared/scan_config/grid-scan-coordinate-count` and `POST /config-validation/validate` all follow the `scan_type` in the config they receive. The paths keep their `-grid` suffix for existing clients.

- The count endpoint returns the number of coordinates of that scan type: the product of the numbers of values for `grid`, their common number for `coupled`. It refuses more than 100 coordinates with a 422, for either scan type.
- A coupled scan whose scanned parameters hold different numbers of values is refused with a 422 that names each scanned parameter with its number of values, for example `stimuli.stim.amplitude (3), stimuli.stim.duration (2)`. Generation checks this before it writes or registers anything.
- A service that predates the field refuses a config that carries it, since scan configs forbid unknown keys. A client should send `scan_type` only when the service's schema has it.

## Where the scan type is recorded

The scan generation task is serialized with the campaign as `obi_one_scan.json` (the `campaign_generation_config` asset). Its `form.scan_type` always holds `"grid"` or `"coupled"`, because the task fills it in before saving. A client that reopens or duplicates a campaign reads it from there.

A scan saved before the field existed has no `scan_type` in its form. It loads as `null`, and the task class named by the file's top-level `type` fills it in: a saved `CoupledScanGenerationTask` reopens as coupled.

The coordinate files of single configs (`obi_one_coordinate.json`) leave `scan_type` out. It means nothing for one coordinate, and the obi-one versions pinned by launch images and Bluenaas reject unknown keys when they load a single config.

In the library, `SCAN_GENERATION_TASKS` in `obi_one/core/scan_generation.py` maps a `ScanType` (`obi_one/types.py`) to its task class, and `coordinate_count()` counts the coordinates of a scan without generating them. It first calls `ScanConfig.check_runnable()`, which a config overrides to refuse a launch with a `ConfigValidationError` (a 422 from the count and generate endpoints, an error from `/config-validation/validate`); parsing is not affected, so a config that is still being edited loads.
