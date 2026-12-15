import logging
from subprocess import CalledProcessError  # ruff: ignore[suspicious-subprocess-import]
from unittest.mock import Mock, patch

import pytest

from obi_one.utils import process as test_module


def test_run_success_logs_and_returns(tmp_path, caplog):
    mock_result = Mock()
    mock_result.stdout = "hello\n"
    mock_result.stderr = "warn\n"
    custom_env = {"FOO": "bar"}

    with (
        patch("obi_one.utils.process.subprocess.run", return_value=mock_result) as mock_run,
        caplog.at_level(logging.DEBUG),
    ):
        result = test_module.run_and_log(["echo", "hello"], cwd=tmp_path, env=custom_env)

    mock_run.assert_called_once_with(
        ["echo", "hello"],
        check=True,
        capture_output=True,
        text=True,
        shell=False,
        cwd=tmp_path,
        env=custom_env,
    )

    assert result == mock_result

    assert "Command: echo hello" in caplog.text
    assert "stdout: hello" in caplog.text
    assert "stderr: warn" in caplog.text


def test_run_success_no_output(tmp_path, caplog):
    mock_result = Mock()
    mock_result.stdout = ""
    mock_result.stderr = ""

    with (
        patch("obi_one.utils.process.subprocess.run", return_value=mock_result),
        caplog.at_level(logging.DEBUG),
    ):
        test_module.run_and_log(["echo", "hi"], cwd=tmp_path)

    # should log command but no stdout/stderr logs
    assert "Command: echo hi" in caplog.text
    assert "stdout:" not in caplog.text
    assert "stderr:" not in caplog.text


def test_run_failure_logs_and_raises(caplog):
    error = CalledProcessError(
        returncode=1,
        cmd=["false"],
        output="out\n",
        stderr="err\n",
    )

    with (
        patch("obi_one.utils.process.subprocess.run", side_effect=error),
        caplog.at_level(logging.ERROR),
        pytest.raises(CalledProcessError),
    ):
        test_module.run_and_log(["false"])

    assert "Return code: 1" in caplog.text
    assert "stdout: out" in caplog.text
    assert "stderr: err" in caplog.text


def test_run_failure_no_output_logs(caplog):
    error = CalledProcessError(
        returncode=2,
        cmd=["fail"],
        output="",
        stderr="",
    )

    with (
        patch("obi_one.utils.process.subprocess.run", side_effect=error),
        caplog.at_level(logging.ERROR),
        pytest.raises(CalledProcessError),
    ):
        test_module.run_and_log(["fail"])

    assert "Return code: 2" in caplog.text
    assert "stdout:" not in caplog.text
    assert "stderr:" not in caplog.text


@pytest.mark.parametrize("job_cpus", ["16", "1"])
def test_available_cpus_from_job_cpus(monkeypatch, job_cpus):
    monkeypatch.setenv("JOB_CPUS", job_cpus)
    monkeypatch.setattr(test_module.os, "sched_getaffinity", lambda _pid: {0, 1}, raising=False)

    assert test_module.available_cpus() == int(job_cpus)


@pytest.mark.parametrize("job_cpus", [None, ""])
def test_available_cpus_from_affinity(monkeypatch, job_cpus):
    if job_cpus is None:
        monkeypatch.delenv("JOB_CPUS", raising=False)
    else:
        monkeypatch.setenv("JOB_CPUS", job_cpus)
    monkeypatch.setattr(test_module.os, "sched_getaffinity", lambda _pid: {0, 1, 2}, raising=False)
    monkeypatch.setattr(test_module.os, "cpu_count", lambda: 64)

    assert test_module.available_cpus() == 3


@pytest.mark.parametrize(("cpu_count", "expected"), [(8, 8), (None, 1)])
def test_available_cpus_without_affinity(monkeypatch, cpu_count, expected):
    monkeypatch.delenv("JOB_CPUS", raising=False)
    monkeypatch.delattr(test_module.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(test_module.os, "cpu_count", lambda: cpu_count)

    assert test_module.available_cpus() == expected
