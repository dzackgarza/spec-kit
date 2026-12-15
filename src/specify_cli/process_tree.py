"""Owned process groups and Windows jobs for synchronous subprocesses."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

_CREATE_SUSPENDED = 0x00000004


class ProcessTree:
    """Run a process so that it and its process group or job can be killed.

    Killing only the CLI would leave the tools it started running, still
    changing the project and holding the pipes open after the step has
    failed. On POSIX the CLI leads a new session and its process group is
    killed; on Windows it runs inside a job object that is terminated. The
    boundary is that group or job, not every descendant: a process that
    moves to another session or process group (POSIX) or breaks away from
    the job (Windows), as a daemonising helper can, survives the kill.
    A separate session also keeps the terminal's Ctrl+C from reaching the CLI
    directly: the interrupt is handled by killing the group or job.
    """

    @classmethod
    def create(
        cls,
        args: Sequence[str],
        cwd: str | None,
        *,
        env: dict[str, str] | None = None,
    ) -> ProcessTree:
        return cls(args, cwd, env=env)

    def __init__(
        self,
        args: Sequence[str],
        cwd: str | None,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        isolation: dict[str, Any] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        self.proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            **isolation,
        )
        self._job: Any = None
        if os.name == "nt":
            try:
                self._job = start_in_job(self.proc)
            except BaseException:
                self.proc.kill()
                self.proc.wait()
                for pipe in (self.proc.stdout, self.proc.stderr):
                    if pipe is not None:
                        pipe.close()
                raise

        self._lock = threading.Lock()
        self.interrupted = False

    def _send_kill(self) -> None:
        if self._job is not None:
            _windows().TerminateJobObject(self._job, 1)
        elif os.name != "nt":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            self.proc.kill()
        except OSError:
            pass

    def interrupt(self) -> None:
        """Kill the process group or job from another thread.

        The thread running the capture sees the process exit and reports the
        capture as interrupted.
        """
        with self._lock:
            self.interrupted = True
            self._send_kill()

    def kill(self) -> None:
        """Kill the process group or job, then reap the process."""
        with self._lock:
            self._send_kill()
        self.proc.wait()

    def close(self) -> None:
        with self._lock:
            if self._job is not None:
                _windows().CloseHandle(self._job)
                self._job = None


_active_lock = threading.Lock()
_active: set[ProcessTree] = set()
_cancelling = 0


def register(tree: ProcessTree) -> None:
    with _active_lock:
        _active.add(tree)
        cancelling = _cancelling > 0
    if cancelling:
        tree.interrupt()


def unregister(tree: ProcessTree) -> None:
    with _active_lock:
        _active.discard(tree)


@contextmanager
def cancel_captures() -> Iterator[None]:
    """Kill every running capture, and any that starts, until the block ends.

    Ctrl+C raises ``KeyboardInterrupt`` in the main thread only, and a captured
    CLI runs in its own session or job, so it does not receive the terminal's
    Ctrl+C either. When the main thread is interrupted while worker threads run
    captures, wait for those workers inside this block: their captures are
    killed and report ``interrupted``, and a capture that starts meanwhile is
    killed as soon as it is registered.
    """
    global _cancelling
    with _active_lock:
        _cancelling += 1
        trees = list(_active)
    try:
        for tree in trees:
            tree.interrupt()
        yield
    finally:
        with _active_lock:
            _cancelling -= 1


@contextmanager
def deferred_interrupt() -> Iterator[list[int]]:
    """Record Ctrl+C instead of raising it until cleanup is in place.

    A ``KeyboardInterrupt`` raised after ``Popen`` returned but before the code
    that kills the process on interruption would leave the CLI running in its
    own session (POSIX) or suspended outside its job (Windows). Within this
    block a SIGINT is appended to the yielded list. Only the main thread receives
    SIGINT, and only Python's default handler is replaced, so a custom or
    ignoring handler keeps its behaviour.
    """
    pending: list[int] = []
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGINT) is not signal.default_int_handler
    ):
        yield pending
        return
    previous = signal.signal(
        signal.SIGINT, lambda signum, frame: pending.append(signum)
    )
    try:
        yield pending
    finally:
        signal.signal(signal.SIGINT, previous)


_kernel32: Any = None


def _windows() -> Any:
    """Return kernel32 with the signatures the job-object helpers use."""
    global _kernel32
    if _kernel32 is None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ((wintypes.LPVOID, wintypes.LPCWSTR), wintypes.HANDLE),
            "AssignProcessToJobObject": (
                (wintypes.HANDLE, wintypes.HANDLE),
                wintypes.BOOL,
            ),
            "TerminateJobObject": ((wintypes.HANDLE, wintypes.UINT), wintypes.BOOL),
            "CreateToolhelp32Snapshot": (
                (wintypes.DWORD, wintypes.DWORD),
                wintypes.HANDLE,
            ),
            "Thread32First": ((wintypes.HANDLE, ctypes.c_void_p), wintypes.BOOL),
            "Thread32Next": ((wintypes.HANDLE, ctypes.c_void_p), wintypes.BOOL),
            "OpenThread": (
                (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD),
                wintypes.HANDLE,
            ),
            "ResumeThread": ((wintypes.HANDLE,), wintypes.DWORD),
            "CloseHandle": ((wintypes.HANDLE,), wintypes.BOOL),
        }
        for name, (argtypes, restype) in signatures.items():
            function = getattr(kernel32, name)
            function.argtypes = argtypes
            function.restype = restype
        _kernel32 = kernel32
    return _kernel32


def start_in_job(proc: subprocess.Popen) -> Any:
    """Put suspended *proc* in a new job object, then resume it.

    *proc* was created suspended, so it cannot start a descendant before it
    is in the job; every process it starts afterwards joins the job too.
    Returns the job handle. Raises OSError if any step fails.
    """
    import ctypes

    kernel32 = _windows()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel32.AssignProcessToJobObject(job, int(proc._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        resume_threads(proc.pid)
    except BaseException:
        kernel32.TerminateJobObject(job, 1)
        kernel32.CloseHandle(job)
        raise
    return job


def resume_threads(pid: int) -> None:
    """Resume the threads of the suspended process *pid*.

    ``subprocess`` closes the main thread's handle, so the thread is found
    through a thread snapshot.
    """
    import ctypes
    from ctypes import wintypes

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", wintypes.LONG),
            ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        ]

    th32cs_snapthread = 0x00000004
    thread_suspend_resume = 0x0002
    resume_failed = 0xFFFFFFFF
    invalid_handle = wintypes.HANDLE(-1).value

    kernel32 = _windows()
    snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapthread, 0)
    if not snapshot or snapshot == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    resumed = 0
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(THREADENTRY32)
        more = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                thread = kernel32.OpenThread(
                    thread_suspend_resume, False, entry.th32ThreadID
                )
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if kernel32.ResumeThread(thread) == resume_failed:
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    kernel32.CloseHandle(thread)
                resumed += 1
            more = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    if not resumed:
        raise OSError(f"Could not find the threads of process {pid} to resume.")
