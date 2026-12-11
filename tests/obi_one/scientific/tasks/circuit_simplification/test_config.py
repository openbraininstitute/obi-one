import json

import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.core.info import Info
from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.neuron_sets.id import BiophysicalPopulationIDNeuronSet
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.tasks.circuit_simplification.algorithms.models import (
    ALGORITHM_BLOCK_CLASSES,
    AdexNestAlgorithm,
    LifNestAlgorithm,
    RossertDetailedAlgorithm,
    RossertGifAlgorithm,
    SingleCompartmentAlgorithm,
)
from obi_one.scientific.tasks.circuit_simplification.config import (
    CircuitSimplificationScanConfig,
    CircuitSimplificationSingleConfig,
)
from obi_one.scientific.unions_and_references.neuron_sets import BiophysicalNeuronSetReference

from tests.utils import stage_circuit_with_etypes

# Neurons 0 and 1 get thalamic e-types, which have no simplified model in sonata-simplify.
THALAMIC_ETYPES = ["dAD_ltb", "cNAD_ltb"] + ["cADpyr"] * 8


class TestSimplificationConfig:
    """Tests for the single circuit simplification algorithm block."""

    @staticmethod
    def _config(**kwargs) -> CircuitSimplificationScanConfig:
        return CircuitSimplificationScanConfig(
            info=Info(campaign_name="test", campaign_description="test"),
            initialize=CircuitSimplificationScanConfig.Initialize(
                circuit=CircuitFromID(id_str="test-circuit-id")
            ),
            **kwargs,
        )

    def test_default_config(self):
        """The default config contains the single-compartment algorithm block."""
        config = CircuitSimplificationScanConfig.empty_config()
        assert isinstance(config.algorithm, SingleCompartmentAlgorithm)

    def test_algorithm_validation_rejects_unknown(self):
        """Unknown algorithm block discriminators are rejected."""
        with pytest.raises(ValueError, match="UnknownAlgorithm"):
            CircuitSimplificationScanConfig.model_validate(
                {"algorithm": {"type": "UnknownAlgorithm"}}
            )

    @pytest.mark.parametrize(
        "algorithm_class",
        [
            SingleCompartmentAlgorithm,
            LifNestAlgorithm,
            RossertDetailedAlgorithm,
            RossertGifAlgorithm,
        ],
    )
    def test_algorithm_validation_accepts_known(self, algorithm_class):
        """Each known algorithm block can be selected."""
        config = self._config(algorithm=algorithm_class())
        assert isinstance(config.algorithm, algorithm_class)

    @pytest.mark.parametrize(
        "algorithm",
        [
            AdexNestAlgorithm(),
            RossertDetailedAlgorithm(filter_method="impedance"),
            RossertGifAlgorithm(strict_filters=False, failure_policy="report_only"),
        ],
    )
    def test_algorithm_validation_round_trips_from_dict(self, algorithm):
        """The discriminator selects the block class when the config is read back."""
        data = self._config(algorithm=algorithm).model_dump()
        assert CircuitSimplificationScanConfig.model_validate(data).algorithm == algorithm

    def test_several_algorithms_are_rejected(self):
        """A campaign runs one algorithm, so a collection of algorithm blocks is rejected."""
        with pytest.raises(ValueError, match="algorithm"):
            self._config(algorithm=[SingleCompartmentAlgorithm(), LifNestAlgorithm()])
        with pytest.raises(ValueError, match="algorithm"):
            self._config(
                algorithm={
                    "single_compartment": SingleCompartmentAlgorithm(),
                    "lif": LifNestAlgorithm(),
                }
            )

    def test_algorithms_dictionary_is_no_longer_accepted(self):
        """The former ``algorithms`` block dictionary is not a field any more."""
        with pytest.raises(ValueError, match="algorithms"):
            self._config(algorithms={"single_compartment": SingleCompartmentAlgorithm()})

    def test_scan_config_creation(self):
        """A scan config holds the selected algorithm block."""
        config = self._config(algorithm=SingleCompartmentAlgorithm())
        assert isinstance(config.algorithm, SingleCompartmentAlgorithm)


class TestValidateCircuit:
    """Circuits with e-types the algorithm has no simplified model for are refused."""

    @staticmethod
    def _config(
        tmp_path, etypes, algorithm="single_compartment", target_ids=None, population_types=None
    ) -> CircuitSimplificationSingleConfig:
        config_path = stage_circuit_with_etypes(tmp_path / "circuit", etypes)
        if population_types:
            circuit_config = json.loads(config_path.read_text())
            for network in circuit_config["networks"]["nodes"]:
                for name, population in network["populations"].items():
                    population["type"] = population_types.get(name, population["type"])
            config_path.write_text(json.dumps(circuit_config))
        neuron_sets = {}
        target_neuron_set = None
        if target_ids is not None:
            neuron_sets["target"] = BiophysicalPopulationIDNeuronSet(
                population="S1nonbarrel_neurons",
                neuron_ids=NamedTuple(name="ids", elements=tuple(target_ids)),
            )
            target_neuron_set = BiophysicalNeuronSetReference(
                block_dict_name="neuron_sets", block_name="target"
            )
        return CircuitSimplificationSingleConfig(
            info=Info(campaign_name="test", campaign_description="test"),
            initialize=CircuitSimplificationScanConfig.Initialize(
                circuit=Circuit(name="circuit", path=str(config_path)),
                target_neuron_set=target_neuron_set,
            ),
            neuron_sets=neuron_sets,
            algorithm=ALGORITHM_BLOCK_CLASSES[algorithm](),
        )

    @pytest.mark.parametrize(
        "algorithm",
        [
            "single_compartment",
            "lif_nest",
            "adex_nest",
            "adex_brian2",
            "izhikevich_nest",
            "glif_nest",
            "gif_nest",
        ],
    )
    def test_rejects_etypes_without_simplified_model(self, tmp_path, algorithm):
        config = self._config(tmp_path, THALAMIC_ETYPES, algorithm)
        with pytest.raises(
            ConfigValidationError,
            match=f"the {algorithm} algorithm has no simplified model for: cNAD_ltb, dAD_ltb\\.",
        ):
            config.validate_circuit(config.initialize.circuit)

    def test_error_points_to_the_reduction_algorithms(self, tmp_path):
        config = self._config(tmp_path, THALAMIC_ETYPES)
        with pytest.raises(ConfigValidationError, match=r"neuron_reduce.*neat_reduction"):
            config.validate_circuit(config.initialize.circuit)

    def test_accepts_etypes_with_simplified_model(self, tmp_path):
        """The circuit's virtual populations have no e-types and are not checked."""
        config = self._config(tmp_path, ["cACint"] + ["cADpyr"] * 9)
        config.validate_circuit(config.initialize.circuit)

    @pytest.mark.parametrize("algorithm", ["neuron_reduce", "neat_reduction"])
    def test_reduction_algorithms_accept_any_etype(self, tmp_path, algorithm):
        config = self._config(tmp_path, THALAMIC_ETYPES, algorithm)
        config.validate_circuit(config.initialize.circuit)

    def test_neurons_outside_the_target_set_are_not_checked(self, tmp_path):
        """sonata-simplify looks up a model only for the neurons it simplifies."""
        config = self._config(tmp_path, THALAMIC_ETYPES, target_ids=[2, 3, 4])
        config.validate_circuit(config.initialize.circuit)

    def test_rejects_target_neurons_without_simplified_model(self, tmp_path):
        config = self._config(tmp_path, THALAMIC_ETYPES, target_ids=[1, 2, 3])
        with pytest.raises(ConfigValidationError, match=r"no simplified model for: cNAD_ltb\."):
            config.validate_circuit(config.initialize.circuit)

    def test_rejects_neurons_with_an_etype_index_of_minus_one(self, tmp_path):
        """sonata-simplify refuses them as `<unknown>`; bluepysnap reads them as NaN."""
        config = self._config(tmp_path, [None] + ["cADpyr"] * 9, "lif_nest")
        with pytest.raises(
            ConfigValidationError, match=r"no simplified model for: \(no e-type\)\."
        ):
            config.validate_circuit(config.initialize.circuit)

    def test_checks_only_biophysical_populations(self, tmp_path):
        """sonata-simplify checks `biophysical` populations only, not others without e-types."""
        config = self._config(tmp_path, ["cADpyr"] * 10, population_types={"POm": "custom_glia"})
        neuron_ids = config.target_neuron_set_reference.block.get_neuron_ids(
            config.initialize.circuit
        )
        assert neuron_ids["POm"], "the default target set should cover the retyped population"
        config.validate_circuit(config.initialize.circuit)

    def test_rejects_neurons_without_etype(self, tmp_path):
        config = self._config(tmp_path, None)
        with pytest.raises(
            ConfigValidationError, match=r"no simplified model for: \(no e-type\)\."
        ):
            config.validate_circuit(config.initialize.circuit)
