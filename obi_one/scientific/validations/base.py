"""Entity-agnostic validation workflow and task base classes."""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from bluecellulab.validation.base import TestResult, ValidationTest
from entitysdk import Client
from entitysdk.models import TaskActivity
from pydantic import Field

from obi_one.core.base import OBIBaseModel
from obi_one.core.task import Task

logger = logging.getLogger(__name__)


class InvalidValidationContextError(ValueError):
    """Raised when a workflow context lacks required test inputs."""


class MEModelLoadError(InvalidValidationContextError):
    """Raised when the downloaded MEModel artifact itself cannot be loaded.

    Only artifact faults use this error (invalid ``celsius``/``v_init`` declarations in the
    HOC, nrnivmodl rejects the model's mechanisms, no usable morphology, NEURON/HOC fails
    building the Cell, ``check_simulator()`` rejects the configuration). Environment problems
    and bugs in our own code must not use it, because it is what causes the MEModel to be
    disqualified.
    """


class ValidationRegistrationError(RuntimeError):
    """Raised when one or more ValidationResults fail to register.

    ``register_outcomes`` logs each per-result failure and continues so that a
    single bad result does not discard the rest of the batch. This error is
    raised afterwards so the task surfaces the failure instead of completing as
    if every result had been registered.
    """


@dataclass
class WorkflowContext:
    """Context produced by workflow setup, consumed by test execution.

    This is intentionally generic — each entity-specific workflow subclass
    populates it with whatever its tests need via subclassing or the extra dict.

    Attributes:
        entity_id: The platform entity ID being validated.
        extra: Additional context specific to the entity type.
        started_at: When the run started, recorded as the start of its TaskActivity.
            Workflows set it at the beginning of setup().
    """

    entity_id: str
    extra: dict = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class ValidationWorkflow[ContextT: WorkflowContext](ABC):
    """Abstract base for entity validation workflows.

    A workflow encapsulates the full lifecycle:
    1. setup — download/prepare the entity
    2. get_tests — return the list of ValidationTests to run
    3. run — execute all tests and collect test results
    4. register — persist test results as ValidationResult entities

    The workflow is independent of the execution backend. It can be called
    from a notebook, an OBI-One Task, or any other orchestrator.
    """

    @abstractmethod
    def setup(self, entity_id: str, client: Client) -> ContextT:
        """Download and prepare the entity for validation.

        Args:
            entity_id: Platform entity ID.
            client: entitysdk Client instance.

        Returns:
            A WorkflowContext with everything tests need to run.
        """

    @abstractmethod
    def get_tests(self, context: ContextT) -> list[ValidationTest]:
        """Return the validation tests to execute.

        Args:
            context: The workflow context from setup().

        Returns:
            List of ValidationTest instances configured for this entity.
        """

    @abstractmethod
    def register(
        self,
        test_results: list[TestResult],
        context: ContextT,
        client: Client,
        *,
        overwrite_existing: bool = False,
        execution_activity: TaskActivity | None = None,
    ) -> list[Any]:
        """Register test results on the platform.

        Args:
            test_results: Results produced by run().
            context: The workflow context from setup().
            client: entitysdk Client instance.
            overwrite_existing: If True, update matching results in place; otherwise
                skip them.
            execution_activity: An activity created and updated by the caller, as
                the launched task does. When None, the workflow registers its own
                TaskActivity linking the validated entity to the results.

        Returns:
            Registered result records produced by the entity-specific workflow.
        """

    @abstractmethod
    def run(self, context: ContextT) -> list[TestResult]:
        """Execute the configured validations.

        Args:
            context: The workflow context from setup().

        Returns:
            List of TestResult results.
        """


class ValidationSingleConfig(OBIBaseModel):
    """Base configuration for any validation task execution.

    Attributes:
        entity_id: The entity ID to validate.
        output_dir: Directory for validation output (figures, artifacts).
        overwrite_existing: Whether to update an existing ValidationResult in place
            instead of skipping it.
    """

    entity_id: str = Field(description="Entity ID to validate.")
    output_dir: str = Field(
        default="./validation_output",
        description="Output directory for validation artifacts.",
    )
    overwrite_existing: bool = Field(
        default=False,
        description=("Update an existing ValidationResult in place instead of skipping it."),
    )


class ValidationTask(Task):
    """Entity-agnostic validation task.

    Subclasses only need to implement get_workflow() to return the appropriate
    ValidationWorkflow for their entity type.

    This task:
    1. Sets up the entity via the workflow
    2. Runs all configured validations
    3. Registers ValidationResult entities on the platform
    4. Updates the execution activity with generated IDs
    """

    config: ValidationSingleConfig

    def get_workflow(self) -> ValidationWorkflow[Any]:
        """Return the ValidationWorkflow instance for this task.

        Subclasses override this to provide entity-specific workflows.
        """
        msg = "Subclasses must implement get_workflow()"
        raise NotImplementedError(msg)

    def execute(
        self,
        *,
        db_client: Client = None,  # ty:ignore[invalid-parameter-default]
        entity_cache: bool = False,
        execution_activity_id: str | None = None,
    ) -> list[str]:
        """Execute the validation workflow.

        Args:
            db_client: entitysdk Client for platform interaction.
            entity_cache: Whether to use entity caching (unused here).
            execution_activity_id: Optional execution activity to update.

        Returns:
            List of registered ValidationResult entity IDs.
        """
        _ = entity_cache  # intentionally unused

        execution_activity = self._get_execution_activity(
            db_client=db_client,
            execution_activity_id=execution_activity_id,
        )

        workflow = self.get_workflow()

        logger.info("Starting validation for entity %s", self.config.entity_id)

        context = workflow.setup(
            entity_id=self.config.entity_id,
            client=db_client,
        )

        test_results = workflow.run(context)

        registered = workflow.register(
            test_results=test_results,
            context=context,
            client=db_client,
            overwrite_existing=self.config.overwrite_existing,
            execution_activity=execution_activity,
        )

        generated_ids = [r.entity_id for r in registered if r.entity_id]

        failed = [r for r in registered if r.entity_id is None]

        # Skipped results already existed and were not produced by this run.
        self._update_execution_activity(
            db_client=db_client,
            execution_activity=execution_activity,
            generated=[r.entity_id for r in registered if r.entity_id and not r.skipped],
        )

        if failed:
            failed_names = ", ".join(sorted(r.test_result.name for r in failed))
            msg = (
                f"{len(failed)} of {len(registered)} ValidationResult(s) failed to "
                f"register for entity {self.config.entity_id}: {failed_names}."
            )
            raise ValidationRegistrationError(msg)

        skipped = [r for r in registered if r.skipped]
        if skipped:
            skipped_names = ", ".join(sorted(r.test_result.name for r in skipped))
            logger.warning(
                "%d of %d ValidationResult(s) were skipped for entity %s because a "
                "result with the same name already exists: %s. Their new values were "
                "NOT stored (pass overwrite_existing=True to replace).",
                len(skipped),
                len(registered),
                self.config.entity_id,
                skipped_names,
            )

        logger.info(
            "Validation complete. Registered %d ValidationResult(s) for entity %s",
            len(generated_ids),
            self.config.entity_id,
        )

        return generated_ids
