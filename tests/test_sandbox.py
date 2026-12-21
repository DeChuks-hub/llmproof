"""G4: every path through sandbox.py, the code that runs your tests' processes, stops them, and removes what they
leave. What CI's coverage found untested were the ways it fails: a process that ends between two looks, a file that
goes, or can't be read, while a folder is removed, a proxy with no thread to spare. Each one is met here, and each
ends quietly, without a traceback and without leaving anything behind."""

from __future__ import annotations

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
    assert run.timed_out and run.output == "llmproof was stopped"


def test_no_agent_is_asked_once_llmproof_is_being_stopped(tmp_path, monkeypatch):
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(sandbox, "_stopping", stopping)  # as stop_all() leaves it after Ctrl+C: for this test only

    def no_process(*args, **kwargs):
        raise AssertionError("a process was started")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    run = sandbox.ask([sys.executable, "--version"], tmp_path, dict(os.environ), "write checks", 30)
    assert run.timed_out and run.output == "llmproof was stopped"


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
    for rel in ("node_modules/left-pad", "web/node_modules/react", "apps/admin/node_modules/vue",
                "node_modules/left-pad/node_modules/inner"):
        (project / rel).mkdir(parents=True)
    (project / "node_modules" / "left-pad" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (project / "lib").mkdir()
    (project / "lib" / "node_modules").write_text("not a folder\n", encoding="utf-8")
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        (ws.base / "web" / "node_modules").mkdir(parents=True)  # the old version has its own already
        ws.link_packages(project, ws.base)
        assert sorted(link.relative_to(ws.base).as_posix() for link in ws.links) == ["apps/admin/node_modules",
                                                                                    "node_modules"]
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

    def refuse(*args, **kwargs):
        raise OSError(1, "Operation not permitted")

    if os.name == "nt":
        import _winapi

        monkeypatch.setattr(_winapi, "CreateJunction", refuse)
    else:
        monkeypatch.setattr(os, "symlink", refuse)
    ws = sandbox.Workspace(parent=tmp_path)
    try:
        ws.link_packages(project, ws.base)
        assert ws.links == [] and not (ws.base / "node_modules").exists()
    finally:
        assert ws.cleanup() == []


def test_a_link_already_gone_when_the_workspace_goes_is_no_problem(tmp_path):
    project = tmp_path / "project"
    (project / "node_modules" / "left-pad").mkdir(parents=True)
    ws = sandbox.Workspace(parent=tmp_path)
    ws.link_packages(project, ws.base)
    (os.rmdir if os.name == "nt" else os.unlink)(ws.links[0])  # removed by something else first
    assert ws.cleanup() == [] and not ws.dir.exists() and (project / "node_modules" / "left-pad").is_dir()
