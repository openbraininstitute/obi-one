"""Cost estimation helpers for circuit simplification tasks."""

import tempfile
from pathlib import Path
from uuid import UUID

from entitysdk import models
from entitysdk.client import Client

from obi_one.core.deserialize import deserialize_obi_object_from_json_data
from obi_one.db_sdk import db_sdk
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.tasks.circuit_simplification.config import CircuitSimplificationSingleConfig


def load_circuit_simplification_single_config(
    *, db_client: Client, config_id: UUID
) -> CircuitSimplificationSingleConfig:
    """Load and validate a circuit-simplification single config from EntitySDK."""
    task_config = db_client.get_entity(entity_id=config_id, entity_type=models.TaskConfig)
    config_dict = db_sdk.get_task_config_asset_content(client=db_client, config=task_config)
    return CircuitSimplificationSingleConfig.model_validate(
        deserialize_obi_object_from_json_data(config_dict).model_dump()
    )


def estimate_circuit_simplification_count_from_config(
    *, db_client: Client, single_config: CircuitSimplificationSingleConfig
) -> int:
    """Estimate accounting count from an already-loaded simplification config.

    Also refuses a circuit the algorithm cannot simplify, while it is staged
    (``CircuitSimplificationScanConfig.validate_circuit``).
    """
    parent_circuit = single_config.initialize.circuit
    target_neuron_set_ref = single_config.initialize.target_neuron_set
    if target_neuron_set_ref is None:
        target_neuron_set_ref = single_config.default_neuron_set_reference

    if isinstance(parent_circuit, CircuitFromID):
        with tempfile.TemporaryDirectory() as temp_dir:
            staged_circuit = parent_circuit.stage_circuit(
                db_client=db_client,
                dest_dir=Path(temp_dir) / "sonata_circuit",
                entity_cache=False,
            )
            single_config.validate_circuit(staged_circuit)
            neuron_ids = target_neuron_set_ref.block.get_neuron_ids(circuit=staged_circuit)
    else:
        single_config.validate_circuit(parent_circuit)  # ty:ignore[invalid-argument-type]
        neuron_ids = target_neuron_set_ref.block.get_neuron_ids(
            circuit=parent_circuit  # ty:ignore[invalid-argument-type]
        )

    neuron_count = sum(len(v) for v in neuron_ids.values())
    if neuron_count == 0:
        msg = "Circuit simplification target neuron set resolved to 0 neurons."
        raise ValueError(msg)
    return neuron_count


def estimate_circuit_simplification_count(*, db_client: Client, config_id: UUID) -> int:
    """Estimate accounting count for circuit simplification.

    The estimate uses the number of neurons in the target neuron set.
    """
    single_config = load_circuit_simplification_single_config(
        db_client=db_client, config_id=config_id
    )
    return estimate_circuit_simplification_count_from_config(
        db_client=db_client, single_config=single_config
    )
