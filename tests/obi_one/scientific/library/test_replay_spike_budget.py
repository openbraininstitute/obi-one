import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.scientific.blocks.stimuli.spike.poisson import PoissonSpikeStimulus
from obi_one.scientific.library.replay_spike_budget import (
    ACTIVE_REPLAY_SPIKE_BUDGET,
    charge_replay_spikes,
    replay_spike_budget,
)


@pytest.fixture
def block():
    stim = PoissonSpikeStimulus()
    stim.set_block_name("Poisson")
    return stim


class TestReplaySpikeBudget:
    def test_charges_add_up_to_exactly_the_maximum(self, block):
        with replay_spike_budget(100) as budget:
            charge_replay_spikes(60, block)
            charge_replay_spikes(40, block)
        assert budget.spikes == 100

    def test_a_charge_over_the_maximum_raises_and_is_not_added(self, block):
        with replay_spike_budget(100) as budget:
            charge_replay_spikes(60, block)
            with pytest.raises(ConfigValidationError, match=r"'Poisson' would bring .* to 101"):
                charge_replay_spikes(41, block)
        assert budget.spikes == 60

    def test_an_unnamed_block_is_named_by_its_class(self):
        with (
            replay_spike_budget(1),
            pytest.raises(ConfigValidationError, match="'PoissonSpikeStimulus'"),
        ):
            charge_replay_spikes(2, PoissonSpikeStimulus())

    def test_no_limit_without_an_active_budget(self, block):
        charge_replay_spikes(1e12, block)

    def test_the_budget_ends_with_its_block_even_on_error(self, block):
        with pytest.raises(ConfigValidationError), replay_spike_budget(1):
            charge_replay_spikes(2, block)
        assert ACTIVE_REPLAY_SPIKE_BUDGET.get() is None
