"""Connectivity matrix extraction task."""

import json
import logging
from pathlib import Path
from typing import ClassVar

import bluepysnap
import entitysdk.client
from conntility.connectivity import ConnectivityMatrix

from obi_one.core.exception import OBIONEError
from obi_one.core.task import Task
from obi_one.scientific.tasks.connectivity_matrix_extraction.config import (
    ConnectivityMatrixExtractionSingleConfig,
)

L = logging.getLogger(__name__)


class ConnectivityMatrixExtractionTask(Task):
    config: ConnectivityMatrixExtractionSingleConfig

    DEFAULT_ATTRIBUTES: ClassVar[tuple[str, ...]] = (
        "x",
        "y",
        "z",
        "mtype",
        "etype",
        "layer",
        "synapse_class",
    )

    # Stored when the nodes have none of the default attributes, as in point-neuron (e.g. NEST)
    # exports: every non-virtual population has a model_template.
    FALLBACK_ATTRIBUTES: ClassVar[tuple[str, ...]] = ("model_template",)

    OUTPUT_MATRIX: ClassVar[str] = "connectivity_matrix.h5"
    OUTPUT_CONFIG: ClassVar[str] = "matrix_config.json"
    MATRIX_TYPE: ClassVar[str] = "single"
    MATRIX_DESCRIPTION: ClassVar[str] = "Connectivity matrix of digraph of chemical synapses"

    def _prepare_output_files(self, edge_popul: str) -> tuple[Path, Path | None]:
        """Prepare and validate output file paths based on the configuration."""
        if self.config.initialize.with_matrix_config:
            output_file = (
                Path(self.config.coordinate_output_root)
                / edge_popul
                / self.MATRIX_TYPE
                / self.OUTPUT_MATRIX
            )
            output_file.parent.mkdir(parents=True, exist_ok=True)
            config_file = Path(self.config.coordinate_output_root) / self.OUTPUT_CONFIG
        else:
            output_file = Path(self.config.coordinate_output_root) / self.OUTPUT_MATRIX
            config_file = None

        # Check if files already exist
        if output_file.exists():
            msg = f"Output file '{output_file}' already exists!"
            raise ValueError(msg)
        if config_file and config_file.exists():
            msg = f"Matrix config file '{config_file}' already exists!"
            raise ValueError(msg)

        return output_file, config_file

    def _write_matrix_config(
        self, matrix_file: Path, config_file: Path | None, edge_popul: str
    ) -> None:
        """Writes a matrix config .json file pointing to the extracted matrix."""
        if config_file is None:
            return
        rel_file = matrix_file.relative_to(self.config.coordinate_output_root)
        config_dict = {
            edge_popul: {
                self.MATRIX_TYPE: {"description": self.MATRIX_DESCRIPTION, "path": str(rel_file)}
            }
        }
        with config_file.open("w", encoding="utf-8") as f:
            json.dump(config_dict, f, indent=2)

    def node_properties(self, circuit: bluepysnap.Circuit, edge_population: str) -> tuple[str, ...]:
        """The node attributes to store as the matrix's node table.

        Unless configured, the default attributes that the nodes of `edge_population` have, or
        else the fallback ones: a circuit need not have them all (e.g. point-neuron exports).

        Raises:
            ValueError: If none are configured, or the nodes have none of the defaults and
                fallbacks. conntility would then write no node table, and the matrix could not
                be read back.
        """
        attributes = self.config.initialize.node_attributes
        if attributes is None:
            edges = circuit.edges[edge_population]
            available = set(edges.source.property_names) & set(edges.target.property_names)
            attributes = tuple(a for a in self.DEFAULT_ATTRIBUTES if a in available) or tuple(
                a for a in self.FALLBACK_ATTRIBUTES if a in available
            )
            if not attributes:
                msg = (
                    f"At least one node attribute is needed: the nodes of '{edge_population}' "
                    f"have none of {self.DEFAULT_ATTRIBUTES + self.FALLBACK_ATTRIBUTES}."
                )
                raise ValueError(msg)
        if not attributes:
            msg = "At least one node attribute is needed: the matrix stores them as its node table."
            raise ValueError(msg)
        return tuple(attributes)  # ty:ignore[invalid-return-type]

    def execute(
        self,
        *,
        db_client: entitysdk.client.Client | None = None,  # ruff: ignore[unused-method-argument]
        entity_cache: bool = False,  # ruff: ignore[unused-method-argument]
        execution_activity_id: str | None = None,  # ruff: ignore[unused-method-argument]
    ) -> None:
        L.info(f"Info: Running idx {self.config.idx}")

        # Load circuit
        L.info(f"Info: Loading circuit '{self.config.initialize.circuit}'")
        c = self.config.initialize.circuit.sonata_circuit  # ty:ignore[unresolved-attribute]
        popul_names = c.edges.population_names
        if len(popul_names) == 0:
            msg = "Circuit does not have any edge populations!"
            raise ValueError(msg)
        edge_popul = self.config.initialize.edge_population
        if edge_popul is None:
            if len(popul_names) == 0:
                msg = "Circuit has no edge population to extract connectivity from!"
                raise ValueError(msg)
            if len(popul_names) > 1:
                msg = (
                    "Multiple edge populations found - please specify name of edge population"
                    " to extract connectivity from!"
                )
                raise ValueError(msg)
            edge_popul = popul_names[0]  # Selecting the only one
        elif edge_popul not in popul_names:
            msg = f"Edge population '{edge_popul}' not found in circuit!"
            raise ValueError(msg)

        # Prepare/check output file(s)
        output_file, config_file = self._prepare_output_files(edge_popul)  # ty:ignore[invalid-argument-type]

        # Extract connectivity matrix
        node_props = self.node_properties(c, edge_popul)  # ty:ignore[invalid-argument-type]
        load_cfg = {
            "loading": {
                "properties": node_props,
            }
        }
        L.info(f"Node properties to extract: {node_props}")
        L.info(f"Extracting connectivity from edge population '{edge_popul}'")
        dummy_edge_prop = next(
            filter(lambda x: "@" not in x, c.edges[edge_popul].property_names)
        )  # Select any existing edge property w/o "@"
        cmat = ConnectivityMatrix.from_bluepy(
            c,
            load_cfg,
            connectome=edge_popul,
            edge_property=dummy_edge_prop,
            agg_func=len,
            show_progress=False,  # Suppress tqdm outputs
        )
        # Note: edge_property=<any property> and agg_func=len required to obtain the number
        # of synapses per connection

        # Save to file
        cmat.to_h5(output_file)
        if output_file.exists():
            L.info(f"Connectivity matrix successfully written to '{output_file}'")
        else:
            msg = "Connectivity matrix could not be extracted!"
            raise OBIONEError(msg)

        # Write matrix config
        self._write_matrix_config(output_file, config_file, edge_popul)  # ty:ignore[invalid-argument-type]
        if config_file and config_file.exists():
            L.info(f"Matrix config successfully written to '{config_file}'")
        elif config_file and not config_file.exists():
            msg = "Matrix config could not be written!"
            raise OBIONEError(msg)
