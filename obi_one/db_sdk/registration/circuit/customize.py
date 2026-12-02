"""Client-side circuit customization with validation delegated to the obi-one service."""

import logging
import tempfile
from pathlib import Path
from uuid import UUID

import httpx
from entitysdk import Client, models
from entitysdk.types import DerivationType

from obi_one.db_sdk.registration.circuit.remote import register_circuit_with_remote_validation
from obi_one.utils.circuit_customization.staging import stage_customized_circuit
from obi_one.utils.circuit_customization.validation import (
    check_parent_circuit,
    validate_overrides,
)

L = logging.getLogger(__name__)


def customize_circuit_with_remote_validation(  # ruff: ignore[too-many-arguments]
    client: Client,
    parent: models.Circuit | UUID,
    *,
    obi_one_client: httpx.Client,
    name: str,
    description: str = "",
    edge_overrides: list[Path] | None = None,
    emodel_overrides: list[Path] | None = None,
    emodel_population_map: dict[str, str] | None = None,
    mechanism_overrides: list[Path] | None = None,
    node_overrides: list[Path] | None = None,
    node_sets_override: Path | None = None,
    circuit_config_override: Path | None = None,
    staging_dir: Path | None = None,
    dry_run: bool = False,
) -> tuple[models.Circuit, UUID | None]:
    """Customize a parent circuit and let the obi-one service validate the result.

    SDK counterpart of ``POST /declared/circuit/customize`` for override files above the
    2 GB per-file upload limit of the infrastructure layer. The same Layer 1 checks run
    and the parent is staged with the overrides applied in the calling process. The merged
    circuit is then registered as ``draft`` with ``register_circuit_with_remote_validation``,
    which uploads it directly to entitycore and starts the remote validation and asset
    generation.

    The parent's files are symlinked when ``client`` has a ``local_store`` that covers the
    mounted asset storage (e.g. ``LocalAssetStore(prefix="/data")`` in platform notebooks
    and the sandbox), and downloaded otherwise.

    Args:
        client: The entitycore SDK client. Its project context is forwarded to the service.
        parent: The parent circuit entity or ID. It must be ``active``.
        obi_one_client: HTTP client for the obi-one service (see
            ``register_circuit_with_remote_validation``).
        name: Name of the customized circuit.
        description: Description of the customized circuit.
        edge_overrides: Edge H5 files to replace or add.
        emodel_overrides: HOC files to add or replace.
        emodel_population_map: Maps HOC filename to population name for per-population
            placement. Files not in the map go to the component-level model directory.
        mechanism_overrides: MOD files to add or replace.
        node_overrides: Node H5 files to replace or add.
        node_sets_override: Replacement SONATA nodeset JSON file.
        circuit_config_override: Replacement circuit_config.json. When given, node and edge
            overrides may introduce populations declared in it that the parent lacks.
        staging_dir: Empty directory to stage the customized circuit in, kept afterwards
            for inspection. Defaults to a temporary directory that is removed on return.
        dry_run: If True, run the checks, stage the circuit and compute its metadata without
            registering anything or contacting the obi-one service.

    Returns:
        Tuple of the draft circuit entity and the launch-system job ID of the validation
        job. With ``dry_run`` the entity is the unregistered ``Circuit`` model and the job
        ID is ``None``.

    Raises:
        ValueError: If no override is given, ``client`` has no project context (unless
            ``dry_run``), the parent cannot be customized, or an override file fails the
            Layer 1 checks.
    """
    overrides = (
        edge_overrides,
        emodel_overrides,
        mechanism_overrides,
        node_overrides,
        node_sets_override,
        circuit_config_override,
    )
    if not any(overrides):
        msg = "At least one override file must be provided"
        raise ValueError(msg)
    # Checked up front, before the parent is possibly downloaded
    if not dry_run and client.project_context is None:
        msg = "Client must have a project context to register a circuit"
        raise ValueError(msg)

    if isinstance(parent, UUID):
        parent = client.get_entity(entity_id=parent, entity_type=models.Circuit)
    brain_region, subject = check_parent_circuit(parent)

    errors = validate_overrides(
        client,
        parent,
        edge_overrides=edge_overrides,
        emodel_overrides=emodel_overrides,
        mechanism_overrides=mechanism_overrides,
        node_overrides=node_overrides,
        node_sets_override=node_sets_override,
    )
    if errors:
        msg = "Override files failed validation:\n" + "\n".join(f"- {e}" for e in errors)
        raise ValueError(msg)

    with tempfile.TemporaryDirectory() as tmp_dir:
        merged_config = stage_customized_circuit(
            client,
            parent=parent,
            output_dir=staging_dir or Path(tmp_dir),
            edge_overrides=edge_overrides,
            emodel_overrides=emodel_overrides,
            emodel_population_map=emodel_population_map,
            mechanism_overrides=mechanism_overrides,
            node_overrides=node_overrides,
            node_sets_override=node_sets_override,
            circuit_config_override=circuit_config_override,
        )
        L.info("Customized circuit staged at %s", merged_config.parent)

        return register_circuit_with_remote_validation(
            client,
            merged_config,
            obi_one_client=obi_one_client,
            name=name,
            description=description,
            build_category=parent.build_category,
            brain_region=brain_region,
            subject=subject,
            target_simulator=parent.target_simulator,
            license=parent.license,
            parent=parent,
            derivation_type=DerivationType.circuit_customization,
            dry_run=dry_run,
        )
