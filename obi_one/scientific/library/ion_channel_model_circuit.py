from pathlib import Path
from typing import Any

import entitysdk
from entitysdk.staging.ion_channel_model import stage_sonata_from_config

from obi_one.core.exception import OBIONEError
from obi_one.scientific.library.memodel_circuit import MEModelCircuit
from obi_one.scientific.unions_and_references.ion_channel_model import (
    IonChannelModelUnion,
)

# Same cell as ion-channel-builder uses to build the models. Not exposed to the user.
ION_CHANNEL_MODEL_SOMA_DIAMETER_MICROMETERS = 12.6157


def ion_channel_model_staging_data(
    client: entitysdk.client.Client, ion_channel_models: dict[str, IonChannelModelUnion]
) -> dict[str, dict[str, Any]]:
    """Returns the data entitysdk needs to stage each ion channel model.

    Raises:
        OBIONEError: If a conductance or max permeability is set for a model that has none.
    """
    staging_data: dict[str, dict[str, Any]] = {}
    for key, block in ion_channel_models.items():
        model = block.ion_channel_model
        staging_data[key] = {"id": model.id_str}

        # entitysdk only reads the "conductance" key, also for a max permeability
        if hasattr(block, "conductance"):
            if not model.has_conductance(db_client=client):
                msg = f"Ion channel model {model.id_str} ('{key}') has no conductance to set."
                raise OBIONEError(msg)
            staging_data[key]["conductance"] = block.conductance
        elif hasattr(block, "max_permeability"):
            if not model.has_max_permeability(db_client=client):
                msg = f"Ion channel model {model.id_str} ('{key}') has no max permeability to set."
                raise OBIONEError(msg)
            staging_data[key]["conductance"] = block.max_permeability

    return staging_data


def stage_ion_channel_models(
    client: entitysdk.client.Client,
    ion_channel_models: dict[str, IonChannelModelUnion],
    output_dir: Path,
) -> Path:
    """Stage ion channel models as a single-compartment cell and return its circuit config path."""
    return stage_sonata_from_config(
        client=client,
        ion_channel_model_data=ion_channel_model_staging_data(client, ion_channel_models),
        output_dir=output_dir,
        radius=ION_CHANNEL_MODEL_SOMA_DIAMETER_MICROMETERS / 2,
    )


class CircuitFromIonChannelModels:
    id_str: str = "fake_circuit"

    def __init__(self, ion_channel_data: dict[str, IonChannelModelUnion]) -> None:
        """Initialize object."""
        self.ion_channel_data = ion_channel_data

    def stage_circuit(
        self,
        *,
        db_client: entitysdk.client.Client,
        dest_dir: Path | None = None,
        entity_cache: bool = False,
    ) -> MEModelCircuit:
        if not entity_cache and dest_dir.exists():  # ty:ignore[unresolved-attribute]
            msg = f"Circuit directory '{dest_dir}' already exists and is not empty."
            raise FileExistsError(msg)

        if (not entity_cache) | (entity_cache and not dest_dir.exists()):  # ty:ignore[unresolved-attribute]
            circuit_config_path = stage_ion_channel_models(
                client=db_client,
                ion_channel_models=self.ion_channel_data,
                output_dir=dest_dir,  # ty:ignore[invalid-argument-type]
            )
        else:
            circuit_config_path = dest_dir / "circuit_config.json"  # ty:ignore[unsupported-operator]

        return MEModelCircuit(name="single_cell", path=str(circuit_config_path))
