"""Runs a check from start to finish: changed functions in, verified failing tests out.

1. Call each changed function on a few hundred inputs (a typical call, edge cases from its own
   constants and from the intent, then seeded random values) and record what it does.
2. Replay the same inputs on the base commit. A difference is a behaviour change. In a new
   function, a crash or a wrong return type is a bug. Changes the intent asked for are listed,
   not counted.
3. Run your tests. A new test that passes on the old code too cannot catch the change. Then
   plant small bugs in the changed lines, run the tests that reach each one, and turn every
   bug they miss into a test that catches it.
4. Shrink each breaking input, find the changed line it runs, write the test, and run it
   twice in fresh processes. Only findings whose test does exactly what the report says are
   reported.
"""

from __future__ import annotations

import ast
import collections
import contextlib
import dataclasses
import functools
import hashlib
import itertools
import json
import os
import posixpath
import random
import re
import shutil
import sqlite3
import struct
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, NamedTuple

from . import __version__, examples, gitdiff, goengine, history, isolate, jsengine, mutate, redact, render, sandbox
from . import taskchecks
from . import deep as deep_mod
from . import intent as intent_mod
from . import outcomes as oc
from . import seeds as seeds_mod
from . import session as session_mod
from . import told as told_mod
from . import _shapes, absent, apart, beside, inuse, lacks, meant, simpler, varying
from . import callers as callers_mod
from . import uses as uses_mod
from .targets import (ADDED, BESIDE, DELETED, UNPARSED, Target, changed_tests, changes_loose_code, code_targets, find_targets,
                      is_test_file, kept_on_objects, module_name, top_level_names)


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def count_changed(functions: int, modules: int, callers: int = 0, files: int = 0, word: str = "changed ") -> str:
    """What a check is about, for a message: "2 changed functions", "1 changed function, 1 changed module and 2 callers"
    (code the change didn't touch that uses what it took away: callers.py), "1 changed file" (beside.py)."""
    said = [plural(functions, f"{word}function")] if functions or not (modules or files) else []
    said += [plural(modules, f"{word}module")] if modules else []
    said += [plural(files, f"{word}file")] if files else []
    said += [plural(callers, "caller")] if callers else []
    return " and ".join(([", ".join(said[:-1])] if len(said) > 1 else []) + said[-1:])


@dataclass
class Options:
    path: str = "."
    base: str | None = None
    intent: str | None = None  # what the change was meant to do, added to the commit messages and PR text
    strict: bool = False  # count every behaviour change, even ones the intent names
    examples: int = 200  # inputs per function
    seed: int = 1234
    call_timeout: float = 2.0  # seconds for one call
    function_budget: float = 15.0  # seconds of calls per function and version
    search: float = 5.0  # seconds to search for inputs that run a function's changed lines no input ran; 0: none
    test_calls: int = 30  # different calls your tests make to each changed function, recorded and run as inputs; 0: none
    # where the check ran only some of your tests: how many of your other test files, those likeliest to use the
    # changed code, it also runs for tests your change breaks there; 0: none
    related_tests: int = 25
    mutants: bool = True
    own_tests: bool = True  # run your tests once, for any the change breaks, with planted bugs off too (watch doesn't)
    max_mutants: int = 40
    mutants_per_function: int = 12
    tests: list = field(default_factory=list)  # paths passed to pytest for your own suite
    suite_timeout: float = 600.0
    python: str | None = None
    jobs: int = 0  # planted bugs tested at the same time; 0 means half the CPU cores, at most 4
    out: str = ".llmproof"
    max_findings: int = 20
    max_functions: int = 40
    keep_workspace: bool = False
    keep_env: list = field(default_factory=list)  # secret-looking variables your tests really need
    shrink: bool = True
    extra_mutants: Callable | None = None  # (root, targets) -> list of Mutant, e.g. bugs an LLM proposed
    memory_mb: int = 0  # most memory one harness process may use; 0: half this machine's, at least 2 GB
    budget: float = 0.0  # seconds to search before reporting what it has; 0: no limit
    node: str | None = None  # the Node that runs JavaScript and TypeScript (default: node on PATH)
    go: str | None = None  # the Go that builds and runs Go packages (default: go on PATH)
    session: bool = True  # pick up where the last run on this same code stopped (.llmproof/session.sqlite)
    fresh: bool = False  # start a new session: check every changed function again
    deep: bool = False  # CrossHair proposes inputs for each path of the changed functions (see deep.py)
    stop_file: str | None = None  # once it exists, stop as --budget would: a newer check replaced this one (hook.py)
    task_checks: str | None = None  # your agent, to write checks from the intent without the change (taskchecks.py)
    count_task_checks: bool = False  # a task check that fails on your change makes the verdict PROVEN
    task_checks_timeout: float = 300.0  # seconds the agent has to answer
    task_examples: bool = False  # run the example the intent shows on both versions (examples.py)
    isolate: bool = False  # run your code in the system's sandbox: no network, writes only in the workspace (isolate.py)


KIND_ORDER = ("breaks", "caller", "changed", "law", "crash", "contract", "cant-fail", "weak-tests", "untested")
# The end of each test's name says what it shows: test_bulk_price_changed, test_average_order_crash, ...
SUFFIXES = {"caller": "still_works", "changed": "changed", "law": "keeps_law", "crash": "crash",
            "contract": "returns_declared_type", "cant-fail": "new_behaviour", "weak-tests": "catches_bug", "untested": "covers_change"}
TITLES = {"breaks": "Your change breaks one of your tests", "caller": "Breaks a caller it didn't update",
          "changed": "Behaviour changed",
          "law": "Breaks a law the old code kept",
          "crash": "Crashes on a valid input", "contract": "Returns a type it does not declare",
          "cant-fail": "Your new test can't fail", "weak-tests": "Your tests miss a bug",
          "untested": "No test covers this change"}
# Laws a function may keep (see _harness.law_plan): the end of its test's name, and what the law says of the function
LAW_SUFFIXES = {"idem": "stays_idempotent", "undo": "round_trips", "alike": "copies_equal_and_hash_alike",
                "eqhash": "equal_means_equal_hash", "comm": "ignores_argument_order", "pure": "leaves_arguments_alone"}
LAW_MIN_INPUTS = 5  # a law counts as kept when the old version kept it on every input it applied to, at least this many,
LAW_MIN_CHANGED = 2  # on this many of which the function changed something: not a law kept by doing nothing. Python
# asks "equal means equal hash" of every class, so that one needs no example of an equal pair (most pairs are unequal)
# Words of an intent that ask for a function to change what it is handed: then breaking "pure" is what was asked for
_IN_PLACE = re.compile(r"\bin[- ]?place\b|\bmutat", re.IGNORECASE)
FEW = 10  # inputs two versions were compared on, at most, for which a note says so where most others ended in an error in both
BROKEN_LIMIT = 10  # of your failing tests, the most checked against the old code: each runs four times
# Why a failing test of yours is no proof that the change broke it (Stats.left_out, and the notes): only a test that
# fails on the old code too already fails. Found on SWE-bench: 48 of scikit-learn's tests a wrong patch broke were
# said to already fail, though they pass on the old code run by themselves (sklearn-25102, 22 December)
OLD_CODE, OLD_COPY = "on the old code", "in a copy of the old commit"  # a test that reads your files runs in the copy
FAILS_ON_OLD, FAILS_IN_COPY = f"fails {OLD_CODE} too", f"fails {OLD_COPY} too"
NAMES_NO_CHANGE = "its failure names no file the change made"
NO_RESULT = "a fresh run gave no result: out of time, or the run stopped"
NO_TIME = "no time left to run it on the old code"
NO_OLD_CODE = "llmproof had no old version of the changed code to run it on"
OWN_TEST = "the change wrote or edited it"  # a failing test of the change's own is the change's to fix, not yours
AWAY = "it "  # and _reached_for: with a network, the other machine answers the test, and it may well pass
RELATED_BATCH = 4  # test files to a process in _related_round: a file that runs past the time left costs only its own
RELATED_SECONDS = 60.0  # the least time _related_round gets: twice what your chosen tests took, when that is longer


@dataclass
class Finding:
    kind: str
    function: str
    file: str
    line: int
    title: str
    call: str
    facts: list  # (label, text) pairs, in report order
    expected: str = ""  # what the test asserts
    actual: str = ""  # what happens instead, on the code the test fails against
    suspect: dict | None = None  # the changed line the breaking input runs: {"file", "line", "code"}
    test_file: str = ""
    test_name: str = ""
    test_source: str = ""
    command: str = ""
    checked: str = ""
    mutant: dict | None = None
    row: list | None = None  # the breaking input as llmproof builds it: the next run tries it first

    def to_json(self) -> dict:
        """The fix packet: everything an agent needs to act on the finding without reading the report."""
        return {"kind": self.kind, "title": self.title, "function": self.function, "file": self.file,
                "line": self.line, "input": self.call, "expected": self.expected, "actual": self.actual,
                "suspect": self.suspect,
                "test": {"file": self.test_file, "name": self.test_name, "command": self.command,
                         "source": self.test_source},
                "checked": self.checked, "facts": [{"label": label, "text": text} for label, text in self.facts],
                "mutant": self.mutant}


@dataclass
class Stats:
    functions: int = 0
    inputs: int = 0
    mutants: int = 0
    killed: int = 0
    survived: int = 0
    unproven: int = 0  # survived, but no input showed a difference: probably harmless
    dropped: int = 0  # candidate findings whose test did not behave as claimed
    unreached: int = 0  # changed statements that none of llmproof's inputs ran: there, the check says nothing
    searched: int = 0  # of the changed statements its first inputs missed, how many its search found inputs for
    search_goals: int = 0  # the changed statements its search looked for: those its first inputs missed
    search_tries: int = 0  # the inputs its search tried
    search_skipped: int = 0  # functions with such statements left unsearched: out of time, or a call hung
    captured: int = 0  # inputs taken from the calls your tests make to the changed functions, recorded as they ran
    tests: int = 0  # your tests that ran on the change, in the baseline
    covering: int = 0  # those that passed and ran a changed line
    # the type of an argument of such a call that could not be written down to run again -> how many calls held one
    unwritten: dict = field(default_factory=dict)
    related: int = 0  # your other test files run for tests the change breaks there (--related-tests)
    related_files: list = field(default_factory=list)  # those files, the likeliest to use the changed code first
    related_unrun: list = field(default_factory=list)  # files chosen too, none of whose tests ended: out of time, say
    unrunnable: list = field(default_factory=list)  # changed files llmproof can't run yet: Vue, Svelte, React components alone
    left_out: dict = field(default_factory=dict)  # each failing test of yours left out, not proven broken -> why
    cached: int = 0  # planted-bug results reused from the cache
    skipped: int = 0  # planted bugs that changed no result on any input, so no test run could make them a finding
    unchecked: int = 0  # planted bugs left unchecked when --budget ran out, or llmproof already had enough proofs
    phases: dict = field(default_factory=dict)  # where the time went: phase -> seconds
    seconds: float = 0.0


@dataclass
class Result:
    base: str = ""
    changed: list = field(default_factory=list)  # the changed functions checked, by name
    # the changed modules in which llmproof can call nothing that changed (targets.code_targets), which your tests run
    modules: list = field(default_factory=list)
    callers: list = field(default_factory=list)  # code the change never touched that uses what it took away (callers.py)
    files: list = field(default_factory=list)  # changed files none of your functions is in that yours use (beside.py)
    findings: list = field(default_factory=list)
    # behaviour changes the intent asked for, and crashes the change ends ("fixed"): listed, not counted
    intended: list = field(default_factory=list)
    stats: Stats = field(default_factory=Stats)
    notes: list = field(default_factory=list)
    stopped: str | None = None
    intent_sources: list = field(default_factory=list)
    # Each planted bug and what became of it: {"id", "file", "line", "op", "verdict", "tests"}, verdict one of
    # "caught", "survived", "changes nothing" (no input shows it), "unchecked" (--budget) or "error"
    planted: list = field(default_factory=list)
    # --task-checks: what the agent's checks did, reported apart from the proofs (see _Run.task_checks)
    task_checks: dict | None = None
    # --task-examples: what the intent's example gave on each version, reported, never counted (_Run.task_examples)
    task_examples: dict | None = None

    @property
    def counted_task_checks(self) -> list:
        """The task checks that fail on the change, when --count-task-checks makes them count."""
        checks = self.task_checks or {}
        return list(checks.get("failing") or []) if checks.get("counted") else []

    @property
    def verdict(self) -> str:
        """PROVEN (failing tests), HELD (a measured absence of proof, never a guarantee) or STOPPED."""
        return "stopped" if self.stopped else "proven" if self.findings or self.counted_task_checks else "held"


@dataclass
class _Candidate:
    kind: str
    target: Target
    meta: dict
    row: list
    expect: dict  # the outcome the test asserts; for a crash, the crash
    other: dict | None = None  # the outcome it is up against: the new code, the old code, or the bug
    check_args: dict | None = None
    mutant: mutate.Mutant | None = None
    also: list = field(default_factory=list)  # more mutants the same test catches
    line: int = 0
    suspect: dict | None = None
    extra: dict = field(default_factory=dict)

    @property
    def bug(self) -> mutate.Mutant:
        """The planted bug a weak-tests or untested candidate is about: such a candidate always has one."""
        assert self.mutant is not None, self.kind
        return self.mutant


@dataclass
class _Unloaded:
    """A module of yours that didn't import."""

    module: str
    import_root: str
    targets: list[Target]
    detail: str  # the traceback
    lacks: list  # what it needs to load that this machine lacks, as [kind, name] pairs (lacks.py)
    elsewhere: bool  # whether this machine may be why, whatever the change did (_harness._not_loaded)
    own: bool  # whether it can load on no machine
    alone: bool = False  # whether no file of yours imports it


@dataclass
class _Survivor:
    """A planted bug your tests missed, and the inputs on which it changes behaviour."""

    mutant: mutate.Mutant
    kind: str  # "weak-tests" (tests run the line) or "untested" (no test does)
    covering: int  # tests that run the mutated line
    target: Target  # the function whose behaviour it changes
    kills: dict  # input index -> (outcome on your code, outcome with the bug)


def check(options: Options, say: Callable[[str], None] = lambda _msg: None) -> Result:
    """Check one change, one check of a project at a time: checks share .llmproof/, and each clears its
    findings folder before writing its own tests, so two at once could drop each other's proofs."""
    lock = _project_lock(options, say)
    try:
        return _check(options, say)
    finally:
        if lock is not None:
            lock.close()


def _project_lock(options: Options, say: Callable[[str], None]):
    """The project's lock (.llmproof/.check), waited for while another check of it runs. None when the
    folder can't be used (the check itself then says why), and for a check started inside one of llmproof's
    own runs, whose check holds the lock while it runs the tests that started this one."""
    if os.environ.get("LLMPROOF_RUN"):
        return None
    try:
        folder = sandbox.own_folder(gitdiff.repo_root(Path(options.path).resolve()), options.out)
    except (gitdiff.GitError, OSError):
        return None
    waited = False
    while True:
        try:
            lock = sandbox.take_lock(folder / ".check")
        except OSError:
            return None
        if lock is not None:
            return lock
        if not waited:
            say("waiting for another check of this project to finish")
            waited = True
        time.sleep(0.5)


def _check(options: Options, say: Callable[[str], None]) -> Result:
    started = time.monotonic()
    result = Result()
    try:
        root = gitdiff.repo_root(Path(options.path).resolve())
        base = gitdiff.resolve_base(root, options.base, exclude=[options.out],
                                    matters=lambda head: bool(_beside(root, head, options)[0]))
        changes = gitdiff.changed_files(root, base.sha, exclude=[options.out])
        removed = [rel for rel in gitdiff.removed_files(root, base.sha, exclude=[options.out]) if rel.endswith(".py")]
        sandbox.own_folder(root, options.out)
    except (gitdiff.GitError, OSError) as exc:
        result.stopped = str(exc)
        return result
    if options.python and not _starts(options.python, options.keep_env):
        result.stopped = f"the Python given with --python can't be started: {options.python}"
        return result
    if options.isolate:
        try:
            isolate.mechanism()
        except isolate.Unavailable as exc:
            result.stopped = str(exc)
            return result
    result.base = base.label
    python = [c for c in changes if c.path.endswith(".py")]
    scripts = [c for c in changes if c.altered and jsengine.runs(root, c.path)]
    gofiles = [c for c in changes if c.altered and goengine.is_source(c.path)]
    result.stats.unrunnable = [c.path for c in changes if c.altered and jsengine.unrunnable(c.path) and c not in scripts]
    if result.stats.unrunnable:
        result.notes.append(jsengine.unrunnable_note(result.stats.unrunnable))
    for change in python + scripts + gofiles:  # OneDrive's Files On-Demand: read now, or say which and why not
        reason = sandbox.unavailable(root / change.path)
        if reason:
            result.stopped = (f"{change.path} is kept online only (OneDrive or another cloud service) and couldn't "
                              f"be downloaded: {reason}. Make it available on this device, or connect, then run "
                              "llmproof again")
            return result
    targets, notes = find_targets(root, python, base.sha)
    result.notes += notes
    targets += code_targets(root, python, removed, base.sha, targets)
    forgotten, said = callers_mod.find(root, python, base.sha, targets)
    targets += forgotten
    result.notes += said
    asides, touched = _beside(root, base.sha, options)
    targets += asides
    store = _store(root, options, result) if targets else None  # sessions and remembered findings
    session = _open_session(root, store, base, python, removed, asides, options, result) if store and options.session else None
    earlier = [t for t in targets if session is not None and t.name in session.done]
    todo = [t for t in targets if t not in earlier]
    # What --max-functions counts: for a module's own code, only your tests run, and callers have a limit of their own
    called = [t for t in todo if t.qualname and not t.uses]
    if len(called) > options.max_functions:
        left = f" of the {len(called)} left" if any(t.qualname and not t.uses for t in earlier) else ""
        again = "; run llmproof again to check the next ones" if session is not None else ""
        result.notes.append(f"{sum(1 for t in targets if t.qualname and not t.uses)} functions changed; this run checked "
                            f"{options.max_functions}{left} (see --max-functions){again}")
        called = called[: options.max_functions]
        todo = [t for t in todo if t in called or not t.qualname or t.uses]
    result.changed = [t.name for t in earlier + todo if t.qualname and not t.uses]
    result.modules = [t.name for t in earlier + todo if not t.qualname and not t.uses and t.reason not in (ADDED, BESIDE)]
    result.files = [t.name for t in earlier + todo if t.reason == BESIDE]
    result.callers = [t.name for t in earlier + todo if t.uses]
    completed: list[str] = []
    if targets or scripts or gofiles:
        intent = intent_mod.gather(root, base.sha, options.intent)
        result.intent_sources = intent.sources
        try:
            workspace = sandbox.Workspace(keep=options.keep_workspace, keep_env=options.keep_env,
                                          memory_mb=options.memory_mb, isolate_runs=options.isolate, project=root)
        except isolate.Unavailable as exc:
            result.stopped = str(exc)
            return result
        if workspace.box is not None:
            result.stopped = _sandbox_trouble(workspace, root, options, say)
            if not result.stopped:
                result.notes.append(f"ran your code in a sandbox ({workspace.box.kind}): no network at all, writes only "
                                    "in llmproof's temporary folder, and your home folder out of its reach")
        if workspace.hidden:
            names = ", ".join(workspace.hidden[:6]) + (", ..." if len(workspace.hidden) > 6 else "")
            result.notes.append(f"hid {plural(len(workspace.hidden), 'secret-looking environment variable')} from "
                                f"your code ({names}); --keep-env NAME lets one through")
        try:
            run: _Run | None = None
            if todo and not result.stopped:
                run = _Run(root, base, todo, python, intent, options, workspace, say, result, removed)
                run.touched, run.goes_on = touched, session is not None
                run.deadline = started + options.budget if options.budget > 0 else None
                run.replays = _replays(store, todo)
                result.stats.phases["setup"] = time.monotonic() - started  # git, the targets, the session, the workspace
                run.go()
                completed = [t.name for t in todo if t.key not in run.incomplete]
            if (options.task_checks or options.task_examples) and targets and not result.stopped:
                # The change as a whole, on every run, a resumed session's earlier functions too: the agent's answer
                # is cached, so only the checks run again.
                tasks = run if run is not None and not earlier else \
                    _Run(root, base, earlier + todo, python, intent, options, workspace, say, result, removed)
                tasks.touched = touched
                if run is not None and tasks is not run:  # the copy of the old commit is made
                    tasks.base_dir, tasks.base_failed, tasks.left_out = run.base_dir, run.base_failed, run.left_out
                if options.task_checks:
                    with _Clock(result.stats.phases)("task checks"):
                        tasks.task_checks()
                if options.task_examples:
                    with _Clock(result.stats.phases)("task examples"):
                        tasks.task_examples()
            if scripts and not result.stopped:
                with _Clock(result.stats.phases)("javascript"):
                    jsengine.check(root, base, scripts, intent, options, workspace, say, result,
                                   limit=max(0, options.max_functions - len(called)))
            if gofiles and not result.stopped:
                with _Clock(result.stats.phases)("go"):
                    goengine.check(root, base, gofiles, intent, options, workspace, say, result,
                                   limit=max(0, options.max_functions - len(called) - len(scripts)))
        finally:
            with _Clock(result.stats.phases)("cleanup"):
                unremoved = workspace.cleanup()
                sandbox.sweep(limit=20)  # a few of the folders killed runs left, each time
        if unremoved:
            result.notes.append(f"could not remove {plural(len(unremoved), 'item')} from llmproof's temporary folder "
                                f"({unremoved[0]}{', ...' if len(unremoved) > 1 else ''})")
        if options.keep_workspace:
            result.notes.append(f"working files kept in {workspace.dir}")
    result.stats.seconds = round(time.monotonic() - started, 1)
    _settle(result.stats)
    if session is not None and not result.stopped:
        _resume(session, earlier, completed, root, options, targets, result)
    found = {f.function for f in result.findings}  # a new file with no function in it that loads is nothing to check
    result.modules += [t.name for t in earlier + todo if t.reason == ADDED and t.name in found]
    if not found and all(t.reason == ADDED for t in targets) and not scripts and not gofiles and not result.stats.unrunnable:
        result.notes.append("No changed Python, JavaScript, TypeScript or Go functions to check.")  # those have a note of their own
    if store is not None and not result.stopped:
        try:
            session_mod.remember(store, [f for f in result.findings if f.row is not None],
                                 {t.name: t.import_root for t in targets})
        except sqlite3.Error:
            pass  # remembering only helps the next run; this one's result stands
    hidden = redact.result(result)  # what the code returned can hold a secret it read from a local file
    if hidden:
        result.notes.append(f"replaced {plural(hidden, 'secret-looking value')} with {redact.PLACEHOLDER} in this "
                            f"report; the test files in {options.out}/findings keep the real values, so keep them "
                            "out of commits")
    history.record(root, options.out, result)  # the score behind `llmproof stats`
    _keep_last(root, options.out, result)
    return result


def _beside(root: Path, sha: str, options: Options) -> tuple[list[Target], set[str]]:
    """The files changed since this commit that none of your functions is in and your tests could fail on (beside.py), and
    every file changed since."""
    touched = gitdiff.touched_files(root, sha, exclude=[options.out])
    return beside.targets(root, touched, sha), touched


def _sandbox_trouble(workspace: sandbox.Workspace, root: Path, options: Options, say: Callable[[str], None]) -> str | None:
    """None when the Python that runs your tests starts in the workspace's sandbox (--isolate), else what stopped it. On
    Windows the first start lets the AppContainer read your project and its Python: once per folder, and a big one
    takes a while."""
    assert workspace.box is not None
    say(f"starting your code in a sandbox ({workspace.box.kind})")
    run = sandbox.run([sandbox.find_python(root, options.python), "--version"], root, workspace.env(), 120)
    return None if run.code == 0 else isolate.trouble(run.output)


def _hang_limits(tests, seconds: dict) -> dict:
    """Each test's time limit with a planted bug in place: ten times what it took with none, and at least a
    few seconds. A test that runs longer has hung, and a hang counts as caught. One limit for all of a
    bug's tests waited out the whole allowance: on llmshift, nearly five minutes for one hang."""
    return {n: max(HANG_FLOOR, HANG_FACTOR * seconds.get(n, 1.0)) for n in tests}


def _session_budget(tests, seconds: dict) -> float:
    """How long a shared session tries to catch one planted bug: a share of its tests' running time, and at
    least a few seconds. On llmshift, two bugs the tests let through ran all 170 of their tests in one session
    (238 s, with three workers idle) and then all of them again in runs of their own, which decide such a bug."""
    return max(SESSION_FLOOR, SESSION_SHARE * sum(seconds.get(n, 1.0) for n in tests))


def _parts_for(free: int, waiting: int) -> int:
    """How many workers one planted bug's tests are split across: the free ones, shared evenly with the bugs
    still waiting to start. While many wait, each runs whole: splitting only helps at the end."""
    return max(1, free // (waiting + 1))


def _starts(program: str, keep_env=()) -> bool:
    """Whether ``program`` starts at all, asked for its version: a missing one would otherwise stop the
    check with a traceback. It gets the environment every process llmproof starts gets."""
    try:
        return sandbox.run([program, "--version"], Path.cwd(), sandbox.scrub(dict(os.environ), keep_env)[0], 30).code == 0
    except OSError:
        return False


def _keep_last(root: Path, out: str, result: Result) -> None:
    """The result as JSON in .llmproof/last.json, for `llmproof browse`: written after secrets are hidden."""
    from . import report  # report imports this module

    try:
        sandbox.write_own(root / out / "last.json", json.dumps(report.to_json(result)))
    except OSError:
        pass  # browsing is a convenience; the check's result stands


# ------------------------------------------------------------------ helpers

def _places(params: list) -> dict:
    """Where a call puts each parameter: its place among those passed by place, "*" or "**" for *args and **kwargs,
    or None for one passed by name."""
    out: dict[str, int | str | None] = {}
    n = 0
    for p in params:
        if p.get("kind") in ("SELF", "POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD"):
            out[p["name"]], n = n, n + 1
        else:
            out[p["name"]] = {"VAR_POSITIONAL": "*", "VAR_KEYWORD": "**"}.get(p.get("kind"))
    return out


KEPT = "as it was"  # what a call left in a file that it left alone


_STARRED = {"VAR_POSITIONAL", "VAR_KEYWORD"}


def _moved(olds: list[dict], news: list[dict]) -> int | None:
    """The first place at which a call by place now gives a value to another parameter that both versions have, or to one by name only."""
    placed, places = ([p["name"] for p in ps if p["kind"] in ("SELF", "POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD")] for ps in (olds, news))
    now, then = {p["name"] for p in news}, {p["name"] for p in olds}
    return next((i for i, name in enumerate(placed) if name in now and (places[i:i + 1] or [""])[0] != name and
                 (name not in places or places[i:i + 1] and places[i] in then)), None)


def _refused(olds: list[dict], news: list[dict]) -> tuple[list[str], str]:
    """The calls that a function with the parameters ``olds`` took and one with ``news`` doesn't, in words ("leaves out `off`"), and what
    one by place gives another parameter now ("gives `start` what `width` got")."""
    then, now = {p["name"]: p for p in olds}, {p["name"]: p for p in news}
    kinds = {p["kind"] for p in news}
    said = [f"names `{p['was']}`, which is `{p['name']}` now," for p in olds if p.get("was")]
    said += [f"leaves out `{name}`" for name, p in then.items() if p.get("default") is not None and name in now
            and now[name]["kind"] not in _STARRED and now[name].get("default") is None]
    said += [f"doesn't pass `{name}`" for name, p in now.items() if name not in then and p["kind"] not in {"SELF", *_STARRED} and p.get("default") is None]
    said += [f"passes `{name}`" for name, p in then.items() if name not in now and p["kind"] not in _STARRED and "VAR_KEYWORD" not in kinds
             and not (p["kind"] != "KEYWORD_ONLY" and "VAR_POSITIONAL" in kinds)]
    at = _moved(olds, news)
    if at is None:
        return said, ""
    placed, places = ([p["name"] for p in ps if p["kind"] in ("SELF", "POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD")] for ps in (olds, news))
    if placed[at] not in places and not places[at:]:
        return [*said, f"passes `{placed[at]}` by place"], ""
    return said, f"gives `{places[at]}` what `{placed[at]}` got"


def _named_as_now(t: Target, entry: dict) -> dict:
    """What a function's old version did, its parameters by the names that the change gave them (Target.renamed), each with its old one."""
    now = {was: name for name, was in t.renamed.items()}
    return dict(entry, params=[dict(p, name=now[p["name"]], was=p["name"]) if p["name"] in now else p for p in entry["params"]]) if now else entry


def _reached(was: str, now: str, qualname: str) -> str:
    """What becomes of code that reaches a method as one of its old kind, in words: "" where that still works."""
    cls, _, name = qualname.rpartition(".")
    if was in ("static", "classmethod") and now == "method":
        return f"a call on the class itself, `{qualname}(...)`, worked with the old code and needs an object of {cls} now"
    if was == "property" and now in ("method", "static", "classmethod"):
        return f"code that reads `.{name}` got its value from the old code, and gets a method now"
    if was in ("method", "static", "classmethod") and now == "property":
        return f"code that calls `.{name}(...)` worked with the old code, and calls what the property gives now"
    return ""


def _arg_changes(ref: dict, other: dict | None) -> dict | None:
    """What a test of ``ref`` checks besides its result, where ``other`` did otherwise: each argument it left in a different
    state, by its place (functions that change their inputs), the programs it asked for ("ran", _asks), and, where only that
    differs, what it printed ("out") or left in files ("files"). Of a result that can't be written whole, what is asserted in its place
    ("result", apart.shown), and of an error what it holds where the other holds something else ("error")."""
    if other is None or not {ref["k"], other["k"]} <= {"ok", "raise"}:
        return None
    asks = _asks(ref, other)
    changed: dict = {} if asks is None else {"ran": asks}
    if ref["k"] == "ok":
        result = apart.shown(ref["r"], other.get("r"))
        changed.update({} if result is ref["r"] else {"result": result})
    elif other["k"] == "raise" and ref["x"] == other["x"] and not oc.same_error(ref, other):
        changed["error"] = apart.shown(ref["e"], other["e"])
    if ref["k"] == other["k"] and not (asks and (oc.rests(ref) or oc.rests(other))):
        a, b = ref.get("m") or {}, other.get("m") or {}  # where both raised: the callbacks they were handed (a Mock's calls)
        changed.update({k: told_mod.differing(a[k], b[k], oc.same_value, apart.shown) if k in b and told_mod.holds(a[k]) else apart.shown(a[k], b.get(k))
                        for k in a if k not in b or not oc.same_value(a[k], b[k])})
        if not {*changed} - {"result"} and (ref["k"] == "raise" or oc.same_value(ref["r"], other["r"])):
            if not oc.same_printed(_output(ref), _output(other)):
                changed["out"] = _output(ref)
            if otherwise := oc.files_apart(ref, other):
                stood = other.get("stood") or ()  # one that it left alone: as it was, or not there
                changed["files"] = {name: (ref.get("files") or {}).get(name) or [KEPT if name in stood else "gone"] for name in otherwise[:3]}
    return changed or None


def _prints_only(entry: dict) -> bool:
    """Whether printing is all that shows of what a function does: it gives back nothing but None, one and the same yes or no, or a
    program's exit code, leaves alone what it is handed, writes no file and asks for no program."""
    ended = [o for o in entry.get("outcomes") or [] if o and o["k"] in ("ok", "raise")]
    if not any(o.get("out") for o in ended) or any(o.get(more) for o in ended for more in ("side", "ran", "wrote")):
        return False
    given = [one for one in (o["r"].get("v", "") for o in ended if o["k"] == "ok") if one is not None]
    return all(isinstance(one, bool) and one is given[0] for one in given) or all(type(one) is int and 0 <= one <= 2 for one in given)


def _lines_gone(was: str, now: str) -> bool:
    """Whether a call prints what it printed before, but for some of the lines."""
    left = iter(was.splitlines())
    return all(any(oc.same_printed(line, one) for one in left) for line in now.splitlines())


def _output(outcome: dict) -> str | None:
    """What a call printed: "" for nothing, None for what no two calls print alike (_harness.Printed)."""
    return outcome.get("out", "")


def _asks(ref: dict, other: dict) -> dict | None:
    """What a test checks of the programs ``ref`` asked for, where ``other`` plainly asked for others (render._asked). Where what
    one of the two did rests on what a program would have said, only as far as the first command that differs: what the code
    goes on to ask for came of an answer nobody gave."""
    if not (oc.asks_otherwise(ref, other) or oc.asks_otherwise(other, ref)):
        return None
    mine, how = oc.told(ref), oc.how(ref) | oc.how(other)
    if "varies" in how:
        return {"count": len(mine)}
    upto = oc.parts(mine, oc.told(other)) + 1 if oc.rests(ref) or oc.rests(other) else None
    return {"told": mine[:upto], "upto": upto, "sorted": "thread" in how, "looked": "" if mine else (oc.looked(ref) or [""])[0]}


class _Step(NamedTuple):
    """What a run of calls on one object can call: a method or a property of its class (_Run._steps)."""

    meta: dict
    declared: bool
    method: inuse.Method
    objects: list  # how each object it was called on was made


def _step(meta: dict, entry: dict, inputs, changed: bool = False) -> _Step | None:
    """A method for runs of calls, with the inputs of it that they can use: those it returned or raised on. Where its arguments are
    guessed, what it raised on may be nothing it takes: such inputs come last, and only two of them."""
    rows, outcomes, declared = entry["inputs"], entry["outcomes"], entry.get("declared", False)
    plain = sorted((i for i in inputs if (outcomes[i] or {}).get("k") in ("ok", "raise")), key=lambda i: simpler.weight(rows[i], rows[0]))
    raised = [i for i in plain if outcomes[i]["k"] == "raise"]
    if not declared:
        plain = [i for i in plain if i not in raised] + raised[:2]
    if not plain:
        return None
    gives = any(outcomes[i]["k"] == "raise" or outcomes[i].get("r") != {"v": None} for i in plain)
    return _Step(meta, declared, inuse.Method(inuse.varied([rows[i][1:] for i in plain]), meta["params"][1:], changed, entry.get("fills", True), gives),
                 [rows[i][0] for i in plain])


def _defaults(params: list[dict]) -> dict[str, dict]:
    """The default of each parameter that has one, and not one of the moment it was made at (_harness.of_the_moment)."""
    return {p["name"]: p["default"] for p in params if p.get("default") is not None and not p.get("moment")}


DICE = "the dice"  # what a call draws from at random, among what it changes for the next (_harness._keeps)


def _steady(calls: list, once: dict, again: dict) -> list:
    """The calls that did the same in two runs of them, up to the first that took too long. None of them where one did not, or drew at random."""
    pairs = list(zip(once.get("outcomes") or [], again.get("outcomes") or []))
    pairs = pairs[:next((i for i, pair in enumerate(pairs) if not all(pair) or "timeout" in [o["k"] for o in pair]), len(pairs))]
    said = [[json.dumps([o.get(name) for name in ("k", "x", "r", "m", "out")], sort_keys=True) for o in pair] for pair in pairs]
    return calls[:len(pairs)] if all(a == b for a, b in said) and not any(DICE in o.get("keeps", ()) for pair in pairs for o in pair) else []


def _and_so(names: list[str], most: int = 3) -> str:
    """Names in a sentence: "a", "a and b", "a, b, c and 2 more"."""
    named = [*names[:most], *([f"{len(names) - most} more"] if len(names) > most else [])]
    return " and ".join([*([", ".join(named[:-1])] if len(named) > 1 else []), named[-1]])


def left_over(names: list[str], limit: int, what: str = "finding", again: bool = False) -> str:
    """The note on findings that one run had no room for, from the functions they are in. ``again``: another run goes on with them."""
    return (f"left {plural(len(names), f'more {what}')} unproven, in {_and_so(list(dict.fromkeys(names)))}: one run proves at most {limit} "
            "(see --max-findings)" + ("; run llmproof again to go on with them" if again else ""))


def _likes(once: dict, again: dict) -> list[list[dict]]:
    """What the calls with each input came to in two runs that each made every call twice in turn."""
    pairs = list(zip(once["outcomes"], again["outcomes"]))
    found = [[o for pair in pairs[i:i + 2] for o in pair] for i in range(0, len(pairs) - 1, 2)]
    return [calls for calls in found if all(o and o["k"] in ("ok", "raise") for o in calls)]


def _kept(what: list[str]) -> str:
    """What a call left for the one after it (_harness._keeps), in words."""
    named = [f"the default of `{name[len('the default of '):]}`" if name.startswith("the default of ") else f"`{name}`" for name in what[:2]]
    return f"the call before it changes {' and '.join(named)}, which every call shares" if named else "the call before it leaves something for it"


def _repeats(once: dict | None, again: dict | None) -> bool:
    """Whether a run of calls came to the same twice (_harness.run_sequence)."""
    steps, more = ((one or {}).get("steps") or [] for one in (once, again))
    return len(steps) == len(more) > 0 and all(map(oc.repeats, steps, more))


def _awaits(*versions: dict | None) -> str:
    """How a test waits for what a function gives (render._waiting), as the calls of each version were waited for (_harness._wait_for):
    "run" where each gave a coroutine, "items" an async generator, "wait" something else to await; "either" where they differ, as they
    do where the change made the function async; "" for plain values."""
    ways = {o.get("awaits", "") for entry in versions for o in (entry or {}).get("outcomes") or [] if o and (o["k"] == "ok" or "awaits" in o)}
    return "" if not ways else ways.pop() if len(ways) == 1 else "either"


def _law(outcome: dict | None, law: str) -> str | None:
    """What one call's checks said of a law (see _harness.check_laws): "held", "trivial", "broke", "raised", "timeout"
    or None (it says nothing about that input)."""
    return ((outcome or {}).get("law") or {}).get(law)


def _law_text(c: _Candidate) -> str:
    """What a law finding's law says of its function, in words."""
    law, info, name = c.extra["law"], c.extra["info"], c.target.qualname.rpartition(".")[2]
    if law == "idem":
        return "applied again to what it returns, it changes nothing more"
    if law == "undo":
        partner = info["partner"]
        return (f"{partner} undoes it: {partner} gives back what {name} was given" if info["does"] else
                f"it undoes {partner}: what it gives, put through {partner} and back, comes back the same")
    if law == "alike":
        return "two objects built alike are equal, and hash alike"
    if law == "eqhash":
        return "two objects that compare equal hash alike"
    if law == "comm":
        return "the order of its first two arguments makes no difference"
    return "it leaves the arguments it is handed as it found them"


def _law_formula(c: _Candidate) -> str:
    """A law finding's law as a formula, as its test asserts it."""
    law, info, name = c.extra["law"], c.extra["info"], c.target.qualname.rpartition(".")[2]
    if law == "idem":
        return f"x.{name}().{name}() == x.{name}()" if c.meta["kind"] == "method" else f"{name}({name}(x)) == {name}(x)"
    if law == "undo":
        partner = info["partner"]
        return f"{partner}({name}(x)) == x" if info["does"] else f"{name}({partner}({name}(y))) == {name}(y)"
    if law == "alike":
        return "a == b and hash(a) == hash(b)"
    if law == "eqhash":
        return "a == b implies hash(a) == hash(b)"
    if law == "comm":
        return f"{name}(a, b) == {name}(b, a)"
    return "each argument it is handed, as it was before the call"


_present = oc.present


def _alike(one: dict | None, other: dict | None) -> bool:
    """Whether two calls ended the same way: both returned, or both raised the same error."""
    return one is not None and other is not None and (one["k"], one.get("x")) == (other["k"], other.get("x"))


def _ended(text: str) -> str:
    """A text that ends a sentence, with the full stop it may already have (an error's message)."""
    return text if text.endswith(".") else f"{text}."


def _merge_consts(a: dict, b: dict) -> dict:
    return {k: list(dict.fromkeys(list(a.get(k, [])) + list(b.get(k, []))))[:16] for k in ("int", "float", "str")}


def _uses_any(recipe, consts: dict) -> bool:
    """Whether an input contains one of ``consts`` (used to prefer the numbers the intent mentions)."""
    numbers = set(consts.get("int", [])) | set(consts.get("float", []))
    texts = set(consts.get("str", []))
    if isinstance(recipe, list):
        return any(_uses_any(r, consts) for r in recipe)
    if not isinstance(recipe, dict) or len(recipe) != 1:
        return False
    (key, val), = recipe.items()
    if key == "v":
        return (isinstance(val, str) and val in texts) or \
               (isinstance(val, (int, float)) and not isinstance(val, bool) and val in numbers)
    if key == "f":
        try:
            return float(val) in numbers
        except ValueError:
            return False
    return isinstance(val, list) and any(_uses_any(v, consts) for v in val)


def _stubs(names: dict) -> str:
    """Stand-ins for functions and classes that are new in the change, appended to the old version of a module.

    A test module that imports a new name can then still be collected on the old code; a test that
    calls the new name fails there, as it should, while the other tests in the module run normally.
    """
    if not names:
        return ""
    lines = ["", "", "# Added by llmproof: these names are new in this change, so the old version has none.",
             "# Calling one fails on purpose: a test that needs it cannot pass on the old code."]
    for name, kind in sorted(names.items()):
        message = repr(f"{name} is new in this change")
        if kind == "class":
            lines += ["", "", f"class {name}:", "    def __init__(self, *args, **kwargs):",
                      f"        raise NotImplementedError({message})"]
        else:
            lines += ["", "", f"{kind} {name}(*args, **kwargs):", f"    raise NotImplementedError({message})"]
    return "\n".join(lines) + "\n"


def _parsed(path: Path) -> ast.Module | None:
    """A Python file's syntax tree, or None when it can't be read or parsed."""
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None


def _clear(folder: Path) -> None:
    """Remove findings an earlier run wrote. Only files llmproof wrote are touched."""
    if not folder.is_dir():
        return
    for path in folder.glob("*.py"):
        try:
            head = path.read_text(encoding="utf-8")[:300]
        except (OSError, UnicodeDecodeError):
            continue
        if "llmproof" in head:
            path.unlink()
    shutil.rmtree(folder / "__pycache__", ignore_errors=True)
    for empty in (folder, folder.parent):
        try:
            empty.rmdir()
        except OSError:
            break


def _key(spec: dict) -> str:
    return spec.get("key") or spec["qualname"]


_FILE_NAME = re.compile(r"[\w][\w. -]*\.\w{1,8}")  # a file's name with no folder: limits.json


# Reads that make a result depend on the machine: a test pinning it is only true where it was written.
_ENVIRONMENT = re.compile(r"\bos\.name\b|\bsys\.platform\b|\bplatform\.\w+|\bos\.environ\b|\bos\.getenv\b|"
                          r"\bos\.cpu_count\b|\bsocket\.gethostname\b|\bgetpass\.getuser\b|\blocale\.\w+|"
                          r"\bos\.sep\b|\bos\.pathsep\b|\bos\.linesep\b")
# Which operating system this is. Code that asks gives a different, correct answer on each system, so
# a test that pins its answer here must run only here: on Linux, False can be right where Windows says True.
_TO_A_LOG = re.compile(r"\w*log\w*\.(?:debug|info|success|warn|warning|error|exception|critical|log)\s*\(", re.I)  # logger.info("...")
_PLATFORM = re.compile(r"\bos\.name\b|\bsys\.platform\b|\bplatform\.system\s*\(")
SYSTEM = {"win32": "Windows", "cygwin": "Windows", "darwin": "macOS", "linux": "Linux"}.get(sys.platform, sys.platform)


def _flips_platform(m: mutate.Mutant) -> bool:
    """Whether a planted bug turns a check of which system this is around (os.name == 'nt' -> !=).
    Tests on another system notice that one; a bug like `return None` slips past on all of them."""
    return m.op in ("negate", "boundary", "logic", "constant", "swap") and bool(_PLATFORM.search(m.before))


class MutantCache:
    """Results of planted-bug runs, so the next check after a small fix only reruns what changed.

    A result is reused only when the mutated module, the tests that ran, and the state hash (every
    changed file, every test module, conftest.py files, test configuration) are all the same.
    """

    LIMIT = 4000

    def __init__(self, path: Path | None, state: str):
        self.path, self.state = path, state  # no path: a cache this run neither reads nor keeps
        try:
            self.entries = json.loads(path.read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            self.entries = {}
        if not isinstance(self.entries, dict):
            self.entries = {}
        self.dirty = False

    def _key(self, m: mutate.Mutant, tests: list) -> str:
        text = json.dumps([self.state, m.rel, hashlib.sha256(m.source.encode("utf-8")).hexdigest(), tests])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def get(self, m: mutate.Mutant, tests: list) -> str | None:
        return self.entries.get(self._key(m, tests))

    def put(self, m: mutate.Mutant, tests: list, status: str) -> None:
        self.entries[self._key(m, tests)] = status
        self.dirty = True

    def save(self) -> None:
        if not self.dirty or self.path is None:
            return
        keep = dict(list(self.entries.items())[-self.LIMIT:])
        try:
            sandbox.write_own(self.path, json.dumps(keep))
        except OSError:
            pass  # a cache that cannot be written only costs time


class TurnCache:
    """What the last check found that the next can reuse while nothing it depends on has changed: each test's
    baseline result (its outcome, its seconds, the changed lines it ran) and each planted bug's verdict with the
    tests it ran against. The hook checks the change every time the agent stops, and the agent's next turn often
    only adds a test, such as the one llmproof gave it: then only that test needs to run.

    Nothing is reused unless llmproof, the Python, the base, the options that change results, the test configuration
    (conftest.py files and what they import) and every changed source file are as they were. A test's result is
    reused only if its file and the test modules it imports are unchanged, every project file it opened and folder it
    listed while it ran are too, and it started no process (what that reads, nothing here sees). A file its code opened
    during another test counts as opened, and one read as a module of yours loaded as opened by every test. A cache git
    tracks is never read, nor one that isn't the shape llmproof writes (see T6 in HARDENING.md).
    """

    SCHEMA = 2
    LIMIT = 20_000  # test results kept; a bigger file is not one of llmproof's

    def __init__(self, path: Path | None, key: str, root: Path):
        self.path, self.key, self.root = path, key, root
        self.tests: dict = {}  # test module -> its hash now
        self.results: dict = {}  # test id -> {"outcome", "seconds", "hits", "opened", "listed", "spawned"}
        self.verdicts: dict = {}  # planted bug (file and source) -> {"status", "tests"}
        self.imports: dict = {}  # test module -> the module names it imports (their last parts)
        self.loaded: dict = {}  # project file any test may have used -> its hash
        self.old: dict = {}  # what the last check left, if it can be used at all
        self._hashes: dict = {}
        if path is None:
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (isinstance(data, dict) and data.get("schema") == self.SCHEMA and data.get("key") == key
                and all(isinstance(data.get(k), dict) for k in ("tests", "imports", "results", "verdicts", "loaded"))
                and len(data["results"]) <= self.LIMIT):
            self.old = data

    def hash(self, rel: str) -> str:
        """A project file's content hash ("-" when it can't be read), or a folder's names'."""
        if rel not in self._hashes:
            path = self.root / rel
            if path.is_dir():
                try:
                    names = sorted(os.listdir(path))
                except OSError:
                    names = ["-"]
                self._hashes[rel] = hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()
            else:
                self._hashes[rel] = _file_hash(path)
        return self._hashes[rel]

    def reusable(self, test_modules: list[str], conftests: list[str]) -> set:
        """The test ids whose last results still hold."""
        self.tests = {rel: self.hash(rel) for rel in test_modules}
        if not self.old:
            return set()
        changed = {rel for rel, digest in self.old["tests"].items() if self.tests.get(rel) != digest}
        changed |= set(self.tests) - set(self.old["tests"])
        stems = {Path(rel).stem for rel in changed}
        if stems and any(_imports_one_of(_imports(self.root / rel), stems) for rel in conftests):
            return set()  # a fixture can be built from it: anything could depend on it
        if any(self.hash(rel) != digest for rel, digest in self.old["loaded"].items()):
            return set()
        stale = changed | {rel for rel, names in self.old["imports"].items()
                           if not isinstance(names, list) or _imports_one_of(set(names), stems)}
        reuse = set()
        for nodeid, entry in self.old["results"].items():
            if not isinstance(entry, dict) or entry.get("spawned") is not False or nodeid.split("::")[0] in stale:
                continue
            opened, listed = entry.get("opened"), entry.get("listed")
            if not isinstance(opened, dict) or not isinstance(listed, dict):
                continue
            if all(self.hash(rel) == digest for rel, digest in [*opened.items(), *listed.items()]):
                reuse.add(nodeid)
        return reuse

    def record(self, data: dict | None, reused: set) -> None:
        """Keep this run's baseline: the results reused, and the ones that ran now with what they depended on."""
        old_tests, old_imports = self.old.get("tests", {}), self.old.get("imports", {})
        self.imports = {rel: old_imports[rel] if old_tests.get(rel) == digest and isinstance(old_imports.get(rel), list)
                        else sorted(_imports(self.root / rel)) for rel, digest in self.tests.items()}
        data = data or {}
        results = {n: self.old["results"][n] for n in reused}
        self.loaded = {**(self.old["loaded"] if reused else {}), **{rel: self.hash(rel) for rel in data.get("loaded") or []}}
        deps = data.get("deps") or {}
        hits: dict = {}
        for name, line, ids in data.get("hits") or []:
            for nodeid in ids:
                hits.setdefault(nodeid, []).append([name, line])
        for nodeid, test in (data.get("tests") or {}).items():
            if nodeid in reused:
                continue
            d = deps.get(nodeid) or {"spawned": True}  # nothing written down: never reused
            results[nodeid] = {"outcome": test.get("outcome"), "seconds": test.get("seconds", 0.0),
                               "hits": hits.get(nodeid, []), "spawned": bool(d.get("spawned")),
                               "opened": {rel: self.hash(rel) for rel in d.get("opened") or []},
                               "listed": {rel: self.hash(rel) for rel in d.get("listed") or []}}
        self.results = dict(list(results.items())[: self.LIMIT])

    def merged(self, data: dict | None, reused: set) -> dict:
        """This run's baseline record with the reused results put back in, as one run of all of them would give."""
        out: dict[str, Any] = {"tests": {}, "hits": [], "broken": {}, "reached": {}, "deps": {}, "captured": {}, "files": {},
                               "loaded": []}
        if data is not None:
            out.update({k: data.get(k) or out[k] for k in out})
            out["hits"] = list(out["hits"])
        by_line: dict = {}
        for nodeid in reused:
            entry = self.old["results"][nodeid]
            out["tests"][nodeid] = {"outcome": entry["outcome"], "seconds": entry["seconds"], "failure": ""}
            for name, line in entry["hits"]:
                by_line.setdefault((name, line), []).append(nodeid)
        out["hits"] += [[name, line, ids] for (name, line), ids in by_line.items()]
        return out

    def bug(self, m: mutate.Mutant) -> str:
        return f"{m.rel}:{hashlib.sha256(m.source.encode('utf-8')).hexdigest()}"

    def save(self) -> None:
        if self.path is None or not self.tests:
            return
        data = {"schema": self.SCHEMA, "key": self.key, "tests": self.tests, "imports": self.imports,
                "results": self.results, "verdicts": self.verdicts, "loaded": self.loaded}
        try:
            sandbox.write_own(self.path, json.dumps(data))
        except OSError:
            pass  # a cache that cannot be written only costs time


def _imports_one_of(names: set, stems: set) -> bool:
    return "*" in names or bool(names & stems)


def _imports(path: Path) -> set:
    """The last part of each module name a Python file imports: enough to tell whether it imports one of yours."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return {"*"}  # unreadable: as if it imported everything
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {part for alias in node.names for part in alias.name.split(".")}
        elif isinstance(node, ast.ImportFrom):
            names |= set((node.module or "").split(".")) | {alias.name for alias in node.names}
    return names


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else "no details"


def _telling_line(output: str) -> str:
    """What a pytest run's output says about why it went wrong: the last error it showed (an "E " line), else the
    last line naming an exception, else its last line ("No module named pytest")."""
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("E "):
            return line[1:].strip()[:200]
    for line in reversed(lines):
        if re.search(r"\w(Error|Exception|Exit)\b", line):
            return line[:200]
    return lines[-1][:200] if lines else ""


def _held(stuck: Path, at: Path, specs: int) -> tuple[int, int] | None:
    """The call that held the harness's interpreter past its time limit, as (its function's place in the job, its
    input's index): None unless faulthandler ended the run (it writes the stack first) and the harness had said
    which call was running (see _harness.Watchdog and _harness.Position)."""
    try:
        if not stuck.stat().st_size:
            return None
        number, index = struct.unpack("<qq", at.read_bytes()[:16])
    except (OSError, struct.error):
        return None
    return (number - 1, index) if 0 < number <= specs and index >= 0 else None


def _position(at: Path, specs: int) -> tuple[int, int] | None:
    """Where a harness run was when it ended on its own, as (its function's place in the job, its input's index, or
    -1 while it set that function's calls up); None before it reached the first function."""
    try:
        number, index = struct.unpack("<qq", at.read_bytes()[:16])
    except (OSError, struct.error):
        return None
    return (number - 1, index) if 0 < number <= specs and index >= -1 else None


def _read_out(path: Path) -> dict | None:
    """What a harness run saved, or None when it saved nothing whole."""
    try:
        out = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return out if isinstance(out, dict) else None


def _joined(kept: dict | None, entry: dict) -> dict:
    """What the runs of a function found, one that went on after a call that hung with those before it."""
    if kept is None:
        return entry
    for i, outcome in enumerate(entry["outcomes"]):
        if outcome is not None:
            kept["outcomes"][i] = outcome
    for found in ("nondeterministic", "unsteady", "restless", "varies", "fills", "budget_hit"):
        if entry.get(found):
            kept[found] = kept.get(found) or entry[found]
    return kept


def _after(spec: dict, kept: dict | None, entry: dict | None, over: int) -> dict | None:
    """What is still to run of a function (its spec for the harness) once its call with input number ``over`` ended the run it was in. kept:
    what its runs found so far, and entry: this one. None where every input has an outcome."""
    if kept is None:  # the run saved nothing of it
        return dict(spec, skip=sorted({*(spec.get("skip") or ()), over}))
    outcomes = kept["outcomes"]
    if outcomes[over] is None:  # and not a law's own call, which hung after it (_harness.check_laws)
        outcomes[over] = {"k": "timeout"}
    if all(outcome is not None or i in (spec.get("leave") or ()) for i, outcome in enumerate(outcomes)):
        return None
    left = dict(spec, inputs=kept["inputs"], skip=[i for i, o in enumerate(outcomes) if o and o["k"] == "timeout"],
                ended=[i for i, o in enumerate(outcomes) if o and o["k"] != "timeout"])
    if spec.get("budget"):
        left["budget"] = max(1.0, spec["budget"] - (entry or {}).get("spent", 0.0))
    if spec.get("laws"):  # one whose own calls hung is asked no more
        gone = {law for o in outcomes if o for law, said in (o.get("law") or {}).items() if said == "timeout"}
        left["laws"] = [law for law in kept.get("laws") or () if law not in gone]
    return left


def _untold(entry: dict) -> list[int]:
    """The inputs, by number, on which nothing is known of a function: those its call never ended with, and those left out after them."""
    return [i for i, outcome in enumerate(entry["outcomes"]) if outcome is None or outcome["k"] == "timeout"]


def _not_worth(cur: dict) -> list[int]:
    """The inputs, by number, that the old version isn't called with: what the new one never ended on can't be compared. But for two of
    those with nothing big in them: that the old one ends on those says it is the change that doesn't."""
    left, rows = _untold(cur), cur["inputs"]
    plain = sorted((i for i in left if cur["outcomes"][i] and not _is_big(rows[i])), key=lambda i: simpler.weight(rows[i], rows[0]))
    return [i for i in left if i not in plain[:2]]


def _laws_broken(cur: dict) -> list[str]:
    """The laws that a function broke on an input: of its old version, only whether it kept those says something (_compare_laws)."""
    return [law for law in cur.get("laws") or () if any(_law(o, law) in ("broke", "raised") for o in cur["outcomes"])]


def _is_big(row: list) -> bool:
    """Whether an input gives a call a reason to take long, whatever the code: a number above 10,000, or a text or a list as long."""
    text = json.dumps(row)
    return len(text) > 10_000 or any(abs(float(number)) > 10_000 for number in _A_NUMBER.findall(text))


def _why_it_ended(run: sandbox.Run, limit: float) -> str:
    """Why a harness run ended before it finished, for a note."""
    if run.timed_out:
        return f"it ran past its limit of {limit:.0f} s"
    if run.code is not None and run.code < 0:
        return f"the system ended it (signal {-run.code})"
    last = _last_line(run.output) if run.output.strip() else ""
    return f"it ended with exit code {run.code}" + (f", its last output: {last}" if last else "")


def _failure_line(text: str) -> str:
    """A failed test's message, from pytest's report of it: its first E line (assert 7 == 6), else its last line."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    errors = [line[1:].strip() for line in lines if line.startswith("E ")]
    return (errors[0] if errors else lines[-1] if lines else "it fails")[:300]


def _ended_tests(path: Path) -> dict:
    """The tests of a run stopped before its end, from the line the plugin added as each one ended (LLMPROOF_ENDED):
    {test id: {"outcome", "failure"}}, a test's last line its outcome. A line the stop cut short is left out."""
    tests: dict = {}
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, ValueError):  # ValueError: bytes that aren't UTF-8, which the plugin never writes
        return tests
    for line in lines:
        try:
            test = json.loads(line)
            tests[str(test["test"])] = {"outcome": str(test["outcome"]), "failure": str(test.get("failure") or ""),
                                        **({"away": str(test["away"])} if "away" in test else {}),
                                        **({"hidden": [str(name) for name in test["hidden"]]} if "hidden" in test else {})}
        except (ValueError, KeyError, TypeError):
            continue
    return tests


def _why_pytest_stopped(output: str) -> str:
    """The line that says why a pytest run failed to start. Its last line is often noise from the
    interpreter shutting down, so pytest's own summary of the first error comes first."""
    lines = [line.strip() for line in (output or "").splitlines()]
    for prefix in ("pytest: error:", "ERROR: file", "ERROR ", "E   "):
        found = [line for line in lines if line.startswith(prefix)]
        if found:
            return (found[-1][1:].strip() if prefix == "E   " else found[0])[:200]
    return _last_line(output)


_FRAME = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+)|^(?P<file2>[^\s:"]+\.py):(?P<line2>\d+): in ', re.M)


def _frames(text: str, root: Path) -> list[tuple[Path, int]]:
    """The frames of a traceback (Python's or pytest's), outermost first."""
    frames = []
    for match in _FRAME.finditer(text or ""):
        name = match.group("file") or match.group("file2")
        path = Path(name) if Path(name).is_absolute() else root / name
        frames.append((path, int(match.group("line") or match.group("line2"))))
    return frames


def _frame(text: str, root: Path) -> tuple[str, int] | None:
    """Where a traceback was raised: its innermost frame in the project, if any."""
    ours = [(path, line) for path, line in _frames(text, root) if oc.in_project(str(path), root)]
    if not ours:
        return None
    path, line = ours[-1]
    return path.resolve().relative_to(root.resolve()).as_posix(), line


def _defined_names(source: str) -> set[str]:
    """Names a module defines or imports at its top level: what `from it import name` can find."""
    names = set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return names


def _raised_at(text: str, root: Path) -> str:
    where = _frame(text, root)
    return f" (raised at {where[0]}:{where[1]})" if where else ""


# TypeError messages about the arguments a call was given, rather than about what the code did with them.
_ARGUMENT_ERROR = re.compile(r"missing \d+ required (?:positional|keyword-only) argument|unexpected keyword argument|"
                             r"takes \d+ positional arguments? but|got multiple values for argument|"
                             r"takes no (?:keyword )?arguments")


def _describe_pair(a: dict | None, b: dict | None, params: list | None = None) -> tuple[str, str]:
    """Two outcomes as text. Long values that start alike are shown from near where they differ. Where both say the
    same (it raised the same error), what differs in its arguments is said too: how often it called a callback it
    was handed, or how it left a list. ``params`` names them. Where they asked for different programs, that is said, and
    nothing else where the rest came of what one of these would have said."""
    if a and b and a.get("k") == b.get("k") == "ok":
        text_a, text_b = apart.said(a["r"], b["r"])
        before, now = oc.describe(a, lambda _r: text_a), oc.describe(b, lambda _r: text_b)
    else:
        before, now = (oc.describe(a, render.text) if a else "", oc.describe(b, render.text) if b else "")
    if not (a and b):
        return before, now
    if a.get("k") == b.get("k") == "raise" and a["x"] == b["x"] and not oc.same_error(a, b):
        before, now = map(", with ".join, zip((before, now), apart.where(apart.places(a["e"], b["e"]))))
    if before == now:
        before, now = map("".join, zip((before, now), _left(a, b, params)))
    if before == now or a.get("k") != b.get("k"):
        shown = render.contrast({"v": _output(a) or ""}, {"v": _output(b) or ""})
        before, now = _with_output(before, a, b, shown[0]), _with_output(now, b, a, shown[1])
    if before == now and oc.files_apart(a, b):
        before, now = _with_files(before, now, a, b)
    if not _asks(a, b):
        return before, now
    ran = oc.ran(a, b), oc.ran(b, a)
    return ran if before == now or oc.rests(a) or oc.rests(b) else (f"{before}, and {ran[0]}", f"{now}, and {ran[1]}")


def _first_program(outcome: dict) -> str:
    """The first command a call asked for."""
    return (oc.told(outcome) or oc.looked(outcome) or [""])[0]


def _runs_programs(c: _Candidate) -> bool:
    """Whether the call a finding shows asks for a program, or for one that runs, in either version: its test is to start none, and
    to reach none."""
    return any(oc.told(o) for o in (c.expect, c.other) if o) or "programs" in (c.extra.get("fault") or {}) or bool(_beyond(c))


def _beyond(c: _Candidate) -> list:
    """What of your machine the call a finding shows asks for, in either version, as [kind, name] pairs: nothing lets it get there."""
    asked = [key for o in (c.expect, c.other) if o for key in (*(o.get("asked") or ()), *(o.get("lacks") or ()))]
    return [list(key) for key in dict.fromkeys((kind, name) for kind, name, *_ in asked) if key[0] in lacks.BEYOND]


def _keeps(expect: dict, other: dict) -> bool:
    """Whether a test to keep may pin what this call of your code did, against what the other did: nothing of it comes of something
    this machine lacks, nor of what a program said of your project as it is today. Of a call that rests on what a program would
    have said, the programs it asked for, where the two differ in that."""
    lacking = {kind for kind, *_ in expect.get("lacks") or ()}
    return not (expect.get("unsaid") or oc.looked(expect)) and (not lacking or lacking == {oc.ANSWER} and bool(_asks(expect, other)))


def _with_files(before: str, now: str, a: dict, b: dict) -> tuple[str, str]:
    """Two outcomes in words, with what each left in the first file that differs: "wrote '1,2\\n' to out.csv"."""
    name = oc.files_apart(a, b)[0]
    then, held = (a.get("files") or {}).get(name), (b.get("files") or {}).get(name)
    texts = render.contrast({"v": then[1] if then and then[0] == "text" else ""}, {"v": held[1] if held and held[0] == "text" else ""})
    stood = name in (*(a.get("stood") or ()), *(b.get("stood") or ()))
    said = []
    for whole, outcome, mine, text in ((before, a, then, texts[0]), (now, b, held, texts[1])):
        kind = mine[0] if mine else ""
        did = {"text": f"wrote {text} to {name}", "gone": f"removed {name}", "folder": f"made the folder {name}",
               "link": f"made {name} a link to {mine[-1] if mine else ''}",
               "": f"left {name} alone" if stood else f"wrote nothing to {name}"}.get(kind, f"wrote {name}")
        plain = outcome["k"] == "ok" and outcome["r"] == {"v": None}
        said.append(did if plain else f"{whole}, and {did}" if outcome["k"] == "ok" else f"{whole}, after it {did}")
    return said[0], said[1]


def _with_output(said: str, outcome: dict, other: dict, printed: str) -> str:
    """An outcome in words, ``said``, with what the call printed where that is what it did, or where the other call printed something
    else: "printed 'Total: 3.50\\n'", "returned 0 and printed nothing"."""
    otherwise = not oc.same_printed(_output(outcome), _output(other)) and outcome["k"] == other["k"]
    printed = printed if _output(outcome) else "nothing"
    if outcome["k"] == "ok" and outcome["r"] == {"v": None} and (_output(outcome) or otherwise):
        return f"printed {printed}"
    return said if not otherwise else f"{said} and printed {printed}" if outcome["k"] == "ok" else f"{said}, after printing {printed}"


def _left(a: dict, b: dict, params: list | None) -> tuple[str, str]:
    """What each of two outcomes left in the arguments where the other left them otherwise: " after calling load 3 times"."""
    mine, theirs = a.get("m") or {}, b.get("m") or {}
    said = ["", ""]
    for key in sorted(set(mine) | set(theirs), key=int):
        name = params[int(key)]["name"] if params and int(key) < len(params) else f"argument {int(key) + 1}"
        was, now = mine.get(key), theirs.get(key)
        if was is None or now is None:  # only one of them says how it left this one
            became = tuple(f" and left {name} as {render.text(state)}" if state else "" for state in (was, now))
        elif oc.same_value(was, now):
            continue
        else:
            became = tuple(f" and left {text}" for text in apart.where(apart.places(was, now), name))
        for at, (state, other) in enumerate(((was, now), (now, was))):
            if state is None:
                continue
            if other is not None and told_mod.holds(state):
                said[at] += _said_to(name, state, other) or became[at]
            elif "calls" in state:
                count = state["calls"][0]
                said[at] += f" after calling {name} " + ("once" if count == 1 else "twice" if count == 2 else plural(count, "time"))
            else:
                said[at] += became[at]
    return said[0], said[1]


def _method(path: str, params: list) -> str:
    """A method that got calls, "1.cursor.return_value.execute" by its argument's place (told.calls_in), as the code calls it."""
    at, _, called = path.partition(".")
    return f"{params[int(at)]['name']}.{called}".replace(".return_value", "()").replace(".enter_result", "")


def _said_to(name: str, state: dict, other: dict) -> str:
    """What an argument was told that the other version didn't tell it: " after calling mailer.send('a', subject='Hello b')", or
    " without calling db.commit". At most two such calls; "" where it was told the same."""
    theirs, said = dict(told_mod.calls_in(other, name)), []
    for path, calls in told_mod.calls_in(told_mod.differing(state, other, oc.same_value), name):
        called, others = path.replace(".return_value", "()").replace(".enter_result", ""), theirs.get(path) or [0, []]
        if calls[1] is None:  # the same, but for how many of them were awaited, or for what it gives, which was told something else
            count = told_mod.awaited(calls)
            if count is not None:
                said.append(f" after awaiting {called} {'once' if count == 1 else 'twice' if count == 2 else plural(count, 'time')}" if count else
                            f" without awaiting {called}")
            continue
        only, instead = ([x for x in one if not any(told_mod.same_call(*pair, oc.same_value) for pair in ((x, y) for y in two))]
                         for one, two in ((calls[1], others[1]), (others[1], calls[1])))
        times = "once" if calls[0] == 1 else "twice" if calls[0] == 2 else plural(calls[0], "time")
        said.append(f" without calling {called}" if not calls[0] else f" after calling {render.told_as(called, only[0], (instead or [None])[0])}" if only else
                    f" after calling {called} {times}")
    return " and".join(said[:2])


def _scalars(recipe):
    """The plain values (text and numbers) an input is made of, however deep they sit."""
    if isinstance(recipe, list):
        for item in recipe:
            yield from _scalars(item)
    elif isinstance(recipe, dict):
        if len(recipe) == 1 and "v" in recipe:
            val = recipe["v"]
            if isinstance(val, (str, int, float)) and not isinstance(val, bool):
                yield val
        else:
            for val in recipe.values():
                yield from _scalars(val)


def _has_dict(recipe) -> bool:
    if isinstance(recipe, list):
        return any(_has_dict(item) for item in recipe)
    if isinstance(recipe, dict):
        return (len(recipe) == 1 and "d" in recipe) or any(_has_dict(val) for val in recipe.values())
    return False


class _Clock:
    """Where the time went: seconds per phase, for the report. A phase inside another counts only
    towards itself, so the phases never add up to more than the run."""

    def __init__(self, phases: dict):
        self.phases = phases
        self.open: list = []  # [name, since] for each phase entered and not yet left, innermost last

    def _spend(self, name: str, since: float, now: float) -> None:
        self.phases[name] = self.phases.get(name, 0.0) + now - since

    @contextlib.contextmanager
    def __call__(self, name: str):
        now = time.monotonic()
        if self.open:
            outer, since = self.open[-1]
            self._spend(outer, since, now)
        self.open.append([name, now])
        try:
            yield
        finally:
            now = time.monotonic()
            inner, since = self.open.pop()
            self._spend(inner, since, now)
            if self.open:
                self.open[-1][1] = now


PHASES = ("setup", "inputs", "sequences", "faults", "making bugs", "baseline", "related tests", "new tests", "replay", "planted bugs", "shrinking", "checks", "task checks",
          "task examples", "javascript", "go", "cleanup")
OLD = "<the old version>"  # what a replay of the old code has in the place of a planted bug's file
# Decorators that make a method run without its name being written where it is used.
_IMPLICIT = {"property", "cached_property", "setter", "getter", "deleter"}
# Method names of the built-in types: a call that writes one (get, join, update) may be a dict's or a string's.
_BUILTIN_METHODS = frozenset(name for kind in (dict, list, str, bytes, set, frozenset, tuple, int, float)
                             for name in dir(kind) if not name.startswith("_"))
_DEF_NAME = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(\w+)", re.M)
_MAX_SCANNED = 20000  # Python files read to find the functions an intent names, at most
_MOST_ADDED = 30  # new files with no function in them, each loaded in a process of its own, at most


def _called_as(qualname: str) -> str | None:
    """The name a call to this function writes: its own, or its class's for __init__ and __new__. None when
    calls don't write it (other dunder methods), or when it is also a built-in type's method name."""
    cls, _, name = qualname.rpartition(".")
    if name in ("__init__", "__new__"):
        name = cls.rpartition(".")[2]
    return None if not name or name.startswith("__") or name in _BUILTIN_METHODS else name


_UNDERSCORED = re.compile(r"(?<![\w])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?!\w)")  # rst_prolog, combine_attrs


def _words_pattern(words: set[str]):
    """A pattern that finds any of these words whole, or None for none."""
    return re.compile(r"(?<!\w)(?:{0})(?!\w)".format("|".join(re.escape(w) for w in sorted(words)))) if words else None


def _named_in_tests(t: Target) -> tuple[set[str], set[str]]:
    """The names a test that uses t is likely to write: its own name (not a dunder, at least 4 letters), and its
    class's, for a method."""
    cls, _, name = t.qualname.rpartition(".")
    own = {name} if not (name.startswith("__") and name.endswith("__")) and len(name.strip("_")) >= 4 else set()
    return own, ({cls.rsplit(".", 1)[-1]} if cls else set())


# verbs any function's name could start with: left out of the words a test's name shares with it (_test_name_words)
_GENERIC_VERBS = frozenset("get set make build create do run handle process compute calc calculate eval evaluate init "
                           "new add apply check is has to from as update convert format render load save read write "
                           "find validate".split())
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")  # where getFooBar's words meet
_TEST_NAMES = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test\w*)", re.M)  # the tests a test file defines


def _test_name_words(t) -> set[str]:
    """The words a test's name is likely to share with t, as test names write them (glossary_term, in
    test_gettext_glossary_terms, for make_glossary_term): its own name less the verbs any function could start with,
    when two words are left or one of 8 letters or more; and its module's name, when it has two words or more. One
    word such as dataset or numbers names half the tests of xarray or sympy."""
    found = set()
    name = t.qualname.rsplit(".", 1)[-1]
    if not (name.startswith("__") and name.endswith("__")):
        words = [w for w in _CAMEL.sub("_", name).lower().split("_") if w]
        while len(words) > 1 and words[0] in _GENERIC_VERBS:
            words.pop(0)
        if len(words) >= 2 or (words and len(words[0]) >= 8):
            found.add("_".join(words))
    module = [w for w in (t.module or "").rsplit(".", 1)[-1].lower().split("_") if w]
    if len(module) >= 2:
        found.add("_".join(module))
    return found


def _public_callers(text: str, helpers: set[str]) -> set[str]:
    """The public functions and methods in a file's source that call one of these private functions by name, or call
    a private one that does: the names a test writes to reach a helper it never names (Dataset.stack, for
    Dataset._stack_once). Each at least 4 letters long, as _named_in_tests asks of a function's own name."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    calls: dict[str, set[str]] = {}  # each function's name: the names it calls
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            called = calls.setdefault(node.name, set())
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call):
                    func = inner.func
                    called.add(func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name)
                               else "")
    found: set[str] = set()
    wanted, seen = set(helpers), set(helpers)
    for _ in range(2):  # a helper's callers, and the callers of a private one among them
        callers = {name for name, called in calls.items() if called & wanted}
        found |= {name for name in callers if not name.startswith("_") and len(name) >= 4}
        wanted = {name for name in callers if name.startswith("_") and name not in seen}
        seen |= wanted
    return found


_WALKS = re.compile(r"\b(?:walk|r?glob|iglob|scandir|listdir)\(")  # a test that goes through folders
_PY_NAMES = re.compile(r"""['"][^'"\n]*\.py['"]""")  # "*.py"
_READS = re.compile(r"\bopen\(|\.read_text\(|\.read_bytes\(|\btokenize\.|\bast\.parse\(")  # and reads what it finds
_MAX_READERS = 2  # of your other test files, those that read your files run first: at most these many


def _reads_sources(text: str) -> bool:
    """Whether a test file's code reads your Python files: it goes through folders, names Python files ("*.py") and
    opens or parses files. Such a test (sympy's test_code_quality.py, which fails on a file that ends with a blank
    line) reads the changed files whatever they hold, and imports or names nothing changed."""
    return bool(_WALKS.search(text) and _PY_NAMES.search(text) and _READS.search(text))


def _paths_in(text: str) -> set[str]:
    """The file paths a failure's text writes, each made plain: / for \\, and no folder.. in it
    (/testbed/sympy/utilities/tests/../../printing/latex.py is /testbed/sympy/printing/latex.py)."""
    found = set()
    for token in re.findall(r"[\w.~/-]+", text.replace("\\", "/")):
        token = token.rstrip(".")
        if "/" in token or token.endswith((".py", ".pyi")):
            found.add(posixpath.normpath(token))
    return found


# llmproof's own network block, as a failure tells it
_BLOCKED = re.compile(r"llmproof blocked a network (?:connection to|lookup of) ([^\s'\")\]}]+)|network blocked by llmproof")


def _reached_for(host: str) -> str:
    """What code that reached for another machine did, for a note: with the machine, when it named one."""
    return f"reached for {host + ', ' if host else ''}another machine, which llmproof doesn't let your code reach"


def _otherwise(host: str | None, asks: bool = False) -> str:
    """What both versions do on an input when nothing is made to fail there: behave the same, or, when the input
    reached for another machine (host, "" when it named none), nothing llmproof can compare. asks: what they do rests on what
    a program would have said."""
    if asks:
        return "with nothing failing, both versions ask for the same programs on this input"
    if host is None:
        return "with nothing failing, both versions behave the same on this input"
    return (f"with nothing failing, both versions reach for {host + ', ' if host else ''}another machine, which llmproof "
            "doesn't let your code reach")


def _named(outcomes: list[dict]) -> str:
    """The first machine these outcomes, each left out for reaching for one (_harness.Away), name; "" when none does."""
    return next((str(o["away"]) for o in outcomes if o["away"]), "")


def _away(test: dict) -> str | None:
    """The machine a test of yours reached for ("" when it named none), or None when it stayed on this one: from the
    plugin's record, or from its failure, as a fixture that reached out once fails every test that uses it."""
    if isinstance(test.get("away"), str):
        return test["away"]
    said = _BLOCKED.search(str(test.get("failure") or ""))
    return (said.group(1) or "") if said else None


def _unproven(nodeid: str, now: list[dict], before: list[dict], where: str = OLD_CODE) -> str:
    """Why a failing test of yours is no proof that the change broke it, from its fresh runs on your code (now), in
    each of which it must fail, and on the old code (before, run where says), in each of which it must pass: "" when
    it is proof."""
    for run in now:
        outcome = run.get(nodeid, {}).get("outcome")
        if outcome != "failed":
            return NO_RESULT if outcome is None else f"{outcome} on your code in a fresh run"
        host = _away(run[nodeid])
        if host is not None:
            return AWAY + _reached_for(host)
    for run in before:
        outcome = run.get(nodeid, {}).get("outcome")
        if outcome != "passed":
            return NO_RESULT if outcome is None else f"fails {where} too" if outcome == "failed" else f"{outcome} {where}"
    return ""


# Reasons that the old code, run where your files are, can give for a test that a changed file, or the change's code in a
# process of its own, breaks: the copies tell (_in_copies)
_FILES_MAY_TELL = (FAILS_ON_OLD, NAMES_NO_CHANGE, NO_OLD_CODE)
_IN_THE_COPY = "a copy of the old commit loads it, and with this change alone laid over it can't"
_MAX_ASIDES = 8  # changed files laid over the copy one at a time, to say which of them breaks a test


def _others(files: list[str]) -> list[str]:
    """The test files the same line stops, besides the first, as a finding's fact names them."""
    return [f"{plural(len(files) - 1, 'more test file')}: {', '.join(files[1:4])}{', ...' if len(files) > 4 else ''}"] \
        if len(files) > 1 else []


def _is_file(nodeid: str) -> bool:
    """Whether this names a test file, or a folder of them, and not a test in one."""
    return "::" not in nodeid


def _quoted(nodeid: str) -> str:
    """A test as a command line takes it."""
    return f'"{nodeid}"' if re.search(r"[\s\[\]]", nodeid) else nodeid


def _loading_error(failure: str) -> str:
    """Why pytest couldn't load a test file, from its report: the exception, its last E line."""
    lines = [line.strip() for line in (failure or "").splitlines() if line.strip()]
    errors = [line[1:].strip() for line in lines if line.startswith("E ")]
    return (errors[-1] if errors else lines[-1] if lines else "it can't be loaded")[:300]


def _subject(rel: str) -> str:
    """What a file's name says it is about, for matching a test file to the module it tests: dataset, for
    test_dataset.py, dataset_test.py, dataset.py and _dataset.py alike."""
    stem = PurePosixPath(rel).stem
    if is_test_file(rel):
        stem = stem[5:] if stem.startswith("test_") else stem[:-5] if stem.endswith("_test") else stem
    return stem.strip("_")


def _nearness(rel: str, homes: list[str]) -> int:
    """2 for a test file in a changed file's folder or below it; 1 for one in a tests folder of a folder above it
    (xarray/tests for xarray/core); 0 for any other."""
    folder = str(PurePosixPath(rel).parent)
    best = 0
    for home in homes:
        if home in ("", ".") or folder == home or folder.startswith(home + "/"):
            return 2
        parts = home.split("/")
        for depth in range(len(parts)):
            above = "/".join(parts[:depth])
            for name in ("tests", "test", "testing"):
                place = f"{above}/{name}" if above else name
                if folder == place or folder.startswith(place + "/"):
                    best = 1
    return best


def _calls_by_name(func: ast.expr, name: str, owner: str) -> bool:
    """Whether a call's function is written as this name: a function's or a class's bare or after a dot, a method's
    after a dot only."""
    if isinstance(func, ast.Attribute):
        return func.attr == name
    return not owner and isinstance(func, ast.Name) and func.id == name


def _wanted(qualname: str) -> tuple[str, str, bool] | None:
    """How a call to this function is written, for _writes_a_call: the name it writes, the class the function is
    in ("" for none), and whether it makes that class (__init__, __new__). None when calls don't write its name."""
    name = _called_as(qualname)
    if name is None:
        return None
    owner, _, own = qualname.rpartition(".")
    return name, owner, own in ("__init__", "__new__")


def _runs_unnamed(qualname: str, fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether a function runs without its name being written: a dunder method, or a property."""
    name = qualname.rsplit(".", 1)[-1]
    return (name.startswith("__") and name.endswith("__")) or any(
        (d.attr if isinstance(d, ast.Attribute) else getattr(d, "id", "")) in _IMPLICIT for d in fn.decorator_list)


# Statements whose header runs apart from their body: a call that runs the header reports one of its lines
_HEADED = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.FunctionDef, ast.AsyncFunctionDef,
           ast.ClassDef, ast.ExceptHandler)


_NOT_IMPORTED = (("builtins", "ImportError"), ("builtins", "ModuleNotFoundError"))


def _failed_import(outcome: dict | None, root: Path) -> bool:
    """Whether a call failed on an import a line of your project's makes."""
    if not outcome or outcome["k"] != "raise" or tuple(outcome["x"]) not in _NOT_IMPORTED or not outcome.get("at"):
        return False
    return oc.in_project(outcome["at"][0], root)


def _signed(t: Target, now: dict | None) -> bool:
    """Whether what a caller the change forgot does now can be put down to what it uses: always, where the source alone
    says that it broke, and otherwise where the failure says so (Target.sign)."""
    return not t.sign or ((now or {}).get("k") == "raise" and t.sign in ((now or {}).get("msg") or ""))


def _regions(fn: ast.FunctionDef | ast.AsyncFunctionDef, changed: set[int]) -> dict[int, tuple[int, int]]:
    """{changed line: (first, last)}, the lines of the innermost statement that holds it, one of which a call that
    runs it reports: a statement's every line, or a header's (an if's test, a for's, a with's, an except's), not
    its body's. A line no call reports has none: the signature and decorators (they run when the function is
    defined), the docstring, `try:`, `else:` and `finally:`, a blank line or a comment."""
    first = fn.body[0]
    docstring = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str)
    spans = []
    for node in ast.walk(fn):
        if node is fn or (docstring and node is first) or not isinstance(node, (ast.stmt, ast.ExceptHandler)):
            continue
        if type(node).__name__ in ("Try", "TryStar"):
            continue  # `try:` runs nothing of its own; what it holds are statements of their own
        end = node.end_lineno or node.lineno
        body = getattr(node, "body", None)
        if isinstance(node, _HEADED) and body:
            end = max(node.lineno, body[0].lineno - 1)
        spans.append((node.lineno, end))
    found = {}
    for line in changed:
        holding = [span for span in spans if span[0] <= line <= span[1]] if line >= first.lineno else []
        if holding:
            found[line] = max(holding)  # the innermost starts last
    return found


_CLASS_DEF = re.compile(r"^[ \t]*class[ \t]+(\w+)[ \t]*(?:\(([^)]*)\))?[ \t]*:", re.M)


def _class_bases(text: str) -> dict[str, set[str]]:
    """{class: the names of the classes it inherits from} for the classes a file defines, read from its text: a
    base written module.Name counts as Name, and a keyword (metaclass=...) is no base."""
    found: dict[str, set[str]] = {}
    for name, bases in _CLASS_DEF.findall(text):
        found.setdefault(name, set()).update(word.rpartition(".")[2] for piece in bases.split(",") if "=" not in piece
                                             for word in re.findall(r"[A-Za-z_][\w.]*", piece))
    return found


def _lineage(cls: str, bases: dict) -> set[str]:
    """cls and every class it inherits from, by the project's class names."""
    seen: set[str] = set()
    todo = [cls]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(bases.get(name, ()))
    return seen


def _dispatch(cls: str, bases: dict) -> set[str]:
    """The classes whose methods a call through self or cls, in a method of cls, can run: those that cls or a
    subclass of it inherits from. A mixin's self.x can run the x of a class beside it, in a subclass of both."""
    below, grew = {cls}, True
    while grew:
        grew = False
        for name, parents in bases.items():
            if name not in below and parents & below:
                below.add(name)
                grew = True
    return set().union(*(_lineage(name, bases) for name in below))


# Scopes of their own: what they bind is theirs, not the function's around them.
_OWN_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp,
               ast.DictComp, ast.GeneratorExp)


def _own_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The names a function binds for itself: its parameters, what it assigns (a nested scope's names aside, but
    a nested function's own name), and what it catches, but those it declares global or nonlocal. Such a name holds
    a value of the function's own, never another function it calls: sympy's rank keeps a list in zeros."""
    a = fn.args
    names = {p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if p}
    declared: set[str] = set()
    todo: list[ast.AST] = list(fn.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared.update(node.names)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        if isinstance(node, _OWN_SCOPES):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            continue
        todo.extend(ast.iter_child_nodes(node))
    return names - declared


def _calls_written(tree: ast.Module, classes: set[str]) -> dict:
    """{qualname: (its class, {name: how the function writes it})} for a module's functions, for the rule that a
    change a named function calls is asked for. How: "self" (through the method's own self or cls), ("class", C)
    (through C, a class of the project), "attribute" (through anything else: a module, a variable, a call), or
    "name" (a bare name the function doesn't bind itself). None for a function that runs without its name."""
    found: dict = {}
    for qualname, fn in mutate.functions_in(tree):
        if _runs_unnamed(qualname, fn):
            found[qualname] = None
            continue
        cls = qualname.rpartition(".")[0]
        static = any(getattr(d, "id", "") == "staticmethod" for d in fn.decorator_list)
        params = [*fn.args.posonlyargs, *fn.args.args]
        own = params[0].arg if cls and params and not static else None
        bound = _own_names(fn)
        written: dict[str, set] = {}
        # its body: what its decorators and defaults call runs where it is defined, not when it is called
        for node in (node for statement in fn.body for node in ast.walk(statement)):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                value = node.value
                how: str | tuple = "attribute"
                if isinstance(value, ast.Name) and value.id == own:
                    how = "self"
                elif isinstance(value, ast.Name) and value.id in classes and value.id not in bound:
                    how = ("class", value.id)
                written.setdefault(node.attr, set()).add(how)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in bound:
                written.setdefault(node.id, set()).add("name")
        found[qualname] = (cls, written)
    return found


def _writes_a_call(written: tuple, wanted: set, dispatch: Callable[[str], set], lineage: Callable[[str], set]) -> bool:
    """Whether a function, as _calls_written read it, calls one of the wanted functions (_wanted). A function, or
    a class it makes, by its name; a method only as x.name: through self or cls only from a class that can run it
    (dispatch), through a class of the project only from one that inherits it (lineage), through anything else by
    its name alone."""
    cls, how = written
    for name, owner, makes in wanted:
        kinds = how.get(name)
        if not kinds:
            continue
        if makes or not owner:
            if kinds & {"name", "attribute"}:
                return True
        elif "attribute" in kinds or ("self" in kinds and owner in dispatch(cls)) or any(
                isinstance(kind, tuple) and owner in lineage(kind[1]) for kind in kinds):
            return True
    return False


def _settle(stats: Stats) -> None:
    """Round the phases into the order they run, and name what they leave out of the total (the steps
    between them)."""
    other = stats.seconds - sum(stats.phases.values())
    order = sorted(stats.phases, key=lambda name: PHASES.index(name) if name in PHASES else len(PHASES))
    stats.phases = {name: round(stats.phases[name], 1) for name in order if round(stats.phases[name], 1) > 0}
    if round(other, 1) > 0:
        stats.phases["other"] = round(other, 1)


def state_hash(root: Path, changes, removed=(), asides=()) -> str:
    """Everything a result depends on in your files, besides the base: every changed file, one your code reads too
    (asides, beside.py), every file the change removed, every test module, conftest.py files and the test configuration.
    Change any of them and it changes."""
    digest = hashlib.sha256(__version__.encode())
    files = {c.path for c in changes} | set(removed) | {t.rel for t in asides}
    files |= set(seeds_mod.test_files(root, "conftest.py"))
    files |= {"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"}
    for rel in sorted(files):
        digest.update(rel.encode())
        try:
            digest.update(hashlib.sha256((root / rel).read_bytes()).digest())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()


def _store(root: Path, options: Options, result: Result) -> Path | None:
    """Where sessions and remembered findings live, or None (with a note) when it can't be trusted."""
    if gitdiff.tracked(root, options.out):
        # Like the planted-bug cache: a session a commit controls could list findings no run made.
        result.notes.append(f"git tracks files in {options.out}/, so llmproof did not pick up a session or earlier "
                            "findings from there (remove them with git rm -r --cached)")
        return None
    return root / options.out / "session.sqlite"


def _replays(store: Path | None, targets: list) -> dict:
    """{function: inputs that broke it on earlier runs}: a run tries these first, so a bug found once is
    found again however the other inputs change (Hypothesis keeps its failures the same way)."""
    if store is None:
        return {}
    names = {t.name for t in targets}
    try:
        remembered = session_mod.past(store)
    except (sqlite3.Error, ValueError):
        return {}
    found: dict[str, list] = {}
    for entry in remembered:
        row = entry["finding"].get("row")
        if entry["function"] in names and isinstance(row, list) and row not in found.get(entry["function"], []):
            found.setdefault(entry["function"], []).append(row)
    return found


def _open_session(root: Path, path: Path, base, changes, removed: list, asides: list, options: Options, result: Result):
    """The session for this exact state of your code, or None (with a note) when it can't be used."""
    key = session_mod.key(__version__, base.sha, state_hash(root, changes, removed, asides), options)
    for _ in range(2):
        try:
            session = session_mod.Session(path, key, fresh=options.fresh)  # fresh: past findings stay
            for entry in session.done.values():
                for f in entry["findings"]:
                    Finding(**f)  # written by another build of llmproof if this fails
            return session
        except (sqlite3.Error, TypeError, ValueError, KeyError):
            path.unlink(missing_ok=True)  # unreadable: start a new one
        except OSError as exc:
            result.notes.append(f"could not open the session in {options.out}/, so this run starts over: {exc}")
            return None
    return None


def _count(targets: list[Target], word: str = "changed ") -> str:
    callers, functions = sum(1 for t in targets if t.uses), sum(1 for t in targets if t.qualname and not t.uses)
    files = sum(1 for t in targets if t.reason == BESIDE)
    return count_changed(functions, len(targets) - functions - callers - files, callers, files, word)


def _add_stats(stats: Stats, earlier: dict) -> None:
    for name, value in earlier.items():
        if name == "phases" and isinstance(value, dict):
            for phase, seconds in value.items():
                stats.phases[phase] = round(stats.phases.get(phase, 0.0) + seconds, 1)
        elif isinstance(value, (int, float)) and hasattr(stats, name):
            setattr(stats, name, round(getattr(stats, name) + value, 1) if name == "seconds" else getattr(stats, name) + value)


def _resume(session, earlier: list, completed: list, root: Path, options: Options, targets: list,
            result: Result) -> None:
    """Remember what this run checked, then add what earlier runs of the session found."""
    names = {t.name for t in targets}
    # a module that no longer imports is no target of its own when functions in it are, or when it was never changed
    loose = [f for f in result.findings if f.function not in names and f.file.endswith(".py")]
    try:
        session.record(completed, result.findings, result.intended, result.stats, loose)
    except sqlite3.Error as exc:
        result.notes.append(f"could not save this run in the session: {exc}")
    if not earlier:
        return
    found = [Finding(**f) for t in earlier for f in session.done[t.name]["findings"]]
    for f in found:
        f.facts = [tuple(fact) for fact in f.facts]
    _restore_tests(root, options, targets, found)
    result.findings = found + result.findings
    result.intended = [i for t in earlier for i in session.done[t.name]["intended"]] + result.intended
    for stats in session.runs:
        _add_stats(result.stats, stats)
    order = PHASES + ("other",)  # the earlier runs' phases, back in the order they run
    result.stats.phases = {name: result.stats.phases[name] for name in sorted(
        result.stats.phases, key=lambda name: order.index(name) if name in order else len(order))}
    result.notes.append(f"picked up this check where {plural(len(session.runs), 'earlier run')} stopped "
                        f"({options.out}/session.sqlite): {_count(earlier, '')} checked there, "
                        f"{plural(len(found), 'finding')} from them listed again; --fresh starts over")


def _restore_tests(root: Path, options: Options, targets: list, findings: list) -> None:
    """Write earlier runs' test files back, since each run clears the folder before writing its own."""
    folder = root / options.out / "findings"
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "conftest.py").exists():
        sandbox.write_own(folder / "conftest.py",
                          render.conftest(os.path.relpath(root, folder), sorted({t.import_root for t in targets})))
    for f in findings:
        path = root / f.test_file
        if path.resolve().parent != folder.resolve() or path.suffix != ".py" or not f.test_source:
            continue  # only test files, and only into the findings folder
        n = 2
        while path.exists() and path.read_text(encoding="utf-8", errors="replace") != f.test_source:
            path = folder / f"{Path(f.test_file).stem}_{n}.py"  # this run wrote one of the same name
            n += 1
        sandbox.write_own(path, f.test_source)
        if render.asks(f.test_source):
            sandbox.write_own(folder / render.PROGRAMS, render.programs())
        f.test_file = path.relative_to(root).as_posix()
        f.command = f"python -m pytest {f.test_file}"


def _split_tests(tests: list, seconds: dict, parts: int) -> list[list]:
    """``tests`` (in the order to try them) in up to ``parts`` groups of about the same running time."""
    parts = max(1, min(parts, len(tests)))
    groups: list[list] = [[] for _ in range(parts)]
    totals = [0.0] * parts
    for nodeid in tests:
        i = totals.index(min(totals))
        groups[i].append(nodeid)
        totals[i] += seconds.get(nodeid, 1.0)
    return [g for g in groups if g]


def _file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "-"


def _invented_key(outcome: dict, row: list) -> bool:
    """A KeyError for a key the input's dicts lack. llmproof made those dicts up, and a hint like
    ``list[dict]`` doesn't say which keys the function needs, so the input may be the wrong one."""
    return (tuple(outcome.get("x") or ()) == ("builtins", "KeyError") and _has_dict(row)
            and (outcome.get("msg") or "") not in {repr(v) for v in _scalars(row)})


_NO_ATTRIBUTE = re.compile(r"'(\w+)' object has no attribute '\w+'")


def _empty_objects(recipe, made: dict) -> set:
    """The class names of the objects an input builds with no arguments at all, and not because each is at its default (``made``: the
    classes that have some, _harness.left_out)."""
    found = set()
    if isinstance(recipe, list):
        for item in recipe:
            found |= _empty_objects(item, made)
    elif isinstance(recipe, dict):
        if len(recipe) == 1 and "new" in recipe and isinstance(recipe["new"], list) and not recipe["new"][2] \
                and ":".join(map(str, recipe["new"][:2])) not in made:
            found.add(str(recipe["new"][1]).rsplit(".", 1)[-1])
        for value in recipe.values():
            found |= _empty_objects(value, made)
    return found


def _invented_attribute(outcome: dict, row: list, made: dict) -> bool:
    """An AttributeError on an object llmproof built empty, such as argparse.Namespace(): its constructor
    takes anything, so nothing says which attributes the function reads. Found on a real repository,
    where command handlers "crashed" on Namespace(), which argparse never passes them."""
    if tuple(outcome.get("x") or ()) != ("builtins", "AttributeError"):
        return False
    match = _NO_ATTRIBUTE.search(outcome.get("msg") or "")
    return match is not None and match.group(1) in _empty_objects(row, made)


_ON_NONE = re.compile(r"'NoneType' object has no attribute '(\w+)'")
_TEST_DEF = re.compile(r"^\s*(?:async\s+)?def test", re.M)  # roughly how many tests a file holds
FAULT_INPUTS = 8  # inputs each failure is tried on, the simplest on which both versions agree
FAULT_MESSAGE = "made to fail by llmproof"  # what the calls that fail raise with
_CANT = ("PermissionError", [FAULT_MESSAGE])
_JSON = ("json.JSONDecodeError", [FAULT_MESSAGE, "", 0])
# Calls that fail in ordinary use, by what goes wrong. A rewrite often swaps one for another of the same kind, so they fail
# together: {what goes wrong: {the call, by its full name, or ".mkdir" for a method of any object's: (what unittest.mock.patch
# names, the exception the real call raises, its arguments)}}. A missing file or folder needs none, nor does a program that fails
# or isn't installed (_compare_faults).
FAULTS: dict[str, dict[str, tuple[str, str, list]]] = {
    "the JSON is malformed": {name: (name, *_JSON) for name in ("json.loads", "json.load")},
    "the file can't be written": {
        "open": ("{module}.open", *_CANT), ".open": ("pathlib.Path.open", *_CANT),
        ".write_text": ("pathlib.Path.write_text", *_CANT), ".write_bytes": ("pathlib.Path.write_bytes", *_CANT)},
    "the folder can't be made": {**{name: (name, *_CANT) for name in ("os.makedirs", "os.mkdir")},
                                 ".mkdir": ("pathlib.Path.mkdir", *_CANT)},
    "the server can't be reached": {
        "urllib.request.urlopen": ("urllib.request.urlopen", "urllib.error.URLError", [FAULT_MESSAGE]),
        **{f"{library}.{verb}": (f"{library}.{verb}", error, [FAULT_MESSAGE])
           for library, error in (("requests", "requests.exceptions.ConnectionError"), ("httpx", "httpx.ConnectError"))
           for verb in ("get", "post", "put", "patch", "delete", "request")}},
}
_A_NUMBER = re.compile(r'(?<![\w.])-?(?:\d+(?:\.\d+)?(?:e[+-]?\d+)?|inf)(?![\w.])')  # in a recipe: 3, "2.5" or "-inf"
HARNESS_RESTARTS = 4  # how many of a function's calls may end the run of the harness they are in, by hanging, before the rest are left out;
# after half as many, those most like them are (_harness.to_try). A planted bug may do so half as often
ENDED_FIRST = "the harness ended before the module had imported"  # out of memory, say, or as the module ends the process itself
SHRINK_FOR = 10.0  # seconds after which no more rounds of simpler inputs start, past the first two
IN_ORDER = 30  # of a function whose results depend on the calls before, the inputs both versions are called with in turn, each twice
UNSTEADY = 12  # and the functions of that kind compared so in one check
HANG_FACTOR, HANG_FLOOR = 10, 5.0  # with a planted bug in place, a test that runs this much longer has hung
# A shared session tries a planted bug for this share of its tests' time (and at least this long) before leaving
# it to a run of its own. It only catches early: a bug it misses runs all its tests again on its own anyway.
SESSION_SHARE, SESSION_FLOOR = 0.1, 5.0
SIBLING_INPUTS = 12  # inputs made for each of the class's other public methods, to use in runs of calls (inuse.py)
MOST_UNLIKE = 150  # runs of calls the versions part on that are looked at again
# Special methods that a run of calls uses though the change didn't touch them: what code asks of an object without naming a method
_ASKED_OF = frozenset({"__len__", "__iter__", "__contains__", "__getitem__", "__str__", "__bool__", "__call__"})
# Decorators that make no method to call on an object of what is under them
_NO_METHOD = frozenset({"staticmethod", "classmethod", "setter", "deleter", "abstractmethod", "overload", "contextmanager", "asynccontextmanager"})
_UNREACHED = {"status": "unreached"}  # a function none of whose inputs runs a planted bug's line: nothing to replay


def _imported(tree: ast.AST) -> dict[str, str]:
    """What each import in a tree binds: the full name of each name, {"req": "urllib.request", "loads": "json.loads"}."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update({a.asname or a.name.split(".")[0]: a.name if a.asname else a.name.split(".")[0]
                          for a in node.names})
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.update({a.asname or a.name: f"{node.module}.{a.name}" for a in node.names})
    return names


def _full_name(written: str, names: dict[str, str]) -> str:
    """What a call names, in full, through the import that binds its first part (_imported): "json.loads" for loads."""
    first, dot, rest = written.partition(".")
    return names.get(first, first) + dot + rest


def _bound(tree: ast.Module) -> dict[str, str]:
    """The names a module's own imports bind, not those in its functions and classes (_imported): each is a copy of
    what it names, which goes on working when the original is made to fail."""
    own = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    return _imported(ast.Module(body=own, type_ignores=[]))


def _opens_to_write(call: ast.Call, place: int) -> bool:
    """Whether a call of open() opens a file to write it, as its mode, the argument at this place, says."""
    mode = next((k.value for k in call.keywords if k.arg == "mode"), call.args[place] if len(call.args) > place else None)
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and not set("wax+").isdisjoint(mode.value)


def _set_up_later(t: Target, outcome: dict, root: Path) -> bool:
    """An AttributeError on None from an attribute the class's __init__ leaves as None (``self.client =
    None``) and the method uses as if it were set (``self.client.is_connected()``): the object waits for a
    setup step, and llmproof's fresh object never had one. Found in the proof gallery, on a method only
    ever called after the app's setup."""
    match = _ON_NONE.search(outcome.get("msg") or "") if tuple(outcome.get("x") or ()) == ("builtins", "AttributeError") else None
    if match is None or "." not in t.qualname:
        return False
    try:
        stat = (root / t.rel).stat()
    except OSError:
        return False
    return match.group(1) in _waiting_for_setup(str(root / t.rel), (stat.st_mtime_ns, stat.st_size), t.qualname)


@functools.lru_cache(maxsize=64)
def _waiting_for_setup(path: str, stamp: tuple, qualname: str) -> frozenset:
    """The attributes a method reaches through one its class's __init__ leaves as None: {"is_connected"}
    for ``self.client.is_connected()``. Read once per version of the file (``stamp``), not once per input."""
    cls_name, method = qualname.rsplit(".", 1)
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return frozenset()
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name), None)
    body = {n.name: n for n in (cls.body if cls else []) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if "__init__" not in body or method not in body:
        return frozenset()

    def on_self(node) -> bool:
        return isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self"

    unset = {target.attr for node in ast.walk(body["__init__"]) if isinstance(node, (ast.Assign, ast.AnnAssign))
             and isinstance(node.value, ast.Constant) and node.value.value is None
             for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
             if isinstance(target, ast.Attribute) and on_self(target)}
    return frozenset(node.attr for node in ast.walk(body[method])
                     if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) and on_self(node.value)
                     and node.value.attr in unset)


def _invented(outcome: dict, row: list, entry: dict | None) -> bool:
    """A crash on something llmproof made up, not on a valid input: a dict's missing key, or an empty
    object's missing attribute. ``entry``: what the harness said of the function."""
    return _invented_key(outcome, row) or _invented_attribute(outcome, row, (entry or {}).get("made") or {})


def _name_wanted(fresh: list[dict], outcome: dict) -> dict | None:
    """The name (Target.fresh) for want of which a call ended: a key, an attribute, a place."""
    error, said = outcome["x"][1], outcome.get("msg") or ""
    for name in fresh:
        if name["is"] == "record" and (error == "KeyError" and said == repr(name["name"]) or  # or an object, where it was one
                                       "not subscriptable" in said or "has no attribute 'get'" in said) or \
                name["is"] == "object" and error == "AttributeError" and f"has no attribute {name['name']!r}" in said or \
                name["is"] == "tuple" and (error == "IndexError" or error == "ValueError" and "to unpack" in said) or \
                name["is"] in _DONE_WITH and any(word in said for word in _DONE_WITH[name["is"]][1:]):
            return name
    return None


# What only the new version does with a value (Target.fresh): as code has it, and what Python says of one that takes no such thing
_DONE_WITH = {"item": ("for ... in {}", "is not iterable"), "enters": ("with {}", "context manager", "__enter__", "__aenter__"),
              "await": ("await {}", "'await' expression"), "told": ("{}",)}

_NOT_MADE = re.compile(r"(?:'types\.SimpleNamespace'|Mock) object has no attribute '(\w+)'")


def _unlearnt(shapes: dict[str, dict], outcome: dict, row: list, code: str) -> dict | None:
    """The name for want of which a call ended (as in Target.fresh), where llmproof made what lacks it, of what it saw the code read, and had
    not seen it read that: watching it took too long, or the calls that did went another way. ``code``: the function's."""
    error, said = outcome["x"][1], outcome.get("msg") or ""
    lacks = _NOT_MADE.search(said) if error == "AttributeError" else None
    name = lacks.group(1) if lacks else said[1:-1] if _invented_key(outcome, row) and re.search(rf"(['\"]){re.escape(said[1:-1])}\1", code) else ""
    shape = "object" if lacks else "record"
    holders = [one for tree in shapes.values() for one in _shapes.within(tree) if one["is"] == shape and name not in one["of"]] if name else []
    if not holders:
        return None
    holder = next((one for one in holders if one.get("class")), holders[0])
    return {"name": name, "of": holder["name"], "is": shape, "needed": True, "gone": [*holder["of"]], "class": holder.get("class")}


def _as_read(name: dict) -> str:
    """How code reads such a name: `line['discount']`, `request.query`, `row[2]`."""
    whole = f"{name['of']}.{name['name']}" + "()" * (name["is"] == "told") if name["is"] in ("object", "told") else \
        _DONE_WITH[name["is"]][0].format(name["of"]) if name["is"] in _DONE_WITH else f"{name['of']}[{name['name']!r}]"
    return f"`{whole[:60].replace('`', '')}`"


def _lines_reading(path: Path, name: str) -> set[int]:
    """The lines of a file whose code only reads this name off a value: line["qty"], line.get("qty"), line.qty."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return set()
    reads: set[int] = set()
    others: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == name or \
                isinstance(node, ast.Attribute) and node.attr == name:
            (reads if isinstance(node.ctx, ast.Load) else others).add(node.end_lineno or node.lineno)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == name:
            reads.add(node.args[0].lineno)
        elif isinstance(node, ast.Dict):
            others |= {key.lineno for key in node.keys if isinstance(key, ast.Constant) and key.value == name}
        elif isinstance(node, (ast.keyword, ast.arg)) and node.arg == name:
            others.add(node.lineno)
    return reads - others


_MISSING_FILE = re.compile(r"No such file or directory: '([^']+)'")


def _working_folder(*outcomes) -> str | None:
    """The relative path an outcome failed to find, if any: it depends on the folder the code runs in."""
    for outcome in outcomes:
        if outcome and outcome.get("k") == "raise" and outcome["x"][1] in ("FileNotFoundError", "NotADirectoryError"):
            match = _MISSING_FILE.search(outcome.get("msg") or "")
            if match and not (PurePosixPath(match.group(1)).is_absolute() or PureWindowsPath(match.group(1)).is_absolute()):
                return match.group(1)
    return None


# ------------------------------------------------------------------ the run

class _Run:
    def __init__(self, root: Path, base: gitdiff.Base, targets: list[Target], changes: list, intent,
                 options: Options, ws: sandbox.Workspace, say, result: Result, removed: list[str] | None = None):
        self.root, self.base, self.changes, self.intent = root, base, changes, intent
        self.o, self.ws, self.say, self.result = options, ws, say, result
        # the changed functions, and those the change never touched that use what it took away (callers.py): it calls each
        self.targets = [t for t in targets if t.qualname]
        # changes it can call nothing of (code_targets), and untouched modules that use, as they load, what the change took away
        self.modules = [t for t in targets if not t.qualname and t.reason not in (ADDED, BESIDE)]
        self.added = [t for t in targets if t.reason == ADDED]  # new files with no function in them, which only have to load
        self.asides = [t for t in targets if t.reason == BESIDE]  # changed files none of your functions is in
        self.scope = [*self.targets, *self.modules]
        self.removed = removed or []  # the Python files the change took away
        self.touched = {c.path for c in changes}  # every file the change touched, one of another language too
        self.scripts: set[str] = set()  # of the modules, those no file of yours imports: compiled, never run
        self.python = sandbox.find_python(root, options.python)
        self.new_tests = changed_tests(root, changes)
        self.current: dict[str, dict] = {}  # function -> what your code did on each input
        self.old: dict[str, dict] = {}  # function -> what the base version did on the same inputs
        self.changed_inputs: dict[str, set] = {}  # function -> inputs whose behaviour changed
        self.inside: dict[str, list] = {}  # function -> inputs where only what an object keeps to itself did (outcomes.only_inside)
        self.runs_after: dict[str, tuple] = {}  # function -> of the runs of calls that would show that: (how many showed something, all)
        self.own_files: dict[str, str | None] = {}  # a module's name -> its file, where it is one of your project's
        self.unlike: dict[str, dict] = {}  # function -> its run, where it or its old version gives something else for the same input a second time
        self.in_order: dict[str, dict] = {}  # those of them compared call by call (_compare_in_order) -> what the old version did
        self.varying: dict[str, dict] = {}  # and those compared but for what differs from call to call (_but_for) -> its places (varying.places)
        self.compared: dict[str, int] = {}  # function -> how many inputs its two versions could be compared on
        self.given: dict[str, bool] = {}  # a name that only the new code reads -> whether anything of yours gives it (_gives)
        self.uncovered: dict[str, list] = {}  # function -> survivors whose effect is the change itself
        self.candidates: list[_Candidate] = []
        self.intended: list[tuple] = []  # (candidate, the words in the intent that name it)
        self.fixed: list[_Candidate] = []  # a crash that the change ends in each: the simplest input it was on
        self.printers: set[str] | None = None  # the functions whose output is compared, once that is known (_settle_printed)
        self.files: dict[str, str] = {}  # and how what a function leaves in files is (_settle_files): "all" where it isn't said
        self.caught: dict[tuple[str, str], bool] = {}  # (function, error) -> whether code of yours catches it around a call
        self.base_dir: Path | None = None
        self.base_failed = False
        self.reader_files: dict[str, bool] = {}  # test file -> whether it reads your files (_reads_sources)
        self.pytest_options: list[str] = []  # set when your pytest settings must be left out
        self.import_errors: list[_Unloaded] = []
        self.old_import_errors: dict[str, str] = {}  # module -> why its old version doesn't import either
        self.met: dict[str, set] = {}  # function -> what it asked for that its input didn't name (_settle)
        self.lacking: dict[tuple, bool] = {}  # (kind, name) -> whether it is this machine that lacks it (_lacks)
        self.beside_it: set[str] | None = None  # the file names the old version of your changed code writes (_runs_from)
        self.lifts: dict[tuple, tuple] = {}  # (module, import root) -> the higher root the project imports from
        self.deadline: float | None = None  # when --budget runs out (time.monotonic)
        self.stopped_by: str | None = None  # "time" or "proofs" (--budget), or "replaced": what stopped it early
        self.clock = _Clock(result.stats.phases)
        self.switchable: dict[str, tuple] = {}  # file -> (its switched module, the planted bugs it holds)
        self.incomplete: set[str] = set()  # functions left part-checked: the next run of the session redoes them
        self.goes_on = False  # whether there is a session, so that the next run goes on where this one stops
        self.why_dropped: dict[str, str] = {}  # a finding's test file -> how its test failed to behave as claimed
        self.wrote: dict[str, set[str]] = {}  # a finding's test file -> the files of yours its call changes, in either version
        self.inner: dict[str, str] = {}  # and the folder inside your project where its call finds its files
        self.mention_cache: dict[str, dict] = {}  # file -> {function: the names it mentions}, for _observers
        self.named_files: list[str] | None = None  # files that define a function named by a word of the intent
        self.class_bases: dict[str, set[str]] = {}  # class -> the names of its bases, the project's classes all read
        self.call_cache: dict[str, dict] = {}  # file -> _calls_written, for _named_caller
        self.reach: dict[str, dict] = {}  # function -> the changed lines recorded, and {line: the inputs that ran it}
        self.regions: dict[str, dict] = {}  # function -> {changed line: the lines of the statement that holds it}
        self.bodies: dict[str, list] = {}  # function -> its first and last lines, for the search to follow
        self.spans: dict[str, list] = {}  # function -> its lines from its first decorator on, as its code counts them
        self.planted: list = []  # the small bugs to plant in the changed lines (made in _first_tests)
        self.suite: dict | None = None  # the baseline run of your tests (made in _first_tests too)
        self.body_starts: dict[str, dict] = {}  # file -> {function: the first line of its body}
        self.left_out: set[str] = set()  # what the old commit has and its copy doesn't (gitdiff.export_tree)
        self.shared: list | None = None  # the files git keeps whose names say that they hold secrets (_home)
        self.kept: list | None = None  # (change, what objects of the classes it touched hold in either version), for _reads
        self.kept_in: dict[bool, list] = {}  # the same by module, in the new version and in the old
        self.replays: dict[str, list] = {}  # function -> inputs that broke it on earlier runs, tried first
        self.turn: TurnCache | None = None  # what the last check found that still holds (made with the baseline)
        self.reused: set[str] = set()  # the tests whose baseline results came from it
        self.killers: dict[str, str] = {}  # planted bug -> the test that failed with it (unknown after a hang)
        self.hung: set[str] = set()  # planted bugs a test ran too long with in a shared session: its own run decides
        self.failing: list[str] = []  # your tests that failed on the change, in the baseline, and the test files that
        # could not be loaded there, each by its path
        self.skipped: dict[str, str] = {}  # each caller llmproof couldn't call: why
        self.failures: dict[str, str] = {}  # each of your tests that failed: its failure, in the run that found it
        self.unstarted: sandbox.Run | None = None  # the baseline, when pytest stopped before any test
        self.away: dict[str, str] = {}  # those that reached for another machine first: the machine (_away)
        self.asked_hidden: dict[str, list] = {}  # those that asked for a variable llmproof hides: which (_leave_hidden)
        self.chosen_tests: list[str] | None = None  # the tests the baseline ran, when not all of yours (_related_round)
        self.related_rank: dict[str, int] = {}  # each other test file _related_round ran: 1 for the likeliest
        self.setting_words: dict[str, str] | None = None  # names with an underscore the intent asks about (_settings_named)
        self.setting_files: list[tuple[str, str]] | None = None  # your files that write one of them
        self.broken: list[Finding] = []  # those that pass on the old code: proof in themselves (_broken)
        # The tests behind "no test runs this line", when they are not all of yours.
        self.tests_run = "the tests you named (--tests)" if options.tests else None
        self.findings_dir = root / options.out / "findings"
        self.intent_consts = intent.constants()
        for t in self.targets:
            t.consts = _merge_consts(t.consts, self.intent_consts)
        self.seeds = seeds_mod.from_tests(root, self.targets)  # literal calls to the changed functions in your tests
        self.makers = seeds_mod.makers(root, self.targets)  # how your code makes the objects they take
        self.meant = meant.Meant(root)  # the errors your docs, tests and callers say a function raises
        self.expected_errors: dict[tuple, str] = {}  # {(function, error): who says so}: those not counted as crashes

    def note(self, text: str) -> None:
        self.result.notes.append(text)

    def _out_of_time(self) -> bool:
        """Whether --budget has run out, keeping a little of it to check and write what was found; or whether a
        newer check of the project replaced this one (the hook's, in the background), which ends it the same way."""
        if self.o.stop_file and os.path.exists(self.o.stop_file):
            self.stopped_by = "replaced"
            return True
        if self.deadline is None:
            return False
        reserve = min(10.0, 0.2 * self.o.budget)
        return time.monotonic() > self.deadline - reserve

    def _run_limit(self) -> float:
        """How long one run of your tests may take: one --suite-timeout, or less, to end before --budget's reserve."""
        if self.deadline is None:
            return self.o.suite_timeout
        left = self.deadline - min(10.0, 0.2 * self.o.budget) - time.monotonic()
        return max(1.0, min(self.o.suite_timeout, left))

    def _enough_proofs(self, survived: int) -> bool:
        """With --budget, stop once there are --max-findings proofs to show: a search, not an audit."""
        return self.deadline is not None and len(self.candidates) + survived >= self.o.max_findings

    def go(self) -> None:
        checked = [*self.scope, *self.asides]
        self.say(f"Checking {_count(checked) if checked else plural(len(self.added), 'new file')} against {self.base.label}")
        if self.o.deep and any(not t.uses for t in self.targets):
            with self.clock("deep"):
                self._deep()
        with self.clock("inputs"):
            self._learn_shapes()
            self._run_current()
            self._import_modules()
            self._import_regressions()
        if not checked and not self.candidates:
            return  # new files that load: nothing of yours used them before
        stopped = None
        if not self.candidates:  # one that nothing imports keeps the rest from nothing: a note says why it can't load here
            self.import_errors = [lost for lost in self.import_errors if not lost.alone]
        if not self.current and not self.candidates and self.import_errors:
            stopped, missing = self._why_not_imported()
            if missing:  # your tests can't import the changed code either
                self.result.stopped = stopped
                return
        self._first_tests()
        self._note_reach()
        with self.clock("inputs"):
            self._run_base()
            self._settle_printed(self.targets)
            self._settle_files(self.targets)
            self._compare()
            self._compare_in_order()
            self._note_callers()
            self._note_refused()
            with self.clock("sequences"):
                self._compare_sequences()
            with self.clock("faults"):
                failed = self._compare_faults()
            self._count_checked()
            self._note_left_out(failed)
            self._note_uncompared()
            self._note_questions()
            self._apply_intent()
        self._tests_phase()
        if stopped and not self.broken:  # nothing of the change ran in llmproof, and your tests prove nothing against it
            self.result.stopped = stopped
            return
        if self.o.shrink and not self._out_of_time():
            with self.clock("shrinking"):
                self._shrink()
        # A crash whose shrunk input no longer holds the missing key anywhere was about a dict or an object llmproof made up.
        self.candidates = [c for c in self.candidates if not (c.kind == "crash" and _invented(c.expect, c.row, self.current.get(c.target.key)))]
        with self.clock("checks"):
            self._locate()
            self._finish()

    def _why_not_imported(self) -> tuple[str, bool]:
        """Why none of the changed code could be imported, for the verdict, and whether a package that isn't installed is
        why."""
        lost = next((e for e in self.import_errors if e.module in self.old_import_errors), self.import_errors[0])
        module, error = lost.module, _last_line(lost.detail)
        missing = re.match(r"(?:ModuleNotFoundError: )?No module named '([\w.]+)'", error)
        absent = bool(missing and not self._project_module(missing.group(1), lost.import_root))
        if absent:
            then = (f" Install your project's dependencies in the Python llmproof runs it with ({self.python}), "
                    "or choose one with --python.")
        elif module in self.old_import_errors:  # your code is broken in both versions: nothing to compare
            then = f" Its old version doesn't import either ({self.old_import_errors[module]})."
        elif lost.lacks:
            then = f" It needs {self._without([lost.lacks])}."
        elif lost.elsewhere:
            then = (" The error was raised outside your code, so llmproof" if not error.startswith(ENDED_FIRST) else " llmproof") + \
                " can't tell whether the change or this machine is why."
        else:
            then = " The error comes from your code, not from a missing package."
        return f"could not import the changed code: {module}: {error}{_raised_at(lost.detail, self.root)}.{then}", absent

    def _deep(self) -> None:
        """--deep: CrossHair's inputs for each changed function, put first in its plan (see deep.py)."""
        env = self._suite_env({})
        env["PYTHONPATH"] = os.pathsep.join([str(self.root), env["PYTHONPATH"]])  # it runs in an empty folder
        if not deep_mod.available(self.python, env, self.ws.scratch()):
            self.note("--deep needs CrossHair in the Python that runs your tests (pip install crosshair-tool), "
                      "so it was left out")
            return
        targets = [t for t in self.targets if not t.uses]
        self.say(f"Searching the paths of {plural(len(targets), 'changed function')} with CrossHair")

        def search(t: Target):
            if self._out_of_time():
                return t, []
            return t, deep_mod.inputs(self.python, f"{t.module}.{t.qualname}", env, self.ws.scratch())

        found = 0
        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            for t, seeds in pool.map(search, targets):
                if seeds:
                    self.seeds[t.key] = seeds + [s for s in self.seeds.get(t.key, []) if s not in seeds]
                    found += len(seeds)
        self.note(f"--deep: CrossHair proposed {plural(found, 'input')} for the paths of "
                  f"{plural(len(targets), 'changed function')}; each was run like any other")

    # ---------------------------------------------------------------- running the harness

    @staticmethod
    def _paths(tree: Path, import_root: str) -> list[str]:
        return [str(tree / import_root), str(tree)] if import_root else [str(tree)]

    def _harness(self, job: dict, replacement: Path | None = None, file: Path | None = None) -> dict:
        """What the harness finds, with what each call went without that this machine lacks (lacks.py)."""
        return self._understood(job, self._run_harness(job, replacement, file), replacement)

    def _understood(self, job: dict, out: dict, replacement: Path | None) -> dict:
        """What a run of the harness found, as _harness gives it. Never for two runs at once: what one of them went without says
        something of the next (_settle)."""
        if out["error"]:
            self._why_not_loaded(job, out)
            return out
        self._put_aside(job, out)
        self._settle(job, out)
        if replacement is None:  # what your code asks for is known from a run with no planted bug in it
            self._mark_unset(job, out)
        for entry in out["targets"].values() if self.touched else ():  # a file the change touched holds something else to start from
            for outcome in entry.get("outcomes") or []:
                files = (outcome or {}).get("files") or {}
                for name in [name for name in files if name in self.touched]:
                    del files[name]
        return out

    def _put_aside(self, job: dict, out: dict) -> dict:
        """Put aside what differs from call to call in the results of a function that is compared but for that (_but_for)."""
        for spec in job["targets"]:
            entry = out["targets"].get(_key(spec)) or {}
            if spec.get("varying") and entry.get("outcomes"):
                entry["outcomes"] = [o and varying.masked(o, self.varying[spec["varying"]]) for o in entry["outcomes"]]
                entry["nondeterministic"] = False
        return out

    def _run_harness(self, job: dict, replacement: Path | None = None, file: Path | None = None,
                     variables: dict | None = None) -> dict:
        """Run the harness until every input has an outcome. A call that hangs ends the run it is in: the harness starts again without it,
        with the inputs most like it last. variables: more of them, for its environment."""
        cwd = self.ws.scratch()  # restarts after a hang continue in the same folder
        job = dict(job, sandbox=str(cwd))
        if replacement is not None:
            job["override"] = {"file": str(file), "replacement": str(replacement)}
        merged: dict = {"targets": {}, "error": None, "died": [], "unset": {}, "loaded": [], "unsaid": ""}  # died: (function,
        # input, why) the run ended on
        pending = job["targets"]
        hung: collections.Counter = collections.Counter()  # function -> how many of its calls ended the run they were in
        for _ in range(1 + (HARNESS_RESTARTS - 1) * (len(pending) + 1)):
            out_file = self.ws.file("harness-out")
            stuck, at = out_file.with_suffix(".stuck"), out_file.with_suffix(".at")
            job_file = self.ws.file("harness-job", dict(job, targets=pending, out=str(out_file), stuck=str(stuck),
                                                        at=str(at)))
            limit = 30 + sum(t.get("budget", 15) * (2 if t.get("repeat") else 1) for t in pending)
            run = sandbox.run([self.python, str(self.ws.harness), str(job_file)], cwd, self.ws.env(variables), limit)
            out = _read_out(out_file)
            if out is not None:
                merged["loaded"] = out.get("loaded") or merged["loaded"]
                merged["unsaid"] = out.get("unsaid") or merged["unsaid"]
                merged["unset"].update({name: needed or merged["unset"].get(name, False)
                                        for name, needed in (out.get("unset") or {}).items()})
            if out is not None and out.get("error"):
                if merged["targets"]:  # see below: a run before this one imported the module
                    merged["ended"] = _last_line(out["error"]["detail"])
                    break
                merged["error"] = out["error"]
                return merged
            stop = None  # (the place in the job of the function whose call ended the run, its input), where the run didn't say so itself
            if out is None or not (out.get("done") or out.get("stopped")):
                # The run ended before it finished, and not at a call the watchdog recorded as hung. faulthandler ended
                # a call that held the interpreter past its time limit, or, once the module had imported (the harness
                # saves then, and as it goes), the run ended on its own: out of memory, past its time, ended
                # by the system or by the code it called. On SWE-bench (sympy-20801) that read "could not import
                # sympy.core.numbers", with the last line the run printed, a warning's. Run it again without the call
                # it was on, recorded as one that never ended.
                stop = _held(stuck, at, len(pending))
                if stop is None:
                    stop = _position(at, len(pending))  # it comes to a function once the module has imported, whatever it saved
                    if stop is not None:
                        merged["died"].append((pending[stop[0]]["qualname"], stop[1], _why_it_ended(run, limit)))
                if stop is None:
                    why = _why_it_ended(run, limit)
                    if merged["targets"]:  # a run before this one imported the module: what it found stands, and
                        merged["ended"] = why  # the rest goes unfinished, as when the restarts run out (real-repos #20)
                        break
                    merged["error"] = {"kind": "crash", "detail": f"{run.output}\n{ENDED_FIRST}: {why}", "lacks": [], "elsewhere": True, "own": False}
                    return merged
                if stop[1] < 0:  # setting up its calls ended the run: the function is left out
                    spec, stop = pending[stop[0]], None
                    merged["targets"].setdefault(_key(spec), {
                        "status": "skipped", "inputs": [], "outcomes": [], "params": [],
                        "reason": f"setting up its calls ended llmproof's harness ({_why_it_ended(run, limit)})"})
                    pending = [other for other in pending if other is not spec]
            unreached, resumed = [], []
            for number, spec in enumerate(pending):
                key, entry = _key(spec), ((out or {}).get("targets") or {}).get(_key(spec))
                if entry is not None:
                    merged["targets"][key] = _joined(merged["targets"].get(key), entry)
                over = stop[1] if stop and stop[0] == number else None if entry is None or entry.get("budget_hit") else entry.get("stopped_at")
                if over is None:
                    if entry is None:  # not reached: an earlier call hung
                        unreached.append(spec)
                    continue
                hung[key] += 1
                left = _after(spec, merged["targets"].get(key), entry, over)
                most, some = HARNESS_RESTARTS, HARNESS_RESTARTS // 2
                if replacement is not None or sum(hung.values()) > HARNESS_RESTARTS + len(job["targets"]):
                    most, some = some, 1
                if left is not None and hung[key] < most:
                    resumed.append(dict(left, cautious=hung[key] >= some))
                elif left is not None and key in merged["targets"]:
                    merged["targets"][key]["unfinished"] = True
            # What a hang kept from running goes first, so a function whose every call hangs can't use up the
            # restarts while the functions after it wait (on llmshift, two were left out that way).
            pending = unreached + resumed
            if not pending:
                break
        for spec in pending:  # out of restarts: never counted as checked
            if _key(spec) in merged["targets"]:
                merged["targets"][_key(spec)]["unfinished"] = True
        return merged

    def _job(self, module: str, paths: list[str], specs: list[dict], old: bool = False) -> dict:
        """What the harness is to run. old: the old version."""
        return {"module": module, "paths": paths, "seed": self.o.seed, "targets": specs, "memory_mb": self.o.memory_mb,
                "makers": self.makers, "reads": self._reads(old), "home": self._home(old, os.path.relpath(paths[0], paths[-1]))}

    def _reads(self, old: bool) -> dict:
        """What the objects of each class the change touched hold in one version or the other (targets.kept_on_objects), by the
        name its module has in this one: each run reads that, however this version comes by it."""
        if self.kept is None:
            self.kept = [(change, kept_on_objects(callers_mod._old_tree(self.root, self.base.sha, change.old_path),
                                                  callers_mod._tree(self.root / change.path)))
                         for change in self.changes if change.path.endswith(".py") and change.old_path]
        if old not in self.kept_in:  # the old version's once it is there to look at: _export_base comes before its first run
            self.kept_in[old] = [(module_name(self.ws.base, change.old_path) if old else module_name(self.root, change.path), found)
                                 for change, found in self.kept if found]
        return {name: found for module, found in self.kept_in[old] for name in (module[0], self.lifts.get(module, module)[0])}

    def _home(self, old: bool, *inner: str) -> dict:
        """Where the code that runs finds your files (_files.install): in your project's folder, where its imports start from
        too (inner). The old version runs there as well, so whatever git doesn't keep is there for it (what your package builds,
        your data, your settings), and finds each file the change touched as the old commit has it."""
        if self.shared is None:
            self.shared = gitdiff.kept_secrets(self.root)
        home = self.ws.home(self.root, inner, self.shared)
        if old:
            home.update(base=str(self.ws.base), touched=sorted(self.touched), withheld=sorted(self.left_out & self.touched))
        return home

    # ---------------------------------------------------------------- what this machine lacks (lacks.py)

    def _lacks(self, kind: str, name: str) -> bool:
        """Whether it is this machine that lacks this, and not the change that should have brought it, or took it away: a file
        in one of your project's folders that git would keep, a package no dependency file of yours asks for, or a module of
        yours the change deleted."""
        if (kind, name) not in self.lacking:
            here, roots = True, [""] if kind == "project file" else sorted({"", *(t.import_root for t in self.scope)})
            if kind == "package":
                stems = [posixpath.join(root, name.split(".")[0]) for root in roots]
                here = not any(rel.startswith((f"{stem}.py", f"{stem}/")) for rel in self.removed for stem in stems) and \
                    not absent.not_asked_for(self.root, f"No module named '{name}'", self.touched, self._installed)
            elif kind in ("file", "project file") and not name.startswith("~/") and not os.path.isabs(name):
                rels = [posixpath.normpath(posixpath.join(root, name)) for root in roots]
                its_own = [rel for rel in rels if kind == "project file" or "/" in name
                           and (self.root / rel).parent.is_dir() or self._runs_from(posixpath.dirname(rel), rel)]
                here = not its_own or gitdiff.ignored(self.root, [path for rel in its_own for path in (rel, f"{rel}/")])
            self.lacking[kind, name] = here
        return self.lacking[kind, name]

    def _runs_from(self, folder: str, rel: str) -> bool:
        """Whether your code runs from this folder of your project, as far as its old version tells: it names a file there,
        with no folder, so a file it names there the same way, and that isn't there, is one the change made up."""
        if self.beside_it is None:
            self.beside_it = set()
            for change in self.changes:
                if change.old_path and change.old_path.endswith(".py"):
                    try:
                        tree = ast.parse(gitdiff.show(self.root, self.base.sha, change.old_path))
                    except (gitdiff.GitError, SyntaxError, ValueError):
                        continue
                    self.beside_it |= {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                                       and isinstance(node.value, str) and _FILE_NAME.fullmatch(node.value)}
        name = posixpath.basename(rel)
        return any(other != name and (self.root / folder / other).is_file() for other in self.beside_it)

    def _settle(self, job: dict, out: dict) -> None:
        """Keep, of what each call went without (_harness.Lacks), what this machine lacks: not what the input itself named, as
        load("a.json") does, nor what the change should have brought (_lacks). What the module asked for as it loaded, each
        of its calls asked for."""
        for spec in job["targets"]:
            calls = [o for whole in (out["targets"].get(_key(spec)) or {}).get("outcomes") or [] for o in lacks.each(whole)]
            met = self.met.setdefault(spec["qualname"], set())
            met.update((kind, name) for o in calls for kind, name, given in o.get("lacks") or () if not given)
            for o in calls:
                if out["loaded"] and o["k"] in ("ok", "raise"):
                    o["asked"] = [*(o.get("asked") or ()), *out["loaded"]]
                if out["unsaid"] and o["k"] in ("ok", "raise"):  # a program whose answer the module looked at as it loaded
                    o["unsaid"] = out["unsaid"]
                found = [[kind, name] for kind, name, _ in o.pop("lacks", ()) if (kind, name) in met and self._lacks(kind, name)]
                if found:
                    o["lacks"] = found
                    o.pop("c", None)  # a type it doesn't declare, for want of this

    def _mark_unset(self, job: dict, out: dict) -> None:
        """Add, to what each call went without, the environment variables its result rests on: those that aren't set here, and
        that your code asks for with no default of its own. Each function's calls run again with a number in the place of each
        variable, and once more with another where that doesn't tell (lacks.rests_on)."""
        names = sorted(name for name in out["unset"] if lacks.VARIABLE.fullmatch(name))
        specs, dropped = [], ("laws", "first_break", "search", "search_given", "goals", "trace", "trace_lines", "seeds", "replay", "ended", "cautious", "leave")
        for spec in job["targets"] if names else []:
            entry = out["targets"].get(_key(spec)) or {}
            outcomes = entry.get("outcomes") or []
            over = [i for i, o in enumerate(outcomes) if o is None or o["k"] in ("timeout", "skip")]
            if entry.get("status") == "ran" and len(over) < len(outcomes):
                specs.append({**{key: value for key, value in spec.items() if key not in dropped},
                              "inputs": entry["inputs"], "repeat": 0, "skip": over})
        if not specs or self._out_of_time():
            return

        def run(group: list[str], start: int) -> dict:
            return self._put_aside(dict(job, targets=specs), self._run_harness(dict(job, targets=specs), variables=lacks.stand_ins(group, start)))

        first = run(names, lacks.FIRST)
        # a module that takes no number for one of them (a log level) still loads with each of the others
        for group, found in [(names, first)] if not first["error"] else [([name], run([name], lacks.FIRST)) for name in names[:4]]:
            if not found["error"]:
                self._mark(out, specs, group, found, run)

    @staticmethod
    def _mark(out: dict, specs: list, names: list[str], first: dict, run: Callable) -> None:
        """What _mark_unset adds, from the calls with a number for each of these variables (first)."""
        numbers = {number: name for name, number in lacks.stand_ins(names, lacks.FIRST).items()}
        needed = {name for name in names if out["unset"][name]}
        loaded = {name for kind, name in out["loaded"] if kind == "variable"}.intersection(names)

        def filled(found: dict, spec: dict, i: int, step: int) -> dict | None:  # the same call, in another run
            outcomes = (found["targets"].get(_key(spec)) or {}).get("outcomes") or []
            steps = lacks.each(outcomes[i]) if i < len(outcomes) else []
            return steps[step] if step < len(steps) else None

        left = [(spec, i, step, o) for spec in specs for i, whole in enumerate(out["targets"][_key(spec)]["outcomes"])
                for step, o in enumerate(lacks.each(whole)) if o["k"] in ("ok", "raise")]
        second: dict | None = None
        for _ in range(2):
            undecided = []
            for spec, i, step, o in left:
                asked = {name for kind, name in o.get("asked") or () if kind == "variable"}.intersection(names)
                then = filled(first, spec, i, step)
                again = None if second is None else filled(second, spec, i, step) or {"k": "skip"}
                rests = lacks.rests_on(o, then, again, numbers, needed, asked - loaded or loaded or set(names))
                if rests is None:
                    undecided.append((spec, i, step, o))
                elif rests:
                    o["lacks"] = [*o.get("lacks", ()), *(["variable", name] for name in sorted(rests)
                                                         if ["variable", name] not in o.get("lacks", ()))]
                    if "c" in o and not (then or {}).get("c"):
                        del o["c"]
            if not undecided:
                break
            left, second = undecided, run(names, lacks.SECOND)

    def _why_not_loaded(self, job: dict, out: dict) -> None:
        """What a module that doesn't load needs that this machine lacks, on its error: what the error says, or the
        environment variables with which it loads, or stops for another reason."""
        error = out["error"]
        found = [[kind, name] for kind, name in error.get("lacks") or () if self._lacks(kind, name)]
        names = sorted(name for name in out["unset"] if lacks.VARIABLE.fullmatch(name))
        if not found and names and not self._out_of_time():
            again = self._run_harness(dict(job, targets=[]), variables=lacks.stand_ins(names, lacks.FIRST))["error"]
            if again is None or _last_line(again["detail"]) != _last_line(error["detail"]):
                found = [["variable", name] for name in names]
        if found:
            error["own"] = False
        elif error["lacks"]:  # a file or a package the change should have brought, or took away: missing on every machine
            error["own"], error["elsewhere"] = True, False
        error["lacks"] = found

    def _without(self, calls: list) -> str:
        """What these calls ([kind, name] pairs each) went without, for a note."""
        return lacks.named(calls, self.ws.hidden)

    def _spec(self, target: Target, inputs=None, repeat: int = 0, **extra) -> dict:
        spec = {"qualname": target.qualname, "call_timeout": self.o.call_timeout, "budget": self.o.function_budget,
                "repeat": repeat, **extra}
        if target.used_as:
            spec["used_as"] = target.used_as
        if target.shapes:
            spec["shapes"] = target.shapes
        if self.printers is not None and target.key not in self.printers:
            spec["prints"] = False
        if self.files.get(target.key, "all") != "all":
            spec["files"] = self.files[target.key]
        varies = next((entry["varies"] for entry in (self.current.get(target.key), self.old.get(target.key))
                       if entry and entry.get("varies")), None)
        if varies:  # its commands do, from one like call to the next
            spec["varies"] = varies
        if inputs is None:
            spec.update(examples=self.o.examples, consts=target.consts)
        else:
            spec["inputs"] = inputs
            known = self.current.get(target.key) or self.unlike.get(target.key)
            if known and known.get("params"):  # the version run may name them otherwise: each value goes by its name
                spec["names"] = [p["name"] for p in known["params"]]
                spec["defaults"] = _defaults(known["params"])  # and one that a call leaves out is at that version's default
                spec["renamed"] = target.renamed
        if target.key in self.varying:
            spec["varying"] = target.key  # see _put_aside
        return spec

    @staticmethod
    def _groups(targets):
        groups: dict[tuple, list[Target]] = {}
        for t in targets:
            groups.setdefault((t.module, t.import_root), []).append(t)
        return groups.items()

    def _base_module(self, t: Target) -> tuple[str, str]:
        assert t.base_rel is not None  # asked only for functions the base has
        found = module_name(self.ws.base, t.base_rel)
        return self.lifts.get(found, found)

    @staticmethod
    def _lift(module: str, import_root: str, error: str) -> tuple[str, str] | None:
        """The import name and root to try when code imports a folder above its package by name:
        ``from app.api import x`` inside claude-tooling/app/api/ runs with claude-tooling/ on the path."""
        missing = re.match(r"(?:ModuleNotFoundError: )?No module named '(\w+)'", error)
        parts = import_root.split("/") if import_root else []
        if not missing or missing.group(1) not in parts:
            return None
        k = len(parts) - 1 - parts[::-1].index(missing.group(1))
        if not all(part.isidentifier() for part in parts[k:]):
            return None
        return ".".join(parts[k:] + [module]), "/".join(parts[:k])

    def _learn_shapes(self) -> None:
        """What a changed function reads of the parameters that say little of their values, no hint or only dict, list or Any: its inputs
        are made of that. ``total(order)`` never got past ``order["lines"]`` otherwise, in either version, and was held. Each version is
        watched in a run of its own, and what the old one reads is what your callers give (_shapes.agreed)."""
        vague = [t for t in self.targets if t.vague and not t.uses]
        if not vague:
            return
        groups: dict[tuple, list[Target]] = {}
        for t in vague:
            groups.setdefault((t.module, t.import_root, False), []).append(t)
        if any(t.in_base for t in vague) and self._export_base():
            for t in vague:
                if t.in_base:
                    groups.setdefault((*self._base_module(t), True), []).append(t)
        read: dict[tuple, dict] = {}  # (function, whether its old version) -> {parameter: what that reads of it}

        def watch(module: str, import_root: str, old: bool) -> None:
            group = groups[module, import_root, old]
            specs = [{"qualname": t.qualname, "call_timeout": self.o.call_timeout, "watch": t.consts.get("str", [])} for t in group]
            for _ in range(2):  # again where your code imports it from the folder above its package (_lift)
                out = self._run_harness(self._job(module, self._paths(self.root, import_root), specs, old=old))
                lifted = self._lift(module, import_root, _last_line(out["error"]["detail"])) if out["error"] else None
                if lifted is None:
                    break
                module, import_root = lifted
            for t in group:
                read[t.key, old] = (out["targets"].get(t.qualname) or {}).get("shapes") or {}

        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            list(pool.map(lambda key: watch(*key), list(groups)))
        for t in vague:
            now = {was: name for name, was in t.renamed.items()}
            new, old = read.get((t.key, False), {}), {now.get(name, name): seen for name, seen in read.get((t.key, True), {}).items()}
            t.shapes = {name: _shapes.agreed(old[name], new[name], t.fresh) if name in old and name in new else old.get(name) or new[name]
                        for name in {**new, **old}}

    def _run_current(self) -> None:
        for (module, import_root), group in self._groups(self.targets):
            lines = self._lines_to_trace(group)
            searches = {t.key: self._search_for(t, lines) for t in group}
            specs = [self._spec(t, repeat=25, seeds=self.seeds.get(t.key, []), replay=self.replays.get(t.name, []),
                                trace_lines=lines, laws=not t.uses, **searches[t.key]) for t in group]
            out, module, import_root = self._load(group, specs)
            if out.get("error"):
                self._not_imported(module, import_root, group, out["error"])
                continue
            if out.get("ended"):
                self.note(f"{module}: after a call that hung, the module no longer imported when llmproof's harness "
                          f"started again ({out['ended']}), so it kept what the runs before had found")
            for qualname, index, why in out.get("died", []):
                if index >= len((out["targets"].get(qualname) or {}).get("inputs") or [None] * (index + 1)):
                    self.note(f"{module}.{qualname}: the search for inputs that run its changed lines ended "
                              f"llmproof's harness itself ({why}); it kept the inputs it had")
                    continue
                if index >= 0:  # a function whose setup ended it is noted as skipped, with why
                    self.note(f"{module}.{qualname}: input {index + 1} ended llmproof's harness itself ({why}); that "
                              "call was left out, and the rest ran again")
            for t in group:
                entry = out["targets"].get(t.qualname)
                if entry is None:
                    self.note(f"{t.name} not checked: calls of the functions before it in {t.rel} kept hanging, and "
                              "the harness stopped before reaching it")
                    self.incomplete.add(t.key)  # the next run of the session checks it
                    continue
                if entry.get("unfinished"):
                    self.incomplete.add(t.key)
                done = [o["k"] for o in entry["outcomes"] if o is not None]
                if len(done) < len(entry["outcomes"]):
                    slow = entry.get("budget_hit") and "timeout" not in done
                    self.note(f"{t.name}: tried on {len(done)} of {len(entry['outcomes'])} inputs; the rest were left out, " + (
                              f"as its calls are slow: they took the {self.o.function_budget:g} s it has" if slow else "after calls that kept hanging"))
                if t.uses and (entry["status"] != "ran" or entry.get("nondeterministic")):
                    self.skipped[t.key] = entry.get("reason") or "it gives different results for the same input"
                elif entry["status"] != "ran":
                    self.note(f"skipped {t.name}: {entry.get('reason')}")
                elif entry.get("nondeterministic"):
                    self.unlike[t.key] = entry  # compared call by call, or but for what differs (_compare_in_order)
                    self._index_reach(t, entry, lines)
                else:
                    self.current[t.key] = entry
                    self._count_search(entry.get("searched"), bool(searches.get(t.key)))
                    self._index_reach(t, entry, lines)
                    self.result.stats.inputs += sum(1 for o in entry["outcomes"] if o and o["k"] != "skip")
        self._count_checked()

    def _load(self, group: list[Target], specs: list[dict], **job) -> tuple[dict, str, str]:
        """The harness run on a module of yours, from the folder above its package when your code imports it from there
        (_lift): what it gave, and the name and the root it imported with, which each target in ``group`` now has."""
        module, import_root = group[0].module, group[0].import_root
        out = self._harness(dict(self._job(module, self._paths(self.root, import_root), specs), **job))
        lifted = self._lift(module, import_root, _last_line(out["error"]["detail"])) if out.get("error") else None
        if lifted:
            again = self._harness(dict(self._job(lifted[0], self._paths(self.root, lifted[1]), specs), **job))
            if not again.get("error"):
                self.lifts[(module, import_root)] = lifted
                for t in group:
                    t.module, t.import_root = lifted
                return again, *lifted
        return out, module, import_root

    def _not_imported(self, module: str, import_root: str, group: list, error: dict, alone: bool = False) -> None:
        """Keep why a module doesn't import, for a finding (_import_regressions), and say it in a note."""
        lost = _Unloaded(module, import_root, group, error["detail"], error["lacks"], error["elsewhere"], error["own"], alone)
        self.import_errors.append(lost)
        if group[0].qualname or not group[0].uses:  # of an untouched module, the finding says it
            self.note(f"could not {'compile' if group[0].key in self.scripts else 'import'} {module}: {_last_line(lost.detail)}"
                      f"{_raised_at(lost.detail, self.root)}" + (f". It needs {self._without([lost.lacks])}" if lost.lacks else ""))

    def _only_defines(self, t: Target) -> bool:
        """Whether a module only defines things as it loads, and did before the change."""
        try:
            texts = [(self.root / t.rel).read_text(encoding="utf-8")]
            if t.in_base:
                texts.append(gitdiff.show(self.root, self.base.sha, t.base_rel or t.rel))
            return all(map(callers_mod.only_defines, texts))
        except (OSError, SyntaxError, ValueError, gitdiff.GitError):
            return False

    def _import_modules(self) -> None:
        """See whether each changed module with nothing in it to call still imports, as _run_current sees of the others:
        one that another file of yours imports, or that only defines things, as importing a script would run it. A script
        that no longer parses is compiled instead, which runs nothing. A new file with no function in it is seen to the same way."""
        for (module, import_root), (higher, root) in list(self.lifts.items()):
            for t in self.modules:  # found while its neighbours ran: your code imports them all from there
                if t.import_root == import_root:
                    t.module, t.import_root = higher[: -len(module)] + t.module, root
        left = [*(t for t in self.modules if t.reason != DELETED), *self.added[:_MOST_ADDED]]
        if len(self.added) > _MOST_ADDED:
            self.note(f"loaded {_MOST_ADDED} of the {len(self.added)} new files with no function in them, to see that each does")
        if not left:
            return
        files = [*seeds_mod.source_files(self.root), *seeds_mod.test_files(self.root, "conftest.py", _MAX_SCANNED)]
        used = [(use.name, use.rel) for use in uses_mod.users(self.root, {t.module for t in left}, files)]
        for t in left:
            alone = not t.uses and not any(name == t.module and rel != t.rel for name, rel in used)
            if alone and t.reason == UNPARSED:
                self.scripts.add(t.key)
            elif alone and not self._only_defines(t):
                continue
            out, module, import_root = self._load([t], [], compile=t.key in self.scripts)
            if out.get("error"):
                self._not_imported(module, import_root, [t], out["error"], alone and t.key not in self.scripts)

    def _count_checked(self) -> None:
        """Count the functions checked: those with an input llmproof could judge, which one that reached for another
        machine isn't (_harness.Away), nor one that went without something this machine lacks (lacks.py), unless what it
        does without it is proven to have changed."""
        proven = {c.target.key for c in self.candidates}
        self.result.stats.functions = len(self.in_order) + sum(
            1 for key in self.current if key not in self.in_order
            and (key in proven or not self._all_out(key) and self.compared.get(key) != 0))

    @staticmethod
    def _ran(entry: dict | None) -> list[tuple[int, dict]]:
        """The inputs a function ran on, by number, each with what it did."""
        return [(i, o) for i, o in enumerate((entry or {}).get("outcomes") or []) if o and (o["k"] != "skip" or "away" in o)]

    def _all_out(self, key: str) -> bool:
        """Whether each input the function ran on reached for another machine, or for something this one lacks: what it did
        says nothing of the function. Unless what it asked other programs for does (_on_commands)."""
        tried = self._ran(self.current[key])
        return bool(tried) and all("away" in o or o.get("lacks") for _, o in tried) and not self._on_commands(key)

    def _on_commands(self, key: str) -> dict[int, list]:
        """The inputs on which the two versions were compared by the programs they asked for, and by nothing else: what one of
        them did rests on what a program would have said (outcomes.missing). By number, each with what that is."""
        olds, found = (self.old.get(key) or {}).get("outcomes") or [], {}
        for i, o in self._ran(self.current.get(key)):
            then = olds[i] if i < len(olds) else None
            if then and {o["k"], then["k"]} <= {"ok", "raise"} and oc.asks_otherwise(then, o) is not None:
                lost = oc.missing(then, o)
                if lost and all(kind == oc.ANSWER for kind, *_ in lost):
                    found[i] = lost
        return found

    def _why_out(self, left: list[dict], needs: str) -> str:
        """Why these inputs were left out, for a note, each for reaching for another machine or for what this one lacks."""
        away, without = [o for o in left if "away" in o], [o["lacks"] for o in left if o.get("lacks")]
        return " or ".join(([_reached_for(_named(away))] if away else []) + ([f"{needs} {self._without(without)}"] if without else []))

    def _note_left_out(self, failed: dict[str, str]) -> None:
        """Say which inputs were left out of every proof. Each reached for another machine, as only llmproof's network block
        made it end as it did (_harness.Away), or went without something this machine lacks, which the other version never
        asked for (lacks.py). Found on 23 December 2026: a change that read a rate from an API was "proven" to change
        behaviour, and so were seven correct ones that read a variable, a file or a program's output. And say which were compared
        by the programs they ask for alone, as llmproof starts none. failed: the call whose failure each function was compared
        on (_compare_faults)."""
        proven = {c.target.key for c in self.candidates}
        for t in self.targets:
            cur, olds = self.current.get(t.key), (self.old.get(t.key) or {}).get("outcomes") or []
            tried, asked = self._ran(cur), self._on_commands(t.key)
            if asked:
                whole = len(asked) == len(tried)
                self.note(f"{t.name}: {'each input' if whole else f'{len(asked)} of {len(tried)} inputs'} llmproof tried "
                          f"need{'s' if whole else ''} {self._without(list(asked.values()))}, so only the programs "
                          f"{'it asks' if whole else 'they ask'} for were compared"
                          + (f", and what it does when {failed[t.key]}" if t.key in failed else ""))
                tried = [(i, o) for i, o in tried if i not in asked]
            if cur and self._all_out(t.key) and t.key not in proven:
                every = f"{t.name}: each input llmproof tried {self._why_out([o for _, o in tried], 'needs')}"
                self.note(f"{every}, so it was compared only on what it does when {failed[t.key]}"
                          if t.key in failed else f"skipped {every}")
                continue
            then = {i: olds[i] for i, _ in tried if i < len(olds) and olds[i]}
            out = [i for i, o in tried if "away" in o or
                   (oc.missing(o, dict(then[i], lacks=[])) if i in then else o.get("lacks"))]
            if out:
                self.note(f"{t.name}: {len(out)} of {len(tried)} inputs llmproof tried "
                          f"{self._why_out([o for i, o in tried if i in out], 'need')}, so they were left out")
            # the inputs on which the old version did, and yours never asked, can't be compared either
            usable = [(i, o) for i, o in tried if i not in out]
            gone = [then[i] for i, o in usable if i in then and ("away" in then[i] or oc.missing(then[i], dict(o, lacks=[])))]
            if gone and len(gone) == len(usable):
                self.note(f"{t.name}: on each input llmproof tried, the old version {self._why_out(gone, 'needed')}, so none "
                          "was compared")
            elif gone:
                self.note(f"{t.name}: on {len(gone)} of {len(usable)} inputs llmproof tried, the old version "
                          f"{self._why_out(gone, 'needed')}, so they were left out")

    def _note_uncompared(self) -> None:
        """Name the functions llmproof made no input for that their old version takes: each call ended in an error in both, so "held"
        would say nothing of them. They don't count as checked (_count_checked). And those it made hardly any for, by how many; and
        those no call of which ended in time."""
        proven = {c.target.key for c in self.candidates}
        for t in self.targets:
            olds = [o for o in (self.old.get(t.key) or {}).get("outcomes") or [] if o and o["k"] != "skip"]
            broke = [o for o in olds if o["k"] == "raise" and not o.get("lacks") and "away" not in o]
            compared, hung = self.compared.get(t.key), [o for o in olds if o["k"] == "timeout"]
            tried = [o for o in (self.current.get(t.key) or {}).get("outcomes") or [] if o and o["k"] != "skip"]
            if compared == 0 and tried and all(o["k"] == "timeout" for o in tried) and t.key not in proven:
                then = "in the old version too" if len(hung) == len(olds) else f"where {len(olds) - len(hung)} of the old version's ended"
                self.note(f"skipped {t.name}: each call llmproof made of it ran past its time limit ({self.o.call_timeout:g} s), {then}, "
                          "so nothing of what it does was compared (see --timeout)")
                continue
            if compared is None or compared > FEW or len(broke) + compared < len(olds) or len(broke) <= 4 * compared or t.key in proven:
                continue
            error, _ = collections.Counter(f"{o['x'][1]}: {o.get('msg') or ''}".rstrip(": ") for o in broke).most_common(1)[0]
            if compared:
                self.note(f"{t.name}: in the old version too, {len(broke)} of the {len(olds)} inputs llmproof made ended in an error ({error[:120]}), so its "
                          f"two versions were compared on {compared} only: a call in your tests shows llmproof what it takes")
            else:
                self.note(f"skipped {t.name}: in the old version too, each input llmproof made ended in an error ({error[:120]}), so it can't tell what "
                          "this function takes, and compared nothing of what it does")

    def _note_questions(self) -> None:
        """Name a question a function now puts to a program otherwise: what it does with the answer, llmproof can't see."""
        for t in self.targets:
            olds = (self.old.get(t.key) or {}).get("outcomes") or []
            for i, o in self._ran(self.current.get(t.key)):
                was, now = (oc.questions(one) for one in ((olds[i] if i < len(olds) else None) or {}, o))
                if was and now and oc.asks_otherwise({"ran": {"told": was}}, {"ran": {"told": now}}):
                    at = min(oc.parts(was, now), len(was) - 1, len(now) - 1)
                    self.note(f"{t.name}: it reads what `{oc.around(now[at], was[at])}` says, where it read what "
                              f"`{oc.around(was[at], now[at])}` says. llmproof starts neither, so it can't tell whether that changes "
                              "what it does")
                    break

    def _lines_to_trace(self, group: list) -> list | None:
        """For functions of one file, the lines each call records it runs: the file's changed lines, those a caller uses
        what is gone on (Target.aim), and the lines of the statements that hold them, to tell those no call ran. None
        where the file has none."""
        lines = {os.path.normcase(c.path): c.lines for c in self.changes}.get(os.path.normcase(group[0].rel), set())
        lines = lines.union(*(t.aim for t in group))
        if not lines:
            return None
        return sorted(set(lines).union(*(range(first, last + 1) for t in group
                                         for first, last in self._regions_of(t).values())))

    def _note_reach(self) -> None:
        """Once every input is in, the calls your tests make too: what the search found, and the changed lines no
        input ran."""
        if self.result.stats.searched:
            self.note(f"llmproof's search found inputs for {plural(self.result.stats.searched, 'changed line')} its "
                      "first inputs never ran (see --search); the old code ran on each, as on any other input")
        self._count_checked()
        self._note_unreached()

    def _count_search(self, searched: dict | None, asked: bool, again: bool = False) -> None:
        """Add what one function's search did to the stats (see _harness.search). ``again``: a second search, from
        the calls your tests make (_captured_round), for statements the first looked for: they count once."""
        stats = self.result.stats
        if searched:
            stats.searched += searched.get("reached", 0)
            stats.search_tries += searched.get("tries", 0)
            if not again:
                stats.search_goals += searched.get("lines", 0)
        elif asked and not again:
            stats.search_skipped += 1

    def _search_for(self, t: Target, lines: list | None, left: set | None = None) -> dict:
        """What the harness searches inputs for, past the first ones (see _harness.search): the statements of t's
        changed lines (``left``: only those of them), and t's own lines, which it follows. Nothing where nothing is
        traced or --search is 0."""
        goals = sorted(set(self._regions_of(t).values())) if lines and self.o.search > 0 else []
        if left is not None:
            goals = [g for g in goals if g in left]
        if not goals or t.key not in self.bodies:
            return {}
        return {"search": self.o.search, "goals": [list(g) for g in goals], "body": self.bodies[t.key]}

    def _regions_of(self, t: Target) -> dict[int, tuple[int, int]]:
        """_regions for t's changed lines, and those of its aim, read from its file once."""
        if t.key not in self.regions:
            try:
                tree = ast.parse((self.root / t.rel).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                tree = ast.Module(body=[], type_ignores=[])
            fn = next((node for name, node in mutate.functions_in(tree) if name == t.qualname), None)
            self.regions[t.key] = _regions(fn, t.changed | t.aim) if fn is not None and fn.body else {}
            if fn is not None and fn.body:
                self.bodies[t.key] = [fn.body[0].lineno, fn.end_lineno or fn.body[-1].lineno]
                self.spans[t.key] = [min([d.lineno for d in fn.decorator_list] + [fn.lineno]),
                                     fn.end_lineno or fn.lineno]
        return self.regions[t.key]

    def _missed(self, t: Target) -> set:
        """The statements of t's changed lines (their first and last lines) that none of its inputs has run: for a caller,
        those of its aim."""
        ran, lines = set(self.reach.get(t.key, {}).get("by_line", ())), t.aim if t.uses else t.changed
        return {(first, last) for line, (first, last) in self._regions_of(t).items()
                if line in lines and ran.isdisjoint(range(first, last + 1))}

    def _note_unreached(self) -> None:
        """Say which changed lines none of llmproof's inputs ran: there, a function that held was never tried."""
        missed = []
        for t in self.targets:
            if t.uses:
                continue  # _note_callers
            if t.key in self.current and not self._all_out(t.key):  # _note_left_out says why for those
                missed += [(t, first) for first in sorted({first for first, last in self._missed(t)})]
        self.result.stats.unreached = len(missed)
        if not missed:
            return
        shown = []
        for t, first in missed[:3]:
            try:
                code = (self.root / t.rel).read_text(encoding="utf-8").splitlines()[first - 1].strip()
            except (OSError, UnicodeDecodeError, IndexError):
                code = ""
            shown.append(f"{t.name}, line {first}" + (f" ({code[:57] + '...' if len(code) > 60 else code})" if code else ""))
        more = f"; and {len(missed) - 3} more" if len(missed) > 3 else ""
        self.note(f"no input llmproof tried ran {plural(len(missed), 'changed line')}, so the check says nothing about "
                  f"{'it' if len(missed) == 1 else 'them'}: {'; '.join(shown)}{more}. A test of yours that runs "
                  f"{'it' if len(missed) == 1 else 'them'} gives llmproof inputs that do")

    def _export_base(self) -> bool:
        """The base version of the project, exported once into the workspace."""
        if self.base_dir is None and not self.base_failed:
            try:
                self.left_out = self.ws.left_out = gitdiff.export_tree(self.root, self.base.sha, self.ws.base)
            except (gitdiff.GitError, OSError) as exc:
                self.note(f"could not read the base version, so behaviour was not compared: {exc}")
                self.base_failed = True
                return False
            self.base_dir = self.ws.base
        return self.base_dir is not None

    def _project_module(self, name: str, import_root: str) -> bool:
        top = name.split(".")[0]
        folder = self.root / import_root
        return (folder / top).is_dir() or (folder / f"{top}.py").is_file()

    def _import_regressions(self) -> None:
        """A changed module that no longer imports is a behaviour change: when its old version imports
        here, or when what the import fails on is something the change deleted. Changed modules that fail on the same
        line for the same reason (a package __init__ they all import) are one finding, the first: the notes name each.
        One the change adds has no old version, and is a crash where it can load on no machine: what it needs is on none
        (absent.py), or its own code is wrong (_harness._not_loaded)."""
        proven: set = set()
        for lost in self.import_errors:
            module, import_root, group, detail = lost.module, lost.import_root, lost.targets, lost.detail
            before = next((c.old_path for c in self.changes if c.path == group[0].rel), None)  # a new function, in an old file
            olds = [t for t in group if t.in_base] or ([dataclasses.replace(group[0], base_rel=before)] if before else [])
            error = _last_line(detail)
            missing = re.match(r"(?:ModuleNotFoundError: )?No module named '([\w.]+)'", error)
            unparsed = group[0].reason == UNPARSED  # a new file that doesn't parse is broken whatever came before it
            gone = "" if unparsed else self._not_there(module, import_root, detail)
            own = lost.own and not olds
            if not (olds or unparsed or gone or own) or (
                    missing and not gone and not own and not self._project_module(missing.group(1), import_root)):
                continue  # a package that isn't installed here, or new code this machine lacks something for
            frames, where = _frames(detail, self.root), _frame(detail, self.root)
            if where is None or not self._export_base() or own and where[0] not in self.touched or \
                    lost.elsewhere and not oc.in_project(str(frames[-1][0]), self.root):
                continue  # raised by a file the change never touched, or outside your project, where this machine may be why
            script, old = group[0].key in self.scripts, None
            if olds:
                base_module, base_root = self._base_module(olds[0])
                then = self._harness(dict(self._job(base_module, self._paths(self.root, base_root), [], old=True),
                                          compile=script))
                old = then["error"]
                if not old and any(lack not in then["loaded"] for lack in lost.lacks):
                    continue  # it needs something this machine lacks, which its old version never asked for
            deleted = self._deleted_by_change(error, import_root)
            if old and not deleted:
                why = f"{_last_line(old['detail'])}{_raised_at(old['detail'], self.root)}"
                self.old_import_errors[module] = why
                self.note(f"{module} no longer imports, but its old version doesn't import here either, so llmproof "
                          f"can't tell whether the change broke it ({why})")
                continue
            if (error, where) in proven:
                continue
            proven.add((error, where))
            if group[0].reason == ADDED:
                self.modules.append(group[0])
                self.scope.append(group[0])
            name, _, message = error.partition(": ")
            exc_module, _, exc_name = name.rpartition(".")
            now = {"k": "raise", "x": [exc_module or "builtins", exc_name], "msg": message}
            forgot = bool(olds) and bool(olds[0].uses) and where[0] == olds[0].rel and where[1] in olds[0].aim
            self.candidates.append(_Candidate(
                "caller" if forgot else "changed" if olds else "crash", olds[0] if olds else group[0],
                {"module": module, "qualname": "", "kind": "import", "params": []}, [],
                {"k": "ok", "r": {"v": None}} if olds else now, now if olds else None,
                line=where[1], suspect=self._line(where[0], where[1]),
                extra={"import": module, "error": error, "differs": 1, "compared": 1, "deleted": deleted, "absent": gone,
                       "script": script, "old_error": _last_line(old["detail"]) if old else None}))

    def _not_there(self, module: str, import_root: str, detail: str) -> str:
        """What a module that didn't import needs that isn't there, on any machine (absent.py), as a finding says it. ""
        where something else may be why, or where a file the change didn't touch is the one that needs it."""
        error, where, frames = _last_line(detail), _frame(detail, self.root), _frames(detail, self.root)
        if where is None or where[0] not in self.touched or not oc.in_project(str(frames[-1][0]), self.root):
            return ""
        return absent.yours(self.root, error, import_root, where[0], module) or \
            absent.not_asked_for(self.root, error, self.touched, self._installed)

    def _installed(self, names: list[str]) -> set[str]:
        """Which of these packages the Python that runs your code has: looked up, never imported."""
        if not names:
            return set()
        out_file, cwd = self.ws.file("harness-out"), self.ws.scratch()
        job = {"find": names, "paths": [str(self.root)], "sandbox": str(cwd), "out": str(out_file), "module": "", "targets": []}
        sandbox.run([self.python, str(self.ws.harness), str(self.ws.file("harness-job", job))], cwd, self.ws.env(), 30)
        return set((_read_out(out_file) or {}).get("found") or [])

    def _module_files(self, module: str, import_root: str) -> list[str]:
        """Where a dotted module would live in this project: pkg/mod.py or pkg/mod/__init__.py."""
        stem = "/".join(part for part in (import_root, module.replace(".", "/")) if part)
        return [f"{stem}.py", f"{stem}/__init__.py"]

    def _deleted_by_change(self, error: str, import_root: str) -> tuple[str, str] | None:
        """(name, file) when an import fails on something this change deleted: a function, class or
        value other code still imports from a module, or a whole module that is gone."""
        match = re.match(r"ImportError: cannot import name '(\w+)' from '([\w.]+)'", error)
        if match:
            name, module = match.groups()
            for rel in self._module_files(module, import_root):
                try:
                    before = _defined_names(gitdiff.show(self.root, self.base.sha, rel))
                    after = _defined_names((self.root / rel).read_text(encoding="utf-8"))
                except (gitdiff.GitError, OSError, SyntaxError, UnicodeDecodeError, ValueError):
                    continue
                if name in before and name not in after:
                    return name, rel
            return None
        match = re.match(r"(?:ModuleNotFoundError: )?No module named '([\w.]+)'", error)
        if match:
            for rel in self._module_files(match.group(1), import_root):
                if (self.ws.base / rel).is_file() and not (self.root / rel).exists():
                    return match.group(1), rel
        return None

    def _run_base(self) -> None:
        olds = [t for t in self.targets if t.in_base and t.key in self.current]
        if not olds or not self._export_base():
            return
        groups: dict[tuple, list[Target]] = {}
        for t in olds:
            groups.setdefault(self._base_module(t), []).append(t)
        for (module, import_root), group in groups.items():
            specs = [self._spec(t, inputs=self.current[t.key]["inputs"], repeat=10, leave=_not_worth(self.current[t.key]),
                                laws=_laws_broken(self.current[t.key]), first_break=True) for t in group]
            out = self._harness(self._job(module, self._paths(self.root, import_root), specs, old=True))
            if out.get("error"):
                detail = out["error"]["detail"]
                self.note(f"could not import the base version of {module}: {_last_line(detail)}{_raised_at(detail, self.root)}")
                continue
            for t in group:
                entry = out["targets"].get(t.qualname)
                if not entry or entry["status"] != "ran":
                    continue
                entry = _named_as_now(t, entry)
                if not entry.get("nondeterministic"):
                    self.old[t.key] = entry
                elif t.uses:
                    self.skipped[t.key] = "in the old version it gives different results for the same input"
                else:
                    self.unlike[t.key] = self.current[t.key]  # compared call by call, where that says something (_compare_in_order)

    def _settle_printed(self, targets: list[Target]) -> None:
        """Whether what each function prints is compared: where printing is all it does (_prints_only), as a report's is, or a program's
        main. A line that one prints on its way to something else is for whoever watches it run: what the change prints otherwise is
        said in a note, and no more. So is a line that goes to a log now."""
        printers = self.printers = self.printers or set()
        for t in targets:
            cur, old = self.current.get(t.key), self.old.get(t.key)
            if cur is None:
                continue
            pairs = [(a, b) for a, b in zip((old or {}).get("outcomes") or (), cur["outcomes"]) if a and b and
                     (a["k"], a.get("x")) == (b["k"], b.get("x")) and a["k"] in ("ok", "raise")]
            parted = [(_output(a) or "", _output(b) or "") for a, b in pairs if not oc.same_printed(_output(a), _output(b))]
            unsteady = bool(cur.get("unsteady") or (old or {}).get("unsteady"))
            logged = bool(parted) and all(_lines_gone(was, now) for was, now in parted) and self._logs(t)
            if _prints_only(old or cur) and not unsteady and not logged:
                printers.add(t.key)
                continue
            for entry in (cur, old or {}):
                for outcome in entry.get("outcomes") or []:
                    (outcome or {}).pop("out", None)
            if unsteady and _prints_only(dict(old or cur, outcomes=[dict(o, out=" ") for o in (old or cur)["outcomes"] if o])):
                self.note(f"{t.name}: what it prints differs from one call to the next with the same input (randomness, the clock, or shared "
                          "state), so that was not compared")
            elif parted and not unsteady:
                was, now = min(parted, key=lambda pair: len(pair[0]) + len(pair[1]))
                was, now = next(((x, y) for x, y in itertools.zip_longest(was.splitlines(), now.splitlines(), fillvalue="") if x != y), ("", ""))
                self.note(f"{t.name}: the change " + (
                    f"logs where the old code printed `{oc.around(was, now, 60)}`" if logged else
                    f"prints `{oc.around(now, was, 60)}` where the old code printed " + (f"`{oc.around(was, now, 60)}`" if was else "nothing")
                    if now else f"no longer prints `{oc.around(was, now, 60)}`") +
                    ". That was not counted as a change" + ("" if logged or not was else ", as printing isn't all the function does"))

    def _settle_files(self, targets: list[Target]) -> None:
        """How what each function leaves in files is compared: not at all where two like calls leave something else in them. Where the change
        also writes files that the old code never did, on inputs where the old one wrote none, only those that both write or the old
        one alone. That is said in a note, as is the first."""
        for t in targets:
            versions = [entry for entry in (self.old.get(t.key), self.current.get(t.key)) if entry]
            held = [[(o or {}).get("files") or {} for o in entry.get("outcomes") or []] for entry in versions]
            if any(entry.get("restless") for entry in versions):
                self.files[t.key] = ""
                self.note(f"{t.name}: what it writes to files differs from one call to the next with the same input (randomness, the clock, or "
                          "shared state), so that was not compared")
                for entry in versions:
                    for outcome in entry.get("outcomes") or []:
                        (outcome or {}).pop("files", None)
            elif len(versions) == 2:
                known = {name for files in held[0] for name in files}
                more = {name: None for was, now in zip(*held) for name in now if name not in was and name not in known}
                if more:
                    self.files[t.key] = "adds"
                    for outcome in versions[1]["outcomes"]:
                        if outcome and outcome.get("files"):
                            outcome["adds"] = True
                    self.note(f"{t.name}: the change also writes {', '.join([*more][:3])}{' and others' if len(more) > 3 else ''}, which the old "
                              "code never did on the inputs tried. That was not counted as a change")

    def _logs(self, t: Target) -> bool:
        """Whether a line the change wrote in a function hands something to a log."""
        try:
            lines = (self.root / t.rel).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return False
        return any(_TO_A_LOG.search(lines[number - 1]) for number in t.changed if number <= len(lines))

    # ---------------------------------------------------------------- findings from behaviour

    def _meta(self, t: Target, entry: dict) -> dict:
        """What render.call needs of a function, for a call that both versions take: an argument is left out of it only where the old
        version has a default for it too, and where that is no default of the moment, which the next run would find another."""
        old = self._versions(t.key)[0] or None
        olds = {p["name"]: p for p in (old or {}).get("params") or ()}
        params = [dict(p, default=None) if (olds.get(p["name"], p).get("default") is None or p.get("moment"))
                  and (old is None or p["name"] in olds) else p for p in entry["params"]]
        if old and t.renamed:  # passed by their place, which both versions know, as is what stands before them
            upto = max((i for i, p in enumerate(params) if p["name"] in t.renamed), default=-1)
            params = [dict(p, kind="POSITIONAL_ONLY") if i <= upto and p["kind"] == "POSITIONAL_OR_KEYWORD" else p for i, p in enumerate(params)]
        at = _moved([*olds.values()], params) if olds else None
        if at is not None:  # from there on each goes by its name, which says the same to both
            names = {p["name"] for p in params if p["kind"] == "POSITIONAL_OR_KEYWORD"} - {p["name"] for p in params[:at]}
            params = [dict(p, kind="KEYWORD_ONLY") if p["name"] in names else p for p in params]
        return {"module": t.module, "qualname": t.qualname, "kind": entry["kind"], "params": params, "awaits": _awaits(entry, old),
                "streams": any(o and o["k"] == "ok" and "it" in o["r"] for o in entry["outcomes"])}

    def _versions(self, key: str) -> tuple[dict, dict]:
        """What each version of a function did, the old one and the new one, also of one that was compared call by call (_compare_in_order)."""
        return self.old.get(key) or self.in_order.get(key) or {}, self.current.get(key) or self.unlike.get(key) or {}

    def _new_defaults(self, c: _Candidate) -> list[tuple[str, dict, dict]]:
        """The parameters a finding's call leaves out whose default the change altered: (name, what it was, what it is)."""
        was = _defaults(self._versions(c.target.key)[0].get("params") or [])
        return [(p["name"], was[p["name"]], recipe) for p, recipe in zip(c.meta.get("params") or (), c.row)
                if p.get("default") is not None and json.dumps(recipe, sort_keys=True) == json.dumps(p["default"], sort_keys=True)
                and p["name"] in was and json.dumps(was[p["name"]], sort_keys=True) != json.dumps(recipe, sort_keys=True)] \
            + self._new_defaults_within(c)

    def _new_defaults_within(self, c: _Candidate) -> list[tuple[str, dict, dict]]:
        """The same of the objects in it: what each of your classes gives an argument that the call leaves out (_harness.left_out)."""
        then, now = (version.get("made") or {} for version in self._versions(c.target.key))
        found: dict[str, tuple[str, dict, dict]] = {}

        def look(recipe) -> None:
            if isinstance(recipe, list):
                for one in recipe:
                    look(one)
            elif isinstance(recipe, dict):
                if len(recipe) == 1 and isinstance(recipe.get("new"), list):
                    module, name, given = recipe["new"]
                    was, own = (version.get(f"{module}:{name}") or {} for version in (then, now))
                    found.update({f"{name}.{arg}": (f"{arg} of {name}", json.loads(was[arg]), json.loads(own[arg])) for arg in own
                                  if arg not in given and was.get(arg, own[arg]) != own[arg]})
                for one in recipe.values():
                    look(one)

        look(c.row)
        return list(found.values())

    @staticmethod
    def _pick(rows: list, indices, render_one, prefer: Callable | None = None) -> int | None:
        """The simplest input among ``indices`` whose test can be written as plain Python."""
        def order(i):
            return (0 if prefer is None or prefer(rows[i]) else 1, *simpler.weight(rows[i], rows[0]))

        for i in sorted(indices, key=order):
            try:
                render_one(i, render.Imports())
            except render.NotRenderable:
                continue
            return i
        return None

    def _compare(self) -> None:
        for t in self.targets:
            cur = self.current.get(t.key)
            if cur is None:
                continue
            if t.uses:
                self._compare_caller(t, cur)
            elif t.in_base:
                self._compare_versions(t, cur)
            elif cur.get("declared"):
                self._check_new_function(t, cur)
        said = [f"{name} raises {error}, {who}" for (name, error), who in self.expected_errors.items()]
        if said:
            more = [f"and {len(said) - 6} more"] if len(said) > 6 else []
            self.note("not counted as crashes, as your project says they are meant: " + "; ".join([*said[:6], *more]))

    @staticmethod
    def _declared(cur: dict, index: int) -> bool:
        """Whether an input's values are of the types the function's parameters declare. A call your tests make may be
        wrong on purpose (``with pytest.raises(TypeError): total("x")``): "unfit" lists those (_captured_round)."""
        return cur.get("declared", False) and index not in cur.get("unfit", ())

    def _meant(self, t: Target, cur: dict, index: int) -> str:
        """Who wrote that the function raises what it did on this input (meant.py), or "" where nobody did: of the function
        itself, or of the one of yours that raised it, whose docs excuse it as a deliberate raise there would."""
        outcome = cur["outcomes"][index]
        error, at = outcome["x"][1], outcome.get("at")
        calls = [(o["x"][1], o.get("at"), self._declared(cur, i)) for i, o in enumerate(cur["outcomes"])
                 if i in cur.get("yours", ()) and o and o["k"] == "raise"]
        said = self.meant.why(t.rel, t.qualname, error, at, calls, read=cur.get("kind") == "property")
        raiser = None if said else self.meant.at(at)
        if raiser and raiser != (t.rel, t.qualname):
            said = self.meant.why(*raiser, error, of=raiser[1])
        return said

    def _in_fresh_runs(self, *runs: tuple[Target, list, bool]) -> list[dict]:
        """What the harness says of each of these runs, (function, inputs, whether on its old version): the calls in turn, each run in a
        process of its own, where nothing that another call left is found. {} for a run that came to nothing."""
        wanted = []
        for t, rows, old in runs:
            module, import_root = self._base_module(t) if old else (t.module, t.import_root)
            place = module, tuple(self._paths(self.root, import_root)), OLD if old else None, None
            wanted.append({place: [self._spec(t, inputs=rows, keeps=True)]})
        entries = [out.get(t.qualname) or {} for out, (t, _, _) in zip(self._replay(*wanted), runs)]
        return [_named_as_now(t, entry) if entry.get("status") == "ran" else {} for entry, (t, _, _) in zip(entries, runs)]

    def _compare_in_order(self) -> None:
        """Take up the changed functions that give something else for the same input a second time (self.unlike), in either version: no input
        alone says anything of them. Each version makes the same calls in the same order twice, each time in a process of its own. Where the
        two runs come to the same, neither chance nor the clock is why its results differ, but what one call leaves for the next, and the two
        versions are compared call by call (_call_by_call). Otherwise all but what differs from call to call is compared (_but_for)."""
        unlike = sorted((t for t in self.targets if t.key in self.unlike), key=lambda t: not t.in_base)
        taken, done = [t for t in unlike if not t.in_base or self._export_base()][:UNSTEADY], set()
        if taken and not self._out_of_time():
            ended = {t.key: [row for row, o in zip(self.unlike[t.key]["inputs"], self.unlike[t.key]["outcomes"]) if o and o["k"] != "timeout"] for t in taken}
            calls = [(t, [row for row in ended[t.key][:IN_ORDER] for _ in "ab"]) for t in taken]
            news, olds = self._twice(calls, old=False), self._twice([(t, rows) for t, rows in calls if t.in_base], old=True)
            for t, rows in calls:
                now, before = news.get(t.key), olds.get(t.key)
                if now and (before or not t.in_base) and (before and self._call_by_call(t, rows, now, before) or self._but_for(t, now, before)):
                    done.add(t.key)
        for t in unlike:
            if t.key in done:
                continue
            why = "gives different results for the same input (randomness, the clock, or shared state)"
            if t.key in self.current:  # the new version does the same each time
                self.compared[t.key] = 0
                self.note(f"{t.name}: its old version {why}, so what the two versions do was not compared")
            else:
                self.note(f"skipped {t.name}: it {why}")

    def _twice(self, calls: list[tuple[Target, list]], old: bool) -> dict[str, tuple[dict, dict]]:
        """What each of these functions does when it is called with these inputs in turn, in two processes of their own: {function: both runs}."""
        runs = self._in_fresh_runs(*((t, rows, old) for t, rows in calls for _ in "ab"))
        return {t.key: pair for (t, _), pair in zip(calls, zip(runs[::2], runs[1::2])) if all(pair)}

    def _but_for(self, t: Target, now: tuple[dict, dict], before: tuple[dict, dict] | None) -> bool:
        """Take up a function whose results differ from call to call for the clock's sake, or chance's, as any other: but for the places at
        which they do in either version, of which only what each call has alike is compared (varying.py). ``now`` and ``before`` are what like
        calls came to. False where they have nothing alike but a type."""
        likes = [calls for runs in (now, before) if runs for calls in _likes(*runs)]
        places = varying.places(likes)
        if not places or not any(varying.says(varying.masked(calls[0], places)) for calls in likes):
            return False
        cur, old = self.unlike[t.key], None
        self.varying[t.key] = places
        if before:
            module, import_root = self._base_module(t)
            out = self._harness(self._job(module, self._paths(self.root, import_root), [
                {**self._spec(t, inputs=cur["inputs"], leave=_not_worth(cur)), "prints": True}], old=True))
            old = (out.get("targets") or {}).get(t.qualname) or {}
            if old.get("status") != "ran":
                del self.varying[t.key]
                return False
            self.old[t.key] = old
        if t.key not in self.current:
            self.result.stats.inputs += sum(1 for o in cur["outcomes"] if o and o["k"] != "skip")
        cur = self.current[t.key] = {**cur, "nondeterministic": False, "outcomes": [o and varying.masked(o, places) for o in cur["outcomes"]]}
        self.note(f"{t.name}: {self._what_varies(t.key)} differs from one call to the next with the same input (the clock, a made-up id or "
                  "chance), so only what stays the same of it was compared")
        self._settle_printed([t])
        self._settle_files([t])
        if old is not None:
            self._compare_versions(t, cur)
        elif cur.get("declared"):
            self._check_new_function(t, cur)
        return True

    def _what_varies(self, key: str) -> str:
        """The places at which a function's results differ from call to call, as code would write them."""
        ways = [f"`{varying.said(way, [p['name'] for p in self.current[key]['params']])}`" for way in sorted(self.varying[key])]
        return _and_so(ways)

    def _call_by_call(self, t: Target, rows: list, now: tuple[dict, dict], before: tuple[dict, dict]) -> bool:
        """Compare what the two versions did of the calls ``rows``, made in this order twice (_twice). False where that says nothing."""
        rows, cur, old = min((_steady(rows, *runs) for runs in (now, before)), key=len), now[0], before[0]
        if not rows:
            return False
        usable = self._comparable(old, dict(cur, inputs=rows))
        if usable is None:
            self.note(f"{t.name}: its parameters changed, so old and new behaviour were not compared")
            return True
        if len(usable) < len(rows):  # the others are no calls that both versions take: they are to leave nothing behind either
            rows = [rows[i] for i in usable]
            cur, old = self._in_fresh_runs((t, rows, False), (t, rows, True))
        pairs = list(zip(old.get("outcomes") or [], cur.get("outcomes") or []))
        verdicts = [self._same(a, b, self._declared(cur, i)) for i, (a, b) in enumerate(pairs)]
        compared = sum(1 for verdict in verdicts if verdict is not None)
        if not compared:
            return False
        self.compared[t.key], self.in_order[t.key] = compared, old
        self.result.stats.inputs += len(rows)
        meta = self._meta(t, cur)
        diffs = self._without_crashes(t, meta, rows, pairs, [i for i, verdict in enumerate(verdicts) if verdict is False], compared)
        said = f"{t.name}: its results depend on the calls before, so llmproof made the same {plural(len(rows), 'call')} in the same order on both versions"
        if not diffs:
            self.note(f"{said}, which did the same. It planted no bugs in it")
            return True
        found = self._earlier(t, meta, rows[:diffs[0]], rows[diffs[0]], self._declared(cur, diffs[0]))
        if found is None:
            self.note(f"{said}. Call {diffs[0] + 1} did otherwise on the change, but llmproof found no short run of calls that shows it")
            return True
        was, does, earlier, kept = found
        self.candidates.append(_Candidate("changed", t, meta, rows[diffs[0]], was, does, _arg_changes(was, does), line=t.lineno, extra={
            "differs": len(diffs), "compared": compared, "unit": "call", "earlier": earlier, "kept": kept}))
        return True

    def _earlier(self, t: Target, meta: dict, rows: list, last: list, declared: bool) -> tuple[dict, dict, list, list] | None:
        """The fewest calls after which ``last`` does otherwise than on the old version, of those made before it (``rows``): (what it did,
        what it does, those calls, what the last of them changed for it). Each try is a run of its own on both versions: first the call
        alone, then after itself, then after each of the calls that have the most arguments in common with it, then after halves of them all."""
        def tried(*lists: list) -> tuple | None:
            runs = self._in_fresh_runs(*((t, [*calls, last], old) for calls in lists for old in (True, False)))
            for calls, was, now in zip(lists, runs[::2], runs[1::2]):
                olds, news = was.get("outcomes") or [None], now.get("outcomes") or [None]
                if len(olds) != len(news) or not all(o and o["k"] == "ok" for o in (*olds[:-1], *news[:-1])) or any(
                        DICE in o.get("keeps", ()) for o in (*olds, *news) if o) or self._same(olds[-1], news[-1], declared) is not False:
                    continue
                try:
                    imp = render.Imports()
                    render.earlier(meta, calls, imp)
                    render.body(meta, last, olds[-1], imp, _arg_changes(olds[-1], news[-1]))
                except render.NotRenderable:
                    continue
                return olds[-1], news[-1], calls, news[-2].get("keeps") or [] if calls else []
            return None

        others = [json.loads(text) for text in dict.fromkeys(map(json.dumps, rows)) if text != json.dumps(last)]
        near = sorted(others, key=lambda row: (-sum(a == b for a, b in zip(row, last)), simpler.weight(row, others[0])))
        tries = [[], [last], *([row] for row in near[:10])]
        for n in range(0, len(tries), 4):
            found = tried(*tries[n:n + 4])
            if found or self._out_of_time():
                return found
        some = rows
        while len(some) > 1 and not self._out_of_time():
            found = tried(some[len(some) // 2:], some[:len(some) // 2])
            if found is None or len(found[2]) <= 3:
                return found
            some = found[2]
        return None

    def _came_of_earlier(self, c: _Candidate, rel: str) -> bool:
        """Whether a difference that a finding's test doesn't show, as it passes on your code, came of the calls llmproof made before it (a
        cache that knows half its key). Then the finding, and its test, make those first."""
        return c.kind == "changed" and self.why_dropped.get(rel, "").startswith("passed on your code") and self._after_earlier(c)

    def _alone(self, asked: list[_Candidate]) -> None:
        """A change the task asked for gets no test, so nothing has shown yet that its call does what is said of it when it is the only one.
        Each is made in a process of its own, on both versions. Where that shows no change, one that takes other calls is told with them."""
        asked = [c for c in asked if c.extra.get("diffs") and c.target.key in self.current][:UNSTEADY]
        runs = self._in_fresh_runs(*((c.target, [c.row], old) for c in asked for old in (True, False))) if asked else []
        for c, was, now in zip(asked, runs[::2], runs[1::2]):
            old, new = (run.get("outcomes") or [None] for run in (was, now))
            if old[0] and new[0] and oc.same_outcome(old[0], new[0], True) is True:
                self._after_earlier(c)

    def _after_earlier(self, c: _Candidate) -> bool:
        """Show a change by the calls it takes: False where llmproof finds none that show it."""
        if not c.extra.get("diffs") or self._out_of_time():
            return False
        cur, first = self.current[c.target.key], min(c.extra["diffs"])
        found = self._earlier(c.target, c.meta, cur["inputs"][:first], cur["inputs"][first], self._declared(cur, first))
        if found is None:
            return False
        c.row, (c.expect, c.other, c.extra["earlier"], c.extra["kept"]) = cur["inputs"][first], found
        c.check_args = _arg_changes(c.expect, c.other)
        c.extra.pop("crash", None)
        return True

    @staticmethod
    def _comparable(old: dict, cur: dict) -> list | None:
        """Inputs on which the old and new versions can be compared, or None if they cannot.

        Same parameters: every input. Parameters added, each with a default (a common AI change), or dropped, each
        with one: the inputs that leave the new ones at their defaults, which the old version, called without them,
        must handle the same way. The old version is handed each value by its parameter's name (_harness.fit_rows),
        so a parameter added before **kwargs is no obstacle; one added before others passed by place is, as callers
        that pass them by place would now give different ones (and so is one that changed into *args or **kwargs).
        """
        if old.get("replaced"):
            return None
        olds = {p["name"]: p for p in old["params"]}
        params, rows = cur["params"], cur["inputs"]
        then, now = _places(old["params"]), _places(params)
        shared = [name for name in now if name in then]
        if any(then[n] != now[n] and {then[n], now[n]} & {"*", "**"} for n in shared):
            return None  # *args or **kwargs in one version and not the other: a value of another shape
        if list(olds) == list(now):
            return list(range(len(rows)))
        extra = [(j, p) for j, p in enumerate(params) if p["name"] not in olds]
        if any(p.get("default") is None for p in [*(p for _, p in extra), *(p for n, p in olds.items() if n not in now)]):
            return None
        if any(then[n] != now[n] and "POSITIONAL_ONLY" in (olds[n]["kind"], params[at]["kind"]) for at, n in enumerate(now) if n in then):
            return None  # one that no call can pass by name reaches another parameter now; the rest go by name (_meta)
        return [i for i, row in enumerate(rows)
                if all(json.dumps(row[j], sort_keys=True) == json.dumps(p["default"], sort_keys=True)
                       for j, p in extra)]

    def _own_file(self, module: str) -> str | None:
        """The file of a module of yours, by the name your changed code imports it by. None for one of a library's."""
        if module not in self.own_files:
            roots = dict.fromkeys([*(t.import_root for t in self.targets), ""])
            names = ("/".join([*filter(None, [root]), *module.split(".")]) + end for root in roots for end in (".py", "/__init__.py"))
            self.own_files[module] = next((rel for rel in names if (self.root / rel).is_file()), None)
        return self.own_files[module]

    def _yours(self, module: str) -> bool:
        return self._own_file(module) is not None

    def _same(self, was: dict | None, now: dict | None, declared: bool) -> bool | None:
        """outcomes.same_outcome, where what only an object itself can see is no difference (outcomes.only_inside)."""
        same = oc.same_outcome(was, now, declared)
        return True if same is False and was and now and oc.only_inside(was, now, declared, self._yours) else same

    @staticmethod
    def _laid_alike(old: dict, cur: dict) -> bool:
        """Whether the old version's parameters are the new version's first ones: an input for the new version, cut
        short, is one for the old (the calls in a sequence are handed over so)."""
        names = [p["name"] for p in cur["params"]]
        return names[:len(old["params"])] == [p["name"] for p in old["params"]]

    def _compare_versions(self, t: Target, cur: dict) -> None:
        old = self.old.get(t.key)
        if old is None:
            return
        usable = self._comparable(old, cur)
        if usable is None:
            self.note(f"{t.name}: its parameters changed, so old and new behaviour were not compared")
            return
        meta, rows = self._meta(t, cur), cur["inputs"]
        then = {p["name"] for p in old["params"]}
        new = [i for i, p in enumerate(cur["params"]) if p["name"] not in then]
        if new:
            added = ", ".join(cur["params"][i]["name"] for i in new)
            self.note(f"{t.name}: compared on calls that leave the new parameter(s) {added} at their defaults")

        def trimmed(outcome):  # the old version never saw the new parameters, so their state is not compared
            if outcome and outcome.get("m") and new:
                outcome = dict(outcome, m={k: v for k, v in outcome["m"].items() if int(k) not in new})
            return outcome

        allowed = set(usable)
        pairs = [(trimmed(a), trimmed(b)) for a, b in zip(old["outcomes"], cur["outcomes"])]
        verdicts = [oc.same_outcome(a, b, self._declared(cur, i)) if i in allowed else None for i, (a, b) in enumerate(pairs)]
        ended, made_up = self._ended_short(t, cur, pairs, [i for i, v in enumerate(verdicts) if v is False])
        verdicts = [None if i in ended else v for i, v in enumerate(verdicts)]
        # What only an object itself can see is no change yet: the calls on it after this one tell (_compare_sequences)
        self.inside[t.key] = inside = [i for i, v in enumerate(verdicts) if v is False and oc.only_inside(*pairs[i], self._declared(cur, i), self._yours)]
        verdicts = [True if i in inside else v for i, v in enumerate(verdicts)]
        if t.guessed and False in verdicts and True not in verdicts:  # another thing has its place now
            old["replaced"] = True
            self.note(f"{t.name}: {_and_so([f'`{was}`' for was in t.renamed.values()])} gave way to {_and_so([f'`{name}`' for name in t.renamed])}, and no input "
                      "gives what it gave, so old and new behaviour were not compared")
            return
        self._note_fresh(t, cur, ended, made_up, self._note_elsewhere(t, cur, pairs, verdicts))
        usable = [i for i in usable if i not in ended]
        diffs = [i for i, v in enumerate(verdicts) if v is False]
        self.compared[t.key] = sum(1 for v in verdicts if v is not None)
        self.changed_inputs[t.key] = set(diffs)
        # A law can break where no input's own result changed: f(x) as before, f(f(x)) not.
        self._compare_laws(t, old, cur, usable, meta, added=[p["name"] for p in old["params"]] != [p["name"] for p in
                                                                                             cur["params"]])
        diffs = self._without_crashes(t, meta, rows, pairs, diffs, self.compared[t.key])
        if not diffs:
            return
        # Where it now raises by accident on an input the old version returned on, and whose values llmproof didn't
        # guess (see _trusted): shown first, and kept even when the task asks to change the function (_apply_intent)
        crashes = [i for i in diffs if oc.crashes_where_it_returned(*pairs[i], self.root) and self._trusted(t, cur, i)
                   and not self._meant(t, cur, i)]
        pick = self._pick(rows, crashes or diffs, lambda i, imp: render.body(meta, rows[i], pairs[i][0], imp,
                                                                             _arg_changes(*pairs[i])))
        if pick is None and crashes:
            pick = self._pick(rows, diffs, lambda i, imp: render.body(meta, rows[i], pairs[i][0], imp,
                                                                      _arg_changes(*pairs[i])))
        if pick is None:
            self._note_unwritten(t, cur, pairs, diffs)
            return
        before, now = pairs[pick]
        self.candidates.append(_Candidate(
            "changed", t, meta, rows[pick], before, now, _arg_changes(before, now), line=t.lineno,
            extra={"differs": len(diffs), "compared": self.compared[t.key], "diffs": diffs,
                   "crash": len(crashes) if pick in crashes else 0, "unfit": pick in cur.get("unfit", ())}))

    def _note_unwritten(self, t: Target, cur: dict, pairs: list, diffs: list[int]) -> None:
        """Say that the versions differ where no test can show it, as the values that do can't be written as Python: never counted."""
        rows, meta = cur["inputs"], self._meta(t, cur)
        i = min(diffs, key=lambda i: simpler.weight(rows[i], rows[0]))
        before, now = pairs[i]
        before, now = _describe_pair(before, now, meta["params"])
        with contextlib.suppress(render.NotRenderable):
            call = render.spoken(meta, rows[i])
            self.note(f"{t.name}: does something else on {len(diffs)} of the {plural(self.compared[t.key], 'input')} compared, which llmproof can't "
                      f"write as a test. " + (f"One is {call}." if before == now else f"{call} {before} before, and {_present(now)} now."))

    def _ended_short(self, t: Target, cur: dict, pairs: list, diffs: list[int]) -> tuple[set[int], list]:
        """The inputs on which the new version ended for want of what only it reads (Target.fresh). llmproof made them of what the old one
        reads, and your callers may give more by now: ``line["discount"]``, which the same change adds to each line. Unless the change made
        the name up, as far as your project shows (_made_up): then that is what it breaks. And the names it made up."""
        yours, found, made_up = set(cur.get("yours", ())), set(), []
        learnt, code = bool(t.fresh), self._code_of(t) if diffs and t.shapes else ""
        for i in diffs if t.shapes else ():
            before, now = pairs[i]
            if before["k"] == "ok" and now["k"] == "raise" and i not in yours:
                name = _name_wanted(t.fresh, now)
                if name is None:
                    name = _unlearnt(t.shapes, now, cur["inputs"][i], code)
                    t.fresh += [name] if name is not None else []
                if name is not None and self._made_up(t, name):
                    made_up.append(name)
                elif name is not None or learnt and now.get("deliberate"):
                    found.add(i)
        return found, made_up

    def _made_up(self, t: Target, name: dict) -> bool:
        """Whether a name that only the new code reads is an invention of the change's: it reads that in place of one the old code read, or of a
        class of yours the value is named after, and nothing of yours names it."""
        if name["is"] == "record":
            code = set(re.findall(r"\w+", self._code_of(t)))
            likely = any(set(re.findall(r"\w+", one)) - code for one in name["gone"])
        else:
            cls = (name["class"] or ["", ""])[1].rpartition(".")[2]
            likely = name["is"] == "object" and bool(cls) and cls.lower() == "".join(filter(str.isalnum, name["of"])).lower()
        word = str(name["name"])
        if likely and word not in self.given:
            self.given[word] = self._gives(word)
        return likely and not self.given[word]

    def _code_of(self, t: Target) -> str:
        """The lines of a changed function, as they are now."""
        try:
            lines = (self.root / t.rel).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return ""
        return "\n".join(lines[t.lineno - 1:t.end_lineno])

    def _gives(self, name: str) -> bool:
        """Whether anything of yours names this, past what the changed functions read: the code that makes the data, a test, a fixture."""
        try:
            said = gitdiff.git(self.root, "grep", "--untracked", "-z", "-I", "-n", "-w", "-F", "-e", name, "--", ".",
                               *gitdiff.not_yours([".llmproof"]))
        except gitdiff.GitError:  # its answer when nothing does
            return False
        reads = {t.rel: _lines_reading(self.root / t.rel, name) for t in self.targets}
        for hit in said.split("\n"):
            rel, _, rest = hit.partition("\0")
            line = int(rest.partition("\0")[0] or 0)
            if rel and not any(t.rel == rel and t.lineno <= line <= t.end_lineno and line in reads[rel] for t in self.targets):
                return True
        return False

    def _note_elsewhere(self, t: Target, cur: dict, pairs: list, verdicts: list) -> list[str]:
        """Say what the change tells an object by another call than the old code did (told.elsewhere): on that, the two are not compared.
        The names of the calls it makes instead."""
        moved = [found for (a, b), verdict in zip(pairs, verdicts) if verdict is None and a and b and a["k"] == b["k"] == "ok"
                 for found in [told_mod.elsewhere(a.get("m"), b.get("m"), oc.same_value)] if found]
        named = [tuple(_method(path, cur["params"]) for path in pair) for pair in dict.fromkeys(moved)]
        for was, now in named[:2]:
            self.note(f"{t.name}: the change " + (f"tells `{now}` in fewer calls what the old code told it in more" if was == now else
                                                  f"calls `{now}` where the old code called `{was}`, with all that was told") +
                      ". Whether the two come to the same, llmproof can't tell, so it did not compare that")
        return [now for _, now in named]

    def _note_fresh(self, t: Target, cur: dict, ended: set[int], made_up: list, said: list[str]) -> None:
        """Say what only the new version reads: no input had it, unless a call your tests make does. A finding says it of what the change
        made up; ``said``: what a note has told already."""
        given = json.dumps([cur["inputs"][i] for i in cur.get("yours", ())])
        told = [one for one in dict.fromkeys(_as_read(one) for one in t.fresh if one["is"] == "told") if one.strip("`()") not in said]
        if told:
            self.note(f"{t.name}: the change calls {', '.join(told[:3])}, which the old code did not. It makes nothing of what that gives, so the rest was "
                      "compared, but not this")
        names = list(dict.fromkeys(_as_read(one) for one in t.fresh if one["is"] != "told" and one not in made_up and json.dumps(one["name"]) not in given))
        if names:
            what = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
            it = "them" if len(names) > 1 else "it"
            self.note(f"{t.name}: the change reads {what}, which the old code did not. llmproof's inputs hold what the old code reads, so " + (
                f"{len(ended)} of {len(cur['inputs'])} ended there and were not compared: check that each caller gives {it}" if ended else
                f"what the change does with {it} was not tried"))

    def _without_crashes(self, t: Target, meta: dict, rows: list, pairs: list, diffs: list[int], compared: int) -> list[int]:
        """``diffs`` without the inputs on which the old version crashed by accident (outcomes.ends_a_crash). What the change made
        of them is said in the report, and is no proof."""
        broke = [i for i in diffs if self._ends_a_crash(t, pairs[i][0], pairs[i][1], rows[i])]
        fixed = [i for i in broke if pairs[i][1]["k"] == "ok" or pairs[i][1].get("deliberate")]
        pick = self._pick(rows, fixed, lambda i, imp: render.body(meta, rows[i], pairs[i][0], imp))
        if pick is not None:
            self.fixed.append(_Candidate("changed", t, meta, rows[pick], pairs[pick][0], pairs[pick][1],
                                         extra={"fixed": len(fixed), "compared": compared}))
        return [i for i in diffs if i not in broke]

    def _ends_a_crash(self, t: Target, before: dict, now: dict, row: list | None = None) -> bool:
        """Whether the change only ends a crash here. An unknown key of a table in your code is no crash (PRICES[code] says that
        the code is one of its own), and nor is an error that code of yours catches where it calls the function, or that its
        docstring still says it raises (meant.py)."""
        if self.o.strict or not oc.ends_a_crash(before, now, self.root):
            return False
        error, name = before["x"][1], t.qualname.rpartition(".")[2]
        if error == "KeyError" and (row is None or not _invented_key(before, row)):
            return False
        if (name, error) not in self.caught:
            self.caught[name, error] = callers_mod.catches(self.root, name, {error})
        return not self.caught[name, error] and not self.meant.why(t.rel, t.qualname, error, before.get("at"))

    def _compare_caller(self, t: Target, cur: dict) -> None:
        """A function the change never touched that uses what it took away (callers.py): broken where it returned on the
        old code and does something else now, on an input that ran a line it uses that on. Where the source doesn't say
        that it is what the change took (x.total(), and nothing says what x is), the failure has to. The functions that
        changed are compared by themselves, so any other difference is theirs to show."""
        old, by_line = self.old.get(t.key), (self.reach.get(t.key) or {}).get("by_line") or {}
        if old is None:
            return
        reached = {i for first, last in self._regions_of(t).values() for line in range(first, last + 1)
                   for i in by_line.get(line, ())}
        meta, rows, declared = self._meta(t, cur), cur["inputs"], cur.get("declared", False)
        pairs = list(zip(old["outcomes"], cur["outcomes"]))
        diffs = [i for i, (then, now) in enumerate(pairs) if i in reached and (then or {}).get("k") == "ok"
                 and self._same(then, now, declared) is False and _signed(t, now)]
        pick = self._pick(rows, diffs, lambda i, imp: render.body(meta, rows[i], pairs[i][0], imp, _arg_changes(*pairs[i])))
        if pick is None:
            return
        self.candidates.append(_Candidate(
            "caller", t, meta, rows[pick], *pairs[pick], _arg_changes(*pairs[pick]), line=min(t.aim),
            suspect=self._line(t.rel, min(t.aim)), extra={"differs": len(diffs), "compared": len(reached), "diffs": diffs}))

    def _note_refused(self) -> None:
        """Say which calls a changed function took and doesn't now, or takes for something else. What your project's own calls come to is
        checked where they are written (callers.py); whoever else makes one isn't there to be asked. Nobody else calls a private one."""
        for t in self.targets:
            old, cur = self.old.get(t.key), self.current.get(t.key)
            if t.uses or old is None or cur is None or any(one.uses.startswith(f"{t.name},") for one in self.targets) \
                    or any(part.startswith("_") and not part.startswith("__") for part in t.qualname.split(".")):
                continue
            if reached := _reached(old["kind"], cur["kind"], t.qualname):
                self.note(f"{t.name}: {reached}. llmproof found none in your project")
            calls, moved = _refused(old["params"], cur["params"])
            if calls:
                self.note(f"{t.name}: a call that {' or one that '.join(calls[:3])} worked with the old code and raises TypeError now. "
                          "llmproof found none in your project")
            if moved:
                self.note(f"{t.name}: a call that passes its arguments by place now {moved}. llmproof compared the versions on calls that name "
                          "them, and found none in your project that it breaks")

    def _note_callers(self) -> None:
        """Name each caller llmproof couldn't show broken by running it, where the source alone says that it is, unless
        one that breaks for the same reason is proven: that proof names the rest."""
        proven = {c.target.uses for c in self.candidates if c.kind == "caller"}
        said = []
        for t in self.targets:
            if not t.uses or not t.certain or t.uses in proven:
                continue
            if t.key in self.skipped or t.key not in self.current:
                why = f"and llmproof couldn't call it: {self.skipped.get(t.key, 'see the notes')}"
            elif self._missed(t):
                why = "and no input llmproof tried ran that line"
            else:
                continue  # it ran, and does what it did
            said.append(f"{t.name}, line {min(t.aim)}, still uses {t.uses}, {why}")
        for line in said[:5]:
            self.note(line)
        if len(said) > 5:
            self.note(f"and {plural(len(said) - 5, 'more caller')} like these, which llmproof couldn't show broken")

    def _trusted(self, t: Target, cur: dict, index: int) -> bool:
        """Whether an input's values are ones the function is known to take, not llmproof's guess: a call your
        tests made, or values of the types its parameters declare, default to, or are used as in its code."""
        row = cur["inputs"][index]
        if row in self.replays.get(t.name, []):
            return True
        params = [p for p in cur["params"] if p.get("kind") != "SELF"]
        return all(p.get("declared") or p.get("inferred") or p.get("default") not in (None, {"v": None})
                   for p in params)

    def _compare_laws(self, t: Target, old: dict, cur: dict, usable: list, meta: dict, added: bool) -> None:
        """A law the old version kept on every input it applied to (and enough of them), broken by the new version:
        a regression proven with no word of what the code should do (see _harness.law_plan). The intent doesn't set
        it aside, as it does a behaviour change: a task asks for new results, and rarely for a function that no longer
        undoes its partner or that now changes what it is handed."""
        rows = cur["inputs"]
        for law, info in sorted((cur.get("laws") or {}).items()):
            if (old.get("laws") or {}).get(law) != info or (law == "pure" and added):
                continue  # checked another way in each version; or the new parameters, which the old code never had
            seen = [(i, _law(old["outcomes"][i], law), _law(cur["outcomes"][i], law)) for i in usable]
            kept = [was for _, was, _ in seen if was in ("held", "trivial", "broke", "raised")]
            if len(kept) < LAW_MIN_INPUTS or kept.count("held") < (0 if law == "eqhash" else LAW_MIN_CHANGED) \
                    or any(was in ("broke", "raised") for was in kept):
                continue
            broken = [i for i, was, now in seen if was in ("held", "trivial") and now in ("broke", "raised")]

            def lines(i, imp, law=law, info=info):
                return render.law_lines(meta, rows[i], law, info, imp, _arg_changes(old["outcomes"][i], cur["outcomes"][i]))

            pick = self._pick(rows, broken, lines) if broken else None
            if pick is None:
                continue
            was, now = old["outcomes"][pick], cur["outcomes"][pick]
            self.candidates.append(_Candidate(
                "law", t, meta, rows[pick], was, now, _arg_changes(was, now) if law == "pure" else None,
                line=t.lineno, extra={"law": law, "info": info, "broken": len(broken), "kept": len(kept)}))

    def _compare_sequences(self) -> None:
        """What a changed method does to an object that other calls filled, what it leaves there for the calls after it, and what the calls on an
        object do that changed code made or changed, where only the object itself can see how: runs of calls on one object (inuse.py), old
        version against new."""
        classes: dict[tuple, tuple[list, list]] = {}  # (module, import root, the class's module, its name) -> (changed methods, ways to make one)
        for t in self.targets:
            cur, old = self.current.get(t.key), self.old.get(t.key)
            if not cur or not old or t.uses or self._comparable(old, cur) is None or not self._laid_alike(old, cur):
                continue
            if cur.get("kind") in ("method", "property"):
                classes.setdefault((t.module, t.import_root, t.module, t.qualname.split(".")[0]), ([], []))[0].append(t)
            for owner, cls, how in self._made(t, cur, old):
                classes.setdefault((t.module, t.import_root, owner, cls), ([], []))[1].append((t, how))
        for (module, _, owner, cls), (changed, made) in classes.items():
            t = changed[0] if changed else made[0][0]
            pool = self._steps(t, owner, cls)
            if made and pool or any(step.method.changed for step in pool.values()):
                self._class_in_use(cls, t, pool, owner, made, bool(changed))
        self._note_inside()

    def _made(self, t: Target, cur: dict, old: dict) -> list[tuple[str, str, dict]]:
        """How to make the objects that a changed function gives, or changes, and that keep something else to themselves since: each with the
        module and the name of its class. A method's own object is not among them: the runs of its class begin with that call."""
        rows, meta, found = cur["inputs"], self._meta(t, cur), []
        plain = {json.dumps(rows[i], sort_keys=True): i for i in sorted(self.inside.get(t.key, ()), key=lambda i: simpler.weight(rows[i], rows[0]))}
        for row in inuse.varied([rows[i] for i in plain.values()]):
            i = plain[json.dumps(row, sort_keys=True)]
            was, now = old["outcomes"][i], cur["outcomes"][i]
            sides = [(None, was.get("r"), now.get("r")), *((int(at), state, (now.get("m") or {}).get(at)) for at, state in (was.get("m") or {}).items())]
            for at, before, after in sides:
                for way, module, cls in apart.keepers(before, after, self._yours) if before and after else ():
                    if "." not in cls and (way or at != 0 or cur.get("kind") != "method"):
                        found.append((module, cls, {"made": {"call": meta, "row": row, "at": at, "way": way}}))
        return found

    def _steps(self, t: Target, owner: str, cls: str) -> dict[str, _Step]:
        """What runs of calls on an object of a class can call: its changed methods, on the inputs where a call of its own does what it
        did, and its other public ones, which fill the object and say what it holds. ``owner``: the module that has the class. ``t``: a changed
        function whose runs they are."""
        found: dict[str, _Step | None] = {}
        rel = self._own_file(owner) or t.rel
        targeted = {one.qualname: one for one in self.targets if one.rel == rel and one.qualname.split(".")[0] == cls}
        for one in targeted.values():
            cur, old = self.current.get(one.key), self.old.get(one.key)
            if cur and old and not one.uses and cur.get("kind") in ("method", "property") and self._laid_alike(old, cur):
                alike = set(self._comparable(old, cur) or ()) - self.changed_inputs.get(one.key, set())
                found[one.qualname.split(".")[1]] = _step(self._meta(one, cur), cur, sorted(alike), changed=True)
        others = [m for m in self._public_methods(rel, cls) if f"{cls}.{m}" not in targeted]
        if others:
            specs = [{"qualname": f"{cls}.{m}", "call_timeout": self.o.call_timeout, "budget": self.o.function_budget,
                      "examples": SIBLING_INPUTS, "consts": t.consts, "repeat": 5, "fills": True} for m in others]
            entries = self._harness(self._job(owner, self._paths(self.root, t.import_root), specs)).get("targets") or {}
            for m in others:
                entry = entries.get(f"{cls}.{m}") or {}
                if entry.get("status") == "ran" and entry.get("kind") in ("method", "property") and not entry.get("nondeterministic"):
                    meta = {"module": owner, "qualname": f"{cls}.{m}", "kind": entry["kind"], "params": entry["params"], "awaits": _awaits(entry)}
                    found[m] = _step(meta, entry, range(len(entry["inputs"])))
        return {name: step for name, step in found.items() if step is not None}

    def _class_in_use(self, cls: str, t: Target, pool: dict[str, _Step], owner: str, given: list, own: bool) -> None:
        """Runs of calls on objects of one class. Where the versions part, the run is cut to the calls that matter, and the finding is of
        the changed function that did it, as far as the lines that ran tell. ``t``: one of these. ``owner``: the module that has the class.
        ``given``: changed functions with how each makes such an object (_made). ``own``: whether methods of the class changed too."""
        methods, seed = {name: step.method for name, step in pool.items()}, f"{self.o.seed}/{t.module}.{cls}"
        made = {json.dumps(how, sort_keys=True): how for turn in itertools.zip_longest(*(
            [how for cause, how in given if cause.key == key] for key in dict.fromkeys(cause.key for cause, _ in given))) for how in turn if how}
        runs = inuse.asked(methods, [*made.values()], random.Random(seed))
        if own and any(one.changed for one in methods.values()):
            first = next(step.objects[0] for step in pool.values() if step.method.changed)
            ways = {json.dumps(how, sort_keys=True): how for step in pool.values() for how in step.objects}
            runs += inuse.runs(methods, sorted(ways.values(), key=lambda how: simpler.weight([how], [first])), random.Random(seed))
        defaults = {name: _defaults(step.meta["params"]) for name, step in pool.items()}

        def ran(inputs: list, old: bool, **more) -> list:
            """What each of these runs came to in the old version or in the new."""
            spec = {"qualname": cls, "key": f"q/{cls}", "sequence": True, "inputs": inputs, "defaults": defaults,
                    "call_timeout": self.o.call_timeout, "budget": self.o.function_budget, "owner": owner if owner != t.module else "", **more}
            module, root = self._base_module(t) if old else (t.module, t.import_root)
            out = self._harness(self._job(module, self._paths(self.root, root), [spec], old=old))
            entry = None if out.get("error") else (out.get("targets") or {}).get(spec["key"])
            return entry["outcomes"] if entry else [None] * len(inputs)

        def part(run: dict, was: dict | None, now: dict | None) -> dict | None:
            """The run up to the call whose answer differs, or with the attribute to read that does, where each call answered the same."""
            was, now = was or {}, now or {}
            if was.get("k") != "seq" or now.get("k") != "seq":
                return None
            for k, (x, y) in enumerate(zip(was["steps"], now["steps"])):
                name = run["steps"][k][0]
                same = self._same(x, y, pool[name].declared if name in pool else True)
                if not same:
                    return None if same is None or self._ends_a_crash(t, x, y) else dict(run, steps=run["steps"][:k + 1])
            ways = [place.way for place in apart.places(was["left"], now["left"])] if "left" in was and "left" in now else []
            differs = next((way[0][1] for way in ways if way and way[0][0] == "attr"
                            and not any(step[0] == "attr" and inuse.its_own(step[1]) for step in way)), None)
            return None if differs is None else dict(run, steps=[*run["steps"], [f".{differs}", []]])

        def plainest(run: dict) -> tuple:  # what a method answers says more than what an attribute holds
            return run["steps"][-1][0][0] == ".", len(run["steps"])

        both = [*zip(runs, ran(runs, True, left=True), ran(runs, False, left=True))]
        shown = sorted(filter(None, (part(*one) for one in both)), key=plainest)
        for cause in {one.key for one, _ in given} | {one.key for one in self.targets if own and one.module == owner and one.qualname.split(".")[0] == cls}:
            before = self.runs_after.get(cause, (0, 0))
            self.runs_after[cause] = before[0] + len(shown), before[1] + sum(1 for _, was, now in both if was and now and was["k"] == now["k"] == "seq")
        if not shown:
            return
        # Each is run again, twice, beside the shorter ones that the simplest of them hold, and the last call of each alone
        again = {json.dumps(run, sort_keys=True): run for run in shown[:MOST_UNLIKE]}
        simplest: dict[tuple, int] = collections.Counter()
        for run in shown[:MOST_UNLIKE]:
            kind = plainest(run)[0], frozenset(name for name, _ in run["steps"] if name in pool and pool[name].method.changed)
            simplest[kind] += 1
            for one in inuse.shorter(run, 800 if simplest[kind] <= 2 else 1):
                again.setdefault(json.dumps(one, sort_keys=True), one)
        runs = sorted(again.values(), key=plainest)
        here = [one for one in self.targets if one.rel == t.rel and one.in_base and not one.uses]
        watched = sorted({line for one in here for line in range(one.lineno, one.end_lineno + 1)})
        was, now = ran([*runs, *runs], True), ran([*runs, *runs], False, trace_lines=watched)
        parted = []  # (the run, what its last call came to in each version, the changed functions that ran)
        for i, run in enumerate(runs):
            old, new = ((outcomes[i], outcomes[i + len(runs)]) for outcomes in (was, now))
            if part(run, old[0], new[0]) == run and all(map(_repeats, (old[0], new[0]), (old[1], new[1]))):
                lines = {*new[0].get("lines", ())}
                parted.append((run, old[0]["steps"][-1], new[0]["steps"][-1],
                               {one.qualname for one in here if any(one.lineno <= line <= one.end_lineno for line in lines)}))
        known = {c.target.qualname for c in self.candidates if c.kind == "changed" and c.target.rel == t.rel}
        blamed = inuse.blame([([f"{cls}.{name}" for name, _ in run["steps"]], ran) for run, _, _, ran in parted], known)
        for cause in here:
            self._add_run(cls, owner, cause, pool, [parted[i][:3] for i in blamed.get(cause.qualname, ())], len(shown), len(both))

    def _add_run(self, cls: str, owner: str, cause: Target, pool: dict[str, _Step], parted: list, differs: int, compared: int) -> None:
        """The finding on a changed function that runs of calls show to do something else: the simplest of them that a test can make, one
        that now crashes first."""
        crashes = [oc.crashes_where_it_returned(was, now, self.root) for _, was, now in parted]
        for i in sorted(range(len(parted)), key=lambda i: not crashes[i]):
            run, was, now = parted[i]
            checks = _arg_changes(was, now)
            steps = [(pool[name].meta if name in pool else {
                "module": owner, "qualname": f"{cls}{name}", "kind": "property", "awaits": "",
                "params": [{"name": "self", "kind": "SELF", "default": None}]}, args) for name, args in run["steps"]]
            try:
                _, text = render.sequence(run["self"], steps, render.as_shown(was, checks), render.Imports(), (checks or {}).get("ran"))
            except render.NotRenderable:
                continue
            meta, args = steps[-1]
            self.candidates.append(_Candidate(
                "changed", cause, meta, [run["self"], *args], was, now, checks, line=cause.lineno,
                extra={"sequence": {"self": run["self"], "steps": steps}, "text": text, "differs": differs, "compared": compared,
                       "unit": "call sequence", "crash": sum(crashes) if crashes[i] else 0, "inside": self._kept_inside(cause)}))
            return

    def _kept_inside(self, t: Target) -> str:
        """What an object that a changed function gives, or changes, keeps to itself now, where nothing else of what it does differs, in
        words: "" where that is as it was."""
        cur, old = self.current.get(t.key), self.old.get(t.key)
        if not cur or not old or not self.inside.get(t.key):
            return ""
        i = min(self.inside[t.key], key=lambda i: simpler.weight(cur["inputs"][i], cur["inputs"][0]))
        was, now = old["outcomes"][i], cur["outcomes"][i]
        if was["k"] == "ok" and (found := apart.places(was["r"], now["r"])):
            before, after = apart.where(found)
            return f"it gives an object with {after} now, where that had {before}"
        for at, state in (was.get("m") or {}).items():
            if found := apart.places(state, (now.get("m") or {}).get(at) or state):
                before, after = apart.where(found, cur["params"][int(at)]["name"])
                return f"it leaves {after} now, where it left {before}"
        return ""

    def _note_inside(self) -> None:
        """Say where only what objects of a class keep to themselves is another now, and no call on them did anything else: that isn't
        counted. One note for a class, whichever changed functions it shows after."""
        proven = {c.target.key for c in self.candidates}
        classes: dict[tuple, list[Target]] = {}
        for t in self.targets:
            for cls in self._keepers(t):
                classes.setdefault(cls, []).append(t)
        for (_, name), group in classes.items():
            if proven & {t.key for t in group}:
                continue  # its finding says what comes of it
            showed, tried = max(self.runs_after.get(t.key, (0, 0)) for t in group)
            also = f" (and so with {_and_so([t.name for t in group[1:]])})" if len(group) > 1 else ""
            self.note(f"{group[0].name}: {self._kept_inside(group[0])}{also}. That is for {name} itself to know, and " + (
                f"{showed} of the {tried} runs of calls made after it did something else, but llmproof can't write one as a test" if showed else
                f"none of the {tried} runs of calls made after it did anything else, so it is not counted" if tried else
                "llmproof found no call that would show it, so it is not counted"))

    def _keepers(self, t: Target) -> set[tuple[str, str]]:
        """The classes, each with its module, whose objects keep something else to themselves after calls of a changed function."""
        cur, old = self.current.get(t.key), self.old.get(t.key)
        found: set[tuple[str, str]] = set()
        if not cur or not old or self.changed_inputs.get(t.key):
            return found
        for i in self.inside.get(t.key, ()):
            was, now = old["outcomes"][i], cur["outcomes"][i]
            for before, after in ((was.get("r"), now.get("r")), *((state, (now.get("m") or {}).get(at)) for at, state in (was.get("m") or {}).items())):
                found |= {(module, cls) for _, module, cls in apart.keepers(before, after, self._yours)[-1:]} if before and after else set()
        return found

    @staticmethod
    def _fault_points(tree: ast.Module, qualname: str) -> dict[tuple[str, str], str]:
        """The calls in a function that fail in ordinary use, first ones first: {(what goes wrong, the call), as FAULTS has them:
        how its code writes it}."""
        fn = next((node for name, node in mutate.functions_in(tree) if name == qualname), None)
        found: dict[tuple[str, str], str] = {}
        names = _imported(tree) if fn is not None else {}
        for node in ast.walk(fn) if fn is not None else ():
            if not isinstance(node, ast.Call):
                continue
            written = ast.unparse(node.func)
            method = written.rpartition(".")[2]
            for what, calls in FAULTS.items():
                key = next((key for key in (_full_name(written, names), f".{method}" if "." in written else "") if key in calls), "")
                if key and (method != "open" or _opens_to_write(node, 1 if key == "open" else 0)):
                    found.setdefault((what, key), method if key[0] == "." else written)
        return found

    def _compare_faults(self) -> dict[str, str]:
        """What a changed function does when something goes wrong, old version against new, on inputs where both agree when
        nothing does: a file or a folder of your project's that it reads isn't there, something it calls fails as the real
        call fails (malformed JSON, a file that can't be written, a server that can't be reached), or a program it asks for
        fails or isn't installed (_programs.Programs.ends). A difference is a change in how that is handled, which a rewrite
        makes when it drops or narrows a try/except, or the test for a missing file.

        An input counts only where both versions met what went wrong: that the new version can fail where the old one couldn't
        is what the change is, not a change in how a failure is handled. An input on which both reach for another machine counts
        too: what they return there can't be compared (_harness.Away), but what they do when the server can't be reached can.
        So does one that rests on what a program would have said: one that fails says nothing. Returns each function compared,
        with what went wrong."""
        compared: dict[str, str] = {}
        added: set[str] = set()
        for t in self.targets:
            cur, old = self.current.get(t.key), self.old.get(t.key)
            if not cur or not old or t.uses:
                continue
            usable = self._comparable(old, cur)
            if usable is None:
                continue
            base_module, base_root = self._base_module(t)
            try:
                trees = [ast.parse(path.read_text(encoding="utf-8")) for path in
                         (self.root / t.rel, self.ws.base / (t.base_rel or t.rel))]
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                continue
            simplest = sorted(set(usable) - self.changed_inputs.get(t.key, set()),
                              key=lambda i: simpler.weight(cur["inputs"][i], cur["inputs"][0]))
            both = [(i, cur["outcomes"][i] or {}, old["outcomes"][i] or {}) for i in simplest]
            same = [i for i, now, then in both if now.get("k") == then.get("k") == "ok" and "away" not in then
                    and not now.get("lacks") and not then.get("lacks")]
            away = [i for i, now, then in both if "away" in now and "away" in then]
            # What goes wrong, in words; as _harness.fault_patch takes it, but for the names it patches; and the inputs to try it on
            faults: list[tuple[str, dict, list[int]]] = [
                (f"{rel} is missing", {"gone": rel}, rows) for rel, rows in self._relied_on(cur, old, same)]
            points = self._fault_points(trees[0], t.qualname)
            for key, written in self._fault_points(trees[1], t.qualname).items():
                points.setdefault(key, written)
            for what in list(dict.fromkeys(what for what, _ in points))[:4]:
                named = {call: written for (kind, call), written in points.items() if kind == what}
                faults.append((f"{next(iter(named.values()))}() fails: {what}",
                               {"what": what, "calls": list(named)}, same[:FAULT_INPUTS] + away[:FAULT_INPUTS]))
            asked = [i for i, now, then in both if all(oc.told(o) or oc.looked(o) for o in (now, then)) and
                     (now["k"] == "ok" or oc.rests(now)) and all(kind == oc.ANSWER for o in (now, then) for kind, _ in o.get("lacks") or ())]
            faults += [("a program it asks for fails", {"programs": 1}, asked[:FAULT_INPUTS]),
                       ("a program it asks for isn't installed", {"programs": None}, asked[:FAULT_INPUTS])]
            faults = [fault for fault in faults if fault[2]]
            if not faults:
                continue
            bound = [_bound(tree) for tree in trees]

            def broken(fault: dict, module: str) -> dict:
                return {"places": self._places(fault["what"], fault["calls"], module, bound)} if "what" in fault else fault

            def specs(module: str) -> list:
                return [self._spec(t, inputs=[cur["inputs"][i] for i in rows], key=f"F{n}/{t.qualname}", fault=broken(fault, module))
                        for n, (_, fault, rows) in enumerate(faults)]

            now = self._harness(self._job(t.module, self._paths(self.root, t.import_root), specs(t.module)))
            before = self._harness(self._job(base_module, self._paths(self.root, base_root), specs(base_module), old=True))
            if now.get("error") or before.get("error"):
                continue
            meta, declared = self._meta(t, cur), cur.get("declared", False)
            for n, (when, fault, rows) in enumerate(faults):
                a = (before.get("targets") or {}).get(f"F{n}/{t.qualname}") or {}
                b = (now.get("targets") or {}).get(f"F{n}/{t.qualname}") or {}
                if a.get("status") != "ran" or b.get("status") != "ran":
                    continue
                for i, x, y in zip(rows, a["outcomes"], b["outcomes"]):
                    then, now_ = old["outcomes"][i], cur["outcomes"][i]
                    if oc.told(then) != oc.told(now_) and oc.asks_otherwise(then, now_) is None:  # nor do they compare here
                        for ran in (o["ran"] for o in (x, y) if o and "ran" in o):
                            ran["how"] = [*ran.get("how", ()), "others"]
                # A shell that finds no program says so by a number, and without one Python raises: that change is what it is
                verdicts = [self._same(x, y, declared) if x and y and x.get("met") and y.get("met")
                            and "unfound" not in oc.how(x) ^ oc.how(y) else None for x, y in zip(a["outcomes"], b["outcomes"])]
                for j, (x, y) in enumerate(zip(a["outcomes"], b["outcomes"])):
                    if verdicts[j] is False and "checked" in oc.how(y) - oc.how(x):  # a check the change adds is no net it drops
                        verdicts[j] = None
                        if fault.get("programs") and t.key not in added:
                            added.add(t.key)
                            self._note_check(t, x, y)
                diffs = [j for j, same in enumerate(verdicts) if same is False]
                if any(same is not None for same in verdicts):
                    compared.setdefault(t.key, when.partition(":")[0])
                for j in diffs:  # the inputs are simplest first
                    row, was, now_ = cur["inputs"][rows[j]], a["outcomes"][j], b["outcomes"][j]
                    try:
                        render.body(meta, row, was, render.Imports(), _arg_changes(was, now_))
                    except render.NotRenderable:
                        continue
                    if "programs" in fault:
                        command = _first_program(was)
                        when = f"`{oc.around(command)}` fails" if fault["programs"] else f"`{command.split(' ')[0]}` isn't installed"
                    self.candidates.append(_Candidate(
                        "changed", t, meta, row, was, now_, _arg_changes(was, now_), line=t.lineno,
                        extra={"fault": broken(fault, t.module), "when": when, "differs": len(diffs),
                               "compared": sum(1 for same in verdicts if same is not None),
                               "away": cur["outcomes"][rows[j]].get("away"), "asks": oc.rests(cur["outcomes"][rows[j]])}))
                    break
                if diffs:
                    break  # one failure is enough to show the change, for each function
        return compared

    def _note_check(self, t: Target, was: dict, now: dict) -> None:
        """Name a check the change adds: where a program fails, the old code went on whatever became of it."""
        before, after = _describe_pair(was, now)
        does = f"raises {oc.exception_name(now)}" if now["k"] == "raise" else oc.present(after)
        self.note(f"{t.name}: it now checks whether `{oc.around(_first_program(now))}` fails, which the old code never did. "
                  f"Where it does, it {does} (the old code {before})")

    def _relied_on(self, cur: dict, old: dict, inputs: list[int]) -> list[tuple[str, list[int]]]:
        """What of your project the function read, removed or listed in either version, on these inputs: the three files and
        folders it did so with most, each with the simplest of those inputs. No folder with Python in it: what is imported from
        there, as the function runs, is no data of its own."""
        needed: dict[str, list[int]] = {}
        for i in inputs:
            for rel in dict.fromkeys([*(cur["outcomes"][i].get("needs") or ()), *(old["outcomes"][i].get("needs") or ())]):
                needed.setdefault(rel, []).append(i)
        found = sorted(needed.items(), key=lambda item: -len(item[1]))[:10]
        folders = {rel for rel, _ in found if (self.root / rel).is_dir()}
        return [(rel, rows[:FAULT_INPUTS]) for rel, rows in found if rel not in folders or not gitdiff.holds_python(self.root, rel)][:3]

    @staticmethod
    def _places(what: str, calls: list[str], module: str, bound: list[dict[str, str]]) -> list[list]:
        """What makes these calls fail (_harness.fault_patch): each original, and each name either version of the module binds
        it to (_bound), which is a copy of its own. A name one version lacks is made there, where nothing uses it."""
        places = []
        for call in calls:
            where, *raises = FAULTS[what][call]
            places.append([where.format(module=module), call == "open", *raises])
            names = dict.fromkeys(name for version in bound for name, full in version.items() if full == call)
            places += [[f"{module}.{name}", any(version.get(name) != call for version in bound), *raises] for name in names]
        return places

    def _public_methods(self, rel: str, cls: str) -> list[str]:
        """What runs of calls on an object of the class can use besides its changed methods: its public methods and properties, and what
        code asks of an object without naming one (len(), `in`), its own and those of the classes in this file that it is made from."""
        try:
            tree = ast.parse((self.root / rel).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            return []
        classes, found = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}, dict[str, None]()
        lineage = [cls]
        for name in lineage:
            node = classes.get(name)
            for f in node.body if node else ():
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and (f.name[0] != "_" or f.name in _ASKED_OF) \
                        and not any(ast.unparse(d).partition("(")[0].rpartition(".")[2] in _NO_METHOD for d in f.decorator_list):
                    found.setdefault(f.name)
            lineage += [base.id for base in (node.bases if node else ()) if isinstance(base, ast.Name) and base.id not in lineage]
        return [*found]

    def _check_new_function(self, t: Target, cur: dict) -> None:
        meta, rows, outcomes = self._meta(t, cur), cur["inputs"], cur["outcomes"]
        # A function that passes on *args or **kwargs needs callers to supply them: llmproof leaves them
        # empty, so the callee complaining about its arguments proves nothing.
        forwards = cur.get("forwards", False)
        valid = [i for i in range(len(outcomes)) if self._declared(cur, i)]
        crashes = [i for i, o in enumerate(outcomes) if i in valid and oc.is_crash(o, self.root) and not _invented(o, rows[i], cur)
                   and not _set_up_later(t, o, self.root)
                   and not (forwards and o["x"][1] == "TypeError" and _ARGUMENT_ERROR.search(o.get("msg") or ""))]
        for i in list(crashes):  # an error somebody wrote that it raises is no crash
            who = self._meant(t, cur, i)
            if who:
                crashes.remove(i)
                self.expected_errors.setdefault((t.name, outcomes[i]["x"][1]), who)
        # and one that imports, as it runs, something your own code doesn't have: no machine can run it
        gone = {i: self._needs(t, o) for i, o in enumerate(outcomes) if _failed_import(o, self.root)}
        crashes += [i for i, said in gone.items() if said]
        pick = self._pick(rows, crashes, lambda i, imp: render.crash_lines(meta, rows[i], outcomes[i], imp))
        if pick is not None:
            line = (outcomes[pick].get("at") or [None, t.lineno])[1]
            self.candidates.append(_Candidate("crash", t, meta, rows[pick], outcomes[pick], line=int(line or t.lineno),
                                              extra={"count": len(crashes), "total": len(valid), "absent": gone.get(pick, "")}))
        declared = cur.get("returns") or ""
        wrong = [i for i, o in enumerate(outcomes) if i in valid and o and o["k"] == "ok" and o.get("c")]
        pick = self._pick(rows, wrong, lambda i, imp: render.contract_lines(meta, rows[i], outcomes[i]["c"],
                                                                            declared, imp))
        if pick is not None:
            self.candidates.append(_Candidate("contract", t, meta, rows[pick], outcomes[pick], line=t.lineno,
                                              extra={"declared": declared}))

    def _needs(self, t: Target, outcome: dict) -> str:
        error = f"{outcome['x'][1]}: {outcome.get('msg') or ''}"
        return absent.yours(self.root, error, t.import_root) or \
            absent.not_asked_for(self.root, error, self.touched, self._installed)

    def _apply_intent(self) -> None:
        """Set aside the behaviour changes the task asked for: in a function the intent names, in one that a
        function it names calls (the task names hstack; the fix is in row_join, which hstack calls), or only on
        inputs that use values it names (a commit that adds support for version '3.19')."""
        if self.o.strict or not self.intent:
            return
        kept = []
        for c in self.candidates:
            phrase = None
            if c.kind == "law" and c.extra["law"] == "pure" and _IN_PLACE.search(self.intent.text):
                continue  # the task asks for a change made in place: that it changes what it is handed is no regression
            if c.kind == "changed" and not c.extra.get("import"):
                phrase = (self.intent.mentions(c.target.qualname, c.target.module)
                          or self._names_every_changed_input(c))
                if not phrase:
                    caller = self._named_caller(c.target)
                    if caller:
                        c.extra["via"], phrase = caller
                if not phrase:
                    passed = self._named_setting(c.target)
                    if passed:  # a function of yours hands it a setting the intent names
                        c.extra["via"], phrase = passed
                        c.extra["setting"] = phrase
                if phrase and c.extra.get("crash"):  # the task asks for a change here, not for a crash
                    c.extra["asked"], phrase = phrase, None
            if phrase:
                self.intended.append((c, phrase))
            else:
                kept.append(c)
        self.candidates = kept

    def _named_caller(self, t: Target) -> tuple[str, str] | None:
        """A function the intent names that calls t, directly or through one other function, with the intent's
        words for it; or None. Found on SWE-bench (sympy-13031): the issue named Matrix.hstack, and the accepted
        fix changed SparseMatrix.row_join, which hstack calls from another file. Calls are read as they are
        written (_writes_a_call): in sympy-15017 a variable named zeros, in Matrix.rank, and another class's
        self._new had made the mutable array's _new asked for."""
        first = _wanted(t.qualname)
        if first is None:
            return None
        named = self._files_defining_named()
        bases = self.class_bases
        dispatch = functools.lru_cache(maxsize=None)(lambda cls: _dispatch(cls, bases))
        lineage = functools.lru_cache(maxsize=None)(lambda cls: _lineage(cls, bases))
        calls = {(rel, qualname): written for rel in dict.fromkeys([t.rel, *named])
                 for qualname, written in self._calls(rel).items() if written}
        calls.pop((t.rel, t.qualname), None)
        wanted, reached = {first}, []
        for _ in range(2):  # it calls t, or it calls a function that calls t
            step = sorted(k for k, written in calls.items() if k not in reached and
                          _writes_a_call(written, wanted, dispatch, lineage))
            reached += step
            wanted |= {w for w in (_wanted(qualname) for _, qualname in step) if w}
        for rel, qualname in reached:  # the closest callers first
            phrase = self.intent.mentions(qualname, rel.rpartition(".")[0].replace("/", "."))
            if phrase:
                return qualname, phrase
        return None

    def _files_defining_named(self) -> list[str]:
        """The project's Python files, tests aside, that define a function with a name the intent uses, and every
        class's bases (class_bases), for the calls through self or a class. Found once per run, by reading the files
        as text: parsing every file of a large project would take too long."""
        if self.named_files is None:
            words = set(re.findall(r"[A-Za-z_]\w{2,}", self.intent.text))
            try:
                listed = gitdiff.git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                     "--", "*.py").split("\0")
            except gitdiff.GitError:
                listed = []
            self.named_files = []
            for rel in listed[:_MAX_SCANNED]:
                if not rel or is_test_file(rel) or "site-packages/" in rel:
                    continue
                try:
                    text = (self.root / rel).read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if words.intersection(_DEF_NAME.findall(text)):
                    self.named_files.append(rel)
                for name, bases in _class_bases(text).items():
                    self.class_bases.setdefault(name, set()).update(bases)
        return self.named_files

    def _calls(self, rel: str) -> dict:
        """_calls_written for a file, read once per run."""
        if rel not in self.call_cache:
            try:
                tree = ast.parse((self.root / rel).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                tree = ast.Module(body=[], type_ignores=[])
            self.call_cache[rel] = _calls_written(tree, set(self.class_bases))
        return self.call_cache[rel]

    def _names_every_changed_input(self, c: _Candidate) -> str | None:
        """The intent's words for a value in each input whose behaviour changed, if it names one in each."""
        rows = self.current[c.target.key]["inputs"]
        phrase = None
        for i in c.extra.get("diffs", []):
            found = next(filter(None, (self.intent.names_value(v) for v in _scalars(rows[i]))), None)
            if found is None:
                return None
            phrase = phrase or found
        return phrase

    # ---------------------------------------------------------------- your tests

    def _pytest(self, args: list[str], root: Path | None = None) -> list[str]:
        # One test file that can't be imported here (it needs a package this Python lacks) must not
        # stop the rest of the suite from running. root: where your tests run, your project or a copy of the old one.
        # llmproof_pytest starts pytest with the swaps (LLMPROOF_MUTANT) in place: a plugin your addopts load comes
        # before llmproof's own, and may import your code before the plugin could swap it.
        return [self.python, "-m", "llmproof_pytest", "-q", "-p", "llmproof_plugin", "-p", "no:randomly",
                "--continue-on-collection-errors", "-o", f"cache_dir={self.ws.dir / 'pytest-cache'}",
                *self.pytest_options, "--rootdir", str(self.root if root is None else root), *args]

    def _related_tests(self) -> list[str]:
        """Your test files that import a changed module: what to run when the whole suite is too slow."""
        names = {t.module.rsplit(".", 1)[-1] for t in self.scope} | self._users_of_files()
        own = {rel for t in self.asides for rel in (t.rel, *t.also)}  # a test file that names a changed file, say
        pattern = re.compile(r"^\s*(?:from\s+[\w.]+\s+import\s+[^\n]*\b(?:{0})\b|(?:from|import)\s+(?:[\w.]+\.)?(?:{0})\b)"
                             .format("|".join(re.escape(n) for n in sorted(names))), re.M)
        every = seeds_mod.test_files(self.root)
        related = []
        for rel in every:
            try:
                if rel in own or names and pattern.search((self.root / rel).read_text(encoding="utf-8", errors="replace")):
                    related.append(rel)
            except OSError:
                continue
        return related if len(related) < len(every) else []  # running them all again would time out again

    def _users_of_files(self) -> set[str]:
        """The last part of the name of each module of yours that uses a changed file (beside.py)."""
        return {PurePosixPath(by).stem for t in self.asides for by in t.also if not is_test_file(by)}

    def _suite_env(self, extra: dict, root: Path | None = None) -> dict:
        """Environment for runs of your own suite. Folders like src/ go on the path, so a project that
        is not pip-installed still imports; `python -m pytest` already puts the project folder there."""
        env = self.ws.env(dict({"LLMPROOF_HIDDEN": json.dumps(self.ws.hidden)} if self.ws.hidden else {}, **extra))
        roots = sorted({str((self.root if root is None else root) / t.import_root) for t in [*self.scope, *self.asides]
                        if t.import_root})
        env["PYTHONPATH"] = os.pathsep.join([str(self.ws.bin), *roots] +
                                            [p for p in env["PYTHONPATH"].split(os.pathsep)[1:] if p])
        return env

    def _first_tests(self) -> None:
        """Make the small bugs to plant in the changed lines, and run your tests once with the line recorder on
        (_baseline), before the old code runs: the calls they make to the changed functions, recorded in that run,
        become inputs of llmproof's own (_captured_round). Your tests run when no bug is planted too (--no-mutants), and
        when llmproof could run none of the changed functions itself, as a test the change breaks needs neither. Only
        your new tests run where a check has to be quick (Options.own_tests, off in watch)."""
        every = self.o.mutants or self.o.own_tests
        with self.clock("making bugs"):
            self.planted = self._mutants() if self.o.mutants else []
        if self.o.mutants and not self.planted and self.current:
            self.note("no bugs were planted: llmproof knows no small edit to make in the changed lines")
        if not every and not self.new_tests:
            return
        if self.planted:
            self.say(f"Planting {plural(len(self.planted), 'small bug')} in the changed lines, one at a time, "
                     "and running your tests against each")
        elif every:
            self.say("Running your tests, for any your change breaks")
        lines = {str(self.root / c.path): sorted(c.lines) for c in self.changes
                 if c.lines and not is_test_file(c.path)}
        with self.clock("baseline"):
            self.suite = self._baseline(lines, None if every else self.new_tests)
        if self.suite and self.suite.get("captured") and not self._out_of_time():
            with self.clock("inputs"):
                self._captured_round(self.suite["captured"])

    def _capture_spec(self) -> dict | None:
        """Which calls the baseline run records the arguments of (see _plugin._LineRecorder._capture): those of the
        changed functions and methods llmproof ran, each found by its file, its name and its lines; up to
        --test-calls different calls each. None when there are none, or --test-calls is 0."""
        functions = []
        for t in self.targets:
            entry = self.current.get(t.key)
            if self.o.test_calls <= 0 or entry is None or entry.get("kind") not in ("function", "method", "static") \
                    or not t.rel.endswith(".py"):
                continue
            self._regions_of(t)
            if t.key in self.spans:
                first, last = self.spans[t.key]
                functions.append({"key": t.key, "file": str(self.root / t.rel), "name": t.qualname.rsplit(".", 1)[-1],
                                  "first": first, "last": last})
        return {"functions": functions, "limit": self.o.test_calls} if functions else None

    def _captured_round(self, captured: dict) -> None:
        """Run the calls your tests make to the changed functions, recorded in the baseline (_capture_spec), as inputs
        of llmproof's own: on your code now, and then, with every other input, on the old code. They are as real as
        your tests, so they get past the checks at the top of a function that made-up inputs rarely pass; and the
        search (see --search) starts from them for the changed lines no input has run yet. A function whose
        recorded calls give different results for the same input gets none of them."""
        traced: dict[str, list | None] = {}
        for _, group in self._groups(self.targets):
            lines = self._lines_to_trace(group)
            traced.update((t.key, lines) for t in group)
        by_key = {t.key: t for t in self.targets}
        groups: dict[tuple, list] = {}
        unwritten = self.result.stats.unwritten
        for key, got in captured.items():
            for name, count in (got.get("types") or {}).items():
                unwritten[name] = unwritten.get(name, 0) + count
            t, cur = by_key.get(key), self.current.get(key)
            names, params = got.get("names") or [], [p["name"] for p in (cur or {}).get("params") or []]
            if t is None or cur is None or sorted(names) != sorted(params) or len(set(params)) != len(params):
                continue  # parameters the harness doesn't lay out as the function's code names them
            # The code lists keyword-only parameters before *args, the signature after: each value goes by its name.
            at = [names.index(name) for name in params]
            made = [[row[i] for i in at] for row in got.get("rows") or []]
            cur["yours"] = [i for i, row in enumerate(cur["inputs"]) if row in made]  # the calls your tests make
            rows = [laid for laid in made if laid not in cur["inputs"]][: self.o.test_calls]
            if rows:
                groups.setdefault((t.module, t.import_root), []).append((t, rows))
        added = 0
        for (module, import_root), group in groups.items():
            specs = [self._spec(t, inputs=rows, repeat=len(rows), trace_lines=traced.get(t.key), search_given=True,
                                **self._search_for(t, traced.get(t.key), self._missed(t))) for t, rows in group]
            out = self._harness(self._job(module, self._paths(self.root, import_root), specs))
            if out.get("error"):
                continue  # the module imported for the first inputs: what stopped it here, a recorded value can't build
            for (t, rows), spec in zip(group, specs):
                entry = out["targets"].get(t.qualname)
                if not entry or entry["status"] != "ran" or entry.get("nondeterministic") or entry.get("unfinished"):
                    continue
                cur = self.current[t.key]
                start = len(cur["inputs"])
                for i, (row, outcome) in enumerate(zip(entry["inputs"], entry["outcomes"])):
                    if outcome is None or row in cur["inputs"]:
                        if i < len(rows) and row in cur["inputs"] and cur["inputs"].index(row) not in cur["yours"]:
                            cur["yours"].append(cur["inputs"].index(row))  # as llmproof planned it, with nothing at its default
                        continue
                    if outcome.pop("unfit", False):
                        cur.setdefault("unfit", []).append(len(cur["inputs"]))
                    if i < len(rows):
                        cur["yours"].append(len(cur["inputs"]))
                    cur["inputs"].append(row)
                    cur["outcomes"].append(outcome)
                    if outcome["k"] != "skip":
                        self.result.stats.inputs += 1
                        added += i < len(rows)  # the rest, the search found from them
                if entry.get("unsteady"):
                    cur["unsteady"] = True
                self._count_search(entry.get("searched"), "search" in spec, again=True)
                self._index_reach(t, cur, traced.get(t.key), start)
        self.result.stats.captured += added
        if added:
            self.note(f"llmproof ran {plural(added, 'call')} your tests make to the changed functions, recorded as "
                      "they ran, as inputs of its own (see --test-calls); the old code ran on each too")

    def _tests_phase(self) -> None:
        """What the baseline run of your tests (_first_tests) shows: the tests the change breaks, how its new tests
        tell the versions apart, and the planted bugs no test catches."""
        suite, mutants = self.suite, self.planted
        if self.unstarted is not None:
            with self.clock("broken tests"):
                if not self._broken_start(self.unstarted):
                    self._note_unstarted(self.unstarted)
        if suite is None:
            return
        if self.failing:
            with self.clock("broken tests"):
                self._broken(suite, self.failing)
            self._note_failing()
        if self.new_tests:
            with self.clock("new tests"):
                self._discriminate(suite)
        # your other test files, for tests the change breaks there: before planted bugs, as a test the change breaks
        # is proof of what it changed, and a planted bug no test catches is a gap in your tests
        if self.o.related_tests > 0 and self.chosen_tests is not None and not self._out_of_time():
            with self.clock("related tests"):
                swept = self._related_round()
            known = set(self.failing)
            swept = [nodeid for nodeid in swept if nodeid not in known]
            if swept:
                with self.clock("broken tests"):
                    self._broken(suite, swept)
                self.failing += swept
                self._note_failing(swept)
        if mutants:
            with self.clock("planted bugs"):
                self._mutation(mutants, suite)

    def _note_unstarted(self, run: sandbox.Run) -> None:
        self.note(f"could not run your tests (pytest exit code {run.code}): {_why_pytest_stopped(run.output)}"
                  f"{_raised_at(run.output, self.root)}")

    def _note_failing(self, among: list[str] | None = None) -> None:
        """Name your failing tests that _broken left out, and why (Stats.left_out): a function only these tests run is
        otherwise reported as one no test covers. Only a test that failed on the old code too already fails; a test
        the change wrote or edited is the change's own, and never one it broke."""
        proven, why = {f.call for f in self.broken}, self.result.stats.left_out
        left = [nodeid for nodeid in (self.failing if among is None else among) if nodeid not in proven]
        files = [nodeid for nodeid in left if _is_file(nodeid) and nodeid in why]  # one the change stops: a finding's fact
        left = [nodeid for nodeid in left if not _is_file(nodeid)]
        if files:
            their = "its" if len(files) == 1 else "their"
            self.note(f"{plural(len(files), 'test file')} could not be imported here, so {their} tests were left out "
                      f"({files[0]}: {_loading_error(self.failures.get(files[0], ''))}; {why[files[0]]})")
        own = [nodeid for nodeid in left if why.get(nodeid) == OWN_TEST]
        before = [nodeid for nodeid in left if why.get(nodeid) in (FAILS_ON_OLD, FAILS_IN_COPY)]
        away = [nodeid for nodeid in left if why.get(nodeid, "").startswith(AWAY + "reached for ")]
        unshown = [nodeid for nodeid in left if nodeid not in own and nodeid not in before and nodeid not in away]
        other = "other " if among is not None else ""
        if own:
            one = len(own) == 1
            names = ", ".join(own[:3]) + (", ..." if len(own) > 3 else "")
            it, its = ("it", "it's") if one else ("them", "they're")
            self.note(f"{plural(len(own), 'test')} the change wrote or edited fail{'s' if one else ''} on your code; "
                      f"{its} the change's own, so llmproof didn't count {it} ({names})")
        if before:
            names = ", ".join(before[:3]) + (", ..." if len(before) > 3 else "")
            self.note(f"{len(before)} of your {other}tests already fail{'s' if len(before) == 1 else ''}; llmproof left "
                      f"{'it' if len(before) == 1 else 'them'} out ({names})")
        if away:
            one = len(away) == 1
            names = ", ".join(away[:3]) + (", ..." if len(away) > 3 else "")
            reached = next((why[n] for n in away if why[n] != AWAY + _reached_for("")), why[away[0]])[len(AWAY):]
            self.note(f"{len(away)} of your {other}tests fail{'s' if one else ''} on your code, having {reached}, so "
                      f"llmproof can't tell whether the change broke {'it' if one else 'them'} ({names})")
        if unshown:
            one = len(unshown) == 1
            reasons = "; ".join(f"{nodeid}: {why.get(nodeid, 'no reason recorded')}" for nodeid in unshown[:3]) + (
                "; ..." if len(unshown) > 3 else "")
            self.note(f"{len(unshown)} of your {other}tests fail{'s' if one else ''} on your code, and llmproof couldn't "
                      f"show {'it passes' if one else 'they pass'} on the old code, so it left {'it' if one else 'them'} "
                      f"out ({reasons})")

    def _reach_path(self) -> Path:
        return self.root / self.o.out / "cache" / "reach.json"

    def _turn_cache(self) -> TurnCache:
        """The last check's baseline and verdicts (TurnCache), under a key that changes with anything that could
        change them all: llmproof, the base, the options, the Python, the test configuration, your changed code."""
        code = sorted((path, _file_hash(self.root / path)) for path in {
            rel for rel in [*(c.path for c in self.changes), *self.removed] if not is_test_file(rel)})
        state = json.dumps([code, self._config_hash(), self.python, os.path.abspath(self.root)])
        key = session_mod.key(__version__, self.base.sha, hashlib.sha256(state.encode("utf-8")).hexdigest(), self.o)
        trusted = not self.o.tests and not gitdiff.tracked(self.root, self.o.out)  # like the other caches (T6)
        return TurnCache(self.root / self.o.out / "cache" / "turn.json" if trusted else None, key, self.root)

    def _read_anywhere(self) -> list[str]:
        """The changed files none of your functions is in that any test may read: not a test file, whose own tests fail."""
        return [t.rel for t in self.asides if not beside.holds_tests(t.rel)]

    def _config_hash(self) -> str:
        """llmproof's version and the test configuration: change either and the map of reached files is stale."""
        digest = hashlib.sha256(__version__.encode())
        files = [r for r in seeds_mod.test_files(self.root, "conftest.py") if r.endswith("conftest.py")]
        for rel in sorted(files) + ["pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"]:
            digest.update(rel.encode() + _file_hash(self.root / rel).encode())
        return digest.hexdigest()

    def _reached_before(self) -> list[str] | None:
        """The tests that reached a changed file the last time they ran, and every test file that is new
        or edited since (whole), from the map the previous run kept. None: run them all."""
        if self.o.tests or gitdiff.tracked(self.root, self.o.out):
            return None
        try:
            data = json.loads(self._reach_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("config") != self._config_hash() or not isinstance(data.get("tests"), dict):
            return None
        read, loaded = {os.path.normcase(rel) for rel in self._read_anywhere()}, data.get("loaded")
        opened = {rel for entry in data["tests"].values() if isinstance(entry, dict)
                  for files in (entry.get("opened") or {}).values() for rel in files}
        if self.removed or read - opened or read & set(loaded if isinstance(loaded, list) else read) or \
                changes_loose_code(self.root, self.changes, self.base.sha):
            return None  # a test can use a constant, a file now gone, or one nothing recorded who reads, and run no code of it
        changed = {os.path.normcase(c.path) for c in self.changes}
        chosen, whole, known = [], 0, 0
        for rel in seeds_mod.test_files(self.root):
            entry = data["tests"].get(rel)
            tests = entry.get("tests") if isinstance(entry, dict) else None
            if (not isinstance(tests, dict) or entry.get("hash") != _file_hash(self.root / rel)
                    or os.path.normcase(rel) in changed):
                chosen.append(rel)  # new, edited, or never run whole: all of it
                whole += 1
                continue
            known += len(tests)
            reads = entry.get("opened") or {}
            chosen += [nodeid for nodeid, files in tests.items() if isinstance(files, list) and
                       (changed & set(files) or read & set(reads.get(nodeid) or ()))]
        if not chosen or (not known and whole):
            return None
        picked = len(chosen) - whole
        self.note(f"traced {picked} of {plural(known, 'test')}: the ones that reached the changed files last time "
                  f"({self.o.out}/cache/reach.json)" + (f", and {plural(whole, 'test file')} new or edited since"
                                                         if whole else ""))
        return chosen

    def _remember_reach(self, data: dict, chosen: list[str] | None) -> None:
        """Keep which of your files each test reached, for the next run to start from. ``chosen`` is what
        this run selected (None: every test): a test file run in part keeps the entries of the rest."""
        if self.o.tests or gitdiff.tracked(self.root, self.o.out):
            return  # like the planted-bug cache, a map git tracks is never trusted
        config, path = self._config_hash(), self._reach_path()
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        tests = old["tests"] if isinstance(old, dict) and old.get("config") == config and isinstance(old.get("tests"), dict) else {}
        root = os.path.normcase(os.path.abspath(self.root)) + os.sep
        whole = None if chosen is None else {c for c in chosen if "::" not in c}
        broken = {nodeid.split("::")[0] for nodeid in data.get("broken") or {}}  # no record: run whole next time
        renewed: set[str] = set()  # test files whose entry this run starts again
        deps, loaded = data.get("deps") or {}, set(data.get("loaded") or [])
        if chosen is not None and tests:
            loaded.update(old.get("loaded") or [])  # the tests that didn't run again may use those too
        for nodeid, files in (data.get("reached") or {}).items():
            test_file = nodeid.split("::")[0]
            if test_file in broken:
                continue
            entry = tests.get(test_file)
            stale = not isinstance(entry, dict) or not isinstance(entry.get("tests"), dict)
            if test_file not in renewed and (whole is None or test_file in whole or stale):
                entry = tests[test_file] = {"hash": _file_hash(self.root / test_file), "tests": {}}
                renewed.add(test_file)
            assert isinstance(entry, dict)  # renewed just now, or one that wasn't stale
            entry["tests"][nodeid] = sorted(f[len(root):] for f in files if f.startswith(root))
            opened = [rel for rel in (deps.get(nodeid) or {}).get("opened") or [] if not rel.endswith((".py", ".pyc"))]
            if opened:
                entry.setdefault("opened", {})[nodeid] = opened
            seconds = ((data.get("tests") or {}).get(nodeid) or {}).get("seconds")
            if isinstance(seconds, (int, float)):  # for splitting the next run across workers
                entry.setdefault("seconds", {})[nodeid] = round(seconds, 3)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"config": config, "tests": tests, "loaded": sorted(loaded)}), encoding="utf-8")
        except OSError:
            pass  # a map that can't be kept only costs time next run

    def _baseline(self, lines: dict, select: list | None, files: list | None = None) -> dict | None:
        """Run your tests once, recording which test runs which changed line."""
        env: dict = {}
        reach = self._reached_before() if select is None and files is None else None
        args = list(files or self.o.tests)
        reused: set = set()
        turn = None
        if select is None and files is None:  # a full baseline: results the last check left that still hold
            turn = self.turn = self._turn_cache()  # need no run (TurnCache), and this run's are kept for the next
            conftests = [r for r in seeds_mod.test_files(self.root, "conftest.py") if r.endswith("conftest.py")]
            holds = turn.reusable(seeds_mod.test_files(self.root), conftests)
            if reach is not None:
                reused = holds & {r for r in reach if "::" in r}
                reach = [r for r in reach if r not in reused]
            if reused:
                self.note(f"reused the results of {plural(len(reused), 'test')} from the last check "
                          f"({self.o.out}/cache/turn.json): nothing they depend on has changed")
        if reach:  # the tests (and new test files) that reached the changed files last time
            env["LLMPROOF_SELECT"] = str(self.ws.file("select", reach))
            args = sorted({item.split("::")[0] for item in reach})
        if select is not None:
            env["LLMPROOF_SELECT"] = str(self.ws.file("select", select))
            args = sorted({s.split("::")[0] for s in select})
        if select is None and (files or self.o.tests):
            self.chosen_tests = list(files or self.o.tests)  # some of your tests, not all: _related_round runs more
        if reach is not None and not reach:  # every one of them has a result that still holds
            run, data = sandbox.Run(0, "", 0.0), None
        else:
            run, data = self._traced(args, env, {"files": lines, "root": os.path.abspath(self.root),
                                                 "capture": self._capture_spec()},
                                     select if select is not None else reach)
        if turn is not None and reused and run.code in (0, 1, 5):
            fresh, data = data, turn.merged(data, reused)  # as one run of all of them would give
            run = sandbox.Run(run.code if run.code != 5 else 0, run.output, run.seconds)
        if run.timed_out:
            related = self._related_tests() if select is None and files is None and not self.o.tests else []
            if related:
                self.note(f"your tests took longer than {self.o.suite_timeout:.0f}s, so llmproof ran only the "
                          f"{plural(len(related), 'test file')} that import the changed modules")
                self.tests_run = f"the {plural(len(related), 'test file')} that import the changed modules"
                return self._baseline(lines, select, related)
            missed = "no bugs were planted" if self.o.mutants else "llmproof can't say which of them your change breaks"
            self.note(f"your tests took longer than {self.o.suite_timeout:.0f}s, so {missed} "
                      "(use --tests to run fewer, or --suite-timeout)")
            return None
        if run.code == 4 and "unrecognized arguments" in run.output and not self.pytest_options:
            # Your pytest settings name options from a plugin this Python lacks (often --cov).
            self.pytest_options = ["-o", "addopts="]
            self.note(f"pytest here doesn't know options your settings add ({_why_pytest_stopped(run.output)}), "
                      "so llmproof ran your tests without your addopts")
            return self._baseline(lines, select, files)
        if run.code == 5:
            if select is None:
                self.note("no tests were found" + (", so every planted bug goes unnoticed; llmproof wrote tests that "
                                                   "catch some" if self.current and self.o.mutants else ""))
            return {"passed": set(), "hits": {}, "seconds": {}, "by_test": {}, "captured": {}, "ran": {}}
        if run.code not in (0, 1) or data is None:
            if "No module named pytest" in run.output:  # pytest never ran: its "exit code" would mislead
                self.note(f"pytest isn't installed in {self.python}, so your tests didn't run"
                          f"{' and no bugs were planted' if self.o.mutants else ''}: "
                          "install it there (python -m pip install pytest), or name a Python that has it with --python")
                return None
            if select is None:
                self.unstarted = run  # _broken_start: the change may be why
            else:
                self._note_unstarted(run)
            return None
        if select is None:
            self._remember_reach(data, reach if files is None else files)
        if turn is not None:
            turn.record(fresh if reused else data, reused)
            turn.save()
            self.reused = reused
        passed = {nodeid for nodeid, t in data["tests"].items() if t["outcome"] == "passed"}
        if select is None:  # said after _broken, which proves some of them broken by the change
            self.failing = sorted(nodeid for nodeid, t in data["tests"].items() if t["outcome"] == "failed")
            self._keep_failures({nodeid: data["tests"][nodeid] for nodeid in self.failing})
        if select is None:  # test files that could not be loaded: _broken_files proves some of them broken by the change
            unloaded = data.get("files") or {}
            self.failing += sorted(unloaded)
            self._keep_failures(unloaded)
        hits: dict[tuple, set] = {}
        by_test: dict[str, set] = {}
        ran: dict[str, set] = {}  # the changed lines each test ran, one that failed too
        for name, line, ids in data["hits"]:
            for nodeid in ids:
                ran.setdefault(nodeid, set()).add((name, line))
                if nodeid in passed:
                    hits.setdefault((name, line), set()).add(nodeid)
                    by_test.setdefault(nodeid, set()).add((name, line))
        if select is None:
            self.result.stats.tests, self.result.stats.covering = len(data["tests"]), len(by_test)
        seconds = {nodeid: t["seconds"] for nodeid, t in data["tests"].items()}
        return {"passed": passed, "hits": hits, "seconds": seconds, "by_test": by_test,
                "captured": data.get("captured") or {}, "ran": ran}

    def _traced(self, args: list, env: dict, spec: dict, chosen: list | None) -> tuple[sandbox.Run, dict | None]:
        """A run of your tests with the line recorder on: the run, and what it recorded (None if nothing).
        A long run is split into shares that run side by side, one per worker, each taking the next chunk of
        tests none of the others has taken. Then the run stands for all of them (the first that went wrong, if
        one did) and their records are merged."""
        weights = self._past_seconds()
        count = self._share_count(args, weights, chosen)
        job = None
        if count > 1:
            claims = self.ws.scratch()  # an empty folder: each chunk a share takes leaves a file here
            job = str(self.ws.file("shard", {"count": count, "weights": weights, "claims": str(claims)}))

        def share(index: int) -> tuple:
            trace = self.ws.file("trace", spec)
            extra = dict(env, LLMPROOF_TRACE=str(trace))
            if job is not None:
                extra["LLMPROOF_SHARD"] = job
            run = sandbox.run(self._pytest(args), self.root, self._suite_env(extra), self.o.suite_timeout)
            try:
                return run, json.loads(Path(str(trace) + ".out").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return run, None

        if count == 1:
            return share(0)
        with ThreadPoolExecutor(max_workers=count) as pool:
            parts = list(pool.map(share, range(count)))
        wrong = [run for run, data in parts if run.timed_out or run.code not in (0, 1, 5)
                 or (run.code in (0, 1) and data is None)]
        if wrong or all(run.code == 5 for run, _ in parts):  # each exits with 5 when there are no tests at all
            return (wrong or [parts[0][0]])[0], None
        merged: dict = {"tests": {}, "broken": {}, "reached": {}, "deps": {}, "files": {}}
        hits: dict[tuple, set] = {}
        captured: dict = {}  # function -> the calls each share recorded, each once
        for _, data in parts:
            for key in merged:
                merged[key].update(data.get(key) or {})
            for name, line, ids in data.get("hits") or []:
                hits.setdefault((name, line), set()).update(ids)
            for key, got in (data.get("captured") or {}).items():
                kept = captured.setdefault(key, {"names": [], "rows": [], "looked": 0, "types": {}})
                kept["names"] = kept["names"] or got.get("names") or []
                kept["rows"] += [row for row in got.get("rows") or [] if row not in kept["rows"]]
                kept["looked"] += got.get("looked") or 0
                for name, count in (got.get("types") or {}).items():
                    kept["types"][name] = kept["types"].get(name, 0) + count
        merged["hits"] = [[name, line, sorted(ids)] for (name, line), ids in hits.items()]
        merged["loaded"] = sorted({rel for _, data in parts for rel in data.get("loaded") or []})
        merged["captured"] = captured
        code = 1 if any(run.code == 1 for run, _ in parts) else 0
        return sandbox.Run(code, "".join(run.output for run, _ in parts)[-20000:], max(run.seconds for run, _ in parts)), merged

    def _share_count(self, args: list, weights: dict, chosen: list | None) -> int:
        """How many processes split a run of your tests: up to one per worker, when the run is long enough
        to pay for their start-ups. That is 10 seconds of tests last time, or with no record, 20 tests."""
        workers = self._workers()
        if workers < 2:
            return 1
        if weights:
            picked = set(chosen or ())
            total = sum(s for nodeid, s in weights.items() if chosen is None or nodeid in picked
                        or nodeid.split("[", 1)[0] in picked or nodeid.split("::", 1)[0] in picked)
            return min(workers, int(total // 5)) if total >= 10 else 1
        files = [a for a in args if a.endswith(".py")] or seeds_mod.test_files(self.root)
        tests = 0
        for rel in files:
            try:
                tests += len(_TEST_DEF.findall((self.root / rel).read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
        return min(workers, max(1, tests // 10))

    def _past_seconds(self) -> dict:
        """{test id: seconds} from the map earlier runs kept (see _remember_reach), for splitting a run."""
        if self.o.tests or gitdiff.tracked(self.root, self.o.out):
            return {}
        try:
            data = json.loads(self._reach_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("config") != self._config_hash() or not isinstance(data.get("tests"), dict):
            return {}
        found = {}
        for entry in data["tests"].values():
            seconds = entry.get("seconds") if isinstance(entry, dict) else None
            if isinstance(seconds, dict):
                found.update({k: float(v) for k, v in seconds.items() if isinstance(v, (int, float)) and v >= 0})
        return found

    def _old_source_swaps(self) -> list[dict]:
        """The old version of every changed source module, as replacement files (plus stubs for new names), and of
        every one the change deleted."""
        swaps = []
        folder = self.ws.dir / "old-source"
        for change in self.changes:
            if is_test_file(change.path):
                continue
            module, _ = module_name(self.root, change.path)
            try:
                current = top_level_names(ast.parse((self.root / change.path).read_text(encoding="utf-8")))
            except (SyntaxError, ValueError):  # it no longer parses (or decodes): only its old text says what it had
                current = {}
            except OSError:
                continue
            old_text, old_names = "", {}
            old_file = self.base_dir / change.old_path if change.old_path else None
            if old_file is not None and old_file.is_file():
                old_text = old_file.read_text(encoding="utf-8")
                try:
                    old_names = top_level_names(ast.parse(old_text))
                except SyntaxError:
                    continue
            new_names = {n: k for n, k in current.items() if n not in old_names}
            replacement = folder / change.path
            replacement.parent.mkdir(parents=True, exist_ok=True)
            replacement.write_text(old_text + _stubs(new_names), encoding="utf-8")
            if module:
                swaps.append({"module": module, "file": str(self.root / change.path), "replacement": str(replacement)})
        for rel in self.removed:
            if self.base_dir is None or is_test_file(rel) or not (self.base_dir / rel).is_file():
                continue
            module, _ = module_name(self.base_dir, rel)
            if module:
                swaps.append({"module": module, "file": str(self.root / rel), "replacement": str(self.base_dir / rel)})
        return swaps

    def _functions_at(self, lines: set) -> list[Target]:
        found = []
        for t in self.targets:
            name = os.path.normcase(os.path.abspath(self.root / t.rel))
            if t.key in self.current and not t.uses and any(f == name and t.lineno <= n <= t.end_lineno for f, n in lines):
                found.append(t)
        return found

    def _discriminate(self, suite: dict) -> None:
        """redfirst's question, per test function: does your new test fail on the old code?"""
        if self.base_dir is None:
            return
        runs: dict[str, set] = {}
        for nodeid in suite["passed"]:
            test_id = nodeid.split("[", 1)[0]
            if test_id in self.new_tests:
                runs.setdefault(test_id, set()).update(suite["by_test"].get(nodeid, set()))
        runs = {test_id: lines for test_id, lines in runs.items() if lines}
        swaps = self._old_source_swaps() if runs else []
        if not swaps:
            return
        job, selection = self.ws.file("old-source", swaps), self.ws.file("select", sorted(runs))
        files = sorted({test_id.split("::")[0] for test_id in runs})
        results = []
        for _ in range(2):  # twice, in fresh processes: a flaky test proves nothing either way
            record = self.ws.file("outcomes")
            sandbox.run(self._pytest(files), self.root, self._suite_env({"LLMPROOF_MUTANT": str(job),
                                                                     "LLMPROOF_SELECT": str(selection),
                                                                     "LLMPROOF_OUTCOMES": str(record)}),
                        self.o.suite_timeout)
            results.append(json.loads(record.read_text(encoding="utf-8"))["tests"] if record.exists() else {})
        caught: set = set()
        loose: dict = {}  # each function's new tests that pass on the old code too
        for test_id, lines in sorted(runs.items()):
            ids = [nodeid for nodeid in results[0] if nodeid.split("[", 1)[0] == test_id]
            fails = not ids or not all(r.get(n, {}).get("outcome") == "passed" for r in results for n in ids)
            for t in self._functions_at(lines):
                if fails:  # it fails on the old code (or could not run there): it catches the change
                    caught.add(t.key)
                else:
                    loose.setdefault(t.key, (t, []))[1].append(test_id)
        for key, (t, tests) in loose.items():
            if key not in caught:  # a new test that only checks what was already true sits beside one that catches it
                for test_id in tests:
                    self._cant_fail(test_id, t)

    def _cant_fail(self, test_id: str, t: Target) -> None:
        for c in self.candidates:
            if c.target.key == t.key and c.kind in ("changed", "cant-fail"):
                c.extra.setdefault("weak_new_tests" if c.kind == "changed" else "tests", []).append(test_id)
                return
        asked = next(((c, phrase) for c, phrase in self.intended if c.target.key == t.key), None)
        if asked is None or t.key not in self.current or t.key not in self.old:
            return  # no behaviour change found here, so a test that passes on both versions may be right
        changed, phrase = asked
        cur, old = self.current[t.key], self.old[t.key]
        rows, meta = cur["inputs"], changed.meta
        pairs = list(zip(cur["outcomes"], old["outcomes"]))
        pick = self._pick(rows, [i for i in changed.extra["diffs"] if _keeps(*pairs[i])],
                          lambda i, imp: render.body(meta, rows[i], pairs[i][0], imp, _arg_changes(*pairs[i])),
                          prefer=lambda row: _uses_any(row, self.intent_consts))
        if pick is None:
            return
        now, before = pairs[pick]
        self.candidates.append(_Candidate("cant-fail", t, meta, rows[pick], now, before, _arg_changes(now, before),
                                          line=t.lineno, extra={"tests": [test_id], "phrase": phrase,
                                                                "via": changed.extra.get("via", ""),
                                                                "setting": changed.extra.get("setting", "")}))

    def _broken(self, suite: dict, failing: list[str]) -> None:
        """Your tests that pass on the old code and fail on the change: each is proof in itself, checked as every
        proof is, twice in fresh processes on each side. Tests the change wrote or edited are its own, not yours. A
        test that reads your files runs in a copy of the old commit first (_broken_readers), and one that fails with the
        old code in place too runs in two copies that differ by the change alone (_in_copies)."""
        unloaded = [n for n in failing if _is_file(n)]
        if unloaded:
            self._broken_files(unloaded)
            failing = [n for n in failing if n not in unloaded]
        candidates = [n for n in failing if n.split("[", 1)[0] not in self.new_tests]
        self._leave_out([n for n in failing if n not in candidates], OWN_TEST)
        candidates = self._leave_hidden(candidates)
        for nodeid in [n for n in candidates if n in self.away]:
            self._leave_out([nodeid], AWAY + _reached_for(self.away[nodeid]))
            candidates.remove(nodeid)
        if candidates:  # the old commit, copied out here should nothing have run on it yet: a change that only adds
            self._export_base()  # functions has none to run there (sympy-19346's patches on SWE-bench)
        now = self._broken_in_place(suite, candidates)
        short, why = self.base.sha[:7], self.result.stats.left_out
        left = [n for n in candidates if why.get(n) in _FILES_MAY_TELL]
        for nodeid, (t, failure) in self._in_copies(left, suite["ran"], now).items():
            self._add_broken(suite, nodeid, failure, f"it passes in a copy of {short}, and fails there with this change alone",
                             f"fails on your code (2 fresh runs), passes in a copy of {short} (2 fresh runs)", t)

    def _broken_in_place(self, suite: dict, candidates: list[str]) -> list[dict]:
        """Those of these tests that pass where your files are with the old code in place of the changed, each a finding.
        What the last of them did on your code, in each of two fresh runs ([] when none ran)."""
        # Only a failure that names a file the change made can be proof in the copy (_broken_readers): those take its
        # places, the ones whose message names one first. Found on SWE-bench: about 110 tests of sympy's test_args.py,
        # which reads your files too, fail on both versions there; first by name, they took every place, and
        # test_code_quality.py::test_files, which three wrong patches break, was left out as already failing.
        readers = sorted((n for n in candidates if self._reads_your_files(n.split("::", 1)[0])
                          and (n not in self.failures or self._names_a_change(self.failures[n]))),
                         key=lambda n: not self._names_a_change(_failure_line(self.failures.get(n, ""))))[:BROKEN_LIMIT]
        if readers and self.base_dir is not None and not self._out_of_time():
            proven = self._broken_readers(suite, readers)
            candidates = [n for n in candidates if n not in proven]  # the rest may still fail on what the code does
        swaps = self._old_source_swaps() if candidates and self.base_dir is not None else []
        if not swaps or self._out_of_time():
            self._leave_out(candidates, NO_TIME if swaps else NO_OLD_CODE)
            return []
        job = str(self.ws.file("old-source", swaps))
        if len(candidates) > BROKEN_LIMIT:  # most fail on the old code too (a package missing, say): one run there tells
            screen = self._outcomes(sorted({nodeid.split("::")[0] for nodeid in candidates}),
                                    self.ws.file("select", candidates), {"LLMPROOF_MUTANT": job}, self._run_limit())
            for nodeid in candidates:
                self._leave_out([nodeid], _unproven(nodeid, [], [screen]))  # no reason: it passed there
            candidates = [nodeid for nodeid in candidates if screen.get(nodeid, {}).get("outcome") == "passed"]
        self._leave_out(candidates[BROKEN_LIMIT:], f"it passed {OLD_CODE} once, but llmproof proves only the first "
                                                   f"{plural(BROKEN_LIMIT, 'such test')}, in four runs each")
        candidates = candidates[:BROKEN_LIMIT]
        if not candidates:
            return []
        selection = self.ws.file("select", candidates)
        files = sorted({nodeid.split("::")[0] for nodeid in candidates})
        now, before = [], []
        for _ in range(2):  # fresh processes each time: a flaky test proves nothing either way
            now.append(self._outcomes(files, selection, {}, self._run_limit()))
            before.append(self._outcomes(files, selection, {"LLMPROOF_MUTANT": job}, self._run_limit()))
        short = self.base.sha[:7]
        for nodeid in candidates:
            why = _unproven(nodeid, now, before)
            if why:
                self._leave_out([nodeid], why)
                continue
            self._add_broken(suite, nodeid, str(now[0][nodeid].get("failure") or ""), f"it passes ({short})",
                             f"fails on your code (2 fresh runs), passes on {short} (2 fresh runs)")
        return now

    def _in_copies(self, left: list[str], ran: dict, now: list[dict]) -> dict[str, tuple[Target, str]]:
        """Which of these tests, and test files, of yours the change breaks, told by two copies of the old commit that
        differ by the change alone: each fails twice on your code, passes twice in the copy, and fails twice there with
        every file the change touched laid over it (now: its runs on your code, where they were made already). {the
        test: (what of the change breaks it, its failure)}. The old code
        run where your files are (_broken_in_place) reads the change's data, and a script or a process of its own that a
        test starts there runs the change's code, so a test that these break fails with the old code too. Found on 23
        December 2026: a JSON file that lost a key broke a test, which was said to already fail."""
        if not left or self._out_of_time() or not self._export_base():
            return {}
        assert self.base_dir is not None
        copy, reasons = self.base_dir, self.result.stats.left_out

        def run(nodeids: list[str], root: Path) -> dict:
            files = sorted({nodeid.split("::")[0] for nodeid in nodeids})
            files = [rel for rel in files if (root / rel).exists()]  # pytest runs none when it can't find one of them
            return self._outcomes(files, self.ws.file("select", nodeids), {}, self._run_limit(), root) if files else {}

        def fail(nodeids: list[str], laid: set[str], times: int) -> list[str]:  # in the copy, with these files laid over it
            with self._laid_over(laid):
                runs = [run(nodeids, copy) for _ in range(times)]
            return [n for n in nodeids if all(test.get(n, {}).get("outcome") == "failed" for test in runs)]

        before = [run(left, copy)]  # most of these fail there as well: one run tells
        told = [n for n in left if before[0].get(n, {}).get("outcome") == "passed"][:BROKEN_LIMIT]
        if told:
            before.append(run(told, copy))
            if not now or any(n not in test for test in now for n in told):
                now = [run(told, self.root) for _ in range(2)]
            told = [n for n in told if not _unproven(n, now, before, OLD_COPY)]
        told = fail(told, self.touched, 2) if told else []
        for nodeid in left:
            if nodeid not in told and reasons.get(nodeid) == NO_OLD_CODE and before[0].get(nodeid, {}).get("outcome") == "failed":
                reasons[nodeid] = FAILS_IN_COPY
        failures = {n: str(now[0][n].get("failure") or "") for n in told}
        code = {c.path for c in self.changes if not is_test_file(c.path)} | set(self.removed)
        blamed: dict[str, Target] = {}
        # which of the changed files beside your code does it: each alone, those a failure names first
        said = " ".join(failures.values()).replace("\\", "/")
        asides = sorted(self.asides, key=lambda t: (PurePosixPath(t.rel).name not in said, t.rel))
        for t in asides[:_MAX_ASIDES] if code or len(asides) > 1 else []:
            waiting = [n for n in told if n not in blamed]
            if waiting and not self._out_of_time():
                blamed.update({n: t for n in fail(waiting, {t.rel}, 1)})
        for nodeid in told:
            if nodeid not in blamed:  # the code, or several of them together
                blamed[nodeid] = self._broken_by(ran.get(nodeid, set()), failures[nodeid]) if self.scope else asides[0]
        return {nodeid: (blamed[nodeid], failures[nodeid]) for nodeid in told}

    @contextlib.contextmanager
    def _laid_over(self, rels: set[str]):
        """The copy of the old commit with these files as the change left them, until the block ends."""
        assert self.base_dir is not None
        kept: list[tuple[Path, bytes | None, int]] = []  # each file laid over, what it held (None: there was none), its mode
        made: list[Path] = []
        try:
            for parts in (PurePosixPath(rel).parts for rel in sorted(rels)):
                yours, copy = self.root.joinpath(*parts), self.base_dir.joinpath(*parts)
                if not gitdiff.safe_parts(parts) or yours.is_symlink() or yours.is_dir() or copy.is_dir() \
                        or yours.exists() and yours.stat().st_size > gitdiff.LARGEST:
                    continue  # the copy of a commit holds none of these
                old, mode = (copy.read_bytes(), copy.stat().st_mode) if copy.exists() else (None, 0o644)
                new, runs = (yours.read_bytes(), yours.stat().st_mode & 0o111) if yours.exists() else (None, 0)
                if new is not None and old is not None and b"\r\n" in new and b"\r\n" not in old and b"\0" not in new:
                    new = new.replace(b"\r\n", b"\n")  # a checkout that converts line ends: a commit holds them as \n
                if new is None and old is None or new == old and (os.name == "nt" or runs == mode & 0o111):
                    continue
                kept.append((copy, old, mode))
                if new is None:
                    copy.unlink()
                    continue
                for folder in [folder for folder in reversed(copy.parents) if not folder.exists()]:
                    folder.mkdir()
                    made.append(folder)
                copy.write_bytes(new)
                copy.chmod(mode & ~0o111 | runs)
            yield
        finally:
            for copy, old, mode in kept:
                for tries_left in reversed(range(20)):  # a virus scanner, say, can hold a file for a moment
                    try:
                        if old is None:
                            copy.unlink(missing_ok=True)
                        else:
                            copy.write_bytes(old)
                            copy.chmod(mode)
                        break
                    except OSError as exc:
                        if tries_left:
                            time.sleep(0.1)
                        else:  # nothing more is compared with a copy that isn't the old commit any longer
                            self.note(f"could not put back {copy.name} in the copy of the old commit ({exc}), so what was "
                                      "left to compare wasn't")
                            self.base_dir, self.base_failed = None, True
            for folder in reversed(made):
                try:
                    folder.rmdir()
                except OSError:
                    pass  # a test left a file of its own there

    def _broken_files(self, unloaded: list[str]) -> None:
        """Your test files that load on the old code and can't on the change: none of their tests can run, so each is
        proof, checked like a test (_broken). One import often stops many of them at the same line: a finding for each
        cause, naming the rest. Where the module that no longer imports is a finding already (_import_regressions),
        that one names them instead. Found on 23 December 2026: a change that deleted a function other code imports was
        HELD, with a note that one test file could not be imported. A file of yours the change edited, and now can't be
        loaded, is checked in the copies (_in_copies), as one is that reads a changed file while it loads."""
        own = {c.path for c in self.changes if is_test_file(c.path)}
        edited = own & {t.rel for t in self.asides}
        own -= edited
        self._leave_out([n for n in unloaded if n in own], OWN_TEST)
        causes: dict[tuple, list[str]] = {}  # (its error, where it was raised) -> the files it stops
        for nodeid in self._leave_hidden([n for n in unloaded if n not in own]):
            if nodeid in self.away:
                self._leave_out([nodeid], AWAY + _reached_for(self.away[nodeid]))
                continue
            where = _frame(self.failures[nodeid], self.root)
            causes.setdefault((_loading_error(self.failures[nodeid]),
                               None if where is None or where[0] == nodeid else where), []).append(nodeid)
        first = {files[0]: (cause, files) for cause, files in causes.items()}
        for files in [files for _, files in first.values()][BROKEN_LIMIT:]:
            self._leave_out(files, f"llmproof checks only the first {plural(BROKEN_LIMIT, 'cause')} on the old code, in "
                                   "four runs each")
        first = dict(list(first.items())[:BROKEN_LIMIT])
        if not first:
            return
        self._export_base()
        in_place = sorted(nodeid for nodeid in first if nodeid not in edited)
        swaps = self._old_source_swaps() if in_place and self.base_dir is not None else []
        now: list[dict] = []
        before: list[dict] = []
        if swaps and not self._out_of_time():
            job, selection = str(self.ws.file("old-source", swaps)), self.ws.file("select", in_place)
            for _ in range(2):  # fresh processes each time, as for a test
                now.append(self._outcomes(in_place, selection, {}, self._run_limit()))
                before.append(self._outcomes(in_place, selection, {"LLMPROOF_MUTANT": job}, self._run_limit()))
        for nodeid, ((error, where), files) in first.items():
            why = NO_OLD_CODE if nodeid in edited or not swaps else _unproven(nodeid, now, before) if now else NO_TIME
            if why:
                self._leave_out(files, why)
                continue
            passed = sum(1 for n, test in before[0].items() if n.startswith(f"{nodeid}::") and test.get("outcome") == "passed")
            for name in files:
                self.result.stats.left_out.pop(name, None)
            self._add_unloaded(nodeid, f"{nodeid} can't be loaded, so none of its tests can run", _others(files), "it loads" + (
                f", and {plural(passed, 'test')} in it pass{'es' if passed == 1 else ''}" if passed else ""), error,
                self.failures[nodeid], f"python -m pytest {_quoted(nodeid)}")
        left = [nodeid for nodeid in first if self.result.stats.left_out.get(nodeid) in _FILES_MAY_TELL]
        for nodeid, (t, failure) in self._in_copies(left, {}, now).items():
            (error, where), files = first[nodeid]
            for name in files:
                self.result.stats.left_out.pop(name, None)
            self._add_unloaded(nodeid, f"{nodeid} can't be loaded, so none of its tests can run", _others(files),
                               _IN_THE_COPY, error, failure, f"python -m pytest {_quoted(nodeid)}", t)
        for nodeid, (_, files) in first.items():  # the copies may say more of a file that proves nothing: so of the rest
            if nodeid in self.result.stats.left_out:
                self.result.stats.left_out.update(dict.fromkeys(files, self.result.stats.left_out[nodeid]))

    def _broken_start(self, stopped: sandbox.Run) -> bool:
        """Your whole test run, when pytest stops before any test on the change and not on the old code: a conftest.py
        that imports what the change removed, say. None of your tests can run, so that is proof (whether it is)."""
        self._export_base()
        swaps = self._old_source_swaps() if self.base_dir is not None else []
        if self.base_dir is None or not (swaps or self.asides) or self._out_of_time():
            return False

        def starts(extra: dict, root: Path) -> list[bool | None]:  # fresh processes; which tests there are is all they
            codes = [sandbox.run(self._pytest([*self.o.tests, "--collect-only"], root), root, self._suite_env(extra, root),
                                 self._run_limit()).code for _ in range(2)]  # find out. None: out of time
            return [None if code is None else code in (0, 1, 5) for code in codes]

        hidden = lacks.stand_ins(self.ws.hidden, lacks.FIRST)
        if any(started is not False for started in starts({}, self.root)) or hidden and all(starts(hidden, self.root)):
            return False  # or it starts for you, with a variable llmproof hides from it
        aside: Target | None = None  # what of the change beside your code stops it, shown in the copies (_in_copies)
        if not swaps or not all(starts({"LLMPROOF_MUTANT": str(self.ws.file("old-source", swaps))}, self.root)):
            if not self.asides or not all(starts({}, self.base_dir)):
                return False
            with self._laid_over(self.touched):
                if any(started is not False for started in starts({}, self.base_dir)):
                    return False
            aside = self._broken_by(set(), stopped.output, self.asides)
        loading = re.search(r"while loading conftest '([^']+)'", stopped.output)
        path = Path(loading.group(1)) if loading else None
        named = path.resolve().relative_to(self.root.resolve()).as_posix() if path is not None and \
            oc.in_project(str(path), self.root) else "pytest"
        self._add_unloaded(named, f"none can run: pytest stops{f' as it loads {named}' if loading else ' before the first'}", [],
                           "pytest finds and runs them" if aside is None else _IN_THE_COPY, _why_pytest_stopped(stopped.output),
                           stopped.output, "python -m pytest", aside)
        return True

    def _add_unloaded(self, nodeid: str, said: str, also: list[str], old: str, error: str, failure: str,
                      command: str, by: Target | None = None) -> None:
        """Tests of yours the change keeps from loading, as a finding: or as a fact of the finding about the module that
        no longer imports (_import_regressions), when the same line of it stops them. by: what of the change does, where
        the copies told (_in_copies)."""
        short, t = self.base.sha[:7], by or self._broken_by(set(), failure)
        where = _frame(failure, self.root) or (nodeid, 1)
        deleted = self._deleted_by_change(error, t.import_root)
        facts = [("your tests", said), ("on the old code", f"{old} ({short})"), ("on your code", error),
                 ("where", f"{where[0]}, line {where[1]}")]
        if deleted:
            facts.append(("deleted", f"this change removed {deleted[0]} from {deleted[1]}, but the import still needs it"))
        facts += [("stops too", name) for name in also]
        found = Finding("breaks", t.name, t.rel, t.lineno, TITLES["breaks"], nodeid, facts, f"loads, as on {short}", error,
                        self._line(*where), nodeid, "", "", command,
                        f"can't be loaded on your code (2 fresh runs), loads {'on' if by is None else 'in a copy of'} {short} "
                        "(2 fresh runs)")
        for c in self.candidates:
            if c.extra.get("import") and c.suspect and (c.suspect["file"], c.suspect["line"]) == where and \
                    (c.extra["error"].startswith(error) or error.startswith(c.extra["error"])):  # one may end "Did you
                c.extra.setdefault("unloaded", []).append((" and ".join([said, *also]), found))  # mean 'False'?"
                return
        self.broken.append(found)

    def _broken_readers(self, suite: dict, readers: list[str]) -> set[str]:
        """Your failing tests that read your files (_reads_sources), checked against a copy of the old commit: the
        changed modules swapped back as they are imported leave the files on disk new, and such a test fails on them
        both. Each fails twice in fresh processes on your code, passes twice in the copy, and its failure names a
        file the change made (_names_a_change), as the copy lacks every file no commit holds too (one git ignores,
        say). The tests proven. Found on SWE-bench: the wrong patches of sympy-13877 and sympy-20801 end a file with
        a blank line, which sympy's test_code_quality.py fails on."""
        assert self.base_dir is not None
        selection = self.ws.file("select", readers)
        files = sorted({nodeid.split("::")[0] for nodeid in readers})
        now, before = [], []
        for _ in range(2):  # fresh processes each time: a flaky test proves nothing either way
            now.append(self._outcomes(files, selection, {}, self._run_limit()))
            before.append(self._outcomes(files, selection, {}, self._run_limit(), root=self.base_dir))
        short, proven = self.base.sha[:7], set()
        for nodeid in readers:
            failure = str(now[0].get(nodeid, {}).get("failure") or "")
            why = _unproven(nodeid, now, before, OLD_COPY) or ("" if self._names_a_change(failure) else NAMES_NO_CHANGE)
            if why:  # the reason stands should the old code's run with your files on disk prove it after all
                self._leave_out([nodeid], why)
                continue
            proven.add(nodeid)
            self._add_broken(suite, nodeid, failure, f"it passes ({short}) in a copy of it, as the test reads "
                             "your files", f"fails on your code (2 fresh runs), passes in a copy of {short} "
                             "(2 fresh runs)")
        return proven

    def _keep_failures(self, failed: dict) -> None:
        """The records of your tests that failed: what each failure says, and which reached for another machine."""
        self.failures.update({nodeid: str(test.get("failure") or "") for nodeid, test in failed.items()})
        self.away.update({nodeid: host for nodeid, test in failed.items() if (host := _away(test)) is not None})
        self.asked_hidden.update({nodeid: test["hidden"] for nodeid, test in failed.items() if test.get("hidden")})

    def _leave_hidden(self, failing: list[str]) -> list[str]:
        """These failing tests and test files of yours, less those that fail for want of an environment variable llmproof hides
        from your code, as it looks like a secret (sandbox.scrub): each that asked for one runs again with a number in its
        place, and one that then passes, or fails in another way, may well pass for you. It is left out, and the reason says
        how to let the variable through."""
        asked = {n: self.asked_hidden[n] for n in failing if n in self.asked_hidden}
        if not asked or self._out_of_time():
            return failing
        numbers = lacks.stand_ins(sorted({name for names in asked.values() for name in names}), lacks.FIRST)
        again = self._outcomes(sorted({n.split("::")[0] for n in asked}), self.ws.file("select", sorted(asked)), numbers,
                               self._run_limit())

        def says(nodeid: str, failure: str) -> str:
            return re.sub(r"0x[0-9a-fA-F]+|pytest-\d+", "", (_loading_error if _is_file(nodeid) else _failure_line)(failure))

        for nodeid, names in asked.items():
            then = again.get(nodeid) or {}
            if then.get("outcome") != "failed" or says(nodeid, then.get("failure") or "") != says(nodeid, self.failures[nodeid]):
                self._leave_out([nodeid], f"it needs {lacks.variables(names, self.ws.hidden)}")
        return [n for n in failing if n not in asked or n not in self.result.stats.left_out]

    def _leave_out(self, nodeids: list[str], why: str) -> None:
        """Why each of these failing tests of yours is no proof (Stats.left_out), the first reason found: a test that
        reads your files fails on the old code too when your files on disk are new, which the copy of the old commit
        (_broken_readers) says better. A test proven after all (_add_broken) has none."""
        if why:
            for nodeid in nodeids:
                self.result.stats.left_out.setdefault(nodeid, why)

    def _reads_your_files(self, rel: str) -> bool:
        """Whether this test file of yours reads your files (_reads_sources): read once a run."""
        if rel not in self.reader_files:
            try:
                self.reader_files[rel] = _reads_sources((self.root / rel).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                self.reader_files[rel] = False
        return self.reader_files[rel]

    def _names_a_change(self, failure: str) -> bool:
        """Whether a failure's text names a file the change made, by its path (_paths_in): a test that reads your
        files fails on what it found in one, and says which. Not a file whose line ends alone may differ from the old
        one's (\\r\\n, from a checkout that converts them): a copy of a commit holds its files as git stores them."""
        paths = _paths_in(failure)
        for change in self.changes:
            if self.base_dir is None or not any(p == change.path or p.endswith("/" + change.path) for p in paths):
                continue
            try:
                new = (self.root / change.path).read_bytes()
                old = (self.base_dir / change.old_path).read_bytes() if change.old_path else b""
            except OSError:
                continue
            if b"\r\n" not in new or b"\r\n" in old:
                return True
        return False

    def _add_broken(self, suite: dict, nodeid: str, failure_text: str, old: str, verified: str, by: Target | None = None) -> None:
        """A test of yours the change broke, as a finding: what it did on the old code (old), how that was checked
        (verified), and what of the change broke it, where that is known (by)."""
        self.result.stats.left_out.pop(nodeid, None)
        t = by or self._broken_by(suite["ran"].get(nodeid, set()), failure_text)
        failure = _failure_line(failure_text)
        test_file, _, test_name = nodeid.partition("::")
        command = f"python -m pytest {_quoted(nodeid)}"
        facts = [("your test", nodeid), ("on the old code", old), ("on your code", failure)]
        if test_file in self.related_rank:
            facts.append(("found in", f"{test_file}, file {self.related_rank[test_file]} of the "
                                      f"{len(self.related_rank)} other test files llmproof ran (see --related-tests)"))
        self.broken.append(Finding(
            "breaks", t.name, t.rel, t.lineno, TITLES["breaks"], nodeid, facts,
            f"passes, as on {self.base.sha[:7]}", failure, None, test_file, test_name, "", command, verified))

    def _broken_by(self, lines: set, failure: str, among: list[Target] | None = None) -> Target:
        """What of the change a test it broke is about, for the finding to name: a changed function whose changed
        lines the test ran; else a changed module llmproof can call nothing of (or one of these: among), one the failure
        names first; else the first changed function."""
        ran = {name for name, _ in lines}
        for t in self.targets:
            name = os.path.normcase(os.path.abspath(self.root / t.rel))
            if name in ran and any(f == name and t.lineno <= n <= t.end_lineno for f, n in lines):
                return t
        paths = _paths_in(failure)

        def named(t: Target) -> bool:
            return any(p == t.rel or p.endswith("/" + t.rel) for p in paths) or \
                re.search(rf"(?<![\w.]){re.escape(t.module)}(?!\w)", failure) is not None

        changed = among or [t for t in self.modules if not t.uses]
        if changed:
            return next((t for t in changed if named(t)), changed[0])
        return next((t for t in self.targets if t.changed), (self.targets or self.scope or self.asides)[0])

    def _related_round(self) -> list[str]:
        """Your other test files likeliest to use the changed code (_related_files), run a few to a process, as many
        processes at once as --jobs allows, for twice the time your chosen tests took (a minute at least, one
        --suite-timeout at most), and half the --budget left: a test that fails there joins your failing tests, and
        _broken proves the change broke it, alone and in fresh processes, or leaves it out. Found on SWE-bench:
        PatchDiff judged most of the wrong patches here wrong by a developer test they fail in a file the fix's own
        tests never touch, which the check didn't run. Run one after another, these processes took 30 to 84 s of a
        case there (run 50863729042)."""
        files = self._related_files(self._ran_files())
        now = time.monotonic()
        ends = now + min(self.o.suite_timeout, max(RELATED_SECONDS, 2 * self.result.stats.phases.get("baseline", 0.0)))
        if self.deadline is not None:  # planted bugs come next, and get the other half
            ends = min(ends, now + (self.deadline - min(10.0, 0.2 * self.o.budget) - now) / 2)
        batches = [files[start:start + RELATED_BATCH] for start in range(0, len(files), RELATED_BATCH)]

        def run(batch: list[str]) -> dict | None:
            left = ends - time.monotonic()
            if left < 1.0 or self._out_of_time():  # its turn came when the time was up: not run
                return None
            return self._outcomes(batch, self.ws.file("select", batch), {}, left)

        results: list[dict | None] = []
        if batches:  # each starts in its turn, the likeliest files first, whichever ends first
            with ThreadPoolExecutor(max_workers=min(len(batches), self._workers())) as pool:
                results = list(pool.map(run, batches))
        ended = {nodeid.split("::")[0] for outcomes in results if outcomes for nodeid, test in outcomes.items()
                 if not _is_file(nodeid) or test.get("outcome") == "failed"}  # that it loaded says none of its tests ran
        ran = [rel for batch in batches for rel in batch if rel in ended]  # a file none of whose tests ended didn't run
        failed = [nodeid for outcomes in results if outcomes
                  for nodeid in sorted(n for n, test in outcomes.items() if test.get("outcome") == "failed")]
        for outcomes in results:
            self._keep_failures({nodeid: test for nodeid, test in (outcomes or {}).items()
                                 if test.get("outcome") == "failed"})
        self.result.stats.related = len(ran)
        self.result.stats.related_files = ran
        self.result.stats.related_unrun = [rel for rel in files if rel not in ended]
        self.related_rank = {rel: rank for rank, rel in enumerate(ran, 1)}
        if ran:
            names = ", ".join(ran[:3]) + (", ..." if len(ran) > 3 else "")
            self.note(f"llmproof also ran {plural(len(ran), 'other test file')} of yours likeliest to use the changed "
                      f"code ({names}), for tests your change breaks there (see --related-tests)")
        return failed

    def _ran_files(self) -> set[str]:
        """Your test files the baseline ran: those it was given, and those in the folders it was given."""
        every = seeds_mod.test_files(self.root, limit=_MAX_SCANNED)
        chosen = []
        for arg in self.chosen_tests or []:
            path = Path(str(arg).split("::", 1)[0])
            if path.is_absolute():
                try:
                    path = path.resolve().relative_to(self.root.resolve())
                except ValueError:
                    continue
            chosen.append(os.path.normpath(str(path)).replace("\\", "/"))
        if "." in chosen:
            return set(every)
        return {rel for rel in every if any(rel == c or rel.startswith(c.rstrip("/") + "/") for c in chosen)}

    def _related_files(self, ran: set[str]) -> list[str]:
        """Your test files the baseline didn't run, likeliest first to use the changed code, at most --related-tests
        of them. Each scores for importing a changed module; for naming a changed function, a public function that
        calls a changed private one (_public_callers), or a setting the intent names (rst_prolog), and less for naming
        a changed method's class; for a test whose name shares a changed function's words (_test_name_words); for
        being named for a module that imports a changed one (_importers); and for sitting beside a changed file, in
        its folder or below it, or in a tests folder above it. A file that scores nothing is left out. Found on
        SWE-bench (sphinx-7440): every test file of sphinx sits in a tests folder above the change, so all scored the
        same, and the 25 run were the first by name; the 5 tests the wrong patch broke, test_text_glossary_term among
        them, were in tests/test_intl.py. Every test file of yours is one to choose from, the 401st by name too:
        sympy's test_code_quality.py, which two wrong patches there break, was past the first 400. A test file that
        reads your files (_reads_sources) comes first, two at most: it reads the changed ones too, and names nothing
        changed. Found on SWE-bench: two wrong patches (sympy-13877 and sympy-20801) end a file with a blank line,
        which that test fails on; it scored nothing, and never ran."""
        every = [rel for rel in seeds_mod.test_files(self.root, limit=_MAX_SCANNED) if rel not in ran]
        if not every or not (self.scope or self.asides):
            return []
        last = sorted({t.module.rsplit(".", 1)[-1] for t in self.scope if t.module} | self._users_of_files())
        using = {by for t in self.asides for by in t.also}  # the test files among them name a changed file themselves
        importing = re.compile(r"^\s*(?:from\s+[\w.]+\s+import\s+[^\n]*\b(?:{0})\b|(?:from|import)\s+(?:[\w.]+\.)?(?:{0})\b)"
                               .format("|".join(re.escape(n) for n in last)), re.M) if last else None
        names = {name for t in self.targets for name in _named_in_tests(t)[0]} | set(self._settings_named().values())
        helpers: dict[str, set[str]] = {}  # each changed file: its changed private functions
        for t in self.targets:
            own = t.qualname.rsplit(".", 1)[-1]
            if own.startswith("_") and not own.endswith("__"):
                helpers.setdefault(t.rel, set()).add(own)
        for rel, private in sorted(helpers.items()):
            try:
                names |= _public_callers((self.root / rel).read_text(encoding="utf-8", errors="replace"), private)
            except OSError:
                continue
        classes = {name for t in self.targets for name in _named_in_tests(t)[1]} - names
        naming = _words_pattern(names)
        classing = _words_pattern(classes)
        phrases = sorted({phrase for t in self.scope for phrase in _test_name_words(t)})
        titling = re.compile(r"(?:^|_)(?:{0})s?(?:_|$)".format("|".join(re.escape(p) for p in phrases))) if phrases \
            else None  # test_gettext_glossary_terms, never test_glossary_terminal
        importers = self._importers({_subject(rel) for rel in every} - {""}, last)
        homes = sorted({str(PurePosixPath(t.rel).parent) for t in [*self.scope, *self.asides]})
        readers: list[str] = []
        scored: list[tuple[int, str]] = []
        for rel in every:
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if len(readers) < _MAX_READERS and _reads_sources(text):
                readers.append(rel)
                continue
            score = 4 * bool(rel in using or importing is not None and importing.search(text)) + _nearness(rel, homes)
            if naming is not None:
                score += 2 * min(2, len(set(naming.findall(text))))
            if classing is not None and classing.search(text):
                score += 1
            if titling is not None and any(titling.search(name.lower()) for name in _TEST_NAMES.findall(text)):
                score += 3
            if _subject(rel) in importers:
                score += 2
            if score:
                scored.append((-score, rel))
        return (readers + [rel for _, rel in sorted(scored)])[: self.o.related_tests]

    def _importers(self, subjects: set[str], last: list[str]) -> set[str]:
        """The subjects (_subject) of your modules, tests aside, that import a changed module: a test file named for
        one (test_dataset.py, for xarray/core/dataset.py) uses the changed code through it, naming none of it. Only
        a module whose subject a test file has is read. Found on SWE-bench (xarray-4629): the wrong patches changed
        merge_attrs in xarray/core/merge.py and broke TestDataset.test_copy, which imports neither."""
        if not subjects or not last:
            return set()
        names = "|".join(re.escape(n) for n in last)
        importing = re.compile(r"^\s*(?:from\s+\.*(?:[\w.]+\.)?(?:{0})\s+import\b|from\s+\.*[\w.]*\s+import\s+[^\n]*"
                               r"\b(?:{0})\b|import\s+(?:[\w.]+\.)?(?:{0})\b)".format(names), re.M)
        changed = {t.rel for t in self.scope}
        found: set[str] = set()
        for rel in seeds_mod.source_files(self.root):
            subject = _subject(rel)
            if subject not in subjects or subject in found or rel in changed:
                continue
            try:
                text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if importing.search(text):
                found.add(subject)
        return found

    def _settings_named(self) -> dict[str, str]:
        """{lowercased: as written}: the names with an underscore in the intent's sentences that ask for a change, as
        code writes a setting or a function (rst_prolog, combine_attrs). Words of prose name nothing here."""
        if self.setting_words is None:
            self.setting_words = {}
            for sentence in intent_mod._sentences(self.intent.text) if self.intent else []:
                if intent_mod._SAME_BEHAVIOUR.search(sentence):
                    continue
                for word in _UNDERSCORED.findall(sentence):
                    self.setting_words.setdefault(word.lower(), word)
        return self.setting_words

    def _files_with_settings(self) -> list[tuple[str, str]]:
        """(path, text) for your Python files, tests aside, that write a name _settings_named found: read once a run."""
        if self.setting_files is None:
            self.setting_files = []
            pattern = _words_pattern(set(self._settings_named().values()))
            if pattern is not None:
                try:
                    listed = gitdiff.git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                         "--", "*.py").split("\0")
                except gitdiff.GitError:
                    listed = []
                for rel in listed[:_MAX_SCANNED]:
                    if not rel or is_test_file(rel) or "site-packages/" in rel:
                        continue
                    try:
                        text = (self.root / rel).read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    if pattern.search(text):
                        self.setting_files.append((rel, text))
        return self.setting_files

    def _named_setting(self, t: Target) -> tuple[str, str] | None:
        """A function of yours that hands t a setting the intent names, and that setting as the intent writes it; or
        None. Found on SWE-bench (sphinx-11445): the issue named rst_prolog, and the accepted fix changed
        prepend_prolog, which RSTParser.decorate calls as prepend_prolog(content, self.config.rst_prolog)."""
        wanted, words = _wanted(t.qualname), self._settings_named()
        if wanted is None or not words:
            return None
        name, owner, _ = wanted
        for rel, text in self._files_with_settings():
            if name not in text:
                continue
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError):
                continue
            for qualname, fn in mutate.functions_in(tree):
                if (rel, qualname) == (t.rel, t.qualname):
                    continue
                for node in ast.walk(fn):
                    if not (isinstance(node, ast.Call) and _calls_by_name(node.func, name, owner)):
                        continue
                    for arg in [*node.args, *(k.value for k in node.keywords)]:
                        for part in ast.walk(arg):
                            word = part.attr if isinstance(part, ast.Attribute) else \
                                part.id if isinstance(part, ast.Name) else ""
                            if word.lower() in words:
                                return qualname, words[word.lower()]
        return None

    def _outcomes(self, files: list[str], selection: Path, extra: dict, timeout: float | None = None,
                  root: Path | None = None) -> dict:
        """The selected tests of yours, run once in a fresh process: {test id: {"outcome", "failure", ...}}, and each
        of their files, by its path: "passed" when it loaded, "failed" when it couldn't be. A run
        stopped at its time limit writes no record at its end, so each test's outcome also goes to a file the moment
        the test ends, and the tests that ended before the stop keep theirs. Found on SWE-bench: a batch of
        xarray-7393's other test files that _related_round's time cut short lost every result in it, the failures
        that proved the wrong patch wrong among them (run 50872329251 against 50882807125). root: where they run,
        your project, or a copy of the old one (_broken_readers)."""
        record, ended = self.ws.file("outcomes"), self.ws.file("ended")
        where = self.root if root is None else root
        sandbox.run(self._pytest(files, where), where,
                    self._suite_env(dict(extra, LLMPROOF_SELECT=str(selection), LLMPROOF_OUTCOMES=str(record),
                                         LLMPROOF_ENDED=str(ended)), where),
                    self.o.suite_timeout if timeout is None else timeout)
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
            return {**(data.get("files") or {}), **data["tests"]}
        except (OSError, ValueError, KeyError, TypeError):
            return _ended_tests(ended)

    # ---------------------------------------------------------------- mutation testing

    def _mutants(self) -> list:
        targets = [t for t in self.targets if t.key in self.current and t.changed]
        ops, problems = mutate.operators(self.root)  # yours first: the bugs your team knows to look for
        self.result.notes += problems
        mutants = mutate.from_operators(self.root, targets, ops, self.o.max_mutants)
        seen = {m.source for m in mutants}
        mutants += [m for m in mutate.generate(self.root, targets, self.o.mutants_per_function,
                                               self.o.max_mutants - len(mutants)) if m.source not in seen]
        if self.o.extra_mutants is not None:
            try:
                extra = list(self.o.extra_mutants(self.root, targets) or [])
            except Exception as exc:  # an optional helper must never stop the check
                self.note(f"could not get extra bugs to plant: {exc}")
                extra = []
            seen = {m.source for m in mutants}
            mutants += [m for m in extra if m.source not in seen]
        return [dataclasses.replace(m, id=f"m{i}") for i, m in enumerate(mutants, 1)]

    def _mutation(self, mutants: list, suite: dict) -> None:
        self.result.stats.mutants = len(mutants)
        # Replay first: a planted bug that changes no result on any input can never become a finding, so
        # running your tests against it would cost a whole run for nothing.
        with self.clock("replay"):
            replays = self._replay_all(mutants)
        observable = [m for m in mutants if replays[m.id] and replays[m.id] != "unchecked"]
        self.result.stats.unchecked = sum(1 for m in mutants if replays[m.id] == "unchecked")
        self.result.stats.skipped = len(mutants) - len(observable) - self.result.stats.unchecked
        statuses = self._run_mutants(observable, suite)
        owner = {(t.rel, t.qualname): t.key for t in self.targets}
        for m in mutants:
            key = owner.get((m.rel, m.qualname))
            if key is not None and (replays[m.id] == "unchecked" or statuses.get(m.id, ("",))[0] == "unchecked"):
                self.incomplete.add(key)
        verdicts = {m.id: ("unchecked", 0) if replays[m.id] == "unchecked" else ("changes nothing", 0) for m in mutants}
        for m in observable:
            status, covering = statuses.get(m.id, ("error", 0))
            verdicts[m.id] = ({"killed": "caught", "untested": "survived"}.get(status, status), covering)
        self.result.planted = [{"id": m.id, "file": m.rel, "line": m.line, "op": m.op, "verdict": verdicts[m.id][0],
                                "tests": verdicts[m.id][1]} for m in mutants]
        survivors = []
        for m in observable:
            status, covering = statuses.get(m.id, ("error", 0))
            if status == "unchecked":
                self.result.stats.unchecked += 1
            elif status == "killed":
                self.result.stats.killed += 1
            elif status in ("survived", "untested"):
                self.result.stats.survived += 1
                found = self._survivor(m, status, covering, replays[m.id])
                if found is not None:
                    survivors.append(found)
        self._cover(survivors)
        if self.result.stats.unchecked:
            why = {"proofs": f"llmproof already had {self.o.max_findings} proofs to show (--budget)",
                   "replaced": "a newer check of this project replaced this one"}.get(
                       self.stopped_by or "", f"the {self.o.budget:g}s budget ran out (--budget)")
            self.note(f"{plural(self.result.stats.unchecked, 'planted bug')} left unchecked: {why}")
        if self.result.stats.cached:
            self.note(f"reused {plural(self.result.stats.cached, 'planted-bug result')} from the cache "
                      f"({self.o.out}/cache): nothing they depend on has changed")
        for name, missed in self.uncovered.items():
            for c in self.candidates:
                if c.kind == "changed" and c.target.key == name:
                    c.extra["uncovered"] = len(missed)

    def _mutant_file(self, m: mutate.Mutant) -> Path:
        """The mutated module, written once to a file in the workspace (never into your project)."""
        replacement = self.ws.dir / "mutants" / f"{m.id}.py"
        if not replacement.exists():
            replacement.parent.mkdir(exist_ok=True)
            replacement.write_text(m.source, encoding="utf-8")
        return replacement

    def _mutant_job(self, m: mutate.Mutant) -> str:
        """The job file that points the pytest plugin at a mutant."""
        return str(self.ws.file("mutant", {"module": m.module, "file": str(self.root / m.rel),
                                           "replacement": str(self._mutant_file(m))}))

    def _run_mutants(self, mutants, suite) -> dict:
        statuses: dict[str, tuple] = {}
        cache_path: Path | None = self.root / self.o.out / "cache" / "mutants.json"
        if gitdiff.tracked(self.root, self.o.out):
            # A cached result is keyed by files a commit controls, so a committed cache could mark every
            # planted bug "caught" and switch the check off. Only a cache git doesn't track is trusted.
            cache_path = None
            self.note(f"git tracks files in {self.o.out}/, so llmproof did not use its planted-bug cache: a commit "
                      "could plant results there (remove them with git rm -r --cached)")
        cache = MutantCache(cache_path, self._state_hash())
        last = self.turn.old.get("verdicts", {}) if self.turn is not None else {}
        work, every = [], {}  # every: bug -> all the tests that run its line, when it runs against only some
        for m in mutants:
            key = (os.path.normcase(os.path.abspath(self.root / m.rel)), m.line)
            tests = sorted(suite["hits"].get(key, set()))
            then = last.get(self.turn.bug(m)) if self.turn is not None else None
            if not isinstance(then, dict) or not isinstance(then.get("tests"), list):
                then = None
            # The same bug in the same code (TurnCache keys both): a test unchanged since that failed with it still
            # does, and unchanged tests that passed with it still do. Only the others need to run.
            held = set(then["tests"]) & self.reused if then is not None and then.get("status") == "survived" else set()
            if not tests:
                statuses[m.id] = ("untested", 0)
            elif cache.get(m, tests) is not None:
                statuses[m.id] = (cache.get(m, tests), len(tests))
                self.result.stats.cached += 1
            elif then is not None and then.get("status") == "killed" and then.get("killer") in self.reused \
                    and then.get("killer") in tests:
                statuses[m.id] = ("killed", len(tests))
                self.killers[m.id] = then["killer"]
                self.result.stats.cached += 1
            elif held and not set(tests) - held:
                statuses[m.id] = ("survived", len(tests))
                self.result.stats.cached += 1
            elif held:
                every[m.id] = tests
                work.append((m, [n for n in tests if n not in held]))
            else:
                work.append((m, tests))

        def likeliest_first(m, tests):
            """Tests that name the mutated function, then the fastest: with -x a caught bug stops early."""
            name = m.qualname.split(".")[-1].lower()
            return sorted(tests, key=lambda n: (name not in n.lower(), suite["seconds"].get(n, 1.0), n))

        def run_chunk(m, tests, again: bool = False):
            """One pytest run of ``tests`` with planted bug ``m`` in place: killed, survived or error; unchecked
            when --budget runs out first. A run of its own ends with the budget: on llmshift, two that started
            just before it took the check 40 s past it. A run that hangs (past its time, or a test past its own)
            runs again with twice the time, and the bug counts as caught only if it hangs again, as a busy machine
            makes every run slower: on one, a full run of llmproof's own tests counted 3 planted bugs caught whose
            runs, about 3 s long, took more than their 20 s. A bug that hung a shared session (self.hung) starts
            with twice the time."""
            if self._out_of_time():
                return "unchecked"  # it waited for a worker until the budget was gone
            again = again or m.id in self.hung
            more = 2 if again else 1
            selection = self.ws.file("select", likeliest_first(m, tests))
            files = sorted({nodeid.split("::")[0] for nodeid in tests})
            limit = (20 + 3 * sum(suite["seconds"].get(n, 1.0) for n in tests)) * more
            left = None if self.deadline is None else self.deadline - time.monotonic()
            cut = left is not None and left < limit
            limits = self.ws.file("limits", {n: s * more for n, s in _hang_limits(tests, suite["seconds"]).items()})
            record = self.ws.file("outcomes")
            run = sandbox.run(self._pytest(["-x", *files]), self.root,
                              self._suite_env({"LLMPROOF_MUTANT": self._mutant_job(m), "LLMPROOF_SELECT": str(selection),
                                               "LLMPROOF_TEST_LIMITS": str(limits), "LLMPROOF_OUTCOMES": str(record)}),
                              max(1.0, left) if cut and left is not None else limit)
            if run.timed_out and cut:
                return "unchecked"  # the budget ended it, not a hang: it says nothing about the bug
            caught_by = None  # the test that failed, "" if none did: no record is a run the watchdog ended, as hung
            if run.code == 1 and not run.timed_out:
                try:  # the test that caught it, so the next check can reuse the verdict while that test is unchanged
                    ran = json.loads(record.read_text(encoding="utf-8"))["tests"]
                    caught_by = next((n for n, t in ran.items() if t.get("outcome") == "failed"), "")
                except (OSError, ValueError, KeyError, AttributeError):
                    pass
            if caught_by:
                self.killers.setdefault(m.id, caught_by)
            elif run.timed_out or (run.code == 1 and caught_by is None):
                # a hang counts, when it happens again with twice the time: your tests did not let the bug through
                return "killed" if again else run_chunk(m, tests, again=True)
            if run.code == 1:
                return "killed"  # a test failed, or a test file failed to load with the bug in place
            return "survived" if run.code == 0 else "error"

        # First a few shared sessions, about one per worker, try every planted bug a switched module
        # holds: a bug they catch is settled. One that survives runs again on its own below, since
        # one session can carry state from one planted bug to the next, and so can't prove a miss; so
        # does one they haven't caught within its share of time (_session_budget), and one a test hung with.
        verdict: dict[str, str] = self._switch_sessions(work, suite, likeliest_first)
        workers = self._workers()
        pending = collections.deque((m, t) for m, t in work if m.id not in verdict)
        running: dict = {}  # future -> the planted bug it runs
        parts_left: dict[str, int] = {}
        survived = 0  # with --budget, enough proofs stop the search
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while pending or running:
                while pending and len(running) < workers:
                    m, tests = pending.popleft()
                    if self._out_of_time() or self._enough_proofs(survived):
                        self.stopped_by = self.stopped_by or ("time" if self._out_of_time() else "proofs")
                        verdict[m.id] = "unchecked"
                        continue
                    # When the queue runs dry, free workers share this bug's tests: a bug that survives has
                    # to run every one of them, and would otherwise run them alone.
                    share = _parts_for(workers - len(running), len(pending))
                    parts = _split_tests(likeliest_first(m, tests), suite["seconds"], share) if share > 1 else [tests]
                    parts_left[m.id] = len(parts)
                    for part in parts:
                        running[pool.submit(run_chunk, m, part)] = m.id
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    owner = running.pop(future)
                    if future.cancelled() or owner in verdict:
                        continue  # another of its chunks already decided it
                    status = future.result()
                    if status == "survived":
                        parts_left[owner] -= 1
                        if parts_left[owner] == 0:
                            verdict[owner] = "survived"
                            survived += 1
                    else:
                        if status == "unchecked":
                            self.stopped_by = self.stopped_by or "time"
                        verdict[owner] = status
                        for other, whose in list(running.items()):
                            if whose == owner:
                                other.cancel()  # its chunks that haven't started never will
        for m, tests in work:
            status = verdict.get(m.id, "error")
            tests = every.get(m.id, tests)
            statuses[m.id] = (status, len(tests))
            if status in ("killed", "survived"):
                cache.put(m, tests, status)
        cache.save()
        if self.turn is not None:  # each verdict, with the tests it holds against, for the next check
            for m in mutants:
                status = statuses.get(m.id, ("",))[0]
                if status in ("killed", "survived"):
                    key = (os.path.normcase(os.path.abspath(self.root / m.rel)), m.line)
                    self.turn.verdicts[self.turn.bug(m)] = {"status": status, "killer": self.killers.get(m.id),
                                                            "tests": sorted(suite["hits"].get(key, set()))}
            self.turn.save()
        return statuses

    def _switch_sessions(self, work: list, suite: dict, order) -> dict:
        """The planted bugs that shared pytest sessions caught ({id: "killed"}), trying every bug in
        ``work`` that a switched module holds, in about one session per worker instead of one each."""
        runs = [(m, tests) for m, tests in work if m.id in self.switchable.get(m.rel, (None, ()))[1]]
        if not runs:
            return {}
        cost = {m.id: 5 + 3 * sum(suite["seconds"].get(n, 1.0) for n in tests) for m, tests in runs}
        groups: list[list] = [[] for _ in range(min(self._workers(), len(runs)))]
        totals = [0.0] * len(groups)
        for m, tests in sorted(runs, key=lambda run: -cost[run[0].id]):
            i = totals.index(min(totals))
            groups[i].append((m, tests))
            totals[i] += cost[m.id]

        def session(group: list) -> dict:
            if self._out_of_time():
                return {}
            rels = dict.fromkeys(m.rel for m, _ in group)
            swaps = [{"module": next(m.module for m, _ in group if m.rel == rel), "file": str(self.root / rel),
                      "replacement": str(self.switchable[rel][0])} for rel in rels]
            progress = self.ws.file("progress")
            job: dict[str, Any] = {"progress": str(progress), "runs": [{"id": m.id, "module": m.module, "tests": order(m, tests),
                                                       "limit": cost[m.id], "budget": _session_budget(tests, suite["seconds"])}
                                                      for m, tests in group]}
            if self.deadline is not None:
                job["stop_after"] = max(0.0, self.deadline - min(10.0, 0.2 * self.o.budget) - time.monotonic())
            tests = sorted({n for _, t in group for n in t})
            env = self._suite_env({"LLMPROOF_MUTANT": str(self.ws.file("mutant", swaps)),
                                   "LLMPROOF_SELECT": str(self.ws.file("select", tests)),
                                   "LLMPROOF_SWITCH": str(self.ws.file("switch", job)),
                                   "LLMPROOF_TEST_LIMITS": str(self.ws.file("limits", _hang_limits(tests, suite["seconds"])))})
            sandbox.run(self._pytest(sorted({n.split("::")[0] for n in tests})), self.root, env,
                        30 + sum(cost[m.id] for m, _ in group))
            try:
                done = json.loads(progress.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            caught = {i: "killed" for i, status in done.items() if status == "killed"}
            if isinstance(done.get("hung"), str):  # a test ran past its limit: on a busy machine, any test may. The
                self.hung.add(done["hung"])  # bug's own run decides, with twice the time (run_chunk)
            killers = done.get("killers")
            if isinstance(killers, dict):
                self.killers.update({i: n for i, n in killers.items() if isinstance(n, str) and i in caught})
            return caught

        caught: dict = {}
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            for found in pool.map(session, groups):
                caught.update(found)
        return caught

    def _workers(self) -> int:
        """--jobs, or by default half the CPU cores (at most 4): each planted bug is its own pytest run."""
        return self.o.jobs if self.o.jobs > 0 else max(1, min(4, (os.cpu_count() or 2) // 2))

    def _state_hash(self) -> str:
        """Everything a cached planted-bug result depends on, besides the bug itself (see state_hash)."""
        return state_hash(self.root, self.changes, self.removed, self.asides)

    def _replay_bug(self, m: mutate.Mutant) -> dict | None:
        """Your inputs replayed with the planted bug in place: {target key: (target, {input: (yours, with
        the bug)})} for each changed function whose behaviour it changes. None when it changes none (or
        can't be replayed), so no test could ever be written to catch it."""
        group = self._observers(m)
        if not group:
            return None
        picks = {t.qualname: self._reaching(t, m) for t in group}
        specs = [self._spec(t, **self._picked(t, picks[t.qualname])) for t in group if picks[t.qualname] != []]
        if not specs:
            return None  # no input of yours runs its line, so it can change none of their results
        out = self._harness(self._job(m.module, self._paths(self.root, group[0].import_root), specs),
                            replacement=self._mutant_file(m), file=self.root / m.rel)
        if out.get("error"):
            return None
        return self._replayed(m, group, out["targets"], picks)

    def _replay_all(self, mutants: list) -> dict:
        """Each planted bug replayed on your inputs: {id: what _replay_bug gives, or "unchecked"}.

        The planted bugs of one file share a switched module (see mutate.switch), so a few processes,
        about one per worker, replay them all instead of one process each. A planted bug the module
        can't hold, or whose shared run fails, is replayed in a process of its own."""
        by_rel: dict[str, list] = {}
        for m in mutants:
            by_rel.setdefault(m.rel, []).append(m)
        work: list[tuple[Path | None, list]] = []
        switched: list[tuple[Path | None, list]] = []
        for rel, group in by_rel.items():
            path, ids = self._switched(rel, group)
            if ids:
                self.switchable[rel] = (path, set(ids))
                switched.append((path, [m for m in group if m.id in ids]))
            work += [(None, [m]) for m in group if m.id not in ids]
        total = sum(len(group) for _, group in switched)
        for path, group in switched:
            parts = max(1, min(len(group), round(self._workers() * len(group) / total)))
            work += [(path, group[i::parts]) for i in range(parts)]

        def replay(item) -> dict:
            path, group = item
            if self._out_of_time():
                return {m.id: "unchecked" for m in group}
            found = self._replay_switched(path, group) if path is not None else {}
            return {m.id: found[m.id] if m.id in found else self._replay_bug(m) for m in group}

        replays: dict = {}
        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            for found in pool.map(replay, work):
                replays.update(found)
        return replays

    def _switched(self, rel: str, group: list) -> tuple[Path | None, list[str]]:
        """The switched module holding a file's planted bugs, written once, and the ids it holds."""
        text, ids = mutate.switch((self.root / rel).read_text(encoding="utf-8"), group)
        if not ids:
            return None, []
        path = self.ws.dir / "mutants" / f"switched-{group[0].id}.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path, ids

    def _replay_switched(self, path: Path, group: list) -> dict:
        """Several planted bugs of one file replayed in one process, each picked in turn by the switched
        module's flag: {id: what _replay_bug gives}, leaving out any the run didn't reach."""
        m = group[0]
        watch = {bug.id: self._observers(bug) for bug in group}
        everyone = [t for t in self.targets if t.rel == m.rel and t.key in self.current]
        if not everyone:
            return {m.id: None for m in group}
        picks = {(bug.id, t.qualname): self._reaching(t, bug) for bug in group for t in watch[bug.id]}
        specs = [self._spec(t, **self._picked(t, picks[bug.id, t.qualname]), key=f"{bug.id}/{t.qualname}",
                            pick=bug.id)
                 for bug in group for t in watch[bug.id] if picks[bug.id, t.qualname] != []]
        if not specs:
            return {bug.id: None for bug in group}
        out = self._harness(self._job(m.module, self._paths(self.root, everyone[0].import_root), specs),
                            replacement=path, file=self.root / m.rel)
        if out.get("error"):
            return {}
        found = {}
        for bug in group:
            entries = {t.qualname: _UNREACHED if picks[bug.id, t.qualname] == [] else
                       out["targets"].get(f"{bug.id}/{t.qualname}") for t in watch[bug.id]}
            if all(entry is not None for entry in entries.values()):
                found[bug.id] = self._replayed(bug, watch[bug.id], entries,
                                               {t.qualname: picks[bug.id, t.qualname] for t in watch[bug.id]})
        return found

    def _observers(self, m: mutate.Mutant) -> list:
        """The changed functions whose results a planted bug can change: its own, and those in its file
        that call it, directly or through one another, by name. Only their results are replayed. A
        dunder method or a property runs without its name being written, so for those it is all of them."""
        group = [t for t in self.targets if t.rel == m.rel and t.key in self.current]
        mentions = self._mentions(m.rel)
        if mentions.get(m.qualname) is None:
            return group
        reach, names = {m.qualname}, {m.qualname.rsplit(".", 1)[-1]}
        grew = True
        while grew:
            grew = False
            for t in group:
                if t.qualname not in reach and (mentions.get(t.qualname) or set()) & names:
                    reach.add(t.qualname)
                    names.add(t.qualname.rsplit(".", 1)[-1])
                    grew = True
        return [t for t in group if t.qualname in reach]

    def _mentions(self, rel: str) -> dict:
        """{qualname: the names its code mentions} for a file's functions, read once per run. None for a
        function called without its name: a dunder method, or a property."""
        if rel not in self.mention_cache:
            try:
                tree = ast.parse((self.root / rel).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                tree = ast.Module(body=[], type_ignores=[])
            found: dict = {}
            for qualname, fn in mutate.functions_in(tree):
                found[qualname] = None if _runs_unnamed(qualname, fn) else \
                    {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)} | \
                    {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
            self.mention_cache[rel] = found
        return self.mention_cache[rel]

    def _replayed(self, m: mutate.Mutant, group: list, entries: dict, picks: dict | None = None) -> dict | None:
        """What _replay_bug gives, from the planted bug's outcomes ({qualname: harness entry}). ``picks`` says
        which of your inputs each entry replayed ({qualname: their numbers}, or None for all of them)."""
        found = {}
        for t in sorted(group, key=lambda t: t.qualname != m.qualname):  # the mutated function first
            cur, mut = self.current[t.key], entries.get(t.qualname)
            if not mut or mut["status"] != "ran":
                continue
            numbers = (picks or {}).get(t.qualname)
            if numbers is None:
                numbers = range(min(len(cur["outcomes"]), len(mut["outcomes"])))
            pairs = {i: (cur["outcomes"][i], b) for i, b in zip(numbers, mut["outcomes"])}
            differ = [i for i, (a, b) in pairs.items() if oc.same_outcome(a, b, self._declared(cur, i)) is False]
            if differ:
                found[t.key] = (t, {i: pairs[i] for i in differ})
        return found or None

    def _index_reach(self, t: Target, entry: dict, lines: list | None, start: int = 0) -> None:
        """Which changed lines each input ran, taken out of its outcome into {line: the inputs that ran it}: the
        inputs from ``start`` on, added to what the ones before them ran."""
        known = self.reach.get(t.key) if start else None
        by_line: dict[int, list] = known["by_line"] if known else {}
        for i in range(start, len(entry["outcomes"])):
            for line in (entry["outcomes"][i] or {}).pop("lines", None) or ():
                by_line.setdefault(line, []).append(i)
        if lines and not known:
            self.reach[t.key] = {"traced": set(lines), "by_line": by_line}

    def _reaching(self, t: Target, m: mutate.Mutant) -> list[int] | None:
        """The inputs of ``t`` whose call ran the planted bug's line in your code: the only ones it can
        change. None, so that all are replayed, when that isn't known: the line wasn't recorded, or it runs
        when the function is defined (a default value, a decorator), not when it is called."""
        reach = self.reach.get(t.key)
        if reach is None or m.line not in reach["traced"] or m.line < self._body_start(m):
            return None
        return reach["by_line"].get(m.line, [])

    def _picked(self, t: Target, numbers: list[int] | None) -> dict:
        """The inputs a planted bug is replayed on, for a spec: these, or all that the function ended on."""
        cur = self.current[t.key]
        return {"inputs": cur["inputs"], "leave": _untold(cur)} if numbers is None else {"inputs": [cur["inputs"][i] for i in numbers]}

    def _body_start(self, m: mutate.Mutant) -> int:
        """The first line of the body of the function a planted bug is in: the lines above it run when the
        function is defined. Past every line when the function isn't found, so nothing is assumed."""
        if m.rel not in self.body_starts:
            try:
                tree = ast.parse((self.root / m.rel).read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                tree = ast.Module(body=[], type_ignores=[])
            self.body_starts[m.rel] = {name: fn.body[0].lineno for name, fn in mutate.functions_in(tree)}
        return self.body_starts[m.rel].get(m.qualname, sys.maxsize)

    def _survivor(self, m: mutate.Mutant, status: str, covering: int, replay: dict) -> _Survivor | None:
        """The inputs where the surviving bug changes behaviour, from its replay."""
        in_change = None
        for t, pairs in replay.values():
            changed = self.changed_inputs.get(t.key, set()) | {*self.inside.get(t.key, ())}
            rows = self.current[t.key]["inputs"]
            # Inputs whose behaviour the change itself altered are left out: a test there would
            # pin the new behaviour, which is the human's call (see the behaviour-change finding).
            # So are inputs where your code crashes by accident: a test pinning a crash is no test anyone
            # would keep, whether the crash is a bug (reported as one) or comes from something llmproof
            # made up (an empty argparse.Namespace, the **kwargs a function passes on, left empty, an
            # object before its setup step). A deliberate raise is behaviour, and stays. And so are inputs on which what
            # your code did says nothing lasting of it (_keeps).
            stable = {i: pair for i, pair in pairs.items() if i not in changed and _keeps(*pair)
                      and not oc.is_crash(pair[0], self.root) and not _invented(pair[0], rows[i], self.current[t.key])}
            if stable:
                return _Survivor(m, "untested" if status == "untested" else "weak-tests", covering, t, stable)
            if in_change is None and any(i in changed for i in pairs):
                in_change = t
        if in_change is not None:
            self.uncovered.setdefault(in_change.key, []).append(m)
        else:
            self.result.stats.unproven += 1
        return None

    def _cover(self, survivors: list[_Survivor], per_function: int = 3) -> None:
        """Turn surviving bugs into as few tests as possible: each test catches as many as it can."""
        by_target: dict[str, list[_Survivor]] = {}
        for s in survivors:
            by_target.setdefault(s.target.key, []).append(s)
        capped = unwritable = 0
        for name, remaining in by_target.items():
            t, cur = remaining[0].target, self.current[name]
            meta, rows = self._meta(t, cur), cur["inputs"]
            made = 0
            while remaining and made < per_function:
                counts: dict[int, int] = {}
                for s in remaining:
                    for i in s.kills:
                        counts[i] = counts.get(i, 0) + 1
                chosen = None
                for i in sorted(counts, key=lambda i: (-counts[i], *simpler.weight(rows[i], rows[0]))):
                    killed = [s for s in remaining if i in s.kills]
                    try:
                        render.body(meta, rows[i], killed[0].kills[i][0], render.Imports(), self._args_for(killed, i))
                    except render.NotRenderable:
                        continue
                    chosen = i
                    break
                if chosen is None:
                    break
                # Lead with a bug that slips past on every system: flipping a platform check is caught by
                # tests that run on the other systems (llmshift's Linux CI), `return None` by none of them.
                killed = sorted((s for s in remaining if chosen in s.kills), key=lambda s: _flips_platform(s.mutant))
                remaining = [s for s in remaining if chosen not in s.kills]
                first = killed[0]
                expect, with_bug = first.kills[chosen]
                self.candidates.append(_Candidate(
                    "weak-tests" if any(s.kind == "weak-tests" for s in killed) else "untested", first.target, meta,
                    rows[chosen], expect, with_bug, self._args_for(killed, chosen), mutant=first.mutant,
                    also=[s.mutant for s in killed[1:]], line=first.mutant.line,
                    extra={"covering": max(s.covering for s in killed)}))
                made += 1
            if made < per_function:
                unwritable += len(remaining)  # no input that shows them can be written as a test
            else:
                capped += len(remaining)
        if capped:
            self.note(f"{plural(capped, 'more planted bug')} also went unnoticed; fix these first, then run "
                      "llmproof again")
        if unwritable:
            self.note(f"{plural(unwritable, 'planted bug')} went unnoticed, but no input that shows "
                      f"{'it' if unwritable == 1 else 'them'} can be written as plain Python, so there is no test "
                      "to show")

    @staticmethod
    def _args_for(killed: list[_Survivor], i: int) -> dict | None:
        """Argument states the test must check so that it catches every bug in ``killed``, and the programs asked for."""
        merged: dict = {}
        for s in killed:
            found = _arg_changes(*s.kills[i]) or {}
            if "ran" in merged and "ran" in found and len(found["ran"].get("told", ())) < len(merged["ran"].get("told", ())):
                del found["ran"]  # it says less than the one before
            for name, state in found.items():
                if name == "files":
                    state = {**merged.get("files", {}), **state}
                elif name != "out" and "at" in state and "at" in merged.get(name, {}):  # the places of each (apart.shown), or None where one can't be shown
                    places, more = merged[name]["at"], state["at"]
                    state = {"at": None if None in (places, more) else places + [place for place in more if place not in places]}
                merged[name] = state
        return merged or None

    # ---------------------------------------------------------------- shrinking and locating

    def _replay(self, *wanted: dict) -> list[dict]:
        """Run planned inputs: {(module, paths, replacement, file): [spec, ...]} -> {key: harness entry}, for each of these. The
        runs go side by side (--jobs), and what they found is read in turn, so it is the same whichever ends first."""
        found: list[dict] = [{} for _ in wanted]
        runs = []
        for into, groups in zip(found, wanted):
            for (module, paths, replacement, file), specs in groups.items():
                bug = Path(replacement) if replacement and replacement != OLD else None
                runs.append((into, self._job(module, list(paths), specs, old=replacement == OLD), bug, Path(file) if file else None))
        with ThreadPoolExecutor(max_workers=max(1, min(len(runs), self._workers()))) as pool:
            for (into, job, bug, _), out in zip(runs, pool.map(lambda run: self._run_harness(*run[1:]), runs)):
                out = self._understood(job, out, bug)
                if not out.get("error"):
                    into.update(out["targets"])
        return found

    def _references(self, c: _Candidate) -> tuple | None:
        """Where the version a candidate is compared against lives: (module, paths, replacement, file)."""
        t = c.target
        if c.kind in ("caller", "changed", "cant-fail", "law") and self.base_dir is not None:
            module, import_root = self._base_module(t)
            return module, tuple(self._paths(self.root, import_root)), OLD, None
        if c.kind in ("weak-tests", "untested"):
            return (t.module, tuple(self._paths(self.root, t.import_root)), str(self._mutant_file(c.bug)),
                    str(self.root / c.bug.rel))
        return None

    def _still_breaks(self, c: _Candidate, row: list, cur: dict | None, ref: dict | None):
        """(expect, other, check_args) if ``row`` still shows the candidate's problem and can be written down."""
        if cur is None or cur.pop("unfit", False) and not c.extra.get("unfit"):  # '' for a Literal["basic", "premium"]
            return None
        declared = self.current[c.target.key].get("declared", False) and not c.extra.get("unfit")
        shown = {"changed": (ref, cur), "cant-fail": (cur, ref), "weak-tests": (cur, ref), "untested": (cur, ref)}.get(c.kind)
        if shown and not (_alike(shown[0], c.expect) and _alike(shown[1], c.other)):  # a crash in a change that was asked for
            return None  # is never shown on what was asked for
        imp = render.Imports()
        try:
            if c.kind in ("caller", "changed") and ref is not None and self._same(ref, cur, declared) is False \
                    and (c.kind == "changed" or (ref["k"] == "ok" and _signed(c.target, cur) and (cur["k"], cur.get("x")) == (
                        (c.other or {}).get("k"), (c.other or {}).get("x")))):  # a caller: still broken in the same way
                render.body(c.meta, row, ref, imp, _arg_changes(ref, cur))
                return ref, cur, _arg_changes(ref, cur)
            if c.kind == "law" and ref is not None and _law(ref, c.extra["law"]) in ("held", "trivial") \
                    and _law(cur, c.extra["law"]) in ("broke", "raised"):
                changes = _arg_changes(ref, cur)
                render.law_lines(c.meta, row, c.extra["law"], c.extra["info"], imp, changes)
                return ref, cur, changes if c.extra["law"] == "pure" else None
            if c.kind == "cant-fail" and ref is not None and oc.same_outcome(ref, cur, declared) is False and _keeps(cur, ref):
                render.body(c.meta, row, cur, imp, _arg_changes(cur, ref))
                return cur, ref, _arg_changes(cur, ref)
            if c.kind in ("weak-tests", "untested") and ref is not None and _keeps(cur, ref) \
                    and oc.same_outcome(cur, ref, declared) is False:
                render.body(c.meta, row, cur, imp, _arg_changes(cur, ref))
                return cur, ref, _arg_changes(cur, ref)
            if c.kind == "crash" and oc.is_crash(cur, self.root) and (cur["x"], cur.get("at")) == (c.expect["x"], c.expect.get("at")):
                render.crash_lines(c.meta, row, cur, imp)
                return cur, None, None
            if c.kind == "contract" and cur["k"] == "ok" and cur.get("c"):
                render.contract_lines(c.meta, row, cur["c"], c.extra.get("declared", ""), imp)
                return cur, None, None
        except render.NotRenderable:
            return None
        return None

    def _shrink(self, rounds: int = 6) -> None:
        """Show each finding on the shortest and most ordinary input llmproof finds that still shows it (simpler.py)."""
        def typical(c: _Candidate) -> list:
            return self.current[c.target.key]["inputs"][0]

        def heavy(c: _Candidate, row: list) -> tuple:
            return simpler.weight(row, typical(c))

        def yours(c: _Candidate) -> bool:
            """Whether it is a call your tests make, and one read at a glance: no other says more to you."""
            cur = self.current[c.target.key]
            return any(cur["inputs"][i] == c.row for i in cur.get("yours", ())) and len(self._call_text(c)) <= 60

        todo = [c for c in self.candidates if not c.also and not c.extra.get("import") and not c.extra.get("sequence")
                and "earlier" not in c.extra and not c.extra.get("fault") and (heavy(c, c.row)[0] > 1 or heavy(c, c.row)[1] > 40) and not yours(c)]
        held: dict[int, tuple] = {}  # of the round before: the input, and each change to it that still showed the finding
        until = min(time.monotonic() + SHRINK_FOR, self.deadline - min(10.0, 0.2 * self.o.budget) if self.deadline else float("inf"))
        for n in range(rounds):
            plans: dict[int, list] = {}
            for c in todo:
                before, changes = held.pop(id(c), (c.row, []))
                both = [simpler.made(before, change) for change in simpler.together(changes)]
                plans[id(c)] = [({}, row) for row in both if heavy(c, row) < heavy(c, c.row)] + simpler.plan(c.row, typical(c))
                if c.kind == "cant-fail" and _uses_any(c.row, self.intent_consts):  # "like 20 for 20%": picked for its 20
                    plans[id(c)] = [(change, row) for change, row in plans[id(c)] if _uses_any(row, self.intent_consts)]
            todo = [c for c in todo if plans[id(c)]]
            if not todo or n > 1 and time.monotonic() > until:
                return
            here: dict = {}
            there: dict = {}
            for i, c in enumerate(todo):
                t = c.target
                spec = self._spec(t, inputs=[row for _, row in plans[id(c)]], key=f"s{i}", fit=True, budget=4.0,
                                  call_timeout=min(self.o.call_timeout, 1.0))
                if c.kind == "law":  # the law checked again on each simpler input
                    spec["laws"] = [c.extra["law"]]
                here.setdefault((t.module, tuple(self._paths(self.root, t.import_root)), None, None), []).append(spec)
                where = self._references(c)
                if where is not None:
                    there.setdefault(where, []).append(spec)
            mine, theirs = self._replay(here, there)
            improved = []
            for i, c in enumerate(todo):
                cur_entry, ref_entry = mine.get(f"s{i}"), theirs.get(f"s{i}")
                if cur_entry is None or cur_entry.get("status") != "ran":
                    continue
                good = []
                for j, (change, row) in enumerate(plans[id(c)]):
                    ref = ref_entry["outcomes"][j] if ref_entry and ref_entry.get("status") == "ran" else None
                    update = self._still_breaks(c, row, cur_entry["outcomes"][j], ref)
                    if update is not None:
                        good.append((change, row, update))
                if good:
                    held[id(c)] = (c.row, [change for change, _, _ in good if change])
                    _, c.row, (c.expect, c.other, c.check_args) = min(good, key=lambda one: heavy(c, one[1]))
                    improved.append(c)
            todo = improved

    def _line(self, rel: str, lineno: int) -> dict | None:
        try:
            text = (self.root / rel).read_text(encoding="utf-8").splitlines()[lineno - 1].strip()
        except (OSError, IndexError, UnicodeDecodeError):
            return None
        return {"file": rel, "line": int(lineno), "code": text}

    def _locate(self) -> None:
        """The suspect line of each finding: the changed line its breaking input runs."""
        traced: dict = {}
        for n, c in enumerate(self.candidates):
            if c.kind == "caller" or c.extra.get("import") or c.extra.get("sequence") or c.extra.get("fault"):
                continue  # its suspect is the line the import failed on; a sequence has no one call to trace
            if c.kind in ("weak-tests", "untested"):
                c.suspect = self._line(c.bug.rel, c.bug.line)
            elif c.kind == "crash" and c.expect.get("at") and oc.in_project(c.expect["at"][0], self.root):
                rel = Path(c.expect["at"][0]).resolve().relative_to(self.root.resolve()).as_posix()
                c.suspect = self._line(rel, c.expect["at"][1])
            else:
                t = c.target
                traced.setdefault((t.module, tuple(self._paths(self.root, t.import_root)), None, None), []).append(
                    self._spec(t, inputs=[*(c.extra.get("earlier") or []), c.row], key=f"l{n}", trace=True))
        if not traced:
            return
        found, = self._replay(traced)
        for n, c in enumerate(self.candidates):
            entry = found.get(f"l{n}")
            if entry and entry.get("status") == "ran" and entry["outcomes"][-1]:
                ran = set(entry["outcomes"][-1].get("lines", []))
                hit = sorted(ran & c.target.changed)
                if hit:
                    c.suspect = self._line(c.target.rel, hit[0])

    # ---------------------------------------------------------------- writing and checking the tests

    def _environment(self, t: Target, pattern: re.Pattern = _ENVIRONMENT) -> str | None:
        """What outside this machine-independent world the function reads, such as os.name, if anything."""
        try:
            lines = (self.root / t.rel).read_text(encoding="utf-8").splitlines()[t.lineno - 1:t.end_lineno]
        except (OSError, UnicodeDecodeError):
            return None
        match = pattern.search("\n".join(lines))
        return match.group(0).rstrip(" (") if match else None

    def _system(self, t: Target) -> str | None:
        """os.name, sys.platform or platform.system(), if the function asks which system it runs on."""
        return self._environment(t, _PLATFORM)

    def _facts(self, c: _Candidate) -> list:
        facts = self._kind_facts(c)
        system, reads = self._system(c.target), self._environment(c.target)
        if system:
            facts.append(("depends on", f"{system}: this test pins what the code does on {SYSTEM}, and runs only "
                                        "there; other systems can rightly answer differently"))
        elif reads:
            facts.append(("depends on", f"{reads}: the test pins what the code does on this machine"))
        missing = _working_folder(c.expect, c.other)
        if missing and "programs" not in (c.extra.get("fault") or {}):
            facts.append(("depends on", f"the folder it runs in: {missing!r} isn't there, nor in your project's folder"))
        beyond = _beyond(c)
        if beyond:
            facts.append(("your machine", f"the call needs {lacks.named([beyond])}, nor does the test"))
        if _runs_programs(c) and (not beyond or oc.told(c.expect) or oc.told(c.other or {})):
            ends, asked = (c.extra.get("fault") or {}).get("programs", 0), oc.told(c.expect) or oc.told(c.other or {})
            these = "these programs" if ends != 0 or "ran" in (c.check_args or {}) else \
                f"the programs it asks for (`{oc.around(asked[0])}`{f' and {len(asked) - 1} more' if len(asked) > 1 else ''})"
            facts.append(("programs", f"llmproof starts none of {these}, nor does the test: each " + (
                "ends at once, as if it had done what it was asked" if ends == 0 else "fails at once" if ends else "is missing"))
                if not asked or not all(map(oc.is_a_call, asked)) else
                ("your machine", "llmproof does none of this to it, nor does the test: what the call asks for is noted, and nothing happens"))
        return facts

    def _call_text(self, c: _Candidate) -> str:
        if c.extra.get("sequence"):
            return c.extra["text"]
        if c.kind == "law":  # as the law's test makes it: Tag(name='a') == Tag(name=' a'), say
            return render.law_lines(c.meta, c.row, c.extra["law"], c.extra["info"], render.Imports(), c.check_args)[1]
        if c.extra.get("script"):
            return f"python -m py_compile {c.target.rel}"
        if c.extra.get("import"):
            return f"import {c.extra['import']}"
        call, *before = [render.spoken(c.meta, row) for row in [c.row, *(c.extra.get("earlier") or [])]]
        return call if not before else f"{call} a second time" if before == [call] else f"{call} right after {' and '.join(before)}"

    def _kind_facts(self, c: _Candidate) -> list:
        if c.extra.get("import"):
            where, old_error = c.suspect or {}, c.extra.get("old_error")
            facts = [("input", self._call_text(c)),
                     ("before", f"can't be imported here either, for another reason: {old_error}" if old_error
                      else "not there: the change adds this file" if c.kind == "crash"
                      else "compiled" if c.extra.get("script") else "imported"),
                     ("now", f"raises {c.extra['error']}"),
                     ("where", f"{where.get('file', c.target.rel)}, line {where.get('line', c.line)}")]
            if c.extra.get("deleted"):
                name, file = c.extra["deleted"]
                facts.append(("deleted", f"this change removed {name} from {file}, but the import still needs it"))
            elif c.extra.get("absent"):
                facts.append(("not there", c.extra["absent"]))
            facts += [("your tests", said) for said, _ in c.extra.get("unloaded", [])]
            return facts + self._caller_facts(c)
        call = self._call_text(c)

        def say(outcome):
            return oc.describe(outcome, render.text)

        if c.kind == "caller":
            before, now = _describe_pair(c.expect, c.other, c.meta.get("params"))
            return [("input", call), ("before", before), ("now", now), *self._caller_facts(c),
                    ("differs on", f"{c.extra['differs']} of {plural(c.extra['compared'], 'input')} that ran that line")]
        if c.kind == "changed":
            before, now = _describe_pair(c.expect, c.other, c.meta.get("params"))
            unit = c.extra.get("unit", "input")
            facts = [("input", call), ("before", before), ("now", now),
                     ("differs on", f"{c.extra['differs']} of {plural(c.extra['compared'], unit)} tried")]
            if len((c.extra.get("sequence") or {}).get("steps", ())) > 1:
                facts.insert(3, ("alone", "each call behaves as before on a fresh object: the change shows only "
                                          "through what the earlier calls left in it"))
            if c.extra.get("earlier"):
                facts.insert(3, ("alone", f"it does as before: {_kept(c.extra['kept'])}"))
            if c.extra.get("inside"):
                facts.insert(3, ("because", c.extra["inside"]))
            if c.extra.get("fault"):
                how = "the test moves it aside" if "gone" in c.extra["fault"] else \
                    "made to happen, as the real call fails" if "places" in c.extra["fault"] else "made to happen"
                facts.insert(1, ("when", f"{c.extra['when']} ({how})"))
                facts.insert(4, ("otherwise", _otherwise(c.extra.get("away"), c.extra.get("asks", False))))
            left = [state for name, state in (c.check_args or {}).items() if name not in ("ran", "out", "files", "result", "error")]
            if c.target.key in self.varying:
                facts.insert(3, ("varies", f"{self._what_varies(c.target.key)}, from one call to the next (the clock, a made-up id or chance): of "
                                           "that, only what stays the same is compared"))
            if left and not self._new_defaults_within(c) and not (  # its objects were others from the start, or it is said there already
                    all(map(told_mod.holds, left)) and " calling " in before + now):
                facts.insert(3, ("arguments", "it now leaves its arguments in a different state"))
            for name, was, new in reversed(self._new_defaults(c)):
                facts.insert(1, ("left out", f"{name}, whose default was {render.text(was)} and is {render.text(new)} now"))
            if c.extra.get("crash"):
                facts.insert(3, ("crash", f"it now raises by accident where it returned, on {c.extra['crash']} of "
                                          f"the inputs tried" + (f"; the task asks for a change here "
                                                                 f"(\"{c.extra['asked']}\"), not for a crash"
                                                                 if c.extra.get("asked") else "")))
            if c.extra.get("uncovered"):
                facts.append(("your tests", f"no test checks the new behaviour: "
                                            f"{plural(c.extra['uncovered'], 'planted bug')} in it went unnoticed"))
            for test_id in c.extra.get("weak_new_tests", [])[:3]:
                facts.append(("your new test", f"{test_id} runs this code but passes on the old version too"))
            return facts
        if c.kind == "law":
            raised = _law(c.other, c.extra["law"]) == "raised"
            return [("law", _law_text(c)), ("input", call),
                    ("before", f"kept on all {plural(c.extra['kept'], 'input')} it applied to"),
                    ("now", "broken on this input" + (": a call the law makes raises" if raised else "")),
                    ("broken on", f"{c.extra['broken']} of the inputs tried")]
        if c.kind == "cant-fail":
            tests = c.extra["tests"]
            more = f" (and {plural(len(tests) - 1, 'more')})" if len(tests) > 1 else ""
            now, before = _describe_pair(c.expect, c.other)
            return [("your test", tests[0] + more), ("old code", "it passes there too, so it cannot catch this change"),
                    ("input", call), ("before", before), ("now", now),
                    ("asked for", f"the intent names {c.extra['phrase']!r}"
                                   + (f" ({c.extra['via']} hands it to this function)" if c.extra.get("setting") else
                                      f" ({c.extra['via']}, which calls this function)" if c.extra.get("via") else ""))]
        if c.kind == "crash":
            where = c.suspect or {}
            return [("input", call), ("now", say(c.expect)),
                    ("where", f"{where.get('file', c.target.rel)}, line {where.get('line', c.line)}"),
                    ("not there", c.extra["absent"]) if c.extra.get("absent") else
                    ("why it counts", "every argument matches the function's type hints"),
                    ("crashes on", f"{c.extra['count']} of {c.extra['total']} inputs tried")]
        if c.kind == "contract":
            got = c.expect["c"]
            returned = render.text(c.expect["r"])
            if got["where"] != "result":
                returned += f" (an item of type {got['got']})"
            return [("input", call), ("declared", f"-> {c.extra.get('declared', '')}"), ("returned", returned)]
        m, covering = c.bug, c.extra.get("covering", 0)
        if c.kind == "untested":  # a test outside the ones that ran may run it: then say which ran
            tests = "no test runs this line" if self.tests_run is None else f"none of {self.tests_run} runs this line"
        else:
            tests = (f"{plural(covering, 'test')} {'runs' if covering == 1 else 'run'} this line and "
                     f"{'passes' if covering == 1 else 'pass'} with the bug")
        caught, with_bug = _describe_pair(c.expect, c.other)
        facts = [("bug", m.description + (f" ({m.why})" if m.why else "")), ("your tests", tests),
                 ("catch", f"{call} {caught}"), ("with the bug", with_bug)]
        if c.also:
            more = "; ".join(f"line {x.line}: `{x.after}`" if x.after else f"line {x.line} deleted" for x in c.also[:3])
            facts.insert(1, ("also catches", f"{plural(len(c.also), 'more planted bug')} ({more})"))
        return facts

    @staticmethod
    def _caller_facts(c: _Candidate) -> list:
        """Why a caller the change forgot broke, and where else your code uses what it broke on."""
        t = c.target
        if c.kind != "caller":
            return []
        lines = f"line {min(t.aim)}" + (f" and {len(t.aim) - 1} more" if len(t.aim) > 1 else "")
        return [("because", f"it uses {t.uses} ({t.rel}, {lines})")] + \
            ([("used too", ", ".join(t.also[:8]) + (f" and {len(t.also) - 8} more places" if len(t.also) > 8 else ""))]
             if t.also else [])

    def _expected_actual(self, c: _Candidate) -> tuple[str, str]:
        if c.extra.get("import"):
            return f"{'compiles' if c.extra.get('script') else 'imports'} without an error", f"raised {c.extra['error']}"
        if c.kind == "crash":
            return "no accidental error", oc.describe(c.expect, render.text)
        if c.kind == "contract":
            return f"a value of type {c.extra.get('declared', '')}", f"returned {render.text(c.expect['r'])}"
        if c.kind == "law":
            raised = _law(c.other, c.extra["law"]) == "raised"
            return _law_formula(c), "broken: a call the law makes raises" if raised else "broken on this input"
        return _describe_pair(c.expect, c.other, c.meta.get("params"))

    def _source(self, c: _Candidate, name: str, command: str) -> str:
        imp = render.Imports()
        t, short = c.target, self.base.sha[:7]
        if c.extra.get("import"):
            module, where = c.extra["import"], c.suspect or {}
            raises = f"  # on your code this raises {c.extra['error'][:90]}"
            lines, does = [f"import {module}{raises}"], f"`import {module}`"
            doc = [f"llmproof: {module} {'does not import' if c.kind == 'crash' else 'no longer imports'}", ""]
            if c.extra.get("script"):  # none of your files imports it: importing it would run it
                doc = [f"llmproof: {c.target.rel} {'does not' if c.kind == 'crash' else 'no longer'} parse"
                       f"{'' if c.kind == 'crash' else 's'}", ""]
                lines = [f"loader = {imp.module('importlib.util')}.find_spec({module!r}).loader  # found, not run",
                         f"loader.get_code({module!r}){raises}"]
                does = f"compiling {c.target.rel}"
            if c.kind == "crash":
                doc += [f"This change adds it, and {does} raises", c.extra["error"],
                        f"at {where.get('file', t.rel)}, line {where.get('line', c.line)}.", ""]
            elif c.extra.get("deleted"):
                gone, file = c.extra["deleted"]
                doc += [f"This change removed {gone} from {file}, but", f"{where.get('file', t.rel)}, line "
                        f"{where.get('line', c.line)} still imports it, so `import {module}` raises", c.extra["error"], ""]
            else:
                doc += [f"Before this change ({short}), {does} worked. Now it raises", c.extra["error"],
                        f"at {where.get('file', t.rel)}, line {where.get('line', c.line)}.", ""]
            if c.kind == "crash":
                doc += ["This test does that, so it fails on your code."]
            elif c.extra.get("script"):
                doc += [f"This test compiles it and runs none of it: it fails on your code and passes on {short}."]
            elif c.extra.get("old_error"):
                doc += ["The old version can't be imported on this machine either, for another reason",
                        f"({c.extra['old_error']}), so this test was only run on your code, where it fails."]
            else:
                doc += [f"This test imports it, so it fails on your code and passes on {short}."]
        elif c.kind == "caller":
            lines, call_text = render.body(c.meta, c.row, c.expect, imp, c.check_args)
            before, now = _describe_pair(c.expect, c.other, c.meta.get("params"))
            doc = [f"llmproof: the change breaks {t.name}, which it didn't update", "",
                   f"{t.rel}, line {min(t.aim)}, uses {t.uses}.",
                   f"Before this change ({short}), {call_text} {_ended(before)}", f"Now it {_ended(_present(now))}", "",
                   f"This test pins what it did, so it fails on your code and passes on {short}.",
                   "Update that line, or give back what it uses."]
        elif c.kind == "changed" and c.extra.get("fault"):
            fault = c.extra["fault"]
            lines, call_text = render.body(c.meta, c.row, c.expect, imp, c.check_args)
            if "places" in fault:
                patches = []
                for where, create, error, args in fault["places"]:
                    exc_module, _, exc_name = error.rpartition(".")
                    raised = f"{imp.module(exc_module)}.{exc_name}" if exc_module else imp.name("builtins", exc_name)
                    patches.append(f"{imp.name('unittest', 'mock')}.patch({where!r}, side_effect={raised}({', '.join(map(repr, args))})"
                                   f"{', create=True' if create else ''})")
                lines = [*(f"{'     ' if n else 'with '}{patch}{':' if patch is patches[-1] else ', ' + chr(92)}"
                           for n, patch in enumerate(patches)), *(f"    {line}" for line in lines)]
            before, now = _describe_pair(c.expect, c.other)
            doc = [f"llmproof: behaviour changed in {t.name} when {c.extra['when']}", "",
                   f"When that happens, before this change ({short}), {call_text} {_ended(before)}",
                   f"Now it {_ended(_present(now))}", f"W{_otherwise(c.extra.get('away'), c.extra.get('asks', False))[1:]}.", "",
                   "This test makes the same failure happen, raised the way the real call raises it, and pins the" if "places" in fault
                   else f"This test runs without {fault['gone']}, which conftest.py moves aside for it, and pins the" if "gone" in fault
                   else "This test has each program it asks for end so, as conftest.py starts none, and pins the",
                   f"old behaviour: it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
        elif c.kind == "changed" and c.extra.get("sequence"):
            sequence = c.extra["sequence"]
            lines, _ = render.sequence(sequence["self"], sequence["steps"], render.as_shown(c.expect, c.check_args), imp, (c.check_args or {}).get("ran"))
            before, now = _describe_pair(c.expect, c.other)
            doc = [f"llmproof: behaviour changed in {t.name}, seen through the calls after it", "",
                   f"Before this change ({short}), on one object:", *(f"    {line}" for line in c.extra["text"].split("; ")),
                   f"the last call {_ended(before)} Now it {_ended(_present(now))}",
                   *(["Each call alone, on a fresh object, behaves as before: the change shows only through",
                      "what the earlier calls left in the object.", ""] if len(sequence["steps"]) > 1 else [""]),
                   f"This test pins the old behaviour, so it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
        elif c.kind == "changed":
            first = render.earlier(c.meta, c.extra.get("earlier") or [], imp)
            lines, call_text = render.body(c.meta, c.row, c.expect, imp, c.check_args)
            before, now = _describe_pair(c.expect, c.other, c.meta.get("params"))
            doc = [f"llmproof: behaviour changed in {t.name}", "",
                   f"Before this change ({short}), {self._call_text(c) if first else call_text} {_ended(before)}",
                   f"Now it {_ended(_present(now))}", *([f"Alone, it does as before: {_kept(c.extra['kept'])}."] if first else []), "",
                   f"This test pins the old behaviour, so it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
            lines = [*first, *lines]
            if c.extra.get("crash"):  # not from a raise statement: Python or a call stopped it, where it returned
                doc[-1] = ("It raises by accident, where it used to return: a change rarely means that, even one "
                           "the task asked for. If yours did, delete the test.")
        elif c.kind == "law":
            lines, call_text = render.law_lines(c.meta, c.row, c.extra["law"], c.extra["info"], imp, c.check_args)
            by_raising = _law(c.other, c.extra["law"]) == "raised"
            doc = [f"llmproof: {t.name} breaks a law the old code kept", "",
                   f"The law: {_law_text(c)} ({_law_formula(c)}).",
                   f"Before this change ({short}), it held on all {plural(c.extra['kept'], 'input')} it applied to.",
                   f"Now it breaks on {call_text}" + (", where a call the law makes raises." if by_raising else "."), "",
                   f"This test checks the law on that input: it fails on your code and passes on {short}.",
                   "A change rarely breaks a law like this on purpose. If yours did, delete the test."]
        elif c.kind == "cant-fail":
            lines, call_text = render.body(c.meta, c.row, c.expect, imp, c.check_args)
            now, before = _describe_pair(c.expect, c.other)
            doc = ["llmproof: your new test can't fail", "",
                   f"{c.extra['tests'][0]} runs {t.name}, but it passes on the old version ({short}) too,",
                   "so it cannot catch the change you asked for.", "",
                   f"This test can. Before the change, {call_text} {_ended(before)}",
                   f"Now it {_ended(_present(now))} The test pins the new behaviour:",
                   f"it passes on your code and fails on {short}. Add it to your tests."]
        elif c.kind == "crash":
            lines, call_text = render.crash_lines(c.meta, c.row, c.expect, imp)
            doc = [f"llmproof: {t.name} crashes on a valid input", "",
                   f"{call_text} {_ended(oc.describe(c.expect, render.text))}",
                   "Every argument matches the function's type hints, so the input is one callers may send."]
        elif c.kind == "contract":
            declared = c.extra.get("declared", "")
            lines, call_text = render.contract_lines(c.meta, c.row, c.expect["c"], declared, imp)
            doc = [f"llmproof: {t.name} returns a type it does not declare", "",
                   f"It is annotated -> {declared}, but {call_text} returned {render.text(c.expect['r'])}."]
        else:
            lines, call_text = render.body(c.meta, c.row, c.expect, imp, c.check_args)
            m = c.bug
            heading = "your tests miss a bug in" if c.kind == "weak-tests" else "no test covers"
            change = ([f"If line {m.line} of {m.rel} changed from", f"    {m.before}", "to", f"    {m.after}"] if m.after
                      else [f"If line {m.line} of {m.rel} were deleted:", f"    {m.before}"])
            on_system = f"on {SYSTEM}, " if self._system(t) else ""
            doc = [f"llmproof: {heading} {t.name}", "", *change,
                   f"{on_system}your tests would not notice: {dict(self._facts(c))['your tests']}.",
                   "This test catches that bug: it passes on your code and fails on the changed one.",
                   "Add it to your tests."]
            for other in c.also:
                doc.append(f"It also catches line {other.line} changing to: {other.after}" if other.after
                           else f"It also catches line {other.line} being deleted")
        system, reads = self._system(t), self._environment(t)
        decorators = []
        if system:
            # Never a bare assert of one system's answer: on another system a different answer is right.
            reason = f"pins what {t.qualname} does on {SYSTEM}; other systems can rightly differ"
            decorators = [f"@{imp.module('pytest')}.mark.skipif({imp.module('sys')}.platform != {sys.platform!r}, "
                          f"reason={reason!r})"]
            doc += ["", f"Note: {t.name} reads {system}, so its answer depends on the operating system. This test",
                    f"pins what it does on {SYSTEM}, and pytest skips it on other systems."]
        elif reads:
            doc += ["", f"Note: {t.name} reads {reads}, so this test pins what it does on the machine that",
                    "wrote it. On another operating system or setup, the expected value may differ."]
        doc += ["", f"Run it:  {command}"]
        fault = c.extra.get("fault") or {}
        return render.module_text(doc, name, lines, imp, decorators, c.extra.get("changes"), c.extra.get("folder", ""),
                                  [fault["gone"]] if "gone" in fault else None, programs=_runs_programs(c), ends=fault.get("programs", 0))

    def _finish(self) -> None:
        self._alone([c for c, _ in self.intended])
        for c, phrase in self.intended:
            before, now = _describe_pair(c.expect, c.other)
            self.result.intended.append({"function": c.target.name, "call": self._call_text(c), "before": before,
                                         "now": now, "matched": phrase, "via": c.extra.get("via", ""),
                                         "setting": c.extra.get("setting", "")})
        for c in self.fixed:
            before, now = _describe_pair(c.expect, c.other)
            self.result.intended.append({"function": c.target.name, "call": self._call_text(c), "before": before, "now": now,
                                         "fixed": c.extra["fixed"], "compared": c.extra["compared"]})
        _clear(self.findings_dir)
        self.result.findings += self.broken  # your own tests, already proven: they come first (KIND_ORDER)
        ordered = sorted(self.candidates, key=lambda c: (KIND_ORDER.index(c.kind), c.target.rel, c.line))
        if not ordered:
            return
        self.findings_dir.mkdir(parents=True, exist_ok=True)
        roots = sorted({t.import_root for t in self.scope})
        sandbox.write_own(self.findings_dir / "conftest.py", render.conftest(os.path.relpath(self.root, self.findings_dir), roots))
        used: set[str] = set()
        causes: set[str] = set()
        told: list[str] = []
        left, limit, given = ordered, self.o.max_findings, len(self.result.findings)
        while left and len(self.result.findings) - given < limit:  # one that can't be proven takes no other one's place
            room = limit - (len(self.result.findings) - given)
            batch, left = left[:room], left[room:]
            self._prove(batch, used, causes, told)
            left = [c for c in left if c.kind != "caller" or c.target.uses not in causes]  # those that a finding speaks for already
        if left:
            self.incomplete.update(c.target.key for c in left)
            next_time = [c for c in ordered if c.target.key in self.incomplete]  # the same again, where each function has one left
            self.note(left_over([c.target.name for c in left], limit, again=self.goes_on and len(next_time) < len(ordered)))
        if any(render.asks(f.test_source) for f in self.result.findings):
            sandbox.write_own(self.findings_dir / render.PROGRAMS, render.programs())
        if not self.result.findings:
            _clear(self.findings_dir)

    def _prove(self, candidates: list[_Candidate], used: set[str], causes: set[str], told: list[str]) -> None:
        """Write a test for each of these, run it on both versions, and report those it proves. ``used``: the names tests have so
        far. ``causes``: what the callers reported so far broke for. ``told``: the tests that proved nothing, as notes said so far."""
        written = []
        for c in candidates:
            suffix = LAW_SUFFIXES[c.extra["law"]] if c.kind == "law" else SUFFIXES[c.kind]
            name = stem = render.name_for_test(c.extra.get("import") or c.target.qualname, suffix)
            n = 2
            while stem in used:
                stem, n = f"{name}_{n}", n + 1
            used.add(stem)
            path = self.findings_dir / f"{stem}.py"
            rel = path.relative_to(self.root).as_posix()
            command = f"python -m pytest {rel}"
            try:
                sandbox.write_own(path, self._source(c, stem, command))
            except render.NotRenderable:
                self.result.stats.dropped += 1
                continue
            written.append((c, path, rel, command))
        if written:
            self.say(f"Checking each of the {plural(len(written), 'finding')} by running its test twice")
        checked = self._verify(written)
        late = [entry for entry in written if entry[2] not in checked and self._came_of_earlier(entry[0], entry[2])]
        for c, path, rel, command in late:
            sandbox.write_own(path, self._source(c, path.stem, command))
        checked.update(self._verify(late))
        saying = [entry for entry in written if entry[2] in checked and (self.wrote.get(entry[2]) or self.inner.get(entry[2]))]
        for c, path, rel, command in saying:  # it says which files its call changes, and where it runs: checked again as it is now
            c.extra.update(changes=sorted(self.wrote.get(rel) or ()), folder=self.inner.get(rel) or "")
            c.meta = dict(c.meta, folder=c.extra["folder"])
            sandbox.write_own(path, self._source(c, path.stem, command))
        again = self._verify(saying)
        for _, _, rel, _ in saying:
            if rel not in again:
                del checked[rel]
        for c, path, rel, command in written:
            if c.kind == "caller" and rel in checked:
                if c.target.uses in causes:  # broken for the same reason as one just reported, which names it
                    path.unlink()
                    continue
                causes.add(c.target.uses)
            if rel not in checked:
                path.unlink()
                self.result.stats.dropped += 1
                self.result.findings += [found for _, found in c.extra.get("unloaded", [])]  # proof all the same
                if len(told) < 3 and rel in self.why_dropped:  # what llmproof saw but couldn't prove: said, never counted
                    self.note(f"{c.target.name}: left out a difference llmproof saw, as the test that shows it "
                              f"{self.why_dropped[rel]}")
                    told.append(rel)
                continue
            if c.kind in ("weak-tests", "untested"):  # its "also catches" list may have shrunk
                sandbox.write_own(path, self._source(c, path.stem, command))
            expected, actual = self._expected_actual(c)
            m = c.mutant
            function, file = c.target.name, c.target.rel
            if c.extra.get("import"):  # the module is what broke, at the line its import failed on
                function, file = c.extra["import"], (c.suspect or {}).get("file", file)
            self.result.findings.append(Finding(
                c.kind, function, file, c.line, TITLES[c.kind], self._call_text(c), self._facts(c), expected, actual,
                c.suspect, rel, path.stem, path.read_text(encoding="utf-8"), command, checked[rel],
                None if m is None else {"line": m.line, "before": m.before, "after": m.after, "kind": m.op,
                                        "origin": m.origin}, None if {"sequence", "fault", "earlier"} & {*c.extra} else c.row))

    def _side(self, old: bool) -> dict:
        """How llmproof's own tests run your code, or its old version: it finds your files as it did when llmproof called it."""
        return {"LLMPROOF_HOME": str(self.ws.file("home", self._home(old, *sorted({t.import_root for t in self.scope}))))}

    def _run_tests(self, rels: list[str], extra: dict, old: bool = False) -> dict:
        """Run llmproof's own test files in a temporary folder: {file: (outcome, failure text)}. A file that said
        nothing (it didn't load, or pytest didn't start) is "missing", with what pytest said: a proof left out for it
        said only "missing", which told no one why (Windows CI, under --isolate). old: on the old version."""
        said: list = []
        tests = self._pytest_outcomes(rels, dict(extra, **self._side(old)), self.findings_dir, said=said)
        if tests is None:
            return {rel: ("timeout", "") for rel in rels}
        found = {nodeid.split("::")[0]: (t["outcome"], t.get("failure", "")) for nodeid, t in tests.items()}
        if "LLMPROOF_MUTANT" not in extra:  # what your code does, and not what a planted bug makes of it
            for nodeid, t in tests.items():
                self.wrote.setdefault(nodeid.split("::")[0], set()).update(t.get("wrote", ()))
                self.inner.setdefault(nodeid.split("::")[0], t.get("folder", ""))
        return {**{rel: ("missing", said[0]) for rel in rels}, **found}

    def _pytest_outcomes(self, rels: list[str], extra: dict, folder: Path, timeout: float | None = None,
                         each_file_alone: bool = False, said: list | None = None) -> dict | None:
        """Run test files of llmproof's folder ``folder`` (no conftest.py above it applies) in a temporary folder:
        {test id: {"outcome", "failure"}}, or None when the run took too long. ``each_file_alone``: a file that fails
        to load costs only its own tests; pytest otherwise runs none once one file fails to load."""
        record = self.ws.file("outcomes")
        cmd = [self.python, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:randomly",
               "-p", "no:cacheprovider", "-c", str(self.ws.dir / "pytest.ini"), "--rootdir", str(self.root),
               "--confcutdir", str(folder), *(["--continue-on-collection-errors"] if each_file_alone else []),
               *[str(self.root / rel) for rel in rels]]
        run = sandbox.run(cmd, self.ws.scratch(), self.ws.env(dict(extra, LLMPROOF_OUTCOMES=str(record))),
                          timeout or 60 + 15 * len(rels))
        if run.timed_out:
            return None
        if said is not None:  # what the run said, for a file that said nothing of how it went
            said.append(_telling_line(run.output))
        try:
            return dict(json.loads(record.read_text(encoding="utf-8"))["tests"])
        except (OSError, ValueError, KeyError, TypeError):  # no record, or a broken one: no test said how it went
            return {}

    def task_checks(self) -> None:
        """--task-checks: tests your agent writes from the intent without seeing the change, each run twice on the
        change and twice on the old code with llmproof's guard on (taskchecks.py). Reported apart from the proofs,
        and counted only with --count-task-checks: a model's reading of a task can be wrong."""
        found = self.result.task_checks = {
            "agent": "", "state": "skipped", "why": "", "written": 0, "confirmed": [], "failing": [], "unfit": [],
            "blocked": [], "left_out": 0, "counted": bool(self.o.count_task_checks), "folder": "", "cached": False}
        if not self.intent:
            found["why"] = "task checks need an intent: --intent, a commit message or the pull request's text"
            return
        try:
            argv = taskchecks.command(self.o.task_checks or "")
        except ValueError as exc:
            found.update(state="failed", why=str(exc))
            return
        found["agent"] = name = taskchecks.name(argv)
        functions, modules = self._task_functions()
        if not functions:
            found["why"] = "no changed function to write checks for"
            return
        text = taskchecks.prompt(self.intent.text, functions)
        # Like the other caches (T6): an answer a commit put there would choose the checks, so none is read or kept
        # when git tracks llmproof's folder.
        cache = None if gitdiff.tracked(self.root, self.o.out) else \
            self.root / self.o.out / "task-checks-cache" / f"{taskchecks.key(argv, text)}.txt"
        if cache is not None and cache.is_file() and not self.o.fresh:  # the same task and old code: answered
            reply, found["cached"] = cache.read_text(encoding="utf-8"), True
        else:
            self.say(f"Asking {name} to write checks from the intent, without the change")
            run = sandbox.ask(argv, self.ws.scratch(), taskchecks.agent_env(dict(os.environ)), text,
                              self.o.task_checks_timeout)
            reply, _, errors = run.output.partition(sandbox.ASKED)
            if run.timed_out or run.code != 0:
                last = (errors.strip() or reply.strip() or "no output").splitlines()[-1][:300]
                found.update(state="failed", why=f"{name} gave no answer in {self.o.task_checks_timeout:.0f} s"
                             if run.timed_out else f"{name} stopped with exit code {run.code}: {last}")
                return
            if cache is not None:
                sandbox.write_own(cache, reply)
        source = taskchecks.extract(reply)
        if not source.strip():
            found.update(state="none", why=f"{name} found nothing in the intent that it could check")
            return
        try:
            checks = taskchecks.allowed(source, modules, agent=name)
        except taskchecks.Rejected as exc:
            found.update(state="rejected", why=f"none of {name}'s checks ran: {exc}")
            return
        found.update(state="ran", written=len(checks.files) + len(checks.unfit),
                     unfit=[{"test": test, "why": why} for test, why in sorted(checks.unfit.items())])
        folder = self.root / self.o.out / "task-checks"
        _clear(folder)
        # The checks' imports are imported by conftest.py, before the guard goes on (_plugin._guard_from_here)
        sandbox.write_own(folder / "conftest.py", render.conftest(os.path.relpath(self.root, folder),
                                                                  sorted({t.import_root for t in self.targets}),
                                                                  preload=sorted(checks.modules)))
        rels = {}
        for test, body in checks.files.items():
            path = folder / f"test_task_{test[5:] if test.startswith('test_') else test}.py"
            sandbox.write_own(path, body)
            rels[test] = path.relative_to(self.root).as_posix()
        found["folder"] = folder.relative_to(self.root).as_posix()
        if rels:
            self.say(f"Running {plural(len(rels), 'task check')} twice on each version")
            self._judge_task_checks(rels, folder, found)

    def _judge_task_checks(self, rels: dict, folder: Path, found: dict) -> None:
        guard = {"LLMPROOF_GUARD": "1"}
        sides = {"new": dict(guard, **self._side(False)), **({"old": dict(guard, **self._side(True))} if self._export_base() else {})}
        files = sorted(rels.values())
        # Two runs on each version, side by side, each of every check in one process; a run that hangs is made
        # again a check at a time, so one check that hangs costs only its own result.
        jobs = [(side, n) for side in sides for n in range(2)]
        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            whole = dict(zip(jobs, pool.map(lambda job: self._pytest_outcomes(
                files, sides[job[0]], folder, taskchecks.SECONDS + 2 * len(files), each_file_alone=True), jobs)))
            hung = [(rel, side, n) for (side, n), out in whole.items() if out is None for rel in files]
            alone = dict(zip(hung, pool.map(lambda job: self._pytest_outcomes(
                [job[0]], sides[job[1]], folder, taskchecks.SECONDS), hung)))
        runs = {(rel, side, n): whole[side, n] if whole[side, n] is not None else alone[rel, side, n]
                for rel in files for side, n in jobs}
        loaded = any(runs[rel, "old", n] for rel in files for n in range(2) if "old" in sides)

        def states(runs: list, nodeid: str) -> list:  # a run that ran out of time says so for every test in it
            return [("timeout", "") if run is None else (run[nodeid]["outcome"], run[nodeid].get("failure", ""))
                    if nodeid in run else ("missing", "") for run in runs]

        for test, rel in sorted(rels.items()):  # one check, however many cases its parametrize list gives
            new = [runs[rel, "new", n] for n in range(2)]
            old = [runs[rel, "old", n] for n in range(2)] if "old" in sides and loaded else []
            ids = sorted({nodeid for run in new + old if run for nodeid in run if nodeid.split("::")[0] == rel})
            cases: dict = {}
            for nodeid in ids or [f"{rel}::{test}"]:
                outcome = taskchecks.Outcome(states(new, nodeid), states(old, nodeid))
                # A file that took a blocked step as it loaded is recorded under its own name, with no test's
                cases.setdefault(taskchecks.judge(outcome), []).append((nodeid.partition("::")[2] or test, outcome))
            # The case that says most: a blocked step, then a failure on your code, then a call that doesn't fit
            verdict = next(v for v in ("blocked", "fails", "unfit", "confirms", "holds", "unsteady") if v in cases)
            shown, outcome = cases[verdict][0]
            failures = [text for state, text in outcome.new + outcome.old if state == "failed"]
            if verdict == "confirms" and old:
                found["confirmed"].append(test)
            elif verdict == "fails":
                failure = f"it didn't finish in {taskchecks.SECONDS:.0f} s, twice" \
                    if outcome.new[0][0] == "timeout" else taskchecks.short_failure(outcome.new[0][1])
                found["failing"].append({"test": shown, "failure": failure,
                                         "old": outcome.old[0][0] if old else "", "file": rel,
                                         "command": f"python -m pytest {rel}"})
            elif verdict == "blocked":
                found["blocked"].append({"test": test, "why": taskchecks.blocked_step(
                    next(text for text in failures if taskchecks.GUARDED in text))})
            elif verdict == "unfit":
                found["unfit"].append({"test": test, "why": taskchecks.short_failure(failures[0]) if failures
                                       else "its file doesn't load on your code"})
            else:
                found["left_out"] += 1

    def task_examples(self) -> None:
        """--task-examples: the example the intent shows (a >>> or In [1]: transcript), its lines run as one session
        twice on each version, with the allowlist and the guard task checks have (examples.py). Reported apart from
        the proofs and never counted: an example can show what another version, or another machine, gave."""
        found = self.result.task_examples = {
            "state": "skipped", "why": "", "lines": 0, "stated": 0, "confirmed": [], "unchanged": [], "differs": [],
            "as_shown": 0, "unsteady": 0, "unfit": 0, "changed": False, "leaves_it": False, "blocked": None,
            "stopped": [], "file": "", "sources": [], "left_out": 0}
        if not self.intent:
            found["why"] = "task examples need an intent: --intent, a commit message or the pull request's text"
            return
        steps = [step for where, text in self.intent.parts for step in examples.transcripts(text, where)]
        found["sources"] = list(dict.fromkeys(step.where for step in steps))
        if not steps:
            found.update(state="none", why="the intent shows no example to run (a >>> or In [1]: transcript)")
            return
        try:
            session = examples.allowed(steps, {t.module.split(".")[0] for t in self.targets})
        except taskchecks.Rejected as exc:
            found.update(state="rejected", why=f"the intent's example didn't run: {exc}")
            return
        found["left_out"] = len(session.left_out)
        if not session.steps:
            found.update(state="none", why="the intent's example isn't Python 3")
            return
        if not self._export_base():
            found["why"] = "there is no old version to run the intent's example on"
            return
        folder = self.root / self.o.out / "task-examples"
        _clear(folder)
        # What the example imports is imported by conftest.py, before the guard goes on (_plugin._guard_from_here)
        sandbox.write_own(folder / "conftest.py", render.conftest(os.path.relpath(self.root, folder),
                                                                  sorted({t.import_root for t in self.targets}),
                                                                  preload=sorted(session.modules)))
        path = folder / "test_task_example.py"
        sandbox.write_own(path, examples.render(session))
        rel = path.relative_to(self.root).as_posix()
        steps = session.steps
        found.update(state="ran", lines=len(steps), stated=sum(examples.stated(s) is not None for s in steps),
                     file=rel)
        self.say(f"Running the intent's example ({plural(len(steps), 'line')}) twice on each version")
        guard = {"LLMPROOF_GUARD": "1"}
        sides = {"old": dict(guard, **self._side(True)), "new": dict(guard, **self._side(False))}
        jobs = [(side, n) for side in sides for n in range(2)]
        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            runs = dict(zip(jobs, pool.map(lambda job: self._pytest_outcomes(
                [rel], sides[job[0]], folder, examples.SECONDS, each_file_alone=True), jobs)))

        def shown(run: dict | None) -> dict | None:  # what each line showed, {"1": ..., ...}, if the run got that far
            test = (run or {}).get(f"{rel}::test_task_example")
            said = test.get("properties") if isinstance(test, dict) else None
            return said if isinstance(said, dict) else None

        for side, label in (("new", "your code"), ("old", "the old code")):
            if any(runs[side, n] is None for n in range(2)):
                found["stopped"].append(f"it didn't finish in {examples.SECONDS:.0f} s on {label}")
            elif any(shown(runs[side, n]) is None for n in range(2)):
                found["stopped"].append(f"it stopped before its end on {label}")
        found.update(examples.judge(steps, [shown(runs["old", n]) for n in range(2)],
                                    [shown(runs["new", n]) for n in range(2)]))

    def _task_functions(self) -> tuple[list, dict]:
        """The changed functions as the agent sees them (the old code, or a new one's signature), and what a check
        may import from each changed module: the functions and classes it defines, in either version."""
        functions: list = []
        modules: dict[str, set[str]] = {}
        old_paths = {c.path: c.old_path for c in self.changes}
        for t in self.targets:
            new_tree = _parsed(self.root / t.rel)
            old_path = old_paths.get(t.rel)
            old_tree = _parsed(self.base_dir / old_path) if old_path and self._export_base() else None
            modules[t.module] = modules.get(t.module, set()) | taskchecks.defined(new_tree, old_tree)
            old = dict(mutate.functions_in(old_tree)).get(t.qualname) if old_tree is not None else None
            if old is not None and self.base_dir is not None and old_path:
                lines = (self.base_dir / old_path).read_text(encoding="utf-8").splitlines()
                start = min([d.lineno for d in old.decorator_list] + [old.lineno])
                functions.append(taskchecks.Function(t.module, t.qualname,
                                                     "\n".join(lines[start - 1:old.end_lineno]) + "\n"))
            else:
                new = dict(mutate.functions_in(new_tree)).get(t.qualname) if new_tree is not None else None
                if new is not None:
                    functions.append(taskchecks.Function(t.module, t.qualname, taskchecks.signature(new), new=True))
        return functions, modules

    def _verify(self, written) -> dict[str, str]:
        """Run every test twice in fresh processes, and against the old code or the bug where that matters."""
        if not written:
            return {}
        rels = [rel for _, _, rel, _ in written]
        against_old = [rel for c, _, rel, _ in written if c.kind in ("caller", "changed", "cant-fail", "law")]
        jobs: dict[str, tuple] = {"first": (rels, {}), "second": (rels, {})}
        if against_old and self.base_dir is not None:
            jobs["old"] = (against_old, {}, True)
        # Each run is a fresh process of its own, in a folder of its own: side by side, as many at once as --jobs
        # allows, the two runs on your code and the one on the old code take the time of one
        with ThreadPoolExecutor(max_workers=min(len(jobs), self._workers())) as pool:
            done = dict(zip(jobs, pool.map(lambda job: self._run_tests(*job), jobs.values())))
        runs = [done["first"], done["second"]]
        old = done.get("old", {})
        short = self.base.sha[:7]
        # Whether each test-gap test fails with its planted bug, and then with each other bug it may catch: each
        # in a fresh process of its own, as before, but side by side.
        steady = {rel for _, _, rel, _ in written
                  if runs[0].get(rel, ("missing",))[0] == runs[1].get(rel, ("missing",))[0] == "passed"}
        gaps = [(c, rel) for c, _, rel, _ in written if c.kind in ("weak-tests", "untested") and rel in steady]
        fails = self._fail_checks([(rel, c.mutant) for c, rel in gaps])
        fails.update(self._fail_checks([(rel, m) for c, rel in gaps if fails[rel, c.mutant] for m in c.also]))
        checked = {}
        for c, _, rel, _ in written:
            states = [r.get(rel, ("missing", "")) for r in runs]
            state, failure = states[0]
            if states[1][0] != state:
                self.why_dropped[rel] = f"{states[0][0]} once and {states[1][0]} once on your code"
                continue  # flaky: it did not do the same thing twice
            before, was = old.get(rel, ("missing", ""))
            self.why_dropped[rel] = (f"{state} on your code" + (f" and {before} on {short}" if rel in old else "")
                                     + (f" ({_last_line(failure or was)})" if failure or was else ""))
            if c.kind in ("caller", "changed", "law"):
                if state == "failed" and before == "passed":
                    checked[rel] = f"fails on your code (2 fresh runs), passes on {short}"
                elif state == "failed" and c.extra.get("deleted") and c.extra.get("old_error") \
                        and c.extra["error"].split(" (")[0] in failure:
                    checked[rel] = ("fails on your code (2 fresh runs) on the name the change deleted; the old version "
                                    "can't be imported here to compare")
            elif c.kind == "cant-fail":
                if state == "passed" and before == "failed":
                    checked[rel] = f"passes on your code (2 fresh runs), fails on {short}"
            elif c.kind == "crash":
                if state == "failed" and c.expect["x"][1] in failure:
                    checked[rel] = f"fails on your code with {oc.exception_name(c.expect)} (2 fresh runs)"
            elif c.kind == "contract":
                if state == "failed":
                    checked[rel] = "fails on your code (2 fresh runs)"
            elif state == "passed" and fails.get((rel, c.mutant)):
                c.also = [other for other in c.also if fails.get((rel, other))]
                checked[rel] = "passes on your code (2 fresh runs), fails with the bug" + \
                    (f" and with {plural(len(c.also), 'more')}" if c.also else "")
        return checked

    def _fail_checks(self, pairs: list) -> dict:
        """{(test file, planted bug): whether the test fails with the bug}, each run in a process of its own."""
        if not pairs:
            return {}
        for _, m in pairs:
            self._mutant_file(m)  # written once, in turn, before the runs that read them start side by side
        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            return dict(zip(pairs, pool.map(lambda pair: self._fails_with(*pair), pairs)))

    def _fails_with(self, rel: str, m: mutate.Mutant) -> bool:
        """Whether the test file fails when the module is swapped for mutant ``m``."""
        with_bug = self._run_tests([rel], {"LLMPROOF_MUTANT": self._mutant_job(m)})
        return with_bug.get(rel, ("missing", ""))[0] in ("failed", "timeout")
