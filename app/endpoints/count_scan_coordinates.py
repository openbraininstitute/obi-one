from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.dependencies.auth import user_verified
from app.errors import internal_error, invalid_config_error
from app.logger import L
from obi_one.core.exception import ConfigValidationError
from obi_one.core.parametric_multi_values import (
    MAX_N_COORDINATES,
)
from obi_one.core.scan_generation import SCAN_GENERATION_TASKS
from obi_one.scientific.unions_and_references.scan_configs import (
    ScanConfigsUnion,
)
from obi_one.types import ScanType

router = APIRouter(prefix="/declared", tags=["declared"], dependencies=[Depends(user_verified)])


@router.post(
    "/scan_config/grid-scan-coordinate-count",
    summary="Grid scan coordinate count",
    description=(
        "This calculates the number of coordinates for a scan configuration: the product of the "
        "number of values of the scanned parameters for a grid scan, their common number of "
        "values for a coupled scan."
    ),
)
def grid_scan_parameters_count_endpoint(
    scan_config: ScanConfigsUnion,
    scan_type: Annotated[
        ScanType, Query(description="How the parameters that hold several values combine.")
    ] = ScanType.grid,
) -> int:
    L.info("scan_parameters_count_endpoint: %s", scan_type)

    try:
        scan = SCAN_GENERATION_TASKS[scan_type](
            form=scan_config,
            output_root="",
            coordinate_directory_option="ZERO_INDEX",
        )

        n_scan_coordinates = scan.coordinate_count()
    except ConfigValidationError as e:
        L.info("Rejected unrunnable config: %s", e)
        raise invalid_config_error(str(e)) from e
    except Exception as e:
        L.exception("Failed to count %s scan coordinates", scan_type)
        raise internal_error(str(e)) from e

    if n_scan_coordinates > MAX_N_COORDINATES:
        msg = (
            f"Number of {scan_type} scan coordinates {n_scan_coordinates} "
            f"exceeds maximum allowed {MAX_N_COORDINATES}."
        )
        raise invalid_config_error(msg)

    return max(1, n_scan_coordinates)  # Ensure at least 1 coordinate
