from typing import Any, ClassVar

from obi_one.core.block import Block


class SimplificationAlgorithm(Block):
    """Base class for a selectable circuit-simplification algorithm."""

    algorithm_name: ClassVar[str]

    def pipeline_kwargs(self) -> dict[str, Any]:  # ruff: ignore[no-self-use]
        """Algorithm-specific keyword arguments for ``SimplificationPipeline``."""
        return {}

    def recipe_params(self) -> dict[str, Any]:  # ruff: ignore[no-self-use]
        """Parameters of the sonata-simplify recipe target, checked by the algorithm's params model.

        Empty for algorithms without recipe parameters; the task then builds the recipe with
        ``Recipe.from_mode``.
        """
        return {}
