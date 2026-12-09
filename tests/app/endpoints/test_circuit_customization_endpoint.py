"""Unit tests for circuit_customization — endpoint flow, uploads, trigger_validation_task."""

from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import UploadFile

from app.endpoints.circuit_customization import (
    CircuitCustomizationResponse,
    _safe_upload_name,
    _save_uploads,
)
from app.endpoints.circuit_helpers import trigger_validation_task

# ---------------------------------------------------------------------------
# CircuitCustomizationResponse
# ---------------------------------------------------------------------------


class TestCircuitCustomizationResponse:
    def test_includes_optional_job_id(self):
        job_id = uuid4()
        circuit_id = uuid4()
        response = CircuitCustomizationResponse(
            circuit_id=circuit_id,
            status="draft",
            message="Validation pending.",
            job_id=job_id,
        )
        assert response.job_id == job_id
        assert response.model_dump()["job_id"] == job_id

    def test_job_id_defaults_to_none(self):
        response = CircuitCustomizationResponse(
            circuit_id=uuid4(),
            status="draft",
            message="Validation pending.",
        )
        assert response.job_id is None


class TestCustomizeCircuitEndpointJobId:
    @patch("app.endpoints.circuit_customization.trigger_validation_task")
    @patch("app.endpoints.circuit_customization._stage_and_register")
    @patch("app.endpoints.circuit_customization.validate_overrides")
    def test_returns_validation_job_id(
        self,
        mock_validate_overrides,
        mock_stage_register,
        mock_trigger,
        client,
    ):
        from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]

        from app.application import app  # ruff: ignore[import-outside-top-level]
        from app.dependencies.compute_cell import (  # ruff: ignore[import-outside-top-level]
            get_compute_cell,
        )
        from app.dependencies.entitysdk import get_client  # ruff: ignore[import-outside-top-level]

        parent_id = uuid4()
        circuit_id = uuid4()
        job_id = uuid4()

        mock_parent = MagicMock()
        mock_parent.lifecycle_status = EntityLifecycleStatus.active

        mock_db = MagicMock()
        mock_db.get_entity.return_value = mock_parent
        mock_db.project_context.project_id = uuid4()
        mock_db.project_context.virtual_lab_id = uuid4()

        mock_validate_overrides.return_value = []
        mock_registered = MagicMock()
        mock_registered.id = circuit_id
        mock_stage_register.return_value = mock_registered
        mock_trigger.return_value = job_id

        app.dependency_overrides[get_client] = lambda: mock_db
        app.dependency_overrides[get_compute_cell] = lambda: "cell_a"

        try:
            resp = client.post(
                "/declared/circuit/customize",
                data={
                    "parent_circuit_id": str(parent_id),
                    "name": "custom-circuit",
                    "description": "test",
                },
                files={"emodel_files": ("Cell.hoc", b"begintemplate Cell\nendtemplate Cell\n")},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["circuit_id"] == str(circuit_id)
            assert body["job_id"] == str(job_id)
            mock_trigger.assert_called_once()
        finally:
            app.dependency_overrides.pop(get_client, None)
            app.dependency_overrides.pop(get_compute_cell, None)

    @pytest.mark.usefixtures("_override_check_user_info")
    @patch("app.endpoints.circuit_customization._stage_and_register")
    @patch("obi_one.utils.circuit_customization.validation.get_parent_context")
    def test_unreadable_parent_returns_500(
        self,
        mock_parent_context,
        mock_stage_register,
    ):
        """The parent read failure reaches the catch-all structured 500.

        FastAPI's ServerErrorMiddleware re-raises after writing the response, so the
        TestClient must disable ``raise_server_exceptions`` to observe that body.
        """
        from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]
        from fastapi.testclient import TestClient  # ruff: ignore[import-outside-top-level]

        from app.application import app  # ruff: ignore[import-outside-top-level]
        from app.dependencies.compute_cell import (  # ruff: ignore[import-outside-top-level]
            get_compute_cell,
        )
        from app.dependencies.entitysdk import get_client  # ruff: ignore[import-outside-top-level]

        from tests.utils import (  # ruff: ignore[import-outside-top-level]
            AUTH_HEADER_USER_1,
            PROJECT_HEADERS,
        )

        parent_id = uuid4()
        mock_parent = MagicMock()
        mock_parent.lifecycle_status = EntityLifecycleStatus.active
        mock_db = MagicMock()
        mock_db.get_entity.return_value = mock_parent

        mock_parent_context.side_effect = OSError("storage unavailable")

        app.dependency_overrides[get_client] = lambda: mock_db
        app.dependency_overrides[get_compute_cell] = lambda: "cell_a"

        try:
            with TestClient(app, raise_server_exceptions=False) as test_client:
                resp = test_client.post(
                    "/declared/circuit/customize",
                    data={"parent_circuit_id": str(parent_id), "name": "custom-circuit"},
                    files={"emodel_files": ("Cell.hoc", b"begintemplate Cell\nendtemplate Cell\n")},
                    headers=AUTH_HEADER_USER_1 | PROJECT_HEADERS,
                )
            assert resp.status_code == 500, resp.text
            assert resp.json()["message"] == "storage unavailable"
            mock_parent_context.assert_called_once()
            mock_stage_register.assert_not_called()
        finally:
            app.dependency_overrides.pop(get_client, None)
            app.dependency_overrides.pop(get_compute_cell, None)


CUSTOMIZE_ROUTE = "/declared/circuit/customize"
HOC_UPLOAD = {"emodel_files": ("Cell.hoc", b"begintemplate Cell\nendtemplate Cell\n")}


@pytest.fixture
def mock_db():
    """Override the entitysdk client and compute cell with mocks for the endpoint."""
    from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]

    from app.application import app  # ruff: ignore[import-outside-top-level]
    from app.dependencies.compute_cell import (  # ruff: ignore[import-outside-top-level]
        get_compute_cell,
    )
    from app.dependencies.entitysdk import get_client  # ruff: ignore[import-outside-top-level]

    db = MagicMock()
    db.get_entity.return_value = MagicMock(lifecycle_status=EntityLifecycleStatus.active)
    app.dependency_overrides[get_client] = lambda: db
    app.dependency_overrides[get_compute_cell] = lambda: "cell_a"
    yield db
    app.dependency_overrides.pop(get_client, None)
    app.dependency_overrides.pop(get_compute_cell, None)


def _customize(client, files=HOC_UPLOAD):
    return client.post(
        CUSTOMIZE_ROUTE,
        data={"parent_circuit_id": str(uuid4()), "name": "custom-circuit"},
        files=files,
    )


class TestCustomizeCircuitEndpointErrors:
    def test_without_overrides_returns_422(self, client, mock_db):
        resp = client.post(
            CUSTOMIZE_ROUTE,
            data={"parent_circuit_id": str(uuid4()), "name": "custom-circuit"},
        )

        assert resp.status_code == 422, resp.text
        assert "At least one override" in str(resp.json()["details"])
        mock_db.get_entity.assert_not_called()

    def test_unknown_parent_returns_404(self, client, mock_db):
        from entitysdk.exception import EntitySDKError  # ruff: ignore[import-outside-top-level]

        mock_db.get_entity.side_effect = EntitySDKError("not found")

        resp = _customize(client)

        assert resp.status_code == 404, resp.text
        assert "not found" in str(resp.json()["details"])

    def test_inactive_parent_returns_409(self, client, mock_db):
        from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]

        mock_db.get_entity.return_value.lifecycle_status = EntityLifecycleStatus.draft

        resp = _customize(client)

        assert resp.status_code == 409, resp.text
        assert "active" in str(resp.json()["details"])

    def test_parent_without_brain_region_returns_422(self, client, mock_db):
        mock_db.get_entity.return_value.brain_region = None

        resp = _customize(client)

        assert resp.status_code == 422, resp.text
        assert "no brain region or subject" in str(resp.json()["details"])

    @pytest.mark.usefixtures("mock_db")
    @patch("app.endpoints.circuit_customization._stage_and_register")
    @patch("app.endpoints.circuit_customization.validate_overrides")
    def test_validation_errors_return_422_with_all_uploads_saved(
        self, mock_validate_overrides, mock_stage_register, client
    ):
        mock_validate_overrides.return_value = ["node_sets: bad expression"]
        files = [
            ("circuit_config_file", ("circuit_config.json", b"{}")),
            ("node_sets_file", ("node_sets.json", b"{}")),
            ("edges_files", ("edges.h5", b"edges")),
        ]

        resp = _customize(client, files=files)

        assert resp.status_code == 422, resp.text
        assert resp.json()["details"] == {"validation_errors": ["node_sets: bad expression"]}
        kwargs = mock_validate_overrides.call_args.kwargs
        assert kwargs["node_sets_override"].name == "node_sets.json"
        assert [p.name for p in kwargs["edge_overrides"]] == ["edges.h5"]
        mock_stage_register.assert_not_called()


# ---------------------------------------------------------------------------
# _save_uploads
# ---------------------------------------------------------------------------


class TestSaveUploads:
    @pytest.mark.parametrize("filename", [None, ""])
    def test_upload_without_filename_raises(self, filename):
        with pytest.raises(ValueError, match="must have a filename"):
            _safe_upload_name(filename)

    def test_saves_files(self, tmp_path):
        content = b"file content here"
        upload = MagicMock(spec=UploadFile)
        upload.filename = "test.hoc"
        upload.file = BytesIO(content)

        paths = _save_uploads([upload], tmp_path)
        assert len(paths) == 1
        assert paths[0] == tmp_path / "test.hoc"
        assert paths[0].read_bytes() == content

    def test_saves_multiple(self, tmp_path):
        uploads = []
        for name in ["a.mod", "b.mod", "c.mod"]:
            u = MagicMock(spec=UploadFile)
            u.filename = name
            u.file = BytesIO(b"NEURON { SUFFIX X }\n")
            uploads.append(u)

        paths = _save_uploads(uploads, tmp_path)
        assert len(paths) == 3
        assert all(p.exists() for p in paths)

    def test_strips_path_components_from_filename(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "../../etc/passwd"
        upload.file = BytesIO(b"NEURON { SUFFIX X }\n")

        paths = _save_uploads([upload], tmp_path)

        assert len(paths) == 1
        assert paths[0] == tmp_path / "passwd"
        assert paths[0].read_bytes() == b"NEURON { SUFFIX X }\n"


# ---------------------------------------------------------------------------
# _trigger_validation_task
# ---------------------------------------------------------------------------


class TestTriggerValidationTask:
    @patch("app.endpoints.circuit_helpers.settings")
    def test_success(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = "1.2.3-dev"

        ls_client = MagicMock()
        job_id = uuid4()
        response = MagicMock()
        response.is_success = True
        response.json.return_value = {"id": str(job_id)}
        ls_client.post.return_value = response

        circuit_id = uuid4()
        project_id = uuid4()
        virtual_lab_id = uuid4()

        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=circuit_id,
                project_id=project_id,
                virtual_lab_id=virtual_lab_id,
                compute_cell="cell_a",
            )
            == job_id
        )

        ls_client.post.assert_called_once()
        call_kwargs = ls_client.post.call_args[1]
        assert call_kwargs["url"] == "/job"
        job_data = call_kwargs["json"]
        assert job_data["code"]["ref"] == "tag:1.2.3"
        assert "staged_directories" not in job_data["code"]
        assert job_data["resources"]["compute_cell"] == "cell_a"
        assert f"--circuit_id {circuit_id}" in job_data["inputs"]
        assert "--force false" in job_data["inputs"]
        assert str(project_id) == job_data["project_id"]

    @patch("app.endpoints.circuit_helpers.settings")
    def test_forwards_force_true(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = "1.2.3"

        ls_client = MagicMock()
        job_id = uuid4()
        response = MagicMock()
        response.is_success = True
        response.json.return_value = {"id": str(job_id)}
        ls_client.post.return_value = response

        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=uuid4(),
                project_id=uuid4(),
                virtual_lab_id=uuid4(),
                compute_cell="cell_b",
                force=True,
            )
            == job_id
        )

        job_data = ls_client.post.call_args[1]["json"]
        assert "--force true" in job_data["inputs"]
        assert job_data["resources"]["compute_cell"] == "cell_b"

    @patch("app.endpoints.circuit_helpers.settings")
    def test_failure_logs_warning(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = None

        ls_client = MagicMock()
        response = MagicMock()
        response.is_success = False
        response.text = "server error"
        ls_client.post.return_value = response

        # Should not raise, just return None
        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=uuid4(),
                project_id=uuid4(),
                virtual_lab_id=uuid4(),
                compute_cell="cell_a",
            )
            is None
        )
        ls_client.post.assert_called_once()
        assert ls_client.post.call_args[1]["json"]["code"]["ref"] == "tag:0.0.0"
        assert "--force false" in ls_client.post.call_args[1]["json"]["inputs"]
