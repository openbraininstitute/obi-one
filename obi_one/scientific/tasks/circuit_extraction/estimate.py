"""Cost estimation helpers for circuit extraction tasks."""

import json
import tempfile
from pathlib import Path
from uuid import UUID

from entitysdk import models
from entitysdk.client import Client
from entitysdk.types import AssetLabel
from pydantic import ValidationError

from obi_one.core.deserialize import deserialize_obi_object_from_json_data
from obi_one.core.exception import ConfigValidationError
from obi_one.db_sdk import db_sdk
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.tasks.circuit_extraction.config import CircuitExtractionSingleConfig


def estimate_circuit_extraction_count(*, db_client: Client, config_id: UUID) -> int:
    """Estimate accounting count for circuit extraction.

    The estimate uses the number of neurons in the extraction neuron set.
    """
    task_config = db_client.get_entity(entity_id=config_id, entity_type=models.TaskConfig)
    config_asset = db_sdk.get_entity_asset_by_label(
        client=db_client,
        config=task_config,
        asset_label=AssetLabel.task_config,
    )
    config_bytes = db_client.download_content(
        entity_id=config_id,
        entity_type=models.TaskConfig,
        asset_id=config_asset.id,
    )
    config_dict = json.loads(config_bytes.decode("utf-8"))

    try:
        single_config = CircuitExtractionSingleConfig.model_validate(
            deserialize_obi_object_from_json_data(config_dict).model_dump()
        )
    except ValidationError as e:
        # E.g. a config stored without a neuron set, which has no default
        msg = f"The circuit extraction config is invalid: {e}"
        raise ConfigValidationError(msg) from e
    neuron_set_ref = single_config.initialize.neuron_set
    parent_circuit = single_config.initialize.circuit
    if isinstance(parent_circuit, CircuitFromID):
        with tempfile.TemporaryDirectory() as temp_dir:
            # Counting neurons only reads the node files (get_neuron_ids resolves IDs over the
            # circuit's node populations). Stage just those: a circuit's edge files and
            # morphologies can dwarf the node files and exhaust the web service's small tmpfs
            # (private-project circuits are downloaded rather than symlinked), which otherwise
            # fails with "OSError: [Errno 28] No space left on device".
            staged_circuit = parent_circuit.stage_circuit(
                db_client=db_client,
                dest_dir=Path(temp_dir) / "sonata_circuit",
                entity_cache=False,
                nodes_only=True,
            )
            neuron_ids = neuron_set_ref.block.get_neuron_ids(circuit=staged_circuit)
    else:
        neuron_ids = neuron_set_ref.block.get_neuron_ids(
            circuit=parent_circuit  # ty:ignore[invalid-argument-type]
        )

    neuron_count = sum(len(v) for v in neuron_ids.values())
    if neuron_count == 0:
        msg = "Circuit extraction neuron set resolved to 0 neurons."
        raise ValueError(msg)
    return neuron_count
