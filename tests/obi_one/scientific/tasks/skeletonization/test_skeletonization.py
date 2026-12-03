"""Unit tests for obi_one.scientific.tasks.skeletonization.process, registration, and config."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, create_autospec, patch
from uuid import uuid4

import h5py
import httpx
import morphio
import morphio.mut
import pytest
from entitysdk import Client, ProjectContext
from entitysdk.models.brain_region import BrainRegion
from entitysdk.models.cell_morphology_protocol import (
    DigitalReconstructionCellMorphologyProtocol,
)
from entitysdk.models.core import PlatformUser
from entitysdk.models.em_dense_reconstruction_dataset import EMDenseReconstructionDataset
from entitysdk.models.license import License
from entitysdk.models.skeletonization_config import SkeletonizationConfig
from entitysdk.models.subject import Subject
from entitysdk.models.taxonomy import Species
from entitysdk.types import (
    CellMorphologyProtocolDesign,
    Sex,
    SlicingDirectionType,
    StainingType,
)

from obi_one.core.exception import OBIONEError
from obi_one.core.info import Info
from obi_one.core.serialization_constants import (
    COORDINATE_CONFIG_FILENAME,
    SCAN_CONFIG_FILENAME,
)
from obi_one.core.single import SingleCoordinateScanParams
from obi_one.scientific.from_id.em_cell_mesh_from_id import EMCellMeshFromID
from obi_one.scientific.tasks.skeletonization.config import SkeletonizationSingleConfig
from obi_one.scientific.tasks.skeletonization.constants import LICENSE_LABEL
from obi_one.scientific.tasks.skeletonization.process import (
    _create_process_outputs,
    _run_process_executable,
)
from obi_one.scientific.tasks.skeletonization.registration import (
    register_output_resource,
)
from obi_one.scientific.tasks.skeletonization.schemas import (
    Metadata,
    ProcessParameters,
    SkeletonizationOutputs,
)
from obi_one.scientific.tasks.skeletonization.task import (
    SkeletonizationTask,
    morphology_description,
)

API_URL = "http://my-url"
PAGINATION = {"page": 1, "page_size": 1, "total_items": 1}


def _serialize(obj):
    """JSON-serializable dict from a pydantic model (by_alias for API shape)."""
    return obj.model_dump(mode="json", by_alias=True)


def _asset_json():
    return {
        "id": str(uuid4()),
        "label": "morphology",
        "path": "a.swc",
        "size": 0,
        "content_type": "application/json",
        "is_directory": False,
        "storage_type": "aws_s3_internal",
        "full_path": "/a.swc",
    }


def _derivation_handler(used: dict, generated: dict):
    """Return httpx callback that echoes derivation payload with nested entities."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            json=json.loads(request.content)
            | {"id": str(uuid4()), "used": used, "generated": generated},
        )

    return handler


@pytest.fixture
def species():
    return Species(name="Mus musculus", taxonomy_id="NCBITaxon:10090")


@pytest.fixture
def subject(species):
    return Subject(name="subject", description="", sex=Sex.male, species=species)


@pytest.fixture
def brain_region():
    return BrainRegion(
        name="my-region",
        annotation_value=1,
        acronym="region",
        parent_structure_id=uuid4(),
        hierarchy_id=uuid4(),
        color_hex_triplet="red",
    )


@pytest.fixture
def license_entity():
    return License(
        name="CC BY-NC 4.0",
        description="Attribution-NonCommercial 4.0",
        label=LICENSE_LABEL,
    )


@pytest.fixture
def platform_user():
    return PlatformUser(
        id=uuid4(),
        pref_label="Test User",
        creation_date=datetime(2025, 1, 1, tzinfo=UTC),
        update_date=datetime(2025, 1, 1, tzinfo=UTC),
    )


@pytest.fixture
def em_dataset_no_slicing():
    """EM dataset without slicing_thickness (protocol branch skipped)."""
    return EMDenseReconstructionDataset(
        id=uuid4(),
        name="test-dataset",
        description="",
        volume_resolution_x_nm=0.1,
        volume_resolution_y_nm=0.1,
        volume_resolution_z_nm=0.1,
        slicing_thickness=None,
        slicing_direction=SlicingDirectionType.coronal,
        tissue_shrinkage=0.1,
    )


@pytest.fixture
def em_dataset_with_slicing():
    """EM dataset with slicing_thickness (protocol branch used)."""
    return EMDenseReconstructionDataset(
        id=uuid4(),
        name="test-dataset",
        description="",
        volume_resolution_x_nm=0.1,
        volume_resolution_y_nm=0.1,
        volume_resolution_z_nm=0.1,
        slicing_thickness=1.0,
        slicing_direction=SlicingDirectionType.coronal,
        tissue_shrinkage=0.1,
    )


@pytest.fixture
def metadata_no_protocol(subject, brain_region, em_dataset_no_slicing):
    return Metadata(
        cell_morphology_name="test-morph",
        cell_morphology_protocol_name="Ultraliser skeletonization",
        cell_morphology_protocol_description="proto desc",
        subject=subject,
        brain_region=brain_region,
        em_dense_reconstruction_dataset=em_dataset_no_slicing,
    )


@pytest.fixture
def metadata_with_protocol(subject, brain_region, em_dataset_with_slicing):
    return Metadata(
        cell_morphology_name="test-morph",
        cell_morphology_protocol_name="Ultraliser skeletonization",
        cell_morphology_protocol_description="proto desc",
        subject=subject,
        brain_region=brain_region,
        em_dense_reconstruction_dataset=em_dataset_with_slicing,
    )


@pytest.fixture
def protocol_created(metadata_with_protocol):
    dset = metadata_with_protocol.em_dense_reconstruction_dataset
    return DigitalReconstructionCellMorphologyProtocol(
        name=metadata_with_protocol.cell_morphology_protocol_name,
        description=metadata_with_protocol.cell_morphology_protocol_description,
        protocol_design=CellMorphologyProtocolDesign.electron_microscopy,
        slicing_direction=dset.slicing_direction,
        slicing_thickness=dset.slicing_thickness,
        staining_type=StainingType.other,
        tissue_shrinkage=dset.tissue_shrinkage,
    )


@pytest.fixture
def entitysdk_client():
    return Client(
        api_url=API_URL,
        token_manager="token",  # ruff: ignore[hardcoded-password-func-arg]
        project_context=ProjectContext(virtual_lab_id=uuid4(), project_id=uuid4()),
    )


# --- Config fixtures ---


@pytest.fixture
def skeletonization_info():
    return Info(
        campaign_name="Skeletonization test campaign",
        campaign_description="Skeletonization test description",
    )


@pytest.fixture
def single_cell_mesh_id():
    return str(uuid4())


@pytest.fixture
def skeletonization_single_config(tmp_path, skeletonization_info, single_cell_mesh_id):
    """SkeletonizationSingleConfig with a single cell mesh."""
    initialize = SkeletonizationSingleConfig.Initialize(
        cell_mesh=EMCellMeshFromID(id_str=single_cell_mesh_id),
        neuron_voxel_size=0.1,
    )
    return SkeletonizationSingleConfig(
        info=skeletonization_info,
        initialize=initialize,
        coordinate_output_root=tmp_path,
        idx=1,
        single_coordinate_scan_params=SingleCoordinateScanParams(scan_params=[]),
    )


def make_outputs(tmp_path, *, with_spines=True):
    out = tmp_path / "out"
    out.mkdir()
    for f in ("a.swc", "a.asc", "a.h5", "a_with_spines.h5"):
        (out / f).touch()
    return SkeletonizationOutputs(
        swc_morphology_file=out / "a.swc",
        asc_morphology_file=out / "a.asc",
        h5_morphology_file=out / "a.h5",
        h5_combined_morphology_file=out / "a_with_spines.h5" if with_spines else None,
    )


def _skeletonize_without_repair(
    *,
    mesh_path,
    output_path,
    neuron_voxel_size,
    segment_spines,
):
    """Keywords of an Ultraliser release that cannot repair slicing artifacts."""


def _skeletonize_with_repair(
    *,
    mesh_path,
    output_path,
    neuron_voxel_size,
    segment_spines,
    repair_slicing_artifacts=False,
):
    """Keywords of an Ultraliser release that can repair slicing artifacts."""


def _process_parameters(tmp_path, *, repair_slicing_artifacts=False):
    mesh_path = tmp_path / "mesh.obj"
    mesh_path.write_text("dummy")
    return ProcessParameters(
        mesh_path=mesh_path,
        segment_spines=True,
        neuron_voxel_size=0.1,
        repair_slicing_artifacts=repair_slicing_artifacts,
    )


def test_input_entities_resolves_single_em_cell_mesh(skeletonization_single_config):
    mesh_entity = Mock()
    db_client = Mock()
    with patch.object(EMCellMeshFromID, "entity", return_value=mesh_entity):
        entities = skeletonization_single_config.input_entities(db_client)
    assert entities == [mesh_entity]


def test_configs_without_new_options_keep_previous_behaviour(skeletonization_single_config):
    data = skeletonization_single_config.model_dump(mode="json")
    del data["initialize"]["remove_spines_from_skeleton"]
    del data["initialize"]["repair_slicing_artifacts"]

    config = SkeletonizationSingleConfig.model_validate(data)

    assert config.initialize.remove_spines_from_skeleton is True
    assert config.initialize.repair_slicing_artifacts is False


@pytest.mark.parametrize("remove_spines_from_skeleton", [True, False])
def test_create_inputs_passes_options(
    tmp_path,
    skeletonization_single_config,
    subject,
    brain_region,
    em_dataset_with_slicing,
    remove_spines_from_skeleton,
):
    initialize = skeletonization_single_config.initialize.model_copy(
        update={
            "remove_spines_from_skeleton": remove_spines_from_skeleton,
            "repair_slicing_artifacts": True,
        }
    )
    config = skeletonization_single_config.model_copy(update={"initialize": initialize})
    db_client = Mock()
    db_client.get_entity.side_effect = [
        Mock(subject=subject, brain_region=brain_region, dense_reconstruction_cell_id=123),
        em_dataset_with_slicing,
    ]
    db_client.fetch_assets.return_value.one.return_value.path = tmp_path / "mesh.glb"

    inputs = SkeletonizationTask(config=config)._create_inputs(db_client, output_dir=tmp_path)

    assert inputs.parameters.segment_spines is remove_spines_from_skeleton
    assert inputs.parameters.repair_slicing_artifacts is True
    assert inputs.metadata.dense_reconstruction_cell_id == 123


def test_execute_without_activity_registers_nothing(skeletonization_single_config):
    module = "obi_one.scientific.tasks.skeletonization.task"
    with (
        patch.object(SkeletonizationTask, "_create_inputs"),
        patch(f"{module}.run_process"),
        patch(f"{module}.register_output_resource") as register_output_resource,
    ):
        SkeletonizationTask(config=skeletonization_single_config).execute(
            db_client=Mock(), execution_activity_id=None
        )

    register_output_resource.assert_not_called()


def test_run_process_calls_ultraliser(tmp_path):
    params = _process_parameters(tmp_path)
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    ultraliser_mock = Mock(skeletonize_neuron_mesh=create_autospec(_skeletonize_without_repair))

    with patch.dict(sys.modules, {"ultraliser": ultraliser_mock}):
        _run_process_executable(params, output_dir)
    ultraliser_mock.skeletonize_neuron_mesh.assert_called_once_with(
        mesh_path=str(params.mesh_path),
        output_path=str(output_dir),
        segment_spines=True,
        neuron_voxel_size=0.1,
    )


def test_run_process_repairs_slicing_artifacts(tmp_path):
    params = _process_parameters(tmp_path, repair_slicing_artifacts=True)
    ultraliser_mock = Mock(skeletonize_neuron_mesh=create_autospec(_skeletonize_with_repair))

    with patch.dict(sys.modules, {"ultraliser": ultraliser_mock}):
        _run_process_executable(params, tmp_path)
    ultraliser_mock.skeletonize_neuron_mesh.assert_called_once_with(
        mesh_path=str(params.mesh_path),
        output_path=str(tmp_path),
        segment_spines=True,
        neuron_voxel_size=0.1,
        repair_slicing_artifacts=True,
    )


def test_run_process_refuses_repair_with_older_ultraliser(tmp_path):
    params = _process_parameters(tmp_path, repair_slicing_artifacts=True)
    ultraliser_mock = Mock(skeletonize_neuron_mesh=create_autospec(_skeletonize_without_repair))

    with (
        patch.dict(sys.modules, {"ultraliser": ultraliser_mock}),
        pytest.raises(OBIONEError, match="newer Ultraliser"),
    ):
        _run_process_executable(params, tmp_path)
    ultraliser_mock.skeletonize_neuron_mesh.assert_not_called()


def test_create_process_outputs_raises_when_no_h5(tmp_path):
    with (
        pytest.raises(OBIONEError, match="No combined morphology h5"),
    ):
        _create_process_outputs(
            mesh_path=tmp_path / "none.h5",
            output_dir=tmp_path,
            segment_spines=True,
        )


def test_create_process_outputs_raises_when_no_swc(tmp_path):
    mesh_path = tmp_path / "morph.obj"

    h5_file = tmp_path / "morph_with_spines.h5"
    h5_file.touch()

    with (
        pytest.raises(OBIONEError, match="No SWC morphology"),
    ):
        _create_process_outputs(mesh_path=mesh_path, output_dir=tmp_path, segment_spines=True)


def test_create_process_outputs_raises_when_no_morphology_h5(tmp_path):
    (tmp_path / "morph-morphology.swc").touch()

    with pytest.raises(OBIONEError, match=r"No HDF5 morphology file morph-morphology\.h5"):
        _create_process_outputs(
            mesh_path=tmp_path / "morph.obj", output_dir=tmp_path, segment_spines=False
        )


@pytest.mark.parametrize("segment_spines", [True, False])
def test_create_process_outputs_success(tmp_path, segment_spines):
    out = tmp_path / "outputs"
    out.mkdir()
    swc_contents = """
1 1   0.5   0.0  0  0.5  -1
2 1   0.0   0.5  0  0.5  1
3 1  -0.5   0.0  0  0.5  1
4 1   0.0  -0.5  0  0.5  1
5 3   0.0   0.0  0  1.0   1
6 3   0.0   5.0  0  1.0   5
7 3  -5.0   5.0  0  1.5   6
8 3   6.0   5.0  0  1.5   6
9 2   0.0   0.0  0  1.0   1
10 2  0.0  -4.0  0  1.0   9
11 2  6.0  -4.0  0  2.0  10
12 2 -5.0  -4.0  0  2.0  10
"""

    mesh_path = tmp_path / "morph.obj"

    with h5py.File(out / "morph_with_spines.h5", "w") as h5:
        h5.create_group("spines")
        h5.create_dataset("edges/morph/spine_id", data=[0, 1])

    morph = morphio.mut.Morphology(morphio.Morphology(swc_contents, "swc"))
    swc_path = out / "morph-morphology.swc"
    morph.write(swc_path)
    h5_path = out / "morph-morphology.h5"
    morph.write(h5_path)

    result = _create_process_outputs(
        mesh_path=mesh_path, output_dir=out, segment_spines=segment_spines
    )

    combined_path = out / "morph_with_spines.h5"
    assert result.swc_morphology_file == swc_path
    assert result.h5_morphology_file == out / "morph-morphology.h5"
    assert result.asc_morphology_file == out / "morph-morphology.asc"
    assert result.h5_combined_morphology_file == (combined_path if segment_spines else None)
    assert len(morphio.Morphology(result.h5_morphology_file).points) == len(
        morph.as_immutable().points
    )
    assert result.asc_morphology_file.exists()
    assert combined_path.exists() == segment_spines


def test_register_output_resource_creates_protocol_when_missing(
    tmp_path,
    httpx_mock,
    entitysdk_client,
    license_entity,
    platform_user,
    metadata_with_protocol,
    protocol_created,
):
    morphology_id = uuid4()
    protocol_id = uuid4()
    protocol_json = _serialize(protocol_created)
    license_json = _serialize(license_entity)
    platform_user_json = _serialize(platform_user)

    httpx_mock.add_response(
        url=f"{API_URL}/license?label=CC+BY-NC+4.0&page=1",
        json={"data": [license_json], "pagination": PAGINATION},
    )
    httpx_mock.add_response(
        url=f"{API_URL}/cell-morphology-protocol?name=Ultraliser+skeletonization&order_by=%2Bcreation_date&page=1",
        method="GET",
        json={"data": [], "pagination": PAGINATION},
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(protocol_id)},
        ),
        url=f"{API_URL}/cell-morphology-protocol",
        method="POST",
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content)
            | {
                "id": str(morphology_id),
                "created_by": platform_user_json,
                "cell_morphology_protocol": protocol_json | {"id": str(protocol_id)},
            },
        ),
        url=f"{API_URL}/cell-morphology",
        method="POST",
    )
    httpx_mock.add_callback(
        _derivation_handler(
            used=_serialize(metadata_with_protocol.em_dense_reconstruction_dataset),
            generated={
                "id": str(morphology_id),
                "name": metadata_with_protocol.cell_morphology_name,
                "type": "cell_morphology",
            },
        ),
        url=f"{API_URL}/derivation",
        method="POST",
    )
    for _ in range(4):
        httpx_mock.add_response(
            url=f"{API_URL}/cell-morphology/{morphology_id}/assets",
            method="POST",
            json=_asset_json(),
        )

    outputs = make_outputs(tmp_path)
    result = register_output_resource(entitysdk_client, metadata_with_protocol, outputs, "desc")

    assert result.id == morphology_id
    assert result.created_by is not None
    assert result.name == metadata_with_protocol.cell_morphology_name


@pytest.mark.parametrize("with_spines", [True, False])
def test_register_output_resource_reuses_existing_protocol(
    tmp_path,
    httpx_mock,
    entitysdk_client,
    license_entity,
    platform_user,
    metadata_with_protocol,
    protocol_created,
    with_spines,
):
    morphology_id = uuid4()
    protocol_id = uuid4()
    license_json = _serialize(license_entity)
    platform_user_json = _serialize(platform_user)
    protocol_json = _serialize(protocol_created)

    httpx_mock.add_response(
        url=f"{API_URL}/license?label=CC+BY-NC+4.0&page=1",
        json={"data": [license_json], "pagination": PAGINATION},
    )
    httpx_mock.add_response(
        url=f"{API_URL}/cell-morphology-protocol?name=Ultraliser+skeletonization&order_by=%2Bcreation_date&page=1",
        method="GET",
        json={"data": [protocol_json], "pagination": PAGINATION},
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content)
            | {
                "id": str(morphology_id),
                "created_by": platform_user_json,
                "cell_morphology_protocol": protocol_json | {"id": str(protocol_id)},
            },
        ),
        url=f"{API_URL}/cell-morphology",
        method="POST",
    )
    httpx_mock.add_callback(
        _derivation_handler(
            used=_serialize(metadata_with_protocol.em_dense_reconstruction_dataset),
            generated={
                "id": str(morphology_id),
                "name": metadata_with_protocol.cell_morphology_name,
                "type": "cell_morphology",
            },
        ),
        url=f"{API_URL}/derivation",
        method="POST",
    )
    for _ in range(4 if with_spines else 3):
        httpx_mock.add_response(
            url=f"{API_URL}/cell-morphology/{morphology_id}/assets",
            method="POST",
            json=_asset_json(),
        )

    outputs = make_outputs(tmp_path, with_spines=with_spines)
    result = register_output_resource(entitysdk_client, metadata_with_protocol, outputs, "desc")

    assert result.id == morphology_id
    assert result.name == metadata_with_protocol.cell_morphology_name
    morphology_request = httpx_mock.get_request(url=f"{API_URL}/cell-morphology", method="POST")
    assert json.loads(morphology_request.content)["has_segmented_spines"] is with_spines


def _em_cell_mesh_json(mesh_id: str):
    return {
        "id": mesh_id,
        "name": "test-mesh",
        "description": "Test EM cell mesh.",
        "release_version": 1,
        "dense_reconstruction_cell_id": 123,
        "generation_method": "marching_cubes",
        "level_of_detail": 1,
        "mesh_type": "static",
    }


def test_create_campaign_entity_with_config_single_mesh(
    tmp_path, httpx_mock, entitysdk_client, skeletonization_single_config, single_cell_mesh_id
):
    """Fetch a single cell_mesh, register campaign and upload config."""
    campaign_id = uuid4()
    output_root = tmp_path / "scan"
    output_root.mkdir()
    (output_root / SCAN_CONFIG_FILENAME).write_text("{}")

    httpx_mock.add_response(
        url=f"{API_URL}/em-cell-mesh/{single_cell_mesh_id}",
        method="GET",
        json=_em_cell_mesh_json(single_cell_mesh_id),
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(campaign_id), "input_meshes": []},
        ),
        url=f"{API_URL}/task-config",
        method="POST",
    )
    httpx_mock.add_response(
        url=f"{API_URL}/task-config/{campaign_id}/assets",
        method="POST",
        json=_asset_json()
        | {
            "label": "task_config",
            "path": SCAN_CONFIG_FILENAME,
        },
    )

    campaign = skeletonization_single_config.create_campaign_entity_with_config(
        output_root=output_root,
        db_client=entitysdk_client,
    )

    assert campaign.id == campaign_id
    assert campaign.name == skeletonization_single_config.info.campaign_name


def test_create_campaign_generation_entity(
    tmp_path, httpx_mock, entitysdk_client, skeletonization_single_config, single_cell_mesh_id
):
    """create_campaign_generation_entity registers SkeletonizationConfigGeneration."""
    campaign_id = uuid4()
    config_id_1, config_id_2 = uuid4(), uuid4()
    output_root = tmp_path / "scan"
    output_root.mkdir()
    (output_root / SCAN_CONFIG_FILENAME).write_text("{}")

    httpx_mock.add_response(
        url=f"{API_URL}/em-cell-mesh/{single_cell_mesh_id}",
        method="GET",
        json=_em_cell_mesh_json(single_cell_mesh_id),
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(campaign_id), "input_meshes": []},
        ),
        url=f"{API_URL}/task-config",
        method="POST",
    )
    httpx_mock.add_response(
        url=f"{API_URL}/task-config/{campaign_id}/assets",
        method="POST",
        json=_asset_json()
        | {
            "label": "task_config",
            "path": SCAN_CONFIG_FILENAME,
        },
    )

    skeletonization_single_config.create_campaign_entity_with_config(
        output_root=output_root,
        db_client=entitysdk_client,
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(uuid4())},
        ),
        url=f"{API_URL}/task-activity",
        method="POST",
    )

    config_payloads = [
        {
            "id": str(config_id_1),
            "name": "skel-config-1",
            "description": "Test skeletonization config.",
            "skeletonization_campaign_id": str(campaign_id),
            "em_cell_mesh_id": single_cell_mesh_id,
            "scan_parameters": {},
        },
        {
            "id": str(config_id_2),
            "name": "skel-config-2",
            "description": "Test skeletonization config.",
            "skeletonization_campaign_id": str(campaign_id),
            "em_cell_mesh_id": single_cell_mesh_id,
            "scan_parameters": {},
        },
    ]
    skeletonization_single_config.create_campaign_generation_entity(
        generated=[SkeletonizationConfig.model_validate(c) for c in config_payloads],
        db_client=entitysdk_client,
    )

    requests = [r for r in httpx_mock.get_requests() if r.method == "POST"]
    assert any("task-activity" in str(r.url) for r in requests)


def test_create_single_entity_with_config(
    tmp_path, httpx_mock, entitysdk_client, skeletonization_single_config, single_cell_mesh_id
):
    """Register SkeletonizationConfig and uploads coordinate config."""
    campaign_id = uuid4()
    config_id = uuid4()
    output_root = tmp_path / "scan"
    output_root.mkdir()
    (output_root / SCAN_CONFIG_FILENAME).write_text("{}")
    coord_path = tmp_path / COORDINATE_CONFIG_FILENAME
    coord_path.write_text("{}")

    httpx_mock.add_response(
        url=f"{API_URL}/em-cell-mesh/{single_cell_mesh_id}",
        method="GET",
        json=_em_cell_mesh_json(single_cell_mesh_id),
    )
    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(campaign_id)},
        ),
        url=f"{API_URL}/task-config",
        method="POST",
    )
    httpx_mock.add_response(
        url=f"{API_URL}/task-config/{campaign_id}/assets",
        method="POST",
        json=_asset_json()
        | {
            "label": "task_config",
            "path": SCAN_CONFIG_FILENAME,
            "inputs": [],
        },
    )

    campaign = skeletonization_single_config.create_campaign_entity_with_config(
        output_root=output_root,
        db_client=entitysdk_client,
    )

    httpx_mock.add_callback(
        lambda r: httpx.Response(
            status_code=200,
            json=json.loads(r.content) | {"id": str(config_id)},
        ),
        url=f"{API_URL}/task-config",
        method="POST",
    )
    httpx_mock.add_response(
        url=f"{API_URL}/task-config/{config_id}/assets",
        method="POST",
        json=_asset_json()
        | {
            "id": str(uuid4()),
            "label": "task_config",
            "path": COORDINATE_CONFIG_FILENAME,
        },
    )

    # set coordinate_output_root so upload path exists
    skeletonization_single_config.coordinate_output_root = tmp_path
    skeletonization_single_config.create_single_entity_with_config(
        campaign=campaign,
        db_client=entitysdk_client,
    )

    assert skeletonization_single_config.single_entity.id == config_id
    requests = httpx_mock.get_requests()
    asset_uploads = [r for r in requests if "/task-config/" in str(r.url) and r.method == "POST"]
    assert len(asset_uploads) >= 1


@pytest.mark.parametrize(
    ("spines_group", "spine_rows"),
    [
        (False, None),  # no groups
        (True, None),  # no edges
        (False, 2),  # no spines
        (True, "no table"),  # empty edges group
        (True, 0),  # edges table without rows
    ],
)
def test_create_process_outputs_without_spines_found(tmp_path, spines_group, spine_rows):
    morph = morphio.mut.Morphology()
    morph.soma.points = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    morph.soma.diameters = [1, 1, 1]
    morph.write(tmp_path / "morph-morphology.h5")
    (tmp_path / "morph-morphology.swc").touch()
    with h5py.File(tmp_path / "morph_with_spines.h5", "w") as h5:
        if spines_group:
            h5.create_group("spines")
        if spine_rows == "no table":
            h5.create_group("edges")
        elif spine_rows is not None:
            h5.create_dataset("edges/morph/spine_id", data=list(range(spine_rows)))

    result = _create_process_outputs(
        mesh_path=tmp_path / "morph.obj", output_dir=tmp_path, segment_spines=True
    )

    assert result.h5_combined_morphology_file is None
    assert not (tmp_path / "morph_with_spines.h5").exists()


@pytest.mark.parametrize(
    ("segment_spines", "combined_file", "description"),
    [
        (True, Path("c.h5"), "Reconstructed morphology and extracted spines of neuron 123"),
        (True, None, "Reconstructed morphology of neuron 123. No spines were found."),
        (False, None, "Reconstructed morphology of neuron 123"),
    ],
)
def test_execute_describes_morphology(
    skeletonization_single_config, segment_spines, combined_file, description
):
    module = "obi_one.scientific.tasks.skeletonization.task"
    inputs = Mock()
    inputs.parameters.segment_spines = segment_spines
    inputs.metadata.dense_reconstruction_cell_id = 123
    with (
        patch.object(SkeletonizationTask, "_create_inputs", return_value=inputs),
        patch(f"{module}.run_process") as run_process,
        patch(f"{module}.register_output_resource") as register,
        patch.object(SkeletonizationTask, "_get_execution_activity"),
        patch.object(SkeletonizationTask, "_update_execution_activity"),
    ):
        run_process.return_value.h5_combined_morphology_file = combined_file
        SkeletonizationTask(config=skeletonization_single_config).execute(
            db_client=Mock(), execution_activity_id="activity"
        )

    assert register.call_args.kwargs["description"] == description


def test_morphology_description_without_cell_id():
    assert morphology_description(None, segment_spines=False, has_spines=False) == (
        "Reconstructed morphology of a neuron"
    )
