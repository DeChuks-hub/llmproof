"""The guard each task check runs under (src/llmproof/_plugin.py, LLMPROOF_GUARD=1), called in this process.

The end-to-end tests (test_task_checks.py) run the guard only as the plugin's copy, in pytest processes of their own,
where a bug planted in src/llmproof/_plugin.py never reaches it. These tests call it directly.
"""

from __future__ import annotations

import json
import os
import sys
import types

import pytest

from llmproof import _harness, render, sandbox

sys.modules.setdefault("llmproof_harness", _harness)  # the name the plugin imports the harness by, in a check's run
from llmproof import _plugin  # noqa: E402


@pytest.fixture
def guarding(monkeypatch, tmp_path):
    """The guard on, as while a task check runs: the run's temporary folder, and a project it may read."""
    temp, project = tmp_path / "temp", tmp_path / "project"
    temp.mkdir()
    project.mkdir()
    monkeypatch.setattr(_plugin, "_TMP", str(temp))  # as the plugin took it when pytest started
    monkeypatch.setattr(_plugin, "_guarding", [True])
    monkeypatch.setattr(_plugin, "_readable", [_plugin._real(project)])
    return temp, project


def test_nothing_is_refused_before_the_guard_goes_on(monkeypatch, tmp_path):
    monkeypatch.setattr(_plugin, "_guarding", [False])  # pytest's start, and conftest.py importing your modules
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


def test_the_temporary_folder_is_the_one_the_run_started_with(guarding, monkeypatch):
    temp, project = guarding
    monkeypatch.setenv("LLMPROOF_TMP", str(project))  # a check or an example changes the environment
    for event, args in (("open", (str(project / "x"), "w", 0)), ("os.remove", (str(project / "x"),))):
        with pytest.raises(PermissionError, match="blocked by llmproof"):
            _plugin._task_guard(event, args)
    assert _plugin._task_guard("open", (str(temp / "x"), "w", 0)) is None


def test_steps_a_check_may_take_pass(guarding):
    for event, args in (("os.putenv", ("PYTEST_CURRENT_TEST", "x")), ("import", ("json",)), ("os.chdir", (".",)),
                        ("open", ("x",))):  # an event with fewer arguments than "open" has
        assert _plugin._task_guard(event, args) is None


def test_the_runs_temporary_folder_is_only_ever_its_own(monkeypatch, tmp_path):
    temp = tmp_path / "temp"
    monkeypatch.setattr(_plugin, "_TMP", str(temp))
    assert _plugin._in_temp(str(temp / "a" / "b.txt")) and _plugin._in_temp(os.fsencode(temp / "c"))
    assert not _plugin._in_temp(str(tmp_path / "temp-sibling" / "x"))  # a folder whose name starts the same
    assert not _plugin._in_temp(str(tmp_path)) and not _plugin._in_temp(3)
    monkeypatch.setattr(_plugin, "_TMP", "")
    assert not _plugin._in_temp(str(temp / "a")) and not _plugin._in_temp("hello")  # no run's folder: nowhere


def test_a_check_reads_your_project_python_and_its_own_folders_never_your_home_folder(monkeypatch, tmp_path):
    home = tmp_path / "home"
    project, base, temp = home / "project", tmp_path / "base", tmp_path / "temp"
    for folder in (project, base, temp):
        folder.mkdir(parents=True)
    copies = tmp_path / "files-7"  # of the files your code changes: made with the first of them
    monkeypatch.setenv("HOME", str(home))  # where ~ is on Linux and macOS
    monkeypatch.setenv("USERPROFILE", str(home))  # and on Windows
    monkeypatch.setattr(_plugin.harness, "FILES", types.SimpleNamespace(base=str(base), copies=str(copies)))
    monkeypatch.setattr(_plugin, "_TMP", str(temp))
    monkeypatch.setattr(sys, "path", [str(tmp_path), str(home), "", str(tmp_path / "missing"), sys.prefix])
    real = _plugin._real
    roots = _plugin._reading_roots(types.SimpleNamespace(config=types.SimpleNamespace(rootpath=project)))
    assert {real(project), real(base), real(copies), real(temp), real(sys.prefix)} <= set(roots), roots
    assert real(home) not in roots and real(tmp_path) not in roots  # your home folder, and the one above it
    older = types.SimpleNamespace(config=types.SimpleNamespace(rootdir=str(project)))  # pytest before 6.1
    assert real(project) in _plugin._reading_roots(older)


def test_a_guarded_run_is_guarded_from_its_first_checks_file_to_its_end(monkeypatch, tmp_path):
    node = types.SimpleNamespace(config=types.SimpleNamespace(rootpath=tmp_path))
    monkeypatch.setattr(_plugin, "_GUARDED", False)  # your tests, and llmproof's own
    monkeypatch.setattr(_plugin, "_guarding", [False])
    monkeypatch.setattr(_plugin, "_readable", [])
    for hook in (_plugin.pytest_pycollect_makemodule(node), _plugin.pytest_runtest_call(node)):
        next(hook)
        hook.close()
    assert _plugin._guarding == [False] and _plugin._readable == []  # are never guarded
    monkeypatch.setattr(_plugin, "_GUARDED", True)  # a run of task checks
    load = _plugin.pytest_pycollect_makemodule(node)
    next(load)  # the first check's file is about to load
    assert _plugin._guarding == [True] and _plugin._readable == _plugin._reading_roots(node)
    load.close()
    _plugin._readable[:] = ["as set then"]
    for hook in (_plugin.pytest_pycollect_makemodule(node), _plugin.pytest_runtest_call(node)):
        next(hook)  # the next file, a test
        hook.close()  # and after it: pytest's teardown and report, and llmproof's record
    assert _plugin._guarding == [True] and _plugin._readable == ["as set then"]  # on for good, set once
    monkeypatch.setattr(_plugin, "_guarding", [False])
    call = _plugin.pytest_runtest_call(node)  # a test that came from something other than a Python file
    next(call)
    assert _plugin._guarding == [True] and _plugin._readable == _plugin._reading_roots(node)


def test_a_guarded_run_writes_only_in_its_temporary_folder_and_to_llmproofs_record(guarding, monkeypatch, tmp_path):
    record = tmp_path / "outcomes-3.json"
    monkeypatch.setattr(_plugin, "_OUTCOMES", str(record))
    assert _plugin._task_guard("open", (str(record), "w", 0)) is None
    assert _plugin._task_guard("open", (os.fsencode(record), "w", 0)) is None
    for elsewhere in (str(tmp_path / "outcomes-4.json"), 3):
        with pytest.raises(PermissionError, match="writing a file"):
            _plugin._task_guard("open", (elsewhere, "w", 0))
    monkeypatch.setattr(_plugin, "_OUTCOMES", None)  # a run with no record to write
    with pytest.raises(PermissionError, match="writing a file"):
        _plugin._task_guard("open", (str(record), "w", 0))


def test_a_check_file_that_takes_a_blocked_step_as_it_loads_is_recorded_as_failing(monkeypatch):
    for name in ("_outcomes", "_failures", "_broken", "_files"):
        monkeypatch.setattr(_plugin, name, {})
    said = "E   PermissionError: blocked by llmproof: writing a file in a task check"

    def loading(nodeid: str, failed: bool, text: str = ""):
        return types.SimpleNamespace(failed=failed, passed=not failed, nodeid=nodeid, longreprtext=text)

    blocked = loading(".llmproof/task-checks/test_task_x.py", True, said)
    monkeypatch.setattr(_plugin, "_GUARDED", False)
    _plugin.pytest_collectreport(blocked)
    assert _plugin._outcomes == {} and _plugin._broken == {blocked.nodeid: said[1:].strip()}
    monkeypatch.setattr(_plugin, "_GUARDED", True)
    _plugin.pytest_collectreport(blocked)
    _plugin.pytest_collectreport(loading("other.py", True, "E   ImportError"))
    _plugin.pytest_collectreport(loading("", True, said))  # the session's
    _plugin.pytest_collectreport(loading("fine.py", False))
    assert _plugin._outcomes == {blocked.nodeid: "failed"} and _plugin._failures == {blocked.nodeid: said}
    # and of every file, whether it loaded: a change that stops one of yours from loading is proven by that
    assert {name: f["outcome"] for name, f in _plugin._files.items()} == {
        blocked.nodeid: "failed", "other.py": "failed", ".": "failed", "fine.py": "passed"}
    assert _plugin._files["other.py"]["failure"] == "E   ImportError"


PROJECT = """import os

STARTED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "started.txt")
with open(STARTED, "w") as fh:  # what your code does as it starts: conftest.py imports it before the guard is on
    fh.write("started")


def save(path):
    with open(path, "w") as fh:
        fh.write("saved")
"""


def test_a_guarded_run_is_guarded_as_a_check_loads_and_after_it_ends_and_its_record_is_still_written(tmp_path):
    # Written here, not by an agent: llmproof's rules would refuse each of these files before the guard saw them.
    project, outside = tmp_path / "project", tmp_path / "outside"
    checks = project / ".llmproof" / "task-checks"
    checks.mkdir(parents=True)
    outside.mkdir()
    (project / "proj.py").write_text(PROJECT, encoding="utf-8")
    (checks / "conftest.py").write_text(render.conftest("../..", ["."], preload=["proj"]), encoding="utf-8")
    (checks / "test_task_load.py").write_text(
        f"from proj import save\n\nsave({str(outside / 'loading.txt')!r})\n\n\ndef test_loaded():\n    pass\n",
        encoding="utf-8")
    (checks / "test_task_after.py").write_text(
        "import json\n\nimport pytest\nfrom proj import save\n\n\n@pytest.fixture\ndef later():\n    yield\n"
        f"    save({str(outside / 'after.txt')!r})\n\n\ndef test_after(later):\n    pass\n\n\n"
        "def test_swaps_json():\n    json.dump = None\n", encoding="utf-8")
    ws = sandbox.Workspace()
    record = ws.file("outcomes")
    try:
        run = sandbox.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                           "-c", str(ws.dir / "pytest.ini"), "--rootdir", str(project), "--confcutdir", str(checks),
                           "--continue-on-collection-errors", str(checks)], ws.scratch(), ws.env({"LLMPROOF_GUARD": "1", "LLMPROOF_OUTCOMES": str(record)}),
                          120)
        assert record.is_file(), run.output[-3000:]
        tests = json.loads(record.read_text(encoding="utf-8"))["tests"]
    finally:
        ws.cleanup()
    assert (project / "started.txt").read_text(encoding="utf-8") == "started"  # your code's own start-up
    assert sorted(p.name for p in outside.iterdir()) == []  # nothing the checks did, as they loaded or after
    loading, after = ".llmproof/task-checks/test_task_load.py", ".llmproof/task-checks/test_task_after.py"
    said = "blocked by llmproof: writing a file in a task check"
    assert tests[loading]["outcome"] == "failed" and said in tests[loading]["failure"], tests
    assert tests[after + "::test_after"]["outcome"] == "failed" and said in tests[after + "::test_after"]["failure"]
    assert tests[after + "::test_swaps_json"]["outcome"] == "passed"  # and with json.dump gone, the record was written
