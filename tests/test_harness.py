"""The harness: reading type hints, planning inputs, recording behaviour, and swapping in a mutant."""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import enum
import importlib
import io
import json
import os
import socket
import sys
import threading
import time
import types
import typing
from decimal import Decimal
from pathlib import Path

import pytest

from llmproof import _harness as h
from llmproof import outcomes, render


class Tier(enum.Enum):
    BASIC = 1
    GOLD = 2


@dataclasses.dataclass
class Point:
    x: int
    y: int = 0


class Counter:
    def __init__(self, start: int = 0):
        self.value = start

    def add(self, n: int) -> int:
        self.value += n
        return self.value


def _target(fn, name=None):
    module = types.ModuleType("scratch")
    setattr(module, name or fn.__name__, fn)
    return h.resolve_target(module, name or fn.__name__)


def _call(target, row):
    return h.call_once(target, row, h.Watchdog(lambda: None), 2.0)


def test_describe_reads_common_annotations():
    assert h.describe(int) == (("int",), True)
    assert h.describe(typing.Optional[str]) == (("union", [("str",), ("none",)]), True)
    assert h.describe(typing.List[float]) == (("list", ("float",)), True)
    assert h.describe(typing.Dict[str, int]) == (("dict", ("str",), ("int",)), True)
    assert h.describe(Tier) == (("enum", Tier), True)
    spec, declared = h.describe(Point)
    assert spec[0] == "class" and [f[0] for f in spec[2]] == ["x", "y"] and declared
    assert h.describe(typing.Iterator[memoryview]) == (None, False)  # cannot be generated
    assert h.describe(typing.Any) == (("any",), False)  # can be guessed, but is not declared


def test_plan_starts_with_a_typical_call_then_the_boundaries_the_code_names():
    params = [h.Param("quantity", "POSITIONAL_OR_KEYWORD", ("int",), True, None, "int")]
    rows = h.plan(params, 50, h.Gen(1, {"int": [10]}))
    values = [row[0]["v"] for row in rows]
    assert values[0] == 3
    assert values[1:4] == [10, 9, 11]
    assert len(rows) == len({json.dumps(r) for r in rows}) == 50


def test_plans_are_reproducible_from_the_seed():
    params = [h.Param("s", "POSITIONAL_OR_KEYWORD", ("str",), True, None, "str")]
    assert h.plan(params, 80, h.Gen(7)) == h.plan(params, 80, h.Gen(7))


def test_values_survive_the_round_trip_through_a_recipe():
    for value in [None, True, 3, -0.0, float("inf"), "héllo", b"\x00\xff", [1, (2, 3)], {"a": {1, 2}},
                  frozenset({"x"}), Decimal("1.10"), Tier.GOLD]:
        assert h.build(h.to_recipe(value)) == value


def test_type_contracts_say_exactly_what_is_wrong():
    assert h.check_type(3, int) is None
    assert h.check_type(3, float) is None  # an int is fine where a float is declared
    assert h.check_type(None, typing.Optional[int]) is None
    assert h.check_type(None, int) == {"where": "result", "expected": [["builtins", "int"]], "got": "NoneType"}
    assert h.check_type(["a", 1], typing.List[str])["where"] == "items"


def test_a_crash_records_where_it_happened_and_whether_it_was_on_purpose():
    def divide(a: int, b: int) -> float:
        return a / b

    def refuse(a: int) -> int:
        raise ValueError("no")

    crash = _call(_target(divide), [{"v": 1}, {"v": 0}])
    assert crash["k"] == "raise" and crash["x"] == ["builtins", "ZeroDivisionError"]
    assert crash["deliberate"] is False and crash["at"][0] == __file__
    assert _call(_target(refuse), [{"v": 1}])["deliberate"] is True


def test_methods_record_the_state_they_leave_the_object_in():
    module = types.ModuleType("scratch")
    module.Counter = Counter
    target = h.resolve_target(module, "Counter.add")
    assert [p.name for p in target.params] == ["self", "n"]
    outcome = _call(target, [{"new": [__name__, "Counter", {"start": {"v": 5}}]}, {"v": 2}])
    assert outcome["r"] == {"v": 7}
    assert outcome["m"]["0"] == {"o": [__name__, "Counter", {"d": [[{"v": "value"}, {"v": 7}]]}]}


def test_the_return_annotation_is_checked_on_every_call():
    def parse(text: str) -> int:
        return None if not text else len(text)

    assert _call(_target(parse), [{"v": ""}])["c"]["expected"] == [["builtins", "int"]]
    assert "c" not in _call(_target(parse), [{"v": "abc"}])


def test_a_swapped_module_loads_from_the_replacement_and_ignores_stale_bytecode(tmp_path, monkeypatch):
    package = tmp_path / "swapdemo"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    real = package / "mod.py"
    real.write_text("def answer():\n    return 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    importlib.import_module("swapdemo.mod")  # leaves a .pyc for the real file
    assert list((package / "__pycache__").glob("mod.*.pyc"))
    for name in ("swapdemo.mod", "swapdemo"):
        sys.modules.pop(name)
    replacement = tmp_path / "mutant.py"  # same size as the real file, so only the loader can tell them apart
    replacement.write_text("def answer():\n    return 2\n", encoding="utf-8")
    h.install_override("swapdemo.mod", str(real), str(replacement))
    try:
        module = importlib.import_module("swapdemo.mod")
        assert module.answer() == 2
        assert os.path.samefile(module.__file__, real)  # tracebacks still name the real file
        assert real.read_text(encoding="utf-8") == "def answer():\n    return 1\n"
    finally:
        del sys.meta_path[0]
        for name in ("swapdemo.mod", "swapdemo"):
            sys.modules.pop(name, None)


def test_a_swap_installed_again_moves_ahead_of_the_import_hooks_added_since(monkeypatch, tmp_path):
    # llmproof_pytest installs each swap before pytest starts; llmproof's plugin installs it again once pytest has
    # added its own import hook (the one that rewrites asserts): one swap, first in line, as before
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))  # restored after the test
    real, replacement = str(tmp_path / "mod.py"), str(tmp_path / "old.py")
    h.install_override("swapdemo.mod", real, replacement)
    hook = importlib.machinery.PathFinder()  # stands for the hook pytest adds in between
    sys.meta_path.insert(0, hook)
    h.install_override("swapdemo.mod", real, replacement)
    swaps = [f for f in sys.meta_path if isinstance(f, h._SwapFinder)]
    assert len(swaps) == 1 and sys.meta_path[0] is swaps[0] and sys.meta_path[1] is hook
    h.install_override("swapdemo.other", real, replacement)  # another module's swap is another swap
    assert len([f for f in sys.meta_path if isinstance(f, h._SwapFinder)]) == 2


def test_network_is_blocked_but_this_machine_is_not(network_block):
    network_block()
    with pytest.raises(OSError, match="llmproof blocked"):
        socket.create_connection(("example.com", 80), timeout=1)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        socket.create_connection(server.getsockname(), timeout=2).close()
    finally:
        server.close()


def test_asyncio_and_the_other_ways_out_of_this_machine_are_blocked_too(network_block):
    # 23 December: on Windows asyncio connects with ConnectEx and sends with WSASendTo, never through the socket's own
    # methods, so `await asyncio.open_connection("192.0.2.1", 80)` left the machine (nothing answers at 192.0.2.1: that
    # range is for documents). gethostbyaddr, and sendmsg where a system has it, weren't refused anywhere.
    network_block()

    async def connects():
        await asyncio.open_connection("192.0.2.1", 80)

    async def sends():
        refused = asyncio.get_running_loop().create_future()

        class Sender(asyncio.DatagramProtocol):
            def error_received(self, exc):
                if not refused.done():
                    refused.set_exception(exc)

        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(Sender, local_addr=("127.0.0.1", 0))
        try:
            transport.sendto(b"x", ("192.0.2.1", 9))
            await refused
        finally:
            transport.close()

    for attempt in (connects, sends):
        with pytest.raises(OSError, match="llmproof blocked a network connection to 192.0.2.1"):
            asyncio.run(asyncio.wait_for(attempt(), 5))
    with pytest.raises(OSError, match="llmproof blocked a network lookup of 192.0.2.1"):
        socket.gethostbyaddr("192.0.2.1")
    if hasattr(socket.socket, "sendmsg"):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, pytest.raises(OSError, match="llmproof blocked"):
            udp.sendmsg([b"x"], [], 0, ("192.0.2.1", 9))


def test_this_machine_answers_asyncio_and_its_own_name_under_the_network_block(network_block):
    network_block()

    async def answered():
        server = await asyncio.start_server(lambda _, writer: writer.close(), "127.0.0.1", 0)
        async with server:
            reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
            said = await reader.read()
            writer.close()
            return said

    assert asyncio.run(asyncio.wait_for(answered(), 5)) == b""
    try:  # a server asks for the name of the machine it runs on: that is no other machine
        socket.gethostbyname(socket.gethostname())
    except OSError as exc:  # a system that can't resolve its own name says so itself
        assert "llmproof" not in str(exc), exc


def test_each_reach_for_another_machine_is_counted_and_named(network_block, monkeypatch):
    # A call that reached for another machine is left out (Away). A request sent through the run's proxy connects to
    # this machine, so its first line says which machine it is for; a password in it is never kept.
    proxy, other = socket.create_server(("127.0.0.1", 0)), socket.create_server(("127.0.0.1", 0))
    for name in h.PROXY_NAMES:
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.getsockname()[1]}")
    network_block()

    def sent(line, server=proxy):
        def send():
            with socket.create_connection(server.getsockname(), timeout=5) as conn:
                conn.sendall(line)
        return send

    def sent_by_asyncio(line):
        async def send():
            _, writer = await asyncio.open_connection(*proxy.getsockname())
            writer.write(line)
            await writer.drain()
            writer.close()
        return lambda: asyncio.run(asyncio.wait_for(send(), 5))

    def reached(action):
        h.Away.host, before = "", h.Away.times
        try:
            action()
        except OSError:
            pass
        return h.Away.host if h.Away.times != before else None

    try:
        for action, host in [
            (lambda: socket.create_connection(("api.example.com", 443), timeout=5), "api.example.com"),
            (lambda: socket.create_connection(("192.0.2.1", 443), timeout=5), "192.0.2.1"),
            (lambda: socket.gethostbyname("db.example.com"), "db.example.com"),
            (sent(b"CONNECT api.example.com:443 HTTP/1.1\r\n\r\n"), "api.example.com"),
            (sent(b"GET http://fx.example.com/USD HTTP/1.1\r\n\r\n"), "fx.example.com"),
            (sent(b"GET http://me:secret@fx.example.com:8080/ HTTP/1.1\r\n\r\n"), "fx.example.com"),
            (sent(b"CONNECT [2001:db8::1]:443 HTTP/1.1\r\n\r\n"), "2001:db8::1"),
            (sent(b"\x05\x01\x00"), ""),  # a proxy's greeting that names no machine: still a reach for one
            (sent_by_asyncio(b"CONNECT api.example.com:443 HTTP/1.1\r\n\r\n"), "api.example.com"),
            (sent(b"GET / HTTP/1.1\r\n\r\n", other), None),  # a server of your own, on this machine
            (lambda: socket.gethostbyname(socket.gethostname()), None),
        ]:
            assert reached(action) == host
    finally:
        proxy.close()
        other.close()


def test_a_call_a_law_or_an_input_that_reaches_another_machine_is_recorded_as_just_that(network_block):
    # Whatever such a call returns or raises, the other machine would have answered it: a fallback hides the failure
    # just as well. The same goes for the extra call a law makes, and for an object whose making reached out.
    network_block()

    def lookup(name: str) -> str:
        if name.isupper():  # never on the way in, always on the way back: "a" -> "A", which asks another machine
            try:
                return socket.gethostbyname("names.example.com")
            except OSError:
                return "offline"
        return name.upper()

    module = types.SimpleNamespace(lookup=lookup)
    target = h.resolve_target(module, "lookup")
    watchdog = h.Watchdog(lambda: None)
    away = h.call_once(target, [{"v": "NAME"}], watchdog, 5.0)
    assert away["k"] == "skip" and away["away"] == "names.example.com" and "r" not in away
    kept = {}
    plain = h.call_once(target, [{"v": "name"}], watchdog, 5.0, keep=kept)
    assert plain["k"] == "ok" and plain["r"] == {"v": "NAME"} and "away" not in plain
    state = {"probe": None}
    assert h.check_laws(target, [{"v": "name"}], kept, {"idem": {}}, watchdog, 5.0, state) == {}
    assert h.call_once(target, [{"v": "x"}], watchdog, 5.0)["k"] == "ok"  # and the next call starts afresh


SWITCHED_TOTAL = '''_llmproof_active = None


def total(n: int) -> int:
    if _llmproof_active == "off":
        i = 0
        while i <= n:
            i += 1
        return i
    elif _llmproof_active == "slow":
        i = 0
        while i < n:
            i -= 1
        return i
    else:
        i = 0
        while i < n:
            i += 1
        return i
'''

TOTAL_TESTS = '''import pytest

from calc import total


@pytest.fixture(scope="module")
def snapshot():
    return total(3)


def test_total(snapshot):
    assert snapshot == 3 and total(3) == 3


def test_more(snapshot):
    assert snapshot == 3
'''


def test_a_shared_session_gives_each_planted_bug_its_own_verdict_and_fresh_fixtures(tmp_path):
    from llmproof import mutate, sandbox

    assert h.SWITCH == mutate.ACTIVE  # the harness can't import llmproof, so it names the flag itself

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def total(n: int) -> int:\n    return n\n", encoding="utf-8")
    (project / "test_calc.py").write_text(TOTAL_TESTS, encoding="utf-8")
    (tmp_path / "switched.py").write_text(SWITCHED_TOTAL, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        tests = ["test_calc.py::test_total", "test_calc.py::test_more"]
        swap = ws.file("mutant", [{"module": "calc", "file": str(project / "calc.py"),
                                   "replacement": str(tmp_path / "switched.py")}])
        progress = tmp_path / "progress.json"
        # "off" fails test_total, and the module fixture it built with the bug in place must not
        # outlive it: "same" (no such bug, so your code) has to see a fresh one. "slow" never ends.
        runs = [{"id": i, "module": "calc", "tests": tests, "limit": 3} for i in ("off", "same", "slow", "after")]
        job = ws.file("switch", {"progress": str(progress), "runs": runs})
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ws.bin), str(project)]), LLMPROOF_MUTANT=str(swap),
                   LLMPROOF_SWITCH=str(job), PYTHONDONTWRITEBYTECODE="1")
        import subprocess

        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                        "test_calc.py"], cwd=project, env=env, capture_output=True, timeout=60)
        assert json.loads(progress.read_text(encoding="utf-8")) == {"off": "killed", "same": "survived",
                                                                      "hung": "slow",  # and the test that caught it
                                                                      "killers": {"off": "test_calc.py::test_total"}}
    finally:
        ws.cleanup()


SLOW_TESTS = '''import time

import pytest

from calc import total


@pytest.fixture(scope="module")
def snapshot():
    return total(3)


@pytest.mark.parametrize("n", [0, 1, 2, 4, 5])
def test_slowly(snapshot, n):
    time.sleep(0.4)
    assert snapshot == 3 and total(n) == n
'''
# "three" changes only total(3), which no test calls itself: only the module fixture, built with it in place, sees it
SWITCHED_THREE = '''_llmproof_active = None


def total(n: int) -> int:
    if _llmproof_active == "three" and n == 3:
        return 99
    return n
'''


def test_a_shared_session_leaves_a_bug_it_has_not_caught_in_time_to_a_run_of_its_own(tmp_path):
    # From llmshift: one session held two planted bugs its tests let through. It ran all of each bug's 170 tests,
    # 238 s, while the other three sessions were done in 6 s, and then each bug ran them all again in a run of its
    # own, the run that decides a bug the tests miss. A session now gives each bug a time of its own to be caught
    # in; one it hasn't caught by then goes on to its own run, with the fixtures torn down first.
    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def total(n: int) -> int:\n    return n\n", encoding="utf-8")
    (project / "test_calc.py").write_text(SLOW_TESTS, encoding="utf-8")
    (tmp_path / "switched.py").write_text(SWITCHED_THREE, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        tests = [f"test_calc.py::test_slowly[{n}]" for n in (0, 1, 2, 4, 5)]
        swap = ws.file("mutant", [{"module": "calc", "file": str(project / "calc.py"),
                                   "replacement": str(tmp_path / "switched.py")}])
        progress = tmp_path / "progress.json"
        # "same" is no bug at all (your code): every test passes, so within 1 s it can't be caught. "three" is
        # caught only if the module fixture is built again with it in place, not kept from "same"
        runs = [{"id": i, "module": "calc", "tests": tests, "limit": 30, "budget": 1.0} for i in ("same", "three")]
        job = ws.file("switch", {"progress": str(progress), "runs": runs})
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ws.bin), str(project)]), LLMPROOF_MUTANT=str(swap),
                   LLMPROOF_SWITCH=str(job), PYTHONDONTWRITEBYTECODE="1")
        import subprocess

        started = time.monotonic()
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                        "test_calc.py"], cwd=project, env=env, capture_output=True, timeout=60)
        took = time.monotonic() - started
        assert json.loads(progress.read_text(encoding="utf-8")) == {
            "same": "unfinished", "three": "killed", "killers": {"three": "test_calc.py::test_slowly[0]"}}
        assert took < 5 * 0.4 + 0.4 + 3  # "same" stopped after about 1 s of its 2 s of tests
    finally:
        ws.cleanup()


def test_a_call_records_the_changed_lines_it_runs_and_only_those(tmp_path, monkeypatch):
    path = tmp_path / "branchy.py"
    path.write_text("def f(x):\n    if x > 0:\n        return 1\n    return 0\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    branchy = importlib.import_module("branchy")

    def lines(x, only):
        trace = h.LineTrace(str(path), only)
        trace.start()
        try:
            branchy.f(x)
        finally:
            trace.stop()
        return trace.seen

    # Recording only line 3 (a changed line): the input that takes the branch runs it, the other doesn't,
    # whichever order they come in. A suspect-line recording (every line) still sees them all afterwards.
    try:
        assert (lines(5, {3}), lines(-1, {3}), lines(7, {3})) == ({3}, set(), {3})
        assert lines(5, None) == {2, 3} and lines(-1, None) == {2, 4}
    finally:
        h.LineTrace.release()  # this pytest process lives on: nothing may listen to its lines afterwards


DEPENDS = '''import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def test_reads_data():
    assert json.loads((HERE / "data.json").read_text(encoding="utf-8"))["n"] == 1


def test_lists_its_folder():
    assert "data.json" in os.listdir(HERE)


def test_starts_a_process():
    subprocess.run([sys.executable, "--version"], check=True, capture_output=True)


def test_pure():
    assert 1 + 1 == 2
'''


def test_a_baseline_run_writes_down_what_else_each_test_depends_on(tmp_path):
    # So a later check can reuse a test's result only while all of it is unchanged: the project files it opened
    # and the folders it listed while it ran (besides the code it ran, which the line recorder sees), and whether
    # it started a process, whose reads nothing here can see.
    import subprocess

    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "data.json").write_text('{"n": 1}', encoding="utf-8")
    (project / "test_depends.py").write_text(DEPENDS, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        trace = ws.file("trace", {"files": {}, "root": str(project)})
        env = dict(os.environ, PYTHONPATH=str(ws.bin), LLMPROOF_TRACE=str(trace), PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider"],
                       cwd=project, env=env, capture_output=True, timeout=60)
        deps = json.loads(Path(str(trace) + ".out").read_text(encoding="utf-8"))["deps"]
    finally:
        ws.cleanup()
    data = os.path.normcase("data.json")
    assert data in deps["test_depends.py::test_reads_data"]["opened"]
    assert "." in deps["test_depends.py::test_lists_its_folder"]["listed"]
    assert [n for n, d in deps.items() if d["spawned"]] == ["test_depends.py::test_starts_a_process"]
    assert deps["test_depends.py::test_pure"] == {"opened": [], "listed": [], "spawned": False}


LINGERS = '''import threading
import time


def test_leaves_work_behind():
    threading.Thread(target=time.sleep, args=(6,)).start()  # not a daemon: Python waits for it when it exits


def test_fails():
    assert False
'''


def test_a_run_of_your_tests_with_no_planted_bug_ends_without_waiting_for_what_they_left_running(tmp_path):
    # From llmshift: a test leaves two thread-pool workers busy, and Python waits for them when it exits; in the
    # baseline's share that held it, 29 s after the last test, on every first run. A run with no planted bug in
    # place has written down all it found when its session ends, so it ends there, with pytest's exit code. A run
    # with a planted bug in place still exits as usual: a bug that keeps a process from ending is one a test
    # suite notices.
    import subprocess

    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def total(n: int) -> int:\n    return n\n", encoding="utf-8")
    (project / "test_lingers.py").write_text(LINGERS, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        took = {}
        for traced in (True, False):
            out = tmp_path / f"outcomes-{traced}.json"
            env = dict(os.environ, PYTHONPATH=str(ws.bin), LLMPROOF_OUTCOMES=str(out), PYTHONDONTWRITEBYTECODE="1")
            trace = ws.file("trace", {"files": {str(project / "calc.py"): [2]}, "root": str(project)})
            if traced:
                env["LLMPROOF_TRACE"] = str(trace)
            started = time.monotonic()
            done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider"],
                                  cwd=project, env=env, capture_output=True, text=True, timeout=60)
            took[traced] = time.monotonic() - started
            assert done.returncode == 1 and "1 failed, 1 passed" in done.stdout, done.stdout  # the summary, whole
            tests = json.loads(out.read_text(encoding="utf-8"))["tests"]
            assert {n: t["outcome"] for n, t in tests.items()} == {"test_lingers.py::test_leaves_work_behind": "passed",
                                                                 "test_lingers.py::test_fails": "failed"}
            assert Path(str(trace) + ".out").exists() is traced  # the line recorder's record, written at the end
        assert took[True] < 5.0 and took[False] >= 6.0, took
    finally:
        ws.cleanup()


def test_the_shares_of_a_split_run_take_turns_so_each_test_runs_once(tmp_path):
    # Shares used to split the tests up front, by last run's seconds or, on a first run, by count: on llmshift's
    # first run one share drew 72 s of tests and another 20 s, and the run took as long as the slowest. Now each
    # share runs the next chunk no other has claimed, the longest first, until none is left.
    import subprocess

    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "test_long.py").write_text("".join(f"def test_l{i}():\n    pass\n\n\n" for i in range(6)), encoding="utf-8")
    for n in range(3):
        (project / f"test_short{n}.py").write_text("def test_a():\n    pass\n\n\ndef test_b():\n    pass\n",
                                                   encoding="utf-8")
    weights = {f"test_long.py::test_l{i}": 2.0 for i in range(6)}  # last time the long file took 12 of 12.6 seconds
    weights.update({f"test_short{n}.py::test_{x}": 0.1 for n in range(3) for x in "ab"})
    ws = sandbox.Workspace()

    def shares(count: int, claims: Path) -> list:
        job = ws.file("shard", {"count": 3, "weights": weights, "claims": str(claims)})
        outs = [tmp_path / f"{claims.name}-{i}.json" for i in range(count)]
        runs = [subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider"],
                                 cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=dict(os.environ, PYTHONPATH=str(ws.bin), LLMPROOF_SHARD=str(job),
                                          LLMPROOF_OUTCOMES=str(out), PYTHONDONTWRITEBYTECODE="1"))
                for out in outs]  # side by side, as llmproof runs them
        for run in runs:
            run.wait(timeout=60)
        return [sorted(json.loads(out.read_text(encoding="utf-8"))["tests"]) for out in outs]

    try:
        together = tmp_path / "together"
        together.mkdir()
        found = shares(3, together)
        every = [test for share in found for test in share]
        assert len(every) == len(set(every)) == 12  # each test in exactly one share
        for share in found:  # a short file is kept whole, its fixtures shared as before
            for short in {t.split("::")[0] for t in share if t.startswith("test_short")}:
                assert sum(t.startswith(short + "::") for t in share) == 2, share
        # The long file is cut test by test and comes first: with its six tests claimed by others, a share runs
        # the short files, whole, and nothing else.
        taken = tmp_path / "taken"
        taken.mkdir()
        for chunk in range(6):
            (taken / str(chunk)).touch()
        assert shares(1, taken) == [sorted(f"test_short{n}.py::test_{x}" for n in range(3) for x in "ab")]
    finally:
        ws.cleanup()


class _Registry:
    def __init__(self, entries: dict, /):
        self.entries = dict(entries)

    @classmethod
    def default(cls) -> "_Registry":
        return cls({"x": 0})

    @staticmethod
    def broken() -> "_Registry":
        raise RuntimeError("needs a server")


def test_a_class_llmproof_cannot_build_is_made_by_its_factories_and_your_tests(monkeypatch):
    monkeypatch.setattr(h, "_MADE", {})
    monkeypatch.setattr(h, "MAKERS", {"_Registry": [{"args": [{"d": [[{"v": "a"}, {"v": 1}]]}], "kwargs": {}},
                                                    {"args": [{"v": "not a dict"}, {"v": 2}], "kwargs": {}}]})
    spec, declared = h._describe_class(_Registry, 0)
    assert spec[0] == "made" and declared
    module, name = _Registry.__module__, _Registry.__qualname__
    assert spec[2] == [{"call": [module, f"{name}.default"]},  # broken() raised, so it was left out
                       {"newp": [module, name, [{"d": [[{"v": "a"}, {"v": 1}]]}], {}]}]  # and so was the bad call
    made = h.build(h.Gen(0).typical(spec))
    assert isinstance(made, _Registry) and made.entries == {"x": 0}


class _AppError(Exception):
    pass


class _HTTPError(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(status, reason)
        self.status = status


def test_exceptions_are_made_as_python_makes_them_and_each_is_the_kind_asked_for():
    # From tabato/viral-ops: "nothing was checked: the changed function takes an Exception". Python's own errors, and
    # a project's that keep Python's constructor, have no type hints to build them from.
    spec, declared = h.describe(Exception)
    made = [h.build(r) for r in spec[2]]
    assert spec[0] == "made" and declared and all(isinstance(e, Exception) for e in made)
    assert {type(e) for e in made} >= {Exception, ValueError, KeyError, TimeoutError, FileNotFoundError}
    assert [e.args for e in made if type(e) is Exception] == [("something went wrong",), (), ("bad value: 'x'", 42)]
    assert {type(e) for e in map(h.build, h.describe(KeyError)[0][2])} == {KeyError}  # only what was asked for
    oserrors = {type(e) for e in map(h.build, h.describe(OSError)[0][2])}
    assert oserrors == {OSError, TimeoutError, ConnectionError, FileNotFoundError, PermissionError}
    own = [h.build(r) for r in h.describe(_AppError)[0][2]]
    assert [type(e) for e in own] == [_AppError] * 3 and str(own[0]) == "something went wrong"
    assert h.describe(_HTTPError)[0][0] == "class"  # a constructor of its own is read by its type hints, as before
    assert h.describe(UnicodeDecodeError) == (None, False)  # needs five arguments: still left out


class _Shape(abc.ABC):
    @abc.abstractmethod
    def area(self) -> float: ...


class _Square(_Shape):
    def __init__(self, side: float):
        self.side = side

    def area(self) -> float:
        return self.side * self.side


class _Rounded(_Shape, abc.ABC):  # abstract too: passed over, and its own subclass is found
    pass


class _Circle(_Rounded):
    def __init__(self, radius: float):
        self.radius = radius

    def area(self) -> float:
        return 3.14 * self.radius ** 2


def test_an_abstract_class_of_yours_is_given_its_subclasses_and_one_of_a_package_none():
    spec, declared = h.describe(_Shape)
    assert spec[0] == "union" and declared
    assert {s[1] for s in spec[1]} == {_Square, _Circle}
    assert all(isinstance(h.build(h.Gen(0).typical(s)), _Shape) for s in spec[1])
    import collections.abc
    import numbers
    assert h.describe(collections.abc.Sequence) == (None, False)  # the standard library's: no subclasses of its own
    assert h.describe(numbers.Integral)[0] == ("int",)  # as before
    assert not h._own_module("json") and not h._own_module("no.such.module") and h._own_module(__name__)


_T = typing.TypeVar("_T", bound=_Square)


def test_a_parameter_that_takes_a_class_is_given_your_subclasses_and_the_class_itself():
    # type[X] was "cannot make values" (xarray-7393's index_cls: type[Index]), and so is the type[BaseModel] of
    # every function that parses into a model you pass it
    def named(cls) -> list:
        return [cls.__module__, cls.__qualname__]

    assert h.describe(type[_Shape]) == (("classes", [{"ref": named(_Square)}, {"ref": named(_Circle)}]), True)
    assert h.describe(typing.Type[_Square]) == (("classes", [{"ref": named(_Square)}]), True)
    assert h.describe(type[typing.Union[_Square, int]]) == (("classes", [{"ref": named(_Square)}, {"ref": named(int)}]),
                                                           True)
    assert h.describe(type[_T]) == (("classes", [{"ref": named(_Square)}]), True)  # what the TypeVar is bound to
    assert h.describe(type[object]) == (("classes", [{"ref": named(object)}]), True)  # never every class there is
    assert h.describe(type[type])[0] == ("classes", [{"ref": named(type)}])
    assert h.describe(type[typing.Any]) == (("classes", [{"ref": named(object)}]), False)  # any class: a guess
    local = type("Local", (), {})
    local.__qualname__ = "test.<locals>.Local"
    assert h.describe(type[local]) == (None, False)  # no test could import it
    spec = h.describe(type[_Shape])[0]
    gen = h.Gen(1)
    assert gen.typical(spec) == {"ref": named(_Square)} and gen.edges(spec) == spec[1] and gen.rand(spec) in spec[1]
    # a class is a value like any other: built from its name, recorded by it, and written as it
    assert h.build({"ref": named(_Circle)}) is _Circle and h.canon(_Circle) == {"ref": named(_Circle)}
    assert h.to_recipe(_Square) == {"ref": named(_Square)} and h.canon(local)["r"].startswith("<class")
    assert h._spec_of_value(_Square) == ("classes", [{"ref": named(_Square)}]) and h._hashable(spec)
    from llmproof import render
    imp = render.Imports()
    assert render.value({"ref": named(_Circle)}, imp) == "_Circle" and render.value({"ref": named(int)}, imp) == "int"
    assert imp.lines() == [f"from {__name__} import _Circle"]


@pytest.mark.skipif(not hasattr(typing, "TypeAliasType"), reason="type aliases came with Python 3.12")
def test_a_type_alias_is_read_as_what_it_stands_for():
    # `type Grid = list[list[int]]` was a name llmproof couldn't read; NumPy 2.5's NDArray[X] is one too
    alias = getattr(typing, "TypeAliasType")
    grid = alias("Grid", list[list[int]])
    assert h.describe(grid) == (("list", ("list", ("int",))), True)
    item = typing.TypeVar("item")
    pair = alias("Pair", tuple[item, item], type_params=(item,))
    assert h.describe(pair[int]) == (("tuple", [("int",), ("int",)]), True)
    assert h.describe(typing.Optional[pair[str]]) == (("union", [("tuple", [("str",), ("str",)]), ("none",)]), True)


def _double(n: int) -> int:
    return n * 2


def _wrapped(func):
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)
    return wrapper


@_wrapped
def _hidden(n: int) -> int:
    return n


def test_a_parameter_that_takes_a_function_is_given_lambdas_a_test_can_show():
    # Callable was "cannot make values", so sphinx's Sphinx.connect(event, callback) went unchecked, and with it
    # every function that takes a key, a callback or a hook
    import collections.abc
    from llmproof import render

    assert h.describe(typing.Callable[[int], int]) == (("callable", ("int",), True), True)  # gives back an int
    assert h.describe(typing.Callable[[int], str]) == (("callable", ("str",), False), True)  # an int is no str
    assert h.describe(typing.Callable[[], int]) == (("callable", ("int",), False), True)  # nothing to give back
    assert h.describe(typing.Callable[..., None]) == (("callable", ("none",), False), True)
    assert h.describe(typing.Callable) == (("callable", h._ANY, True), False)  # what it returns: a guess
    assert h.describe(collections.abc.Callable) == (("callable", h._ANY, True), False)
    assert h.describe(callable) == (("callable", h._ANY, True), False)  # `F: callable`, as Solverz writes it
    assert h.describe(collections.abc.Callable[[str], str]) == (("callable", ("str",), True), True)
    assert h.describe(typing.Callable[[int], memoryview]) == (None, False)  # a result llmproof can't make
    assert h.describe(typing.Optional[typing.Callable[[int], int]])[0] == ("union", [("callable", ("int",), True),
                                                                                    ("none",)])
    gen = h.Gen(3)
    spec = ("callable", ("int",), True)
    assert gen.typical(spec) == {"lam": ["arg"]}
    assert gen.typical(("callable", ("str",), False)) == {"lam": ["ret", {"v": "hello"}]}
    edges = gen.edges(spec)
    failing = {"mock": {"raise": ["builtins", "RuntimeError", "callback failed"]}}
    assert edges[:3] == [{"lam": ["arg"]}, {"mock": {"ret": {"v": 3}}}, failing] and len(edges) == 7
    assert {"lam": ["ret", {"v": 0}]} in edges
    assert gen.edges(("callable", h._ANY, False)) == [{"mock": {"ret": {"v": None}}}, failing,
                                                     *({"lam": ["ret", r]} for r in h._CALLBACK_RESULTS)]
    assert all(h._buildable(gen.rand(spec)) for _ in range(30))
    drawn = [gen.rand(("callable", h._ANY, True)) for _ in range(40)]
    assert {next(iter(r)) for r in drawn} == {"lam", "mock"} and {r["lam"][0] for r in drawn if "lam" in r} == \
        {"arg", "ret"}
    # built as the test writes it: the same function, and a new value at each call
    given_back = h.build({"lam": ["arg"]})
    assert given_back(5, 6, x=7) == 5
    fresh = h.build({"lam": ["ret", {"l": []}]})
    assert fresh() == [] and fresh(1) is not fresh(1)
    assert h._buildable({"lam": ["arg"]}) and h._buildable({"lam": ["ret", {"v": 1}]})
    assert not h._buildable({"lam": ["ret", {"o": ["m", "C", None]}]}) and not h._buildable({"lam": ["what"]})
    imp = render.Imports()
    assert render.value({"lam": ["arg"]}, imp) == "lambda first, *args, **kwargs: first"
    assert render.value({"lam": ["ret", {"l": [{"v": 1}]}]}, imp) == "lambda *args, **kwargs: [1]"
    # a function of yours, or Python's, is recorded by its name, and so can come from your tests' calls
    assert h.canon(_double) == {"ref": [__name__, "_double"]} and h.build({"ref": [__name__, "_double"]}) is _double
    assert h.canon(len) == {"ref": ["builtins", "len"]} and render.value({"ref": ["builtins", "len"]}, imp) == "len"
    assert h.to_recipe(_double) == {"ref": [__name__, "_double"]}
    assert h.canon(given_back) == h.canon(lambda: 0) == {"o": ["builtins", "function", None]}  # no name to import
    assert h.canon(_hidden.__wrapped__)["o"][1] == "function"  # its name leads to the decorator's wrapper, not to it
    assert h.canon("".join)["o"][1] == "builtin_function_or_method"  # a bound method: no name of its own
    stray = types.FunctionType(_double.__code__, {}, "stray")
    stray.__module__ = "no.such.module"
    assert h.canon(stray)["o"][1] == "function"
    # a function as a default: it, and lambdas in its place
    assert h._spec_of_value(_double) == ("callable", h._ANY, True) and h._spec_of_value(len)[0] == "callable"
    assert h._hashable(spec)


def test_a_callback_that_records_its_calls_is_compared_by_them():
    # A lambda showed what your code did with what a callback returned, never whether it called it, how often, or
    # with what: a retry loop that gives up one attempt early raised the same error as before
    from unittest import mock

    from llmproof import outcomes as oc

    spy = h.build({"mock": {"ret": {"v": 7}}})
    assert isinstance(spy, mock.Mock) and spy(1, key="a") == 7 and spy() == 7
    assert h.canon(spy) == {"calls": [2, [[{"t": [{"v": 1}]}, {"d": [[{"v": "key"}, {"v": "a"}]]}], [{"t": []}, {"d": []}]]]}
    failing = h.build({"mock": {"raise": ["builtins", "RuntimeError", "callback failed"]}})
    with pytest.raises(RuntimeError, match="callback failed"):
        failing()
    many = mock.Mock()
    for n in range(60):
        many(n)
    kept = h.canon(many)["calls"]
    assert kept[0] == 60 and len(kept[1]) == h._CALLS_KEPT  # past 50, only how many
    assert h._buildable({"mock": {"ret": {"v": 1}}}) and h._buildable({"mock": {"raise": ["builtins", "E", "m"]}})
    assert not h._buildable({"mock": {"ret": {"o": ["m", "C", None]}}}) and not h._buildable({"mock": {"raise": []}})
    assert not h._buildable({"mock": []})
    # it changes as it is called, so what each version did with it is recorded, even where the call raised; the law
    # that a function leaves its arguments alone is not about the callbacks it calls
    target = h.resolve_target(_retrying_module(), "fetch")
    row = [{"mock": {"raise": ["builtins", "RuntimeError", "callback failed"]}}, {"v": 3}]
    outcome = _call(target, row)
    assert outcome["k"] == "raise" and outcome["m"]["0"]["calls"][0] == 3
    values = [h.build(r) for r in row]
    assert h._passed_in(target, values) == []
    calm = _call(target, [{"mock": {"ret": {"v": "x"}}}, {"v": 3}])
    assert calm["k"] == "ok" and calm["m"]["0"]["calls"][0] == 1 and "law" not in calm
    fewer = dict(outcome, m={"0": {"calls": [2, outcome["m"]["0"]["calls"][1][:2]]}})
    assert oc.same_outcome(outcome, outcome) and oc.same_outcome(outcome, fewer) is False
    from llmproof import engine
    assert engine._arg_changes(outcome, fewer) == outcome["m"] and engine._arg_changes(outcome, calm) is None
    assert oc.same_value({"calls": [1, [[{"t": [{"f": "0.1"}]}, {"d": []}]]]},
                         {"calls": [1, [[{"t": [{"f": "0.10000000000000002"}]}, {"d": []}]]]})  # floats as floats
    assert oc.same_value({"nd": ["float64", [1], {"l": [{"f": "0.1"}]}]},
                         {"nd": ["float64", [1], {"l": [{"f": "0.10000000000000002"}]}]})
    assert not oc.same_value({"nd": ["float64", [1], {"l": [{"f": "0.1"}]}]},
                             {"nd": ["float32", [1], {"l": [{"f": "0.1"}]}]})


def _retrying_module():
    module = types.ModuleType("retrying")

    def fetch(load: typing.Callable[[], str], attempts: int = 3) -> str:
        for attempt in range(attempts):
            try:
                return load()
            except RuntimeError:
                if attempt == attempts - 1:
                    raise
        return ""

    module.fetch = fetch
    return module


def _hang_env(ws, project: Path, swap: Path, limits: dict, **extra) -> dict:
    return dict(os.environ, PYTHONPATH=os.pathsep.join([str(ws.bin), str(project)]), LLMPROOF_MUTANT=str(swap),
                LLMPROOF_TEST_LIMITS=str(ws.file("limits", limits)), PYTHONDONTWRITEBYTECODE="1", **extra)


def test_a_test_a_planted_bug_makes_hang_is_caught_in_seconds_in_a_shared_session(tmp_path):
    # From llmshift: a planted bug made a config search loop forever, and its session waited out an allowance
    # sized for all 171 of the bug's tests, nearly five minutes. Each test now has a limit of its own.
    import subprocess
    import time

    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def total(n: int) -> int:\n    return n\n", encoding="utf-8")
    (project / "test_calc.py").write_text(TOTAL_TESTS, encoding="utf-8")
    (tmp_path / "switched.py").write_text(SWITCHED_TOTAL, encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        tests = ["test_calc.py::test_total", "test_calc.py::test_more"]
        swap = ws.file("mutant", [{"module": "calc", "file": str(project / "calc.py"),
                                   "replacement": str(tmp_path / "switched.py")}])
        progress = tmp_path / "progress.json"
        job = ws.file("switch", {"progress": str(progress),
                                 "runs": [{"id": "slow", "module": "calc", "tests": tests, "limit": 120}]})
        started = time.monotonic()
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                        "test_calc.py"], cwd=project, capture_output=True, timeout=200,
                       env=_hang_env(ws, project, swap, {t: 2.0 for t in tests}, LLMPROOF_SWITCH=str(job)))
        assert json.loads(progress.read_text(encoding="utf-8")) == {"hung": "slow"}
        assert time.monotonic() - started < 30  # the run's own allowance was 120 seconds
    finally:
        ws.cleanup()


def test_a_test_a_planted_bug_makes_hang_ends_its_own_run_as_caught(tmp_path):
    import subprocess
    import time

    from llmproof import sandbox

    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text("def total(n: int) -> int:\n    return n\n", encoding="utf-8")
    (project / "test_calc.py").write_text("from calc import total\n\n\ndef test_total():\n    assert total(3) == 3\n",
                                          encoding="utf-8")
    (tmp_path / "hang.py").write_text("def total(n: int) -> int:\n    while True:\n        n += 1\n", encoding="utf-8")
    ws = sandbox.Workspace()
    try:
        swap = ws.file("mutant", {"module": "calc", "file": str(project / "calc.py"),
                                  "replacement": str(tmp_path / "hang.py")})
        started = time.monotonic()
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:cacheprovider",
                              "test_calc.py"], cwd=project, capture_output=True, timeout=90,
                             env=_hang_env(ws, project, swap, {"test_calc.py::test_total": 2.0}))
        assert run.returncode == 1 and time.monotonic() - started < 30  # failed: the bug was caught, quickly
    finally:
        ws.cleanup()


def test_the_hard_stop_is_armed_again_only_when_it_runs_low(monkeypatch):
    # Arming faulthandler's timer starts a thread (0.2 ms on Windows): a run of quick calls arms it once, and a
    # watchdog with nowhere to write the stack (the pytest plugin's) never arms it.
    armed, cancelled = [], []
    monkeypatch.setattr(h, "_ARM", lambda seconds, **how: armed.append((seconds, how)))
    monkeypatch.setattr(h, "_DISARM", lambda: cancelled.append(True))
    stuck = object()
    dog = h.Watchdog(lambda: None, stuck)
    dog.ready(2.0)
    dog.ready(2.0)
    assert armed == [(2.0 + h.HARD_STOP, {"exit": True, "file": stuck})]
    dog.hard_until = time.monotonic() + 2.5  # less left on it than a call's limit and a second
    dog.ready(2.0)
    assert len(armed) == 2
    dog.rest()
    dog.rest()
    assert cancelled == [True] and dog.hard_until == 0.0
    quiet = h.Watchdog(lambda: None)
    quiet.ready(2.0)
    quiet.rest()
    assert len(armed) == 2 and cancelled == [True]


def test_the_code_it_checks_can_neither_arm_nor_cancel_the_hard_stop(monkeypatch):
    # From llmproof's review of itself: a function being checked (Watchdog.ready) armed faulthandler's timer, one per
    # process, with exit=True, and the harness ended seconds later; every result for the module was lost.
    import faulthandler

    monkeypatch.setattr(faulthandler, "dump_traceback_later", faulthandler.dump_traceback_later)
    monkeypatch.setattr(faulthandler, "cancel_dump_traceback_later", faulthandler.cancel_dump_traceback_later)
    h.keep_the_timer()
    assert faulthandler.dump_traceback_later is not h._ARM
    assert faulthandler.cancel_dump_traceback_later is not h._DISARM
    assert faulthandler.dump_traceback_later(3600, exit=True) is None  # a stand-in: nothing is armed
    assert faulthandler.cancel_dump_traceback_later() is None


def used_formatted(value):
    return f"{value:.16G}"


def used_as_text(value):
    return value.strip().lower()


def used_as_mapping(rows):
    return sorted(rows.items())


def used_in_math(size):
    import math
    return math.sqrt(size) + 1


def used_two_ways(value):
    return value.strip() + f"{value:.2f}"


def used_as_is(value):
    return value


def test_a_parameter_with_no_type_gets_one_from_what_its_code_does_with_it():
    # From SWE-bench (astropy-14508): _format_float(value) formats value with .16G, yet by its name alone ("value")
    # llmproof called it with texts, and never saw the wrong patch crash on 1e-09.
    def spec(func):
        param = h._params_of(func, False)[0][0]
        return param.spec, param.inferred
    assert spec(used_formatted) == (("float",), True)
    assert spec(used_as_text) == (("str",), True)
    assert spec(used_as_mapping) == (("dict", h._ANYKEY, h._ANY), True)
    assert spec(used_in_math) == (("float",), True)
    assert spec(used_two_ways) == (("str",), False)  # the code says two things: its name decides, as before
    assert spec(used_as_is) == (("str",), False)
    assert h._params_of(used_formatted, False)[0][0].meta()["inferred"] is True
    # an abstract type that names what a value can be: any text is hashable (xarray's new_dim: Hashable)
    assert h.describe(typing.Hashable) == (("str",), True)
    import numbers
    assert h.describe(numbers.Real) == (("float",), True) and h.describe(numbers.Integral) == (("int",), True)


def test_the_call_a_stopped_run_was_on_is_read_back_from_its_position(tmp_path):
    # When faulthandler's timer ends a run, nothing else is saved: the engine reads which call was running from the
    # file the harness keeps mapped, and runs the job again with that call recorded as a timeout.
    import struct

    from llmproof import engine

    stuck, at = tmp_path / "out.stuck", tmp_path / "out.at"
    position = h.Position(str(at))
    try:
        position.set(1, 7)
        assert engine._held(stuck, at, 3) is None  # no stack written: the timer did not end it
        stuck.write_text("Thread 0x01 (most recent call first):\n", encoding="utf-8")
        assert engine._held(stuck, at, 3) == (1, 7)
        assert engine._held(stuck, at, 1) is None  # a place past the job's functions
        position.set(0, 0)
        assert engine._held(stuck, at, 1) == (0, 0)
    finally:
        position.view.close()
    for written in (bytes(16), b"\x02", struct.pack("<qq", 2, -1)):  # nothing running yet, cut short, no input
        at.write_bytes(written)
        assert engine._held(stuck, at, 3) is None
    at.unlink()
    assert engine._held(stuck, at, 3) is None
    assert h.Position(None).view is None and h.Position("").view is None
    # A run that ended on its own, after the module imported: where it was, a call or a function's setup (-1)
    for written, place in ((struct.pack("<qq", 2, 4), (1, 4)), (struct.pack("<qq", 1, -1), (0, -1)),
                           (bytes(16), None), (struct.pack("<qq", 4, 0), None), (struct.pack("<qq", 1, -2), None),
                           (b"\x01", None)):
        at.write_bytes(written)
        assert engine._position(at, 3) == place
    at.unlink()
    assert engine._position(at, 3) is None


def test_a_file_is_recorded_without_being_read(tmp_path):
    # From llmproof's review of itself: recording a Watchdog, which holds a file opened for writing, read that file;
    # the error ended the harness, and every result for the module was lost. A file opened for reading would have
    # been read to its end, under the code that holds it.
    path = tmp_path / "notes.txt"
    path.write_text("one\ntwo\n", encoding="utf-8")
    with open(path, encoding="utf-8") as reading, open(tmp_path / "out.txt", "w", encoding="utf-8") as writing:
        kind = [type(reading).__module__, type(reading).__qualname__]
        assert h.canon(writing) == {"io": [*kind, "w"]}
        assert h.canon(types.SimpleNamespace(log=reading)) == {"o": ["types", "SimpleNamespace", {
            "d": [[{"v": "log"}, {"io": [*kind, "r"]}]]}]}
        assert reading.readline() == "one\n"  # where it was: nothing was read
    assert h.canon(reading) == {"io": [*kind, "closed"]}
    buffer = io.StringIO()
    buffer.write("kept")
    assert h.canon(buffer) == {"io": ["_io", "StringIO", {"v": "kept"}]} and buffer.tell() == 4  # what it holds


def _keep(thing) -> int:
    return 1


class _Unreadable:
    def __init__(self):
        self.items = (1 // 0 for _ in range(1))  # raises as it is read


def test_an_argument_that_cannot_be_read_after_the_call_never_ends_the_run():
    target = h.resolve_target(sys.modules[__name__], "_keep")
    outcome = h.call_with(target, [_Unreadable()], h.Watchdog(lambda: None), 2.0)
    assert outcome == {"k": "ok", "r": {"v": 1}, "m": {"0": {"trunc": "_Unreadable"}}}


class _Shelf:
    def __init__(self, held: int = 2):
        self.held = held

    def __len__(self) -> int:
        return self.held

    def __contains__(self, one: int) -> bool:
        return one  # any true value will do for `in`

    def __eq__(self, other: object):
        return self.held == other.held if isinstance(other, _Shelf) else NotImplemented

    def __lt__(self, other: object):
        return self.held < other.held if isinstance(other, _Shelf) else NotImplemented

    def __getitem__(self, at: int) -> int:
        return at * self.held


@pytest.mark.parametrize("name, args, came", [
    ("__len__", [], {"v": 2}), ("__contains__", [{"v": 3}], {"v": True}), ("__getitem__", [{"v": 3}], {"v": 6}),
    ("__eq__", [{"new": [__name__, "_Shelf", {}]}], {"v": True}), ("__eq__", [{"v": 3}], {"v": False}),
    ("__lt__", [{"new": [__name__, "_Shelf", {"held": {"v": 5}}]}], {"v": True})])
def test_a_special_method_is_called_as_code_calls_it(name, args, came):
    target = h.resolve_target(sys.modules[__name__], f"_Shelf.{name}")
    outcome = h.call_once(target, [{"new": [__name__, "_Shelf", {}]}, *args], h.Watchdog(lambda: None), 2.0)
    assert (outcome["k"], outcome.get("r")) == ("ok", came), outcome


def test_a_value_that_an_operator_does_not_take_is_no_crash_of_the_method():
    target = h.resolve_target(sys.modules[__name__], "_Shelf.__lt__")
    outcome = h.call_once(target, [{"new": [__name__, "_Shelf", {}]}, {"v": 3}], h.Watchdog(lambda: None), 2.0)
    assert outcome["x"] == ["builtins", "TypeError"] and not outcomes.is_crash(outcome, Path(__file__).parent)


def test_the_harness_calls_each_special_method_as_a_test_writes_it():
    assert h.SPOKEN.keys() == render.SPOKEN.keys()
    for name, (_, takes) in h.SPOKEN.items():
        assert ("{1}" in render.SPOKEN[name]) == (takes == 1), name


class _Feed:
    def __init__(self):
        self.items = iter([1, 2, 3])

    def take(self) -> int:
        return next(self.items)


def test_a_sequence_leaves_its_object_as_each_step_left_it():
    # Recording what each step left in the object read its iterator to the end, so the next step found it empty.
    sequence = {"self": {"new": [_Feed.__module__, "_Feed", {}]}, "steps": [["take", []], ["take", []], ["take", []]]}
    outcome = h.run_sequence(sys.modules[__name__], "_Feed", sequence, h.Watchdog(lambda: None), 2.0)
    assert outcome == {"k": "seq", "steps": [{"k": "ok", "r": {"v": n}} for n in (1, 2, 3)]}


# Laws a function may keep (see _harness.law_plan), checked call by call.

def law_squeeze(text: str) -> str:
    return " ".join(text.split())


def law_shout(text: str) -> str:
    return text + "!"


def law_unwrap(text: str) -> str:
    if not text.startswith("<"):
        raise ValueError("not wrapped")
    return text[1:]


def law_encode(text: str) -> str:
    return text.replace("%", "%25").replace(" ", "%20")


def law_decode(text: str) -> str:
    return text.replace("%20", " ").replace("%25", "%")


def law_wider(a: int, b: int) -> int:
    return max(a, b)


def law_count(items: list) -> int:
    return len(sorted(items))


def law_count_in_place(items: list) -> int:
    items.sort()
    return len(items)


class LawTag:
    def __init__(self, name: str):
        self.name = name

    def __eq__(self, other):
        return isinstance(other, LawTag) and self.name.strip().lower() == other.name.strip().lower()

    def __hash__(self):
        return hash(self.name.lower())


class LawPoint:
    def __init__(self, x: int):
        self.x = x

    def __eq__(self, other):
        return isinstance(other, LawPoint) and self.x == other.x

    def __hash__(self):
        return hash(self.x)

    def to_dict(self) -> dict:
        return {"x": self.x}

    @classmethod
    def from_dict(cls, data: dict) -> LawPoint:
        return cls(data["x"])


def _tag(name: str) -> dict:
    return {"new": [__name__, "LawTag", {"name": {"v": name}}]}


def _laws(qualname: str, rows: list) -> tuple[dict, dict]:
    """What law_plan tells the engine about a function of this module, and {law: verdicts} over ``rows``."""
    module = sys.modules[__name__]
    target = h.resolve_target(module, qualname)
    plan = h.law_plan(module, qualname, target)
    seen: dict = {}
    for row in rows:
        kept: dict = {}
        out = h.call_once(target, row, h.Watchdog(lambda: None), 2.0, keep=kept)
        if kept and out["k"] == "ok":
            out.setdefault("law", {}).update(h.check_laws(target, row, kept, plan, h.Watchdog(lambda: None), 2.0,
                                                          {"probe": None}))
        for law, verdict in (out.get("law") or {}).items():
            seen.setdefault(law, []).append(verdict)
    return {law: info for law, (info, _) in plan.items()}, seen


def test_each_function_is_checked_for_the_laws_it_could_keep():
    assert set(_laws("law_squeeze", [])[0]) == {"pure", "idem"}
    assert _laws("law_encode", [])[0]["undo"] == {"partner": "law_decode", "does": True, "on": "module", "at": 0}
    assert _laws("law_decode", [])[0]["undo"] == {"partner": "law_encode", "does": False, "on": "module", "at": 0}
    assert set(_laws("law_wider", [])[0]) == {"pure", "idem", "comm"}
    assert set(_laws("LawTag.__eq__", [])[0]) == {"pure", "idem", "alike", "eqhash"}
    assert set(_laws("LawTag.__init__", [])[0]) == {"pure", "alike"}
    assert _laws("LawPoint.to_dict", [])[0]["undo"] == {"partner": "from_dict", "does": True, "on": "class", "at": 0}
    assert _laws("LawPoint.from_dict", [])[0]["undo"] == {"partner": "to_dict", "does": False, "on": "self", "at": 0}


def law_join(*parts: str) -> str:
    return "".join(parts)


def law_pad(text: str, *more: str) -> str:
    return text.strip() + "".join(more)


def law_dumps(*values) -> str:
    return ",".join(map(str, values))


def law_loads(text: str) -> tuple:
    return tuple(text.split(","))


def law_keep(n: int, **extra) -> int:
    return n


def test_a_result_never_takes_the_place_of_args():
    # f(f(x)) puts the result where x was; where x is *args, the result would be spread out: a law no code claims
    assert set(_laws("law_join", [])[0]) == {"pure"}
    assert set(_laws("law_pad", [])[0]) == {"pure", "idem"}  # text comes first, so the result can take its place
    assert set(_laws("law_dumps", [])[0]) == {"pure"}  # no round trip starts from *values
    assert _laws("law_loads", [])[0]["undo"]["partner"] == "law_dumps"
    # **kwargs reaches the function as a dict of its own: nothing the caller hands it there can change
    target = h.resolve_target(sys.modules[__name__], "law_keep")
    out = h.call_once(target, [{"v": 1}, {"d": [[{"v": "k"}, {"l": []}]]}], h.Watchdog(lambda: None), 2.0, keep={})
    assert out["k"] == "ok" and "m" not in out and "law" not in out, out


def test_a_function_that_undoes_another_is_found_by_its_name():
    assert h._undo_names("escape") == [("unescape", True)]
    assert h._undo_names("unescape") == [("escape", False)]  # not also taken for escape, which it ends with
    assert h._undo_names("b64encode") == [("b64decode", True)]
    assert h._undo_names("rgb_to_hex")[0] == ("hex_to_rgb", True)
    assert ("to_dict", False) in h._undo_names("from_dict")
    assert h._undo_names("photo") == [] and h._undo_names("total") == []


def test_each_law_is_held_or_broken_call_by_call():
    assert _laws("law_squeeze", [[{"v": "  a  b "}], [{"v": "a b"}]])[1] == {"idem": ["held", "trivial"]}
    assert _laws("law_shout", [[{"v": "a"}]])[1] == {"idem": ["broke"]}
    assert _laws("law_unwrap", [[{"v": "<<a"}], [{"v": "<a"}]])[1] == {"idem": ["broke", "raised"]}
    assert _laws("law_encode", [[{"v": "a b"}], [{"v": "ab"}]])[1] == {"idem": ["broke", "trivial"],
                                                                       "undo": ["held", "trivial"]}
    assert _laws("law_decode", [[{"v": "a%20b"}]])[1]["undo"] == ["held"]
    assert _laws("law_wider", [[{"v": 1}, {"v": 2}], [{"v": 3}, {"v": 3}]])[1]["comm"] == ["held", "trivial"]
    items = [{"l": [{"v": 2}, {"v": 1}]}]
    assert _laws("law_count", [items])[1] == {"pure": ["held"]}  # an int from a list: idempotence says nothing
    assert _laws("law_count_in_place", [items])[1] == {"pure": ["broke"]}
    point = [{"new": [__name__, "LawPoint", {"x": {"v": 1}}]}]
    assert _laws("LawPoint.to_dict", [point])[1]["undo"] == ["held"]
    assert _laws("LawPoint.from_dict", [[{"d": [[{"v": "x"}, {"v": 2}]]}]])[1]["undo"] == ["held"]
    found = _laws("LawTag.__eq__", [[_tag("a"), _tag("A")], [_tag("a"), _tag(" a")], [_tag("a"), _tag("b")]])[1]
    assert found["eqhash"] == ["held", "broke", "trivial"] and found["alike"] == ["held"] * 3
    assert _laws("LawTag.__init__", [[{"v": "a"}]])[1]["alike"] == ["held"]


def test_a_comparison_is_given_another_object_of_its_class_and_near_copies_first():
    target = h.resolve_target(sys.modules[__name__], "LawTag.__eq__")
    assert target.params[1].spec == target.params[0].spec  # not any value at all, which is never equal
    rows = [[_tag("Ab"), _tag("zz")], [_tag("cd"), _tag("zz")]]
    twins = h.twin_rows(rows)
    assert twins[0] == [_tag("Ab"), _tag("Ab")] and twins[1] == [_tag("cd"), _tag("cd ")]
    assert twins[2:] == rows


class _Queue:
    def __init__(self):
        self.items = iter([1, 2, 3])


def law_drain(queue: _Queue) -> int:
    return sum(queue.items)


def test_what_an_argument_holds_is_never_read_before_the_call():
    # Recording an argument as it was before the call, for the law that the call leaves it alone, read the iterator it
    # held to its end: the function then found it empty, and returned 0 where any caller gets 6.
    target = h.resolve_target(sys.modules[__name__], "law_drain")
    kept: dict = {}
    outcome = h.call_with(target, [_Queue()], h.Watchdog(lambda: None), 2.0, keep=kept)
    assert outcome["r"] == {"v": 6} and "law" not in outcome  # an iterator can't be compared without reading it


# ---- searching for inputs that run a changed line no input ran


def test_a_nudge_stays_in_its_type_and_half_the_time_aims_at_the_constants_the_code_compares_with():
    gen = h.Gen(7, {"int": [400], "str": ["zz"]})
    ints = {step["v"] for _ in range(40) for step in h._steps({"v": 5}, gen)}
    assert {6, 4, 0, 1, -1, 10, -5, 2} <= ints and {399, 400, 401} <= ints and all(type(n) is int for n in ints)
    texts = {step["v"] for _ in range(40) for step in h._steps({"v": "ab"}, gen)}
    assert {"", "a", "b", "AB", "abab", " ab", "zz"} <= texts and all(type(s) is str for s in texts)
    floats = {step["f"] for _ in range(40) for step in h._steps({"f": "1.5"}, gen)}
    assert {"2.5", "0.5", "-1.5", "inf", "nan", "400.0"} <= floats
    assert h._steps({"v": True}, gen) == [{"v": False}]
    assert h._steps({"b": "6869"}, gen) == [{"b": "68"}, {"b": "686900"}, {"b": ""}]
    point_spec = h.describe(Point)[0]
    for _ in range(20):  # a collection keeps its items' type; a fixed tuple its length; a Literal its values
        assert all(type(r["v"]) is int for r in h.nudge({"l": [{"v": 1}, {"v": 2}]}, ("list", ("int",)), gen)["l"])
        pair = h.nudge({"t": [{"v": 1}, {"v": "x"}]}, ("tuple", [("int",), ("str",)]), gen)["t"]
        assert [type(r["v"]) for r in pair] == [int, str] and pair != [{"v": 1}, {"v": "x"}]
        assert h.nudge({"v": "a"}, ("literal", ["a", "b"]), gen) in ({"v": "a"}, {"v": "b"})
        point = h.build(h.nudge(h.Gen(0).typical(point_spec), point_spec, gen))
        assert isinstance(point, Point) and type(point.x) is int and type(point.y) is int


def test_nudging_a_row_changes_only_what_it_may_and_keeps_each_value_in_its_type():
    params = [h.Param("n", "POSITIONAL_OR_KEYWORD", ("int",), True, None, "int", hint=int),
              h.Param("rest", "VAR_POSITIONAL", None, False, None, None, seed_only=True)]
    gen, row = h.Gen(3), [{"v": 3}, {"t": [{"v": "kept"}]}]
    children = [h.nudge_row(row, params, gen) for _ in range(30)]
    assert all(c[1] == row[1] and c[0] != row[0] and type(c[0]["v"]) is int for c in children if c is not None)
    assert sum(c is not None for c in children) > 20
    assert h.nudge_row(row[1:], params[1:], gen) is None  # what your tests pass to *args is never changed


def search_label(code: str, amount: int) -> str:
    if amount >= 1000 and code.startswith("vip-"):
        return "vip"  # the changed line: only the two together run it
    return "normal"


def search_flaky(n: int) -> float:
    if n > 500:
        return time.perf_counter()  # a result that changes by itself
    return 0.0


def _searched(fn, rows, consts, stop_after=None):
    """h.search on fn, from the given first inputs, for the line under its if, as the harness runs it."""
    target, first = _target(fn), fn.__code__.co_firstlineno
    watchdog, calls = h.Watchdog(lambda: None), []
    entry = {"inputs": [list(row) for row in rows],
             "outcomes": [h.call_once(target, row, watchdog, 2.0, __file__, [first + 2]) for row in rows]}

    def run(row, lines, at):
        calls.append((at, row))
        if stop_after is not None and len(calls) > stop_after:
            return None  # out of time
        return h.call_once(target, row, watchdog, 2.0, __file__, lines)

    done = h.search(target, entry, h.Gen(1, consts), [[first + 2, first + 2]], [first + 1, first + 3], [first + 2], run)
    return entry, done, calls


def test_the_search_nudges_inputs_that_ran_until_one_runs_the_changed_line_and_keeps_a_few_that_do():
    rows = [[{"v": "abc"}, {"v": 5}], [{"v": "x"}, {"v": 20}]]
    entry, done, _ = _searched(search_label, rows, {"int": [1000], "str": ["vip-"]})
    found = list(zip(entry["inputs"][2:], entry["outcomes"][2:]))
    assert done["reached"] == 1 and done["kept"] == len(found) == h.SEARCH_PER_LINE, done
    line = search_label.__code__.co_firstlineno + 2
    assert all(o["r"] == {"v": "vip"} and o["lines"] == [line] for _, o in found), found
    assert all(row[1]["v"] >= 1000 and row[0]["v"].startswith("vip-") for row, _ in found)
    assert entry["inputs"][:2] == rows  # the first inputs, as they were
    # Without the constants the code compares with, nothing near those inputs runs it: nothing is added, and once
    # SEARCH_STALL nudges in a row have run no line none ran before, the search gives up
    entry, done, _ = _searched(search_label, rows, {})
    assert done["reached"] == 0 and done["tries"] == h.SEARCH_STALL < h.SEARCH_TRIES and entry["inputs"] == rows


def test_an_input_whose_result_changes_by_itself_is_not_kept():
    entry, done, calls = _searched(search_flaky, [[{"v": 3}]], {"int": [500]})
    assert done["reached"] == done["kept"] == 0 and entry["inputs"] == [[{"v": 3}]] and len(entry["outcomes"]) == 1
    over = [row[0]["v"] for at, row in calls if row[0]["v"] > 500]  # each ran the line, then gave another result
    assert over and all(over.count(n) == 2 for n in over), over


def test_out_of_time_the_search_ends_and_gives_back_the_place_it_took():
    entry, done, calls = _searched(search_label, [[{"v": "abc"}, {"v": 5}]], {"int": [1000], "str": ["vip-"]},
                                   stop_after=3)
    assert [at for at, _ in calls] == [None, 1, 1, 1] and entry["inputs"] == [[{"v": "abc"}, {"v": 5}]] and len(entry["outcomes"]) == 1
    assert done["reached"] == 0


# ------------------------------------------------------------------ the calls your tests make (capture_recipe)

class Money:
    """Pickled as the call that makes it, as sympy's expressions are."""

    def __init__(self, cents: int, currency: str = "EUR"):
        self.cents, self.currency = cents, currency

    def __reduce__(self):
        return Money, (self.cents, self.currency)

    def __eq__(self, other):
        return isinstance(other, Money) and (self.cents, self.currency) == (other.cents, other.currency)


class Tagged:
    """Pickled with keyword arguments and no state, as sympy's Symbol is."""

    __slots__ = ("name", "tags")

    def __init__(self, name: str, *, tags=()):
        self.name, self.tags = name, tuple(tags)

    def __getnewargs_ex__(self):
        return (self.name,), {"tags": self.tags}

    def __getstate__(self):
        return None

    def __eq__(self, other):
        return isinstance(other, Tagged) and (self.name, self.tags) == (other.name, other.tags)

    __hash__ = None


Pair = typing.NamedTuple("Pair", [("a", int), ("b", int)])


class Slots:
    __slots__ = ("x", "y")

    def __init__(self, x: int):
        self.x, self.y = x, [x]


class Kept:
    """Pickled through state of its own making."""

    def __init__(self, n: int):
        self.n = n

    def __getstate__(self):
        return {"twice": self.n * 2}

    def __setstate__(self, state):
        self.n = state["twice"] // 2


class Gauge:
    """Pickled as Python's own __reduce_ex__ pickles sympy's Float: __new__ is given its reading (__getnewargs__), and
    its unit is state of its own."""

    __slots__ = ("reading", "unit")

    def __new__(cls, reading: float, unit: str = "m"):
        made = super().__new__(cls)
        made.reading, made.unit = reading, unit
        return made

    def __getnewargs__(self):
        return (self.reading,)

    def __getstate__(self):
        return {"unit": self.unit}

    def __setstate__(self, state):
        self.unit = state["unit"]

    def __eq__(self, other):
        return isinstance(other, Gauge) and (self.reading, self.unit) == (other.reading, other.unit)

    __hash__ = None


class Reading:
    """Pickled as older sympy's own __reduce_ex__ pickles a Float: a call of its class with its digits, then its
    precision, as state its __setstate__ sets."""

    def __init__(self, digits: str, precision: int = 15):
        self.digits, self.precision = digits, precision

    def __reduce_ex__(self, protocol):
        return type(self), (self.digits,), {"precision": self.precision}

    def __setstate__(self, state):
        self.precision = state["precision"]

    def __eq__(self, other):
        return isinstance(other, Reading) and (self.digits, self.precision) == (other.digits, other.precision)

    __hash__ = None


class Facts(dict):
    """A dict with more to it, as sympy's assumptions about a Symbol are (a StdFactKB)."""

    def __init__(self, *args, source: str = ""):
        super().__init__(*args)
        self.source = source


class Assumed:
    """Pickled as older sympy pickles a Symbol: a call with its name, then its assumptions as state, a dict of their
    own kind."""

    def __init__(self, name: str):
        self.name, self.facts = name, Facts({"real": True}, source="given")

    def __reduce_ex__(self, protocol):
        return type(self), (self.name,), {"facts": self.facts}

    def __eq__(self, other):
        return isinstance(other, Assumed) and (self.name, self.facts) == (other.name, other.facts)

    __hash__ = None


INTERNED: dict = {}


class Interned:
    """One object for each name and level, as sympy keeps one Symbol for each name and assumptions; pickled as older
    sympy pickles a Symbol: a call with its name alone, then its level as state."""

    def __new__(cls, name: str, level: int = 0):
        if (name, level) not in INTERNED:
            made = INTERNED[(name, level)] = super().__new__(cls)
            made.name, made.level = name, level
        return INTERNED[(name, level)]

    def __reduce_ex__(self, protocol):
        return type(self), (self.name,), {"level": self.level}


class Bag(list):
    pass


class Locked:
    def __init__(self):
        self.lock = threading.Lock()


def test_a_value_a_test_passes_is_written_down_as_a_recipe_that_builds_an_equal_one():
    values = [5, "a", [1, (2, 3)], {"k": [1]}, Point(1, 2), Money(250), Tagged("x", tags=["t"]), Pair(1, 2),
              [Point(3)], (Money(1, "USD"), 4), {"price": Money(9)}, {Pair(2, 1), Pair(1, 2)}, Point]
    for value in values:
        recipe = h.capture_recipe(value)
        assert recipe is not None, value
        json.dumps(recipe)  # it travels as JSON, from the run of your tests to the harness
        rebuilt = h.build(recipe)
        assert type(rebuilt) is type(value) and rebuilt == value, (value, recipe)
    assert h.capture_recipe(Money(250)) == {"newp": [__name__, "Money", [{"v": 250}, {"v": "EUR"}], {}]}
    assert h.capture_recipe(Tagged("x"))["newp"][2:] == [[{"v": "x"}], {"tags": {"t": []}}]


def test_an_object_with_state_is_written_down_as_pickle_makes_it_and_kept_when_it_comes_back_the_same():
    # most classes: made by __new__, then given their attributes; their slots; or the state their own methods keep
    assert h.capture_recipe(Counter(3)) == {"obj": [__name__, "Counter", {"d": [[{"v": "value"}, {"v": 3}]]}]}
    for value, same in ((Counter(3), lambda a: a.value == 3), ([Counter(1), Counter(2)], lambda a: a[1].value == 2),
                        (Slots(4), lambda a: (a.x, a.y) == (4, [4])), (Kept(5), lambda a: a.n == 5)):
        recipe = h.capture_recipe(value)
        assert recipe is not None and same(h.build(recipe)), value
        assert h.canon(h.build(recipe)) == h.canon(value)  # the same, as llmproof compares results
    # sympy's Float, as Python pickles it: __new__ is given its digits, and its precision is state; not written down,
    # its calls were left out (SWE-bench run 50817209567, sympy-20801: "tests' calls not written down, by argument
    # type: Float 639")
    recipe = h.capture_recipe([Gauge(2.5, "km"), Gauge(1.0)])
    assert recipe == {"l": [{"obj": [__name__, "Gauge", {"d": [[{"v": "unit"}, {"v": unit}]]}, [h.capture_recipe(n)]]}
                            for n, unit in ((2.5, "km"), (1.0, "m"))]}
    assert h.build(recipe) == [Gauge(2.5, "km"), Gauge(1.0)] and h._buildable(recipe)
    assert h.capture_recipe(Gauge(object())) is None  # what __new__ is given must be written down too
    gauge = recipe["l"][0]["obj"]
    assert not h._buildable({"obj": [*gauge[:3], [{"zz": 1}]]}) and not h._buildable({"obj": [*gauge[:3], {"v": 1}]})
    assert not h._buildable({"obj": [*gauge, []]}) and not h._buildable({"obj": [*gauge[:3], [5]]})
    # as older sympy pickles a Float: a call, Float(digits), then its precision; still left out after that (SWE-bench
    # run 50826071042, sympy-20801: "Float 414")
    recipe = h.capture_recipe(Reading("1.5", precision=53))
    assert recipe == {"obj": [__name__, "Reading", {"d": [[{"v": "precision"}, {"v": 53}]]}, [{"v": "1.5"}], "call"]}
    assert h.build(recipe) == Reading("1.5", precision=53) and h._buildable(recipe)
    assert h.build({"obj": recipe["obj"][:4]}).__dict__ == {"precision": 53}  # by __new__, Reading's digits are missing
    assert not h._buildable({"obj": [*recipe["obj"][:4], "new"]})
    assert not h._buildable({"obj": [*recipe["obj"], "call"]})


def test_recording_a_value_never_changes_an_object_the_test_holds():
    # SWE-bench run 50857832228, sympy-19346's fix: to record {x: y}, Symbol('x') was made again by a call and given
    # its recorded state. The call handed back the x the test held, and the state, a StdFactKB written down as a
    # dict, replaced its assumptions: srepr(x) failed, so did test_dict and test_set, and what they test was reported
    # untested. A value is now left out where its state comes back as other kinds than it was
    assert h.capture_recipe(Assumed("x")) is None
    # or its class hands back one object for the same arguments: Interned("x") is plain, whose level was set to 2
    plain, high = Interned("x"), Interned("x", 2)
    assert h.capture_recipe(high) is None and plain.level == 0 and Interned("x") is plain
    with pytest.raises(ValueError, match="hands back the same object"):
        h.build({"obj": [__name__, "Interned", {"d": [[{"v": "level"}, {"v": 2}]]}, [{"v": "x"}], "call"]})
    assert plain.level == 0
    assert h._same_kinds({"a": [1, (2,)]}, {"a": [1, (2,)]}) and not h._same_kinds({"a": [1, [2]]}, {"a": [1, (2,)]})
    assert not h._same_kinds({"a": 1}, {"b": 1}) and not h._same_kinds([1], [1, 2])
    assert not h._same_kinds({"f": {}}, {"f": Facts()})


def test_a_value_no_recipe_rebuilds_is_not_written_down_and_an_iterator_is_left_unread():
    # one equal only to itself, inside a list or a dict too; state no recipe holds (a lock); a list subclass, which
    # to_recipe would write down as a plain list
    for value in (object(), [1, object()], {"k": object()}, lambda: 1, Locked(), Counter(threading.Lock()), Bag([1])):
        assert h.capture_recipe(value) is None, value
    items = iter([1, 2])
    assert h.capture_recipe(items) is None and next(items) == 1 and h._UNREAD == [False]
    assert h.capture_recipe([iter([3])]) is None and h._UNREAD == [False]
