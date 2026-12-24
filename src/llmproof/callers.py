"""Callers the change forgot: code it never touched that uses a name it took away, or calls a function in a way its
new version no longer takes.

A change that renames a function, drops an import, or adds a required parameter or field breaks every caller it
didn't update, and those are in files its diff never shows. They are found here by reading the source (uses.py), and
only running one proves it: each becomes a target, run on both versions like a function the change edited.

Found on 23 December 2026: of 14 small changes that each forget a caller, in projects with no test for it, llmproof
had proven none.
"""

from __future__ import annotations

import ast
import builtins
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import gitdiff, seeds, uses
from .targets import DELETED, Target, functions_in, is_test_file, module_name, untouched

MOST = 12  # the callers run in one check: each takes about as long as a changed function
EACH = 3  # of them, those of one name: they break for one reason, so one proof says it, and names the rest

REMOVED, ALTERED = "which the change removed", "whose parameters the change altered"

_Function = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Lost:
    """Something code written for the old version no longer gets: a name, or a way to call it."""

    name: str  # in full: shop.prices.total, shop.cart.Cart.total, or shop.prices for a whole module
    how: str  # what the change did, as in "it uses shop.prices.total, which the change removed"
    rel: str  # the file it was in
    member: bool = False  # a class's method or attribute, reached through an object of it
    certain: bool = True  # False where something else may still give it: a star import, a base class
    sign: str = ""  # what the failure of code that misses it says; "" for its name, as in "has no attribute 'total'"
    broken: Callable[[uses.Use], bool] = field(default=lambda use: True, compare=False)  # which uses of it break


@dataclass
class Takes:
    """What a function can be called with."""

    places: list[tuple[str, bool]] = field(default_factory=list)  # by place, in order: (its name, whether it must be given)
    named: dict[str, bool] = field(default_factory=dict)  # by name alone: whether it must be
    unnamed: int = 0  # of places, the first so many can't be given by name (those before a "/")
    rest: bool = False  # *args
    others: bool = False  # **kwargs


def takes(args: ast.arguments, bound: int = 0) -> Takes:
    """What a call can give a function with these parameters. bound: how many Python fills in itself (self)."""
    every = [*args.posonlyargs, *args.args]
    must = len(every) - len(args.defaults)
    return Takes([(a.arg, i < must) for i, a in enumerate(every)][bound:],
                 {a.arg: default is None for a, default in zip(args.kwonlyargs, args.kw_defaults)},
                 max(0, len(args.posonlyargs) - bound), args.vararg is not None, args.kwarg is not None)


def fits(given: Takes, call: ast.Call) -> bool | None:
    """Whether this call gives what the function must have, and nothing it doesn't take. None where the source doesn't
    say what the call gives (*args or **kwargs in it)."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None
    if len(call.args) > len(given.places) and not given.rest:
        return False
    got = {name for name, _ in given.places[:len(call.args)]}
    by_name = {name for name, _ in given.places[given.unnamed:]} | set(given.named)
    for keyword in call.keywords:
        if keyword.arg in by_name and keyword.arg not in got:
            got.add(str(keyword.arg))
        elif keyword.arg in by_name or not given.others:
            return False  # given twice, or unknown to it
    return got >= {name for name, must in [*given.places, *given.named.items()] if must}


def _lands_elsewhere(old: Takes, new: Takes, call: ast.Call) -> bool:
    """Whether a value the call gives by place now reaches another parameter: total(n, 20), once (n, vat) is
    (n, note, vat). A parameter that only has a new name is the same one."""
    names = {name for name, _ in old.places} | set(old.named)
    now = {name for name, _ in new.places} | set(new.named)
    return any(a != b and (a in now or b in names)
               for (a, _), (b, _), _ in zip(old.places, new.places, call.args))


def _refused(old: Takes, new: Takes) -> Callable[[uses.Use], bool]:
    def broken(use: uses.Use) -> bool:
        return use.call is not None and fits(old, use.call) is True and (
            fits(new, use.call) is False or _lands_elsewhere(old, new, use.call))
    return broken


# ---------------------------------------------------------------- what the change took away

def lost(root: Path, changes: list[gitdiff.ChangedFile], base_sha: str, targets: list[Target]) -> dict[str, Lost]:
    """{its name in full: what became of it}, for all the change took from the code that uses it. targets: those of the
    change, for the files it deleted (targets.code_targets)."""
    found: dict[str, Lost] = {}
    for change in changes:
        if change.old_path != change.path or is_test_file(change.path):
            continue
        old, new = _old_tree(root, base_sha, change.path), _tree(root / change.path)
        module, _ = module_name(root, change.path)
        if module and old is not None and new is not None:  # one that no longer parses is a finding of its own
            found.update(_between(module, change.path, old, new))
    for t in targets:
        if t.reason != DELETED:
            continue
        package = t.rel.endswith("__init__.py")
        stem = t.rel.rpartition("/")[0] if package else t.rel[:-3]
        now = next((root / rel for rel in (f"{stem}.py", f"{stem}/__init__.py") if (root / rel).is_file()), None)
        old = _old_tree(root, base_sha, t.rel)
        new = _tree(now) if now is not None else ast.Module([], []) if package and any((root / stem).glob("*.py")) else None
        if new is None:
            found[t.module] = Lost(t.module, REMOVED, t.rel)
        elif old is not None:  # the module is now a package, or the other way round
            found.update(_between(t.module, t.rel, old, new))
    return found


def _tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None


def _old_tree(root: Path, base_sha: str, rel: str) -> ast.Module | None:
    try:
        return ast.parse(gitdiff.show(root, base_sha, rel))
    except (gitdiff.GitError, SyntaxError, ValueError):
        return None


def _between(module: str, rel: str, old: ast.Module, new: ast.Module) -> dict[str, Lost]:
    """What a module had that its new version hasn't, or gives in another way."""
    now = uses.bound(new.body)
    found = [Lost(f"{module}.{name}", REMOVED, rel, certain=not uses.open_ended(new))
             for name in uses.bound(old.body) - now - {"__all__"}]
    after = {node.name: node for node in new.body if isinstance(node, (*_Function, ast.ClassDef))}
    classes = {node.name: node for node in old.body if isinstance(node, ast.ClassDef)}
    for name, node in {node.name: node for node in old.body if isinstance(node, (*_Function, ast.ClassDef))}.items():
        then, full = after.get(name), f"{module}.{name}"
        if isinstance(node, _Function) and isinstance(then, _Function):
            found += _reshaped(full, rel, node, then, member=False)
        elif isinstance(node, ast.ClassDef) and isinstance(then, ast.ClassDef):
            found += [Lost(f"{full}.{member}", REMOVED, rel, True, not then.bases)
                      for member in uses.members_of(node) - uses.members_of(then)]
            methods = {m.name: m for m in then.body if isinstance(m, _Function)}
            for method in node.body:
                other = methods.get(method.name) if isinstance(method, _Function) else None
                if isinstance(method, _Function) and other is not None:
                    found += _reshaped(f"{full}.{method.name}", rel, method, other, member=True)
            made, makes = _made_with(node, classes), _made_with(then, after)
            if made is not None and makes is not None and made != makes:
                found.append(Lost(full, ALTERED, rel, broken=_refused(made, makes)))
    return {one.name: one for one in found}


def _reshaped(name: str, rel: str, old, new, member: bool) -> list[Lost]:
    """A function both versions have, where calls written for the old one may not work on the new one."""
    was, now = _kind(old), _kind(new)
    if "a property" in (was, now) and was != now:
        # read without a call, or called, as the old version was
        return [Lost(name, f"which the change made {now if now == 'a property' else 'a method'}", rel, member,
                     sign="not callable" if now == "a property" else "method",
                     broken=lambda use: (use.call is not None) == (now == "a property"))]
    if (was == "async") != (now == "async"):
        return [Lost(name, f"which the change made {'async' if now == 'async' else 'synchronous'}", rel, member,
                     sign="coroutine" if now == "async" else "await",
                     broken=lambda use: use.call is not None and not (now == "async" and use.awaited))]
    before, after = (takes(fn.args, 1 if member and kind != "a static method" else 0) for fn, kind in ((old, was), (new, now)))
    return [Lost(name, ALTERED, rel, member, broken=_refused(before, after))] if before != after else []


def _kind(fn) -> str:
    names = {uses.last_name(d.func if isinstance(d, ast.Call) else d) for d in fn.decorator_list}
    if names & {"property", "cached_property"}:
        return "a property"
    return "a static method" if "staticmethod" in names else "async" if isinstance(fn, ast.AsyncFunctionDef) else ""


def _made_with(cls: ast.ClassDef, classes: dict) -> Takes | None:
    """What a class is called with: what its __init__ takes, or the fields of a dataclass or a NamedTuple, those of its
    bases in the same file first. None where the source doesn't say: another file's base may decide it."""
    init = next((m for m in cls.body if isinstance(m, _Function) and m.name == "__init__"), None)
    if init is not None:
        return takes(init.args, 1)
    marks = [d.func if isinstance(d, ast.Call) else d for d in cls.decorator_list]
    options = {k.arg: k.value for d in cls.decorator_list if isinstance(d, ast.Call) for k in d.keywords}
    bases = [uses.last_name(b) for b in cls.bases]
    if not {uses.last_name(m) for m in marks} & {"dataclass", "define", "frozen", "attrs"} and "NamedTuple" not in bases:
        return None
    made = Takes()
    for base in bases:
        above = _made_with(classes[base], {n: c for n, c in classes.items() if n != cls.name}) \
            if isinstance(classes.get(base), ast.ClassDef) else None
        if above is not None:
            made = Takes(list(above.places), dict(above.named))
        elif base not in ("NamedTuple", "object", "ABC", "Protocol", "Generic"):
            return None
    by_name = _is(options.get("kw_only"), True)
    for node in cls.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        about = {uses.last_name(n) for n in ast.walk(node.annotation)}
        if "KW_ONLY" in about:
            by_name = True
        elif "ClassVar" not in about:
            given = {k.arg: k.value for k in node.value.keywords} if isinstance(node.value, ast.Call) and \
                uses.last_name(node.value.func) in ("field", "ib") else None
            if given is not None and _is(given.get("init"), False):
                continue
            must = node.value is None if given is None else not {"default", "default_factory", "factory"} & set(given)
            made.places = [p for p in made.places if p[0] != node.target.id]
            if by_name or (given is not None and "kw_only" in given):
                made.named[node.target.id] = must
            else:
                made.places.append((node.target.id, must))
    return made


def _is(node: ast.expr | None, value: bool) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


# ---------------------------------------------------------------- who still uses it

def find(root: Path, changes: list[gitdiff.ChangedFile], base_sha: str, targets: list[Target]) -> tuple[list[Target], list[str]]:
    """The callers to run, as targets: functions the change never touched, and modules (no qualname) that use what it
    took away as they load. And notes: the code llmproof can't run to see, a script's, which importing would run."""
    gone = lost(root, changes, base_sha, targets)
    if not gone:
        return [], []
    files = seeds.source_files(root)
    spelled: dict[str, Lost] = {}  # a file with no __init__.py above it has a name for each folder it can be imported from
    members: dict[str, list[str]] = {}
    for one in gone.values():
        home = next((name for name in _module_names(one.rel) if one.name == name or one.name.startswith(f"{name}.")), "")
        for module in _module_names(one.rel):
            spelled.setdefault(module + one.name[len(home):], one)
        spelled[one.name] = one
        if one.member:
            members.setdefault(one.name.rpartition(".")[2], []).append(one.name)
    broken: dict[str, dict[str, list[uses.Use]]] = {}  # what is gone -> {file: its uses of that}
    for use in uses.users(root, spelled, _mentioning(root, gone, files), members):
        one = spelled[use.name]
        if not use.guarded and one.broken(use):
            broken.setdefault(one.name, {}).setdefault(use.rel, []).append(
                replace(use, name=one.name, sure=use.sure and use.name == one.name))
    return _targets(root, broken, gone, files, targets, {c.path: c.old_path for c in changes}, base_sha)


def _targets(root: Path, broken: dict, gone: dict[str, Lost], files: list[str], targets: list[Target],
             changed: dict[str, str | None], base_sha: str) -> tuple[list[Target], list[str]]:
    known = {(t.rel, t.qualname): t for t in targets}
    loaded = {t.rel for t in targets if t.qualname}  # llmproof imports these: one that can't load is a finding already
    runs = _runs_when_imported(root, {rel for places in broken.values() for rel in places} - loaded, files)
    found: list[Target] = []
    notes: list[str] = []
    for name, places in broken.items():
        why, count = f"{name}, {gone[name].how}", 0
        everywhere = [(rel, use) for rel, found_there in places.items() for use in _firsts(found_there) if use.sure]
        # those sure to be a use first; then the file it was in, and those that say the class's name
        for rel in sorted(places, key=lambda rel: (not any(u.sure for u in places[rel]), rel != gone[name].rel, rel)):
            there, as_it_loads = places[rel], [use for use in places[rel] if not use.function]
            tree = _tree(root / rel)
            if tree is None or changed.get(rel, rel) is None:
                continue  # a file the change adds: its functions are targets already
            if rel in runs:
                sure = next((use for use in as_it_loads or there if use.sure and gone[name].certain), None)
                if sure is not None:
                    notes.append(f"{rel}, line {sure.line}, still uses {why}. llmproof didn't run it: no file of yours "
                                 "imports it, so importing it would run it")
                continue
            module, import_root = module_name(root, rel)
            if as_it_loads:
                if rel in loaded or not module or (rel, "") in known:
                    continue
                new = [Target(rel, module, import_root, "", as_it_loads[0].line, as_it_loads[0].line, in_base=True, base_rel=rel)]
            else:
                before = {n for n, _ in functions_in(_old_tree(root, base_sha, rel) or tree)} if rel in changed else None
                new = []
                for qualname, fn in functions_in(tree):
                    if any(use.function == qualname for use in there) and (before is None or qualname in before):
                        t = known.get((rel, qualname))
                        if t is not None:  # the change edited it: run anyway, and now towards that line
                            t.aim |= {use.line for use in there if use.function == qualname}
                            continue
                        made = untouched(rel, module, import_root, qualname, fn)
                        new += [made] if made is not None else []
            for t in new:
                if count >= EACH or len(found) >= MOST:
                    break
                own = [use for use in there if use.function == t.qualname]
                t.uses, t.aim, t.certain = why, {use.line for use in own}, own[0].sure and gone[name].certain
                if not (gone[name].certain and all(use.sure for use in own)):
                    t.sign = gone[name].sign or name.rpartition(".")[2]
                t.also = [f"{r}:{use.line}" for r, use in everywhere if (r, use.function) != (rel, t.qualname)]
                known[(rel, t.qualname)] = t
                found.append(t)
                count += 1
    return found, notes[:5]


def _firsts(there: list[uses.Use]) -> list[uses.Use]:
    """One use to name for each function; for a file that uses it as it loads, that one alone."""
    top = [use for use in there if not use.function]
    return top[:1] or list({use.function: use for use in reversed(there)}.values())[::-1]


def _module_names(rel: str) -> list[str]:
    """Every dotted name a file can be imported by, the longest first: app.helpers and helpers, for app/helpers.py."""
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return [".".join(parts[i:]) for i in range(len(parts)) if all(part.isidentifier() for part in parts[i:])]


def _mentioning(root: Path, gone: dict[str, Lost], files: list[str]) -> list[str]:
    """The files that write both a name that is gone and the module, or the class, it was in: the few worth parsing."""
    def any_of(words: set[str]) -> re.Pattern:
        return re.compile(r"(?<!\w)(?:{0})(?!\w)".format("|".join(sorted(re.escape(word) for word in words))))

    groups: dict[tuple, set[str]] = {}
    for one in gone.values():
        parts = one.name.split(".")
        home = {(_module_names(one.rel) or [parts[0]])[0].rpartition(".")[2]} | ({parts[-2]} if one.member and len(parts) > 1 else set())
        groups.setdefault((one.rel, frozenset(home)), set()).add(parts[-1])
    looks = [(rel, any_of(set(home)), any_of(names), rel.endswith("__init__.py")) for (rel, home), names in groups.items()]
    found = []
    for rel in files:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(names.search(text) and (rel == own or home.search(text) or (package and re.search(r"\bfrom \.", text)))
               for own, home, names, package in looks):
            found.append(rel)
    return found


def catches(root: Path, name: str, errors: set[str]) -> bool:
    """Whether code of yours, tests aside, calls a function by this name where it catches one of these errors (Python's own, by
    name): there, the error is an answer that something rests on."""
    return any(catching(root, name, errors))


def catching(root: Path, name: str, errors: set[str], named: bool = False) -> Iterator[str]:
    """Each place where code of yours, tests aside, calls a function by this name and catches one of these errors: "cart.py:12".
    ``named``: only where it names the error, or a kind of it: ``except Exception`` says nothing about what may go wrong."""
    kinds = {base.__name__ for error in errors for base in getattr(builtins, error, Exception).__mro__} - {"object"}
    if named:
        kinds -= {"Exception", "BaseException"}

    def taken(node) -> bool:  # a bare except takes them all
        return not named if node is None else any(
            isinstance(n, (ast.Name, ast.Attribute)) and getattr(n, "id", getattr(n, "attr", "")) in kinds for n in ast.walk(node))

    def called(node) -> str:
        return getattr(node.func, "id", getattr(node.func, "attr", "")) if isinstance(node, ast.Call) else ""

    for rel in seeds.source_files(root):
        if is_test_file(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if name not in text or not ("except" in text or "suppress" in text):
            continue
        for node in ast.walk(_tree(root / rel) or ast.Module([], [])):
            taking = [(handler.type, handler.lineno) for handler in getattr(node, "handlers", ())]  # of a try, or a try with except*
            if isinstance(node, (ast.With, ast.AsyncWith)):
                taking = [(arg, node.lineno) for item in node.items if called(item.context_expr) == "suppress"
                          for arg in getattr(item.context_expr, "args", ())]
            lines = [line for kind, line in taking if taken(kind)]
            if lines and any(called(n) == name for statement in getattr(node, "body", ()) for n in ast.walk(statement)):
                yield f"{rel}:{lines[0]}"


# ---------------------------------------------------------------- what importing a file runs

# Calls a module makes as it loads that do nothing outside it: it can be imported to see whether it still does
_HARMLESS = {"TypeVar", "ParamSpec", "NewType", "namedtuple", "NamedTuple", "TypedDict", "Enum", "compile", "getLogger",
             "frozenset", "set", "dict", "list", "tuple", "int", "str", "float", "bool", "bytes", "Path", "timedelta",
             "date", "datetime", "Decimal", "Fraction", "field", "join", "dirname", "abspath", "resolve", "partial",
             "itemgetter", "attrgetter", "MappingProxyType", "object", "range", "len", "sorted", "min", "max", "sum",
             "zip", "enumerate", "ContextVar", "Lock", "RLock", "local", "deque", "defaultdict", "OrderedDict", "Counter",
             "getenv", "get", "keys", "values", "items", "split", "strip", "lower", "upper", "format", "replace", "cast",
             "NullHandler", "addHandler", "insert", "append", "update", "import_module", "chain", "from_iterable",
             "loads", "dumps", "encode", "decode", "strptime", "strftime", "fromisoformat", "escape", "literal_eval", "UUID",
             "ArgumentParser", "add_argument", "add_subparsers", "add_parser", "add_argument_group", "set_defaults",
             "add_mutually_exclusive_group", "StrEnum", "IntEnum", "Flag", "TypeAdapter", "Annotated", "Schema", "Field",
             "Flask", "FastAPI", "APIRouter", "Blueprint", "Typer", "include_router", "register_blueprint", "add_typer",
             "declarative_base", "MetaData", "Table", "Column", "ForeignKey", "sessionmaker"}


def _runs_when_imported(root: Path, rels: set[str], files: list[str]) -> set[str]:
    """Those of these files that are scripts: they do something as they load, and no other file of yours imports them, so
    importing one to see whether it still loads would run it."""
    doing = {}
    for rel in rels:
        tree = _tree(root / rel)
        if tree is not None and not _only_defines(tree.body):
            doing[rel] = set(_module_names(rel))
    if not doing:
        return set()
    taken = {(use.name, use.rel) for use in uses.users(root, set().union(*doing.values()), files)}
    return {rel for rel, names in doing.items() if not any(name in names and other != rel for name, other in taken)}


def only_defines(source: str) -> bool:
    """Whether a module only defines things as it loads, as far as its text says: loading it runs nothing else."""
    return _only_defines(ast.parse(source).body)


def _only_defines(body: list[ast.stmt]) -> bool:
    for node in body:
        if isinstance(node, (*_Function, ast.ClassDef, ast.Import, ast.ImportFrom, ast.Pass, ast.Global)):
            continue
        if isinstance(node, ast.If):
            if _is_main(node.test) or uses.last_name(node.test) == "TYPE_CHECKING":
                continue
            if not _only_defines([*node.body, *node.orelse]):
                return False
        elif isinstance(node, ast.Try):
            if not _only_defines([*node.body, *(s for h in node.handlers for s in h.body), *node.orelse, *node.finalbody]):
                return False
        elif not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Delete, ast.Assert)):
            return False  # a loop, a with, a raise
        elif any(isinstance(inner, ast.Call) and uses.last_name(inner.func) not in _HARMLESS for inner in ast.walk(node)):
            return False
    return True


def _is_main(test: ast.expr) -> bool:
    return isinstance(test, ast.Compare) and uses.last_name(test.left) == "__name__"
