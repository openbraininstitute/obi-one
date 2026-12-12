import logging
import os
from pathlib import Path
from typing import ClassVar

import entitysdk
from entitysdk.models import MEModel
from entitysdk.registration.validation_result import register_memodel_validation_results
from entitysdk.types import ValidationStatus

from obi_one.core.task import Task
from obi_one.scientific.library.memodel_calibration_validation import (
    compute_calibration_in_subprocess,
    registrable_validation_results,
    run_validations_in_subprocess,
    validation_passed,
)
from obi_one.scientific.library.simulation.neuron.process import compile_mechanisms
from obi_one.scientific.tasks.memodel_build import registration
from obi_one.scientific.tasks.memodel_build.config import MEModelBuildSingleConfig
from obi_one.scientific.tasks.memodel_build.staging import stage_memodel
from obi_one.types import SimulationBackend

L = logging.getLogger(__name__)

# Starting currents for calibration, before the ME-model's own are known.
INITIAL_HOLDING_CURRENT = 0.0
INITIAL_THRESHOLD_CURRENT = 0.1
# Launch-system jobs validate on the CPUs they were given (JOB_CPUS); other runs, such as
# Bluenaas, on as many as the former Bluenaas validation job.
DEFAULT_VALIDATION_PROCESSES = 4
VALIDATION_FIGURES_DIRNAME = "validation_figures"


class MEModelBuildTask(Task):
    """See docs/memodel-build.md.

    Failures after the ME-model entity exists set ``validation_status=error``.
    """

    name: ClassVar[str] = "ME-model Build"
    description: ClassVar[str] = (
        "Combine a morphology and an e-model into an ME-model, then calibrate and validate it."
    )

    config: MEModelBuildSingleConfig

    def execute(
        self,
        *,
        db_client: entitysdk.Client,
        entity_cache: bool = False,  # ruff: ignore[unused-method-argument]
        execution_activity_id: str | None = None,
    ) -> str:
        output_dir = Path(self.config.coordinate_output_root).resolve()
        execution_activity = self._get_execution_activity(
            db_client=db_client, execution_activity_id=execution_activity_id
        )
        authorized_public = bool(execution_activity and execution_activity.authorized_public)

        morphology_ref = self.config.initialize.morphology
        morphology = morphology_ref.entity(db_client=db_client)
        emodel = self.config.initialize.emodel.entity(db_client=db_client)
        species, brain_region = morphology_ref.metadata_entities(db_client=db_client)

        staged = stage_memodel(
            db_client=db_client,
            morphology=morphology,
            emodel=emodel,
            output_dir=output_dir,
        )
        # Built apart from output_dir: bluecellulab refuses BLUECELLULAB_MOD_LIBRARY_PATH when
        # the working directory (output_dir, for the subprocesses) holds an x86_64 folder.
        mechanism_build = compile_mechanisms(
            output_dir=output_dir / "mechanisms_build",
            mechanisms_dirs=[staged.mechanisms_dir],
            simulation_backend=SimulationBackend.neurodamus,
            cache_dir=self.shared_cache.mechanisms_dir if self.shared_cache is not None else None,
            coreneuron=False,
        )
        calibration = compute_calibration_in_subprocess(
            coord_root=output_dir,
            hoc_path=staged.hoc_path,
            morphology_path=staged.morphology_path,
            holding_current=INITIAL_HOLDING_CURRENT,
            threshold_current=INITIAL_THRESHOLD_CURRENT,
            libnrnmech_path=mechanism_build.libnrnmech_path,
        )
        memodel = registration.register_memodel(
            config=self.config,
            db_client=db_client,
            morphology=morphology,
            emodel=emodel,
            species=species,
            brain_region=brain_region,
            holding_current=calibration["holding_current"],
            threshold_current=calibration["rheobase"],
            authorized_public=authorized_public,
        )
        try:
            registration.finalize_memodel(
                db_client=db_client,
                memodel=memodel,
                morphology=morphology,
                emodel=emodel,
                holding_current=calibration["holding_current"],
                threshold_current=calibration["rheobase"],
                rin=calibration.get("rin"),
                authorized_public=authorized_public,
            )
            self._update_execution_activity(
                db_client=db_client,
                execution_activity=execution_activity,
                generated=[str(memodel.id)],
            )
            validate_memodel(
                db_client=db_client,
                memodel=memodel,
                output_dir=output_dir,
                hoc_path=staged.hoc_path,
                morphology_path=staged.morphology_path,
                calibration=calibration,
                libnrnmech_path=mechanism_build.libnrnmech_path,
                authorized_public=authorized_public,
            )
        except Exception:
            try:
                registration.set_validation_status(
                    db_client=db_client,
                    memodel_id=memodel.id,
                    validation_status=ValidationStatus.error,
                )
            except Exception:  # ruff: ignore[blind-except]
                L.exception("Could not set validation_status=error on MEModel %s", memodel.id)
            raise

        L.info("ME-model build completed: %s", memodel.id)
        return str(memodel.id)


def validate_memodel(
    *,
    db_client: entitysdk.Client,
    memodel: MEModel,
    output_dir: Path,
    hoc_path: Path,
    morphology_path: Path,
    calibration: dict[str, float],
    libnrnmech_path: Path,
    authorized_public: bool,
) -> None:
    validation = run_validations_in_subprocess(
        coord_root=output_dir,
        hoc_path=hoc_path,
        morphology_path=morphology_path,
        cell_name=str(memodel.id),
        holding_current=calibration["holding_current"],
        threshold_current=calibration["rheobase"],
        output_dir=output_dir / VALIDATION_FIGURES_DIRNAME,
        n_processes=int(os.environ.get("JOB_CPUS") or DEFAULT_VALIDATION_PROCESSES),
        libnrnmech_path=libnrnmech_path,
    )
    register_memodel_validation_results(
        client=db_client,
        memodel_id=memodel.id,
        validation_dict=registrable_validation_results(validation),
        authorized_public=authorized_public,
    )
    # done only when every real test passed; the thumbnail and skipped checks don't count
    registration.set_validation_status(
        db_client=db_client,
        memodel_id=memodel.id,
        validation_status=(
            ValidationStatus.done if validation_passed(validation) else ValidationStatus.created
        ),
    )
