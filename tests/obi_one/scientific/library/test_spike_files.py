"""Reading the metadata a SpikeReportFile is registered with."""

import h5py
import numpy as np
import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.scientific.blocks.stimuli.spike.base import write_spike_arrays
from obi_one.scientific.library import spike_files
from obi_one.scientific.library.spike_files import read_spike_report_metadata


@pytest.fixture
def spike_file(tmp_path):
    path = tmp_path / "spikes.h5"
    write_spike_arrays(
        {"VPM": ([3, 1, 3, 2, 1], [5.0, 1.5, 9.0, 2.0, 7.5]), "POm": ([0, 0], [0.5, 20.0])},
        path,
    )
    return path


class TestReadSpikeReportMetadata:
    @pytest.mark.parametrize("chunk_size", [2, spike_files.CHUNK_SIZE])
    def test_the_metadata_covers_every_population(self, spike_file, monkeypatch, chunk_size):
        monkeypatch.setattr(spike_files, "CHUNK_SIZE", chunk_size)

        metadata = read_spike_report_metadata(spike_file)

        assert metadata == {
            "node_populations": [
                {"name": "POm", "number_spikes": 2, "number_spiking_nodes": 1},
                {"name": "VPM", "number_spikes": 5, "number_spiking_nodes": 3},
            ],
            "t_start": 0.5,
            "t_end": 20.0,
            "number_spikes": 7,
        }

    def test_a_population_without_spikes_is_listed(self, tmp_path):
        path = tmp_path / "spikes.h5"
        write_spike_arrays({"VPM": ([1], [2.0]), "POm": ([], [])}, path)

        metadata = read_spike_report_metadata(path)

        assert metadata["node_populations"][0] == {
            "name": "POm",
            "number_spikes": 0,
            "number_spiking_nodes": 0,
        }
        assert (metadata["t_start"], metadata["t_end"]) == (2.0, 2.0)

    def test_times_with_units_stored_as_bytes_are_read_as_milliseconds(self, spike_file):
        """Other writers store the units as a fixed-length string, which h5py reads as bytes."""
        with h5py.File(spike_file, "a") as f:
            for population in f["spikes"].values():
                population["timestamps"].attrs["units"] = np.bytes_("ms")

        assert read_spike_report_metadata(spike_file)["number_spikes"] == 7

    def test_a_file_without_spikes_is_refused(self, tmp_path):
        path = tmp_path / "spikes.h5"
        write_spike_arrays({"VPM": ([], [])}, path)

        with pytest.raises(ConfigValidationError, match="has no spikes"):
            read_spike_report_metadata(path)

    def test_a_file_that_is_not_a_spike_file_is_refused(self, tmp_path):
        path = tmp_path / "spikes.h5"
        path.write_bytes(b"spikes")

        with pytest.raises(ConfigValidationError, match="not an HDF5 file"):
            read_spike_report_metadata(path)
