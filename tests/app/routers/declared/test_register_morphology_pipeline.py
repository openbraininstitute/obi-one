"""Behavior tests for /declared/register-morphology-with-calculated-metrics.

Only the entitysdk calls are replaced. Upload handling, temp files, conversion and the morphometrics
run on the real minimal morphologies, so the tests do not depend on how the endpoint is implemented.
"""

import json
import tempfile
import uuid
from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock

import entitysdk.client
import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainLocation,
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    License,
    Subject,
)
from entitysdk.types import EntityLifecycleStatus

from app.dependencies.entitysdk import get_client
from app.services import morphology as morphology_service

from tests.utils import DATA_DIR

ROUTE = "/declared/register-morphology-with-calculated-metrics"
ENDPOINT = "app.endpoints.morphology_metrics_calculation"
ALL_EXTENSIONS = {".swc", ".h5", ".asc"}
SDK_CALLS_AFTER_REGISTRATION = [
    "upload_morphology_content",
    "upload_morphology_file",
    "register_morphometrics",
]


class SdkSpy:
    """Records the entitysdk-facing calls made by the endpoint."""

    def __init__(self):
        self.entity_id = uuid.uuid4()
        self.registered: list[tuple[dict, EntityLifecycleStatus]] = []  # (fields, lifecycle status)
        self.content_uploads: list[tuple[str, bytes]] = []
        self.file_uploads: list[tuple[str, int]] = []  # (file name, size)
        self.analyzed_suffixes: list[str] = []
        self.upload_dirs: set[Path] = set()
        self.morphometrics: list[list] = []
        self.db_client = MagicMock(entitysdk.client.Client)

    def register_morphology(
        self, _client, *, lifecycle_status=EntityLifecycleStatus.active, **fields
    ):
        self.registered.append((fields, lifecycle_status))
        return MagicMock(id=self.entity_id)

    def upload_morphology_content(self, _client, _entity_id, file_name, content):
        self.content_uploads.append((file_name, content))

    def upload_morphology_file(self, _client, _entity_id, file_path):
        # The file is removed after the request, so record what is needed while it exists.
        self.file_uploads.append((Path(file_path).name, Path(file_path).stat().st_size))
        self.upload_dirs.add(Path(file_path).parent)

    def register_morphometrics(self, _client, entity_id, measurements):
        self.morphometrics.append(measurements)
        return MagicMock(id=entity_id)

    @property
    def uploaded_suffixes(self) -> set[str]:
        return {Path(name).suffix for name, _ in self.file_uploads}

    @property
    def uploaded_names(self) -> set[str]:
        return {name for name, _ in self.file_uploads}


@pytest.fixture
def sdk(client, monkeypatch):
    spy = SdkSpy()
    for name in (
        "register_morphology",
        "upload_morphology_content",
        "upload_morphology_file",
        "register_morphometrics",
    ):
        monkeypatch.setattr(f"{ENDPOINT}.{name}", getattr(spy, name))
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: spy.db_client)

    real_analysis = morphology_service.run_morphology_analysis

    def analysis(path):
        spy.analyzed_suffixes.append(Path(path).suffix)
        return real_analysis(path)

    monkeypatch.setattr(f"{ENDPOINT}.run_morphology_analysis", analysis)
    return spy


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def temp_root(tmp_path, monkeypatch):
    """Make every temp file or directory of the request land in an observable directory.

    Also isolates parallel test workers, which would otherwise share the converted files in /tmp.
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def read_morphology(extension: str) -> bytes:
    return (DATA_DIR / f"minimal_morphology{extension}").read_bytes()


def post(client, filename: str, content: bytes, metadata: dict | None = None):
    return client.post(
        ROUTE,
        data={"metadata": json.dumps(metadata or {})},
        files={"file": (filename, content)},
    )


@pytest.mark.parametrize("extension", sorted(ALL_EXTENSIONS))
def test_registers_original_and_converted_files(client, sdk, temp_root, extension):
    content = read_morphology(extension)

    response = post(client, f"cell{extension}", content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json() == {
        "entity_id": str(sdk.entity_id),
        "measurement_entity_id": str(sdk.entity_id),
        "morphology_name": f"cell{extension}",
        "lifecycle_status": "active",
        "validation_error": None,
    }
    assert sdk.content_uploads == [(f"cell{extension}", content)]
    assert sdk.uploaded_suffixes == ALL_EXTENSIONS - {extension}
    assert sdk.uploaded_names == {f"cell{ext}" for ext in ALL_EXTENSIONS - {extension}}
    assert sdk.analyzed_suffixes == [".h5"]
    assert all(size > 0 for _, size in sdk.file_uploads)
    assert len(sdk.morphometrics) == 1
    assert sdk.morphometrics[0]
    assert sdk.registered[0][1] == EntityLifecycleStatus.active
    assert list(temp_root.iterdir()) == []


def test_converted_files_are_written_in_a_private_directory(client, sdk, temp_root):
    post(client, "cell.swc", read_morphology(".swc"))

    assert sdk.upload_dirs
    assert all(directory.parent == temp_root for directory in sdk.upload_dirs)


def test_extension_is_case_insensitive(client, sdk, temp_root):
    content = read_morphology(".swc")

    response = post(client, "CELL.SWC", content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert sdk.content_uploads == [("CELL.SWC", content)]
    assert sdk.uploaded_suffixes == ALL_EXTENSIONS - {".swc"}
    assert list(temp_root.iterdir()) == []


def test_name_defaults_to_the_file_name(client, sdk):
    post(client, "my_cell.swc", read_morphology(".swc"))

    payload = sdk.registered[0][0]
    assert payload["name"] == "Morphology: my_cell"
    assert not payload["description"]
    assert payload["authorized_public"] is False


def test_metadata_is_forwarded_to_the_entity(client, sdk):
    metadata = {
        "name": "Custom name",
        "description": "Custom description",
        "authorized_public": True,
        "brain_location": [1.0, 2.0, 3.0],
        "published_in": "a paper",
    }

    post(client, "cell.swc", read_morphology(".swc"), metadata)

    fields = sdk.registered[0][0]
    assert fields["name"] == "Custom name"
    assert fields["description"] == "Custom description"
    assert fields["authorized_public"] is True
    assert fields["brain_location"] == BrainLocation(x=1.0, y=2.0, z=3.0)
    assert fields["published_in"] == "a paper"


def test_referenced_entities_are_fetched_by_id(client, sdk):
    ids = {
        "cell_morphology_protocol_id": str(uuid.uuid4()),
        "subject_id": str(uuid.uuid4()),
        "brain_region_id": str(uuid.uuid4()),
        "license_id": str(uuid.uuid4()),
    }
    found = sdk.db_client.search_entity.return_value.one_or_none.return_value

    post(client, "cell.swc", read_morphology(".swc"), ids)

    searches = {
        (call.kwargs["entity_type"], call.kwargs["query"]["id"])
        for call in sdk.db_client.search_entity.call_args_list
    }
    assert searches == {
        (CellMorphologyProtocol, ids["cell_morphology_protocol_id"]),
        (Subject, ids["subject_id"]),
        (BrainRegion, ids["brain_region_id"]),
        (License, ids["license_id"]),
    }
    fields = sdk.registered[0][0]
    for name in ("cell_morphology_protocol", "subject", "brain_region", "license"):
        assert fields[name] is found


def test_unreferenced_entities_are_not_fetched(client, sdk):
    post(client, "cell.swc", read_morphology(".swc"))

    sdk.db_client.search_entity.assert_not_called()
    fields = sdk.registered[0][0]
    assert all(fields[name] is None for name in ("subject", "brain_region", "license"))


@pytest.mark.parametrize("brain_location", [[], [1.0, 2.0]])
def test_incomplete_brain_location_is_ignored(client, sdk, brain_location):
    post(client, "cell.swc", read_morphology(".swc"), {"brain_location": brain_location})

    assert sdk.registered[0][0]["brain_location"] is None


@pytest.mark.parametrize(
    ("filename", "content", "metadata", "status", "code", "detail"),
    [
        (
            "cell.txt",
            b"content",
            "{}",
            HTTPStatus.BAD_REQUEST,
            "BAD_REQUEST",
            "Invalid file extension '.txt'. Must be one of ",
        ),
        (
            "cell",
            b"content",
            "{}",
            HTTPStatus.BAD_REQUEST,
            "BAD_REQUEST",
            "Invalid file extension ''. Must be one of ",
        ),
        (
            "cell.swc",
            b"",
            "{}",
            HTTPStatus.BAD_REQUEST,
            "BAD_REQUEST",
            "Uploaded file 'cell.swc' is empty",
        ),
        (
            "cell.swc",
            b"content",
            "{not json",
            HTTPStatus.BAD_REQUEST,
            "INVALID_METADATA",
            "Invalid metadata: ",
        ),
        (
            "cell.swc",
            b"content",
            '{"authorized_public": "maybe"}',
            HTTPStatus.BAD_REQUEST,
            "INVALID_METADATA",
            "Invalid metadata: ",
        ),
    ],
)
def test_invalid_request_registers_nothing(
    client, sdk, temp_root, filename, content, metadata, status, code, detail
):
    response = client.post(ROUTE, data={"metadata": metadata}, files={"file": (filename, content)})

    assert response.status_code == status
    assert response.json()["details"]["code"] == code
    assert response.json()["details"]["detail"].startswith(detail)
    assert sdk.registered == []
    assert sdk.content_uploads == []
    assert list(temp_root.iterdir()) == []


def test_missing_filename_is_a_validation_error(client, sdk, temp_root):
    response = client.post(ROUTE, data={"metadata": "{}"}, files={"file": ("", b"content")})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_unparsable_morphology_is_rejected(client, sdk, temp_root):
    response = post(client, "cell.swc", b"this is not a morphology")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"]["code"] == "INVALID_REQUEST"
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


@pytest.mark.usefixtures("sdk")
def test_unexpected_error_is_reported_and_cleaned_up(client, temp_root, monkeypatch):
    monkeypatch.setattr(f"{ENDPOINT}.register_morphology", MagicMock(side_effect=RuntimeError("x")))

    response = post(client, "cell.swc", read_morphology(".swc"))

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["details"]["code"] == "UNEXPECTED_ERROR"
    assert list(temp_root.iterdir()) == []


class TestSdkFailureAfterRegistration:
    """Today the entity registered before a failed upload is left behind (see issue #591)."""

    @pytest.mark.usefixtures("sdk")
    @pytest.mark.parametrize("failing_call", SDK_CALLS_AFTER_REGISTRATION)
    def test_error_is_reported_and_files_are_removed(
        self, client, temp_root, monkeypatch, failing_call
    ):
        monkeypatch.setattr(
            f"{ENDPOINT}.{failing_call}", MagicMock(side_effect=EntitySDKError("x"))
        )

        response = post(client, "cell.swc", read_morphology(".swc"))

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert response.json()["error_code"] == "ENTITYSDK_API_FAILURE"
        assert list(temp_root.iterdir()) == []

    @pytest.mark.parametrize("failing_call", SDK_CALLS_AFTER_REGISTRATION)
    def test_registered_entity_is_not_deleted(self, client, sdk, monkeypatch, failing_call):
        monkeypatch.setattr(
            f"{ENDPOINT}.{failing_call}", MagicMock(side_effect=EntitySDKError("x"))
        )

        post(client, "cell.swc", read_morphology(".swc"))

        assert len(sdk.registered) == 1
        sdk.db_client.delete_entity.assert_not_called()


def test_invalid_morphology_is_kept_as_disqualified_on_opt_in(client, sdk, temp_root):
    content = b"this is not a morphology"

    response = post(client, "cell.swc", content, {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["lifecycle_status"] == "disqualified"
    assert response.json()["measurement_entity_id"] is None
    assert sdk.registered[0][1] == EntityLifecycleStatus.disqualified
    assert sdk.content_uploads == [("cell.swc", content)]
    assert sdk.file_uploads == []
    assert sdk.morphometrics == []
    assert list(temp_root.iterdir()) == []


def test_disqualified_entity_is_deleted_when_its_upload_fails(client, sdk, temp_root, monkeypatch):
    monkeypatch.setattr(
        f"{ENDPOINT}.upload_morphology_content", MagicMock(side_effect=EntitySDKError("x"))
    )

    response = post(client, "cell.swc", b"not a morphology", {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    sdk.db_client.delete_entity.assert_called_once_with(
        entity_id=sdk.entity_id, entity_type=CellMorphology
    )
    assert list(temp_root.iterdir()) == []
