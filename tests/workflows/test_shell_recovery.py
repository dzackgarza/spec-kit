"""Native frozen-shell recovery regressions."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from specify_cli.workflows.engine import RunState


SPECIFY = Path(sys.executable).with_name("specify")


def _invoke(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SPECIFY), *args],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def _run_workflow(project: Path, definition: dict) -> tuple[str, dict, bytes]:
    source = project / "recovery.yml"
    source.write_text(yaml.safe_dump(definition, sort_keys=False), encoding="utf-8")
    result = _invoke(project, "workflow", "run", str(source), "--json")
    payload = json.loads(result.stdout)
    assert result.returncode == 1, result.stderr
    assert payload["status"] == "failed", result.stdout
    frozen = source.with_name(".specify").joinpath(
        "workflows", "runs", payload["run_id"], "workflow.yml"
    ).read_bytes()
    return payload["run_id"], payload, frozen


def _load_state(project: Path, run_id: str) -> RunState:
    return RunState.load(run_id, project)


def _heartbeat_script(project: Path) -> None:
    project.joinpath("heartbeat.py").write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "target = Path(sys.argv[1])\n"
        "for _ in range(400):\n"
        "    with target.open('a') as stream:\n"
        "        stream.write('.')\n"
        "    time.sleep(0.05)\n",
        encoding="utf-8",
    )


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


def _prepare_publication(project: Path, request: pytest.FixtureRequest) -> str:
    _heartbeat_script(project)
    project.joinpath("prepare.py").write_text(
        "from pathlib import Path\n"
        "with Path('prepare-count').open('a') as stream:\n"
        "    stream.write('called\\n')\n",
        encoding="utf-8",
    )
    project.joinpath("publisher.py").write_text(
        "import json, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "project = Path(__file__).parent\n"
        "work = project / 'work'\n"
        "with (project / 'publication-attempts').open('a') as stream:\n"
        "    stream.write('attempt\\n')\n"
        "(project / 'publisher.pid').write_text(str(__import__('os').getpid()))\n"
        "heartbeat = subprocess.Popen([sys.executable, 'heartbeat.py', 'heartbeat.log'])\n"
        "(project / 'heartbeat.pid').write_text(str(heartbeat.pid))\n"
        "time.sleep(2)\n"
        "head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=work, text=True).strip()\n"
        "before = subprocess.check_output(\n"
        "    ['git', 'ls-remote', 'origin', 'refs/heads/main'], cwd=work, text=True\n"
        ").split()[0]\n"
        "reconciled = before == head\n"
        "subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/main'], cwd=work, check=True)\n"
        "after = subprocess.check_output(\n"
        "    ['git', 'ls-remote', 'origin', 'refs/heads/main'], cwd=work, text=True\n"
        ").split()[0]\n"
        "assert after == head, (after, head)\n"
        "print(json.dumps({'published': head, 'reconciled': reconciled}))\n"
        "heartbeat.terminate()\n"
        "heartbeat.wait(timeout=5)\n",
        encoding="utf-8",
    )
    for pid_name in ("publisher.pid", "heartbeat.pid"):
        request.addfinalizer(lambda path=project / pid_name: _stop_process(path))
    subprocess.run(["git", "init", "--bare", "remote.git"], cwd=project, check=True)
    subprocess.run(["git", "init", "-b", "main", "work"], cwd=project, check=True)
    work = project / "work"
    subprocess.run(["git", "config", "user.name", "Recovery Test"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.email", "recovery@example.invalid"], cwd=work, check=True)
    hooks = work / ".githooks"
    hooks.mkdir()
    hooks.joinpath("pre-push").write_text(
        "#!/bin/sh\nset -eu\ntest \"$(cat artifact)\" = \"red checkpoint\" -o \"$(cat artifact)\" = \"base\"\nprintf 'checked\\n' >> hook-count\n",
        encoding="utf-8",
    )
    hooks.joinpath("pre-push").chmod(0o755)
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=work, check=True)
    work.joinpath("artifact").write_text("base", encoding="utf-8")
    subprocess.run(["git", "add", "artifact"], cwd=work, check=True)
    base_tree = subprocess.check_output(["git", "write-tree"], cwd=work, text=True).strip()
    base = subprocess.check_output(["git", "commit-tree", base_tree], cwd=work, text=True).strip()
    subprocess.run(["git", "update-ref", "refs/heads/main", base], cwd=work, check=True)
    subprocess.run(["git", "remote", "add", "origin", str(project / "remote.git")], cwd=work, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=work, check=True)
    work.joinpath("artifact").write_text("red checkpoint", encoding="utf-8")
    subprocess.run(["git", "add", "artifact"], cwd=work, check=True)
    red_tree = subprocess.check_output(["git", "write-tree"], cwd=work, text=True).strip()
    head = subprocess.check_output(["git", "commit-tree", red_tree, "-p", base], cwd=work, text=True).strip()
    subprocess.run(["git", "update-ref", "refs/heads/main", head], cwd=work, check=True)
    return head


def _publication_definition() -> dict:
    return {
        "schema_version": "1.0",
        "workflow": {"id": "frozen-publication", "name": "Frozen publication", "version": "1.0.0"},
        "steps": [
            {"id": "prepare", "type": "shell", "run": f'"{sys.executable}" prepare.py'},
            {
                "id": "git-push-reproduce",
                "type": "shell",
                "strict": True,
                "output_format": "json",
                "timeout": 0.15,
                "env": {"SPECKIT_GIT_RUN": "{{ context.run_id }}", "SPECKIT_GIT_STEP": "git-push-reproduce"},
                "run": f'"{sys.executable}" "$SPECKIT_WORKFLOW_DIR/publisher.py"',
            },
        ],
    }


def test_resume_recovers_frozen_publication_and_reconciles_remote(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    head = _prepare_publication(tmp_path, request)
    (tmp_path / ".specify").mkdir()
    run_id, failed, frozen = _run_workflow(tmp_path, _publication_definition())
    original_log = (tmp_path / ".specify/workflows/runs" / run_id / "log.jsonl").read_bytes()
    subprocess.run(["git", "push", "origin", "HEAD:refs/heads/main"], cwd=tmp_path / "work", check=True)

    recovered = _invoke(
        tmp_path,
        "workflow",
        "resume",
        run_id,
        "--shell-timeout",
        "5",
        "--json",
    )

    assert recovered.returncode == 0, recovered.stderr
    payload = json.loads(recovered.stdout)
    assert payload["status"] == "completed", recovered.stdout
    assert payload["run_id"] == failed["run_id"]
    state = _load_state(tmp_path, run_id)
    assert state.step_results["git-push-reproduce"]["output"]["data"] == {
        "published": head,
        "reconciled": True,
    }
    assert (tmp_path / "prepare-count").read_text() == "called\n"
    assert (tmp_path / "publication-attempts").read_text() == "attempt\nattempt\n"
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    current_log = (tmp_path / ".specify/workflows/runs" / run_id / "log.jsonl").read_bytes()
    assert current_log.startswith(original_log)
    events = [
        event
        for line in current_log.splitlines()
        for event in [json.loads(line)]
        if event.get("step_id") == "git-push-reproduce"
    ]
    assert [event["event"] for event in events] == [
        "step_started",
        "step_failed",
        "step_started",
        "step_completed",
    ]
    assert events[1]["error"] == "Shell command timed out after 0.15 seconds."
    assert (tmp_path / "work/hook-count").read_text() == "checked\nchecked\nchecked\n"
    _assert_heartbeat_stopped(tmp_path)


def _attempt_definition(project: Path, second_delay: float, exit_code: int) -> dict:
    _heartbeat_script(project)
    project.joinpath("attempt.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "root = Path.cwd()\n"
        "with (root / 'attempt-count').open('a') as stream:\n"
        "    stream.write('attempt\\n')\n"
        "attempts = len((root / 'attempt-count').read_text().splitlines())\n"
        f"if attempts == 2 and {exit_code} != 0:\n"
        f"    sys.exit({exit_code})\n"
        "heartbeat = subprocess.Popen([sys.executable, 'heartbeat.py', 'heartbeat.log'])\n"
        "(root / 'heartbeat.pid').write_text(str(heartbeat.pid))\n"
        f"time.sleep({second_delay} if attempts == 2 else 2)\n"
        "heartbeat.terminate()\n"
        "heartbeat.wait(timeout=5)\n"
        "print('completed')\n",
        encoding="utf-8",
    )
    return {
        "schema_version": "1.0",
        "workflow": {"id": "recovery-outcome", "name": "Recovery outcome", "version": "1.0.0"},
        "steps": [{
            "id": "operation",
            "type": "shell",
            "timeout": 0.15,
            "run": f'"{sys.executable}" attempt.py',
        }],
    }


def test_resume_with_recovery_budget_preserves_real_command_failure(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    definition = _attempt_definition(tmp_path, 0.1, 7)
    request.addfinalizer(lambda: _stop_process(tmp_path / "heartbeat.pid"))
    (tmp_path / ".specify").mkdir()
    run_id, _, frozen = _run_workflow(tmp_path, definition)

    recovered = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "5", "--json")

    assert recovered.returncode == 1, recovered.stderr
    assert json.loads(recovered.stdout)["status"] == "failed"
    state = _load_state(tmp_path, run_id)
    assert state.step_results["operation"]["status"] == "failed"
    assert state.step_results["operation"]["output"] == {
        "exit_code": 7,
        "stdout": "",
        "stderr": "",
    }
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    _assert_heartbeat_stopped(tmp_path)


def test_resume_recovery_budget_timeout_kills_command_descendants(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    definition = _attempt_definition(tmp_path, 2, 0)
    request.addfinalizer(lambda: _stop_process(tmp_path / "heartbeat.pid"))
    (tmp_path / ".specify").mkdir()
    run_id, _, frozen = _run_workflow(tmp_path, definition)

    recovered = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "0.2", "--json")

    assert recovered.returncode == 1, recovered.stderr
    payload = json.loads(recovered.stdout)
    assert payload["status"] == "failed"
    assert payload["error"] == "Shell command timed out after 0.2 seconds."
    state = _load_state(tmp_path, run_id)
    assert state.step_results["operation"]["output"]["exit_code"] == -1
    assert (tmp_path / ".specify/workflows/runs" / run_id / "workflow.yml").read_bytes() == frozen
    _assert_heartbeat_stopped(tmp_path)


def test_recovery_budget_requires_the_failed_shell_timeout_occurrence(tmp_path: Path) -> None:
    (tmp_path / ".specify").mkdir()
    definition = {
        "schema_version": "1.0",
        "workflow": {"id": "ordinary-failure", "name": "Ordinary failure", "version": "1.0.0"},
        "steps": [{"id": "failure", "type": "shell", "run": "exit 7"}],
    }
    run_id, _, _ = _run_workflow(tmp_path, definition)
    before = _load_state(tmp_path, run_id)

    recovered = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "5", "--json")

    assert recovered.returncode == 1
    after = _load_state(tmp_path, run_id)
    assert after.status == before.status
    assert after.current_step_id == before.current_step_id
    assert after.current_step_index == before.current_step_index
    assert after.step_results == before.step_results
    assert after.execution == before.execution


def test_recovery_budget_rejects_nonpositive_duration(tmp_path: Path) -> None:
    (tmp_path / ".specify").mkdir()
    definition = {
        "schema_version": "1.0",
        "workflow": {"id": "budget-validation", "name": "Budget validation", "version": "1.0.0"},
        "steps": [{"id": "failure", "type": "shell", "run": "exit 7"}],
    }
    run_id, _, _ = _run_workflow(tmp_path, definition)
    before = _load_state(tmp_path, run_id)

    recovered = _invoke(tmp_path, "workflow", "resume", run_id, "--shell-timeout", "0", "--json")

    assert recovered.returncode == 1
    after = _load_state(tmp_path, run_id)
    assert after.status == before.status
    assert after.current_step_id == before.current_step_id
    assert after.current_step_index == before.current_step_index
    assert after.step_results == before.step_results
    assert after.execution == before.execution
