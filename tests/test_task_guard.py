"""The guard each task check runs under (src/llmproof/_plugin.py, LLMPROOF_GUARD=1), called in this process.

The end-to-end tests (test_task_checks.py) run the guard only as the plugin's copy, in pytest processes of their own,
where a bug planted in src/llmproof/_plugin.py never reaches it. These tests call it directly.
"""

from __future__ import annotations

import os
import sys
import types

import pytest

from llmproof import _harness

sys.modules.setdefault("llmproof_harness", _harness)  # the name the plugin imports the harness by, in a check's run
from llmproof import _plugin  # noqa: E402


@pytest.fixture
def guarding(monkeypatch, tmp_path):
    """The guard on, as while a task check runs: the run's temporary folder, and a project it may read."""
    temp, project = tmp_path / "temp", tmp_path / "project"
    temp.mkdir()
    project.mkdir()
    monkeypatch.setenv("LLMPROOF_TMP", str(temp))
    monkeypatch.setattr(_plugin, "_guarding", [True])
    monkeypatch.setattr(_plugin, "_readable", [_plugin._real(project)])
    return temp, project


def test_nothing_is_refused_while_no_check_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(_plugin, "_guarding", [False])  # pytest's own steps before and after each check
    assert _plugin._task_guard("subprocess.Popen", ("git",)) is None
    assert _plugin._task_guard("open", (str(tmp_path / "x"), "w", 0)) is None


@pytest.mark.parametrize("event, said", [
    ("subprocess.Popen", "starting a process"), ("os.system", "starting a process"),
    ("_winapi.CreatePipe", "starting a process"), ("os.kill", "signalling a process"),
    ("_winapi.TerminateProcess", "signalling a process"), ("socket.connect", "using the network"),
    ("urllib.Request", "using the network"), ("webbrowser.open", "opening a web browser"),
    ("sys.addaudithook", "adding an audit hook"), ("ctypes.dlopen", "loading native code"),
    ("winreg.OpenKey", "using the Windows registry"), ("_winapi.CreateFile", "making a Windows system call"),
])
def test_each_refused_step_is_named_in_the_same_words_on_every_system(guarding, event, said):
    with pytest.raises(PermissionError, match=f"^blocked by llmproof: {said} in a task check$"):
        _plugin._task_guard(event, ())


def test_files_change_only_in_the_runs_temporary_folder(guarding):
    temp, project = guarding
    assert _plugin._task_guard("os.remove", (str(temp / "x"),)) is None
    assert _plugin._task_guard("os.rename", (str(temp / "a"), os.fsencode(temp / "b"))) is None
    for args in ((str(project / "x"),), (str(temp / "a"), str(project / "b")), (3,)):
        with pytest.raises(PermissionError, match="blocked by llmproof: changing a file"):
            _plugin._task_guard("os.remove", args)


def test_a_file_is_written_only_in_the_runs_temporary_folder(guarding):
    temp, project = guarding
    assert _plugin._task_guard("open", (str(temp / "x"), "w", 0)) is None
    assert _plugin._task_guard("open", (str(temp / "x"), None, os.O_WRONLY | os.O_CREAT)) is None
    for mode, flags in (("w", 0), ("a", 0), ("r+", 0), ("xb", 0), (None, os.O_WRONLY), (None, os.O_RDWR),
                        (None, os.O_APPEND), (None, os.O_CREAT), (None, os.O_TRUNC)):
        with pytest.raises(PermissionError, match="blocked by llmproof: writing a file"):
            _plugin._task_guard("open", (str(project / "x"), mode, flags))


def test_a_file_is_read_only_in_the_project_and_never_a_secret_there(guarding, tmp_path):
    temp, project = guarding
    for path in (str(project / "rates.txt"), os.fsencode(project / "data" / "rates.csv"), 3):  # 3: open already
        assert _plugin._task_guard("open", (path, "r", 0)) is None
    for path in (tmp_path / "elsewhere.txt", temp.parent / "project-old" / "x", project / ".env",
                 project / ".env.local", project / ".git" / "config", project / "keys" / "id_rsa",
                 project / "server.pem", project / "deploy.key", project / ".netrc"):
        with pytest.raises(PermissionError, match="blocked by llmproof: reading a file outside your project"):
            _plugin._task_guard("open", (str(path), "r", 0))


def test_sqlite_opens_only_a_file_a_check_may_read(guarding, tmp_path):
    temp, project = guarding
    for database in (":memory:", b":memory:", "", str(project / "app.db")):
        assert _plugin._task_guard("sqlite3.connect", (database,)) is None
    with pytest.raises(PermissionError, match="reading a file outside your project"):
        _plugin._task_guard("sqlite3.connect", (str(tmp_path / "Cookies"),))  # SQLite opens it with no "open" event


def test_steps_a_check_may_take_pass(guarding):
    for event, args in (("os.putenv", ("PYTEST_CURRENT_TEST", "x")), ("import", ("json",)), ("os.chdir", (".",)),
                        ("open", ("x",))):  # an event with fewer arguments than "open" has
        assert _plugin._task_guard(event, args) is None


def test_the_runs_temporary_folder_is_only_ever_its_own(monkeypatch, tmp_path):
    temp = tmp_path / "temp"
    monkeypatch.setenv("LLMPROOF_TMP", str(temp))
    assert _plugin._in_temp(str(temp / "a" / "b.txt")) and _plugin._in_temp(os.fsencode(temp / "c"))
    assert not _plugin._in_temp(str(tmp_path / "temp-sibling" / "x"))  # a folder whose name starts the same
    assert not _plugin._in_temp(str(tmp_path)) and not _plugin._in_temp(3)
    monkeypatch.delenv("LLMPROOF_TMP")
    assert not _plugin._in_temp(str(temp / "a")) and not _plugin._in_temp("hello")  # no run's folder: nowhere


def test_a_check_reads_your_project_python_and_its_own_folders_never_your_home_folder(monkeypatch, tmp_path):
    home = tmp_path / "home"
    project, base, temp = home / "project", tmp_path / "base", tmp_path / "temp"
    for folder in (project, base, temp):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))  # where ~ is on Linux and macOS
    monkeypatch.setenv("USERPROFILE", str(home))  # and on Windows
    monkeypatch.setenv("LLMPROOF_PROJECT_ROOT", str(base))
    monkeypatch.setenv("LLMPROOF_TMP", str(temp))
    monkeypatch.setattr(sys, "path", [str(tmp_path), str(home), "", str(tmp_path / "missing"), sys.prefix])
    real = _plugin._real
    roots = _plugin._reading_roots(types.SimpleNamespace(config=types.SimpleNamespace(rootpath=project)))
    assert {real(project), real(base), real(temp), real(sys.prefix)} <= set(roots), roots
    assert real(home) not in roots and real(tmp_path) not in roots  # your home folder, and the one above it
    older = types.SimpleNamespace(config=types.SimpleNamespace(rootdir=str(project)))  # pytest before 6.1
    assert real(project) in _plugin._reading_roots(older)


def test_only_the_test_itself_runs_guarded_and_only_when_the_guard_is_asked_for(monkeypatch, tmp_path):
    item = types.SimpleNamespace(config=types.SimpleNamespace(rootpath=tmp_path))
    monkeypatch.setattr(_plugin, "_guarding", [False])
    monkeypatch.setattr(_plugin, "_readable", [])
    for guarded in (False, True):
        monkeypatch.setattr(_plugin, "_GUARDED", guarded)
        call = _plugin.pytest_runtest_call(item)
        next(call)  # the test runs now
        assert _plugin._guarding == [guarded] and bool(_plugin._readable) is guarded
        call.close()  # and it has ended, passed or failed
        assert _plugin._guarding == [False]
