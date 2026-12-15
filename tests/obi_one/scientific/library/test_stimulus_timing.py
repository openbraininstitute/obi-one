"""Tests for the per-sweep stimulus timing detection."""

import numpy as np
import pytest

from obi_one.scientific.library.electrical_cell_recording_properties import (
    detect_stimulus_timing,
    distinct_times,
    estimate_matchable_amplitude,
)

_RNG_SEED = 0


def _trace(levels: list[tuple[float, float]], *, duration_ms: float, dt_ms: float, noise=0.0):
    """Piecewise-constant current (nA): ``levels`` are ``(start_ms, level)``, from rest 0."""
    t = np.arange(0.0, duration_ms, dt_ms)
    current = np.zeros_like(t)
    for start, level in levels:
        current[t >= start] = level
    if noise:
        current += np.random.default_rng(_RNG_SEED).normal(0.0, noise, len(t))
    return current


def _cheops(corners: dict[str, float], *, height: float, duration_ms: float) -> np.ndarray:
    """Three triangles of ``height`` (nA) from rest 0 between bluepyefe's corners, at 0.1 ms."""
    t = np.arange(0.0, duration_ms, 0.1)
    current = np.zeros_like(t)
    for start, end in (("ton", "t1"), ("t2", "t3"), ("t4", "toff")):
        a, b = corners[start], corners[end]
        mid = (a + b) / 2
        inside = (t >= a) & (t < b)
        current[inside] = height * (1 - np.abs(t[inside] - mid) / (mid - a))
    return current


class TestDetectStimulusTiming:
    def test_step(self):
        current = _trace([(200.0, 0.3), (800.0, 0.0)], duration_ms=1000.0, dt_ms=0.1)
        assert detect_stimulus_timing(current, 0.1, "Step") == pytest.approx(
            {"ton": 200.0, "toff": 800.0}
        )

    def test_short_rest_with_noise_and_holding_current(self):
        """The BBP IV case: 20 ms rest at 0.25 ms sampling, holding current, noise.

        bluepyefe's 50-sample noise window and 300-sample rest window both run into the
        step here; the detection does not.
        """
        current = -0.05 + _trace(
            [(20.0, -0.066), (1020.0, 0.0)], duration_ms=1220.0, dt_ms=0.25, noise=0.003
        )
        timing = detect_stimulus_timing(current, 0.25, "Step")
        assert timing == pytest.approx({"ton": 20.0, "toff": 1020.0}, abs=0.5)

    def test_sahp_with_short_rest(self):
        """The BBP sAHP case: 20 ms rest at 0.5 ms sampling."""
        current = _trace(
            [(20.0, 0.05), (520.0, 0.1), (720.0, 0.05), (2720.0, 0.0)],
            duration_ms=2740.0,
            dt_ms=0.5,
            noise=0.003,
        )
        timing = detect_stimulus_timing(current, 0.5, "SAHP")
        assert timing == pytest.approx(
            {"ton": 20.0, "tmid": 520.0, "tmid2": 720.0, "toff": 2720.0}, abs=1.0
        )
        assert estimate_matchable_amplitude(current, "SAHP", 0.5) == pytest.approx(
            (0.1, 0.05), abs=0.003
        )

    def test_hyperdepol(self):
        current = _trace([(100.0, -0.2), (400.0, 0.3), (600.0, 0.0)], duration_ms=800.0, dt_ms=0.1)
        assert detect_stimulus_timing(current, 0.1, "HyperDePol") == pytest.approx(
            {"ton": 100.0, "tmid": 400.0, "toff": 600.0}
        )

    def test_ramp_onset_is_extrapolated(self):
        t = np.arange(0.0, 1040.0, 0.1)
        current = np.where((t >= 20.0) & (t < 1020.0), 0.0003 * (t - 20.0), 0.0)
        timing = detect_stimulus_timing(current, 0.1, "Ramp")
        assert timing == pytest.approx({"ton": 20.0}, abs=1.0)

    @pytest.mark.parametrize("seed", range(5))
    def test_shallow_noisy_ramp_onset_is_stable(self, seed):
        """BBP's APThreshold: ~0.2 pA/ms with ~3.5 pA noise, from 20 ms.

        A line fitted to the rise and extrapolated to rest put identical sweeps at 29
        and 38 ms; the hinge fit keeps them at the onset.
        """
        t = np.arange(0.0, 1040.0, 0.1)
        current = np.where((t >= 20.0) & (t < 1020.0), 0.00021 * (t - 20.0), 0.0)
        current += np.random.default_rng(seed).normal(0.0, 0.0035, len(t))
        timing = detect_stimulus_timing(current, 0.1, "Ramp")
        assert timing == pytest.approx({"ton": 20.0}, abs=2.0)

    @pytest.mark.parametrize(
        ("levels", "shape"),
        [
            ([], "Step"),  # 0 nA sweep: no step
            ([(100.0, 0.2), (300.0, 0.0), (500.0, 0.2), (700.0, 0.0)], "Step"),  # two pulses
            ([(100.0, 0.2), (800.0, 0.0)], "SAHP"),  # one step where three are expected
        ],
    )
    def test_unexpected_shapes_give_no_timing(self, levels, shape):
        current = _trace(levels, duration_ms=1000.0, dt_ms=0.1)
        assert detect_stimulus_timing(current, 0.1, shape) is None

    @pytest.mark.parametrize(("shape", "direction"), [("PosCheops", 1.0), ("NegCheops", -1.0)])
    def test_cheops_corners(self, shape, direction):
        """The layout of BBP's short Cheops: three triangles of shrinking width."""
        corners = {
            "ton": 250.0,
            "t1": 1690.0,
            "t2": 2690.0,
            "t3": 3410.0,
            "t4": 4410.0,
            "toff": 4890.0,
        }
        current = -0.15 + direction * _cheops(corners, height=0.25, duration_ms=5140.0)
        timing = detect_stimulus_timing(current, 0.1, shape)
        assert timing == pytest.approx(corners, abs=1.0)

    @pytest.mark.parametrize("seed", range(3))
    def test_shallow_quantised_cheops_corners(self, seed):
        """The 19 s Cheops layout bluepyefe defaults to, 0.03 nA high, in 0.7 pA steps with noise.

        A hinge fitted only to the start of each side placed corners up to 34 ms off on
        such a recording; fitted to most of the side, they stay within a few steps.
        """
        corners = {
            "ton": 250.0,
            "t1": 8250.0,
            "t2": 10250.0,
            "t3": 14250.0,
            "t4": 16250.0,
            "toff": 18916.0,
        }
        current = _cheops(corners, height=0.03, duration_ms=19166.0)
        current = np.round(current / 0.0007) * 0.0007
        current += np.random.default_rng(seed).normal(0.0, 0.0002, len(current))
        timing = detect_stimulus_timing(current, 0.1, "PosCheops")
        assert timing == pytest.approx(corners, abs=15.0)

    @pytest.mark.parametrize(
        "current",
        [
            np.random.default_rng(_RNG_SEED).normal(0.0, 0.0002, 50000),  # no stimulus
            _trace([(200.0, 0.3), (800.0, 0.0)], duration_ms=5000.0, dt_ms=0.1),  # one step
        ],
    )
    def test_cheops_without_three_triangles_has_no_timing(self, current):
        assert detect_stimulus_timing(current, 0.1, "PosCheops") is None

    @pytest.mark.parametrize("phase", [0.0, np.pi / 2])
    def test_sinespec_start_and_end(self, phase):
        """A chirp from 100 to 5100 ms at a holding current, starting at rest or at its peak."""
        t = np.arange(0.0, 5200.0, 0.1)
        chirp = 0.06 * np.sin(2 * np.pi * (1.0 + 0.004 * (t - 100.0)) * (t - 100.0) / 1000 + phase)
        current = -0.19 + np.where((t >= 100.0) & (t < 5100.0), chirp, 0.0)
        timing = detect_stimulus_timing(current, 0.1, "SineSpec")
        assert timing == pytest.approx({"ton": 100.0, "toff": 5100.0}, abs=2.0)

    def test_sinespec_without_a_chirp_has_no_timing(self):
        current = np.random.default_rng(_RNG_SEED).normal(0.0, 0.0002, 52000)
        assert detect_stimulus_timing(current, 0.1, "SineSpec") is None

    @pytest.mark.parametrize("shape", ["PinkNoise", "SpikeRec", None])
    def test_other_ecodes_are_left_to_bluepyefe(self, shape):
        current = _trace([(200.0, 0.3), (800.0, 0.0)], duration_ms=1000.0, dt_ms=0.1)
        assert detect_stimulus_timing(current, 0.1, shape) is None


def test_distinct_times_merge_sample_jitter():
    values = [20.25, 20.5, 20.25, 700.25, 700.5, 700.25]
    assert distinct_times(values) == [20.25, 700.25]
    assert distinct_times([]) == []


@pytest.mark.parametrize(
    "current",
    [
        np.zeros(10),  # too short
        np.zeros(10000),  # no rise
        np.concatenate((np.zeros(5000), np.full(5000, 0.3))),  # a step, not a ramp
    ],
)
def test_ramp_without_a_rise_has_no_onset(current):
    assert detect_stimulus_timing(current, 0.1, "Ramp") is None
