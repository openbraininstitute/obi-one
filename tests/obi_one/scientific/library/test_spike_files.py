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


def _write_population(path, *, node_ids=(0,), timestamps=(1.0,), **dataset_options):
    with h5py.File(path, "w") as f:
        group = f.create_group("spikes/VPM")
        group.create_dataset("node_ids", data=np.asarray(node_ids, dtype=np.uint64))
        group.create_dataset("timestamps", data=np.asarray(timestamps), **dataset_options)
    return path


class TestHostileSpikeFiles:
    """A user can upload any HDF5 file, so what the reader may read and refuse is pinned here."""

    def test_an_external_link_is_refused_without_being_followed(self, tmp_path, monkeypatch):
        """Resolving an external link opens the file it points to, so only its link is read."""
        host = tmp_path / "host.h5"
        _write_population(host)
        path = tmp_path / "spikes.h5"
        with h5py.File(path, "w") as f:
            group = f.create_group("spikes/VPM")
            group.create_dataset("node_ids", data=[0])
            group["timestamps"] = h5py.ExternalLink(str(host), "/spikes/VPM/timestamps")
        gets = []
        original_get = h5py.Group.get

        def spy(self, name, default=None, *, getclass=False, getlink=False):
            gets.append((name, getlink))
            return original_get(self, name, default, getclass=getclass, getlink=getlink)

        monkeypatch.setattr(h5py.Group, "get", spy)

        with pytest.raises(ConfigValidationError, match="not a SONATA spike file"):
            read_spike_report_metadata(path)

        assert ("timestamps", True) in gets
        assert ("timestamps", False) not in gets

    @pytest.mark.parametrize(
        "units",
        [np.array([b"ms", b"ms"]), np.bytes_(b"\xff\xfe"), np.array([1.0, 2.0]), 5],
    )
    def test_units_that_are_not_a_string_are_refused(self, tmp_path, units):
        path = _write_population(tmp_path / "spikes.h5")
        with h5py.File(path, "a") as f:
            f["spikes/VPM/timestamps"].attrs["units"] = units

        with pytest.raises(ConfigValidationError, match=r"'units' attribute|not in 'ms'"):
            read_spike_report_metadata(path)

    def test_a_corrupt_chunk_is_refused(self, tmp_path):
        path = _write_population(
            tmp_path / "spikes.h5",
            node_ids=np.zeros(1000),
            timestamps=np.linspace(0.0, 100.0, 1000),
            chunks=(1000,),
            compression="gzip",
        )
        with h5py.File(path, "r") as f:
            offset = f["spikes/VPM/timestamps"].id.get_chunk_info(0).byte_offset
        with path.open("r+b") as f:
            f.seek(offset)
            f.write(b"\xff" * 64)

        with pytest.raises(ConfigValidationError, match="can't be read"):
            read_spike_report_metadata(path)

    def test_float32_times_are_read_as_float64(self, tmp_path):
        path = _write_population(tmp_path / "spikes.h5", timestamps=np.float32([0.3]))

        with h5py.File(path, "r") as f:
            ((population, node_ids, timestamps),) = spike_files.spike_populations(f)
            ((_, times),) = spike_files.iter_spike_chunks(population, node_ids, timestamps)

        assert times.dtype == np.float64
        assert times[0] == pytest.approx(float(np.float32(0.3)), rel=0, abs=0)

    def test_a_file_declaring_too_many_rows_is_refused_unread(self, tmp_path, monkeypatch):
        """HDF5 stores empty data cheaply: this file is a few kB and declares 10 million rows."""
        monkeypatch.setattr(spike_files, "MAX_SPIKE_FILE_ROWS", 1_000_000)
        path = tmp_path / "spikes.h5"
        with h5py.File(path, "w") as f:
            group = f.create_group("spikes/VPM")
            group.create_dataset("node_ids", shape=(10_000_000,), dtype="u8", chunks=(1_000_000,))
            group.create_dataset("timestamps", shape=(10_000_000,), dtype="f8", chunks=(1_000_000,))
        reads = []
        monkeypatch.setattr(
            spike_files, "iter_spike_chunks", lambda *args: reads.append(args) or iter(())
        )

        with pytest.raises(ConfigValidationError, match="declares 10000000 spikes"):
            read_spike_report_metadata(path)

        assert reads == []

    def test_times_are_the_earliest_and_latest_of_an_unsorted_file(self, tmp_path, monkeypatch):
        """SONATA files can be sorted by node id, so the first spike isn't the earliest."""
        monkeypatch.setattr(spike_files, "CHUNK_SIZE", 2)
        path = _write_population(
            tmp_path / "spikes.h5",
            node_ids=(0, 1, 2, 3, 4),
            timestamps=(300.0, 100.0, 200.0, 50.0, 400.0),
        )

        metadata = read_spike_report_metadata(path)

        assert (metadata["t_start"], metadata["t_end"]) == (50.0, 400.0)
