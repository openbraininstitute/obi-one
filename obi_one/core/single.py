import json
import logging
from collections import OrderedDict
from importlib.metadata import version
from pathlib import Path
from typing import Any

from entitysdk.client import Client
from entitysdk.models import Entity, TaskConfig
from entitysdk.types import TaskConfigType
from pydantic import Field, SerializerFunctionWrapHandler, field_validator, model_serializer

from obi_one.core.base import OBIBaseModel
from obi_one.core.block import Block
from obi_one.core.param import SingleValueScanParam
from obi_one.core.serialization_constants import COORDINATE_CONFIG_FILENAME
from obi_one.db_sdk import db_sdk
from obi_one.scientific.mappings_and_registry.config_task_map import (
    get_task_spec_for_single_config,
)

L = logging.getLogger(__name__)


class SingleCoordinateScanParams(OBIBaseModel):
    scan_params: list[SingleValueScanParam] = Field(default_factory=list)
    nested_coordinate_subpath_str: Path = Path()

    @property
    def nested_param_name_and_value_subpath(self) -> Path:
        if len(self.scan_params):
            self.nested_coordinate_subpath_str = ""  # ty:ignore[invalid-assignment]
            for scan_param in self.scan_params:
                self.nested_coordinate_subpath_str += (  # ty:ignore[unsupported-operator]
                    f"{scan_param.location_str}={scan_param.value}/"
                )
            return Path(self.nested_coordinate_subpath_str)
        return Path(self.nested_coordinate_subpath_str)

    @property
    def nested_param_value_subpath(self) -> Path:
        if len(self.scan_params):
            self.nested_coordinate_subpath_str = ""  # ty:ignore[invalid-assignment]
            for scan_param in self.scan_params:
                self.nested_coordinate_subpath_str += f"{scan_param.value}/"  # ty:ignore[unsupported-operator]
            return Path(self.nested_coordinate_subpath_str)
        return Path(self.nested_coordinate_subpath_str)

    def display_parameters(self) -> None:
        output = ""

        if len(self.scan_params) == 0:
            L.info("No coordinate parameters.")
        else:
            for j, scan_param in enumerate(self.scan_params):
                output = output + scan_param.location_str + ": " + str(scan_param.value)
                if j < len(self.scan_params) - 1:
                    output += ", "
            L.info(output)

    def dictionary_representation(self) -> dict[str, Any]:
        """Return a dictionary representation of the scan parameters."""
        d = {}
        for scan_param in self.scan_params:
            d[scan_param.location_str] = scan_param.value
        return d

    @property
    def scan_multi_dim_index(self) -> dict[str, int]:
        """Dictionary with the multi-dimensional index of the scan parameters."""
        d: dict = {}
        for scan_param in self.scan_params:
            d[scan_param.location_str] = scan_param.index_in_scan_dimension
        return d


class SingleConfigMixin:
    """Mixin to enforce no lists in all Blocks and Blocks in Category dictionaries."""

    idx: int = -1
    scan_output_root: Path = Path()
    coordinate_output_root: Path = Path()
    obi_one_version: str | None = None
    _coordinate_directory_option: str = "NAME_EQUALS_VALUE"
    single_coordinate_scan_params: SingleCoordinateScanParams = None  # ty:ignore[invalid-assignment]

    _single_entity: Entity = None  # ty:ignore[invalid-assignment]

    @model_serializer(mode="wrap")
    def _without_scan_type(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave out `scan_type`: it means nothing for one coordinate, and the obi-one versions
        pinned by launch images and Bluenaas reject the key when they load a single config.
        """
        data = handler(self)
        data.pop("scan_type", None)
        return data

    @property
    def single_entity(self) -> Entity:
        return self._single_entity

    def set_single_entity(self, entity: Entity) -> None:
        """Sets the single entity attribute to the given entity."""
        self._single_entity = entity

    @property
    def single_task_config_type(self) -> TaskConfigType | None:
        task_spec = get_task_spec_for_single_config(type(self))
        return task_spec.single_task_config_type if task_spec is not None else None

    def create_single_entity_with_config(
        self,
        campaign: TaskConfig,
        db_client: Client,
    ) -> TaskConfig:
        if self.single_task_config_type is None:
            msg = (
                "single_task_config_type must be defined in the subclass "
                "for Tasks which use TaskActivity execution activities."
            )
            raise ValueError(msg)

        multiple_value_parameters_dictionary = {
            "scan_parameters": self.single_coordinate_scan_params.dictionary_representation(),
            "scan_multi_dim_index": self.single_coordinate_scan_params.scan_multi_dim_index,
        }

        single_name = (
            self.single_task_config_type.name.split("__")[0].replace("_", " ").capitalize()
        )
        self._single_entity, _ = db_sdk.register_task_config_with_asset(
            client=db_client,
            name=f"{single_name} {self.idx}",
            description=f"{single_name} {self.idx}",
            task_config_type=self.single_task_config_type,
            multiple_value_parameters_dictionary=multiple_value_parameters_dictionary,
            input_entities=self.input_entities(db_client=db_client),  # ty:ignore[unresolved-attribute]
            task_config_file_path=Path(self.coordinate_output_root, COORDINATE_CONFIG_FILENAME),
            task_config_generator_id=campaign.id,
        )

        return self._single_entity

    @field_validator("*", mode="before")
    @classmethod
    def enforce_single_type(cls, value: Any) -> Any:
        if isinstance(value, dict):  # For Block instances in 1st level dictionaries
            for dict_value in value.values():
                if isinstance(dict_value, Block):
                    block = dict_value
                    block.enforce_no_multi_param()  # Enforce no lists

        if isinstance(value, Block):  # For Block instances at the 1st level
            block = value
            value.enforce_no_multi_param()  # Enforce no lists

        return value

    def initialize_coordinate_output_root(
        self, scan_output_root: Path, coordinate_directory_option: str = "NAME_EQUALS_VALUE"
    ) -> None:
        """Initialize the output root paths for the scan and coordinate directories."""
        self.scan_output_root = scan_output_root

        self._coordinate_directory_option = coordinate_directory_option

        if self._coordinate_directory_option == "NAME_EQUALS_VALUE":
            self.coordinate_output_root = (
                self.scan_output_root
                / self.single_coordinate_scan_params.nested_param_name_and_value_subpath
            )

        elif self._coordinate_directory_option == "VALUE":
            self.coordinate_output_root = (
                self.scan_output_root
                / self.single_coordinate_scan_params.nested_param_value_subpath
            )
        elif self._coordinate_directory_option == "ZERO_INDEX":
            self.coordinate_output_root = self.scan_output_root / f"{self.idx}"
        elif self._coordinate_directory_option == "NONE":
            # Don't create any subfolder; only works w/o scan params
            if self.single_coordinate_scan_params.scan_params:
                msg = "Invalid coordinate_directory_option: NONE only valid w/o scan params."
                raise ValueError(msg)
            self.coordinate_output_root = self.scan_output_root
        else:
            msg = (
                f"Invalid coordinate_directory_option: {self._coordinate_directory_option}. "
                "Valid options are: NAME_EQUALS_VALUE, VALUE, ZERO_INDEX, NONE."
            )
            raise ValueError(msg)

        # Create the coordinate_output_root directory
        Path.mkdir(self.coordinate_output_root, parents=True, exist_ok=True)

    def serialize(self, output_path: Path) -> None:
        """Serialize the object to a JSON file."""
        # Important to use model_dump_json() instead of model_dump()
        # (so Path objects are serialized as strings)
        model_dump = self.model_dump_json()  # ty:ignore[unresolved-attribute]

        # Now load it back into a dict to do some additional modifications
        model_dump = OrderedDict(json.loads(model_dump))

        model_dump["obi_one_version"] = version("obi-one")
        model_dump.move_to_end("scan_output_root", last=False)
        model_dump.move_to_end("coordinate_output_root", last=False)
        model_dump.move_to_end("idx", last=False)
        model_dump.move_to_end("type", last=False)
        model_dump.move_to_end("obi_one_version", last=False)

        with Path.open(output_path, "w") as json_file:
            json.dump(model_dump, json_file, indent=4)
