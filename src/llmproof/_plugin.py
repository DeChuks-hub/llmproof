"""pytest plugin that llmproof loads into the project's own test runs.

llmproof copies this file next to its harness and runs pytest with
``-p llmproof_plugin``. Environment variables choose what it does:

LLMPROOF_TRACE        JSON file naming the changed lines; records which tests run each one
LLMPROOF_OUTCOMES     file to write each test's outcome to
LLMPROOF_MUTANT       JSON file naming a module, its real file, and a replacement file
                      (or a list of them); each module loads from its replacement, which
                      holds a mutant or the old version, and the real files are never touched
LLMPROOF_SELECT       JSON list of test ids; every other test is deselected (an id also
                      selects its parametrised variants, id[...], and a file path every
                      test in the file)
LLMPROOF_TEST_LIMITS  JSON file: {test id: seconds}. With a planted bug in place, a test that
                      runs longer has hung, which counts as caught: in a shared session the
                      bug's verdict says so, and a run of its own ends as failed
LLMPROOF_SHARD        JSON file: this run's share of the tests, {"index", "count", "weights"},
                      for a long run split across processes that run side by side (each
                      collects the same tests and keeps the same share of them)
LLMPROOF_SWITCH       JSON file listing planted bugs held by switched modules (see
                      mutate.switch), each with its tests: the session picks each bug in
                      turn and runs its tests until one fails, writing each verdict to a
                      progress file, instead of the usual single pass over the tests. A bug
                      with a "budget" that no test has caught when it runs out is
                      "unfinished": a run of its own decides it
LLMPROOF_NO_NETWORK=1 refuse network connections, as the harness does
LLMPROOF_MEMORY_MB    each test process's memory cap, as the harness has (0: half this machine's)
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

from llmproof_harness import SWITCH, Watchdog, block_network, install_override, limit_memory, limit_processes, pick_bug

_TRACE = os.environ.get("LLMPROOF_TRACE")
_OUTCOMES = os.environ.get("LLMPROOF_OUTCOMES")
_MUTANT = os.environ.get("LLMPROOF_MUTANT")
_SELECT = os.environ.get("LLMPROOF_SELECT")
_SWITCH = os.environ.get("LLMPROOF_SWITCH")
_SHARD = os.environ.get("LLMPROOF_SHARD")
_LIMITS = os.environ.get("LLMPROOF_TEST_LIMITS")
_limits: dict = {}
if _LIMITS:
    with open(_LIMITS, encoding="utf-8") as _fh:
        _limits = json.load(_fh)
_guard: list = []  # the watchdog that ends a run of its own when one test hangs (made on first use)

if os.environ.get("LLMPROOF_NO_NETWORK") == "1":
    block_network()
if "LLMPROOF_MEMORY_MB" in os.environ:  # a run llmproof started: the same limits as the harness
    limit_memory(int(os.environ["LLMPROOF_MEMORY_MB"] or 0))
    limit_processes()

if _MUTANT:
    with open(_MUTANT, encoding="utf-8") as _fh:
        _swaps = json.load(_fh)
    for _swap in _swaps if isinstance(_swaps, list) else [_swaps]:
        install_override(_swap["module"], _swap["file"], _swap["replacement"])


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


class _LineRecorder:
    """Remembers which test was running each time a changed line ran, and which of the project's
    files each test reached at all (so the next run can start with only the tests that matter)."""

    def __init__(self, files: dict, root: str | None = None):
        self.files = {_norm(f): set(lines) for f, lines in files.items()}
        self.root = _norm(root) + os.sep if root else None
        self.current = None
        self.hits: dict = {}
        self.reached: dict = {}  # test -> the project files whose code it ran
        self._seen: set = set()  # code objects the current test started
        self._codes: dict = {}
        self._tool = None

    def begin(self, nodeid) -> None:
        self.current, self._seen = nodeid, set()
        monitoring = getattr(sys, "monitoring", None)
        if self._tool is not None and monitoring is not None:
            monitoring.restart_events()  # each test sees each function start (and line) at least once

    def end(self) -> None:
        # Stop recording first: reading the file names calls functions of its own, which would land in the set.
        nodeid, seen = self.current, self._seen
        self.current, self._seen = None, set()
        if nodeid is not None and self.root:
            files = {_norm(code.co_filename) for code in seen}
            self.reached[nodeid] = sorted(f for f in files if f.startswith(self.root))

    def _info(self, code):
        try:
            return self._codes[code]
        except KeyError:
            name = _norm(code.co_filename)
            lines = self.files.get(name)
            info = (name, lines) if lines is not None else None
            self._codes[code] = info
            return info

    def _hit(self, name, line):
        if self.current is not None:
            self.hits.setdefault((name, line), set()).add(self.current)

    def start(self) -> None:
        monitoring = getattr(sys, "monitoring", None)
        if monitoring is not None:  # Python 3.12+: cheap, per-location events
            tool = next((t for t in (3, 4, 0, 2, 5, 1) if monitoring.get_tool(t) is None), None)
            if tool is not None:
                monitoring.use_tool_id(tool, "llmproof")
                self._tool = tool

                def on_line(code, line):
                    info = self._info(code)
                    if info is None or line not in info[1]:
                        return monitoring.DISABLE
                    self._hit(info[0], line)
                    return None

                def on_start(code, offset):
                    if self.current is not None:
                        self._seen.add(code)
                    return monitoring.DISABLE  # once per function per test: begin() turns it back on

                monitoring.register_callback(tool, monitoring.events.LINE, on_line)
                monitoring.register_callback(tool, monitoring.events.PY_START, on_start)
                monitoring.set_events(tool, monitoring.events.LINE | monitoring.events.PY_START)
                return

        def local(frame, event, arg):
            if event == "line":
                info = self._info(frame.f_code)
                if info is not None and frame.f_lineno in info[1]:
                    self._hit(info[0], frame.f_lineno)
            return local

        def global_trace(frame, event, arg):
            if self.current is not None:
                self._seen.add(frame.f_code)
            return local if self._info(frame.f_code) is not None else None

        threading.settrace(global_trace)
        sys.settrace(global_trace)

    def stop(self) -> None:
        """Stop recording. Left on, the callback would still run while Python shuts down, after this
        module's globals are gone, and raise into the project's own exit-time code."""
        monitoring = getattr(sys, "monitoring", None)
        if self._tool is not None and monitoring is not None:
            monitoring.set_events(self._tool, 0)
            monitoring.register_callback(self._tool, monitoring.events.LINE, None)
            monitoring.free_tool_id(self._tool)
            self._tool = None
        else:
            threading.settrace(None)
            sys.settrace(None)


_recorder = None
_outcomes: dict = {}
_seconds: dict = {}
_failures: dict = {}
_broken: dict = {}  # test files that could not be collected -> why
_failed = [False]  # whether a test has failed since a switched run last cleared it


def pytest_configure(config):
    global _recorder
    if _TRACE:
        with open(_TRACE, encoding="utf-8") as fh:
            spec = json.load(fh)
        _recorder = _LineRecorder(spec["files"], spec.get("root"))
        _recorder.start()


def pytest_collection_modifyitems(session, config, items):
    if _SELECT:
        _keep_selected(config, items)
    if _SHARD:
        _keep_share(config, items)


def _keep_share(config, items) -> None:
    """Keep this process's share of the tests. Every share sees the same tests and splits them the same
    way: whole files, the longest first, each to the share with the least work so far, except that a
    file longer than half a fair share is split test by test. Work is last run's seconds where known."""
    with open(_SHARD, encoding="utf-8") as fh:
        job = json.load(fh)
    count, weights = job["count"], job.get("weights") or {}
    known = sorted(weights.values())
    usual = known[len(known) // 2] if known else 1.0
    cost = {item.nodeid: weights.get(item.nodeid, usual) for item in items}
    files: dict = {}
    for item in items:
        files.setdefault(item.nodeid.split("::")[0], []).append(item.nodeid)
    fair = sum(cost.values()) / count
    chunks = []
    for nodeids in files.values():
        whole = sum(cost[n] for n in nodeids) <= fair / 2
        chunks += [nodeids] if whole else [[n] for n in nodeids]
    loads, mine = [0.0] * count, set()
    for chunk in sorted(chunks, key=lambda c: (-sum(cost[n] for n in c), c[0])):
        share = loads.index(min(loads))
        loads[share] += sum(cost[n] for n in chunk)
        if share == job["index"]:
            mine.update(chunk)
    drop = [item for item in items if item.nodeid not in mine]
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = [item for item in items if item.nodeid in mine]  # in their order, so fixtures are shared as before


def _keep_selected(config, items) -> None:
    with open(_SELECT, encoding="utf-8") as fh:
        order = {nodeid: i for i, nodeid in enumerate(json.load(fh))}  # the list is in priority order
    rank = [order.get(item.nodeid, order.get(item.nodeid.split("[", 1)[0], order.get(item.nodeid.split("::", 1)[0])))
            for item in items]
    keep = [item for item, r in sorted(zip(items, rank), key=lambda pair: pair[1] if pair[1] is not None else 0)
            if r is not None]  # the likeliest catchers run first, so -x stops early
    drop = [item for item, r in zip(items, rank) if r is None]
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep


def _test_guard():
    """In a run of one planted bug, a watchdog that ends the run as failed (caught) if a test hangs. A
    shared session (LLMPROOF_SWITCH) watches its tests itself."""
    if not _LIMITS or _SWITCH:
        return None
    if not _guard:
        _guard.append(Watchdog(lambda: os._exit(1)))
        _guard[0].start()
    return _guard[0]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    if _recorder is not None:
        _recorder.begin(item.nodeid)
    guard = _test_guard()
    if guard is not None:
        guard.deadline = time.monotonic() + _limits.get(item.nodeid, 60.0)
    try:
        yield
    finally:
        if guard is not None:
            guard.deadline = None
        if _recorder is not None:
            _recorder.end()


def _teardown_all(session) -> bool:
    """Tear down every fixture still set up, as pytest does after the last test. Running the teardown
    hook a second time instead fails inside pytest's own plugins. False if this pytest can't."""
    try:
        session._setupstate.teardown_exact(None)
    except Exception:
        return False
    return True


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    """LLMPROOF_SWITCH: try several planted bugs in this one session. Each is picked in turn in its
    switched module, and its tests run, likeliest catcher first, until one fails. Fixtures are torn
    down between planted bugs, so none is built with one bug and used with the next."""
    if not _SWITCH or session.config.option.collectonly:
        return None
    with open(_SWITCH, encoding="utf-8") as fh:
        job = json.load(fh)
    by_id = {item.nodeid: item for item in session.items}
    done: dict = {}
    running = [None]

    def save(**extra) -> None:
        tmp = job["progress"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(dict(done, **extra), fh)
        os.replace(tmp, job["progress"])

    watchdog = Watchdog(lambda: save(hung=running[0]))  # a hang counts as caught, as in a run of its own
    watchdog.start()
    stop_at = time.monotonic() + job.get("stop_after", 1e9)
    clean = True
    for run in job["runs"]:
        module = sys.modules.get(run["module"])
        items = [by_id[nodeid] for nodeid in run["tests"] if nodeid in by_id]
        if time.monotonic() > stop_at or not clean:
            break  # what is left runs in processes of its own
        if module is None or not hasattr(module, SWITCH) or len(items) < len(run["tests"]):
            done[run["id"]] = "error"  # llmproof runs it in a process of its own
            continue
        running[0] = run["id"]
        pick_bug(module, run["id"])
        verdict = "survived"
        started = time.monotonic()
        try:
            for i, item in enumerate(items):
                if i and time.monotonic() - started > run.get("budget", 1e9):
                    # Not caught in its time: a run of its own decides it, and would run all its tests again
                    # anyway if none fails. The fixtures kept for this test, which won't run now, go first.
                    verdict = "unfinished"
                    clean = _teardown_all(session)
                    break
                nextitem = items[i + 1] if i + 1 < len(items) else None
                _failed[0] = False
                # Each test has a limit of its own, from how long it took with no bug in place: a test the
                # planted bug made hang is caught in seconds, not after the allowance for all its tests.
                watchdog.deadline = time.monotonic() + _limits.get(item.nodeid, run["limit"])
                item.ihook.pytest_runtest_protocol(item=item, nextitem=nextitem)
                if _failed[0]:
                    verdict = "killed"
                    if nextitem is not None:  # it kept fixtures for a test that won't run now
                        clean = _teardown_all(session)
                    break
        except Exception:
            verdict = "error"
        finally:
            watchdog.deadline = None
            pick_bug(module, None)
        done[run["id"]] = verdict
        save()
    save()
    return True


def pytest_runtest_logreport(report):
    if report.failed:
        _failed[0] = True
    state = _outcomes.get(report.nodeid, "passed")
    if report.failed:
        state = "failed"
        _failures[report.nodeid] = (getattr(report, "longreprtext", "") or "")[-1500:]
    elif report.skipped and state == "passed":
        state = "skipped"
    _outcomes[report.nodeid] = state
    _seconds[report.nodeid] = _seconds.get(report.nodeid, 0.0) + report.duration


def pytest_collectreport(report):
    if report.failed:
        lines = [line.strip() for line in (getattr(report, "longreprtext", "") or "").splitlines() if line.strip()]
        errors = [line[1:].strip() for line in lines if line.startswith("E ")]
        _broken[report.nodeid or "."] = ((errors or lines or ["no details"])[-1])[:200]


def pytest_sessionfinish(session, exitstatus):
    if _recorder is not None:
        _recorder.stop()
    tests = {nodeid: {"outcome": outcome, "seconds": round(_seconds.get(nodeid, 0.0), 4),
                      "failure": _failures.get(nodeid, "")}
             for nodeid, outcome in _outcomes.items()}
    if _OUTCOMES:
        with open(_OUTCOMES, "w", encoding="utf-8") as fh:
            json.dump({"tests": tests}, fh)
    if _TRACE and _recorder is not None:
        hits = [[name, line, sorted(ids)] for (name, line), ids in _recorder.hits.items()]
        with open(_TRACE + ".out", "w", encoding="utf-8") as fh:
            json.dump({"tests": tests, "hits": hits, "broken": _broken, "reached": _recorder.reached}, fh)
