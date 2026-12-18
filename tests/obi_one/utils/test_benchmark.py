import json
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import psutil
import pytest

from obi_one.utils.benchmark import BenchmarkTracker


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _reset_tracker():
    """Reset BenchmarkTracker and start a tracking session before each test."""
    BenchmarkTracker.reset()
    BenchmarkTracker.enable()
    BenchmarkTracker.start_tracking()
    yield
    BenchmarkTracker.reset()
    BenchmarkTracker.enable()


def test_enable_disable():
    assert BenchmarkTracker.is_enabled() is True
    BenchmarkTracker.disable()
    assert BenchmarkTracker.is_enabled() is False
    BenchmarkTracker.enable()
    assert BenchmarkTracker.is_enabled() is True


def test_reset():
    with BenchmarkTracker.section("test_section"):
        pass
    BenchmarkTracker.reset()
    assert BenchmarkTracker._benchmarks == {}
    assert BenchmarkTracker._start_time is None


def test_section_records_benchmark():
    with BenchmarkTracker.section("my_section"):
        time.sleep(0.05)

    assert "my_section" in BenchmarkTracker._benchmarks
    data = BenchmarkTracker._benchmarks["my_section"]
    assert data["duration_s"] >= 0.04
    assert "mem_before_mb" in data
    assert "mem_after_mb" in data
    assert "mem_delta_mb" in data
    assert "peak_mem_mb" in data


def test_section_disabled_is_noop():
    BenchmarkTracker.disable()
    with BenchmarkTracker.section("noop_section"):
        pass
    assert BenchmarkTracker._benchmarks == {}


def test_multiple_sections():
    with BenchmarkTracker.section("section_a"):
        time.sleep(0.02)
    with BenchmarkTracker.section("section_b"):
        time.sleep(0.02)

    assert "section_a" in BenchmarkTracker._benchmarks
    assert "section_b" in BenchmarkTracker._benchmarks


def test_start_tracking():
    BenchmarkTracker.start_tracking()
    assert BenchmarkTracker._start_time is not None


def test_start_tracking_disabled():
    BenchmarkTracker.reset()
    BenchmarkTracker.disable()
    BenchmarkTracker.start_tracking()
    assert BenchmarkTracker._start_time is None


def test_section_without_started_tracking_is_noop():
    """E.g. in the API, where no job starts a tracking session."""
    BenchmarkTracker.reset()
    with BenchmarkTracker.section("not_tracked"), BenchmarkTracker.section("nested"):
        pass
    assert BenchmarkTracker._benchmarks == {}
    assert BenchmarkTracker._open_sections == []


def test_section_is_recorded_once_tracking_is_started():
    BenchmarkTracker.reset()
    BenchmarkTracker.start_tracking()
    with BenchmarkTracker.section("tracked"):
        pass
    assert "tracked" in BenchmarkTracker._benchmarks


def test_print_summary_logs_json(caplog):
    BenchmarkTracker.start_tracking()
    with BenchmarkTracker.section("summarized"):
        time.sleep(0.02)

    with caplog.at_level("INFO", logger="obi_one.utils.benchmark"):
        BenchmarkTracker.print_summary()

    summary_lines = [r.message for r in caplog.records if "[BENCHMARK SUMMARY]" in r.message]
    assert len(summary_lines) == 1
    json_str = summary_lines[0].replace("[BENCHMARK SUMMARY] ", "")
    summary = json.loads(json_str)
    assert "benchmarks" in summary
    assert "summarized" in summary["benchmarks"]
    assert "total_execution_time_s" in summary
    assert "unbenchmarked_time_s" in summary
    assert "unbenchmarked_percentage" in summary


def test_print_summary_without_started_tracking(caplog):
    BenchmarkTracker.reset()
    BenchmarkTracker._benchmarks = {"a": {"duration_s": 1.0}}
    with caplog.at_level("INFO", logger="obi_one.utils.benchmark"):
        BenchmarkTracker.print_summary()
    summary_lines = [r.message for r in caplog.records if "[BENCHMARK SUMMARY]" in r.message]
    summary = json.loads(summary_lines[0].replace("[BENCHMARK SUMMARY] ", ""))
    assert summary["benchmarked_time_s"] == pytest.approx(1.0)
    assert "total_execution_time_s" not in summary
    assert "unbenchmarked_time_s" not in summary


def test_print_summary_disabled(caplog):
    BenchmarkTracker.disable()
    with caplog.at_level("INFO", logger="obi_one.utils.benchmark"):
        BenchmarkTracker.print_summary()
    assert not any("[BENCHMARK SUMMARY]" in r.message for r in caplog.records)


def test_print_summary_no_data(caplog):
    with caplog.at_level("INFO", logger="obi_one.utils.benchmark"):
        BenchmarkTracker.print_summary()
    assert any("No benchmark data" in r.message for r in caplog.records)


def test_print_summary_to_file(tmp_path):
    BenchmarkTracker.start_tracking()
    with BenchmarkTracker.section("file_test"):
        pass

    output_file = tmp_path / "results.json"
    BenchmarkTracker.print_summary(output_path=output_file)

    assert output_file.exists()
    data = json.loads(output_file.read_text())
    assert "benchmarks" in data
    assert "file_test" in data["benchmarks"]


def test_section_exception_still_records():
    msg = "boom"
    with pytest.raises(ValueError, match=msg), BenchmarkTracker.section("failing"):
        raise ValueError(msg)

    assert "failing" in BenchmarkTracker._benchmarks
    assert BenchmarkTracker._benchmarks["failing"]["duration_s"] >= 0


def test_print_summary_to_file_oserror_logs_warning(tmp_path, caplog, monkeypatch):
    """When the output file cannot be written, a warning is logged instead of raising."""
    BenchmarkTracker.start_tracking()
    with BenchmarkTracker.section("disk_full_test"):
        pass

    output_file = tmp_path / "results.json"

    # Simulate a disk-full or permission error when opening the file for writing
    def _raise_oserror(*_args, **_kwargs):
        msg = "No space left on device"
        raise OSError(msg)

    monkeypatch.setattr(Path, "open", _raise_oserror)

    with caplog.at_level("WARNING", logger="obi_one.utils.benchmark"):
        BenchmarkTracker.print_summary(output_path=output_file)

    assert not output_file.exists()
    assert any("Failed to save benchmark results" in r.message for r in caplog.records)


def test_section_counts_the_memory_of_processes_it_starts():
    # Sleep just over the section poll interval (0.1s) so the monitor samples the child.
    child_mb = 25
    code = f"import time; data = b'x' * ({child_mb} * 2**20); time.sleep(0.15)"
    with BenchmarkTracker.section("child"):
        subprocess.run([sys.executable, "-c", code], check=True)  # ruff: ignore[subprocess-without-shell-equals-true]

    data = BenchmarkTracker._benchmarks["child"]
    assert data["peak_mem_mb"] - data["mem_before_mb"] > 0.9 * child_mb


def test_memory_skips_processes_that_have_ended(monkeypatch):
    ended = Mock()
    ended.memory_info.side_effect = psutil.NoSuchProcess(pid=1)
    process = Mock()
    process.memory_info.return_value.rss = 2**20
    process.children.return_value = [ended]
    monkeypatch.setattr(BenchmarkTracker, "_process", process)

    assert BenchmarkTracker._rss_mb() == 1


def test_nested_section_is_recorded_under_its_path():
    with BenchmarkTracker.section("outer"), BenchmarkTracker.section("inner"):
        pass

    assert set(BenchmarkTracker._benchmarks) == {"outer", "outer/inner"}
    assert "parent" not in BenchmarkTracker._benchmarks["outer"]
    assert BenchmarkTracker._benchmarks["outer/inner"]["parent"] == "outer"


def test_sections_after_a_nested_one_are_top_level_again():
    with BenchmarkTracker.section("outer"), BenchmarkTracker.section("inner"):
        pass
    with BenchmarkTracker.section("inner"):
        pass

    assert "inner" in BenchmarkTracker._benchmarks
    assert "parent" not in BenchmarkTracker._benchmarks["inner"]


def test_summary_does_not_count_nested_time_twice(caplog):
    caplog.set_level("INFO")
    BenchmarkTracker._benchmarks = {
        "outer": {"duration_s": 3.0},
        "outer/inner": {"duration_s": 2.0, "parent": "outer"},
        "other": {"duration_s": 1.0},
    }

    BenchmarkTracker.print_summary()

    summary = json.loads(caplog.text.split("[BENCHMARK SUMMARY] ", 1)[1].splitlines()[0])
    assert summary["benchmarked_time_s"] == pytest.approx(4.0)


def _fail_in_section(name: str) -> None:
    with BenchmarkTracker.section(name):
        msg = "boom"
        raise ValueError(msg)


def test_failing_nested_section_closes_its_parent_level():
    with BenchmarkTracker.section("outer"):
        with pytest.raises(ValueError, match="boom"):
            _fail_in_section("inner")
        with BenchmarkTracker.section("after"):
            pass

    assert BenchmarkTracker._benchmarks["outer/after"]["parent"] == "outer"
    assert BenchmarkTracker._open_sections == []


def test_reset_clears_open_sections():
    BenchmarkTracker._open_sections = ["stale"]

    BenchmarkTracker.reset()

    assert BenchmarkTracker._open_sections == []
