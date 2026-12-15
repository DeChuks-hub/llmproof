"""Task examples: the outputs a task shows, run on both versions (--task-examples).

An issue or a pull request often shows what code does: a ``>>>`` transcript, or an IPython ``In [1]:`` session.
Where the text shows an output the old code doesn't give, the task states what the change should do. llmproof runs
the task's example as one session, twice on the old code and twice on yours, with the allowlist and the guard task
checks have (taskchecks.py): the example is untrusted text, like the rest of the intent.

- Your code gives what the task shows, where the old code didn't: the change does what the example asks.
- Nothing in the example changed, though it shows an output the old code doesn't give: the change leaves the
  task's own example as it was.
- Anything else is said, not judged: an output that changed, but not to what the task shows.

Each line's output is what Python's prompt would show: what it printed, then the value's repr, or the error it
raised. Outputs are compared with their spacing folded, and a traceback by its last line.
"""

from __future__ import annotations

import ast
import builtins
import re
from dataclasses import dataclass, field

from .taskchecks import (_EXPRESSIONS, _PARTS, _STATEMENTS, DENIED_ATTRIBUTES, DENIED_PREFIXES, GUARDED,
                         SAFE_BUILTINS, SAFE_MODULES, Rejected, _Reached, _safe_modules, _usable, blocked_step,
                         reaching, refusing, whole_modules)

LIBRARIES = ("numpy", "pandas", "scipy", "sympy", "mpmath")  # many a project's examples import one of these
MAX_STEPS = 80
MAX_SOURCE = 20000
SECONDS = 60.0  # how long one run of the example may take, pytest's start included
SHOWN = 2000  # characters of one line's output kept
_FENCE = re.compile(r"^\s*(```|~~~)")
_IN = re.compile(r"^(\s*)In \[\d*\]: ?(.*)$")
_MORE = re.compile(r"^(\s*)\.\.\.+: ?(.*)$")
_OUT = re.compile(r"^(\s*)Out\[\d*\]: ?(.*)$")
_PROMPT = re.compile(r"^(\s*)>>>( |$)(.*)$")
_CONTINUED = re.compile(r"^(\s*)\.\.\.( |$)(.*)$")
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{6,}")
_ERROR = re.compile(r"^(?:[A-Za-z_][\w]*\.)+(?=\w+(?:Error|Exception|Warning|Exit)\b)")
_DOTTED = re.compile(r"^(?:[A-Za-z_]\w*\.)+(?=[A-Za-z_]\w*(?::|$))")  # a traceback's last line: the error's module
_MAGIC = re.compile(r"^\s*[%!]|\?\s*$")  # IPython's %timeit, !ls and obj?: not Python, and left out
_SKIP = re.compile(r"doctest:\s*\+SKIP")  # a line its own author marked not to run
_UNFIT = re.compile(r"^(?:NameError|ImportError|ModuleNotFoundError)\b")  # a name the example uses isn't there
_RESERVED = "_llmproof"
# type is llmproof's own in an example (render): type(x) says what x is, and isinstance(x, type) holds
_NOT_SAFE = frozenset(name for name in dir(builtins) if not name.startswith("_")) - SAFE_BUILTINS - {"type"}


@dataclass
class Step:
    source: str  # one statement as the text writes it, its "..." lines joined
    want: str  # the output the text shows for it, or ""
    line: int  # where it is in its part of the intent, counted from 1
    where: str = ""  # that part: "--intent", "commit messages" or "pull request"

    @property
    def place(self) -> str:
        return f"line {self.line}" + (f" of the {self.where}" if self.where in ("commit messages", "pull request")
                                      else f" of {self.where}" if self.where else "")


@dataclass
class Session:
    """The task's example, read and allowed: its steps, and the modules it imports (imported before the guard)."""

    steps: list = field(default_factory=list)
    modules: set = field(default_factory=set)
    packages: set = field(default_factory=set)  # your project's, which the example may reach as it runs
    left_out: list = field(default_factory=list)  # where each line that isn't Python 3 is: Python 2's print x, say


def transcripts(text: str, where: str = "") -> list[Step]:
    """Every ``>>>`` (or IPython ``In [n]:``) line of the text, in order, with the output shown under it."""
    lines: list[str] = []
    numbers: list[int] = []  # the line of the text each of lines is, counted from 1
    ipython = ""  # the indent of the last In [n]: line, which its ...: lines continue
    for number, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            line = ""  # a code fence ends an output, as a blank line does
        elif m := _IN.match(line):
            ipython = m.group(1)
            line = f"{ipython}>>> {m.group(2)}"
        elif m := _OUT.match(line):
            if not m.group(2).strip():
                continue  # Out[2]: alone on its line: the output starts on the next
            line = f"{m.group(1)}{m.group(2)}"
        elif (m := _MORE.match(line)) and not _CONTINUED.match(line):
            line = f"{ipython}... {m.group(2)}"
        lines.append(line)
        numbers.append(number)
    steps: list[Step] = []
    n = 0
    while n < len(lines):
        found = _PROMPT.match(lines[n])
        if not found:
            n += 1
            continue
        indent, source, start = len(found.group(1)), [found.group(3)], numbers[n]
        n += 1
        while n < len(lines) and (more := _CONTINUED.match(lines[n])) and len(more.group(1)) == indent:
            source.append(more.group(3))
            n += 1
        want = []
        while n < len(lines) and lines[n].strip() and not _PROMPT.match(lines[n]):
            want.append(lines[n][indent:] if indent and lines[n][:indent].isspace() else lines[n])
            n += 1
        code = "\n".join(source).rstrip()
        if code.strip() and not _MAGIC.search(code) and not _SKIP.search(code):
            steps.append(Step(code, "\n".join(want), start, where))
    return steps


def allowed(steps: list[Step], packages: set[str]) -> Session:
    """The steps as one session, if every part of each is on the list of what an example may use; else Rejected,
    saying which line used what. ``packages``: your project's top-level packages, which an example may import
    from, as it may from LIBRARIES and the standard modules task checks may use."""
    if len(steps) > MAX_STEPS:
        raise Rejected(f"it has {len(steps)} lines; at most {MAX_STEPS} are run")
    if sum(len(s.source) for s in steps) > MAX_SOURCE:
        raise Rejected(f"it is longer than {MAX_SOURCE} characters")
    safe = _safe_modules()
    session = Session(packages=set(packages))
    trees = []
    for step in steps:
        try:
            tree = ast.parse(step.source)
        except (SyntaxError, ValueError):  # Python 2's print x, or prose a reply quotes with >>>: it doesn't run
            session.left_out.append(step.place)
            continue
        session.steps.append(step)
        trees.append(tree)
        for node in ast.walk(tree):
            if not isinstance(node, _STATEMENTS + _EXPRESSIONS + _PARTS) or isinstance(node, ast.Delete):
                raise Rejected(f"{step.place}: {type(node).__name__} is not allowed in an example")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    session.modules.add(_importable(alias.name, packages, safe, step.place))
            elif isinstance(node, ast.ImportFrom):
                if node.level or not node.module:
                    raise Rejected(f"{step.place}: a relative import")
                session.modules.add(_importable(node.module, packages, safe, step.place))
                for alias in node.names:
                    if node.module in safe and alias.name == "*":
                        raise Rejected(f"{step.place}: from {node.module} import *")
                    if node.module in safe and not _usable(safe[node.module], alias.name) or \
                            alias.name.startswith("_"):
                        raise Rejected(f"{step.place}: {node.module}.{alias.name}")
            # Python unbinds the name when the except block ends, and with it what stood there: the stand-in that
            # refuses, so the builtin itself would answer to the name after it
            elif isinstance(node, ast.ExceptHandler) and node.name and hasattr(builtins, node.name):
                raise Rejected(f"{step.place}: an exception caught as {node.name}, a builtin's name, which Python "
                               "unbinds when the except block ends")
            elif isinstance(node, ast.FunctionDef) and node.decorator_list:
                raise Rejected(f"{step.place}: a decorator")
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith(DENIED_PREFIXES) or node.attr in DENIED_ATTRIBUTES:
                    raise Rejected(f"{step.place}: the attribute .{node.attr}")
                if not isinstance(node.ctx, ast.Load):
                    raise Rejected(f"{step.place}: setting or deleting an attribute (.{node.attr})")
    bound = _bound(trees)
    whole = {alias.asname or alias.name: alias.name for tree in trees for node in ast.walk(tree)
             if isinstance(node, ast.Import) for alias in node.names if alias.name in safe}
    for step, tree in zip(session.steps, trees):
        for name, where in [(n.id, n) for n in ast.walk(tree) if isinstance(n, ast.Name)] + \
                [(b, None) for b in _bound([tree])]:
            if name.startswith(("__", _RESERVED)):
                raise Rejected(f"{step.place}: the name {name}")
            if where is not None and isinstance(where.ctx, ast.Load) and name in _NOT_SAFE and name not in bound:
                raise Rejected(f"{step.place}: the name {name}, which an example may not use")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type" and \
                    "type" not in bound and (len(node.args) != 1 or node.keywords):
                raise Rejected(f"{step.place}: type with other than one argument, which makes a class")
        _check_modules(step, tree, safe, whole)
    session.modules.discard("")
    return session


def _importable(module: str, packages: set[str], safe: dict, line: str) -> str:
    top = module.split(".")[0]
    if top in packages or top in LIBRARIES or module in SAFE_MODULES:
        return module
    raise Rejected(f"{line}: import {module}")


def _bound(trees: list) -> set[str]:
    """Every name the session binds: assigned, imported, defined, a loop's or a handler's, a lambda's argument."""
    bound: set[str] = set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                bound.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.Lambda)):
                args = node.args
                bound |= {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]
                          if a}
                bound |= {node.name} if isinstance(node, ast.FunctionDef) else set()
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bound.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                bound |= {(a.asname or a.name).split(".")[0] for a in node.names if a.name != "*"}
    return bound


def _check_modules(step: Step, tree: ast.Module, safe: dict, whole: dict) -> None:
    """A standard module imported whole, in this line or an earlier one, is used only as MODULE.NAME, by the names
    task checks may use (json.loads, not json.decoder)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in whole and \
                not _usable(safe[whole[node.value.id]], node.attr):
            raise Rejected(f"{step.place}: {whole[node.value.id]}.{node.attr}")
    whole_modules(tree, set(whole), step.place)


def render(session: Session) -> str:
    """The session as a test file: each step runs where the file loads, as at Python's prompt, and what it shows is
    kept; the one test hands what each step showed to llmproof's record (record_property)."""
    body: list[ast.stmt] = ast.parse(_START + reaching(session.packages, "example", LIBRARIES) +
                                     refusing("example") + _TYPE).body
    for step in session.steps:
        body += _wrapped(_Shown().visit(_Reached().visit(ast.parse(step.source))).body)
    body += ast.parse(  # an output too long to keep whole is told apart from others by its digest
        "def test_task_example(record_property):\n"
        "    for _llmproof_n, _llmproof_shown in _llmproof_enumerate(_llmproof_seen, 1):\n"
        f"        if _llmproof_len(_llmproof_shown) > {SHOWN}:\n"
        "            _llmproof_shown = '[' + _llmproof_hashlib.sha256(_llmproof_shown.encode('utf-8', 'replace'))"
        f".hexdigest()[:16] + '] ...' + _llmproof_shown[-{SHOWN}:]\n"
        "        record_property(_llmproof_str(_llmproof_n), _llmproof_shown)\n").body
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))
    return ("# A task example: the transcript in the task, run by llmproof on both versions as Python's prompt\n"
            "# would run it. What each line shows is kept, in order.\n" + ast.unparse(module) + "\n")



# The builtins llmproof's own lines use, taken before the example's first line: an example may name its own str
_START = """import contextlib as _llmproof_contextlib
import hashlib as _llmproof_hashlib
import io as _llmproof_io

_llmproof_seen = []
_llmproof_repr, _llmproof_type, _llmproof_str, _llmproof_len = repr, type, str, len
_llmproof_enumerate, _llmproof_isinstance, _llmproof_issubclass = enumerate, isinstance, issubclass
_llmproof_Exception, _llmproof_PermissionError = Exception, PermissionError
"""
# type(x) says what x is, and isinstance(x, type) still holds; type(name, bases, names) would make a class
_TYPE = f"""

class _llmproof_kind_of(_llmproof_type):
    def __instancecheck__(cls, value):
        return _llmproof_isinstance(value, _llmproof_type)

    def __subclasscheck__(cls, value):
        return _llmproof_issubclass(value, _llmproof_type)

    def __call__(cls, *args, **kwargs):
        if _llmproof_len(args) != 1 or kwargs:
            raise _llmproof_PermissionError('{GUARDED}: making a class in a task example')
        return _llmproof_type(args[0])


class type(metaclass=_llmproof_kind_of):
    pass
"""


class _Shown(ast.NodeTransformer):
    """Each expression statement shows its value, as at Python's prompt: in a loop or an ``if`` as well, but not in
    a function, which runs later."""

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.Lambda:
        return node

    def visit_Expr(self, node: ast.Expr) -> list[ast.stmt]:
        shown = ast.parse("_llmproof_value = None\nif _llmproof_value is not None:\n    _ = _llmproof_value\n"
                          "    _llmproof_out.write(_llmproof_repr(_llmproof_value) + '\\n')\n").body
        assign = shown[0]
        assert isinstance(assign, ast.Assign)
        assign.value = node.value
        return shown


def _wrapped(nodes: list[ast.stmt]) -> list[ast.stmt]:
    """One step, run as at the prompt: what it prints and shows, or the error as the prompt's last line gives it,
    kept as one entry. A step that raises stops there, as at the prompt; the next step still runs."""
    template = ast.parse(
        "try:\n"
        "    with _llmproof_contextlib.redirect_stdout(_llmproof_io.StringIO()) as _llmproof_out:\n"
        "        pass\n"
        "    _llmproof_seen.append(_llmproof_out.getvalue())\n"
        "except _llmproof_Exception as _llmproof_error:\n"
        "    _llmproof_kind = _llmproof_type(_llmproof_error)\n"
        "    _llmproof_name = _llmproof_kind.__qualname__ if _llmproof_kind.__module__ == 'builtins' else "
        "_llmproof_kind.__module__ + '.' + _llmproof_kind.__qualname__\n"
        "    _llmproof_said = _llmproof_str(_llmproof_error)\n"
        "    _llmproof_seen.append('Traceback (most recent call last):\\n' + _llmproof_name + "
        "(': ' + _llmproof_said if _llmproof_said else ''))\n").body
    attempt = template[0]
    assert isinstance(attempt, ast.Try) and isinstance(attempt.body[0], ast.With)
    attempt.body[0].body = nodes
    return template


def folded(text: str) -> str:
    """An output as compared: a traceback by its last line, an error's name without its module, spacing folded,
    doctest's <BLANKLINE> as the blank line it stands for, and an address in memory as 0x...."""
    lines = [line for line in text.strip().splitlines() if line.strip() and line.strip() != "<BLANKLINE>"]
    if lines and lines[0].startswith("Traceback (most recent call last)"):
        lines = [_DOTTED.sub("", lines[-1].strip())]
    joined = " ".join(" ".join(lines).split())
    return _ADDRESS.sub("0x...", _ERROR.sub("", joined))  # where an object is in memory changes run to run


def stated(step: Step) -> str | None:
    """What the task shows a step gives, or None when it shows nothing that can be compared: no output, an output cut
    short with "...", or an object's address in memory."""
    want = step.want.strip()
    if not want or _ADDRESS.search(want) or ("..." in want and not want.startswith("Traceback")):
        return None
    return folded(want)


def judge(steps: list[Step], old: list, new: list) -> dict:
    """What the example did: ``old`` and ``new`` hold each run's outputs, {"1": shown, ...}, or None for a run that
    didn't finish or record. Steps whose output differed between two runs of one version aren't judged, and nothing
    is when a step was blocked: what came after it ran without what it would have done."""
    found: dict = {"confirmed": [], "unchanged": [], "differs": [], "as_shown": 0, "unsteady": 0, "unfit": 0,
                   "changed": False, "leaves_it": False, "blocked": None}
    for n, step in enumerate(steps, 1):
        said = [run.get(str(n)) for run in old + new if isinstance(run, dict)]
        stopped = next((s for s in said if isinstance(s, str) and GUARDED in s), None)
        if stopped is not None:
            found["blocked"] = {"line": step.line, "where": step.where, "why": blocked_step(stopped)}
            return found
    for n, step in enumerate(steps, 1):
        shown = [run.get(str(n)) if isinstance(run, dict) else None for run in old + new]
        texts = [s for s in shown if isinstance(s, str)]
        befores, afters = {folded(s) for s in texts[:len(old)]}, {folded(s) for s in texts[len(old):]}
        if not old or not new or len(texts) < len(shown) or len(befores) > 1 or len(afters) > 1:
            found["unsteady"] += 1
            continue
        before, after = befores.pop(), afters.pop()
        found["changed"] = found["changed"] or before != after
        want = stated(step)
        if want is None:
            continue
        if _UNFIT.match(before) and _UNFIT.match(after) and not _UNFIT.match(want):
            found["unfit"] += 1  # it names something neither version has: it doesn't fit this code
            continue
        item = {"line": step.line, "where": step.where, "source": step.source, "shown": want, "old": before,
                "new": after}
        if before == want:
            found["as_shown"] += 1  # the task shows what the old code does: the problem, or what stays
        elif after == want:
            found["confirmed"].append(item)
        elif after == before:
            found["unchanged"].append(item)
        else:
            found["differs"].append(item)
    # Nothing in the example changed, yet it shows an output the old code doesn't give: the change missed it
    found["leaves_it"] = bool(found["unchanged"]) and not found["changed"]
    return found
