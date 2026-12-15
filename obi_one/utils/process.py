import logging
import os
import shlex
import subprocess  # ruff: ignore[suspicious-subprocess-import]
from pathlib import Path

L = logging.getLogger(__name__)


def available_cpus() -> int:
    """CPUs to run on: those the launch system allocated (JOB_CPUS), else those this process sees.

    The affinity mask is preferred over ``os.cpu_count()`` because containers and schedulers can
    restrict a process to fewer CPUs than the host has; it is unavailable on macOS.
    """
    if job_cpus := os.environ.get("JOB_CPUS"):
        return int(job_cpus)
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def run_and_log(
    command: list[str], cwd: Path | None = None, env: dict | None = None
) -> subprocess.CompletedProcess:
    """Run a subprocess command and log stdout/stderr."""
    cmd_str = shlex.join(command)
    L.info("Command: %s", cmd_str)
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            command,
            check=True,
            capture_output=True,
            text=True,
            shell=False,
            cwd=cwd,
            env=env or os.environ,
        )
    except subprocess.CalledProcessError as e:
        L.error("Return code: %s", e.returncode)

        if e.stdout:
            L.error("stdout: %s", e.stdout.strip())

        if e.stderr:
            L.error("stderr: %s", e.stderr.strip())

        raise

    if result.stdout:
        L.debug("stdout: %s", result.stdout.strip())

    if result.stderr:
        L.warning("stderr: %s", result.stderr.strip())

    return result
