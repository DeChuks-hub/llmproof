"""pytest plugin that llmproof loads into the project's own test runs.

llmproof copies this file next to its harness and runs pytest with
``-p llmproof_plugin``. Environment variables choose what it does:

LLMPROOF_TRACE        JSON file naming the changed lines; records which tests run each one
LLMPROOF_OUTCOMES     file to write each test's outcome to
LLMPROOF_ENDED        file to add each test's outcome to, a line the moment the test ends: what a
                      run stopped at its time limit, which never writes LLMPROOF_OUTCOMES, leaves
LLMPROOF_MUTANT      JSON file naming a module, its real file, and a replacement file
                      (or a list of them); each module loads from its replacement, which
                      holds a mutant or the old version, and the real files are never touched
LLMPROOF_SELECT       JSON list of test ids; every other test is deselected (an id also
                      selects its parametrised variants, id[...], and a file path every
                      test in the file)
LLMPROOF_TEST_LIMITS  JSON file: {test id: seconds}. With a planted bug in place, a test that
                      runs longer has hung, which counts as caught: in a shared session the
                      bug's verdict says so, and a run of its own ends as failed
LLMPROOF_SHARD        JSON file: {"count", "weights", "claims"}, for a long run split across
                      processes that run side by side. Each collects the same tests, cuts them
                      into the same chunks, and runs the next chunk none of the others has
                      claimed (an empty file in the "claims" folder is the claim)
LLMPROOF_SWITCH       JSON file listing planted bugs held by switched modules (see
                      mutate.switch), each with its tests: the session picks each bug in
                      turn and runs its tests until one fails, writing each verdict to a
                      progress file, instead of the usual single pass over the tests. A bug
                      with a "budget" that no test has caught when it runs out is
                      "unfinished": a run of its own decides it
LLMPROOF_NO_NETWORK=1 refuse network connections, as the harness does
LLMPROOF_GUARD=1      tests an agent wrote (task checks): while each one runs, refuse what a
                      check may not do (see _task_guard)
LLMPROOF_MEMORY_MB    each test process's memory cap, as the harness has (0: half this machine's)
LLMPROOF_HOME         JSON file naming your project's folders, for a run of llmproof's own tests: the code finds your files
                      where they are, and changes none of them (see _files.py), and starts no program (see
                      _programs.py; a guarded run refuses to instead). For the old version, it finds the old commit's
LLMPROOF_HIDDEN       JSON list of the environment variables llmproof keeps from your tests, as they look
                      like secrets: each test's record says which of them it asked for
"""

from __future__ import annotations

import faulthandler
import json
import os
import sys
import threading
import time
import types

import pytest

import llmproof_harness as harness
from llmproof_harness import (SWITCH, Away, Lacks, Watchdog, block_network, capture_recipe, find_files, install_override,
                               limit_memory, limit_processes, pick_bug, stop_programs, watch_variables)

_write_json = json.dump  # taken now: a check that swaps json.dump for something else can't spoil the record
_line = json.dumps
_TRACE = os.environ.get("LLMPROOF_TRACE")
_OUTCOMES = os.environ.get("LLMPROOF_OUTCOMES")
# Opened now, before any test of yours runs; empty once writing to it fails (the disk is full, say)
_ended = [open(os.environ["LLMPROOF_ENDED"], "a", encoding="utf-8")] if os.environ.get("LLMPROOF_ENDED") else []
# The run's temporary folder, taken as pytest starts: a guarded run writes only there, and what runs later can't
# move it by changing the environment (an example given your module's os.environ, say)
_TMP = os.environ.get("LLMPROOF_TMP") or ""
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



def _null_device() -> None:
    """Where the null device can't be opened, an empty file of this process's own, in the run's temporary folder,
    stands in for it. pytest opens os.devnull as it starts (to stand in for stdin while it captures output, and
    for its log file), before any test runs: Windows' sandbox (an AppContainer) on GitHub's Windows runners
    refuses it, so under --isolate no test ran at all ("PermissionError: [Errno 13] Permission denied: 'nul'").
    This plugin is loaded before pytest opens it. Where the device opens, nothing changes."""
    try:
        with open(os.devnull, "r+b"):
            return
    except OSError:
        pass
    import tempfile

    stand_in = os.path.join(_TMP or tempfile.gettempdir(), f"llmproof-devnull-{os.getpid()}")
    with open(stand_in, "wb"):
        pass
    os.devnull = stand_in


def _resolve_in_the_box(environ=os.environ, platform=sys.platform, version=sys.version_info) -> None:
    """In llmproof's sandbox on Windows, Python 3.9's Path.resolve() goes on where Windows won't give a file's full
    name, as os.path.realpath does and as Path.resolve() does from Python 3.10 on. The sandbox (an AppContainer) on
    GitHub's Windows runners refuses that call ("PermissionError: [WinError 5] Access is denied"), Python 3.9.13's
    Path.resolve() passes the refusal on, and pytest resolves each conftest.py it loads: under --isolate, no proof
    loaded there (full.yml, run 50029390412). Elsewhere, nothing changes."""
    if platform != "win32" or version >= (3, 10) or not environ.get("LLMPROOF_BOX"):
        return
    import pathlib

    resolve = pathlib.Path.resolve

    def resolve_or_realpath(self, strict=False):
        try:
            return resolve(self, strict=strict)
        except PermissionError:
            if strict:
                raise
            return type(self)(os.path.realpath(self))

    setattr(pathlib.Path, "resolve", resolve_or_realpath)


_null_device()
_resolve_in_the_box()
if os.environ.get("LLMPROOF_NO_NETWORK") == "1":
    block_network()
if "LLMPROOF_MEMORY_MB" in os.environ:  # a run llmproof started: the same limits as the harness
    limit_memory(int(os.environ["LLMPROOF_MEMORY_MB"] or 0))
    limit_processes()
if os.environ.get("LLMPROOF_HOME"):
    with open(os.environ["LLMPROOF_HOME"], encoding="utf-8") as _fh:
        (find_files if os.environ.get("LLMPROOF_GUARD") == "1" else stop_programs)(json.load(_fh))
    harness.FILES.loading = True  # until the tests start to run (pytest_runtestloop)
if os.environ.get("LLMPROOF_HIDDEN"):
    watch_variables(json.loads(os.environ["LLMPROOF_HIDDEN"]))

_swapped: list = []  # the files loaded in place of your code's: the old version, or a planted bug
if _MUTANT:
    with open(_MUTANT, encoding="utf-8") as _fh:
        _swaps = json.load(_fh)
    for _swap in _swaps if isinstance(_swaps, list) else [_swaps]:
        install_override(_swap["module"], _swap["file"], _swap["replacement"])
        _swapped.append(_swap["replacement"])


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


# Audit events that start a process: what it reads, nothing here can see
_SPAWNS = frozenset({"subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.startfile", "os.exec",
                     "os.fork", "os.forkpty", "_winapi.CreateProcess", "pty.spawn"})
_NOT_THE_PROJECTS = (".git", ".llmproof", "__pycache__")  # folders a test may touch without depending on them
_INSTALLED = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)  # packages, in a project's own .venv too

# LLMPROOF_GUARD=1 is for tests an agent wrote (task checks). From the moment the first check's file starts to load
# until the run ends, nothing may start a process, load native code, signal a process, change a file outside the
# run's temporary folder (llmproof's own record of the run aside), or read one outside your project (and its .git
# and .env files), Python's own folders and that temporary folder: not a check, and not what one leaves behind for
# pytest to call later. Your modules were imported before that, by llmproof's conftest.py. Your tests and llmproof's
# own never run with it. A blocked step raises PermissionError naming it, so the check fails and says what it tried.
_GUARDED = os.environ.get("LLMPROOF_GUARD") == "1"
_PATH_CHANGES = frozenset({"os.remove", "os.rmdir", "os.rename", "os.mkdir", "os.truncate", "os.chmod", "os.chown",
                           "os.chflags", "os.link", "os.symlink", "os.utime", "shutil.rmtree", "shutil.move",
                           "shutil.copyfile", "shutil.copytree", "shutil.chown"})
# Not the environment: pytest sets PYTEST_CURRENT_TEST as each test starts, and with no process to inherit it, a
# change there stays in the test's own process.
_REFUSED = frozenset({"os.kill", "os.killpg", "signal.pthread_kill", "socket.connect", "socket.bind", "socket.sendto",
                      "webbrowser.open", "urllib.Request", "sys.addaudithook"})
_WRITES = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
_BLOCKED = "blocked by llmproof"  # how each blocked step's PermissionError starts
_guarding = [False]  # on for good, once a guarded run starts to load its first check
_readable: list = []  # the folders a guarded run may read from, set as the guard goes on (_reading_roots)
_SECRET_NAMES = frozenset({".netrc", ".pypirc", ".npmrc", ".git-credentials", "id_rsa", "id_ed25519", "id_ecdsa"})
# What a blocked step is called in the report, in the same words on every system (on Windows a process starts
# with _winapi.CreatePipe, elsewhere with subprocess.Popen)
_SAID = {"os.kill": "signalling a process", "os.killpg": "signalling a process",
         "signal.pthread_kill": "signalling a process", "_winapi.OpenProcess": "signalling a process",
         "_winapi.TerminateProcess": "signalling a process", "_winapi.CreatePipe": "starting a process",
         "_winapi.CreateNamedPipe": "starting a process", "socket.connect": "using the network",
         "socket.bind": "using the network", "socket.sendto": "using the network", "urllib.Request": "using the network",
         "webbrowser.open": "opening a web browser", "sys.addaudithook": "adding an audit hook"}


def _in_temp(path) -> bool:  # pragma: no cover - only called from the audit hook
    """Whether a path is inside the run's own temporary folder, or where llmproof keeps the files your code changes: both go
    when the run ends."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        return False
    full = _norm(os.fsdecode(path) if isinstance(path, bytes) else os.fspath(path))
    folders = [_TMP] if harness.FILES is None else [_TMP, harness.FILES.copies]
    return any(folder and (full + os.sep).startswith(_norm(folder) + os.sep) for folder in folders)


def _real(path) -> str:
    return os.path.normcase(os.path.realpath(os.fsdecode(path) if isinstance(path, bytes) else os.fspath(path)))


def _reading_roots(item) -> list:
    """Where a task check may read: your project, the old version's copy and those of the files your code changed, Python's own
    folders and every folder it imports from, and the run's temporary and working folders. Never your home folder itself, or a
    folder above it."""
    project = getattr(item.config, "rootpath", None) or item.config.rootdir  # rootpath: pytest 6.1 and later
    files = harness.FILES
    roots = [str(project), "" if files is None else files.base, _TMP,
             os.getcwd(), sys.prefix, sys.base_prefix, sys.exec_prefix, getattr(sys, "base_exec_prefix", ""),
             *sys.path, *(os.path.dirname(path) for path in _swapped)]
    home = _real(os.path.expanduser("~"))
    real = {_real(root) for root in roots if root and os.path.isdir(root)}
    if files is not None:  # made with the first of them
        real.add(_real(files.copies))
    return sorted(root for root in real if not (home + os.sep).startswith(root.rstrip(os.sep) + os.sep))


def _may_read(path) -> bool:  # pragma: no cover - only called from the audit hook
    if not isinstance(path, (str, bytes, os.PathLike)):
        return True  # a descriptor that is open already
    full = _real(path)
    parts = full.split(os.sep)
    name = parts[-1]
    if ".git" in parts or name.startswith(".env") or name in _SECRET_NAMES or name.endswith((".pem", ".key")):
        return False
    return any((full + os.sep).startswith(root.rstrip(os.sep) + os.sep) for root in _readable)


def _may_write(path) -> bool:
    """A guarded run writes in its own temporary folder, and to llmproof's record of how its tests came out."""
    if _in_temp(path):
        return True
    return bool(_OUTCOMES) and isinstance(path, (str, bytes, os.PathLike)) and \
        _norm(os.fsdecode(path) if isinstance(path, bytes) else os.fspath(path)) == _norm(str(_OUTCOMES))


def _blocked(what: str) -> PermissionError:  # pragma: no cover - only called from the audit hook
    return PermissionError(f"{_BLOCKED}: {what} in a task check")


def _task_guard(event: str, args: tuple) -> None:  # pragma: no cover - the audit hook
    if not _guarding[0]:
        return
    if event in _SPAWNS:
        raise _blocked("starting a process")
    if event == "_winapi.CopyFile2" and all(_in_temp(path) or _may_read(path) for path in args[:1]) and _in_temp(args[1]):
        return  # shutil.copy2, from Python 3.12 on
    if event in _REFUSED or event.startswith(("ctypes.", "winreg.", "_winapi.")):
        raise _blocked(_SAID.get(event) or ("loading native code" if event.startswith("ctypes.") else
                                            "using the Windows registry" if event.startswith("winreg.") else
                                            "making a Windows system call"))
    if event in _PATH_CHANGES and not (harness.FILES is not None and event.startswith("shutil.")):  # which os's functions do
        paths = [a for a in args[:2] if isinstance(a, (str, bytes, os.PathLike))]
        if not paths or not all(_in_temp(p) for p in paths):
            raise _blocked("changing a file")
    elif event == "open" and len(args) >= 3:
        mode, flags = args[1], args[2]
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
            (isinstance(flags, int) and bool(flags & _WRITES))
        if writes and not _may_write(args[0]):
            raise _blocked("writing a file")
        if not writes and not _may_read(args[0]):
            raise _blocked("reading a file outside your project")
    elif event == "sqlite3.connect" and args and args[0] not in (":memory:", b":memory:", "") \
            and not _may_read(args[0]):  # SQLite opens its files itself, with no "open" event
        raise _blocked("reading a file outside your project")


if _GUARDED:
    sys.addaudithook(_task_guard)


_CALLS_LOOKED = 400  # of one changed function's calls, how many the recorder looks at for arguments to record


class _LineRecorder:
    """Remembers which test was running each time a changed line ran, which of the project's files each test
    reached at all (so the next run can start with only the tests that matter), and what else of the project
    each test depended on: the files it opened and the folders it listed while it ran, and whether it started
    a process (so the next run can reuse its result only while all of that is unchanged). With ``capture``, it
    also records the arguments of the calls the tests make to the changed functions it names (see _capture)."""

    def __init__(self, files: dict, root: str | None = None, capture: dict | None = None):
        self.files = {_norm(f): set(lines) for f, lines in files.items()}
        self.root = _norm(root) + os.sep if root else None
        self.current = None
        self.hits: dict = {}
        self.reached: dict = {}  # test -> the project files whose code it ran
        self.deps: dict = {}  # test -> {"opened": files, "listed": folders, "spawned": bool}, relative to the project
        self._deps: dict | None = None  # the running test's
        # project file -> the files whose code opened it; "" when any test may use what it held: your code read it as a
        # module loaded, or a conftest.py did, whose fixtures can keep it
        self.readers: dict = {}
        self._seen: set = set()  # the files of the functions the current test started
        # What _info found, by file name. Never by code object: Python counts two functions as equal when their code
        # and first line are, whatever their files, so this plugin's copy (llmproof_plugin.py) and the original, or a
        # module and a vendored copy of it, would share one entry: the changed file's lines went unrecorded.
        self._by_file: dict = {}
        self._tool: int | None = None  # the sys.monitoring tool id taken, on Python 3.12+
        self.wanted: dict = {}  # (file, function name) -> [(first line, last line, key)]: the calls to record
        for f in (capture or {}).get("functions") or []:
            self.wanted.setdefault((_norm(f["file"]), f["name"]), []).append((f["first"], f["last"], f["key"]))
        self.names = frozenset(name for _, name in self.wanted)  # checked first: most calls are of other functions
        self.limit = int((capture or {}).get("limit") or 0)  # different calls recorded for each function, at most
        # key -> {"names": its parameters, "rows": [the recipes of one call's arguments], "looked": its calls looked at,
        # "types": {the type of an argument that could not be written down: how many calls held one}}
        self.captured: dict = {}
        self._texts: dict = {}  # key -> the rows recorded, as text
        self._keys: dict = {}  # (file, name, first line) of a function seen -> its key, or None

    def begin(self, nodeid) -> None:
        self.current, self._seen = nodeid, set()
        self._deps = self.deps.setdefault(nodeid, {"opened": set(), "listed": set(), "spawned": False})
        monitoring = getattr(sys, "monitoring", None)
        if self._tool is not None and monitoring is not None:
            monitoring.restart_events()  # each test sees each function start (and line) at least once

    # Coverage can't see the functions marked below run, so they are left out of its measurement: CPython runs an
    # audit hook with tracing off, and reports nothing that happens inside a sys.monitoring callback. What they record
    # is tested instead: the files and processes a test used (test_a_turn_reuses_nothing_a_change_could_have_moved),
    # and which test reached which line (test_the_next_run_starts_with_only_the_tests_that_reached_the_change).
    def _relative(self, path) -> str | None:  # pragma: no cover - only called from the audit hook
        """``path`` relative to the project, if it is in the project and not in a folder it doesn't depend on."""
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        if not isinstance(path, (str, os.PathLike)) or self.root is None:
            return None  # a file descriptor
        full = _norm(os.fspath(path))
        if not (full + os.sep).startswith(self.root):
            return None
        parts = full[len(self.root):].split(os.sep)
        return None if any(p in _NOT_THE_PROJECTS for p in parts) else (os.sep.join(parts) or ".")

    def _audit(self, event: str, args: tuple) -> None:  # pragma: no cover - the audit hook
        deps = self._deps
        try:  # whatever goes wrong here must never reach the test's own open() or listdir()
            if event == "open" and args and (deps is not None or not str(args[0]).endswith((".py", ".pyc"))):
                rel = self._relative(args[0])
                if rel is not None:
                    self._opened(rel)
                    if deps is not None:
                        deps["opened"].add(rel)
            elif deps is None:
                return
            elif event in ("os.listdir", "os.scandir") and args:
                rel = self._relative("." if args[0] is None else args[0])
                if rel is not None:
                    deps["listed"].add(rel)
            elif event in _SPAWNS:
                deps["spawned"] = True
        except Exception:
            if deps is not None:
                deps["spawned"] = True  # something it did that this couldn't read: never reuse its result

    def _opened(self, rel: str) -> None:  # pragma: no cover - only called from the audit hook
        """Note whose code opened a project file: that of the nearest file of yours, whatever it opened it through."""
        frame: types.FrameType | None = sys._getframe(2)
        while frame is not None:
            name = frame.f_code.co_filename
            by = None if name.startswith("<") or any(part in name for part in _INSTALLED) else self._relative(name)
            if by is not None:
                if self.current is not None and frame.f_code.co_name == self.current.rpartition("::")[2].partition("[")[0]:
                    return  # the test itself, which keeps nothing of it for another
                file = os.path.basename(by)
                kept = file == "conftest.py" or (frame.f_code.co_name == "<module>" and not
                                                 (file.startswith("test_") or file.endswith("_test.py")))
                self.readers.setdefault(rel, set()).add("" if kept else by)
                return
            frame = frame.f_back

    def shared(self) -> list:
        """Add to each test the files that code it ran opened during another: a loader that keeps what it read
        (lru_cache) opens its file once, in the first test that calls it. Returns the files any test may have used."""
        for nodeid, deps in self.deps.items():
            ran = {name[len(self.root or ""):] for name in self.reached.get(nodeid, ())}
            deps["opened"].update(rel for rel, by in self.readers.items() if by & ran)
        return sorted(rel for rel, by in self.readers.items() if "" in by)

    def end(self) -> None:
        # Stop recording first: reading the file names calls functions of its own, which would land in the set.
        nodeid, seen = self.current, self._seen
        self.current, self._seen, self._deps = None, set(), None
        if nodeid is not None and self.root:
            files = {_norm(name) for name in seen if not name.startswith("<")}  # code with no file: <frozen os>
            self.reached[nodeid] = sorted(f for f in files if f.startswith(self.root))

    def _info(self, code):  # pragma: no cover - only called from the monitoring callbacks and the trace functions
        try:
            return self._by_file[code.co_filename]
        except KeyError:
            name = _norm(code.co_filename)
            lines = self.files.get(name)
            info = (name, lines) if lines is not None else None
            self._by_file[code.co_filename] = info
            return info

    def _hit(self, name, line):  # pragma: no cover - only called from the monitoring callbacks and the trace functions
        if self.current is not None:
            self.hits.setdefault((name, line), set()).add(self.current)

    def _capture(self, code, frame) -> bool:  # pragma: no cover - only called from the monitoring callbacks and the trace functions
        """Record the arguments of one call a test makes to a changed function, if code is one of those named; each
        as a recipe the harness rebuilds it from (capture_recipe), and a call only when it can write down every one.
        Whether this function's calls are still wanted: not once it has ``limit`` different ones, nor past
        _CALLS_LOOKED calls. Recording runs code (a value is rebuilt to check it), so no line is recorded meanwhile:
        a line only that ran would otherwise count as one the test runs."""
        place = (code.co_filename, code.co_name, code.co_firstlineno)
        key = self._keys.get(place, False)
        if key is False:
            key = self._keys[place] = next((k for first, last, k in self.wanted.get((_norm(code.co_filename),
                                                                                     code.co_name), ())
                                            if first <= code.co_firstlineno <= last), None)
        if key is None or self.current is None:
            return key is not None
        kept = self.captured.setdefault(key, {"names": [], "rows": [], "looked": 0, "types": {}})
        kept["looked"] += 1
        if kept["looked"] > _CALLS_LOOKED or len(kept["rows"]) >= self.limit:
            return False
        test, self.current = self.current, None
        text, missed = None, ["?"]
        try:
            count = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 4) + bool(code.co_flags & 8)
            names = list(code.co_varnames[:count])  # positional, keyword-only, then *args and **kwargs
            values = frame.f_locals
            row = [capture_recipe(values[name]) for name in names]
            missed = [type(values[name]).__name__ for name, r in zip(names, row) if r is None]
            text = None if missed else json.dumps(row, sort_keys=True)
        except Exception:
            pass
        finally:
            self.current = test
        for name in dict.fromkeys(missed):  # what keeps llmproof from running such calls again, for the report
            if name in kept["types"] or len(kept["types"]) < 10:
                kept["types"][name] = kept["types"].get(name, 0) + 1
        seen = self._texts.setdefault(key, set())
        if text is not None and text not in seen:
            seen.add(text)
            kept["names"] = names
            kept["rows"].append(row)
        return len(kept["rows"]) < self.limit

    def start(self) -> None:
        sys.addaudithook(self._audit)  # for good: a hook can't be taken out again, so it does nothing between tests
        monitoring = getattr(sys, "monitoring", None)
        if monitoring is not None:  # Python 3.12+: cheap, per-location events
            tool = next((t for t in (3, 4, 0, 2, 5, 1) if monitoring.get_tool(t) is None), None)
            if tool is not None:
                monitoring.use_tool_id(tool, "llmproof")
                self._tool = tool

                def on_line(code, line):  # pragma: no cover - a monitoring callback
                    info = self._info(code)
                    if info is None or line not in info[1]:
                        return monitoring.DISABLE
                    self._hit(info[0], line)
                    return None

                def on_start(code, offset):  # pragma: no cover - a monitoring callback
                    if self.current is not None:
                        self._seen.add(code.co_filename)
                    if code.co_name in self.names and self._capture(code, sys._getframe(1)):
                        return None  # a changed function whose next calls are recorded too
                    return monitoring.DISABLE  # once per function per test: begin() turns it back on

                monitoring.register_callback(tool, monitoring.events.LINE, on_line)
                monitoring.register_callback(tool, monitoring.events.PY_START, on_start)
                monitoring.set_events(tool, monitoring.events.LINE | monitoring.events.PY_START)
                return

        # Before Python 3.12 (no sys.monitoring): trace functions, which no tracer sees run either; CI measures 3.13.
        def local(frame, event, arg):  # pragma: no cover - a trace function
            if event == "line":
                info = self._info(frame.f_code)
                if info is not None and frame.f_lineno in info[1]:
                    self._hit(info[0], frame.f_lineno)
            return local

        def global_trace(frame, event, arg):  # pragma: no cover - a trace function
            if self.current is not None:
                self._seen.add(frame.f_code.co_filename)
                if frame.f_code.co_name in self.names:
                    self._capture(frame.f_code, frame)
            return local if self._info(frame.f_code) is not None else None

        threading.settrace(global_trace)  # pragma: no cover - before Python 3.12 only
        sys.settrace(global_trace)  # pragma: no cover - before Python 3.12 only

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
            # None turns tracing off, as it does for sys.settrace; typeshed allows threading.settrace a function only
            threading.settrace(None)  # type: ignore[arg-type]
            sys.settrace(None)


_recorder = None
_outcomes: dict = {}
_seconds: dict = {}
_failures: dict = {}
_away: dict = {}  # each test that reached for another machine -> the last one it named (Away)
_reaches = [0]  # Away.times as the test running now began
_hidden: dict = {}  # each test that asked for environment variables llmproof hides -> their names (Lacks)
_since = [0]  # Lacks.tick as the test running now began
_at_first: list = []  # once the first test begins, the hidden variables your code asked for as it loaded
_broken: dict = {}  # test files that could not be collected -> why
_files: dict = {}  # each test file (or folder) -> whether it loaded, {"outcome": "passed"} or "failed" with its "failure"
_properties: dict = {}  # in a guarded run, what each test recorded with record_property: a task example's outputs
_changed: dict = {}  # each of llmproof's own tests whose call changed files of yours -> which ("wrote")
_inner: dict = {}  # and each whose call found its files in a folder inside your project -> that folder ("folder")
_failed = [False]  # whether a test has failed since a switched run last cleared it


def _asked_hidden(since: int) -> set:
    """The environment variables llmproof hides that your code has asked for since this tick (Lacks.tick)."""
    return {name for (kind, name), tick in Lacks.missed.items() if kind == "variable" and tick > since}


def pytest_configure(config):
    global _recorder
    if _TRACE:
        with open(_TRACE, encoding="utf-8") as fh:
            spec = json.load(fh)
        _recorder = _LineRecorder(spec["files"], spec.get("root"), spec.get("capture"))
        _recorder.start()


def pytest_collection_modifyitems(session, config, items):
    if _SELECT:
        _keep_selected(config, items, _SELECT)
    if _SHARD:
        with open(_SHARD, encoding="utf-8") as fh:
            _share.update(json.load(fh))
        _share["chunks"] = _chunks(_share, items)


_share: dict = {}  # LLMPROOF_SHARD's job, and the chunks every share cuts the tests into


def _chunks(job: dict, items) -> list:
    """The tests as every share of a split run cuts them: whole files, so a file's fixtures are shared as
    before, except that a file longer than half a fair share is cut test by test; the longest first. Length
    is last run's seconds where known, else each test counts the same."""
    weights = job.get("weights") or {}
    known = sorted(weights.values())
    usual = known[len(known) // 2] if known else 1.0
    cost = {item.nodeid: weights.get(item.nodeid, usual) for item in items}
    files: dict = {}
    for item in items:
        files.setdefault(item.nodeid.split("::")[0], []).append(item)
    fair = sum(cost.values()) / max(1, job.get("count", 1))
    chunks = []
    for group in files.values():  # each in collection order
        whole = sum(cost[i.nodeid] for i in group) <= fair / 2
        chunks += [group] if whole else [[i] for i in group]
    return sorted(chunks, key=lambda c: (-sum(cost[i.nodeid] for i in c), c[0].nodeid))


def _claimed_loop(session) -> bool:
    """LLMPROOF_SHARD: run the next chunk no other share has claimed, until none is left. Shares used to split
    the tests up front, by last run's seconds or, on a first run, by count: on llmshift's first run one share
    drew 72 s of tests and another 20 s. Claimed as they go, a share that drew quick tests takes more, and each
    test still runs once, in whichever share got to it first."""
    chunks, folder = _share["chunks"], _share["claims"]
    order = iter(range(len(chunks)))

    def claim():
        for i in order:
            try:  # made only if it isn't there, in one step: two shares can't both claim a chunk
                os.close(os.open(os.path.join(folder, str(i)), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except FileExistsError:
                continue
            return chunks[i]
        return None

    chunk = claim()
    while chunk is not None:
        upcoming = None
        for j, item in enumerate(chunk):
            if j + 1 == len(chunk):
                upcoming = claim()  # before the chunk's last test, so pytest knows which fixtures the next one needs
            nextitem = chunk[j + 1] if j + 1 < len(chunk) else (upcoming[0] if upcoming else None)
            item.config.hook.pytest_runtest_protocol(item=item, nextitem=nextitem)  # as pytest's own loop does
            if session.shouldfail:
                raise session.Failed(session.shouldfail)
            if session.shouldstop:
                raise session.Interrupted(session.shouldstop)
        chunk = upcoming
    return True


def _keep_selected(config, items, path: str) -> None:
    with open(path, encoding="utf-8") as fh:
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


def _guard_from_here(node) -> None:
    """In a guarded run, the guard goes on for good as the first check's file is about to load (or, failing that,
    as a test is about to run). So what a check does while its file loads runs guarded, and so does what it leaves
    behind: a function of yours put in place of one of Python's, say, that pytest would call once the test is over."""
    if _GUARDED and not _guarding[0]:
        _readable[:] = _reading_roots(node)
        _guarding[0] = True


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_pycollect_makemodule(parent):
    """A test file is about to become a module. The modules a check imports were imported already, unguarded, by
    llmproof's conftest.py: your code's own start-up (a log file, a cache folder) is none of a check's doing."""
    _guard_from_here(parent)
    yield


_cancel_timer = faulthandler.cancel_dump_traceback_later  # Python's own, whatever the code checked puts in its place


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    _guard_from_here(item)  # a test that came from something other than a Python file
    try:
        yield
    finally:
        # faulthandler's timer, armed by the code a test ran (dump_traceback_later(0.2, exit=True)), ended the run
        # before pytest could report the test: a proof that failed as claimed was read as missing, and left out
        _cancel_timer()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _reaches[0], Away.host = Away.times, ""
    if harness.FILES is not None:
        harness.FILES.again()
    if harness.PROGRAMS is not None:
        harness.PROGRAMS.again()
    if not _at_first:
        _at_first.append(_asked_hidden(0))
    _since[0] = Lacks.tick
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
        if harness.FILES is not None:
            changed = harness.FILES.changed()
            if changed:
                _changed[item.nodeid] = changed[:200]
            if harness.FILES.inner:
                _inner[item.nodeid] = harness.FILES.inner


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
    down between planted bugs, so none is built with one bug and used with the next. LLMPROOF_SHARD:
    this process's turns at a split run (_claimed_loop)."""
    if session.config.option.collectonly:
        return None
    if harness.FILES is not None:
        harness.FILES.settle()
    if _SHARD and not _SWITCH:
        return _claimed_loop(session)
    if not _SWITCH:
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
                    done.setdefault("killers", {})[run["id"]] = item.nodeid  # the test that caught it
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
    if Away.times != _reaches[0]:
        _away[report.nodeid] = Away.host
    asked = _asked_hidden(_since[0]).union(*_at_first)
    if asked:
        _hidden[report.nodeid] = sorted(asked)
    if _GUARDED and report.user_properties:
        _properties.setdefault(report.nodeid, {}).update(
            (str(name)[:20], str(value)[-4000:]) for name, value in list(report.user_properties)[:200])
    _seconds[report.nodeid] = _seconds.get(report.nodeid, 0.0) + report.duration
    if _ended and (report.failed or report.when == "teardown"):  # a test that fails stays failed: no need to wait
        try:
            _ended[0].write(_line({"test": report.nodeid, "outcome": state,
                                   "failure": _failures.get(report.nodeid, ""),
                                   **({"away": _away[report.nodeid]} if report.nodeid in _away else {}),
                                   **({"hidden": _hidden[report.nodeid]} if report.nodeid in _hidden else {})}) + "\n")
            _ended[0].flush()
        except (OSError, ValueError):  # ValueError: a test of yours closed it; the record at the end still comes
            _ended.clear()


def pytest_collectreport(report):
    if report.passed and report.nodeid.endswith(".py"):
        _files.setdefault(report.nodeid, {"outcome": "passed"})
    if report.failed:
        text = getattr(report, "longreprtext", "") or ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        errors = [line[1:].strip() for line in lines if line.startswith("E ")]
        _broken[report.nodeid or "."] = ((errors or lines or ["no details"])[-1])[:200]
        _files[report.nodeid or "."] = {"outcome": "failed", "failure": text[-1500:]}
        if _asked_hidden(0):
            _files[report.nodeid or "."]["hidden"] = sorted(_asked_hidden(0))
        if _GUARDED and report.nodeid and _BLOCKED in text:  # a check's file took a blocked step as it loaded
            _outcomes[report.nodeid] = "failed"
            _failures[report.nodeid] = text[-1500:]


def pytest_sessionfinish(session, exitstatus):
    if _recorder is not None:
        _recorder.stop()
    tests = {nodeid: {"outcome": outcome, "seconds": round(_seconds.get(nodeid, 0.0), 4),
                      "failure": _failures.get(nodeid, ""), **({"away": _away[nodeid]} if nodeid in _away else {}),
                      **({"hidden": _hidden[nodeid]} if nodeid in _hidden else {}),
                      **({"wrote": _changed[nodeid]} if nodeid in _changed else {}),
                      **({"folder": _inner[nodeid]} if nodeid in _inner else {}),
                      **({"properties": _properties[nodeid]} if nodeid in _properties else {})}
             for nodeid, outcome in _outcomes.items()}
    if _OUTCOMES:
        with open(_OUTCOMES, "w", encoding="utf-8") as fh:
            _write_json({"tests": tests, "files": _files}, fh)
    if _TRACE and _recorder is not None:
        hits = [[name, line, sorted(ids)] for (name, line), ids in _recorder.hits.items()]
        loaded = _recorder.shared()
        with open(_TRACE + ".out", "w", encoding="utf-8") as fh:
            deps = {nodeid: {"opened": sorted(d["opened"]), "listed": sorted(d["listed"]), "spawned": d["spawned"]}
                    for nodeid, d in _recorder.deps.items()}
            captured = _recorder.captured
            json.dump({"tests": tests, "hits": hits, "broken": _broken, "reached": _recorder.reached, "deps": deps,
                       "loaded": loaded, "captured": captured, "files": {name: f for name, f in _files.items() if name in _broken}}, fh)
    _status.append(int(exitstatus))


_status: list = []  # the session's exit code, once it has ended


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """A run of your tests with the line recorder on and no planted bug in place (the baseline) ends here, once
    pytest has said all it has to say, instead of waiting for what the tests left running: Python waits for threads
    that aren't daemons when it exits, and on llmshift one test's thread pool held a run up 29 s that way. llmproof
    stops whatever is still running. A run with a planted bug in place exits as usual, since a bug that keeps a
    process from ending is one a test suite notices."""
    if _TRACE and not _MUTANT and _status:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_status[-1])
