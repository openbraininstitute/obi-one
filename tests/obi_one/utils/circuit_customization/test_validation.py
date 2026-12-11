"""Tests for the Layer 1 validation of circuit customization override files."""

import json
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import h5py
import numpy as np
import pytest
from entitysdk.types import EntityLifecycleStatus

from obi_one.utils.circuit_customization.validation import (
    EdgeValidationError,
    HocValidationError,
    ModValidationError,
    NodeSetsValidationError,
    NodeValidationError,
    ParentCircuitContext,
    ParentCircuitNotActiveError,
    check_parent_circuit,
    collect_parent_node_facts,
    collect_uploaded_model_templates,
    extract_mod_mechanism_names,
    get_parent_context,
    run_cross_validations,
    validate_edges,
    validate_hoc,
    validate_hoc_mechanisms,
    validate_mod,
    validate_new_mod_not_synapse,
    validate_node_sets,
    validate_nodes,
    validate_nodes_hoc_consistency,
    validate_overrides,
)

from tests.utils import CIRCUIT_DIR

TINY_CIRCUIT = CIRCUIT_DIR / "N_10__top_nodes_dim6"
VALIDATION_MODULE = "obi_one.utils.circuit_customization.validation"


# ---------------------------------------------------------------------------
# HOC validation (delegates to check_structure)
# ---------------------------------------------------------------------------


class TestValidateHoc:
    def test_valid_hoc(self, tmp_path):
        hoc = tmp_path / "cell.hoc"
        hoc.write_text("begintemplate MyCell\nproc init() {}\nendtemplate MyCell\n")
        validate_hoc([hoc])

    def test_wrong_extension(self, tmp_path):
        f = tmp_path / "cell.txt"
        f.write_text("begintemplate X\nendtemplate X\n")
        with pytest.raises(HocValidationError, match=r"expected \.hoc"):
            validate_hoc([f])

    def test_missing_begintemplate(self, tmp_path):
        hoc = tmp_path / "cell.hoc"
        hoc.write_text("proc init() {}\n")
        with pytest.raises(HocValidationError, match="begintemplate"):
            validate_hoc([hoc])

    def test_missing_endtemplate(self, tmp_path):
        hoc = tmp_path / "cell.hoc"
        hoc.write_text("begintemplate MyCell\nproc init() {}\n")
        with pytest.raises(HocValidationError, match="endtemplate"):
            validate_hoc([hoc])


# ---------------------------------------------------------------------------
# MOD validation
# ---------------------------------------------------------------------------


class TestValidateMod:
    def test_valid_mod(self, tmp_path):
        mod = tmp_path / "NaTg.mod"
        mod.write_text("NEURON {\n  SUFFIX NaTg\n}\n")
        validate_mod([mod])

    def test_wrong_extension(self, tmp_path):
        f = tmp_path / "NaTg.txt"
        f.write_text("NEURON {}\n")
        with pytest.raises(ModValidationError, match=r"expected \.mod"):
            validate_mod([f])

    def test_missing_neuron_block(self, tmp_path):
        mod = tmp_path / "bad.mod"
        mod.write_text("PROCEDURE stuff() {}\n")
        with pytest.raises(ModValidationError, match="NEURON"):
            validate_mod([mod])


# ---------------------------------------------------------------------------
# MOD mechanism extraction
# ---------------------------------------------------------------------------


class TestExtractModMechanismNames:
    def test_extracts_suffix(self, tmp_path):
        mod = tmp_path / "NaTg.mod"
        mod.write_text("NEURON {\n  SUFFIX NaTg\n}\nPROCEDURE ...\n")
        assert extract_mod_mechanism_names([mod]) == {"NaTg"}

    def test_multiple_mods(self, tmp_path):
        m1 = tmp_path / "a.mod"
        m1.write_text("NEURON {\n  SUFFIX AlphaMech\n}\n")
        m2 = tmp_path / "b.mod"
        m2.write_text("NEURON {\n  SUFFIX BetaMech\n}\n")
        assert extract_mod_mechanism_names([m1, m2]) == {"AlphaMech", "BetaMech"}

    def test_no_suffix(self, tmp_path):
        mod = tmp_path / "x.mod"
        mod.write_text("NEURON {\n  POINT_PROCESS Syn\n}\n")
        assert extract_mod_mechanism_names([mod]) == set()


# ---------------------------------------------------------------------------
# HOC ↔ MOD cross-check
# ---------------------------------------------------------------------------


class TestValidateHocMechanisms:
    def test_valid_cross_check(self, tmp_path):
        hoc = tmp_path / "cell.hoc"
        hoc.write_text("begintemplate X\n    insert NaTg\n    insert pas\nendtemplate X\n")
        mod = tmp_path / "NaTg.mod"
        mod.write_text("NEURON {\n  SUFFIX NaTg\n}\n")
        validate_hoc_mechanisms([hoc], [mod])

    def test_missing_mechanism(self, tmp_path):
        hoc = tmp_path / "cell.hoc"
        hoc.write_text("begintemplate X\n    insert UnknownMech\nendtemplate X\n")
        with pytest.raises(HocValidationError, match="UnknownMech"):
            validate_hoc_mechanisms([hoc], [])


# ---------------------------------------------------------------------------
# Edge validation
# ---------------------------------------------------------------------------


class TestValidateEdges:
    def _make_valid_edge_h5(self, path: Path, pop_name: str = "default"):
        with h5py.File(path, "w") as f:
            pop = f.create_group(f"edges/{pop_name}")
            n = 10
            pop.create_dataset("source_node_id", data=np.arange(n, dtype=np.int64))
            pop.create_dataset("target_node_id", data=np.arange(n, dtype=np.int64))
            pop.create_dataset("edge_type_id", data=np.zeros(n, dtype=np.int32))

    def test_valid_edges(self, tmp_path):
        edge = tmp_path / "edges.h5"
        self._make_valid_edge_h5(edge)
        validate_edges([edge])

    def test_not_hdf5(self, tmp_path):
        edge = tmp_path / "edges.h5"
        edge.write_text("not hdf5")
        with pytest.raises(EdgeValidationError):
            validate_edges([edge])


# ---------------------------------------------------------------------------
# Node validation
# ---------------------------------------------------------------------------


class TestValidateNodes:
    def _make_valid_node_h5(self, path: Path, pop_name: str = "default"):
        with h5py.File(path, "w") as f:
            grp = f.create_group(f"nodes/{pop_name}/0")
            n = 5
            grp.create_dataset(
                "model_template",
                data=np.array([b"hoc:MyCell"] * n),
            )
            f[f"nodes/{pop_name}"].create_dataset("node_type_id", data=np.zeros(n, dtype=np.int32))

    def test_missing_nodes_group(self, tmp_path):
        path = tmp_path / "nodes.h5"
        with h5py.File(path, "w") as f:
            f.create_group("edges")
        with pytest.raises(NodeValidationError, match="missing 'nodes' group"):
            validate_nodes([path])

    def test_population_without_node_type_id(self, tmp_path):
        path = tmp_path / "nodes.h5"
        with h5py.File(path, "w") as f:
            f.create_group("nodes/pop_a")
        with pytest.raises(NodeValidationError, match="missing 'node_type_id'"):
            validate_nodes([path])

    def test_valid_nodes(self, tmp_path):
        node = tmp_path / "nodes.h5"
        self._make_valid_node_h5(node)
        validate_nodes([node])

    def test_not_hdf5(self, tmp_path):
        node = tmp_path / "nodes.h5"
        node.write_text("not hdf5")
        with pytest.raises(NodeValidationError):
            validate_nodes([node])


# ---------------------------------------------------------------------------
# Node sets validation
# ---------------------------------------------------------------------------


class TestValidateNodeSets:
    def test_valid_node_sets(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"All": {"population": "default"}}))
        validate_node_sets(ns)

    def test_invalid_json(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text("not json {{{")
        with pytest.raises(NodeSetsValidationError, match="invalid JSON"):
            validate_node_sets(ns)

    def test_non_string_key(self, tmp_path):
        """JSON keys are always strings, so the loaded content is patched."""
        path = tmp_path / "node_sets.json"
        path.write_text("{}")
        with (
            patch(f"{VALIDATION_MODULE}.json.loads", return_value={1: {"population": "a"}}),
            pytest.raises(NodeSetsValidationError, match="keys must be strings"),
        ):
            validate_node_sets(path)

    def test_not_a_dict(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps([1, 2, 3]))
        with pytest.raises(NodeSetsValidationError, match="JSON object"):
            validate_node_sets(ns)


# ---------------------------------------------------------------------------
# Nodes ↔ HOC consistency
# ---------------------------------------------------------------------------


class TestValidateNodesHocConsistency:
    def test_unused_hoc_raises(self, tmp_path):
        """An uploaded HOC file not referenced in nodes should raise."""
        node = tmp_path / "nodes.h5"
        with h5py.File(node, "w") as f:
            grp = f.create_group("nodes/pop/0")
            grp.create_dataset("model_template", data=[b"hoc:UsedCell"])
            f["nodes/pop"].create_dataset("node_type_id", data=[0])

        hoc = tmp_path / "UnusedCell.hoc"
        hoc.write_text("begintemplate UnusedCell\nendtemplate UnusedCell\n")
        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems={"UsedCell"},
            model_template_stems={"UsedCell"},
        )
        with pytest.raises(ValueError, match="UnusedCell"):
            validate_nodes_hoc_consistency([node], [hoc], parent)

    def test_referenced_hoc_passes(self, tmp_path):
        node = tmp_path / "nodes.h5"
        with h5py.File(node, "w") as f:
            grp = f.create_group("nodes/pop/0")
            grp.create_dataset("model_template", data=[b"hoc:MyCell"])
            f["nodes/pop"].create_dataset("node_type_id", data=[0])

        hoc = tmp_path / "MyCell.hoc"
        hoc.write_text("begintemplate MyCell\nendtemplate MyCell\n")
        validate_nodes_hoc_consistency([node], [hoc])


# ---------------------------------------------------------------------------
# New synapse MOD rejection
# ---------------------------------------------------------------------------


class TestValidateNewModNotSynapse:
    """Test validate_new_mod_not_synapse: new MODs with NET_RECEIVE are rejected."""

    def test_existing_mod_with_net_receive_allowed(self, tmp_path):
        mod = tmp_path / "ExistingSyn.mod"
        mod.write_text("NEURON {\n  POINT_PROCESS ExistingSyn\n}\nNET_RECEIVE (w) {}\n")
        errors = validate_new_mod_not_synapse([mod], parent_mechanism_names={"ExistingSyn"})
        assert errors == []

    def test_new_ion_channel_allowed(self, tmp_path):
        mod = tmp_path / "NewIon.mod"
        mod.write_text("NEURON {\n  SUFFIX NewIon\n}\nPROCEDURE rates() {}\n")
        errors = validate_new_mod_not_synapse([mod], parent_mechanism_names=set())
        assert errors == []

    def test_new_synapse_rejected(self, tmp_path):
        mod = tmp_path / "NewSyn.mod"
        mod.write_text("NEURON {\n  POINT_PROCESS NewSyn\n}\nNET_RECEIVE (w) {}\n")
        errors = validate_new_mod_not_synapse([mod], parent_mechanism_names=set())
        assert len(errors) == 1
        assert "NET_RECEIVE" in errors[0]
        assert "NewSyn" in errors[0]


# ---------------------------------------------------------------------------
# collect_uploaded_model_templates — string vs enumerated storage
# ---------------------------------------------------------------------------


def _write_nodes(
    path: Path, *, templates: list[bytes] | None = None, library: bool = False
) -> Path:
    """Write a minimal SONATA nodes file, optionally with model_template values."""
    with h5py.File(path, "w") as f:
        pop = f.create_group("nodes/pop_a")
        grp = f.create_group("nodes/pop_a/0")
        n = len(templates) if templates else 1
        pop.create_dataset("node_type_id", data=np.full(n, -1, dtype=np.int32))
        grp.create_dataset("morphology", data=[b"morph"] * n)
        if templates is None:
            return path
        if library:
            values = sorted(set(templates))
            grp.create_dataset(
                "model_template",
                data=np.array([values.index(t) for t in templates], dtype=np.uint32),
            )
            grp.create_dataset("@library/model_template", data=values)
        else:
            grp.create_dataset("model_template", data=templates)
    return path


class TestCollectUploadedModelTemplates:
    def test_string_dataset(self, tmp_path):
        node = _write_nodes(tmp_path / "nodes.h5", templates=[b"hoc:CellA", b"hoc:CellB"])
        assert collect_uploaded_model_templates([node]) == {"hoc:CellA", "hoc:CellB"}

    def test_enumerated_dataset_with_library(self, tmp_path):
        node = _write_nodes(
            tmp_path / "nodes.h5",
            templates=[b"hoc:CellX", b"hoc:CellY", b"hoc:CellX"],
            library=True,
        )
        assert collect_uploaded_model_templates([node]) == {"hoc:CellX", "hoc:CellY"}

    def test_no_model_template(self, tmp_path):
        node = _write_nodes(tmp_path / "nodes.h5")
        assert collect_uploaded_model_templates([node]) == set()

    def test_unreadable_file_is_skipped(self, tmp_path):
        broken = tmp_path / "broken.h5"
        broken.write_bytes(b"not hdf5")
        good = _write_nodes(tmp_path / "nodes.h5", templates=[b"hoc:CellA"])
        assert collect_uploaded_model_templates([broken, good]) == {"hoc:CellA"}

    def test_reads_tiny_circuit_nodes(self):
        node = TINY_CIRCUIT / "S1nonbarrel_neurons" / "nodes.h5"
        templates = collect_uploaded_model_templates([node])
        assert templates
        assert all(t.startswith("hoc:") for t in templates)


# ---------------------------------------------------------------------------
# validate_node_sets — additional edge cases
# ---------------------------------------------------------------------------


class TestValidateNodeSetsExtra:
    def test_population_as_list(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"pop_set": {"population": ["pop_a", "pop_b"]}}))
        validate_node_sets(ns)  # should not raise

    def test_node_id_as_int_rejected(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"single": {"node_id": 42}}))
        with pytest.raises(NodeSetsValidationError, match="node_id"):
            validate_node_sets(ns)

    def test_node_id_as_list(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"multi": {"node_id": [1, 2, 3]}}))
        validate_node_sets(ns)  # should not raise

    def test_bool_attribute_filter_allowed(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"exc": {"synapse_class": True}}))
        validate_node_sets(ns)  # should not raise

    def test_operator_values_allowed(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"regex_set": {"$regex": "L[23].*"}}))
        validate_node_sets(ns)  # should not raise

    def test_invalid_population_value(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"bad": {"population": 123}}))
        with pytest.raises(NodeSetsValidationError, match="population"):
            validate_node_sets(ns)

    def test_invalid_node_id_value(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"bad": {"node_id": "not_int"}}))
        with pytest.raises(NodeSetsValidationError, match="node_id"):
            validate_node_sets(ns)

    def test_invalid_attr_filter_value(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"bad": {"mtype": {"nested": "dict_not_allowed"}}}))
        with pytest.raises(NodeSetsValidationError, match="attribute filter"):
            validate_node_sets(ns)

    def test_compound_expression(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"compound": ["other_set", "layer2"]}))
        validate_node_sets(ns)  # should not raise

    def test_compound_dict_item_rejected(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"compound": [{"mtype": "L2_PC"}, "other_set"]}))
        with pytest.raises(NodeSetsValidationError, match="compound"):
            validate_node_sets(ns)

    def test_invalid_compound_item(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"bad_compound": [123]}))
        with pytest.raises(NodeSetsValidationError, match="compound"):
            validate_node_sets(ns)

    def test_scalar_expression_raises(self, tmp_path):
        ns = tmp_path / "node_sets.json"
        ns.write_text(json.dumps({"bad": 42}))
        with pytest.raises(NodeSetsValidationError, match="must be a dict or list"):
            validate_node_sets(ns)


# ---------------------------------------------------------------------------
# validate_edges — structural checks
# ---------------------------------------------------------------------------


class TestValidateEdgesStructure:
    def test_accepts_real_sonata_layout(self):
        """Properties live under /edges/<pop>/0 — that layout must pass."""
        edge_file = TINY_CIRCUIT / "S1nonbarrel_neurons__S1nonbarrel_neurons__chemical" / "edges.h5"
        validate_edges([edge_file])

    def test_missing_edges_group(self, tmp_path):
        edge_file = tmp_path / "edges.h5"
        with h5py.File(edge_file, "w") as f:
            f.create_group("nodes")  # wrong group

        with pytest.raises(EdgeValidationError, match="missing 'edges' group"):
            validate_edges([edge_file])

    def test_missing_required_field(self, tmp_path):
        edge_file = tmp_path / "edges.h5"
        with h5py.File(edge_file, "w") as f:
            pop = f.create_group("edges/pop_a")
            pop.create_dataset("source_node_id", data=np.arange(5, dtype=np.int64))
            # Missing target_node_id and edge_type_id

        with pytest.raises(EdgeValidationError, match="missing"):
            validate_edges([edge_file])


# ---------------------------------------------------------------------------
# validate_mod — valid multiple MODs
# ---------------------------------------------------------------------------


class TestValidateModExtra:
    def test_multiple_valid_mods(self, tmp_path):
        m1 = tmp_path / "NaTg.mod"
        m1.write_text("NEURON {\n  SUFFIX NaTg\n}\n")
        m2 = tmp_path / "Kv3_1.mod"
        m2.write_text("NEURON {\n  SUFFIX Kv3_1\n}\n")
        validate_mod([m1, m2])


# ---------------------------------------------------------------------------
# validate_nodes_hoc_consistency — empty templates
# ---------------------------------------------------------------------------


class TestNodesHocConsistencyExtra:
    def test_no_templates_in_nodes(self, tmp_path):
        """If no model_template is found in nodes, function returns early (no error)."""
        node = tmp_path / "nodes.h5"
        with h5py.File(node, "w") as f:
            grp = f.create_group("nodes/pop/0")
            grp.create_dataset("morphology", data=[b"morph1"])
            f["nodes/pop"].create_dataset("node_type_id", data=[0])

        hoc = tmp_path / "SomeCell.hoc"
        hoc.write_text("begintemplate SomeCell\nendtemplate SomeCell\n")
        # Should not raise since no templates are found in nodes
        validate_nodes_hoc_consistency([node], [hoc])

    def test_template_without_colon_is_ignored(self, tmp_path):
        """Templates that don't have ':' in them are skipped for HOC matching."""
        node = tmp_path / "nodes.h5"
        with h5py.File(node, "w") as f:
            grp = f.create_group("nodes/pop/0")
            grp.create_dataset("model_template", data=[b"NoColonTemplate"])
            f["nodes/pop"].create_dataset("node_type_id", data=[0])

        hoc = tmp_path / "SomeCell.hoc"
        hoc.write_text("begintemplate SomeCell\nendtemplate SomeCell\n")
        # node_template_stems will be empty (no ':' in template)
        # So uploaded_hoc_stems - empty = {"SomeCell"} → raises
        with pytest.raises(ValueError, match="SomeCell"):
            validate_nodes_hoc_consistency([node], [hoc])

    def _nodes_with_template(self, path: Path, template: bytes) -> Path:
        with h5py.File(path, "w") as f:
            grp = f.create_group("nodes/pop/0")
            grp.create_dataset("model_template", data=[template])
            f["nodes/pop"].create_dataset("node_type_id", data=[0])
        return path

    def test_hoc_referenced_only_by_parent_nodes_is_accepted(self, tmp_path):
        """A HOC replacement used by a population the customization does not touch."""
        node = self._nodes_with_template(tmp_path / "nodes.h5", b"hoc:UploadedCell")

        uploaded = tmp_path / "UploadedCell.hoc"
        uploaded.write_text("begintemplate UploadedCell\nendtemplate UploadedCell\n")
        parent_only = tmp_path / "ParentCell.hoc"
        parent_only.write_text("begintemplate ParentCell\nendtemplate ParentCell\n")

        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems={"ParentCell", "UploadedCell"},
            model_template_stems={"ParentCell", "UploadedCell"},
        )
        validate_nodes_hoc_consistency([node], [uploaded, parent_only], parent)

    def test_hoc_referenced_nowhere_raises(self, tmp_path):
        node = self._nodes_with_template(tmp_path / "nodes.h5", b"hoc:UploadedCell")

        uploaded = tmp_path / "UploadedCell.hoc"
        uploaded.write_text("begintemplate UploadedCell\nendtemplate UploadedCell\n")
        orphan = tmp_path / "Orphan.hoc"
        orphan.write_text("begintemplate Orphan\nendtemplate Orphan\n")

        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems={"UploadedCell"},
            model_template_stems={"UploadedCell"},
        )
        with pytest.raises(ValueError, match="Orphan"):
            validate_nodes_hoc_consistency([node], [uploaded, orphan], parent)

    def test_template_without_matching_hoc_raises(self, tmp_path):
        """Check 1: an uploaded node references a HOC that is nowhere to be found."""
        node = self._nodes_with_template(tmp_path / "nodes.h5", b"hoc:GhostCell")

        uploaded = tmp_path / "UploadedCell.hoc"
        uploaded.write_text("begintemplate UploadedCell\nendtemplate UploadedCell\n")

        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems={"ParentCell"},
            model_template_stems={"ParentCell", "UploadedCell"},
        )
        with pytest.raises(ValueError, match="GhostCell"):
            validate_nodes_hoc_consistency([node], [uploaded], parent)

    def test_template_check_runs_when_parent_has_no_hoc_files(self, tmp_path):
        """Check 1 also applies to a parent without HOC files (e.g. point neurons)."""
        node = self._nodes_with_template(tmp_path / "nodes.h5", b"hoc:GhostCell")

        other = tmp_path / "OtherCell.hoc"
        other.write_text("begintemplate OtherCell\nendtemplate OtherCell\n")

        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems=set(),
            model_template_stems={"OtherCell"},
        )
        with pytest.raises(ValueError, match="GhostCell"):
            validate_nodes_hoc_consistency([node], [other], parent)


# ---------------------------------------------------------------------------
# run_cross_validations
# ---------------------------------------------------------------------------


class TestRunCrossValidations:
    def test_empty_paths(self):
        errors = run_cross_validations(hoc_paths=[], mod_paths=[], node_paths=[], parent=None)
        assert errors == []

    def test_nodes_hoc_error_is_collected(self, tmp_path):
        node = _write_nodes(tmp_path / "nodes.h5", templates=[b"hoc:GhostCell"])
        hoc = tmp_path / "Cell.hoc"
        hoc.write_text("begintemplate Cell\nendtemplate Cell\n")
        parent = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems=set(),
            model_template_stems={"Cell"},
        )

        errors = run_cross_validations(
            hoc_paths=[hoc], mod_paths=[], node_paths=[node], parent=parent
        )

        assert len(errors) == 1
        assert errors[0].startswith("nodes/hoc cross-check:")
        assert "GhostCell" in errors[0]

    def test_new_synapse_mod_rejected(self, tmp_path):
        mod = tmp_path / "NewSyn.mod"
        mod.write_text("NEURON {\n  POINT_PROCESS NewSyn\n}\nNET_RECEIVE (w) {}\n")
        errors = run_cross_validations(
            hoc_paths=[],
            mod_paths=[mod],
            node_paths=[],
            parent=ParentCircuitContext(
                mechanism_suffixes=set(),
                mechanism_filenames=set(),
                hoc_stems=set(),
                model_template_stems=set(),
            ),
        )
        assert len(errors) == 1
        assert "NET_RECEIVE" in errors[0]

    def test_hoc_insert_of_parent_suffix_with_mismatched_filename_is_accepted(self, tmp_path):
        """Regression: HOC inserting a parent mechanism whose filename != its SUFFIX.

        The parent circuit's ``cacumm.mod`` declares ``SUFFIX cacum``. An uploaded HOC
        that legitimately does ``insert cacum`` must pass: the parent context exposes the
        parsed SUFFIX ``cacum``, not the filename stem ``cacumm``.
        """
        hoc = tmp_path / "UploadedCell.hoc"
        hoc.write_text("begintemplate UploadedCell\n    insert cacum\nendtemplate UploadedCell\n")

        parent = ParentCircuitContext(
            mechanism_suffixes={"cacum"},  # parsed from cacumm.mod
            mechanism_filenames={"cacumm"},  # the .mod file stem
            hoc_stems={"UploadedCell"},
            model_template_stems={"UploadedCell"},
        )
        errors = run_cross_validations(hoc_paths=[hoc], mod_paths=[], node_paths=[], parent=parent)
        assert errors == []


# ---------------------------------------------------------------------------
# get_parent_context
# ---------------------------------------------------------------------------


def _fake_stage_circuit(_client, *, model, output_dir: Path) -> Path:
    del model
    dest = output_dir / "sonata_circuit"
    shutil.copytree(TINY_CIRCUIT, dest)
    return dest / "circuit_config.json"


class TestGetParentContext:
    def test_reads_tiny_circuit_in_one_staging_pass(self):
        """Stage the repo tiny circuit (mocked entitysdk) and read its facts via SNAP."""
        expected_mods = {p.stem for p in (TINY_CIRCUIT / "mod").glob("*.mod")}
        expected_hocs = {p.stem for p in (TINY_CIRCUIT / "emodels_hoc").glob("*.hoc")}
        assert expected_mods  # sanity: fixture has mechanisms
        assert expected_hocs  # sanity: fixture has e-models

        with patch(
            f"{VALIDATION_MODULE}.stage_circuit",
            side_effect=_fake_stage_circuit,
        ) as mock_stage:
            context = get_parent_context(MagicMock(), MagicMock(name="parent"))

        mock_stage.assert_called_once()
        assert context.mechanism_filenames == expected_mods
        # This fixture happens to use filename == SUFFIX for its density mechanisms, so the
        # parsed suffixes match the filenames for everything except the POINT_PROCESS mods
        # (ProbAMPANMDA_EMS, ProbGABAAB_EMS), which have no SUFFIX and are filename-only.
        assert {"NaTg", "Ca_HVA2"} <= context.mechanism_suffixes
        assert {"NaTg", "Ca_HVA2", "ProbAMPANMDA_EMS", "ProbGABAAB_EMS"} <= (
            context.mechanism_filenames
        )
        assert context.hoc_stems == expected_hocs
        # Every template the circuit references is backed by one of those HOC files
        assert context.model_template_stems
        assert context.model_template_stems <= context.hoc_stems

    def test_staging_failure_raises(self):
        """An unreadable parent must not silently disable the cross-checks."""
        with (
            patch(
                f"{VALIDATION_MODULE}.stage_circuit",
                side_effect=OSError("no assets"),
            ),
            pytest.raises(OSError, match="no assets"),
        ):
            get_parent_context(MagicMock(), MagicMock(name="parent"))

    def test_falls_back_to_rglob_when_no_per_population_mechanisms_dir(self):
        """Circuits predating per-population ``mechanisms_dir`` fall back to an rglob scan.

        When ``collect_parent_node_facts`` finds no mechanisms (empty filenames), the
        fallback scans the staged tree for ``*.mod`` and parses both the filename stems and
        the ``SUFFIX`` tokens from them.
        """
        expected_filenames = {p.stem for p in (TINY_CIRCUIT / "mod").glob("*.mod")}
        assert expected_filenames  # sanity

        with (
            patch(f"{VALIDATION_MODULE}.stage_circuit", side_effect=_fake_stage_circuit),
            patch(
                f"{VALIDATION_MODULE}.collect_parent_node_facts",
                return_value=(set(), set(), set(), set()),
            ),
        ):
            context = get_parent_context(MagicMock(), MagicMock(name="parent"))

        # Fallback populated both sets from the staged .mod files.
        assert context.mechanism_filenames == expected_filenames
        # SUFFIX-parsed density mechanisms are present; POINT_PROCESS mods have no SUFFIX.
        assert {"NaTg", "Ca_HVA2"} <= context.mechanism_suffixes
        assert "ProbAMPANMDA_EMS" not in context.mechanism_suffixes


# ---------------------------------------------------------------------------
# collect_parent_node_facts
# ---------------------------------------------------------------------------


class TestCollectParentNodeFacts:
    def test_mechanism_suffixes_parsed_separately_from_filenames(self, tmp_path):
        """Density mechanisms expose both the parsed SUFFIX and the .mod filename stem.

        Covers the filename != SUFFIX case that broke the hoc/mod cross-check: a mod named
        ``cacumm.mod`` declaring ``SUFFIX cacum`` must contribute ``cacum`` to the suffixes
        and ``cacumm`` to the filenames.
        """
        mech_dir = tmp_path / "mod"
        mech_dir.mkdir()
        (mech_dir / "cacumm.mod").write_text("NEURON {\n  SUFFIX cacum\n}\n")
        (mech_dir / "naxn.mod").write_text("NEURON {\n  SUFFIX nax\n}\n")
        (mech_dir / "NaTg.mod").write_text("NEURON {\n  SUFFIX NaTg\n}\n")
        # POINT_PROCESS has no SUFFIX: filename only, not a density mechanism.
        (mech_dir / "ProbAMPANMDA_EMS.mod").write_text("NEURON {\n  POINT_PROCESS Syn\n}\n")

        pop = MagicMock()
        pop.config = {"mechanisms_dir": str(mech_dir)}
        pop.property_names = []
        circuit = MagicMock()
        circuit.nodes.population_names = ["hippocampus_neurons"]
        circuit.nodes.__getitem__.return_value = pop

        suffixes, filenames, _hoc_stems, _templates = collect_parent_node_facts(circuit)

        assert suffixes == {"cacum", "nax", "NaTg"}
        assert filenames == {"cacumm", "naxn", "NaTg", "ProbAMPANMDA_EMS"}


# ---------------------------------------------------------------------------
# check_parent_circuit
# ---------------------------------------------------------------------------


class TestCheckParentCircuit:
    def test_returns_brain_region_and_subject(self):
        parent = MagicMock(lifecycle_status=EntityLifecycleStatus.active)
        assert check_parent_circuit(parent) == (parent.brain_region, parent.subject)

    def test_inactive_parent_raises(self):
        parent = MagicMock(lifecycle_status=EntityLifecycleStatus.draft)
        with pytest.raises(ParentCircuitNotActiveError, match="active"):
            check_parent_circuit(parent)

    @pytest.mark.parametrize("missing", ["brain_region", "subject"])
    def test_missing_inherited_metadata_raises(self, missing):
        parent = MagicMock(lifecycle_status=EntityLifecycleStatus.active)
        setattr(parent, missing, None)
        with pytest.raises(ValueError, match="no brain region or subject"):
            check_parent_circuit(parent)


# ---------------------------------------------------------------------------
# validate_overrides
# ---------------------------------------------------------------------------


def _write_edges(path: Path) -> Path:
    with h5py.File(path, "w") as f:
        pop = f.create_group("edges/pop_a")
        n = 5
        pop.create_dataset("source_node_id", data=np.arange(n, dtype=np.int64))
        pop.create_dataset("target_node_id", data=np.arange(n, dtype=np.int64))
        pop.create_dataset("edge_type_id", data=np.zeros(n, dtype=np.int32))
    return path


def _write_node_type_nodes(path: Path) -> Path:
    with h5py.File(path, "w") as f:
        grp = f.create_group("nodes/pop_a")
        grp.create_dataset("node_type_id", data=np.zeros(5, dtype=np.int32))
    return path


class TestValidateOverrides:
    def test_no_overrides(self):
        assert validate_overrides(MagicMock(), MagicMock()) == []

    def test_valid_files_without_hoc_or_mod_do_not_read_parent(self, tmp_path):
        node_sets = tmp_path / "node_sets.json"
        node_sets.write_text(json.dumps({"All": {"population": "default"}}))

        with patch(f"{VALIDATION_MODULE}.get_parent_context") as mock_parent_context:
            errors = validate_overrides(
                MagicMock(),
                MagicMock(),
                edge_overrides=[_write_edges(tmp_path / "edges.h5")],
                node_overrides=[_write_node_type_nodes(tmp_path / "nodes.h5")],
                node_sets_override=node_sets,
            )

        assert errors == []
        mock_parent_context.assert_not_called()

    def test_errors_are_collected_per_file_group(self, tmp_path):
        bad_edges = tmp_path / "bad_edges.h5"
        bad_edges.write_bytes(b"not hdf5 content")
        bad_hoc = tmp_path / "bad.hoc"
        bad_hoc.write_text("no template here\n")
        bad_mod = tmp_path / "bad.mod"
        bad_mod.write_text("no neuron block\n")
        bad_nodes = tmp_path / "bad_nodes.h5"
        bad_nodes.write_bytes(b"not hdf5 content")
        bad_node_sets = tmp_path / "node_sets.json"
        bad_node_sets.write_text("not valid json {{")

        with patch(f"{VALIDATION_MODULE}.get_parent_context") as mock_parent_context:
            errors = validate_overrides(
                MagicMock(),
                MagicMock(),
                edge_overrides=[bad_edges],
                emodel_overrides=[bad_hoc],
                mechanism_overrides=[bad_mod],
                node_overrides=[bad_nodes],
                node_sets_override=bad_node_sets,
            )

        assert [e.split(":", 1)[0] for e in errors] == [
            "edges",
            "emodels",
            "mechanisms",
            "nodes",
            "node_sets",
        ]
        # Cross-checks only run once every file passed its own check
        mock_parent_context.assert_not_called()

    def test_cross_checks_use_parent_context(self, tmp_path):
        hoc = tmp_path / "Cell.hoc"
        hoc.write_text("begintemplate Cell\n    insert parent_mech\nendtemplate Cell\n")
        parent_context = ParentCircuitContext(
            mechanism_suffixes={"parent_mech"},
            mechanism_filenames={"parent_mech"},
            hoc_stems=set(),
            model_template_stems={"Cell"},
        )
        client, parent = MagicMock(), MagicMock()

        with patch(
            f"{VALIDATION_MODULE}.get_parent_context", return_value=parent_context
        ) as mock_parent_context:
            errors = validate_overrides(client, parent, emodel_overrides=[hoc])

        assert errors == []
        mock_parent_context.assert_called_once_with(client, parent)

    def test_cross_check_errors_are_returned(self, tmp_path):
        hoc = tmp_path / "Cell.hoc"
        hoc.write_text("begintemplate Cell\n    insert unknown_mech\nendtemplate Cell\n")
        parent_context = ParentCircuitContext(
            mechanism_suffixes=set(),
            mechanism_filenames=set(),
            hoc_stems=set(),
            model_template_stems={"Cell"},
        )

        with patch(f"{VALIDATION_MODULE}.get_parent_context", return_value=parent_context):
            errors = validate_overrides(MagicMock(), MagicMock(), emodel_overrides=[hoc])

        assert len(errors) == 1
        assert errors[0].startswith("hoc/mod cross-check:")
        assert "unknown_mech" in errors[0]


class TestCollectParentNodeFactsWithoutDirs:
    def test_population_without_model_dirs(self):
        pop = MagicMock()
        pop.config = {}
        pop.property_names = []
        circuit = MagicMock()
        circuit.nodes.population_names = ["pop_a"]
        circuit.nodes.__getitem__.return_value = pop

        assert collect_parent_node_facts(circuit) == (set(), set(), set(), set())
