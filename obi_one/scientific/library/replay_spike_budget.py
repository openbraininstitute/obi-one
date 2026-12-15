"""Budget on the replay spikes generated across the blocks and simulations of one campaign."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from obi_one.core.block import Block
from obi_one.core.exception import ConfigValidationError


class ReplaySpikeBudget:
    """Running total of the replay spikes generated, failing once it would exceed a maximum."""

    def __init__(self, max_spikes: int) -> None:
        """Start an empty budget of at most ``max_spikes`` spikes."""
        self.max_spikes = max_spikes
        self.spikes = 0.0

    def charge(self, spikes: float, block: Block) -> None:
        """Add the (expected) spikes of a block, before they are generated.

        Raises:
            ConfigValidationError: If the total would exceed ``max_spikes``.
        """
        if self.spikes + spikes > self.max_spikes:
            name = block.block_name if block.has_block_name() else type(block).__name__
            msg = (
                f"Spike stimulus '{name}' would bring the replay spikes of this campaign to "
                f"{self.spikes + spikes:,.0f}, above the maximum of {self.max_spikes:,} for all "
                "its simulations together. Use fewer simulations, source neurons, or a lower rate "
                "or shorter duration."
            )
            raise ConfigValidationError(msg)
        self.spikes += spikes


ACTIVE_REPLAY_SPIKE_BUDGET: ContextVar[ReplaySpikeBudget | None] = ContextVar(
    "ACTIVE_REPLAY_SPIKE_BUDGET", default=None
)


@contextmanager
def replay_spike_budget(max_spikes: int) -> Generator[ReplaySpikeBudget]:
    """Charge the spikes generated inside the ``with`` block to a budget of ``max_spikes``."""
    budget = ReplaySpikeBudget(max_spikes)
    token = ACTIVE_REPLAY_SPIKE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        ACTIVE_REPLAY_SPIKE_BUDGET.reset(token)


def charge_replay_spikes(spikes: float, block: Block) -> None:
    """Charge spikes to the active budget. Without one (outside a campaign request), no limit."""
    budget = ACTIVE_REPLAY_SPIKE_BUDGET.get()
    if budget is not None:
        budget.charge(spikes, block)
