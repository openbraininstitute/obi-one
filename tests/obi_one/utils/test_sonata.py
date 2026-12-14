import json

import h5py
import libsonata
import numpy as np
import pytest

from obi_one.utils import sonata as test_module


def test_write_simulation_config(tmp_path):
    filepath = tmp_path / "simulation_config.json"

    config = {"run": {"dt": 0.1, "tstop": 1.0, "random_seed": 0}}

    test_module.write_simulation_config(config=config, output_path=filepath)
    res_config = json.loads(filepath.read_bytes())

    assert res_config == config

    with pytest.raises(libsonata.SonataError):
        test_module.write_simulation_config(config={}, output_path=filepath)


class TestWriteSpikeChunks:
    def test_chunks_are_appended_per_population(self, tmp_path):
        spike_file = tmp_path / "nested" / "spikes.h5"
        # Sources 0-1 are A's nodes 5 and 7, source 2 is B's node 5
        chunks = [
            (np.array([1.0, 2.0, 3.0]), np.array([0, 2, 1])),
            (np.array([4.0, 5.0]), np.array([2, 0])),
        ]
        test_module.write_spike_chunks({"A": [5, 7], "B": [5]}, chunks, spike_file)

        with h5py.File(spike_file, "r") as f:
            assert f["spikes/A/timestamps"].attrs["units"] == "ms"
            assert f["spikes/A/timestamps"][:].tolist() == [1.0, 3.0, 5.0]
            assert f["spikes/A/node_ids"][:].tolist() == [5, 7, 5]
            assert f["spikes/B/timestamps"][:].tolist() == [2.0, 4.0]
            assert f["spikes/B/node_ids"][:].tolist() == [5, 5]
        assert libsonata.SpikeReader(str(spike_file))["B"].get() == [(5, 2.0), (5, 4.0)]

    def test_no_chunks_give_empty_datasets(self, tmp_path):
        spike_file = tmp_path / "spikes.h5"
        test_module.write_spike_chunks({"A": [0, 1]}, [], spike_file)

        with h5py.File(spike_file, "r") as f:
            assert f["spikes/A/timestamps"].shape == (0,)
            assert f["spikes/A/node_ids"].shape == (0,)
