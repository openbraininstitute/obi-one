# Recording summary

Each `ElectricalCellRecording` can carry a `recording_summary` asset: one JSON file with,
for each protocol in its NWB file, the distinct current amplitudes and stimulus times,
and the cell's rheobase per step protocol. Everything before e-feature extraction (the
UI, the config, the extraction task's preparation) reads this file instead of the NWB
file. entitycore stores the file without validating it; obi-one owns the format,
defined by [`recording-summary.schema.json`](recording-summary.schema.json) and the
`RecordingSummary` model in `obi_one/scientific/library/recording_summary.py`.

## Example

```json
{
  "version": 1,
  "generated_by": { "name": "obi-one", "version": "2026.12.12-16-g7566f659c" },
  "units": { "current": "nA", "time": "ms" },
  "rheobase_efel_settings": { "Threshold": -20.0, "strict_stiminterval": true, "interp_step": 0.025 },
  "protocols": {
    "IDThreshold": { "amp": [0.05, 0.06, 0.07], "ton": [700.25], "toff": [2700.25], "rheobase": 0.05 },
    "IDRest":      { "amp": [0.15, 0.25], "ton": [520.25, 700.25], "toff": [720.25, 2700.25], "rheobase": 0.15 },
    "IV":          { "amp": [-0.14, -0.066, 0.0], "ton": [20.25], "toff": [1020.25], "rheobase": null },
    "sAHP":        { "amp": [0.106, 0.144], "long_amp": [0.053], "ton": [20.5], "tmid": [520.5], "tmid2": [720.5], "toff": [2720.5] },
    "APThreshold": { "amp": [0.3], "ton": [20.8] },
    "PosCheops":   { "amp": [0.088, 0.176], "ton": [250.0], "t1": [1689.95], "t2": [2690.15], "t3": [3410.25], "t4": [4410.0], "toff": [4890.3] },
    "SineSpec":    { "amp": [0.021, 0.042], "ton": [100.0], "toff": [5100.9] },
    "SpikeRec":    { "amp": [0.881], "delta": [9.9, 19.9, 29.9] }
  }
}
```

## Fields

- **`generated_by`** (optional): the software that computed the summary, as
  `{"name": "obi-one", "version": ...}` (the shape of BIDS's `GeneratedBy`). In the deployed
  obi-one service the version is its `APP_VERSION`, `git describe` of the build: a release
  tag (`2026.12.12`), or the tag, the commits since it and the commit
  (`2026.12.12-16-g7566f659c`). Elsewhere it is the installed package's version: a
  release, or a `.dev` version for unreleased code, whose summaries should be recomputed.
  It records provenance only; readers do not use it, and a summary written by hand may
  leave it out.
- **`protocols`**: keyed by protocol name as written in the NWB file. Only current-clamp
  stimuli are included: a stimulus series typed `CurrentClampStimulusSeries`, or, when the
  file does not type it, one whose unit is a current unit.
- **Amplitudes**: distinct values in nA relative to the holding current, across all sweeps
  and repetitions, sorted and rounded to 0.001 nA. The lists are not paired sweep by sweep.
  The keys are those bluepyefe writes to `extracted_features.json` and BluePyEModel's
  stimuli take, so `amp` is always the amplitude extraction targets are matched on:

  | eCode | `amp` | other step |
  |---|---|---|
  | Step (IDrest, IDthresh, IV, APWaveform, …) | step | — |
  | sAHP family (sAHP, IDhyperpol, IRhyperpol, IDdepol, IRdepol) | short step | `long_amp` |
  | HyperDePol | first, hyperpolarising step | `amp2` (depolarising) |
  | DeHyperPol | first, depolarising step | `amp2` (hyperpolarising) |
  | Ramp, posCheops, sineSpec | peak | — |
  | negCheops | trough | — |
  | pinkNoise, capCheck | largest absolute deviation | — |
  | SpikeRec | pulse height (not matched on) | `delta`: gap between pulses (ms) |

- **`delta`** (SpikeRec only): bluepyefe matches SpikeRec targets on the gap (ms) between
  its current pulses, not on an amplitude, in absolute and relative mode alike. It is
  stored as bluepyefe computes it: the mean gap of each sweep with several pulses,
  distinct values rounded to 0.01 ms. A SpikeRec protocol without such a sweep is not
  stored. `AmplitudesByProtocol` and `RelativeAmplitudesByProtocol` offer these gaps for
  SpikeRec, and extraction matches them within 1 ms.
- **Timing** (`ton`, `t1`–`t4`, `tmid`, `tmid2`, `toff`): the stimulus times, in ms from the start of
  the sweep, with the names bluepyefe reads from its files metadata. They are detected on
  each sweep and stored as distinct values (rounded to 0.01 ms; values within 2 ms count
  once). Several values mean the protocol's sweeps differ, e.g. `IDRest` above.
  bluepyefe takes one timing per protocol and file: when a file's sweeps differ,
  extraction leaves the timing to bluepyefe's own detection (with a warning), except for
  HyperDePol, DeHyperPol and Ramp, whose times bluepyefe cannot detect: extraction then
  fails unless the protocol's timing is set in the config. For posCheops, negCheops and
  sineSpec bluepyefe does not detect the times either but takes fixed defaults (sineSpec
  150 and 5100 ms; Cheops a 19 s layout), which are wrong for recordings with another
  layout.

  | eCode | keys |
  |---|---|
  | Step | `ton`, `toff` |
  | sAHP family | `ton`, `tmid` (start of the short step), `tmid2` (its end), `toff` |
  | HyperDePol, DeHyperPol | `ton`, `tmid` (start of the second step), `toff` |
  | Ramp | `ton` (bluepyefe takes the end at the current maximum) |
  | posCheops, negCheops | `ton`, `t1` (end of the first triangle), `t2`, `t3` (start and end of the second), `t4`, `toff` (start and end of the third) |
  | sineSpec | `ton`, `toff` (start and end of the chirp) |
  | pinkNoise, capCheck, SpikeRec | not stored: left to bluepyefe |

  A step edge is where the mean current over the next 5 ms differs from the mean over the
  previous 5 ms by more than 8 noise standard deviations; the noise comes from the
  sample-to-sample differences, so the steps themselves do not inflate it. bluepyefe's
  own detection estimates the noise from the first 50 samples and the rest current from
  the first 300. In files with a short rest before the stimulus (e.g. 20 ms at 0.5 ms
  sampling) both overlap the step, and bluepyefe then misreads it. A sweep whose shape
  does not match its eCode (e.g. no step at 0 nA) gives no timing. A ramp's onset is the
  corner of a hinge (the rest current, then a line) fitted by least squares to the trace
  up to 30 % of the rise. A line fitted to the rise and extrapolated back to the rest
  current put identical shallow ramps (BBP's APThreshold, ~0.2 pA/ms with ~3.5 pA noise)
  10-20 ms late, differently in each sweep. Each Cheops triangle is a stretch of the
  sweep more than 5 % of the peak away from the rest; its corners are hinges fitted the
  same way to its rise and, read backwards, to its fall, up to 90 % of its height (the
  sides are straight; on shallow, quantised sides a fit on 30 % misplaced them by tens
  of ms). A sweep without three such triangles (e.g. no stimulus) gives no timing. The
  sineSpec start, slow (about 1 Hz), is a hinge fitted to the distance from the rest
  before the chirp; its end, fast and often a jump, follows the last sample more than 8
  noise standard deviations from the rest after it.
- **`rheobase`** (in each step protocol: Step eCode, except spontaneous and hold
  protocols; absent from any other protocol): the smallest amplitude whose sweep fires
  at least one spike, from that protocol's sweeps alone. It is computed by bluepyefe
  (`absolute` strategy, with `rheobase_efel_settings`) on the sweeps read with the
  stored timing, as extraction reads them. `null` when no sweep fires; absent when
  bluepyefe could not read the protocol's sweeps, so it is unknown. A value of 0 or below
  means a sweep fires without current injected: bluepyefe then drops the cell
  from relative extraction.

  With several rheobase protocols, bluepyefe takes the smallest of their rheobases; a
  recording is usable when that smallest value is positive
  (`RecordingSummary.rheobase_for`).
- **`rheobase_efel_settings`**: the eFEL settings the rheobases were computed with. The
  default is the e-feature extraction's global defaults (`Threshold` −20 mV,
  `strict_stiminterval`, `interp_step` 0.025 ms). bluepyefe recomputes the rheobases
  during extraction with that extraction's own settings; when they differ from these,
  the extraction task logs a warning, since an amplitude chosen as a % of the stored
  rheobase may then match no sweep.

## Computing and reading it

obi-one reads the stored summaries; it does not upload them. A summary is attached to
a recording outside obi-one, as one `application/json` asset labelled
`recording_summary`, computed with:

```python
from obi_one.scientific.library.recording_summary import compute_recording_summary

summary = compute_recording_summary(nwb_path)
content = summary.model_dump_json()
```

- `compute_recording_summary` only reads the local NWB file. It also reads each timed
  protocol once with bluepyefe, using the detected timing, and logs a warning when a sweep
  amplitude bluepyefe reads is not among the stored ones, so a wrong summary is not stored
  silently.
- A recording should carry one summary. If it has several, the newest is read.
- A stored summary is not used when it fails validation or has no protocol (e.g. computed
  from a file that could not be read): readers then fall back to the NWB file.
- `GET /declared/mapped-electrical-cell-recording-properties` reads each recording's
  stored summary; for a recording without a usable one, it computes the summary from the
  NWB file on every request. A recording whose summary can be neither read nor computed
  is returned without amplitudes and rheobase; the other recordings are unaffected.
- The e-feature extraction task reads each recording's summary, and computes it from the
  downloaded NWB file, with its own eFEL settings, when there is no usable one.
- Clients need entitysdk 0.19.35 or later; older versions fail to load a recording that
  has a `recording_summary` asset.
