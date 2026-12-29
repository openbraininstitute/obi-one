import resource
import shutil
import signal
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import entitysdk.exception
import h5py
import httpx2
from entitysdk.utils.http import HTTPResponse, HTTPStatusError

from obi_one.core.info import Info
from obi_one.scientific.from_id.electrical_cell_recording_from_id import (
    ElectricalCellRecordingFromID,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.blocks.initialize import (
    ExtractionInitialize,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.blocks.protocol_and_feature_selection import (  # ruff: ignore[line-too-long]
    ProtocolAndFeatureSelection,
    SelectEFeaturesByProtocol,
)
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.config import (
    EModelEFeatureExtractionScanConfig,
)

DATA_DIR = Path(__file__).parent / "test_data"
EXAMPLES_DIR = Path(__file__).parents[1] / "examples"
CIRCUIT_DIR = EXAMPLES_DIR / "data" / "tiny_circuits"
SINGLE_NEURON_CIRCUIT_DIR = EXAMPLES_DIR / "data" / "single_neuron_circuits"
MATRIX_DIR = EXAMPLES_DIR / "data" / "connectivity_matrices"
# A soma at the origin with one dendrite along z: its points project onto a single xy point.
COLLINEAR_SWC = "1 1 0 0 0 1 -1\n2 3 0 0 10 1 1\n3 3 0 0 20 1 2\n"

VIRTUAL_LAB_ID = "9c6fba01-2c6f-4eac-893f-f0dc665605c5"
PROJECT_ID = "ee86d4a0-eaca-48ca-9788-ddc450250b15"
UNRELATED_VIRTUAL_LAB_ID = "99999999-2c6f-4eac-893f-f0dc665605c5"
UNRELATED_PROJECT_ID = "66666666-eaca-48ca-9788-ddc450250b15"

TOKEN_ADMIN = "I'm admin"  # ruff: ignore[hardcoded-password-string]
TOKEN_USER_1 = "I'm user 1"  # ruff: ignore[hardcoded-password-string]
TOKEN_USER_2 = "I'm user 2"  # ruff: ignore[hardcoded-password-string]

AUTH_HEADER_ADMIN = {"Authorization": f"Bearer {TOKEN_ADMIN}"}
AUTH_HEADER_USER_1 = {"Authorization": f"Bearer {TOKEN_USER_1}"}
AUTH_HEADER_USER_2 = {"Authorization": f"Bearer {TOKEN_USER_2}"}

PROJECT_HEADERS = {
    "virtual-lab-id": VIRTUAL_LAB_ID,
    "project-id": PROJECT_ID,
}
UNRELATED_PROJECT_HEADERS = {
    "virtual-lab-id": UNRELATED_VIRTUAL_LAB_ID,
    "project-id": UNRELATED_PROJECT_ID,
}


def assert_response(response, expected_status_code=200, context=None):
    assert response.status_code == expected_status_code, (
        f"Request {response.request.method} {response.request.url}: "
        f"expected={expected_status_code}, actual={response.status_code}, "
        f"content={response.content}, context={context}"
    )


def assert_request(client_method, *, expected_status_code=200, context=None, **kwargs):
    response = client_method(**kwargs)
    assert_response(response, expected_status_code=expected_status_code, context=context)
    return response


def stage_circuit_without_edges(source_dir: Path, dest_dir: Path) -> Path:
    """Copy a circuit's config, node sets and nodes files, but none of its edge files.

    Mirrors how campaign generation stages full circuits. Returns the copied config path.
    """
    dest_dir.mkdir(parents=True)
    shutil.copy(source_dir / "circuit_config.json", dest_dir)
    shutil.copy(source_dir / "node_sets.json", dest_dir)
    for nodes_file in source_dir.glob("*/nodes.h5"):
        (dest_dir / nodes_file.parent.name).mkdir()
        shutil.copy(nodes_file, dest_dir / nodes_file.parent.name)
    return dest_dir / "circuit_config.json"


def copy_circuit_without_model_template(source_dir: Path, dest_dir: Path) -> Path:
    """Copy a circuit and remove model_template, and its @library entry, from every population.

    Returns the copied config path.
    """
    shutil.copytree(source_dir, dest_dir, dirs_exist_ok=True)
    for h5_file in dest_dir.rglob("*.h5"):
        with h5py.File(h5_file, "r+") as h5:
            for population in h5.get("nodes", {}).values():
                group = population["0"]
                for parent in (group, group.get("@library", {})):
                    if "model_template" in parent:
                        del parent["model_template"]
    return dest_dir / "circuit_config.json"


def stage_circuit_with_etypes(dest_dir: Path, etypes: list[str | None] | None) -> Path:
    """Copy the nodes of the tiny circuit N_10__top_nodes_dim6 with other e-types.

    ``etypes`` gives the e-type of each of its 10 biophysical neurons, in node order, None for
    an enumerated index of -1, which names no e-type; None drops the e-type property. Returns
    the copied config path.
    """
    config_path = stage_circuit_without_edges(CIRCUIT_DIR / "N_10__top_nodes_dim6", dest_dir)
    with h5py.File(dest_dir / "S1nonbarrel_neurons" / "nodes.h5", "r+") as nodes:
        group = nodes["nodes/S1nonbarrel_neurons/0"]
        del group["etype"], group["@library/etype"]
        if etypes is not None:
            library = sorted({e for e in etypes if e is not None})
            indices = [library.index(e) if e is not None else -1 for e in etypes]
            group["@library"].create_dataset("etype", data=library, dtype=h5py.string_dtype())
            dtype = "int32" if None in etypes else "uint32"
            group.create_dataset("etype", data=indices, dtype=dtype)
    return config_path


def make_efeature_extraction_config(*protocols) -> EModelEFeatureExtractionScanConfig:
    """An e-feature extraction scan config on one placeholder recording, with ``protocols``."""
    return EModelEFeatureExtractionScanConfig(
        info=Info(campaign_name="e-features", campaign_description="From traces."),
        initialize=ExtractionInitialize(
            electrical_cell_recording=(
                ElectricalCellRecordingFromID(id_str="00000000-0000-0000-0000-000000000000"),
            )
        ),
        efeatures_by_protocol=ProtocolAndFeatureSelection(
            selection=SelectEFeaturesByProtocol(protocols=protocols)
        ),
    )


def emodel_optimisation_scan_data(**optimization_settings) -> dict:
    """A valid ``EModelOptimizationScanConfig`` JSON, scanning ``optimization_settings``."""
    ion_channel_model = {"id_str": "00000000-0000-0000-0000-000000000004"}
    return {
        "type": "EModelOptimizationScanConfig",
        "info": {"campaign_name": "c", "campaign_description": "d"},
        "initialize": {
            "emodel": "L5PC",
            "etype": {"id_str": "00000000-0000-0000-0000-000000000001"},
        },
        "target_efeatures": {"task_result": {"id_str": "00000000-0000-0000-0000-000000000002"}},
        "morphology": {"cell_morphology": {"id_str": "00000000-0000-0000-0000-000000000003"}},
        "emodel_optimisation_parameters": {
            "mechanisms": {
                "ion_channel_models": [ion_channel_model],
                "mechanism_regions": {"somatic": [{"ion_channel_model": ion_channel_model}]},
            }
        },
        "optimization_settings": optimization_settings,
    }


@contextmanager
def ignored_file_size_signal() -> Generator[None]:
    """Ignore SIGXFSZ, so that a write past RLIMIT_FSIZE fails instead of killing the process.

    Signal handlers can only be set from the main thread: use this around a request whose
    handler runs a ``failing_writes`` function in a worker thread.
    """
    previous_handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGXFSZ, previous_handler)


def failing_writes(function: Callable, max_file_size: int = 32) -> Callable:
    """Wrap a function so that its file writes fail past ``max_file_size`` bytes.

    Writes fail with EFBIG, as they would with ENOSPC on a full disk; a writer that ignores the
    error leaves a truncated file. Only the call is affected, so test output is still captured.
    Off the main thread, SIGXFSZ must already be ignored (see ``ignored_file_size_signal``).
    """

    def call_with_limit(*args, **kwargs):
        previous_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_size, previous_limit[1]))
        try:
            return function(*args, **kwargs)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, previous_limit)

    def wrapper(*args, **kwargs):
        if threading.current_thread() is threading.main_thread():
            with ignored_file_size_signal():
                return call_with_limit(*args, **kwargs)
        if signal.getsignal(signal.SIGXFSZ) != signal.SIG_IGN:
            msg = "SIGXFSZ must be ignored, or the failing write kills the process"
            raise RuntimeError(msg)
        return call_with_limit(*args, **kwargs)

    return wrapper


def sdk_error(status: int | None) -> entitysdk.exception.EntitySDKError:
    """An EntitySDKError as entitysdk raises it: from the HTTP error if the database answered."""
    error = entitysdk.exception.EntitySDKError(f"HTTP error {status}")
    if status is not None:
        request = httpx2.Request("GET", "http://entitycore.test")
        error.__cause__ = HTTPStatusError(
            "error", request=request, response=HTTPResponse(status, request=request)
        )
    return error
