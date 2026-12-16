"""Benchmarking utilities for tracking time and memory consumption."""

import json
import logging
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import ClassVar

import psutil

L = logging.getLogger(__name__)


@contextmanager
def log_timing(stage: str) -> Generator[None, None, None]:
    """Log wall-clock duration for a named stage."""
    start = time.perf_counter()
    L.info("Starting %s...", stage)
    try:
        yield
    finally:
        L.info("Finished %s in %.2fs", stage, time.perf_counter() - start)


class BenchmarkTracker:
    """Tracks benchmarks across multiple sections and outputs summary to stdout.

    Sections are only recorded after ``start_tracking()``, which a process that runs a single
    job and reports on it calls at its start (the launch scripts and tasks). Anywhere else, for
    example in the API, ``section()`` does nothing, since its state and the memory it reads are
    process-wide.

    A section opened inside another one is recorded under its path (``outer/inner``) with
    its ``parent``, and only top-level sections count towards the summary's benchmarked
    time, so nested time is not counted twice. Sections must be opened one after another,
    not from parallel threads, since the open sections are tracked process-wide.
    """

    _benchmarks: ClassVar[dict] = {}
    _open_sections: ClassVar[list[str]] = []
    _process = psutil.Process()
    _start_time: ClassVar[float | None] = None
    _enabled: ClassVar[bool] = True  # Global flag to enable/disable benchmarking

    @classmethod
    def enable(cls) -> None:
        """Enable benchmarking."""
        cls._enabled = True

    @classmethod
    def disable(cls) -> None:
        """Disable benchmarking (all section() calls become no-ops)."""
        cls._enabled = False

    @classmethod
    def is_enabled(cls) -> bool:
        """Check if benchmarking is enabled."""
        return cls._enabled

    @classmethod
    def _rss_mb(cls) -> float:
        """RSS of this process and of every process it has started, in MB."""
        rss = cls._process.memory_info().rss
        for child in cls._process.children(recursive=True):
            # A child can end between being listed and being read.
            with suppress(psutil.NoSuchProcess):
                rss += child.memory_info().rss
        return rss / 1024 / 1024

    @classmethod
    def reset(cls) -> None:
        """Reset all benchmark data."""
        cls._benchmarks = {}
        cls._open_sections = []
        cls._start_time = None

    @classmethod
    def start_tracking(cls) -> None:
        """Start tracking overall execution time."""
        if not cls._enabled:
            return
        cls._start_time = time.perf_counter()
        L.info("[BENCHMARK] Started tracking overall execution time")

    @classmethod
    @contextmanager
    def section(cls, name: str, poll_interval: float = 0.1) -> Generator[None, None, None]:
        """Context manager for benchmarking a code section.

        Memory counts the processes the section starts too, such as an MPI job's processes.
        Does nothing unless benchmarking is enabled and ``start_tracking()`` was called.

        Args:
            name: Name of the section being benchmarked
            poll_interval: How often to poll memory usage in seconds (default: 0.1)

        Example:
            with BenchmarkTracker.section("data_processing"):
                # code to benchmark
                process_data()
        """
        # Without an enabled and started tracking session, just yield without doing anything
        if not cls._enabled or cls._start_time is None:
            yield
            return

        parent = cls._open_sections[-1] if cls._open_sections else None
        key = f"{parent}/{name}" if parent else name

        mem_before_mb = cls._rss_mb()

        # Start timing
        start_time = time.perf_counter()

        # Track peak memory in background thread
        peak_mem_mb = mem_before_mb
        stop_monitoring = threading.Event()

        def monitor_memory() -> None:
            nonlocal peak_mem_mb
            while not stop_monitoring.is_set():
                try:
                    current_mem = cls._rss_mb()
                    peak_mem_mb = max(peak_mem_mb, current_mem)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass  # Process might be in weird state, ignore
                time.sleep(poll_interval)

        monitor_thread = threading.Thread(target=monitor_memory, daemon=True)
        monitor_thread.start()

        cls._open_sections.append(key)
        try:
            yield
        finally:
            cls._open_sections.pop()
            # Stop monitoring
            stop_monitoring.set()
            monitor_thread.join(timeout=1.0)

            # End timing
            end_time = time.perf_counter()
            duration = end_time - start_time

            mem_after_mb = cls._rss_mb()
            mem_delta_mb = mem_after_mb - mem_before_mb

            # Final check for peak (in case it's at the end)
            peak_mem_mb = max(peak_mem_mb, mem_after_mb)

            # Store benchmark data
            cls._benchmarks[key] = {
                "duration_s": round(duration, 2),
                "mem_before_mb": round(mem_before_mb, 2),
                "mem_after_mb": round(mem_after_mb, 2),
                "mem_delta_mb": round(mem_delta_mb, 2),
                "peak_mem_mb": round(peak_mem_mb, 2),
            }
            if parent is not None:
                cls._benchmarks[key]["parent"] = parent

            # Log individual benchmark as JSON
            benchmark_json = json.dumps({key: cls._benchmarks[key]})
            L.info(f"[BENCHMARK] {benchmark_json}")

    @classmethod
    def print_summary(cls, output_path: Path | None = None) -> None:
        """Print a JSON summary of all benchmarks to stdout and optionally save to file.

        Args:
            output_path: Optional path to save the benchmark results as JSON file
        """
        if not cls._enabled:
            return

        if not cls._benchmarks:
            L.info("No benchmark data collected.")
            return

        # Calculate total execution time if tracking was started
        if cls._start_time is not None:
            total_execution_time = time.perf_counter() - cls._start_time
        else:
            total_execution_time = None

        # Calculate sum of benchmarked sections. Nested sections are part of their parent's time.
        benchmarked_time = sum(
            b["duration_s"] for b in cls._benchmarks.values() if "parent" not in b
        )

        # Calculate unbenchmarked time
        if total_execution_time is not None:
            unbenchmarked_time = total_execution_time - benchmarked_time
        else:
            unbenchmarked_time = None

        # Prepare summary data
        summary_data = {
            "benchmarks": cls._benchmarks,
            "benchmarked_time_s": round(benchmarked_time, 2),
        }

        # Add total execution and unbenchmarked time if available
        if total_execution_time is not None:
            summary_data["total_execution_time_s"] = round(total_execution_time, 2)
            summary_data["unbenchmarked_time_s"] = round(unbenchmarked_time, 2)  # ty:ignore[no-matching-overload]
            summary_data["unbenchmarked_percentage"] = round(
                (unbenchmarked_time / total_execution_time) * 100,  # ty:ignore[unsupported-operator]
                1,
            )

        # Print as single-line JSON with same format as individual sections
        summary_json = json.dumps(summary_data)
        L.info(f"[BENCHMARK SUMMARY] {summary_json}")

        # Save to file if path provided
        if output_path is not None:
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with output_path.open("w", encoding="utf-8") as f:
                    json.dump(summary_data, f, indent=2)
                L.info(f"Benchmark results saved to {output_path}")
            except OSError as e:
                L.warning(f"Failed to save benchmark results to {output_path}: {e}")
