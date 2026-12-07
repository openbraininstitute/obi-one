from enum import StrEnum, auto
from typing import Annotated

from fastapi import Query

# re-export from obi-one so that obi_one is not
# imported everywhere
from obi_one.types import (
    ScanType as ScanType,  # ruff: ignore[useless-import-alias]
    TaskType as TaskType,  # ruff: ignore[useless-import-alias]
)

ScanTypeQuery = Annotated[
    ScanType, Query(description="How the parameters that hold several values combine.")
]


class CallBackEvent(StrEnum):
    job_on_failure = auto()
    job_on_success = auto()
    job_on_cancellation = auto()


class CallBackAction(StrEnum):
    http_request = auto()
    http_request_with_token = auto()


class ResourcesConfigType(StrEnum):
    """Resources configuration type."""

    machine = auto()
    cluster = auto()


class CodeType(StrEnum):
    """Code type."""

    python_repository = auto()
    builtin = auto()


class BuiltinScript(StrEnum):
    """Builtin script."""

    circuit_simulation = auto()
    emodel_optimisation = auto()


class MachineExecutorImageType(StrEnum):
    python_3_12_compiler = auto()
    python_3_12_inait = auto()
    python_3_12_openmpi5_neuron9_neurodamus = auto()


class MachinePlacementType(StrEnum):
    """Machine executor placement, mirroring launch-system's ExecutorPlacementType."""

    fargate = auto()
    ecs_managed_instances = auto()
    ecs_ec2 = auto()
    azure_container_apps = auto()


class IdentifierType(StrEnum):
    orcid = auto()
    ror = auto()
