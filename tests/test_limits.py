"""T4: what a process llmproof starts can do to the machine, and that nothing it starts outlives the run.

Each test plays a process that misbehaves by accident: one that floods its output, eats memory, starts too many
processes, or leaves a child running (in its own session or detached, the way a server or a daemon does).
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

import pytest

from llmproof import sandbox

ROOT = Path(__file__).resolve().parents[1]


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie no one has reaped yet is gone in all but name
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def _gone(pid: int, within: float = 10.0) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.2)
    return False


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


SLEEPER = "import time\n\ntime.sleep(300)\n"  # a server, or anything else a test starts and forgets
LEAVES_A_CHILD = '''import os, subprocess, sys, time
flags = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" \\
    else {"start_new_session": True}
child = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "sleeper.py")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
print(child.pid, flush=True)
if "--hang" in sys.argv:
    time.sleep(120)
'''


@pytest.mark.parametrize("how", ["exits", "--hang"])
def test_a_child_that_escapes_its_process_group_never_outlives_the_run(tmp_path, how):
    # A test that starts a server in its own session (setsid), or detached on Windows, and forgets it; or a run
    # stopped for taking too long while such a child is still running.
    script = tmp_path / "leaves.py"
    script.write_text(LEAVES_A_CHILD, encoding="utf-8")
    (tmp_path / "sleeper.py").write_text(SLEEPER, encoding="utf-8")
    run = sandbox.run([sys.executable, str(script), how], tmp_path, dict(os.environ), 15)
    pid = int(run.output.split()[0])
    try:
        assert _gone(pid), f"pid {pid} outlived the run"
    finally:
        _kill(pid)


def test_a_process_that_floods_its_output_keeps_only_the_end_in_memory(tmp_path):
    # llmproof read all of a process's output, then kept the last 20,000 characters: 256 MiB of output, here,
    # held in memory at once.
    script = tmp_path / "flood.py"
    script.write_text("import sys\nline = 'x' * 65535 + '\\n'\nfor _ in range(4096):\n    sys.stdout.write(line)\n"
                      "print('the end')\n", encoding="utf-8")
    tracemalloc.start()
    try:
        run = sandbox.run([sys.executable, str(script)], tmp_path, dict(os.environ), 300)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert run.code == 0 and run.output.rstrip().endswith("the end") and len(run.output) <= 20000
    assert peak < 16 * 2**20, f"{peak / 2**20:.0f} MiB held at once"


def test_the_runs_of_your_tests_have_a_memory_cap_too(tmp_path):
    # The harness capped its own memory, but your tests ran without one: a planted bug that turns [0] * n
    # into [0] * n ** 2 could fill the machine.
    (tmp_path / "test_grow.py").write_text("def test_grow():\n    block = bytearray(1024 * 2**20)\n    assert block\n",
                                           encoding="utf-8")
    ws = sandbox.Workspace(memory_mb=256)
    try:
        run = sandbox.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                           str(tmp_path / "test_grow.py")], tmp_path, ws.env(), 120)
    finally:
        ws.cleanup()
    if sys.platform == "darwin":
        pytest.skip("macOS does not enforce a cap on address space")
    assert run.code == 1 and "MemoryError" in run.output, run.output[-1500:]


TIMER_TEST = """import faulthandler
import time

import pytest


@pytest.fixture
def slow_teardown():
    yield
    time.sleep(1.5)


def test_timer(slow_teardown):
    faulthandler.dump_traceback_later(0.3, exit=True)
"""


def test_a_timer_the_code_arms_never_ends_the_run_before_the_test_is_reported(tmp_path):
    # Why test_a_function_that_arms_faulthandler_never_ends_the_check failed now and then: the code a proof ran armed
    # faulthandler's timer with exit=True, and the run ended before pytest reported the test. pytest cancels the
    # timer once it has reported a failure, so a failing proof lost the race only while its failure was written out;
    # a test that passes never gets that far. Here one passes, and its teardown waits past the timer.
    (tmp_path / "test_timer.py").write_text(TIMER_TEST, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        run = sandbox.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                           str(tmp_path / "test_timer.py")], tmp_path, ws.env(), 120)
    finally:
        ws.cleanup()
    assert re.search(r"\b1 passed\b", run.output) and "Timeout" not in run.output, run.output[-1500:]


NO_NULL_DEVICE = """import os
import sys

import pytest

# As Windows' sandbox on GitHub's runners does: the null device can't be opened
os.devnull = os.path.join(os.path.dirname(os.path.abspath(__file__)), "no-such-folder", "nul")
sys.exit(pytest.main(sys.argv[1:]))
"""


def test_your_tests_run_where_the_null_device_cannot_be_opened(tmp_path):
    # CI run 49935284870, Windows: under --isolate, pytest stopped as it started with "PermissionError: [Errno 13]
    # Permission denied: 'nul'", opening the null device to stand in for stdin, so no proof could be checked there.
    (tmp_path / "test_one.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    (tmp_path / "launch.py").write_text(NO_NULL_DEVICE, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        argv = [sys.executable, str(tmp_path / "launch.py"), "-q", "-p", "no:cacheprovider", str(tmp_path / "test_one.py")]
        bare = sandbox.run(argv, tmp_path, ws.env(), 120)
        run = sandbox.run(argv[:2] + ["-p", "llmproof_plugin"] + argv[2:], tmp_path, ws.env(), 120)
    finally:
        ws.cleanup()
    assert "no-such-folder" in bare.output and not re.search(r"\b1 passed\b", bare.output), bare.output[-1500:]
    assert re.search(r"\b1 passed\b", run.output), run.output[-1500:]


@pytest.mark.skipif(os.name != "nt", reason="the job object is Windows's; POSIX has RLIMIT_NPROC, tested below")
def test_a_run_on_windows_cannot_start_more_processes_than_its_job_allows(tmp_path):
    script = tmp_path / "many.py"
    (tmp_path / "sleeper.py").write_text(SLEEPER, encoding="utf-8")
    script.write_text("import os, subprocess, sys\nsleeper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "
                      "'sleeper.py')\nstarted = []\ntry:\n    for _ in range(sandbox_limit + 20):\n"
                      "        started.append(subprocess.Popen([sys.executable, sleeper]))\n"
                      "except OSError as exc:\n    print('refused after', len(started), flush=True)\n"
                      "for p in started:\n    p.kill()\n".replace("sandbox_limit", str(sandbox.PROCESS_LIMIT)),
                      encoding="utf-8")
    run = sandbox.run([sys.executable, str(script)], tmp_path, dict(os.environ), 300)
    assert "refused after" in run.output, run.output[-800:]
    assert int(run.output.split("refused after")[1].split()[0]) < sandbox.PROCESS_LIMIT


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_NPROC counts processes per user on Linux")
def test_a_run_on_linux_cannot_start_unbounded_processes(tmp_path):
    ws = sandbox.Workspace()
    try:
        script = tmp_path / "many.py"
        script.write_text("import os\nimport llmproof_harness\nllmproof_harness.limit_processes()\nn = 0\n"
                          "try:\n    while n < 100000:\n        if os.fork() == 0:\n            os.pause()\n"
                          "        n += 1\nexcept OSError:\n    print('refused after', n, flush=True)\n",
                          encoding="utf-8")
        run = sandbox.run([sys.executable, str(script)], tmp_path, ws.env(), 120)
    finally:
        ws.cleanup()
    refused = re.search(r"refused after (\d+)", run.output)
    assert refused and int(refused.group(1)) <= sandbox.PROCESS_LIMIT, run.output[-1500:]


TEST_THAT_STARTS_A_SERVER = '''import os, subprocess, sys, time
from calc import double


def test_double():
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    child = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "sleeper.py")],
                             **flags)
    with open(PIDS, "a", encoding="utf-8") as fh:
        fh.write(f"{child.pid}\\n")
    time.sleep(60)
    assert double(2) == 4
'''


def test_stopping_a_check_with_ctrl_c_leaves_no_process_behind(make_repo, tmp_path):
    pids = tmp_path / "pids.txt"
    repo = make_repo({"calc.py": "def double(x: int) -> int:\n    return x * 2\n", "sleeper.py": SLEEPER,
                      "test_calc.py": TEST_THAT_STARTS_A_SERVER.replace("PIDS", repr(str(pids)))},
                     {"calc.py": "def double(x: int) -> int:\n    return x + x\n"})
    temp = tmp_path / "temp"
    temp.mkdir()
    env = dict(os.environ, PYTHONUTF8="1", TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp),
               PYTHONPATH=os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]))
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    proc = subprocess.Popen([sys.executable, "-m", "llmproof", "check", str(repo), "--examples", "5", "--jobs", "1"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    try:
        deadline = time.monotonic() + 120
        while not (pids.exists() and pids.read_text(encoding="utf-8").strip()) and time.monotonic() < deadline:
            time.sleep(0.5)
        assert pids.exists(), "the test never started its server"
        proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        assert proc.wait(timeout=60) == 130  # stopped within a minute, with the exit code for a stop
    finally:
        if proc.poll() is None:
            proc.kill()
    started = [int(p) for p in pids.read_text(encoding="utf-8").split()]
    try:
        assert all(_gone(pid) for pid in started), started
    finally:
        for pid in started:
            _kill(pid)
    assert not list(temp.glob("llmproof-*"))  # and it cleaned up after itself


CHANGED_PRICE = ("def price(cost: int, n: int) -> int:\n    if n >= 10 and cost > 0:\n        return cost * n - n\n"
                 "    return cost * n\n")
PRICE_TESTS = "from calc import price\n\n\ndef test_price():\n    assert price(2, 1) == 2\n"


@pytest.mark.parametrize("phase", ["inputs", "baseline", "new tests", "replay", "planted bugs", "shrinking", "checks"])
def test_ctrl_c_in_any_phase_stops_the_check_with_its_exit_code_and_leaves_nothing(make_repo, tmp_path, monkeypatch,
                                                                                    capsys, phase):
    # C5: Ctrl+C at any point ends the check at once, says so, exits 130, and leaves no workspace, and the next
    # check of the project runs as usual. llmproof's handler stops every run and raises KeyboardInterrupt (cli),
    # here as the check enters each phase in turn, so each phase is hit for sure.
    import threading

    from llmproof import cli, engine

    repo = make_repo({"calc.py": "def price(cost: int, n: int) -> int:\n    return cost * n\n", "test_calc.py": PRICE_TESTS},
                     {"calc.py": CHANGED_PRICE, "test_calc.py": PRICE_TESTS + "\n\ndef test_more():\n    assert price(1, 1) == 1\n"})
    temp = tmp_path / "temp"
    temp.mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(sandbox.tempfile, "tempdir", None)  # read again from the variables above
    monkeypatch.setattr(sandbox, "_stopping", threading.Event())  # stop_all() below stops this test's runs only
    monkeypatch.setattr(cli, "_stop_runs_on", lambda *signals: None)  # leave pytest's own signal handlers alone
    entered = []
    clock = engine._Clock.__call__

    def interrupted(self, name):
        if name == phase:
            entered.append(name)
            sandbox.stop_all()
            raise KeyboardInterrupt
        return clock(self, name)

    monkeypatch.setattr(engine._Clock, "__call__", interrupted)
    monkeypatch.setattr(sys, "argv", ["llmproof", "check", str(repo), "--examples", "10", "--jobs", "1", "--quiet"])
    with pytest.raises(SystemExit) as stopped:
        cli.entry()
    assert entered == [phase] and stopped.value.code == 130
    assert "llmproof: stopped" in capsys.readouterr().err
    assert not list(temp.glob("llmproof-*")), [p.name for p in temp.iterdir()]
    monkeypatch.setattr(engine._Clock, "__call__", clock)
    monkeypatch.setattr(sandbox, "_stopping", threading.Event())
    from llmproof.engine import Options, check

    again = check(Options(path=str(repo), python=sys.executable, examples=10, jobs=1))
    assert again.verdict == "proven" and not again.stopped


@pytest.mark.skipif(sys.platform != "win32", reason="Windows calls console handlers; POSIX's signals are tested above")
def test_ctrl_c_in_a_windows_console_stops_every_run_and_leaves_stopping_llmproof_to_python(monkeypatch):
    # Windows calls the handler on a thread of its own, which coverage doesn't follow: here it is called directly,
    # and registered with a stand-in, so this test process's own Ctrl+C stays as it was.
    import ctypes

    from llmproof import cli

    registered = []

    class Kernel32:
        def SetConsoleCtrlHandler(self, handler, add):
            registered.append((handler, add))
            return 1

    monkeypatch.setattr(ctypes, "WinDLL", lambda name: Kernel32())
    monkeypatch.setattr(cli, "_console_handlers", [])
    stops = []
    monkeypatch.setattr(sandbox, "stop_all", lambda: stops.append(1))
    cli._stop_runs_on_console_events()
    (handler, added), = registered
    assert added and cli._console_handlers == [handler]  # kept alive: Windows calls it later
    assert [handler(event) for event in (0, 1, 2, 5)] == [0, 0, 0, 0]  # always on to Python's handler, which stops llmproof
    assert len(stops) == 3  # Ctrl+C, Ctrl+Break and the console closing stop every run; logging off doesn't
