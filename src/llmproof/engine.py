"""Runs a check from start to finish: changed functions in, verified failing tests out.

1. Call each changed function on a few hundred inputs (typical calls, edge cases
   from its own constants, seeded random values) and record what it does.
2. Replay the same inputs on the version at the base commit. A difference is a
   behaviour change; a crash or a wrong return type in a new function is a bug.
3. Plant small bugs in the changed lines and run your tests against each one.
   A bug your tests miss is turned into a test that catches it.
4. Write every finding as a pytest file and run it. Only findings whose test
   really fails on your code (or really catches the bug) are reported.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import gitdiff, mutate, render, sandbox
from . import outcomes as oc
from .targets import Target, find_targets, module_name


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


@dataclass
class Options:
    path: str = "."
    base: str | None = None
    examples: int = 200  # inputs per function
    seed: int = 1234
    call_timeout: float = 2.0  # seconds for one call
    function_budget: float = 15.0  # seconds of calls per function and version
    mutants: bool = True
    max_mutants: int = 40
    mutants_per_function: int = 12
    tests: list = field(default_factory=list)  # paths passed to pytest for your own suite
    suite_timeout: float = 600.0
    python: str | None = None
    jobs: int = 1  # mutants tested at the same time
    out: str = ".llmproof"
    max_findings: int = 20
    max_functions: int = 40
    keep_workspace: bool = False
    extra_mutants: Callable | None = None  # (root, targets) -> list of Mutant, e.g. bugs an LLM proposed


KIND_ORDER = ("changed", "crash", "contract", "weak-tests", "untested")
TITLES = {"changed": "Behaviour changed", "crash": "Crashes on a valid input",
          "contract": "Returns a type it does not declare", "weak-tests": "Your tests miss a bug",
          "untested": "No test covers this change"}


@dataclass
class Finding:
    kind: str
    function: str
    file: str
    line: int
    title: str
    call: str
    facts: list  # (label, text) pairs, in report order
    test_file: str = ""
    command: str = ""
    checked: str = ""
    mutant: dict | None = None

    def to_json(self) -> dict:
        data = asdict(self)
        data["facts"] = [{"label": label, "text": text} for label, text in self.facts]
        return data


@dataclass
class Stats:
    functions: int = 0
    inputs: int = 0
    mutants: int = 0
    killed: int = 0
    survived: int = 0
    unproven: int = 0  # survived, but no input showed a difference: probably harmless
    dropped: int = 0  # candidate findings whose test did not behave as claimed
    seconds: float = 0.0


@dataclass
class Result:
    base: str = ""
    changed: list = field(default_factory=list)
    findings: list = field(default_factory=list)
    stats: Stats = field(default_factory=Stats)
    notes: list = field(default_factory=list)
    stopped: str | None = None

    @property
    def verdict(self) -> str:
        return "stopped" if self.stopped else "proof" if self.findings else "clean"


@dataclass
class _Candidate:
    kind: str
    target: Target
    meta: dict
    row: list
    expect: dict  # the outcome the test asserts; for a crash, the crash
    facts: list
    suffix: str
    check_args: dict | None = None
    mutant: mutate.Mutant | None = None
    line: int = 0
    also: list = field(default_factory=list)  # more mutants the same test catches


def check(options: Options, say: Callable[[str], None] = lambda _msg: None) -> Result:
    started = time.monotonic()
    result = Result()
    try:
        root = gitdiff.repo_root(Path(options.path).resolve())
        base = gitdiff.resolve_base(root, options.base, exclude=[options.out])
        changes = gitdiff.changed_files(root, base.sha, exclude=[options.out])
    except gitdiff.GitError as exc:
        result.stopped = str(exc)
        return result
    result.base = base.label
    targets, notes = find_targets(root, changes, base.sha)
    result.notes += notes
    if len(targets) > options.max_functions:
        result.notes.append(f"{len(targets)} functions changed; only the first {options.max_functions} were checked "
                            "(see --max-functions)")
        targets = targets[: options.max_functions]
    result.changed = [t.name for t in targets]
    if not targets:
        result.notes.append("No changed Python functions to check.")
    else:
        workspace = sandbox.Workspace(keep=options.keep_workspace)
        try:
            _Run(root, base, targets, options, workspace, say, result).go()
        finally:
            workspace.cleanup()
        if options.keep_workspace:
            result.notes.append(f"working files kept in {workspace.dir}")
    result.stats.seconds = round(time.monotonic() - started, 1)
    return result


def _arg_changes(ref: dict, other: dict) -> dict | None:
    """Arguments that ``ref`` left in a different state than ``other`` did (functions that change their inputs)."""
    if ref["k"] != "ok" or other["k"] != "ok":
        return None
    a, b = ref.get("m") or {}, other.get("m") or {}
    changed = {k: a[k] for k in a if k not in b or not oc.same_value(a[k], b[k])}
    return changed or None


def _simplicity(row: list, typical: list) -> tuple:
    """Sort key for inputs: closest to a typical call first, then shortest."""
    text = json.dumps(row)
    return sum(1 for a, b in zip(row, typical) if a != b), len(text), text


def _present(described: str) -> str:
    """'returned 25.0' -> 'returns 25.0', for sentences about the code as it is now."""
    for past, now in (("returned ", "returns "), ("raised ", "raises ")):
        if described.startswith(past):
            return now + described[len(past):]
    return described


@dataclass
class _Survivor:
    """A planted bug your tests missed, and the inputs on which it changes behaviour."""

    mutant: mutate.Mutant
    kind: str  # "weak-tests" (tests run the line) or "untested" (no test does)
    covering: int  # tests that run the mutated line
    target: Target  # the function whose behaviour it changes
    kills: dict  # input index -> (outcome on your code, outcome with the bug)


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


class _Run:
    def __init__(self, root: Path, base: gitdiff.Base, targets: list[Target], options: Options,
                 ws: sandbox.Workspace, say, result: Result):
        self.root, self.base, self.targets, self.o, self.ws, self.say = root, base, targets, options, ws, say
        self.result = result
        self.python = sandbox.find_python(root, options.python)
        self.current: dict[str, dict] = {}  # function -> what your code did on each input
        self.old: dict[str, dict] = {}  # function -> what the base version did on the same inputs
        self.changed_inputs: dict[str, set] = {}  # function -> inputs whose behaviour changed
        self.uncovered: dict[str, list] = {}  # function -> survivors whose effect is the change itself
        self.candidates: list[_Candidate] = []
        self.base_dir: Path | None = None
        self.findings_dir = root / options.out / "findings"

    def note(self, text: str) -> None:
        self.result.notes.append(text)

    def go(self) -> None:
        self.say(f"Checking {plural(len(self.targets), 'changed function')} against {self.base.label}")
        self._run_current()
        self._run_base()
        self._compare()
        if self.o.mutants and self.current:
            self._mutation()
        self._finish()

    # ---------------------------------------------------------------- running the harness

    @staticmethod
    def _paths(tree: Path, import_root: str) -> list[str]:
        return [str(tree / import_root), str(tree)] if import_root else [str(tree)]

    def _harness(self, job: dict, replacement: Path | None = None, file: Path | None = None) -> dict:
        """Run the harness, restarting it after a call that hangs, until every input has an outcome."""
        job = dict(job, sandbox=str(self.ws.sandbox))
        if replacement is not None:
            job["override"] = {"file": str(file), "replacement": str(replacement)}
        merged: dict = {"targets": {}, "error": None}
        pending = job["targets"]
        for _ in range(4):
            out_file = self.ws.file("harness-out")
            job_file = self.ws.file("harness-job", dict(job, targets=pending, out=str(out_file)))
            limit = 30 + sum(t.get("budget", 15) * (2 if t.get("repeat") else 1) for t in pending)
            run = sandbox.run([self.python, str(self.ws.harness), str(job_file)], self.ws.sandbox, self.ws.env(), limit)
            if not out_file.exists():
                merged["error"] = {"kind": "crash", "detail": run.output or "the harness stopped without output"}
                return merged
            out = json.loads(out_file.read_text(encoding="utf-8"))
            if out.get("error"):
                merged["error"] = out["error"]
                return merged
            again = []
            for spec in pending:
                entry = out["targets"].get(spec["qualname"])
                if entry is None:  # not reached: an earlier call hung
                    again.append(spec)
                    continue
                kept = merged["targets"].setdefault(spec["qualname"], entry)
                if kept is not entry:
                    for i, outcome in enumerate(entry["outcomes"]):
                        if outcome is not None:
                            kept["outcomes"][i] = outcome
                    kept["nondeterministic"] = kept.get("nondeterministic") or entry.get("nondeterministic")
                stop = entry.get("stopped_at")
                if stop is not None and not entry.get("budget_hit") and stop + 1 < len(entry["inputs"]):
                    again.append(dict(spec, inputs=entry["inputs"], start=stop + 1, repeat=0))
            pending = again
            if not pending:
                break
        return merged

    def _job(self, module: str, paths: list[str], specs: list[dict]) -> dict:
        return {"module": module, "paths": paths, "seed": self.o.seed, "targets": specs}

    def _spec(self, target: Target, inputs=None, repeat: int = 0) -> dict:
        spec = {"qualname": target.qualname, "call_timeout": self.o.call_timeout, "budget": self.o.function_budget,
                "repeat": repeat}
        if inputs is None:
            spec.update(examples=self.o.examples, consts=target.consts)
        else:
            spec["inputs"] = inputs
        return spec

    def _groups(self, targets):
        groups: dict[tuple, list[Target]] = {}
        for t in targets:
            groups.setdefault((t.module, t.import_root), []).append(t)
        return groups.items()

    def _run_current(self) -> None:
        for (module, import_root), group in self._groups(self.targets):
            out = self._harness(self._job(module, self._paths(self.root, import_root),
                                          [self._spec(t, repeat=25) for t in group]))
            if out.get("error"):
                self.note(f"could not import {module}: {_last_line(out['error']['detail'])}")
                continue
            for t in group:
                entry = out["targets"].get(t.qualname)
                if entry is None:
                    continue
                if entry["status"] != "ran":
                    self.note(f"skipped {t.name}: {entry.get('reason')}")
                elif entry.get("nondeterministic"):
                    self.note(f"skipped {t.name}: it gives different results for the same input "
                              "(randomness, the clock, or shared state)")
                else:
                    self.current[t.name] = entry
                    self.result.stats.inputs += sum(1 for o in entry["outcomes"] if o and o["k"] != "skip")
        self.result.stats.functions = len(self.current)

    def _run_base(self) -> None:
        olds = [t for t in self.targets if t.in_base and t.name in self.current]
        if not olds:
            return
        try:
            gitdiff.export_tree(self.root, self.base.sha, self.ws.base)
        except (gitdiff.GitError, OSError, tarfile.TarError) as exc:
            self.note(f"could not read the base version, so behaviour was not compared: {exc}")
            return
        self.base_dir = self.ws.base
        groups: dict[tuple, list[Target]] = {}
        for t in olds:
            groups.setdefault(module_name(self.ws.base, t.base_rel), []).append(t)
        for (module, import_root), group in groups.items():
            specs = [self._spec(t, inputs=self.current[t.name]["inputs"], repeat=10) for t in group]
            out = self._harness(self._job(module, self._paths(self.ws.base, import_root), specs))
            if out.get("error"):
                self.note(f"could not import the base version of {module}: {_last_line(out['error']['detail'])}")
                continue
            for t in group:
                entry = out["targets"].get(t.qualname)
                if entry and entry["status"] == "ran" and not entry.get("nondeterministic"):
                    self.old[t.name] = entry

    # ---------------------------------------------------------------- findings from behaviour

    @staticmethod
    def _meta(t: Target, entry: dict) -> dict:
        return {"module": t.module, "qualname": t.qualname, "kind": entry["kind"], "params": entry["params"]}

    @staticmethod
    def _pick(meta: dict, rows: list, indices, render_one) -> int | None:
        """The simplest input among ``indices`` whose test can be written as plain Python."""
        for i in sorted(indices, key=lambda i: _simplicity(rows[i], rows[0])):
            try:
                render_one(i, render.Imports())
            except render.NotRenderable:
                continue
            return i
        return None

    def _compare(self) -> None:
        for t in self.targets:
            cur = self.current.get(t.name)
            if cur is None:
                continue
            if t.in_base:
                self._compare_versions(t, cur)
            elif cur.get("declared"):
                self._check_new_function(t, cur)

    def _compare_versions(self, t: Target, cur: dict) -> None:
        old = self.old.get(t.name)
        if old is None:
            return
        if [p["name"] for p in old["params"]] != [p["name"] for p in cur["params"]]:
            self.note(f"{t.name}: its parameters changed, so old and new behaviour were not compared")
            return
        meta, rows, declared = self._meta(t, cur), cur["inputs"], cur.get("declared", False)
        pairs = list(zip(old["outcomes"], cur["outcomes"]))
        verdicts = [oc.same_outcome(a, b, declared) for a, b in pairs]
        diffs = [i for i, v in enumerate(verdicts) if v is False]
        self.changed_inputs[t.name] = set(diffs)
        if not diffs:
            return

        def render_one(i, imp):
            render.body(meta, rows[i], pairs[i][0], imp, _arg_changes(*pairs[i]))

        pick = self._pick(meta, rows, diffs, render_one)
        if pick is None:
            return
        before, now = pairs[pick]
        compared = sum(1 for v in verdicts if v is not None)
        call_text = render.call(meta, rows[pick], render.Imports())[1]
        facts = [("input", call_text), ("before", oc.describe(before, render.text)),
                 ("now", oc.describe(now, render.text)),
                 ("differs on", f"{len(diffs)} of {compared} inputs tried")]
        changes = _arg_changes(before, now)
        if changes:
            facts.insert(3, ("arguments", "it now leaves its arguments in a different state"))
        self.candidates.append(_Candidate("changed", t, meta, rows[pick], before, facts, "changed",
                                          check_args=changes, line=t.lineno))

    def _check_new_function(self, t: Target, cur: dict) -> None:
        meta, rows, outcomes = self._meta(t, cur), cur["inputs"], cur["outcomes"]
        crashes = [i for i, o in enumerate(outcomes) if oc.is_crash(o, self.root)]
        pick = self._pick(meta, rows, crashes, lambda i, imp: render.crash_lines(meta, rows[i], outcomes[i], imp))
        if pick is not None:
            outcome = outcomes[pick]
            where = outcome.get("at") or ["", 0]
            try:
                where_text = f"{Path(where[0]).resolve().relative_to(self.root.resolve()).as_posix()}, line {where[1]}"
            except ValueError:
                where_text = f"line {where[1]}"
            self.candidates.append(_Candidate(
                "crash", t, meta, rows[pick], outcome,
                [("input", render.call(meta, rows[pick], render.Imports())[1]),
                 ("now", oc.describe(outcome, render.text)), ("where", where_text),
                 ("why it counts", "every argument matches the function's type hints"),
                 ("crashes on", f"{len(crashes)} of {len(rows)} inputs tried")],
                "crash", line=int(where[1] or t.lineno)))
        declared = cur.get("returns") or ""
        wrong = [i for i, o in enumerate(outcomes) if o and o["k"] == "ok" and o.get("c")]
        pick = self._pick(meta, rows, wrong,
                          lambda i, imp: render.contract_lines(meta, rows[i], outcomes[i]["c"], declared, imp))
        if pick is not None:
            outcome = outcomes[pick]
            got = outcome["c"]
            returned = render.text(outcome["r"]) if got["where"] == "result" else \
                f"{render.text(outcome['r'])} (an item of type {got['got']})"
            self.candidates.append(_Candidate(
                "contract", t, meta, rows[pick], outcome,
                [("input", render.call(meta, rows[pick], render.Imports())[1]), ("declared", f"-> {declared}"),
                 ("returned", returned)], "returns_declared_type", line=t.lineno))

    # ---------------------------------------------------------------- mutation testing

    def _mutation(self) -> None:
        targets = [t for t in self.targets if t.name in self.current and t.changed]
        mutants = mutate.generate(self.root, targets, self.o.mutants_per_function, self.o.max_mutants)
        if self.o.extra_mutants is not None:
            try:
                extra = list(self.o.extra_mutants(self.root, targets) or [])
            except Exception as exc:  # an optional helper must never stop the check
                self.note(f"could not get extra bugs to plant: {exc}")
                extra = []
            seen = {m.source for m in mutants}
            mutants += [m for m in extra if m.source not in seen]
        mutants = [dataclasses.replace(m, id=f"m{i}") for i, m in enumerate(mutants, 1)]
        if not mutants:
            return
        self.say(f"Planting {plural(len(mutants), 'small bug')} in the changed lines, one at a time, "
                 "and running your tests against each")
        suite = self._baseline(mutants)
        if suite is None:
            return
        self.result.stats.mutants = len(mutants)
        statuses = self._run_mutants(mutants, suite)
        survivors = []
        for m in mutants:
            status, covering = statuses.get(m.id, ("error", 0))
            if status == "killed":
                self.result.stats.killed += 1
            elif status in ("survived", "untested"):
                self.result.stats.survived += 1
                found = self._survivor(m, status, covering)
                if found is not None:
                    survivors.append(found)
        self._cover(survivors)
        for name, missed in self.uncovered.items():
            for cand in self.candidates:
                if cand.kind == "changed" and cand.target.name == name:
                    cand.facts.append(("your tests", f"no test checks the new behaviour: "
                                                     f"{plural(len(missed), 'planted bug')} in it went unnoticed"))

    def _pytest(self, args: list[str]) -> list[str]:
        return [self.python, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:randomly",
                "-o", f"cache_dir={self.ws.dir / 'pytest-cache'}", "--rootdir", str(self.root), *args]

    def _baseline(self, mutants) -> dict | None:
        files: dict[str, set] = {}
        for m in mutants:
            files.setdefault(str(self.root / m.rel), set()).add(m.line)
        trace = self.ws.file("trace", {"files": {f: sorted(lines) for f, lines in files.items()}})
        run = sandbox.run(self._pytest(list(self.o.tests)), self.root,
                          self.ws.env({"LLMPROOF_TRACE": str(trace)}), self.o.suite_timeout)
        traced = Path(str(trace) + ".out")
        if run.timed_out:
            self.note(f"your tests took longer than {self.o.suite_timeout:.0f}s, so no bugs were planted "
                      "(use --tests to run fewer, or --suite-timeout)")
            return None
        if run.code == 5:
            self.note("no tests were found, so every planted bug goes unnoticed; llmproof wrote tests that catch some")
            return {"passed": set(), "hits": {}, "seconds": {}}
        if run.code not in (0, 1) or not traced.exists():
            self.note(f"could not run your tests (pytest exit code {run.code}), so no bugs were planted: "
                      f"{_last_line(run.output)}")
            return None
        data = json.loads(traced.read_text(encoding="utf-8"))
        passed = {nodeid for nodeid, t in data["tests"].items() if t["outcome"] == "passed"}
        failing = sum(1 for t in data["tests"].values() if t["outcome"] == "failed")
        if failing:
            self.note(f"{failing} of your tests already fail{'s' if failing == 1 else ''}; llmproof left "
                      f"{'it' if failing == 1 else 'them'} out")
        hits: dict[tuple, set] = {}
        for name, line, ids in data["hits"]:
            hits.setdefault((name, line), set()).update(i for i in ids if i in passed)
        seconds = {nodeid: t["seconds"] for nodeid, t in data["tests"].items()}
        return {"passed": passed, "hits": hits, "seconds": seconds}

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
        work = []
        for m in mutants:
            key = (os.path.normcase(os.path.abspath(self.root / m.rel)), m.line)
            tests = sorted(suite["hits"].get(key, set()))
            if tests:
                work.append((m, tests))
            else:
                statuses[m.id] = ("untested", 0)

        def run_one(item):
            m, tests = item
            selection = self.ws.file("select", tests)
            files = sorted({nodeid.split("::")[0] for nodeid in tests})
            limit = 20 + 3 * sum(suite["seconds"].get(n, 1.0) for n in tests)
            run = sandbox.run(self._pytest(["-x", *files]), self.root,
                              self.ws.env({"LLMPROOF_MUTANT": self._mutant_job(m), "LLMPROOF_SELECT": str(selection)}),
                              limit)
            if run.timed_out or run.code == 1:
                return m, ("killed", len(tests))  # a hang counts: your tests did not let the bug through
            if run.code == 0:
                return m, ("survived", len(tests))
            return m, ("error", len(tests))

        with ThreadPoolExecutor(max_workers=max(1, self.o.jobs)) as pool:
            for m, status in pool.map(run_one, work):
                statuses[m.id] = status
        return statuses

    def _survivor(self, m: mutate.Mutant, status: str, covering: int) -> _Survivor | None:
        """Replay your inputs with the surviving bug in place, and keep the ones where behaviour changes."""
        group = [t for t in self.targets if t.module == m.module and t.name in self.current]
        if not group:
            self.result.stats.unproven += 1
            return None
        specs = [self._spec(t, inputs=self.current[t.name]["inputs"]) for t in group]
        out = self._harness(self._job(m.module, self._paths(self.root, group[0].import_root), specs),
                            replacement=self._mutant_file(m), file=self.root / m.rel)
        if out.get("error"):
            self.result.stats.unproven += 1
            return None
        in_change = None
        for t in sorted(group, key=lambda t: t.qualname != m.qualname):  # the mutated function first
            cur, mut = self.current[t.name], out["targets"].get(t.qualname)
            if not mut or mut["status"] != "ran":
                continue
            changed = self.changed_inputs.get(t.name, set())
            pairs = list(zip(cur["outcomes"], mut["outcomes"]))
            differ = [i for i, (a, b) in enumerate(pairs) if oc.same_outcome(a, b, cur.get("declared", False)) is False]
            # Inputs whose behaviour the change itself altered are left out: a test there would
            # pin the new behaviour, which is the human's call (see the behaviour-change finding).
            stable = {i: pairs[i] for i in differ if i not in changed}
            if stable:
                return _Survivor(m, "untested" if status == "untested" else "weak-tests", covering, t, stable)
            if differ and in_change is None:
                in_change = t
        if in_change is not None:
            self.uncovered.setdefault(in_change.name, []).append(m)
        else:
            self.result.stats.unproven += 1
        return None

    def _cover(self, survivors: list[_Survivor], per_function: int = 3) -> None:
        """Turn surviving bugs into as few tests as possible: each test catches as many as it can."""
        by_target: dict[str, list[_Survivor]] = {}
        for s in survivors:
            by_target.setdefault(s.target.name, []).append(s)
        left_over = 0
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
                for i in sorted(counts, key=lambda i: (-counts[i], *_simplicity(rows[i], rows[0]))):
                    killed = [s for s in remaining if i in s.kills]
                    expect = killed[0].kills[i][0]
                    try:
                        render.body(meta, rows[i], expect, render.Imports(), self._args_for(killed, i))
                    except render.NotRenderable:
                        continue
                    chosen = i
                    break
                if chosen is None:
                    break
                killed = [s for s in remaining if chosen in s.kills]
                remaining = [s for s in remaining if chosen not in s.kills]
                self.candidates.append(self._catch(killed, chosen, meta, rows))
                made += 1
            left_over += len(remaining)
        if left_over:
            self.note(f"{plural(left_over, 'more planted bug')} also went unnoticed; fix these first, then run "
                      "llmproof again")

    @staticmethod
    def _args_for(killed: list[_Survivor], i: int) -> dict | None:
        """Argument states the test must check so that it catches every bug in ``killed``."""
        merged: dict = {}
        for s in killed:
            merged.update(_arg_changes(*s.kills[i]) or {})
        return merged or None

    def _catch(self, killed: list[_Survivor], i: int, meta: dict, rows: list) -> _Candidate:
        first = killed[0]
        m, (expect, with_bug) = first.mutant, first.kills[i]
        kind = "weak-tests" if any(s.kind == "weak-tests" for s in killed) else "untested"
        covering = max(s.covering for s in killed)
        if kind == "untested":
            tests = "no test runs this line"
        else:
            tests = (f"{plural(covering, 'test')} {'runs' if covering == 1 else 'run'} this line and "
                     f"{'passes' if covering == 1 else 'pass'} with the bug")
        facts = [("bug", m.description + (f" ({m.why})" if m.why else "")), ("your tests", tests),
                 ("catch", f"{render.call(meta, rows[i], render.Imports())[1]} {oc.describe(expect, render.text)}"),
                 ("with the bug", oc.describe(with_bug, render.text))]
        cand = _Candidate(kind, first.target, meta, rows[i], expect, facts,
                          "catches_bug" if kind == "weak-tests" else "covers_change",
                          check_args=self._args_for(killed, i), mutant=m, line=m.line,
                          also=[s.mutant for s in killed[1:]])
        self._also_fact(cand)
        return cand

    @staticmethod
    def _also_fact(cand: _Candidate) -> None:
        cand.facts = [f for f in cand.facts if f[0] != "also catches"]
        if cand.also:
            more = "; ".join(f"line {x.line}: `{x.after}`" for x in cand.also[:3])
            cand.facts.insert(1, ("also catches", f"{plural(len(cand.also), 'more planted bug')} ({more})"))

    # ---------------------------------------------------------------- writing and checking the tests

    def _source(self, cand: _Candidate, name: str, command: str) -> str:
        imp = render.Imports()
        t = cand.target
        short = self.base.sha[:7]
        if cand.kind == "changed":
            lines, call_text = render.body(cand.meta, cand.row, cand.expect, imp, cand.check_args)
            facts = dict(cand.facts)
            doc = [f"llmproof: behaviour changed in {t.name}", "",
                   f"Before this change ({short}), {call_text} {facts['before']}.", f"Now it {_present(facts['now'])}.", "",
                   f"This test pins the old behaviour, so it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
        elif cand.kind == "crash":
            lines, call_text = render.crash_lines(cand.meta, cand.row, cand.expect, imp)
            doc = [f"llmproof: {t.name} crashes on a valid input", "",
                   f"{call_text} {oc.describe(cand.expect, render.text)}.",
                   "Every argument matches the function's type hints, so the input is one callers may send."]
        elif cand.kind == "contract":
            declared = self.current[t.name].get("returns", "")
            lines, call_text = render.contract_lines(cand.meta, cand.row, cand.expect["c"], declared, imp)
            doc = [f"llmproof: {t.name} returns a type it does not declare", "",
                   f"It is annotated -> {declared}, but {call_text} returned {render.text(cand.expect['r'])}."]
        else:
            lines, call_text = render.body(cand.meta, cand.row, cand.expect, imp, cand.check_args)
            m = cand.mutant
            tests = dict(cand.facts)["your tests"]
            doc = [f"llmproof: {'your tests miss a bug in' if cand.kind == 'weak-tests' else 'no test covers'} {t.name}",
                   "", f"If line {m.line} of {m.rel} changed from", f"    {m.before}", "to", f"    {m.after}",
                   f"your tests would not notice: {tests}.",
                   "This test catches that bug: it passes on your code and fails on the changed one.",
                   "Add it to your tests."]
            for other in cand.also:
                doc.append(f"It also catches line {other.line} changing to: {other.after}")
        doc += ["", f"Run it:  {command}"]
        return render.module_text(doc, name, lines, imp)

    def _finish(self) -> None:
        _clear(self.findings_dir)
        ordered = sorted(self.candidates, key=lambda c: (KIND_ORDER.index(c.kind), c.target.rel, c.line))
        if not ordered:
            return
        self.findings_dir.mkdir(parents=True, exist_ok=True)
        roots = sorted({t.import_root for t in self.targets})
        (self.findings_dir / "conftest.py").write_text(
            render.conftest(os.path.relpath(self.root, self.findings_dir), roots), encoding="utf-8")
        written, used = [], set()
        for cand in ordered[: self.o.max_findings]:
            name = stem = render.name_for_test(cand.target.qualname, cand.suffix)
            n = 2
            while stem in used:
                stem, n = f"{name}_{n}", n + 1
            used.add(stem)
            path = self.findings_dir / f"{stem}.py"
            rel = path.relative_to(self.root).as_posix()
            command = f"python -m pytest {rel}"
            try:
                path.write_text(self._source(cand, stem, command), encoding="utf-8")
            except render.NotRenderable:
                self.result.stats.dropped += 1
                continue
            written.append((cand, path, rel, command))
        if written:
            self.say(f"Checking each of the {plural(len(written), 'finding')} by running its test")
        checked = self._verify(written)
        for cand, path, rel, command in written:
            if rel not in checked:
                path.unlink()
                self.result.stats.dropped += 1
                continue
            if cand.kind in ("weak-tests", "untested"):  # its "also catches" list may have shrunk
                self._also_fact(cand)
                path.write_text(self._source(cand, path.stem, command), encoding="utf-8")
            m = cand.mutant
            self.result.findings.append(Finding(
                cand.kind, cand.target.name, cand.target.rel, cand.line, TITLES[cand.kind],
                render.call(cand.meta, cand.row, render.Imports())[1], cand.facts, rel, command,
                checked[rel], None if m is None else {"line": m.line, "before": m.before, "after": m.after,
                                                      "kind": m.op, "origin": m.origin}))
        if not self.result.findings:
            _clear(self.findings_dir)

    def _run_tests(self, rels: list[str], extra: dict) -> dict:
        """Run llmproof's own test files in a temporary folder: {file: (outcome, failure text)}."""
        record = self.ws.file("outcomes")
        cmd = [self.python, "-m", "pytest", "-q", "-p", "llmproof_plugin", "-p", "no:randomly",
               "-p", "no:cacheprovider", "-c", str(self.ws.dir / "pytest.ini"), "--rootdir", str(self.root),
               "--confcutdir", str(self.findings_dir), *[str(self.root / rel) for rel in rels]]
        run = sandbox.run(cmd, self.ws.sandbox, self.ws.env(dict(extra, LLMPROOF_OUTCOMES=str(record))),
                          60 + 15 * len(rels))
        if run.timed_out:
            return {rel: ("timeout", "") for rel in rels}
        if not record.exists():
            return {}
        data = json.loads(record.read_text(encoding="utf-8"))
        return {nodeid.split("::")[0]: (t["outcome"], t.get("failure", "")) for nodeid, t in data["tests"].items()}

    def _verify(self, written) -> dict[str, str]:
        if not written:
            return {}
        now = self._run_tests([rel for _, _, rel, _ in written], {})
        changed = [rel for cand, _, rel, _ in written if cand.kind == "changed"]
        before = self._run_tests(changed, {"LLMPROOF_PROJECT_ROOT": str(self.base_dir)}) \
            if changed and self.base_dir is not None else {}
        short = self.base.sha[:7]
        checked = {}
        for cand, _, rel, _ in written:
            state, failure = now.get(rel, ("missing", ""))
            if cand.kind == "changed":
                if state == "failed" and before.get(rel, ("missing", ""))[0] == "passed":
                    checked[rel] = f"fails on your code, passes on {short}"
            elif cand.kind == "crash":
                if state == "failed" and cand.expect["x"][1] in failure:
                    checked[rel] = f"fails on your code with {oc.exception_name(cand.expect)}"
            elif cand.kind == "contract":
                if state == "failed":
                    checked[rel] = "fails on your code"
            elif state == "passed" and self._fails_with(rel, cand.mutant):
                cand.also = [other for other in cand.also if self._fails_with(rel, other)]
                checked[rel] = "passes on your code, fails with the bug" + \
                    (f" and with {plural(len(cand.also), 'more')}" if cand.also else "")
        return checked

    def _fails_with(self, rel: str, m: mutate.Mutant) -> bool:
        """Whether the test file fails when the module is swapped for mutant ``m``."""
        with_bug = self._run_tests([rel], {"LLMPROOF_MUTANT": self._mutant_job(m)})
        return with_bug.get(rel, ("missing", ""))[0] in ("failed", "timeout")


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1][:200] if lines else "no details"
