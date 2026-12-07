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

## API

Every `/generated/*-generate-grid*` endpoint and `POST /declared/scan_config/grid-scan-coordinate-count` take a `scan_type` query parameter, `grid` or `coupled`, `grid` when it is left out. The paths keep their `-grid` suffix for existing clients.

- The count endpoint returns the number of coordinates of that scan type: the product of the numbers of values for `grid`, their common number for `coupled`. It refuses more than 100 coordinates with a 422, for either scan type.
- A coupled scan whose scanned parameters hold different numbers of values is refused with a 422 that names each scanned parameter with its number of values, for example `stimuli.stim.amplitude (3), stimuli.stim.duration (2)`. Generation checks this before it writes or registers anything.
- An older service that does not know `scan_type` ignores it and generates a grid. A client can catch this by checking the coordinate count, which an older service also computes as a grid.

`POST /config-validation/validate` still validates every config as a grid scan.

## Where the scan type is recorded

The scan generation task is serialized with the campaign as `obi_one_scan.json` (the `campaign_generation_config` asset). For a campaign generated through the API its top-level `type` is `GridScanGenerationTask` or `CoupledScanGenerationTask` (the `GridScan` and `CoupledScan` subclasses a notebook may use record their own names), so a client that reopens or duplicates a campaign reads the scan type from there.

In the library, `SCAN_GENERATION_TASKS` in `obi_one/core/scan_generation.py` maps a `ScanType` (`obi_one/types.py`) to its task class, and `coordinate_count()` counts the coordinates of a scan without generating them.
