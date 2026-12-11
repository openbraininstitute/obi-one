import logging

from entitysdk import Client
from entitysdk.models import EMDenseReconstructionDataset

from obi_one.db_sdk.registration.circuit.resolve import get_source_publications

L = logging.getLogger(__name__)


def assemble_publication_links(
    db_client: Client,
    em_dataset: EMDenseReconstructionDataset,
    lst_notices: list[str],  # ruff: ignore[unused-function-argument]
) -> dict:
    """Assemble publication links for an EM dataset.

    Returns a dict mapping DOI to {"entity": Publication, "type": PublicationType},
    compatible with register_circuit's publications parameter.
    """
    # TODO: Parse DOIs out of the lst_notices. Create publications for them.
    return get_source_publications(db_client, em_dataset.id)
