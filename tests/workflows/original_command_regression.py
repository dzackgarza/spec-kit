from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


RUN_ID = "e57ad968"
RED = "052f6bc7c23a5d7c6ade8ada76af37e16f9a7c66"
BASE = "51329d711a1261f0702faf48ea956680e9f1d8d9"
EXPECTED_STATE = "cc2b3fb722aec40c9742a5704bcfd4f4fcc6771c013b7d2b933c1812c953a33b"
EXPECTED_GRAPH = "fab2edfcd04b090da2fc3e7707ff88f98de300e38850a2242653d9d9e25ac78f"
EXPECTED_COMMAND = 'python3 "$SPECKIT_WORKFLOW_DIR/git-stage.py" push'
ORIGINAL_RUN = (
    Path(
        "/home/dzack/gitclones/.worktrees/sagemath-mypy-plugin-16/.specify/workflows/runs"
    )
    / RUN_ID
)
CONSUMER_REPO = Path("/home/dzack/gitclones/.worktrees/sagemath-mypy-plugin-16")
REPOSITORY = Path(__file__).resolve().parents[2]
FIXTURES = REPOSITORY / "tests/fixtures/shell-recovery"
SOURCE_SPECIFY = REPOSITORY / ".venv/bin/specify"
INSTALLED_SPECIFY = Path("/home/dzack/.local/bin/specify")
HOOKS = Path("/home/dzack/.config/git/hooks")
ORIGIN = "ssh://git@github.com/dzackgarza/sagemath-mypy-plugin.git"
ROOT = Path(
    tempfile.mkdtemp(
        prefix="42162291-e57-original-", dir="/dev/shm/opencode-orchestrator"
    )
)
STATE_LOG = ROOT / "result.json"
BEFORE_LOG = ROOT / "before.log"
AFTER_LOG = ROOT / "after.log"
EXPECTED_PUBLICATION = ROOT / "published-revision.txt"
REMOTE_READBACK = ROOT / "remote-readback.txt"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def invoke(
    run: Path, command: list[str], log: Path
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command, cwd=run, capture_output=True, text=True, timeout=60
    )
    log.write_text(
        f"command: {command}\nexit: {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return result


def ordinary_descendants() -> list[str]:
    process = subprocess.Popen(
        ["ps", "-eo", "pid=,ppid=,stat=,args="],
        stdout=subprocess.PIPE,
        text=True,
    )
    stdout, _ = process.communicate(timeout=5)
    assert process.returncode == 0
    rows = [line.split(None, 3) for line in stdout.splitlines()]
    return sorted(
        " ".join(row)
        for row in rows
        if int(row[1]) == os.getpid()
        and int(row[0]) != process.pid
        and not row[2].startswith("Z")
    )


libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(36, 1, 0, 0, 0) == 0, ctypes.get_errno()
original_state = (ORIGINAL_RUN / "state.json").read_bytes()
original_graph = (ORIGINAL_RUN / "workflow.yml").read_bytes()
original_log = (ORIGINAL_RUN / "log.jsonl").read_bytes()
assert digest(ORIGINAL_RUN / "state.json") == EXPECTED_STATE
assert digest(ORIGINAL_RUN / "workflow.yml") == EXPECTED_GRAPH
assert SOURCE_SPECIFY.is_file()
assert INSTALLED_SPECIFY.is_file()
assert HOOKS.joinpath("pre-push").is_file()
assert FIXTURES.joinpath("git-ssh-proxy").is_file()
assert FIXTURES.joinpath("git-lfs-auth.py").is_file()
(ROOT / "before-state.json").write_bytes(original_state)
(ROOT / "before-workflow.yml").write_bytes(original_graph)
(ROOT / "before-log.jsonl").write_bytes(original_log)
run = ROOT / "consumer"
run_dir = run / ".specify/workflows/runs" / RUN_ID
run_dir.parent.mkdir(parents=True)
shutil.copytree(ORIGINAL_RUN, run_dir, ignore=shutil.ignore_patterns("hook-tools"))
graph = (run_dir / "workflow.yml").read_bytes()
log_before = (run_dir / "log.jsonl").read_bytes()
assert graph == original_graph
assert log_before == original_log
assert f'run: {EXPECTED_COMMAND}'.encode() in graph
before = invoke(
    run,
    [
        str(INSTALLED_SPECIFY),
        "workflow",
        "resume",
        RUN_ID,
        "--shell-timeout",
        "5",
        "--json",
    ],
    BEFORE_LOG,
)
assert before.returncode == 2, (before.stdout, before.stderr)
assert "No such option: --shell-timeout" in before.stderr
assert (run_dir / "workflow.yml").read_bytes() == graph
assert (run_dir / "log.jsonl").read_bytes() == log_before
assert (run_dir / "state.json").read_bytes() == original_state

remote = ROOT / "remote.git"
subprocess.run(["git", "init", "--bare", str(remote)], check=True)
work = run
common = Path(
    git(CONSUMER_REPO, "rev-parse", "--path-format=absolute", "--git-common-dir")
)
subprocess.run(["git", "init", "-b", "main", str(work)], check=True)
(work / ".git/objects/info").mkdir(parents=True, exist_ok=True)
alternates = str(common / "objects") + "\n"
(work / ".git/objects/info/alternates").write_text(alternates)
(remote / "objects/info/alternates").write_text(alternates)
git(work, "config", "user.name", "Original command regression")
git(work, "config", "user.email", "e57-original@example.invalid")
git(work, "config", "core.hooksPath", str(HOOKS))
git(work, "config", "speckit.nativeGit", "true")
git(work, "update-ref", "refs/heads/main", RED)
git(work, "read-tree", "-m", "-u", "HEAD")
git(work, "remote", "add", "origin", ORIGIN)
git(remote, "update-ref", "refs/heads/main", BASE)
assert git(remote, "rev-parse", "refs/heads/main") == BASE
assert git(work, "rev-parse", "HEAD") == RED
assert git(work, "rev-list", "--parents", "-n", "1", "HEAD") == f"{RED} {BASE}"
shutil.copyfile(FIXTURES / "original-command-justfile", run / "justfile")
os.environ["BARE_REPO"] = str(remote)
os.environ["GIT_SSH_COMMAND"] = str(FIXTURES / "git-ssh-proxy")

after = invoke(
    run,
    [
        str(SOURCE_SPECIFY),
        "workflow",
        "resume",
        RUN_ID,
        "--shell-timeout",
        "5",
        "--json",
    ],
    AFTER_LOG,
)
assert after.returncode == 0, (after.stdout, after.stderr)
status = json.loads(after.stdout)
assert status["status"] == "paused", status
assert status["gate"]["step_id"] == "product-ideation", status
recovered_state = json.loads((run_dir / "state.json").read_bytes())
completed_commit = recovered_state["step_results"]["git-commit-reproduce"]
assert completed_commit == json.loads(original_state)["step_results"][
    "git-commit-reproduce"
]
completed_push = recovered_state["step_results"]["git-push-reproduce"]
assert completed_push["status"] == "completed"
assert completed_push["error"] is None
assert completed_push["output"]["exit_code"] == 0
assert completed_push["output"]["data"] == {"published": RED}
push_stderr = completed_push["output"]["stderr"]
assert "pre-push: checks took " in push_stderr
assert "Push syntax: 0 file(s) checked; 0 syntax error(s); 1 file(s) not checked; 0 environment failure(s)." in push_stderr
assert f"{BASE[:7]}..{RED[:7]}  HEAD -> main" in push_stderr
assert git(work, "remote", "get-url", "--push", "origin") == ORIGIN
assert git(work, "config", "--get", "core.hooksPath") == str(HOOKS)
assert (work / ".git/objects/info/alternates").read_text() == alternates
assert (remote / "objects/info/alternates").read_text() == alternates
assert git(work, "rev-parse", "HEAD") == RED
assert git(work, "rev-list", "--count", f"{BASE}..{RED}") == "1"
remote_revision = git(remote, "rev-parse", "refs/heads/main")
assert remote_revision == RED, remote_revision
remote_parents = git(remote, "rev-list", "--parents", "-n", "1", "main")
assert remote_parents == f"{RED} {BASE}"
remote_distance = git(remote, "rev-list", "--count", f"{BASE}..main")
assert remote_distance == "1"
assert git(remote, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/main"
EXPECTED_PUBLICATION.write_text(remote_revision + "\n")
REMOTE_READBACK.write_text(
    f"main={remote_revision}\nparents={remote_parents}\ndistance={remote_distance}\n"
)
logs = (run_dir / "log.jsonl").read_bytes()
assert logs.startswith(log_before)
assert (run_dir / "workflow.yml").read_bytes() == graph
(ROOT / "after-state.json").write_bytes((run_dir / "state.json").read_bytes())
(ROOT / "after-workflow.yml").write_bytes(graph)
(ROOT / "after-log.jsonl").write_bytes(logs)
new_events = [json.loads(line) for line in logs[len(log_before) :].splitlines()]
push_events = [
    event for event in new_events if event.get("step_id") == "git-push-reproduce"
]
assert [event["event"] for event in push_events] == ["step_started", "step_completed"]
assert [
    event for event in new_events if event.get("step_id") == "git-commit-reproduce"
] == []
survivors = ordinary_descendants()
assert survivors == [], survivors
assert (ORIGINAL_RUN / "state.json").read_bytes() == original_state
assert (ORIGINAL_RUN / "workflow.yml").read_bytes() == original_graph
assert (ORIGINAL_RUN / "log.jsonl").read_bytes() == original_log
result = {
    "before": {
        "exit_code": before.returncode,
        "stderr": before.stderr,
        "graph_unchanged": True,
        "log_unchanged": True,
        "state_unchanged": True,
    },
    "after": {
        "exit_code": after.returncode,
        "status": status["status"],
        "gate": status["gate"]["step_id"],
        "command": EXPECTED_COMMAND,
        "push_exit_code": completed_push["output"]["exit_code"],
        "pre_push_hook_ran": True,
        "published_revision": remote_revision,
        "published_parent": BASE,
        "published_distance": int(remote_distance),
        "remote_url": ORIGIN,
        "native_event_names": [event["event"] for event in push_events],
        "replayed_commit_events": [],
        "ordinary_surviving_descendants": survivors,
        "graph_sha256": hashlib.sha256(graph).hexdigest(),
        "previous_log_preserved": True,
        "completed_commit_preserved": True,
    },
    "specify_before": str(INSTALLED_SPECIFY),
    "specify_after": str(SOURCE_SPECIFY),
    "original_state_sha256": EXPECTED_STATE,
    "original_graph_sha256": EXPECTED_GRAPH,
    "original_artifacts_unchanged": True,
    "worktree": str(ROOT),
}
STATE_LOG.write_text(json.dumps(result, indent=2))
print(json.dumps(result, indent=2))
