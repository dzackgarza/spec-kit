"""Native frozen-shell recovery regressions."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


SPECIFY = Path(sys.executable).with_name("specify")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "shell-recovery"


def _invoke(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SPECIFY), *args],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def _copy_fixture(project: Path, filename: str) -> Path:
    shutil.copytree(FIXTURES, project, dirs_exist_ok=True)
    return project / filename


def _start_fixture(
    project: Path,
    workflow: Path,
    *,
    delay: str = "0.1",
    exit_code: str = "0",
) -> tuple[str, bytes, bytes]:
    (project / ".specify").mkdir()
    result = _invoke(
        project,
        "workflow",
        "run",
        str(workflow),
        "--input",
        f"second_delay={delay}",
        "--input",
        f"second_exit_code={exit_code}",
        "--json",
    )
    assert result.returncode == 1, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "failed", result.stdout
    run_id = payload["run_id"]
    frozen = project.joinpath(
        ".specify/workflows/runs", run_id, "workflow.yml"
    ).read_bytes()
    log = project.joinpath(
        ".specify/workflows/runs", run_id, "log.jsonl"
    ).read_bytes()
    return run_id, frozen, log


def _stop_process(pid_file: Path) -> None:
    if not pid_file.exists():
        return
    pid = int(pid_file.read_text())
    if os.name == "posix":
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists() and stat.read_text().split()[2] != "Z":
            os.kill(pid, signal.SIGKILL)
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(1, False, pid)
    if handle:
        kernel32.TerminateProcess(handle, 1)
        kernel32.CloseHandle(handle)


def _assert_heartbeat_stopped(project: Path) -> None:
    heartbeat = project / "heartbeat.log"
    time.sleep(0.2)
    size = heartbeat.stat().st_size
    time.sleep(0.3)
    assert heartbeat.stat().st_size == size, "command descendant is still running"


def _status(project: Path, run_id: str) -> dict:
    result = _invoke(project, "workflow", "status", run_id, "--json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _resume(project: Path, run_id: str) -> dict:
    result = _invoke(project, "workflow", "resume", run_id, "--shell-timeout", "5", "--json")
    assert result.returncode in {0, 1}, result.stderr
    return json.loads(result.stdout)


def test_resume_recovers_frozen_publication_and_history(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    request.addfinalizer(lambda: _stop_process(tmp_path / "heartbeat.pid"))
    request.addfinalizer(lambda: _stop_process(tmp_path / "prepare.pid"))
    workflow = _copy_fixture(tmp_path, "publication.yml")
    run_id, frozen, original_log = _start_fixture(tmp_path, workflow)

    recovered = _resume(tmp_path, run_id)

    assert recovered["status"] == "completed", recovered
    assert recovered["current_step_id"] == "git-push-reproduce"
    assert (tmp_path / "attempt-count").read_text().splitlines() == ["attempt", "attempt"]
    assert (tmp_path / "prepare-count").read_text() == "called\n"
    assert json.loads((tmp_path / "operation-outcome.json").read_text()) == {
        "attempts": 2,
        "exit_code": 0,
    }
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    current_log = (tmp_path / ".specify/workflows/runs" / run_id / "log.jsonl").read_bytes()
    assert current_log.startswith(original_log)
    events = [json.loads(line) for line in current_log.splitlines()]
    lifecycle = [event for event in events if event.get("step_id") == "git-push-reproduce"]
    assert [event["event"] for event in lifecycle] == [
        "step_started",
        "step_completed",
        "step_failed",
        "step_started",
        "step_completed",
    ]
    assert lifecycle[1]["status"] == "failed"
    assert lifecycle[2]["error"] == "Shell command timed out after 0.15 seconds."
    _assert_heartbeat_stopped(tmp_path)


def test_resume_with_recovery_budget_preserves_real_command_failure(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    request.addfinalizer(lambda: _stop_process(tmp_path / "heartbeat.pid"))
    workflow = _copy_fixture(tmp_path, "operation.yml")
    run_id, frozen, _ = _start_fixture(tmp_path, workflow, delay="0.1", exit_code="7")

    recovered = _resume(tmp_path, run_id)

    assert recovered["status"] == "failed", recovered
    assert (tmp_path / "attempt-count").read_text().splitlines() == ["attempt", "attempt"]
    assert json.loads((tmp_path / "operation-outcome.json").read_text()) == {
        "attempts": 2,
        "exit_code": 7,
    }
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    _assert_heartbeat_stopped(tmp_path)


def test_resume_recovery_budget_timeout_kills_command_descendants(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    request.addfinalizer(lambda: _stop_process(tmp_path / "heartbeat.pid"))
    workflow = _copy_fixture(tmp_path, "operation.yml")
    run_id, frozen, _ = _start_fixture(tmp_path, workflow, delay="2", exit_code="0")

    result = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "0.2", "--json")

    assert result.returncode == 1, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "failed"
    assert payload["error"] == "Shell command timed out after 0.2 seconds."
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    _assert_heartbeat_stopped(tmp_path)


def test_recovery_budget_requires_the_failed_shell_timeout_occurrence(tmp_path: Path) -> None:
    workflow = _copy_fixture(tmp_path, "non-timeout.yml")
    run_id, _, _ = _start_fixture(tmp_path, workflow)
    before = _status(tmp_path, run_id)

    result = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "5", "--json")

    assert result.returncode == 1
    assert _status(tmp_path, run_id) == before


def test_recovery_budget_rejects_nonpositive_duration(tmp_path: Path) -> None:
    workflow = _copy_fixture(tmp_path, "non-timeout.yml")
    run_id, _, _ = _start_fixture(tmp_path, workflow)
    before = _status(tmp_path, run_id)

    result = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "0", "--json")

    assert result.returncode == 1
    assert _status(tmp_path, run_id) == before
