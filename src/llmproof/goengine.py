"""Go: the same proof as for Python and JavaScript, for the functions a change touched in .go files.

llmproof runs your Go toolchain. A small Go program of its own (_goparse.go) reads each changed file
with go/parser and lists its functions. For each changed function whose parameters are Go's built-in
types (numbers, strings and bools, and slices and string-keyed maps of them), llmproof plans inputs
from the numbers and strings the function itself uses. It calls them through a test file it adds to
the package for the run only, with `go test -overlay`, so your files are never written. The base
commit's copy runs the same inputs:

- a difference is a behaviour change;
- a new function that panics with a runtime error (an index out of range, a nil map, a division by
  zero) has crashed on an input its parameter types allow.

Every finding is a _test.go file in .llmproof/findings, run twice on your code, and on the old code
where that matters, through the same overlay.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import gitdiff, sandbox
from .jsengine import plan_rows, skip_built

_SKIP = re.compile(r"(^|/)(vendor|testdata)/|(^|/)[._][^/]*/")  # Go's own tools skip these too
_GENERATED = re.compile(r"// Code generated .* DO NOT EDIT\.")  # Go's own mark: go.dev/s/generatedcode
_INTS = {"int": 64, "int8": 8, "int16": 16, "int32": 32, "rune": 32, "int64": 64}
_UINTS = {"uint": 64, "uint8": 8, "byte": 8, "uint16": 16, "uint32": 32, "uint64": 64}
_STRINGS = ["hello", "", "a", "Hello World", " ", "a,b,c", "0", "-1", "héllo", "x" * 20]  # the first is typical
_RUN = "TestLLMProofHarness"
REPEAT = 10  # inputs called twice: a function that answers differently is left out


def is_source(path: str) -> bool:
    return path.endswith(".go") and not path.endswith("_test.go") and not _SKIP.search(path)


def machine_made(text: str) -> bool:
    """Generated, by Go's own rule: a line "// Code generated ... DO NOT EDIT." before the package clause, as
    protoc, stringer, mockgen and go generate's other tools write. Checking one tests the generator."""
    for line in text.splitlines():
        if line.startswith("package "):
            return False
        if _GENERATED.fullmatch(line):  # whole, as Go reads it: a space after the full stop and it isn't
            return True
    return False


class NotRenderable(Exception):
    """A value or outcome that can't be written as Go."""


def find_go(explicit: str | None) -> tuple[str | None, str]:
    go = explicit or shutil.which("go")
    if not go:
        return None, "no go on PATH (install Go, or pass --go)"
    run = sandbox.run([go, "version"], Path.cwd(), sandbox.scrub(dict(os.environ))[0], 60)
    if run.code != 0 or not run.output.startswith("go version"):
        return None, f"`{go} version` failed: {_last_line(run.output)}"
    return go, ""


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    return lines[0][:200] if lines else "no details"


def go_string(text: str) -> str:
    """A Go string literal: JSON's escapes (\\n, \\", \\uXXXX) are Go's too."""
    return json.dumps(text, ensure_ascii=True)


def _float(value: float) -> str:
    text = repr(float(value))
    if not re.fullmatch(r"-?\d+(\.\d+)?(e[+-]?\d+)?", text):
        raise NotRenderable(f"{text} has no Go literal")
    return text


def code_constants(lines: list[str], start: int, end: int) -> dict:
    """The numbers the function compares against (and their neighbours), and its short strings."""
    body = "\n".join(lines[start - 1:end])
    ints, floats = [], []
    for raw in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", body):
        if "." in raw:
            floats.append(float(raw))
        else:
            ints += [int(raw) - 1, int(raw), int(raw) + 1]
    strings = re.findall(r'"([^"\\\n]{1,20})"', body)
    return {"ints": list(dict.fromkeys(ints))[:12], "floats": list(dict.fromkeys(floats))[:6],
            "strings": list(dict.fromkeys(strings))[:8]}


def _known(found: list[str] | None) -> list[str]:
    assert found is not None  # finding the functions left out any with a parameter llmproof can't make values for
    return found


def candidates(kind: str, consts: dict, depth: int = 0) -> list[str] | None:
    """Go literals for a parameter of type ``kind`` (as written in the source); None if llmproof can't
    make values for it yet."""
    kind = kind.strip()
    ints = [1, 0, -1, 2, 10, 100, -100, 255, 256, 1000, 65535, *consts.get("ints", [])]  # the first is typical
    if kind in _INTS or kind in _UINTS:
        bits, signed = (_INTS[kind], True) if kind in _INTS else (_UINTS[kind], False)
        low, high = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)
        return [str(n) for n in dict.fromkeys(ints) if low <= n <= high]
    if kind in ("float32", "float64"):
        values = [2.5, 0.0, 1.0, -1.0, 0.5, 100.0, -0.25, 1e9, *consts.get("floats", []), *consts.get("ints", [])]
        return [_float(v) for v in dict.fromkeys(float(v) for v in values)]
    if kind == "string":
        return [go_string(s) for s in dict.fromkeys([*_STRINGS[:3], *consts.get("strings", []), *_STRINGS[3:]])]
    if kind == "bool":
        return ["false", "true"]
    if depth:
        return None
    if kind.startswith("[]"):
        inner = candidates(kind[2:], consts, 1)
        if not inner:
            return None
        a, b = inner[min(1, len(inner) - 1)], inner[min(2, len(inner) - 1)]
        return [f"{kind}{{}}", f"{kind}{{{a}}}", f"{kind}{{{a}, {b}}}", f"{kind}{{{b}, {a}, {a}}}", f"{kind}(nil)"]
    keyed = re.fullmatch(r"map\[string\](.+)", kind)
    if keyed:
        inner = candidates(keyed.group(1), consts, 1)
        if not inner:
            return None
        return [f"{kind}{{}}", f'{kind}{{"a": {inner[min(1, len(inner) - 1)]}}}',
                f'{kind}{{"a": {inner[0]}, "b": {inner[-1]}}}', f"{kind}(nil)"]
    return None


def show(results: list[str], names: list[str]) -> str:
    """A Go expression, given the results' variables, that describes them all as one string: each value
    as %#v prints it, and an error as nil or error("its message"), so how it was made doesn't count."""
    parts = []
    for name, kind in zip(names, results):
        if kind == "error":
            parts.append(f'func() string {{ if {name} == nil {{ return "nil" }}; '
                         f'return "error(" + strconv.Quote({name}.Error()) + ")" }}()')
        else:
            parts.append(f'fmt.Sprintf("%#v", {name})')
    return ' + ", " + '.join(parts) if parts else '"no result"'


def same_outcome(a: dict | None, b: dict | None) -> bool | None:
    if a is None or b is None or a["k"] == "timeout" or b["k"] == "timeout":
        return None
    if a["k"] != b["k"]:
        return False
    if a["k"] == "raise":
        return a.get("x") == b.get("x")
    return a.get("r") == b.get("r")


def describe(outcome: dict | None) -> str:
    if outcome is None:
        return "gave no result"
    if outcome["k"] == "raise":
        return f"panicked: {outcome.get('msg') or outcome.get('x')}"[:160]
    if outcome["k"] == "timeout":
        return "did not finish"
    return f"returned {outcome.get('r', '')}"[:160]


def present(described: str) -> str:
    """'returned 25' -> 'returns 25', for 'Now it ...'."""
    for past, now in (("returned", "returns"), ("panicked", "panics"), ("did not finish", "does not finish")):
        if described.startswith(past):
            return now + described[len(past):]
    return described


@dataclass
class Target:
    rel: str  # the file, from the repository's root
    name: str  # the function
    package: str  # its package's name
    module_dir: str  # the folder holding go.mod, from the repository's root ("" at the root)
    params: list[dict]
    results: list[str]
    start: int
    end: int
    consts: dict = field(default_factory=dict)
    in_base: bool = False
    old_params: list[str] | None = None

    @property
    def key(self) -> str:
        return f"{self.rel}::{self.name}"

    @property
    def package_dir(self) -> str:
        return str(Path(self.rel).parent.as_posix())

    @property
    def label(self) -> str:
        return f"{self.rel}:{self.name}"


@dataclass
class _Candidate:
    kind: str
    target: Target
    row: list
    expect: dict
    other: dict | None
    extra: dict = field(default_factory=dict)


def module_dir(root: Path, rel: str) -> tuple[str, str] | None:
    """(the folder holding the go.mod that a file belongs to, from ``root``, and its module path)."""
    folder = (root / rel).parent
    while True:
        mod = folder / "go.mod"
        if mod.is_file():
            match = re.search(r"^module\s+(\S+)", mod.read_text(encoding="utf-8", errors="replace"), re.M)
            if match:
                inner = folder.resolve().relative_to(root.resolve()).as_posix()
                return ("" if inner == "." else inner), match.group(1)
            return None
        if folder.resolve() == root.resolve() or folder.parent == folder:
            return None
        folder = folder.parent


class _GoRun:
    def __init__(self, root, base, changes, intent, options, ws, say, result, go):
        from .engine import TITLES, Finding, left_over, plural  # here, not at the top: engine imports this module
        self.TITLES, self.Finding, self.left_over, self.plural = TITLES, Finding, left_over, plural
        self.root, self.base, self.changes, self.intent = root, base, changes, intent
        self.o, self.ws, self.say, self.result, self.go = options, ws, say, result, go
        self.findings_dir = root / options.out / "findings"
        self.base_dir: Path | None = None
        self.reader: Path | None = None
        self.rng = random.Random(options.seed)
        consts = intent.constants() if intent else {}
        self.intent_consts = {"ints": [int(v) for v in consts.get("int", [])],
                              "floats": [float(v) for v in consts.get("float", [])], "strings": list(consts.get("str", []))}

    def note(self, text: str) -> None:
        self.result.notes.append(text)

    # -------------------------------------------------------------- running Go

    def _env(self, extra: dict | None = None) -> dict:
        env = self.ws.env(extra or {})
        # Offline, with the Go you have: no module or toolchain is downloaded during a check.
        env.update(GOPROXY="off", GOTOOLCHAIN="local", GOTELEMETRY="off", GOFLAGS=env.get("GOFLAGS", ""))
        return env

    def _go(self, args: list[str], cwd: Path, timeout: float, extra: dict | None = None) -> sandbox.Run:
        return sandbox.run([self.go, *args], cwd, self._env(extra), timeout)

    def _reader(self) -> Path | None:
        """llmproof's Go reader, built once for this check from _goparse.go (in the workspace)."""
        if self.reader is None:
            folder = self.ws.dir / "goparse"
            folder.mkdir(exist_ok=True)
            shutil.copyfile(Path(__file__).with_name("_goparse.go"), folder / "main.go")
            exe = folder / ("goparse.exe" if os.name == "nt" else "goparse")
            run = self._go(["build", "-o", str(exe), "main.go"], folder, 300)
            if run.code != 0 or not exe.exists():
                self.note(f"could not build llmproof's Go reader: {_last_line(run.output)}")
                return None
            self.reader = exe
        return self.reader

    def parse(self, tree: Path, rels: list[str]) -> dict:
        """{rel: what _goparse.go found in it} for files in ``tree``."""
        reader = self._reader()
        if reader is None or not rels:
            return {}
        out = self.ws.file("go-read")  # a file: a run keeps only the end of its output, too little for a big file's JSON
        run = sandbox.run([str(reader), str(out), *[str(tree / rel) for rel in rels]], self.ws.dir, self._env(), 120)
        try:
            found = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.note(f"llmproof's Go reader failed: {'timed out' if run.timed_out else _last_line(run.output)}")
            return {}
        return {rel: found.get(str(tree / rel), {"error": "not read"}) for rel in rels}

    # -------------------------------------------------------------- what changed

    def targets(self, limit: int) -> list[Target]:
        found: list[Target] = []
        parsed = self.parse(self.root, [c.path for c in self.changes])
        for change in self.changes:
            info = parsed.get(change.path) or {}
            if info.get("error"):
                self.note(f"could not read {change.path}: {_last_line(info['error'])}")
                continue
            where = module_dir(self.root, change.path)
            if where is None:
                self.note(f"{change.path} is in no Go module (no go.mod above it), so it was not checked")
                continue
            lines = (self.root / change.path).read_text(encoding="utf-8", errors="replace").splitlines()
            for fn in info.get("functions", []):
                if not change.edits(fn["start"], fn["end"]):
                    continue
                label = f"{change.path}:{fn['receiver'] + '.' if fn['receiver'] else ''}{fn['name']}"
                why = ("methods are not supported yet" if fn["receiver"] else
                       "generic functions are not supported yet" if fn["generic"] else
                       "variadic functions are not supported yet" if fn["variadic"] else
                       "it is init or main" if fn["name"] in ("init", "main") else None)
                if why is None and any(not p["name"] or p["name"] == "_" for p in fn["params"]):
                    why = "it has unnamed parameters"
                consts = code_constants(lines, fn["start"], fn["end"])
                if why is None:
                    unknown = [p for p in fn["params"] if candidates(p["type"], consts) is None]
                    if unknown:
                        why = f"llmproof cannot make values for '{unknown[0]['name']} {unknown[0]['type']}' yet"
                if why:
                    self.note(f"skipped {label}: {why}")
                    continue
                found.append(Target(change.path, fn["name"], info["package"], where[0], fn["params"],
                                    [r["type"] for r in fn["results"]], fn["start"], fn["end"], consts))
        if len(found) > limit:
            self.note(f"{len(found)} Go functions changed; only the first {limit} were checked")
            found = found[:limit]
        old_paths = {c.path: c.old_path for c in self.changes}
        if found and self._export_base() and self.base_dir is not None:
            olds = sorted({old_paths[t.rel] for t in found if old_paths.get(t.rel)})
            parsed_old = self.parse(self.base_dir, olds)
            for t in found:
                old = parsed_old.get(old_paths.get(t.rel) or "", {})
                match = next((fn for fn in old.get("functions", []) if fn["name"] == t.name and not fn["receiver"]), None)
                if match is not None:
                    t.in_base, t.old_params = True, [p["type"] for p in match["params"]]
        return found

    def _export_base(self) -> bool:
        if self.base_dir is None:
            if not self.ws.base.exists():
                try:
                    gitdiff.export_tree(self.root, self.base.sha, self.ws.base)
                except (gitdiff.GitError, OSError) as exc:
                    self.note(f"could not read the base version, so behaviour was not compared: {exc}")
                    return False
            self.base_dir = self.ws.base
        return True

    def plan(self, t: Target) -> list[list[str]]:
        consts = {k: [*t.consts.get(k, []), *self.intent_consts.get(k, [])] for k in ("ints", "floats", "strings")}
        values = [_known(candidates(p["type"], consts)) for p in t.params]
        return plan_rows(values, [], self.o.examples, self.rng)

    # -------------------------------------------------------------- running both versions

    def _harness_source(self, package: str, calls: list[tuple]) -> str:
        """A test file that makes each call and writes what it returned or how it panicked, one JSON line
        per call, as it goes: a call that hangs leaves the ones before it on record."""
        lines = [f"package {package}", "", "import (", '\t"encoding/json"', '\t"fmt"', '\t"os"', '\t"runtime"',
                 '\t"strconv"', '\t"testing"', ")", "",
                 "var _ = strconv.Quote  // used by results that are errors", "",
                 f"func {_RUN}(t *testing.T) {{",
                 '\tout, err := os.OpenFile(os.Getenv("LLMPROOF_GO_OUT"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)',
                 "\tif err != nil {", "\t\tt.Fatal(err)", "\t}", "\tdefer out.Close()", "\tencoder := json.NewEncoder(out)",
                 "\trecord := func(key string, i int, call func() string) {",
                 "\t\toutcome := map[string]any{\"key\": key, \"i\": i}",
                 "\t\tfunc() {", "\t\t\tdefer func() {", "\t\t\t\tif r := recover(); r != nil {",
                 "\t\t\t\t\t_, inRuntime := r.(runtime.Error)",
                 '\t\t\t\t\toutcome["k"], outcome["x"], outcome["msg"], outcome["runtime"] = "raise", fmt.Sprintf("%T", r), fmt.Sprint(r), inRuntime',
                 "\t\t\t\t}", "\t\t\t}()", '\t\t\toutcome["r"] = call()', '\t\t\toutcome["k"] = "ok"', "\t\t}()",
                 "\t\t_ = encoder.Encode(outcome)", "\t}"]
        for key, i, t, row in calls:
            lines.append(f"\trecord({go_string(key)}, {i}, func() string {{ {self._call_lines(t, row)} }})")
        lines += ["}", ""]
        return "\n".join(lines)

    @staticmethod
    def _call_lines(t: Target, row: list[str]) -> str:
        """The body of a func() string that makes the call and describes its results."""
        call = f"{t.name}({', '.join(row)})"
        if not t.results:
            return f'{call}; return "no result"'
        names = [f"r{n}" for n in range(len(t.results))]
        return f"{', '.join(names)} := {call}; return {show(t.results, names)}"

    def run(self, tree: Path, items: list[tuple[Target, list]], repeat: int) -> dict:
        """{target key: {"status", "outcomes", "nondeterministic"}} for each target, run in ``tree``."""
        results: dict[str, dict] = {t.key: {"status": "ran", "outcomes": [None] * len(rows), "nondeterministic": False}
                                    for t, rows in items}
        by_package: dict[tuple, list] = {}
        for t, rows in items:
            by_package.setdefault((t.module_dir, t.package_dir, t.package), []).append((t, rows))
        for (module, package_dir, package), group in by_package.items():
            pending = [(f"{t.key}", i, t, row) for t, rows in group for i, row in enumerate(rows)]
            pending += [(f"{t.key}#again", i, t, row) for t, rows in group for i, row in enumerate(rows[:repeat])]
            again: dict = {}
            for _ in range(4):  # a call that hangs ends the run: the rest run again, after it
                out = self.ws.file("go-out")
                out.write_text("", encoding="utf-8")
                source = self.ws.dir / f"harness-{out.stem}_test.go"
                source.write_text(self._harness_source(package, pending), encoding="utf-8")
                virtual = self._joined(group[0][0], "llmproof_harness_test.go")
                overlay = self.ws.file("go-overlay", {"Replace": {virtual: str(source.resolve())}})
                limit = 60 + self.o.function_budget * len(group) * 2
                run = self._go(["test", "-overlay", str(overlay), "-run", f"^{_RUN}$", "-count=1", "-vet=off",
                                f"-timeout={int(limit)}s", self._package_arg(group[0][0])],
                               tree / module, limit + 30, {"LLMPROOF_GO_OUT": str(out)})
                done = set()
                for line in out.read_text(encoding="utf-8").splitlines():
                    record = json.loads(line)
                    done.add((record["key"], record["i"]))
                    key = record["key"]
                    outcome = {k: record[k] for k in ("k", "r", "x", "msg", "runtime") if k in record}
                    if key.endswith("#again"):
                        again[(key[:-6], record["i"])] = outcome
                    elif key in results:
                        results[key]["outcomes"][record["i"]] = outcome
                left = [p for p in pending if (p[0], p[1]) not in done]
                if not left:
                    break
                if not done and run.code == 0:  # go test ran, but not the harness: it never joined the package
                    for t, _ in group:
                        results[t.key] = {"status": "error", "reason": "llmproof's test file did not join the package"}
                    break
                if run.code == 0:
                    break
                if not done and not run.timed_out:
                    reason = _last_line(run.output)
                    for t, _ in group:
                        results[t.key] = {"status": "error", "reason": f"the package did not build or run: {reason}"}
                    left = []
                    break
                hung = left[0]  # the first call with no record is the one that ran out of time
                if not hung[0].endswith("#again"):
                    results[hung[0]]["outcomes"][hung[1]] = {"k": "timeout"}
                pending = left[1:]
                if not pending:
                    break
            for (key, i), outcome in again.items():
                entry = results.get(key)
                if entry and "outcomes" in entry and same_outcome(entry["outcomes"][i], outcome) is False:
                    entry["nondeterministic"] = True
        return results

    # -------------------------------------------------------------- findings

    def compare(self, t: Target, inputs: list, cur: list, old: list) -> _Candidate | None:
        if [p["type"] for p in t.params] != t.old_params:
            self.note(f"{t.label}: its parameters changed, so old and new behaviour were not compared")
            return None
        verdicts = {i: same_outcome(old[i], cur[i]) for i in range(len(inputs))}
        diffs = [i for i, v in verdicts.items() if v is False]
        broke = [] if self.o.strict else [i for i in diffs if old[i]["k"] == "raise" and old[i].get("runtime")]
        fixed = [i for i in broke if not cur[i].get("runtime")]  # no behaviour of the old version's to keep (outcomes.ends_a_crash)
        if fixed:
            i = min(fixed, key=lambda i: (len(", ".join(inputs[i])), i))
            self.result.intended.append({"function": t.label, "call": self._call(t, inputs[i]), "before": describe(old[i]),
                                         "now": describe(cur[i]), "fixed": len(fixed),
                                         "compared": sum(v is not None for v in verdicts.values())})
        diffs = [i for i in diffs if i not in broke]
        for i in sorted(diffs, key=lambda i: (len(", ".join(inputs[i])), i)):
            try:
                self._assertion(t, inputs[i], old[i])
            except NotRenderable:
                continue
            return _Candidate("changed", t, inputs[i], old[i], cur[i],
                              {"differs": len(diffs), "compared": sum(v is not None for v in verdicts.values())})
        return None

    def crash(self, t: Target, inputs: list, cur: list) -> _Candidate | None:
        broke = [i for i, o in enumerate(cur) if o and o["k"] == "raise" and o.get("runtime")]
        if not broke:
            return None
        i = min(broke, key=lambda i: (len(", ".join(inputs[i])), i))
        return _Candidate("crash", t, inputs[i], cur[i], None, {"count": len(broke), "total": len(inputs)})

    @staticmethod
    def _package_arg(t: Target) -> str:
        """The package as `go test` names it from its module's folder: ./pricing, or . for the folder itself."""
        rel = os.path.relpath(t.package_dir, t.module_dir or ".").replace(os.sep, "/")
        return "." if rel == "." else f"./{rel}"

    def _call(self, t: Target, row: list[str]) -> str:
        return f"{t.name}({', '.join(row)})"

    def _assertion(self, t: Target, row: list[str], expect: dict) -> list[str]:
        call = self._call(t, row)
        if expect["k"] == "raise":
            return ["defer func() {", "\tif recover() == nil {",
                    f"\t\tt.Fatalf(\"%s did not panic; before the change it panicked: %s\", {go_string(call)}, "
                    f"{go_string(expect.get('msg') or expect.get('x') or '')})", "\t}", "}()", call]
        if expect["k"] != "ok":
            raise NotRenderable("a call that did not finish")
        if not t.results:
            raise NotRenderable("no result to compare")
        names = [f"r{n}" for n in range(len(t.results))]
        return [f"{', '.join(names)} := {call}", f"if got := {show(t.results, names)}; got != {go_string(expect['r'])} {{",
                f"\tt.Fatalf(\"%s = %s; before the change it was %s\", {go_string(call)}, got, {go_string(expect['r'])})", "}"]

    def _source(self, c: _Candidate, test: str, command: str) -> str:
        t, short = c.target, self.base.sha[:7]
        call = self._call(t, c.row)
        if c.kind == "changed":
            body = self._assertion(t, c.row, c.expect)
            doc = [f"llmproof: behaviour changed in {t.package}.{t.name} ({t.rel})", "",
                   f"Before this change ({short}), {call} {describe(c.expect)}.", f"Now it {present(describe(c.other))}.",
                   "", f"This test pins the old behaviour, so it fails on your code and passes on {short}.",
                   "If you meant to change this, delete the test. If not, it shows the regression."]
        else:
            body = [f"{call} // {present(describe(c.expect))}"]
            doc = [f"llmproof: {t.package}.{t.name} crashes on a valid input ({t.rel})", "",
                   f"{call} {describe(c.expect)}.",
                   "Every argument has the type its parameter declares, so callers may send it."]
        doc += ["", "llmproof keeps this file in its own folder and adds it to the package only for the run:",
                f"  {command}"]
        imports = sorted({"testing", *(["fmt"] if "fmt." in "\n".join(body) else []),
                          *(["strconv"] if "strconv." in "\n".join(body) else [])})
        return "\n".join([*(f"// {line}".rstrip() for line in doc), f"package {t.package}", "",
                          "import (", *(f'\t"{name}"' for name in imports), ")", "",
                          f"func {test}(t *testing.T) {{", *(f"\t{line}" for line in body), "}", ""])

    @staticmethod
    def _joined(t: Target, name: str) -> str:
        """A file in t's package as go test, run in the module's folder, names it. Overlay keys are read from
        that folder, so they match however the folders above are spelled (C:\\Users\\RUNNER~1 or runneradmin)."""
        rel = os.path.relpath(t.package_dir, t.module_dir or ".")
        return name if rel == "." else os.path.join(rel, name)

    def _run_test(self, tree: Path, t: Target, path: Path, test: str) -> tuple[str, str]:
        """passed or failed only when the test ran: go test also exits 0 when it found no test to run."""
        overlay = self.ws.file("go-overlay", {"Replace": {self._joined(t, f"llmproof_{path.stem}.go"): str(path.resolve())}})
        run = self._go(["test", "-v", "-overlay", str(overlay), "-run", f"^{test}$", "-count=1", "-vet=off",
                        self._package_arg(t)], tree / t.module_dir, 300)
        if run.timed_out:
            return "timeout", ""
        if f"--- PASS: {test}" in run.output and run.code == 0:
            return "passed", run.output
        if f"--- FAIL: {test}" in run.output or (f"=== RUN   {test}" in run.output and "panic:" in run.output):
            return "failed", run.output
        return "missing", run.output

    def finish(self, candidates: list[_Candidate]) -> None:
        self.findings_dir.mkdir(parents=True, exist_ok=True)
        for old in self.findings_dir.glob("*_test.go"):
            if "llmproof" in old.read_text(encoding="utf-8", errors="replace")[:200]:
                old.unlink()
        for overlay in self.findings_dir.glob("go-overlay*.json"):
            overlay.unlink()
        kept: list[tuple[Target, Path]] = []
        limit, before = self.o.max_findings, len(self.result.findings)
        if candidates:
            self.say(f"Checking each of the {self.plural(min(limit, len(candidates)), 'Go finding')} by running its test twice")
        for place, c in enumerate(candidates):
            if len(self.result.findings) - before == limit:
                self.note(self.left_over([one.target.label for one in candidates[place:]], limit, "Go finding"))
                break
            stem = re.sub(r"[^0-9a-zA-Z]+", "_", f"{c.target.package_dir}_{c.target.name}").strip("_").lower()
            stem = f"{stem}_{c.kind}_test"
            name = re.sub(r"[^0-9a-zA-Z]", "", c.target.name)
            test = f"Test{name[:1].upper()}{name[1:]}{'Changed' if c.kind == 'changed' else 'Crash'}"  # BulkPrice keeps its capitals
            path = self.findings_dir / f"{stem}.go"
            # -C moves into the module's folder first, and the overlay's path is read from there
            listed = os.path.relpath(self._overlay_file(c.target), self.root / c.target.module_dir)
            where = f"-C {c.target.module_dir} " if c.target.module_dir else ""
            command = (f"go test {where}-overlay {listed.replace(os.sep, '/')} -run '^{test}$' "
                       f"{self._package_arg(c.target)}")
            sandbox.write_own(path, self._source(c, test, command))
            t = c.target
            runs = [self._run_test(self.root, t, path, test), self._run_test(self.root, t, path, test)]
            checked = None
            if c.kind == "changed" and runs[0][0] == runs[1][0] == "failed" and self.base_dir is not None:
                if self._run_test(self.base_dir, t, path, test)[0] == "passed":
                    checked = f"fails on your code (2 fresh runs), passes on {self.base.sha[:7]}"
            elif c.kind == "crash" and runs[0][0] == runs[1][0] == "failed" and "panic:" in runs[0][1]:
                checked = "fails on your code with a runtime panic (2 fresh runs)"
            if checked is None:
                path.unlink()
                self.result.stats.dropped += 1
                continue
            kept.append((t, path))
            call = self._call(t, c.row)
            rel = path.relative_to(self.root).as_posix()
            if c.kind == "changed":
                facts = [("input", call), ("before", describe(c.expect)), ("now", describe(c.other)),
                         ("differs on", f"{c.extra['differs']} of {c.extra['compared']} inputs tried")]
                expected, actual = describe(c.expect), describe(c.other)
            else:
                facts = [("input", call), ("now", describe(c.expect)),
                         ("why it counts", "every argument has the type its parameter declares"),
                         ("crashes on", f"{c.extra['count']} of {c.extra['total']} inputs tried")]
                expected, actual = "no runtime panic", describe(c.expect)
            self.result.findings.append(self.Finding(
                c.kind, f"{t.package}.{t.name}", t.rel, t.start, self.TITLES[c.kind], call, facts, expected, actual,
                None, rel, path.stem, path.read_text(encoding="utf-8"), command, checked))
        by_file: dict[Path, dict] = {}  # the overlays the commands name: each kept test, added to its package
        for t, p in kept:  # paths read from the module's folder, so the file works wherever the project sits
            backing = os.path.relpath(p, self.root / t.module_dir).replace(os.sep, "/")
            by_file.setdefault(self._overlay_file(t), {})[self._joined(t, f"llmproof_{p.stem}.go").replace(os.sep, "/")] = backing
        for file, replace in by_file.items():
            sandbox.write_own(file, json.dumps({"Replace": replace}, indent=1))

    def _overlay_file(self, t: Target) -> Path:
        """The overlay a finding's command names: one per Go module, since its paths are read from there."""
        slug = re.sub(r"[^0-9a-zA-Z]+", "_", t.module_dir).strip("_").lower()
        return self.findings_dir / (f"go-overlay-{slug}.json" if slug else "go-overlay.json")

    # -------------------------------------------------------------- the whole check

    def go_check(self, limit: int) -> None:
        self.say(f"Checking the changed Go in {self.plural(len(self.changes), 'file')}")
        targets = self.targets(limit)
        self.result.changed += [t.label for t in targets]
        if not targets:
            return
        plans = {t.key: self.plan(t) for t in targets}
        current = self.run(self.root, [(t, plans[t.key]) for t in targets], repeat=REPEAT)
        ran = []
        for t in targets:
            entry = current.get(t.key, {})
            if entry.get("status") != "ran":
                self.note(f"skipped {t.label}: {entry.get('reason', 'it did not run')}")
            elif entry.get("nondeterministic"):
                self.note(f"skipped {t.label}: it gives different results for the same input "
                          "(randomness, the clock, or shared state)")
            else:
                ran.append(t)
                self.result.stats.inputs += sum(1 for o in entry["outcomes"] if o is not None)
        self.result.stats.functions += len(ran)
        olds = [t for t in ran if t.in_base]
        old = self.run(self.base_dir, [(t, plans[t.key]) for t in olds], repeat=0) if olds and self.base_dir else {}
        candidates: list[_Candidate] = []
        intended: list[tuple[_Candidate, str]] = []
        for t in ran:
            cur = current[t.key]["outcomes"]
            if t.in_base and old.get(t.key, {}).get("status") == "ran":
                found = self.compare(t, plans[t.key], cur, old[t.key]["outcomes"])
                if found is None:
                    continue
                phrase = self.intent.mentions(t.name) if self.intent and not self.o.strict else None
                if phrase:
                    intended.append((found, phrase))
                else:
                    candidates.append(found)
            elif not t.in_base:
                found = self.crash(t, plans[t.key], cur)
                if found:
                    candidates.append(found)
        for c, phrase in intended:
            self.result.intended.append({"function": c.target.label, "call": self._call(c.target, c.row),
                                         "before": describe(c.expect), "now": describe(c.other), "matched": phrase})
        self.finish(candidates)


def check(root: Path, base, changes: list, intent, options, ws, say, result, limit: int) -> None:
    """The Go part of a check: findings, notes and counts go into ``result``."""
    changes = skip_built(root, [c for c in changes if is_source(c.path) and c.altered], result, machine_made)
    if not changes:
        return
    go, why = find_go(getattr(options, "go", None))
    if go is None:
        message = f"{len(changes)} changed Go file(s) were not checked: {why}"
        if result.stats.functions or result.findings:
            result.notes.append(message)
        else:
            result.stopped = message
        return
    _GoRun(root, base, changes, intent, options, ws, say, result, go).go_check(limit)
