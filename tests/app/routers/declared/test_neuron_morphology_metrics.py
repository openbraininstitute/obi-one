import json
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import entitysdk.client
import entitysdk.exception
import httpx2
import pytest
from entitysdk.models.asset import Asset
from entitysdk.models.cell_morphology import CellMorphology
from entitysdk.types import AssetLabel
from entitysdk.utils.http import HTTPResponse, HTTPStatusError
from pydantic import TypeAdapter, ValidationError

from app.dependencies.entitysdk import get_client
from app.errors import ApiError
from app.schemas.morphology_format import MorphologyFormat
from app.services.morphology_metrics import compute_measurement_kinds

from tests.utils import DATA_DIR, TOKEN_USER_1

ROUTE = "/declared/neuron-morphology-metrics"
KINDS = [
    {
        "structural_domain": "basal_dendrite",
        "measurement_items": [{"name": "raw", "unit": "μm", "value": 2.0}],
        "pref_label": "neurite_max_radial_distance",
    },
    {
        "structural_domain": "basal_dendrite",
        "measurement_items": [{"name": "raw", "unit": "dimensionless", "value": 1.0}],
        "pref_label": "number_of_sections",
    },
]

# The metrics of cell_morphology.swc, computed with NeuroM.
SCALAR_METRICS = {
    "aspect_ratio": 0.855015167527153,
    "circularity": 0.8014460981216052,
    "length_fraction_above_soma": 0.4389878809452057,
    "max_radial_distance": 965.5757446289062,
    "number_of_neurites": 8,
    "soma_radius": 7.338999928627373,
    "soma_surface_area": 676.8363037109375,
    "total_length": 34212.05354309082,
    "total_height": 1485.8153076171875,
    "total_width": 1714.901123046875,
    "total_depth": 657.0699462890625,
    "total_area": 27127.7587890625,
    "total_volume": 2630.362720489502,
    "number_of_sections": 376.0,
}
# Number of values and their sum.
LIST_METRICS = {
    "section_lengths": (376, 34212.050672888756),
    "segment_radii": (24768, 3116.0425468608737),
    "local_bifurcation_angles": (184, 260.8925187048395),
    "remote_bifurcation_angles": (184, 251.6039217405622),
    "section_path_distances": (376, 180252.55873584747),
    "section_radial_distances": (376, 113548.89553642273),
    "section_branch_orders": (376, 2824.0),
    "section_strahler_orders": (376, 649.0),
}
SOMALESS_SWC = b"1 3 0 0 0 1 -1\n2 3 0 10 0 1 1\n3 3 0 20 0 1 2\n"


def fake_fetch(content: bytes = b"content"):
    """Write the asset under its stored path in the output directory, as entitysdk does."""

    def fetch_file(*, asset_id, output_path, **_kwargs):
        target = output_path / asset_id.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    return fetch_file


def make_sdk_client() -> MagicMock:
    """Mock client that keeps the real asset selection and writes downloaded assets to disk."""
    client = MagicMock(entitysdk.client.Client)
    client.select_assets = entitysdk.client.Client.select_assets
    client.fetch_file.side_effect = fake_fetch()
    return client


def make_asset(
    content_type, *, label=AssetLabel.morphology, asset_id=None, path="morphology"
) -> Asset:
    return Asset(
        id=asset_id,
        path=path,
        full_path=f"public/{path}",
        storage_type="aws_s3_internal",
        is_directory=False,
        content_type=content_type,
        label=label,
        size=1,
        status="created",
    )


def make_morphology(morphology_json, assets) -> CellMorphology:
    return CellMorphology.model_validate(morphology_json).model_copy(update={"assets": assets})


@pytest.fixture
def morphology_json():
    return json.loads((DATA_DIR / "cell_morphology.json").read_bytes())


@pytest.fixture
def morphology_swc():
    return (DATA_DIR / "cell_morphology.swc").read_bytes()


def test_get(client, morphology_json, morphology_swc, monkeypatch):
    morphology = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(morphology_swc)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(f"{ROUTE}/{entity_id}")
    assert response.status_code == 200
    data = response.json()
    assert data.keys() == SCALAR_METRICS.keys() | LIST_METRICS.keys()
    assert {name: data[name] for name in SCALAR_METRICS} == pytest.approx(SCALAR_METRICS)
    for name, (count, total) in LIST_METRICS.items():
        assert len(data[name]) == count, name
        assert sum(data[name]) == pytest.approx(total), name
    assert entitysdk_client_mock.get_entity.call_count == 1
    assert entitysdk_client_mock.fetch_file.call_count == 1


def test_get_with_requested_metrics(client, morphology_json, morphology_swc, monkeypatch):
    morphology = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(morphology_swc)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(
        f"{ROUTE}/{entity_id}", params={"requested_metrics": ["aspect_ratio", "circularity"]}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["aspect_ratio"] is not None
    assert data["circularity"] is not None
    assert {name for name, value in data.items() if value is not None} == {
        "aspect_ratio",
        "circularity",
    }


def test_get_unloadable_morphology_is_rejected(client, morphology_json, monkeypatch):
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(b"garbage (((")
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.get(f"{ROUTE}/{uuid.uuid4()}")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == "INVALID_REQUEST"
    message = response.json()["message"]
    assert message.startswith("Morphology could not be loaded")
    assert "morphology.swc" in message
    assert "/" not in message
    assert "\x1b" not in message


@pytest.mark.parametrize(
    ("params", "missing"),
    [
        ({}, "circularity, length_fraction_above_soma"),
        ({"requested_metrics": ["total_length", "circularity"]}, "circularity"),
        ({"requested_metrics": ["length_fraction_above_soma"]}, "length_fraction_above_soma"),
    ],
)
def test_get_soma_metrics_of_a_morphology_without_soma_are_rejected(
    client, morphology_json, monkeypatch, params, missing
):
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(SOMALESS_SWC)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.get(f"{ROUTE}/{uuid.uuid4()}", params=params)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == "INVALID_REQUEST"
    assert response.json()["message"] == f"Cannot compute {missing}: the morphology has no soma."


def test_get_circularity_of_a_morphology_without_an_area_is_rejected(
    client, morphology_json, monkeypatch
):
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = CellMorphology.model_validate(morphology_json)
    # A soma and a dendrite along z: the points project onto a single point of the xy plane.
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(
        b"1 1 0 0 0 1 -1\n2 3 0 0 10 1 1\n3 3 0 0 20 1 2\n"
    )
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.get(f"{ROUTE}/{uuid.uuid4()}")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == "INVALID_REQUEST"
    assert response.json()["message"] == (
        "Cannot compute circularity: the points of the morphology do not span an area on the xy "
        "plane."
    )


def test_get_other_metrics_of_a_morphology_without_soma(client, morphology_json, monkeypatch):
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = CellMorphology.model_validate(morphology_json)
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(SOMALESS_SWC)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.get(f"{ROUTE}/{uuid.uuid4()}", params={"requested_metrics": ["total_length"]})

    assert response.status_code == HTTPStatus.OK
    assert response.json()["total_length"] == pytest.approx(20.0)


def test_get_not_found(client, morphology_json, monkeypatch):
    morphology = make_morphology(morphology_json, [])
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    entity_id = uuid.uuid4()
    response = client.get(f"{ROUTE}/{entity_id}")
    message = "No SWC asset on morphology (expected content type: application/swc)"
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json() == {
        "message": message,
        "error_code": "INVALID_REQUEST",
        "details": None,
    }


# The three metrics endpoints, as (method, path suffix after the morphology id).
METRICS_ENDPOINTS = [
    ("GET", ""),
    ("GET", "/measurement-kinds"),
    ("POST", "/register"),
]


def sdk_error(status: int | None) -> entitysdk.exception.EntitySDKError:
    """An EntitySDKError as entitysdk raises it: from the HTTP error if the database answered."""
    error = entitysdk.exception.EntitySDKError(f"HTTP error {status}")
    if status is not None:
        request = httpx2.Request("GET", "http://entitycore.test")
        error.__cause__ = HTTPStatusError(
            "error", request=request, response=HTTPResponse(status, request=request)
        )
    return error


@pytest.mark.parametrize(("method", "suffix"), METRICS_ENDPOINTS)
def test_unknown_morphology_is_not_found(client, monkeypatch, method, suffix):
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.side_effect = sdk_error(HTTPStatus.NOT_FOUND)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)
    entity_id = uuid.uuid4()

    response = client.request(method, f"{ROUTE}/{entity_id}{suffix}")

    message = f"Cell morphology {entity_id} not found."
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json() == {
        "message": message,
        "error_code": "NOT_FOUND",
        "details": None,
    }
    entitysdk_client_mock.search_entity.assert_not_called()


@pytest.mark.parametrize(("method", "suffix"), METRICS_ENDPOINTS)
@pytest.mark.parametrize("status", [None, HTTPStatus.FORBIDDEN, HTTPStatus.INTERNAL_SERVER_ERROR])
def test_other_sdk_errors_are_kept(client, monkeypatch, method, suffix, status):
    """A failure without a response (e.g. a connection error) or with another status."""
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.side_effect = sdk_error(status)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.request(method, f"{ROUTE}/{uuid.uuid4()}{suffix}")

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["error_code"] == "DATABASE_CLIENT_ERROR"
    assert response.json()["message"] == f"HTTP error {status}"
    entitysdk_client_mock.search_entity.assert_not_called()


class _NotFoundHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"error_code": "ENTITY_NOT_FOUND", "message": "Entity not found"}'
        self.send_response(HTTPStatus.NOT_FOUND)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture
def not_found_server():
    """A database that answers 404 to every request."""
    server = HTTPServer(("127.0.0.1", 0), _NotFoundHandler)
    # A short poll interval, since shutdown waits for it (0.5 s by default).
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()


def test_unknown_morphology_is_not_found_through_the_real_client(
    client, monkeypatch, not_found_server
):
    """Pin the entitysdk contract the 404 relies on: its error is caused by the HTTP error."""
    real_client = entitysdk.client.Client(api_url=not_found_server, token_manager=TOKEN_USER_1)
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: real_client)
    entity_id = uuid.uuid4()

    response = client.get(f"{ROUTE}/{entity_id}")

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["message"] == f"Cell morphology {entity_id} not found."


def test_register_morphology_metrics_success(client, morphology_json, monkeypatch):
    entity_id = uuid.uuid4()
    measurement_id = uuid.uuid4()

    h5_asset = make_asset("application/x-hdf5", label="morphology", asset_id=uuid.uuid4())

    morphology = make_morphology(morphology_json, [h5_asset])

    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology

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
    (analysed_file,) = mock_run.call_args.args
    assert analysed_file.name == "morphology.h5"
    mock_reg.assert_called_once_with(entitysdk_client_mock, entity_id, KINDS)
    assert response.json() == {
        "measurement_entity_id": str(measurement_id),
        "measurement_kinds": KINDS,
        "status": "success",
    }


def test_register_morphology_metrics_no_h5_asset(client, morphology_json, monkeypatch):
    entity_id = uuid.uuid4()
    morphology = make_morphology(morphology_json, [])

    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.post(f"{ROUTE}/{entity_id}/register")
    assert response.status_code == HTTPStatus.BAD_REQUEST
    message = "No H5 asset on morphology (expected content type: application/x-hdf5)"
    assert response.json() == {
        "error_code": "INVALID_REQUEST",
        "message": message,
        "details": None,
    }


@pytest.mark.parametrize(("value", "expected"), [("swc", "swc"), (" H5 ", "h5"), ("Asc", "asc")])
def test_morphology_format_is_normalized(value, expected):
    assert TypeAdapter(MorphologyFormat).validate_python(value) == expected


@pytest.mark.parametrize("value", ["foo", "", None, 1])
def test_morphology_format_rejects_unsupported_values(value):
    with pytest.raises(ValidationError):
        TypeAdapter(MorphologyFormat).validate_python(value)


def test_preview_normalizes_the_morphology_format(client, morphology_json, monkeypatch):
    asset = make_asset("application/swc", label="morphology", asset_id=uuid.uuid4())
    morphology = make_morphology(morphology_json, [asset])
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)
    monkeypatch.setattr("app.services.morphology_metrics.run_morphology_analysis", lambda _: KINDS)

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


def test_compute_measurement_kinds_prefers_morphology_h5_over_spiny_h5(
    morphology_json, tmp_path, monkeypatch
):
    entity_id = uuid.uuid4()

    spiny_asset = make_asset(
        "application/x-hdf5", label=AssetLabel.morphology_with_spines, asset_id=uuid.uuid4()
    )

    h5_asset = make_asset("application/x-hdf5", label=AssetLabel.morphology, asset_id=uuid.uuid4())

    morphology = make_morphology(morphology_json, [spiny_asset, h5_asset])

    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(b"standard h5 content")

    analyzed = []

    def run_analysis(path):
        analyzed.append((Path(path), Path(path).read_bytes()))
        return KINDS[:1]

    monkeypatch.setattr("app.services.morphology_metrics.run_morphology_analysis", run_analysis)

    result = compute_measurement_kinds(
        entity_id, entitysdk_client_mock, tmp_path, morphology_format="h5"
    )

    assert result == KINDS[:1]
    entitysdk_client_mock.fetch_file.assert_called_once_with(
        entity_id=entity_id,
        entity_type=CellMorphology,
        asset_id=h5_asset,
        output_path=tmp_path / "asset",
    )
    assert analyzed == [(tmp_path / "morphology.h5", b"standard h5 content")]


def test_compute_measurement_kinds_ignores_spiny_h5_asset(morphology_json, tmp_path):
    entity_id = uuid.uuid4()

    spiny_asset = make_asset(
        "application/x-hdf5", label=AssetLabel.morphology_with_spines, asset_id=uuid.uuid4()
    )

    morphology = make_morphology(morphology_json, [spiny_asset])

    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology

    with pytest.raises(ApiError) as exc:
        compute_measurement_kinds(
            entity_id, entitysdk_client_mock, tmp_path, morphology_format="h5"
        )

    assert exc.value.http_status_code == HTTPStatus.BAD_REQUEST
    assert exc.value.message == (
        "No H5 asset on morphology (expected content type: application/x-hdf5)"
    )
    entitysdk_client_mock.fetch_file.assert_not_called()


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

    asset = make_asset(expected_content_type, label="morphology", asset_id=uuid.uuid4())

    morphology = make_morphology(morphology_json, [asset])

    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = morphology
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(b"dummy content")

    monkeypatch.setitem(
        client.app.dependency_overrides,
        get_client,
        lambda: entitysdk_client_mock,
    )

    def mock_run_analysis(path):
        assert Path(path).suffix == expected_suffix
        assert Path(path).read_bytes() == b"dummy content"
        return KINDS

    monkeypatch.setattr(
        "app.services.morphology_metrics.run_morphology_analysis", mock_run_analysis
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


@pytest.mark.parametrize(
    "asset_path", ["cell.h5", "cell.H5", "cell.hdf5", "morphology", "sub/cell.h5"]
)
def test_compute_measurement_kinds_analyses_asset_under_its_format_extension(
    morphology_json, tmp_path, monkeypatch, asset_path
):
    """The stored asset name does not have to match the format extension or be a bare name."""
    asset = make_asset("application/x-hdf5", asset_id=uuid.uuid4(), path=asset_path)
    db_client = entitysdk.client.Client(api_url="http://entitycore", token_manager=TOKEN_USER_1)
    monkeypatch.setattr(
        db_client, "get_entity", lambda **_: make_morphology(morphology_json, [asset])
    )

    def download_asset_file(*, target_path, **_kwargs):
        target_path.write_bytes(b"h5 content")
        return target_path

    monkeypatch.setattr("entitysdk.core.download_asset_file", download_asset_file)
    analyzed = []

    def run_analysis(path):
        analyzed.append((Path(path).name, Path(path).read_bytes()))
        return KINDS

    monkeypatch.setattr("app.services.morphology_metrics.run_morphology_analysis", run_analysis)

    result = compute_measurement_kinds(uuid.uuid4(), db_client, tmp_path, morphology_format="h5")

    assert result == KINDS
    assert analyzed == [("morphology.h5", b"h5 content")]


def test_preview_unanalysable_morphology_is_rejected(client, morphology_json, monkeypatch):
    asset = make_asset("application/swc", asset_id=uuid.uuid4(), path="cell.swc")
    entitysdk_client_mock = make_sdk_client()
    entitysdk_client_mock.get_entity.return_value = make_morphology(morphology_json, [asset])
    entitysdk_client_mock.fetch_file.side_effect = fake_fetch(b"garbage (((")
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: entitysdk_client_mock)

    response = client.get(f"{ROUTE}/{uuid.uuid4()}/measurement-kinds")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["message"].startswith("Morphology analysis failed")
