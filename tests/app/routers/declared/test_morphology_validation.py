import zipfile
from http import HTTPStatus
from io import BytesIO

import morphio
import pytest

from app.errors import ApiErrorCode

from tests.utils import DATA_DIR

ROUTE = "/declared/test-neuron-file"


def get_error_code(response_json: dict) -> str:
    if "error_code" in response_json:
        return response_json["error_code"]
    detail = response_json.get("detail")
    if isinstance(detail, dict):
        return detail["code"]
    return response_json["code"]


def get_error_detail(response_json: dict) -> str:
    if "error_code" in response_json:
        details = response_json.get("details")
        if isinstance(details, dict) and "detail" in details:
            return details["detail"]
        if isinstance(details, list) and details and "msg" in details[0]:
            return details[0]["msg"]
        return response_json["message"]
    detail = response_json.get("detail")
    if isinstance(detail, dict):
        return detail["detail"]
    return response_json["detail"]


@pytest.fixture
def morphology_swc():
    return (DATA_DIR / "minimal_morphology.swc").read_bytes()


@pytest.fixture
def morphology_asc():
    return (DATA_DIR / "minimal_morphology.asc").read_bytes()


def test_validate_neuron_file_success(client, morphology_swc):
    files = {"file": ("neuron.swc", BytesIO(morphology_swc), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(BytesIO(response.content)) as zf:
        assert sorted(zf.namelist()) == ["neuron.asc", "neuron.h5"]


def test_validate_neuron_file_names_the_files_after_the_upload(client, morphology_swc):
    files = {
        "file": ("C:\\cells\\Cell 42.SWC", BytesIO(morphology_swc), "application/octet-stream")
    }
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.OK
    with zipfile.ZipFile(BytesIO(response.content)) as zf:
        assert sorted(zf.namelist()) == ["Cell 42.asc", "Cell 42.h5"]


@pytest.mark.parametrize("extension", [".h5", ".swc"])
def test_validate_neuron_file_accepts_the_longest_name(client, extension):
    """A 255-byte name is not written to disk, where <stem>.asc would be 256 bytes."""
    stem = "a" * (255 - len(extension))
    content = (DATA_DIR / f"minimal_morphology{extension}").read_bytes()
    files = {"file": (f"{stem}{extension}", BytesIO(content), "application/octet-stream")}

    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.OK, response.json()
    with zipfile.ZipFile(BytesIO(response.content)) as zf:
        assert sorted(zf.namelist()) == sorted(
            f"{stem}{ext}" for ext in {".asc", ".h5", ".swc"} - {extension}
        )


def test_validate_neuron_file_converts_to_readable_files(client, morphology_asc, tmp_path):
    """The removed single_point_soma flag is ignored, so no unreadable .h5 is returned."""
    files = {"file": ("neuron.asc", BytesIO(morphology_asc), "application/octet-stream")}
    response = client.post(ROUTE, files=files, params={"single_point_soma": True})

    assert response.status_code == HTTPStatus.OK
    with zipfile.ZipFile(BytesIO(response.content)) as zf:
        zf.extractall(tmp_path)
        names = zf.namelist()
    assert len(names) == 2
    for name in names:
        assert len(morphio.Morphology(tmp_path / name).sections) > 0


def test_validate_neuron_file_invalid_extension(client):
    files = {"file": ("neuron.txt", BytesIO(b"data"), "text/plain")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "Invalid file extension" in get_error_detail(response.json())


def test_validate_neuron_file_missing_extension(client):
    files = {"file": ("neuron", BytesIO(b"data"), "text/plain")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "Invalid file extension" in get_error_detail(response.json())


def test_validate_neuron_file_invalid_soma_diameter(client):
    swc_content = b"1 1 0 0 0 150 -1\n"
    files = {"file": ("bad.swc", BytesIO(swc_content), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "Unrealistic soma diameter" in get_error_detail(response.json())


def test_validate_neuron_file_invalid_morphology(client):
    files = {"file": ("invalid.swc", BytesIO(b"invalid data"), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert get_error_code(response.json()) == ApiErrorCode.INVALID_REQUEST
    assert "Morphology validation failed" in get_error_detail(response.json())
    body = response.json()
    assert body["details"] == [{"type": "value_error", "loc": ["body"], "msg": body["message"]}]


@pytest.mark.parametrize(
    ("filename", "content", "message"),
    [
        (
            "MyCell.SWC",
            b"invalid data",
            "Morphology validation failed: MyCell.SWC:1:error Unable to parse this line",
        ),
        (
            "dir/MyCell.swc",
            b"1 1 0 0 0 1 -1\n2 3 0 1 0 0.5 7\n",
            (
                "Morphology validation failed: MyCell.swc:2:error Sample id: 2 refers to "
                "non-existant parent ID: 7"
            ),
        ),
        (
            # Warnings are errors here; their messages are reported, not their object reprs.
            "dir/MyCell.swc",
            b"2 3 0 1 0 0.5 -1\n3 3 0 2 0 0.5 2\n",
            (
                "Morphology validation failed: MyCell.swc:1:warning Warning: found a disconnected "
                "neurite. Neurites are not supposed to have parentId: -1 (although this is normal "
                "if this neuron has no soma); MyCell.swc:0:warning Warning: no soma found in file"
            ),
        ),
    ],
)
def test_validate_neuron_file_errors_name_the_uploaded_file(client, filename, content, message):
    files = {"file": (filename, BytesIO(content), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["message"] == message


def test_validate_neuron_file_unusable_name(client, morphology_swc):
    files = {"file": ("..swc", BytesIO(morphology_swc), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["message"] == "Invalid file name: '..swc'"


def test_validate_neuron_file_asc_format(client, morphology_asc):
    files = {"file": ("neuron.asc", BytesIO(morphology_asc), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.OK
    with zipfile.ZipFile(BytesIO(response.content)) as zf:
        assert sorted(zf.namelist()) == ["neuron.h5", "neuron.swc"]


def test_validate_neuron_file_empty_file(client):
    files = {"file": ("empty.swc", BytesIO(b""), "application/octet-stream")}
    response = client.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert "File size is 0" in get_error_detail(response.json())


def test_validate_neuron_file_os_error_is_structured_500(
    client_without_raise, morphology_swc, monkeypatch
):
    """Server-side conversion failures propagate to the catch-all structured 500."""

    def _fail(*_args, **_kwargs):
        msg = "No space left on device"
        raise OSError(msg)

    monkeypatch.setattr(
        "app.endpoints.morphology_validation.morphology_service.load_morphio_morphology",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.endpoints.morphology_validation.morphology_service.validate_soma_diameter",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.endpoints.morphology_validation.morphology_service.convert_morphology",
        _fail,
    )

    files = {"file": ("neuron.swc", BytesIO(morphology_swc), "application/octet-stream")}
    response = client_without_raise.post(ROUTE, files=files)

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    body = response.json()
    assert set(body) == {"error_code", "message", "details"}
    assert body["error_code"] == ApiErrorCode.INTERNAL_ERROR
    assert "No space left on device" in body["message"]
    assert "No space left on device" in body["details"][0]["msg"]
