"""G4: every path through sandbox.py, the code that runs your tests' processes, stops them, and removes what they
leave. What CI's coverage found untested were the ways it fails: a process that ends between two looks, a file that
goes, or can't be read, while a folder is removed, a proxy with no thread to spare. Each one is met here, and each
ends quietly, without a traceback and without leaving anything behind."""

from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from llmproof import sandbox
from test_limits import _gone, _kill

DAY = 24 * 3600
NO_SUCH_PROCESS = 2**31 - 3  # never a process's number: Windows' are multiples of 4, Linux's and macOS's far smaller


def _link(target: Path, link: Path) -> None:
    """A link to a folder: a junction on Windows, which needs no special permission there; a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _made(tmp_path: Path) -> Path:
    """A folder named as llmproof names those it makes for a check: it removes nothing that is not inside one."""
    folder = tmp_path / "llmproof-for_test"
    folder.mkdir(exist_ok=True)
    return folder


def _abandoned(folder: Path, hours: float) -> Path:
    """What a killed run leaves: its workspace, unchanged for ``hours``, with the lock and the proxy gone with the
    process."""
    ws = sandbox.Workspace(parent=folder)
    ws._lock.close()
    ws.proxy.close()
    when = time.time() - hours * 3600
    for path in sorted(ws.dir.rglob("*"), reverse=True) + [ws.dir]:
        os.utime(path, (when, when))
    return ws.dir


class _Entry:
    """A folder entry that changed after the listing: the file went, or it can't be looked at any more."""

    def __init__(self, entry, how: str):
        self.name, self.path, self._how = entry.name, entry.path, how

    def stat(self, follow_symlinks: bool = True):
        if self._how == "goes":  # another program removed it just after the listing
            os.unlink(self.path)
            raise FileNotFoundError(2, "No such file or directory", self.path)
        raise PermissionError(13, "Permission denied", self.path)


def _listings_change(monkeypatch, changes: dict) -> None:
    """Each folder listing from here on has the entries named in ``changes`` change after it is made."""
    real = os.scandir

    def scandir(path="."):
        return [_Entry(entry, changes[entry.name]) if entry.name in changes else entry for entry in real(path)]

    monkeypatch.setattr(os, "scandir", scandir)


# Running processes and stopping them


class _Breaks:
    """A pipe that gives some output, then fails, as one a process left behind can."""

    def __init__(self, error: Exception):
        self.parts, self.error = [b"partial output\n"], error

    def read1(self, size: int = -1) -> bytes:
        if self.parts:
            return self.parts.pop()
        raise self.error


@pytest.mark.parametrize("error", [OSError(32, "Broken pipe"), ValueError("I/O operation on closed file")])
def test_output_that_can_no_longer_be_read_keeps_what_came_before(error):
    tail = sandbox._Tail(_Breaks(error))
    tail.join(timeout=5)
    assert not tail.is_alive() and tail.text() == "partial output\n"


def test_no_process_starts_once_llmproof_is_being_stopped(tmp_path, monkeypatch):
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(sandbox, "_stopping", stopping)  # as stop_all() leaves it after Ctrl+C: for this test only

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    run = sandbox.run([sys.executable, "--version"], tmp_path, dict(os.environ), 30)
    assert run == sandbox.Run(None, "llmproof was stopped", 0.0)  # nothing ran, for no time


def test_no_agent_is_asked_once_llmproof_is_being_stopped(tmp_path, monkeypatch):
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(sandbox, "_stopping", stopping)  # as stop_all() leaves it after Ctrl+C: for this test only

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    run = sandbox.ask([sys.executable, "--version"], tmp_path, dict(os.environ), "write checks", 30)
    assert run == sandbox.Run(None, "llmproof was stopped", 0.0)  # nothing ran, for no time


def test_an_agent_reads_its_prompt_on_stdin_and_one_that_never_answers_is_stopped(tmp_path):
    (tmp_path / "agent.py").write_text("import sys\n\nsys.stdout.write(sys.stdin.read().upper())\n"
                                       "sys.stderr.write('signed in')\n", encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    run = sandbox.ask([sys.executable, "agent.py"], tmp_path, env, "write checks \u2014 for \u20ac5", 60)
    assert run.code == 0 and run.output == "WRITE CHECKS \u2014 FOR \u20ac5" + sandbox.ASKED + "signed in"
    pid_file = tmp_path / "pid.txt"
    (tmp_path / "sleeper.py").write_text("import os\nimport sys\nimport time\n\nwith open(sys.argv[1], 'w') as fh:\n"
                                         "    fh.write(str(os.getpid()))\ntime.sleep(300)\n", encoding="utf-8")
    started = time.monotonic()
    late = sandbox.ask([sys.executable, "sleeper.py", str(pid_file)], tmp_path, env, "write checks", 10)
    assert late.timed_out and time.monotonic() - started < 60, "it went on past its time limit"
    assert _gone(int(pid_file.read_text(encoding="utf-8"))) and not sandbox._live


def test_an_agent_that_has_answered_leaves_no_pipe_open(tmp_path, monkeypatch):
    # ask closes the pipes it read the answer from as it returns, as run does, rather than leaving them for the
    # garbage collector: with warnings as errors, that failed whichever test it ran in (run 50029390412).
    started = []
    popen = subprocess.Popen

    def kept(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(sandbox.subprocess, "Popen", kept)
    (tmp_path / "agent.py").write_text("import sys\n\nsys.stdout.write(sys.stdin.read())\n", encoding="utf-8")
    run = sandbox.ask([sys.executable, "agent.py"], tmp_path, dict(os.environ), "write checks", 60)
    agents = [p for p in started if p.args == [sys.executable, "agent.py"]]  # on macOS, ps too: see _marked
    assert run.code == 0 and run.output == "write checks" + sandbox.ASKED and len(agents) == 1
    assert agents[0].stdout.closed and agents[0].stderr.closed


def test_a_prompt_an_agent_stops_reading_is_dropped_quietly():
    class Closed:  # the agent ended, or closed its stdin, before taking the prompt
        def write(self, data):
            raise BrokenPipeError(32, "Broken pipe")

        def close(self):
            raise AssertionError("never reached")

    sandbox._feed(Closed(), b"write checks")  # no error here: what the agent printed, and its exit code, say why


def test_ctrl_c_ends_a_run_that_is_going_there_and_then(tmp_path, monkeypatch):
    # cli's Ctrl+C handler calls stop_all() while a run waits on its process (on Windows, from a thread the console
    # starts, which coverage doesn't follow): the run ends at once, not at its time limit, and its process with it.
    monkeypatch.setattr(sandbox, "_stopping", threading.Event())  # stop_all() sets it: for this test only
    pid_file = tmp_path / "pid.txt"
    (tmp_path / "sleeper.py").write_text("import os\nimport sys\nimport time\n\nwith open(sys.argv[1], 'w') as fh:\n"
                                         "    fh.write(str(os.getpid()))\ntime.sleep(300)\n", encoding="utf-8")
    ended: list = []
    going = threading.Thread(target=lambda: ended.append(
        sandbox.run([sys.executable, "sleeper.py", str(pid_file)], tmp_path, dict(os.environ), 120)), daemon=True)
    going.start()
    deadline = time.monotonic() + 60
    while not (sandbox._live and pid_file.exists() and pid_file.read_text(encoding="utf-8")):
        assert time.monotonic() < deadline, "the run never started"
        time.sleep(0.1)
    pid = int(pid_file.read_text(encoding="utf-8"))
    asked = time.monotonic()
    sandbox.stop_all()
    going.join(timeout=60)
    assert not going.is_alive() and time.monotonic() - asked < 30, "the run went on to its time limit"
    assert ended[0].code not in (0, None) and _gone(pid) and not sandbox._live


class _Gone:
    """A run's process that ends between llmproof's looks: still running when asked, gone when killed, and never
    reaped in time."""

    pid = NO_SUCH_PROCESS

    def poll(self):
        return None

    def kill(self):
        raise ProcessLookupError(3, "No such process")

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired("gone", timeout)


def test_stopping_a_run_whose_process_already_ended_never_fails(monkeypatch):
    monkeypatch.setattr(sandbox, "_marked", lambda token: [NO_SUCH_PROCESS])  # on POSIX: one that left as it was found
    started = time.monotonic()
    sandbox._stop(_Gone(), None, "0123456789abcdef")
    assert time.monotonic() - started < 10


STARTS_A_CHILD = '''import subprocess
import sys
import time
from pathlib import Path

child = subprocess.Popen([sys.executable, str(Path(__file__).with_name("sleeper.py"))])
print(child.pid, flush=True)
time.sleep(120)
'''


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill is Windows's; POSIX ends a run's process group")
def test_a_run_windows_gives_no_job_still_ends_with_everything_it_started(tmp_path, monkeypatch):
    # Windows can refuse a job object (before Windows 8, a process already in a job could join no other): the
    # run's process and everything it started are then ended with taskkill.
    monkeypatch.setattr(sandbox, "_windows_job", lambda pid, memory_mb=0: None)
    (tmp_path / "sleeper.py").write_text("import time\n\ntime.sleep(120)\n", encoding="utf-8")
    (tmp_path / "starts_a_child.py").write_text(STARTS_A_CHILD, encoding="utf-8")
    run = sandbox.run([sys.executable, str(tmp_path / "starts_a_child.py")], tmp_path, dict(os.environ), 5)
    pid = int(run.output.split()[0])
    try:
        assert run.timed_out and _gone(pid), f"pid {pid} outlived the run"
    finally:
        _kill(pid)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows's")
def test_a_job_windows_will_not_give_a_process_is_closed_and_none_is_used():
    assert sandbox._windows_job(0) is None  # Windows never opens process 0, the System Idle Process


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux finds a run's processes in /proc")
def test_without_a_readable_proc_no_process_is_taken_for_a_runs(monkeypatch):
    def unreadable(path="."):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(os, "scandir", unreadable)
    assert sandbox._marked("0123456789abcdef") == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS finds a run's processes with ps")
def test_without_ps_no_process_is_taken_for_a_runs(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "ps")

    monkeypatch.setattr(subprocess, "run", missing)
    assert sandbox._marked("0123456789abcdef") == []


def test_the_projects_virtualenv_runs_its_tests_unless_one_is_active_or_named(tmp_path, monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    inside = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert sandbox.find_python(tmp_path) == sys.executable  # no virtualenv: the one llmproof runs in
    for venv in (tmp_path / ".venv", tmp_path / "active"):
        (venv / inside).parent.mkdir(parents=True)
        (venv / inside).write_bytes(b"")
    assert sandbox.find_python(tmp_path) == str(tmp_path / ".venv" / inside)
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "active"))
    assert sandbox.find_python(tmp_path) == str(tmp_path / "active" / inside)
    assert sandbox.find_python(tmp_path, "python3.12") == "python3.12"  # --python


# llmproof's own files


def test_llmproofs_own_files_are_never_written_into_a_linked_folder(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link(elsewhere, tmp_path / "findings")
    with pytest.raises(OSError, match="symbolic link or a junction"):
        sandbox.write_own(tmp_path / "findings" / "last.json", "{}")
    assert list(elsewhere.iterdir()) == []


def test_a_write_that_fails_raises_its_own_error_even_when_its_temporary_file_cannot_go(tmp_path, monkeypatch):
    def refuse_replace(src, dst, *args, **kwargs):
        raise PermissionError(13, "Access is denied", str(dst))

    def refuse_unlink(path, *args, **kwargs):  # as an antivirus scanner holding the new file would
        raise PermissionError(13, "in use", str(path))

    monkeypatch.setattr(os, "replace", refuse_replace)
    monkeypatch.setattr(os, "unlink", refuse_unlink)
    with pytest.raises(PermissionError) as raised:
        sandbox.write_own(tmp_path / "last.json", "{}")
    monkeypatch.undo()
    assert raised.value.filename == str(tmp_path / "last.json")  # the write's error, not the cleanup's
    assert not (tmp_path / "last.json").exists()


def test_a_lock_that_cannot_be_opened_counts_as_in_use_and_a_missing_one_as_free(tmp_path):
    older = tmp_path / "older"  # from an llmproof older than the lock: nothing can hold it
    older.mkdir()
    assert sandbox._in_use(older) is False
    odd = tmp_path / "odd"
    (odd / sandbox._LOCK).mkdir(parents=True)  # it can't be opened, so the folder is not llmproof's to judge
    assert sandbox._in_use(odd) is True


# Removing folders


def test_a_file_that_went_by_itself_is_no_problem(tmp_path):
    problems: list[str] = []
    sandbox._retry(os.unlink, str(tmp_path / "gone.txt"), problems)
    assert problems == [] and sandbox.remove_tree(_made(tmp_path) / "gone") == []


@pytest.mark.skipif(os.name != "nt", reason="the extended-length form is Windows's")
def test_a_folder_given_in_windows_long_form_is_removed_without_a_second_prefix(tmp_path):
    folder = _made(tmp_path) / "deep"
    (folder / "inner").mkdir(parents=True)
    assert sandbox._long(sandbox._EXTENDED + str(folder)) == sandbox._EXTENDED + str(folder)
    assert sandbox.remove_tree(Path(sandbox._EXTENDED + str(folder))) == [] and not folder.exists()


def test_a_file_that_cannot_be_removed_is_reported_after_a_short_wait(tmp_path, monkeypatch):
    path = tmp_path / "held.txt"
    path.write_text("x", encoding="utf-8")

    def refuse(target, *args, **kwargs):  # held open by another program, which no permission change helps
        raise PermissionError(13, "in use", str(target))

    monkeypatch.setattr(os, "chmod", refuse)
    problems: list[str] = []
    started = time.monotonic()
    sandbox._retry(refuse, str(path), problems)
    assert problems == [f"{path}: in use"] and time.monotonic() - started < 2.0


def test_an_entry_that_cannot_be_looked_at_is_reported_and_left(tmp_path, monkeypatch):
    folder = _made(tmp_path) / "private"
    folder.mkdir()
    real = os.lstat

    def refuse(path, *args, **kwargs):
        if os.path.basename(str(path)) == "private":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", refuse)
    problems = sandbox.remove_tree(folder)
    monkeypatch.undo()
    assert problems == [f"{folder}: Permission denied"] and folder.exists()


def _refuse_listing(monkeypatch, name: str, times: int) -> list[str]:
    """The folder called ``name`` can't be listed, the first ``times`` times it is asked. Returns the refusals."""
    real, refused = os.scandir, []

    def scandir(path="."):
        if os.path.basename(str(path)) == name and len(refused) < times:
            refused.append(str(path))
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return refused


def test_a_folder_that_cannot_be_listed_is_made_readable_and_removed(tmp_path, monkeypatch):
    folder = _made(tmp_path) / "unreadable"
    (folder / "inner").mkdir(parents=True)
    (folder / "inner" / "data.json").write_text("{}", encoding="utf-8")
    refused = _refuse_listing(monkeypatch, "unreadable", 1)  # as a folder without read permission is, until given it
    assert sandbox.remove_tree(folder) == [] and refused and not folder.exists()


def test_a_folder_that_can_never_be_listed_is_reported_and_left(tmp_path, monkeypatch):
    folder = _made(tmp_path) / "unreadable"
    folder.mkdir()
    _refuse_listing(monkeypatch, "unreadable", 2)
    problems = sandbox.remove_tree(folder)
    monkeypatch.undo()
    assert problems == [f"{folder}: Permission denied"] and folder.exists()


def test_entries_that_go_or_cannot_be_looked_at_after_the_listing_are_still_dealt_with(tmp_path, monkeypatch):
    folder = _made(tmp_path) / "run-1"
    folder.mkdir()
    for name in ("goes.json", "hidden.json", "plain.json"):
        (folder / name).write_text("{}", encoding="utf-8")
    _listings_change(monkeypatch, {"goes.json": "goes", "hidden.json": "denied"})
    assert sandbox._links_in(folder) == []
    (folder / "goes.json").write_text("{}", encoding="utf-8")  # back again for the removal
    assert sandbox.remove_tree(folder) == [] and not folder.exists()


def test_a_workspace_whose_entries_change_mid_removal_is_still_removed(tmp_path, monkeypatch):
    ws = sandbox.Workspace(parent=tmp_path)
    for name in ("goes.json", "hidden.json"):
        (ws.dir / name).write_text("{}", encoding="utf-8")
    _listings_change(monkeypatch, {"goes.json": "goes", "hidden.json": "denied"})
    assert ws.cleanup() == [] and not ws.dir.exists()


def test_llmproof_removes_nothing_that_is_not_inside_a_folder_it_made(tmp_path, monkeypatch):
    # One bug planted in _remove_workspace, `top = None`, made it list the current folder (os.scandir(None) does),
    # and the cleanup removed all a checkout held, .git among it (mutmut runs 50044407077 and 50800189864).
    # Only this test's folder counts as llmproof's: run by llmproof, its tmp_path is inside a workspace already.
    monkeypatch.setattr(sandbox, "_NAME", re.compile("llmproof-for_test"))
    mine = tmp_path / "mine"
    (mine / "src").mkdir(parents=True)
    (mine / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    not_made = [mine,  # a folder of yours
                Path("llmproof-for_test"),  # named as llmproof's own, but not given in full
                _made(tmp_path) / ".." / "mine"]  # given through one of llmproof's own, then out of it again
    for folder in not_made:
        refusal = f"{folder}: not a folder llmproof made; llmproof removes nothing else"
        assert sandbox.remove_tree(folder) == [refusal] and sandbox._remove_workspace(folder) == [refusal]
    assert (mine / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    for path in (None, "llmproof-for_test"):  # never the current folder, which os.scandir lists when given None
        with pytest.raises((TypeError, ValueError)) as refused:
            sandbox._list(path)
    assert str(refused.value) == "llmproof lists only a folder given in full, never the current one: 'llmproof-for_test'"
    inside = _made(tmp_path) / "run-1" / "tmp"
    inside.mkdir(parents=True)
    assert sandbox._made_here(inside) and sandbox.remove_tree(inside) == [] and not inside.exists()
    assert sandbox._made_here(sandbox._EXTENDED + str(inside)) is (os.name == "nt")  # Windows's long form, in full there


def test_a_workspace_that_is_gone_or_cannot_be_listed(tmp_path, monkeypatch):
    assert sandbox._remove_workspace(tmp_path / "llmproof-gone1234") == []
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        _refuse_listing(monkeypatch, ws.dir.name, 1)
        assert sandbox._remove_workspace(ws.dir) == [f"{ws.dir}: Permission denied"]
        monkeypatch.undo()
    finally:
        assert ws.cleanup() == [] and not ws.dir.exists()


# The sweep of what killed runs left


def test_the_sweep_removes_at_most_its_limit_oldest_names_first(tmp_path):
    left = sorted(_abandoned(tmp_path, 48) for _ in range(3))
    assert sandbox.sweep(tmp_path, older_than=DAY, limit=2) == left[:2]
    assert [path.exists() for path in left] == [False, False, True]
    assert sandbox.sweep(tmp_path, older_than=DAY) == left[2:]


def test_the_sweep_of_a_folder_that_is_missing_or_not_its_to_judge_removes_nothing(tmp_path, monkeypatch):
    assert sandbox.sweep(tmp_path / "missing", older_than=DAY) == []
    old = _abandoned(tmp_path, 48)
    monkeypatch.setattr(sandbox, "_sweepable", lambda folder: False)  # on Windows: outside your own profile
    assert sandbox.sweep(tmp_path, older_than=DAY) == [] and old.exists()
    monkeypatch.undo()
    assert sandbox.sweep(tmp_path, older_than=DAY) == [old]


@pytest.mark.skipif(os.name != "nt", reason="POSIX checks each folder's owner instead")
def test_on_windows_only_a_temporary_folder_in_your_own_profile_is_swept(tmp_path):
    assert sandbox._sweepable(tmp_path)
    assert not sandbox._sweepable(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp")


def test_the_sweep_skips_a_folder_it_cannot_look_at(tmp_path, monkeypatch):
    first, second = sorted(_abandoned(tmp_path, 48) for _ in range(2))
    _listings_change(monkeypatch, {first.name: "denied"})
    assert sandbox.sweep(tmp_path, older_than=DAY) == [second] and first.exists()
    monkeypatch.undo()
    assert sandbox.sweep(tmp_path, older_than=DAY) == [first]


# The proxy that refuses every request


def test_a_client_that_sends_nothing_is_refused_once_its_wait_is_over(monkeypatch):
    monkeypatch.setattr(sandbox.Refuser, "WAIT", 0.3)
    proxy = sandbox.Refuser()
    try:
        started = time.monotonic()
        with socket.create_connection(proxy.address, timeout=5) as conn:
            answer = b""
            while True:
                part = conn.recv(65536)
                if not part:
                    break
                answer += part
        assert answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n"), answer
        assert 0.25 <= time.monotonic() - started < 3
    finally:
        proxy.close()


class _Listener:
    """A listening socket whose accept() gives these out in turn: a connection, or an error it raises."""

    def __init__(self, *results):
        self.results, self.closed = list(results), False

    def accept(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, ("127.0.0.1", 40000)

    def close(self):
        self.closed = True


class _Connection:
    closed = False

    def close(self):
        self.closed = True


def test_a_proxy_whose_listener_fails_stops_serving_and_still_closes_at_once():
    proxy = sandbox.Refuser()
    proxy.close()  # its own listener has stopped: its port now refuses every connection
    proxy._closing.clear()
    proxy._server = _Listener(OSError(24, "Too many open files"))  # as when the process has no handle to spare
    proxy._serve()
    assert proxy._server.closed
    started = time.monotonic()
    proxy.close()  # the connection that would wake the listener fails, and that is no error
    assert time.monotonic() - started < 3


def test_a_proxy_with_no_thread_to_spare_closes_the_connection_at_once(monkeypatch):
    proxy = sandbox.Refuser()
    proxy.close()
    proxy._closing.clear()
    conn = _Connection()
    proxy._server = _Listener(conn, OSError(9, "Bad file descriptor"))

    class _NoThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(sandbox, "threading", types.SimpleNamespace(Thread=_NoThread))
    proxy._serve()
    monkeypatch.undo()
    assert conn.closed and proxy._server.closed
    assert all(proxy._slots.acquire(blocking=False) for _ in range(sandbox.Refuser.AT_ONCE))  # every slot free again


# Links into your project


def test_the_old_version_reaches_your_packages_through_links_that_never_take_them_along(tmp_path):
    project = tmp_path / "project"
    for rel in ("node_modules/left-pad", "web/node_modules/react", "apps/admin/node_modules/vue", "api/node_modules/x",
                "node_modules/left-pad/node_modules/inner", "web/node_modules/node_modules"):
        (project / rel).mkdir(parents=True)
    (project / "node_modules" / "left-pad" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (project / "lib").mkdir()
    (project / "lib" / "node_modules").write_text("not a folder\n", encoding="utf-8")
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        (ws.base / "web" / "node_modules").mkdir(parents=True)  # the old version has its own already
        ws.link_packages(project, ws.base)  # and nothing goes inside one, its own or a linked one
        assert sorted(link.relative_to(ws.base).as_posix() for link in ws.links) == ["api/node_modules",
                                                                                    "apps/admin/node_modules",
                                                                                    "node_modules"]
        assert not any((ws.base / "web" / "node_modules").iterdir())
        assert (ws.base / "node_modules" / "left-pad" / "index.js").read_text(encoding="utf-8") == "module.exports = 1\n"
        assert sandbox.is_link(ws.base / "node_modules") and not sandbox.is_link(ws.base / "web" / "node_modules")
    finally:
        problems = ws.cleanup()
    assert problems == [] and not ws.dir.exists()
    assert (project / "node_modules" / "left-pad" / "index.js").read_text(encoding="utf-8") == "module.exports = 1\n"
    assert (project / "web" / "node_modules" / "react").is_dir() and (project / "apps/admin/node_modules/vue").is_dir()


def test_a_link_that_cannot_be_made_is_left_out(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "node_modules" / "left-pad").mkdir(parents=True)
    (project / "web" / "node_modules" / "react").mkdir(parents=True)
    if os.name == "nt":
        import _winapi as where

        name = "CreateJunction"
    else:
        where, name = os, "symlink"
    real, refused = getattr(where, name), []

    def refuse_the_first(*args, **kwargs):
        if not refused:
            refused.append(args)
            raise OSError(1, "Operation not permitted")
        return real(*args, **kwargs)

    monkeypatch.setattr(where, name, refuse_the_first)
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        ws.link_packages(project, ws.base)  # the others are still linked
        assert ws.links == [ws.base / "web" / "node_modules"] and not (ws.base / "node_modules").exists()
    finally:
        assert ws.cleanup() == []


def test_a_link_already_gone_when_the_workspace_goes_is_no_problem(tmp_path):
    project = tmp_path / "project"
    (project / "node_modules" / "left-pad").mkdir(parents=True)
    ws = sandbox.Workspace(parent=tmp_path)
    ws.link_packages(project, ws.base)
    (os.rmdir if os.name == "nt" else os.unlink)(ws.links[0])  # removed by something else first
    assert ws.cleanup() == [] and not ws.dir.exists() and (project / "node_modules" / "left-pad").is_dir()


# Exactly what a run gives back, and what each of its processes gets. mutmut's run 50870264145 planted bugs in
# sandbox.py that no test caught: a different limit, a flag turned off, a variable left out. Each test below
# pins one of those down.


def _kept_popen(monkeypatch) -> list:
    started: list = []
    popen = subprocess.Popen

    def kept(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(sandbox.subprocess, "Popen", kept)
    return started


# A child that prints its run's token, whether it leads a session of its own (POSIX), and its temporary folder.
_TALK = ("import os\nimport sys\n\n"
         "session = os.getsid(0) == os.getpid() if hasattr(os, 'getsid') else True\n"
         "sys.stdout.write(PAD + '|'.join([os.environ['LLMPROOF_RUN'], str(session), os.environ.get('TMP', '')]))\n")


def test_a_run_gives_back_its_exit_code_its_last_20000_characters_and_its_time(tmp_path, monkeypatch):
    started = _kept_popen(monkeypatch)
    (tmp_path / "talk.py").write_text("PAD = 'x' * 30000\n" + _TALK + "sys.exit(3)\n", encoding="utf-8")
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        before = time.monotonic()
        run = sandbox.run([sys.executable, "talk.py"], tmp_path, ws.env(), 60)
        took = time.monotonic() - before
        talks = [p for p in started if p.args == [sys.executable, "talk.py"]]  # on macOS, ps too: see _marked
        assert run.code == 3 and not run.timed_out and 0 <= run.seconds <= took
        assert len(run.output) == 20000 and run.output.startswith("x")
        token, session, scratch = run.output.lstrip("x").split("|")
        assert re.fullmatch(r"[0-9a-f]{16}", token) and session == "True"  # a session of its own: killpg reaches all
        assert scratch == str(ws.tmp / token) and not (ws.tmp / token).exists()  # its temporary files went with it
        assert len(talks) == 1 and talks[0].stdout.closed and not sandbox._live
    finally:
        assert ws.cleanup() == []


def test_an_agent_gives_back_the_last_64_kib_it_printed_then_the_end_of_its_stderr(tmp_path):
    (tmp_path / "agent.py").write_text("PAD = 'o' * 100000 + input().upper()\n" + _TALK +
                                       "sys.stderr.write('e' * 3000 + 'signed in')\n", encoding="utf-8")
    before = time.monotonic()
    run = sandbox.ask([sys.executable, "agent.py"], tmp_path, dict(os.environ), "write checks\n", 60)
    took = time.monotonic() - before
    out, marker, err = run.output.partition("\n--- stderr ---\n")
    assert run.code == 0 and not run.timed_out and marker and 0 <= run.seconds <= took
    assert len(out) == 64 * 1024 and out.startswith("o")
    prompt_token, session, _ = out.lstrip("o").split("|")
    assert prompt_token[:12] == "WRITE CHECKS" and re.fullmatch(r"[0-9a-f]{16}", prompt_token[12:])
    assert session == "True" and err == ("e" * 3000 + "signed in")[-2000:] and not sandbox._live


_SLEEPER = ("import os\nimport sys\nimport time\n\n"
            "with open(sys.argv[1], 'w') as fh:\n    fh.write(str(os.getpid()))\ntime.sleep(300)\n")
# Starts the sleeper, waits until it is running, then ends ("ends"), ends after starting it in a session of its
# own, out of reach of the run's process group ("escapes"), or never ends ("hangs").
_PARENT = ("import os\nimport subprocess\nimport sys\nimport time\n\n\n"
           "def written(path):\n    try:\n        with open(path) as fh:\n            return fh.read().strip()\n"
           "    except OSError:\n        return ''\n\n\n"
           "away = {'start_new_session': True} if sys.argv[2] == 'escapes' and os.name != 'nt' else {}\n"
           "subprocess.Popen([sys.executable, 'sleeper.py', sys.argv[1]], **away)\n"
           "while not written(sys.argv[1]):\n    time.sleep(0.05)\n"
           "if sys.argv[2] == 'hangs':\n    time.sleep(300)\n")


@pytest.mark.parametrize("way", ["run", "ask"])
def test_whatever_way_a_run_ends_nothing_it_started_outlives_it(tmp_path, way):
    (tmp_path / "sleeper.py").write_text(_SLEEPER, encoding="utf-8")
    (tmp_path / "parent.py").write_text(_PARENT, encoding="utf-8")
    # On Windows an agent has no job object, so only one stopped for its time is stopped with all it started.
    ways = ("hangs",) if way == "ask" and os.name == "nt" else ("ends", "escapes", "hangs")
    for how in ways:
        pid_file = tmp_path / f"{how}.pid"
        cmd, limit = [sys.executable, "parent.py", str(pid_file), how], 3 if how == "hangs" else 60
        done = sandbox.run(cmd, tmp_path, dict(os.environ), limit) if way == "run" else \
            sandbox.ask(cmd, tmp_path, dict(os.environ), "", limit)
        assert (done.code is None, done.timed_out) == (how == "hangs", how == "hangs"), (how, done.output)
        assert _gone(int(pid_file.read_text(encoding="utf-8"))), how
    assert not sandbox._live


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc: what Linux finds a run's processes in")
def test_a_process_never_takes_itself_for_one_of_a_runs(tmp_path):
    (tmp_path / "me.py").write_text("import os\n\nfrom llmproof import sandbox\n\n"
                                    "print(sandbox._marked(os.environ['LLMPROOF_RUN']))\n", encoding="utf-8")
    env = dict(os.environ, LLMPROOF_RUN="feedfacefeedface", PYTHONPATH=str(Path(sandbox.__file__).parents[1]))
    done = subprocess.run([sys.executable, "me.py"], cwd=tmp_path, env=env, capture_output=True, text=True,
                          timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


class _Parts:
    """A pipe that gives its output in the parts given, then ends."""

    def __init__(self, parts: list):
        self.parts = list(parts)

    def read1(self, size: int = -1) -> bytes:
        return self.parts.pop(0) if self.parts else b""


def test_a_runs_output_keeps_its_last_64_kib_and_no_more_and_shows_bytes_that_are_not_text():
    whole = sandbox._Tail(io.BytesIO(b"a" * 65536 + b"b" * 65536))
    whole.join(timeout=5)
    assert whole.text() == "b" * 65536 and whole.size == 65536 == sum(map(len, whole.chunks))
    tail = sandbox._Tail(io.BytesIO(b"a" * 150000 + b"\xff" + b"z" * 49999))
    tail.join(timeout=5)
    assert tail.text() == "a" * 15536 + "\ufffd" + "z" * 49999
    assert tail.size == sum(map(len, tail.chunks)) and tail.size - len(tail.chunks[0]) < 65536 <= tail.size
    uneven = sandbox._Tail(_Parts([b"a" * 70000, b"b" * 10, b"c" * 70000, b"d" * 5]))  # as a pipe gives them
    uneven.join(timeout=5)
    assert uneven.text() == "c" * 65531 + "d" * 5 and uneven.size == 70005 == sum(map(len, uneven.chunks))


def test_each_process_a_check_starts_gets_exactly_this_environment(tmp_path, monkeypatch):
    # Whatever the parent holds: llmproof's own controls go, secrets go, your pytest options go, and the check's
    # settings and its refusing proxy come in.
    for name in list(os.environ):
        if name.upper() not in ("SYSTEMROOT", "WINDIR"):  # what Windows' own libraries may look for
            monkeypatch.delenv(name)
    parent = {"PATH": "/bin", "HOME": "/home/u", "PYTHONPATH": "lib", "PYTEST_ADDOPTS": "-n 4",
              "LLMPROOF_SELECT": "t", "llmproof_quiet": "1", "MY_TOKEN": "a", "SENTRY_DSN": "b",
              "SSH_AUTH_SOCK": "/tmp/agent", "HTTP_PROXY": "http://proxy.example:3128", "NO_PROXY": "example.org"}
    for name, value in parent.items():
        monkeypatch.setenv(name, value)
    system = {name: value for name, value in os.environ.items() if name.upper() in ("SYSTEMROOT", "WINDIR")}
    ws = sandbox.Workspace(parent=tmp_path, memory_mb=512)
    try:
        tmp, refuser = str(ws.tmp), ws.proxy.url
        assert ws.hidden == ["MY_TOKEN", "SENTRY_DSN", "SSH_AUTH_SOCK"] and ws.box is None
        assert ws.env({"EXTRA": "1"}) == {
            **system, "PATH": "/bin", "HOME": "/home/u", "PYTHONPATH": str(ws.bin) + os.pathsep + "lib",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
            "LLMPROOF_NO_NETWORK": "1", "LLMPROOF_MEMORY_MB": "512", "TEMP": tmp, "TMP": tmp, "TMPDIR": tmp,
            "LLMPROOF_TMP": tmp, **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                                                  "all_proxy"), refuser),
            "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1", "NODE_USE_ENV_PROXY": "1",
            "EXTRA": "1"}
        del ws._environ["PYTHONPATH"]
        assert ws.env()["PYTHONPATH"] == str(ws.bin) and "EXTRA" not in ws.env()
    finally:
        assert ws.cleanup() == []
    shown = sandbox.Workspace(parent=tmp_path, keep_env=["my_token"])
    try:  # --keep-env shows one; the memory cap left at 0 is decided where it's used
        assert shown.hidden == ["SENTRY_DSN", "SSH_AUTH_SOCK"] and shown.env()["MY_TOKEN"] == "a"
        assert shown.env()["LLMPROOF_MEMORY_MB"] == "0"
    finally:
        assert shown.cleanup() == []


def test_a_workspace_holds_the_harness_the_plugin_a_bare_pytest_ini_and_a_temporary_folder(tmp_path):
    ws = sandbox.Workspace(parent=tmp_path)
    kept = sandbox.Workspace(parent=tmp_path, keep=True)
    try:
        here = Path(sandbox.__file__).parent
        assert ws.dir.parent == tmp_path and ws.dir.is_absolute() and sandbox._NAME.fullmatch(ws.dir.name)
        assert sorted(p.name for p in ws.dir.iterdir()) == [sandbox._LOCK, "bin", "pytest.ini", "tmp"]
        assert sorted(p.name for p in ws.bin.iterdir()) == ["llmproof-guard.mjs", "llmproof-resolve.mjs", "llmproof_files.py",
                                                            "llmproof_harness.mjs", "llmproof_harness.py", "llmproof_plugin.py",
                                                            "llmproof_programs.py", "llmproof_pytest.py", "llmproof_shapes.py"]
        for copy, original in (("llmproof_harness.py", "_harness.py"), ("llmproof_plugin.py", "_plugin.py"),
                               ("llmproof_files.py", "_files.py"), ("llmproof_programs.py", "_programs.py"), ("llmproof_shapes.py", "_shapes.py"),
                               ("llmproof_pytest.py", "_pytest_main.py"), ("llmproof_harness.mjs", "_jsharness.mjs"),
                               ("llmproof-resolve.mjs", "_jsresolve.mjs"), ("llmproof-guard.mjs", "_jsguard.mjs")):
            assert (ws.bin / copy).read_bytes() == (here / original).read_bytes(), copy
        assert (ws.harness, ws.js_harness) == (ws.bin / "llmproof_harness.py", ws.bin / "llmproof_harness.mjs")
        assert ws.js_resolve == ws.bin / "llmproof-resolve.mjs"
        assert (ws.dir / "pytest.ini").read_text(encoding="utf-8") == "[pytest]\n"
        assert (ws.tmp, ws.bin, ws.base) == (ws.dir / "tmp", ws.dir / "bin", ws.dir / "base") and not ws.base.exists()
        assert ws.links == [] and ws.keep is False and ws.box is None and ws._box_key == ""
        first, second = ws.scratch(), ws.scratch()
        assert (first, second) == (ws.dir / "run-1", ws.dir / "run-2") and not any(first.iterdir())
        job = ws.file("job", {"a": [1]})
        assert job == ws.dir / "job-3.json" and json.loads(job.read_text(encoding="utf-8")) == {"a": [1]}
        assert ws.file("out") == ws.dir / "out-4.json" and not (ws.dir / "out-4.json").exists()
        assert sandbox._workspace(ws.dir) and not sandbox._workspace(kept.dir)
        assert (kept.dir / sandbox._KEPT).read_text(encoding="utf-8") == \
            "Kept by --keep: llmproof never removes this folder.\n"
        older = tmp_path / "llmproof-older123"  # a workspace from before the lock: known by its harness
        (older / "bin").mkdir(parents=True)
        assert not sandbox._workspace(older)
        (older / "bin" / "llmproof_harness.py").write_bytes(b"")
        assert sandbox._workspace(older)
    finally:
        assert ws.cleanup() == [] and not ws.dir.exists()
        assert kept.cleanup() == [] and kept.dir.is_dir()


def test_a_workspace_that_cannot_all_go_keeps_what_says_it_is_one(tmp_path, monkeypatch):
    ws = sandbox.Workspace(parent=tmp_path)
    (ws.dir / "held.txt").write_bytes(b"x")
    real = sandbox._retry

    def held(remove, path, problems):
        if os.path.basename(path) == "held.txt":
            problems.append("held.txt: in use")
        else:
            real(remove, path, problems)

    monkeypatch.setattr(sandbox, "_retry", held)
    assert ws.cleanup() == ["held.txt: in use"]
    assert sorted(p.name for p in ws.dir.iterdir()) == [sandbox._LOCK, "bin", "held.txt"]
    assert sandbox._workspace(ws.dir)  # so a later sweep finishes it
    monkeypatch.setattr(sandbox, "_retry", real)
    assert sandbox._remove_workspace(ws.dir) == [] and not ws.dir.exists()


def test_llmproofs_folder_comes_with_its_parents_and_a_gitignore_that_keeps_it_out_of_commits(tmp_path):
    folder = sandbox.own_folder(tmp_path, "a/b/.llmproof")
    assert folder == tmp_path / "a" / "b" / ".llmproof" and folder.is_dir()
    assert (folder / ".gitignore").read_bytes() == b"# Written by llmproof: nothing in this folder belongs in a " \
        b"commit.\n*\n"
    (folder / ".gitignore").write_bytes(b"mine\n")
    assert sandbox.own_folder(tmp_path, "a/b/.llmproof") == folder and (folder / ".gitignore").read_bytes() == b"mine\n"
    sandbox.write_own(tmp_path / "c" / "d" / "f.txt", "data")
    assert (tmp_path / "c" / "d" / "f.txt").read_bytes() == b"data"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link(elsewhere, tmp_path / "linked")
    refused = f"{tmp_path / 'linked'} is a symbolic link or a junction; llmproof writes only to real "
    with pytest.raises(OSError, match="^" + re.escape(refused + "files and folders inside your project") + "$"):
        sandbox.own_folder(tmp_path, "linked")
    with pytest.raises(OSError, match="^" + re.escape(refused + "folders") + "$"):
        sandbox.write_own(tmp_path / "linked" / "f.txt", "data")
    assert not any(elsewhere.iterdir())


def test_a_projects_venv_or_env_folder_holds_the_python_its_tests_run_with(tmp_path, monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    exe = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for name in ("env", "venv"):  # then venv, which comes before env
        (tmp_path / name / exe).parent.mkdir(parents=True)
        (tmp_path / name / exe).write_bytes(b"")
        assert sandbox.find_python(tmp_path) == str(tmp_path / name / exe)


def test_the_proxys_refusal_says_exactly_how_long_its_body_is():
    proxy = sandbox.Refuser()
    try:
        with socket.create_connection(("127.0.0.1", int(proxy.url.rsplit(":", 1)[1])), timeout=10) as conn:
            conn.sendall(b"GET http://example.invalid/ HTTP/1.1\r\nHost: example.invalid\r\n\r\n")
            answer = b""
            while chunk := conn.recv(65536):
                answer += chunk
    finally:
        proxy.close()
    head, _, body = answer.partition(b"\r\n\r\n")
    length = re.search(rb"\r\nContent-Length: (\d+)(\r\n|$)", head)
    assert head.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n") and body == b"network blocked by llmproof\n"
    assert length is not None and int(length.group(1)) == len(body)


def _answer_to(conn: socket.socket) -> bytes:
    answer = b""
    while chunk := conn.recv(65536):
        answer += chunk
    return answer


def test_a_request_is_answered_once_its_first_lines_are_in_and_not_before_whatever_its_parts(monkeypatch):
    # mutmut #13 (run 50888882923): a reader that kept only the last part it got, or answered after the first, went
    # unseen. Answered too soon, a client still sending can find the connection reset instead of the refusal.
    monkeypatch.setattr(sandbox.Refuser, "WAIT", 30.0)  # so only the request's own end brings the answer
    proxy = sandbox.Refuser()
    try:
        with socket.create_connection(proxy.address, timeout=10) as conn:
            conn.sendall(b"GET http://example.invalid/ HTTP/1.1\r\nHost: example.invalid\r\n")
            conn.settimeout(0.5)
            with pytest.raises(socket.timeout):  # its first lines haven't ended: no answer yet
                conn.recv(65536)
            conn.settimeout(10)
            started = time.monotonic()
            conn.sendall(b"\r\n")  # the empty line that ends them, in a part of its own
            answer = _answer_to(conn)
        assert answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n") and time.monotonic() - started < 5
    finally:
        proxy.close()


def test_a_client_that_stops_sending_halfway_through_its_first_lines_is_answered_at_once(monkeypatch):
    monkeypatch.setattr(sandbox.Refuser, "WAIT", 30.0)
    proxy = sandbox.Refuser()
    try:
        with socket.create_connection(proxy.address, timeout=10) as conn:
            started = time.monotonic()
            conn.sendall(b"GET http://example.invalid/ HTTP/1.1\r\n")
            conn.shutdown(socket.SHUT_WR)  # and sends nothing more: its first lines will never end
            answer = _answer_to(conn)
        assert answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n") and time.monotonic() - started < 5
    finally:
        proxy.close()


def test_a_client_that_sends_nothing_is_answered_once_the_proxys_own_wait_is_over():
    proxy = sandbox.Refuser()  # its own WAIT, 2 seconds: never a connection held open for good
    try:
        started = time.monotonic()
        with socket.create_connection(proxy.address, timeout=15) as conn:
            answer = _answer_to(conn)
        assert answer.startswith(b"HTTP/1.1 403 network blocked by llmproof\r\n")
        assert 1.5 < time.monotonic() - started < 10
    finally:
        proxy.close()


def test_a_link_that_cannot_go_at_first_never_has_what_it_points_to_made_writable(tmp_path):
    # mutmut #13 (run 50888882923) left the change of mode before a second try unchecked. Given a link, it followed
    # it on Linux and macOS, and gave the file outside the folder being removed the link's own mode: 777.
    outside = tmp_path / "yours.txt"
    outside.write_text("keep\n", encoding="utf-8")
    outside.chmod(0o444)
    top = _made(tmp_path)
    locked = top / "locked"
    locked.mkdir()
    link = locked / "link"
    try:
        link.symlink_to(outside)
    except OSError:  # Windows, without Developer Mode or the right to make links
        pytest.skip("this account can't make symbolic links")
    if os.name == "nt":  # a folder's read-only flag keeps nothing in it: the link's own flag is what stops it
        getattr(os, "lchmod", os.chmod)(link, 0o444)  # lchmod from Python 3.13; chmod follows no link there either
        assert os.lstat(link).st_file_attributes & 1  # FILE_ATTRIBUTE_READONLY
    else:
        if os.geteuid() == 0:
            pytest.skip("root removes from a folder that can't be written at the first try")
        locked.chmod(0o555)  # a folder that can't be written: the link can't go until it can
    try:
        assert sandbox.remove_tree(top) == [] and not top.exists()
        assert outside.stat().st_mode & 0o777 == 0o444 and outside.read_text(encoding="utf-8") == "keep\n"
    finally:
        if locked.exists():
            locked.chmod(0o755)


def test_a_folder_or_entry_that_cannot_be_looked_at_never_hides_the_links_listed_after_it(tmp_path, monkeypatch):
    # own_folder refuses a .llmproof that holds a link anywhere. mutmut #13 (run 50888882923) found nothing checking
    # that the search goes on past a folder it can't list, or an entry it can't look at.
    top = _made(tmp_path) / "found"
    (top / "a-denied").mkdir(parents=True)
    (top / "b-real").mkdir()
    (top / "b-real" / "a-hidden.json").write_text("{}", encoding="utf-8")
    _link(tmp_path, top / "b-real" / "z-link")
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(path) == "a-denied":
            raise PermissionError(13, "Permission denied", path)
        # the search takes the folder it found last first: so a-denied comes before b-real, and in b-real the
        # entry that can't be looked at comes before the link
        entries = sorted(real(path), key=lambda entry: entry.name, reverse=os.path.basename(path) == "found")
        return [_Entry(entry, "denied") if entry.name == "a-hidden.json" else entry for entry in entries]

    monkeypatch.setattr(os, "scandir", scandir)
    assert sandbox._links_in(top) == [top / "b-real" / "z-link"]


def test_the_sweep_leaves_what_a_run_touched_within_a_day(tmp_path):
    recent = _abandoned(tmp_path, 24 - 1 / 60)  # 23 hours 59 minutes ago
    old = _abandoned(tmp_path, 24 + 10 / 3600)  # a day and 10 seconds ago
    assert sandbox.sweep(tmp_path) == [old] and recent.is_dir()


def test_a_run_that_gets_no_further_is_stopped_long_before_its_time_is_up(tmp_path):
    script = tmp_path / "wait.py"
    script.write_text("import time\nprint('here', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    asked = []

    def stalled() -> bool:
        asked.append(1)
        return len(asked) > 3

    started = time.monotonic()
    run = sandbox.run([sys.executable, str(script)], tmp_path, dict(os.environ), 60, stalled)
    assert run.timed_out and "here" in run.output and time.monotonic() - started < 30
    script.write_text("raise SystemExit(3)\n", encoding="utf-8")
    assert sandbox.run([sys.executable, str(script)], tmp_path, dict(os.environ), 60, lambda: False).code == 3
