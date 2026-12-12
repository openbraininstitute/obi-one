"""Launch-time checks of the e-feature extraction scan config."""

import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.core.scan_generation import GridScanGenerationTask
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.config import (
    EModelEFeatureExtractionScanConfig,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.protocols import (  # ruff: ignore[line-too-long]
    GenericStepProtocol,
    IVProtocol,
)

from tests.utils import make_efeature_extraction_config as make_config


class TestCheckRunnable:
    def test_protocols_with_amplitudes_are_runnable(self):
        make_config(
            GenericStepProtocol(extraction_amplitudes=((-0.1, False), (0.2, True))),
        ).check_runnable()

    def test_a_protocol_without_amplitudes_is_refused(self):
        """E.g. IV on a recording whose IV sweeps all end during the step, so none are offered."""
        config = make_config(
            GenericStepProtocol(extraction_amplitudes=((-0.1, False),)),
            IVProtocol(),
        )

        with pytest.raises(ConfigValidationError, match=r"No amplitudes are selected for IV\. "):
            config.check_runnable()

    def test_no_protocol_is_refused(self):
        with pytest.raises(ConfigValidationError, match="No protocol is selected"):
            make_config().check_runnable()

    def test_the_default_config_still_parses(self):
        """The check runs at launch only: a config being edited may lack amplitudes."""
        config = EModelEFeatureExtractionScanConfig.model_validate(
            make_config(IVProtocol()).model_dump()
        )

        assert config.efeatures_by_protocol.selection.protocols[0].extraction_amplitudes == ()

    def test_scan_generation_refuses_before_writing_anything(self, tmp_path):
        output_root = tmp_path / "scan"
        scan = GridScanGenerationTask(form=make_config(IVProtocol()), output_root=output_root)

        with pytest.raises(ConfigValidationError, match="IV"):
            scan.execute()

        assert not output_root.exists()
