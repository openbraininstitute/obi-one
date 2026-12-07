import json
import uuid
from http import HTTPStatus
from unittest.mock import MagicMock, patch

import entitysdk.client
import entitysdk.exception
import pytest
from entitysdk.models.cell_morphology import CellMorphology
from entitysdk.types import AssetLabel
from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from app.dependencies.entitysdk import get_client
from app.schemas.morphology_metrics import MorphologyFormat
from app.services.morphology_metrics import compute_measurement_kinds

from tests.utils import DATA_DIR

ROUTE = "/declared/neuron-morphology-metrics"
KINDS = [{"pref_label": "metric1"}, {"pref_label": "metric2"}]


@pytest.fixture
def morphology_json():
    return json.loads((DATA_DIR / "cell_morphology.json").read_bytes())


@pytest.fixture
def morphology_swc():
    return (DATA_DIR / "cell_morphology.swc").read_bytes()


def test_get(client, morphology_json, morphology_swc, monkeypatch):
    morphology = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.download_content.return_value = morphology_swc
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(f"{ROUTE}/{entity_id}")
    assert response.status_code == 200
    assert entitysdk_client_mock.get_entity.call_count == 1
    assert entitysdk_client_mock.download_content.call_count == 1


def test_get_with_requested_metrics(client, morphology_json, morphology_swc, monkeypatch):
    morphology = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.download_content.return_value = morphology_swc
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(
        f"{ROUTE}/{entity_id}", params={"requested_metrics": ["aspect_ratio", "circularity"]}
    )
    assert response.status_code == 200
    data = response.json()
    assert "aspect_ratio" in data
    assert "circularity" in data


def test_get_not_found(client, morphology_json, monkeypatch):
    morphology = CellMorphology.model_validate(morphology_json)
    morphology = morphology.model_copy(update={"assets": []})
    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(f"{ROUTE}/{entity_id}")
    assert response.status_code == 500
    assert response.json() == {
        "message": "Internal error retrieving the asset.",
        "error_code": "INTERNAL_ERROR",
        "details": None,
    }


def test_get_sdk_error(client, monkeypatch):
    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    with patch("app.services.morphology_metrics.get_morphology_metrics") as mock_get:
        mock_get.side_effect = entitysdk.exception.EntitySDKError("SDK Error")
        response = client.get(f"{ROUTE}/{entity_id}")

    assert response.status_code == 500
    assert response.json()["error_code"] == "INTERNAL_ERROR"


def test_register_morphology_metrics_success(client, morphology_json, monkeypatch):
    entity_id = uuid.uuid4()
    measurement_id = uuid.uuid4()

    h5_asset = MagicMock()
    h5_asset.content_type = "application/x-hdf5"
    h5_asset.label = "morphology"
    h5_asset.id = uuid.uuid4()

    morphology = CellMorphology.model_validate(morphology_json)
    morphology = morphology.model_copy(update={"assets": [h5_asset]})

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.download_content.return_value = b"dummy h5 content"

    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    with (
        patch("app.services.morphology_metrics.run_morphology_analysis") as mock_run,
        patch("app.services.morphology_metrics.register_morphometrics") as mock_reg,
    ):
        mock_run.return_value = KINDS
        mock_registered_entity = MagicMock()
        mock_registered_entity.id = measurement_id
        mock_reg.return_value = mock_registered_entity

        response = client.post(f"{ROUTE}/{entity_id}/register")

    assert response.status_code == 200
    assert response.json() == {
        "measurement_entity_id": str(measurement_id),
        "measurement_kinds": KINDS,
        "status": "success",
    }


def test_register_morphology_metrics_no_h5_asset(client, morphology_json, monkeypatch):
    entity_id = uuid.uuid4()
    morphology = CellMorphology.model_validate(morphology_json)
    morphology = morphology.model_copy(update={"assets": []})

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.post(f"{ROUTE}/{entity_id}/register")
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json() == {
        "error_code": "GENERIC_ERROR",
        "message": "HTTP error",
        "details": "No H5 asset on morphology (expected content type: application/x-hdf5)",
    }


def test_register_morphology_metrics_asset_no_id(client, morphology_json, monkeypatch):
    entity_id = uuid.uuid4()

    h5_asset = MagicMock()
    h5_asset.content_type = "application/x-hdf5"
    h5_asset.label = "morphology"
    h5_asset.id = None

    morphology = CellMorphology.model_validate(morphology_json)
    morphology = morphology.model_copy(update={"assets": [h5_asset]})

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.post(f"{ROUTE}/{entity_id}/register")
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json() == {
        "error_code": "GENERIC_ERROR",
        "message": "HTTP error",
        "details": "Morphology asset is missing an id",
    }


@pytest.mark.parametrize(("value", "expected"), [("swc", "swc"), (" H5 ", "h5"), ("Asc", "asc")])
def test_morphology_format_is_normalized(value, expected):
    assert TypeAdapter(MorphologyFormat).validate_python(value) == expected


@pytest.mark.parametrize("value", ["foo", "", None, 1])
def test_morphology_format_rejects_unsupported_values(value):
    with pytest.raises(ValidationError):
        TypeAdapter(MorphologyFormat).validate_python(value)


def test_preview_normalizes_the_morphology_format(client, morphology_json, monkeypatch):
    asset = MagicMock()
    asset.content_type = "application/swc"
    asset.label = "morphology"
    asset.id = uuid.uuid4()
    morphology = CellMorphology.model_validate(morphology_json).model_copy(
        update={"assets": [asset]}
    )
    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)
    monkeypatch.setattr(
        "app.services.morphology_metrics._run_analysis_with_temp_file", lambda *_: KINDS
    )

    response = client.get(
        f"{ROUTE}/{uuid.uuid4()}/measurement-kinds", params={"morphology_format": " SWC "}
    )

    assert response.status_code == HTTPStatus.OK
    assert response.json()["morphology_format"] == "swc"


def test_preview_rejects_unsupported_morphology_format(client):
    response = client.get(
        f"{ROUTE}/{uuid.uuid4()}/measurement-kinds", params={"morphology_format": "foo"}
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_compute_measurement_kinds_prefers_morphology_h5_over_spiny_h5(monkeypatch):
    entity_id = uuid.uuid4()

    spiny_asset = MagicMock()
    spiny_asset.content_type = "application/x-hdf5"
    spiny_asset.label = AssetLabel.morphology_with_spines
    spiny_asset.id = uuid.uuid4()

    h5_asset = MagicMock()
    h5_asset.content_type = "application/x-hdf5"
    h5_asset.label = AssetLabel.morphology
    h5_asset.id = uuid.uuid4()

    morphology = MagicMock()
    morphology.assets = [spiny_asset, h5_asset]

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.download_content.return_value = b"standard h5 content"

    mock_run = MagicMock(return_value=KINDS[:1])
    monkeypatch.setattr(
        "app.services.morphology_metrics._run_analysis_with_temp_file",
        mock_run,
    )

    result = compute_measurement_kinds(entity_id, entitysdk_client_mock, morphology_format="h5")

    assert result == KINDS[:1]
    entitysdk_client_mock.download_content.assert_called_once_with(
        entity_id=entity_id,
        entity_type=CellMorphology,
        asset_id=h5_asset.id,
    )
    mock_run.assert_called_once_with(b"standard h5 content", ".h5")


def test_compute_measurement_kinds_ignores_spiny_h5_asset():
    entity_id = uuid.uuid4()

    spiny_asset = MagicMock()
    spiny_asset.content_type = "application/x-hdf5"
    spiny_asset.label = AssetLabel.morphology_with_spines
    spiny_asset.id = uuid.uuid4()

    morphology = MagicMock()
    morphology.assets = [spiny_asset]

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology

    with pytest.raises(HTTPException) as exc:
        compute_measurement_kinds(entity_id, entitysdk_client_mock, morphology_format="h5")

    assert exc.value.status_code == HTTPStatus.BAD_REQUEST
    assert exc.value.detail == (
        "No H5 asset on morphology (expected content type: application/x-hdf5)"
    )
    entitysdk_client_mock.download_content.assert_not_called()


@pytest.mark.parametrize(
    ("morphology_format", "expected_content_type", "expected_suffix"),
    [
        ("swc", "application/swc", ".swc"),
        ("h5", "application/x-hdf5", ".h5"),
        ("asc", "application/asc", ".asc"),
    ],
)
def test_preview_morphology_measurement_kinds_formats(
    client,
    morphology_json,
    monkeypatch,
    morphology_format,
    expected_content_type,
    expected_suffix,
):
    entity_id = uuid.uuid4()

    asset = MagicMock()
    asset.content_type = expected_content_type
    asset.label = "morphology"
    asset.id = uuid.uuid4()

    morphology = CellMorphology.model_validate(morphology_json)
    morphology = morphology.model_copy(update={"assets": [asset]})

    entitysdk_client_mock = MagicMock(entitysdk.client.Client)
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.download_content.return_value = b"dummy content"

    monkeypatch.setitem(
        client.app.dependency_overrides,
        get_client,
        lambda: entitysdk_client_mock,
    )

    def mock_run_analysis_with_temp_file(content, suffix):
        assert content == b"dummy content"
        assert suffix == expected_suffix
        return KINDS

    monkeypatch.setattr(
        "app.services.morphology_metrics._run_analysis_with_temp_file",
        mock_run_analysis_with_temp_file,
    )

    response = client.get(
        f"{ROUTE}/{entity_id}/measurement-kinds",
        params={"morphology_format": morphology_format},
    )

    assert response.status_code == 200
    assert response.json() == {
        "cell_morphology_id": str(entity_id),
        "morphology_format": morphology_format,
        "measurement_kinds": KINDS,
        "status": "success",
    }
