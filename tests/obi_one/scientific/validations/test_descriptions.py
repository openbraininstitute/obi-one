"""Tests for the generated ValidationResult descriptions."""

from unittest.mock import MagicMock

import pytest
from bluecellulab.validation.base import TestResult, ValidationTest
from bluecellulab.validation.criterion import GreaterThan
from bluecellulab.validation.measurement import EfelMeasurement
from bluecellulab.validation.parametric_validation import ParametricValidation
from bluecellulab.validation.protocol import SequenceProtocol, StepProtocol

from obi_one.scientific.validations.memodel.config import SimulatorConfig
from obi_one.scientific.validations.memodel.descriptions import (
    UndescribedValidationTestError,
    ValidationDescription,
    describe_protocol,
    describe_test,
)
from obi_one.scientific.validations.memodel.presets import (
    depolarization_block_preset,
    spiking_preset,
    tonic_firing_preset,
)
from obi_one.scientific.validations.memodel.profiles import (
    DefaultMEModelValidationProfile,
    ThalamicMEModelValidationProfile,
)
from obi_one.scientific.validations.memodel.tests import (
    BPAPTest,
    FICurveTest,
    HyperpolarizationTest,
    IVCurveTest,
    RinTest,
    ThumbnailTest,
)
from obi_one.scientific.validations.memodel.workflow import MEModelWorkflowContext

HOLD = 0.04
SIMULATOR_CONFIG = SimulatorConfig(celsius=34.0, v_init=-70.0)


def _thalamic_context(tmp_path):
    template_params = MagicMock()
    template_params.emodel_properties.holding_current = -0.03
    return MEModelWorkflowContext(
        entity_id="test-id",
        template_params=template_params,
        rheobase=0.1,
        rin=200.0,
        out_dir=tmp_path,
        simulator_config=SIMULATOR_CONFIG,
    )


def _lines(text):
    return text.split("\n")


class TestValidationDescription:
    def test_renders_one_line_per_part(self):
        description = ValidationDescription(
            summary="Runs the model with two pulses",
            parameters=[("Interval", "50 ms"), ("Amplitude", "0.5 nA")],
            condition="Passes if the second pulse evokes a spike",
        )
        assert description.to_text() == (
            "Runs the model with two pulses.\n"
            "Interval: 50 ms.\n"
            "Amplitude: 0.5 nA.\n"
            "Passes if the second pulse evokes a spike."
        )

    def test_keeps_existing_punctuation_and_skips_empty_parts(self):
        assert ValidationDescription(summary="Done.").to_text() == "Done."


class TestProtocolDescriptions:
    def test_step_protocol(self):
        assert describe_protocol(StepProtocol(threshold_percentage=130), HOLD).to_text() == (
            "Runs the model with a step of 130% of rheobase in the soma.\n"
            "Type: depolarizing step.\n"
            "Holding current: 0.04 nA.\n"
            "Amplitude: 130% of rheobase.\n"
            "Delay: 250 ms.\n"
            "Duration: 1350 ms.\n"
            "Post-delay: 250 ms.\n"
            "Total duration: 1850 ms."
        )

    def test_step_protocol_with_zero_holding_current(self):
        text = describe_protocol(StepProtocol(threshold_percentage=130), 0.0).to_text()
        assert "Holding current: none." in _lines(text)

    def test_step_protocol_with_absolute_amplitude_and_no_holding(self):
        text = describe_protocol(StepProtocol(amplitude=0.25, add_hypamp=False), HOLD).to_text()
        assert _lines(text)[0] == "Runs the model with a step of 0.25 nA in the soma."
        assert "Holding current" not in text

    def test_sequence_protocol_without_holding(self):
        protocol = SequenceProtocol(
            phases=[(5000.0, 0.04), (500.0, -0.08), (1000.0, 0.04)],
            pre_delay=0.0,
            post_delay=0.0,
            amplitude_mode="amplitude",
            add_hypamp=False,
            measurement_phase=2,
        )
        assert describe_protocol(protocol, HOLD).to_text() == (
            "Runs the model with a 3-phase protocol in the soma.\n"
            "Amplitudes: total injected current, including any holding.\n"
            "Phase 1: 5000 ms at 0.04 nA.\n"
            "Phase 2: 500 ms at -0.08 nA.\n"
            "Phase 3: 1000 ms at 0.04 nA (measured).\n"
            "Total duration: 6500 ms."
        )

    def test_sequence_protocol_on_top_of_the_holding_current(self):
        protocol = tonic_firing_preset(step_current=0.8).protocol
        assert describe_protocol(protocol, HOLD).to_text() == (
            "Runs the model with a 2-phase protocol in the soma.\n"
            "Holding current: 0.04 nA.\n"
            "Phase 1: 500 ms with no added current.\n"
            "Phase 2: 1350 ms at 0.8 nA (measured).\n"
            "Post-delay: 250 ms.\n"
            "Total duration: 2100 ms."
        )

    def test_measured_phase_can_be_left_unmarked(self):
        protocol = tonic_firing_preset(step_current=0.8).protocol
        text = describe_protocol(protocol, HOLD, mark_measured=False).to_text()
        assert "(measured)" not in text

    def test_unknown_protocol_is_not_described(self):
        assert describe_protocol(MagicMock(), HOLD) is None


class TestPresetDescriptions:
    def test_spiking_ends_with_the_pass_condition(self):
        assert _lines(describe_test(spiking_preset(), HOLD))[-1] == (
            "Passes if the eFEL feature Spikecount (Threshold=-40) is greater than 0."
        )

    def test_depolarization_block(self):
        assert _lines(describe_test(depolarization_block_preset(), HOLD))[-1] == (
            "Passes if the eFEL feature depol_block_bool (depol_block_min_duration=150) is false."
        )


class TestCustomTestDescriptions:
    def test_hyperpolarization_matches_the_former_fixed_text(self):
        lines = _lines(describe_test(HyperpolarizationTest(), HOLD))
        assert lines[0] == "Runs the model with a step of -40% of rheobase in the soma."
        assert "Type: hyperpolarizing step." in lines
        assert "Holding current: 0.04 nA." in lines
        assert "Total duration: 3500 ms." in lines
        assert lines[-1].startswith("Passes if the steady-state voltage at 1600 ms")

    def test_default_thumbnail_matches_the_legacy_step(self):
        step = describe_protocol(StepProtocol(threshold_percentage=130), HOLD).to_text()
        text = describe_test(ThumbnailTest(), HOLD)
        assert text.startswith(step)
        assert _lines(text)[-1] == "Always passes: the soma voltage is the model's preview."

    def test_thumbnail_does_not_mark_a_measured_phase(self):
        protocol = tonic_firing_preset(step_current=0.8).protocol
        assert "(measured)" not in describe_test(ThumbnailTest(protocol=protocol), HOLD)

    def test_thumbnail_with_an_unknown_protocol_names_its_type(self):
        text = describe_test(ThumbnailTest(protocol=MagicMock()), HOLD)
        assert _lines(text)[0] == "Runs the model with a MagicMock."

    def test_bpap_with_its_own_holding_current_and_spike_guard(self):
        test = BPAPTest(
            amplitude=0.5,
            stim_duration=2.0,
            holding_current=0.065,
            expected_spike_count=1,
            simulator_config=SIMULATOR_CONFIG,
        )
        assert describe_test(test, HOLD) == (
            "Runs the model with a short current pulse in the soma and records the voltage "
            "in every section.\n"
            "Pulse amplitude: 0.5 nA.\n"
            "Pulse duration: 2 ms.\n"
            "Holding current: 0.065 nA.\n"
            "Simulation duration: 1500 ms.\n"
            "Passes if the action potential is smaller at the furthest basal and apical "
            "dendrites than at the soma, and the soma fires exactly 1 spike over the whole "
            "simulation (threshold -20 mV)."
        )

    def test_bpap_without_its_own_holding_uses_the_cells(self):
        lines = _lines(describe_test(BPAPTest(simulator_config=SIMULATOR_CONFIG), HOLD))
        assert "Pulse amplitude: 10 times the rheobase." in lines
        assert "Holding current: 0.04 nA." in lines
        assert "fires exactly" not in lines[-1]

    def test_rin_has_no_parameters(self):
        assert describe_test(RinTest(rin=100.0), HOLD) == (
            "Uses the input resistance of the model, taken from its calibration or measured "
            "during setup. No extra simulation is run.\n"
            "Passes if it is below 1000 MOhm."
        )

    def test_iv_curve_uses_the_pinned_sweep(self):
        lines = _lines(describe_test(IVCurveTest(simulator_config=SIMULATOR_CONFIG), HOLD))
        assert "Steps: 5 steps from -1 to 0.9 times the rheobase." in lines
        assert "Holding current: 0.04 nA." in lines
        assert "Total duration per step: 700 ms." in lines

    def test_fi_curve(self):
        lines = _lines(describe_test(FICurveTest(simulator_config=SIMULATOR_CONFIG), HOLD))
        assert "Steps: 5 steps from 1 to 3 times the rheobase." in lines
        assert "Holding current: 0.04 nA." in lines

    def test_test_without_description_raises(self):
        class Undescribed(ValidationTest):
            @property
            def name(self):
                return "Undescribed"

            def run(self, template_params, rheobase, out_dir):
                _ = (template_params, rheobase, out_dir)
                return TestResult(name=self.name, passed=True, details="")

        with pytest.raises(UndescribedValidationTestError, match="Undescribed"):
            describe_test(Undescribed(), HOLD)

    def test_parametric_validation_with_unknown_criterion_raises(self):
        test = ParametricValidation(
            validation_name="Custom",
            protocol=StepProtocol(threshold_percentage=150),
            measurement=EfelMeasurement(feature_name="Spikecount"),
            criterion=MagicMock(),
        )

        with pytest.raises(UndescribedValidationTestError):
            describe_test(test, HOLD)

    def test_description_string_is_used_as_is(self):
        class Described(ParametricValidation):
            @property
            def description(self):
                return "Hand-written."

        test = Described(
            validation_name="Custom",
            protocol=StepProtocol(threshold_percentage=150),
            measurement=EfelMeasurement(feature_name="Spikecount"),
            criterion=GreaterThan(threshold=0),
        )

        assert describe_test(test, HOLD) == "Hand-written."

    def test_structured_description_property_is_rendered(self):
        class Described(ValidationTest):
            description = ValidationDescription(
                summary="Runs the model with two pulses",
                parameters=[("Interval", "50 ms")],
                condition="Passes if the second pulse evokes a spike",
            )

            @property
            def name(self):
                return "Described"

            def run(self, template_params, rheobase, out_dir):
                _ = (template_params, rheobase, out_dir)
                return TestResult(name=self.name, passed=True, details="")

        assert describe_test(Described(), HOLD) == (
            "Runs the model with two pulses.\n"
            "Interval: 50 ms.\n"
            "Passes if the second pulse evokes a spike."
        )

    def test_empty_description_string_raises(self):
        class Empty(ValidationTest):
            description = ""

            @property
            def name(self):
                return "Empty"

            def run(self, template_params, rheobase, out_dir):
                _ = (template_params, rheobase, out_dir)
                return TestResult(name=self.name, passed=True, details="")

        with pytest.raises(UndescribedValidationTestError):
            describe_test(Empty(), HOLD)


class TestProfileDescriptions:
    @pytest.mark.parametrize(
        "profile", [DefaultMEModelValidationProfile(), ThalamicMEModelValidationProfile()]
    )
    def test_every_profile_test_ends_with_its_condition(self, profile, tmp_path):
        for test in profile.build_tests(_thalamic_context(tmp_path)):
            last_line = _lines(describe_test(test, HOLD))[-1]
            assert last_line.startswith(("Passes if", "Always passes")), test.name

    def test_thalamic_thumbnail_describes_the_rebound_protocol(self, tmp_path):
        tests = ThalamicMEModelValidationProfile().build_tests(_thalamic_context(tmp_path))
        by_name = {test.name: test for test in tests}
        rebound = by_name["Rebound Burst Validation"]
        protocol = describe_protocol(rebound.protocol, HOLD, mark_measured=False).to_text()
        assert describe_test(by_name["thumbnail"], HOLD).startswith(protocol)
