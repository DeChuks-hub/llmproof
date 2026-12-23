"""What a change imports that isn't there: a name your module doesn't have, a module your package doesn't have, a name
nothing defines, or a package that no dependency file of yours asks for.

An agent writes its imports from memory, and some are of something that never existed. The code that needs one can't
run on any machine, but a file that is new has no old version to show that by, so the failure was put down to this
machine: the check stopped, or said so in a note.

Each function here returns what is missing, as a finding says it, and "" where something other than the change may be
why: a file a tool makes, a name made as the code runs or on another system, a package that is asked for and only not
installed here. Nothing here runs any of your code.
"""

from __future__ import annotations

import ast
import re
import sys
import sysconfig
from collections.abc import Callable, Iterable
from difflib import get_close_matches
from functools import lru_cache
from pathlib import Path

from . import gitdiff, seeds, uses

_NO_NAME = re.compile(r"ImportError: cannot import name '(\w+)' from '([\w.]+)'")
_NO_ATTRIBUTE = re.compile(r"AttributeError: module '([\w.]+)' has no attribute '(\w+)'")
_NO_MODULE = re.compile(r"(?:ModuleNotFoundError: )?No module named '([\w.]+)'")
_NOT_DEFINED = re.compile(r"NameError: name '(\w+)' is not defined")


# ---------------------------------------------------------------- your own code

def yours(root: Path, error: str, import_root: str, rel: str = "", module: str = "") -> str:
    """What code of yours needs that your own code doesn't have, from the error it raised, as in "helpers.py has no
    slugify". rel, module: the file that raised it, for a name that isn't defined."""
    if found := _NO_NAME.match(error):
        return _no_name(root, found[2], found[1], import_root)
    if found := _NO_ATTRIBUTE.match(error):
        return _no_name(root, found[1], found[2], import_root)
    if found := _NO_MODULE.match(error):
        return _no_module(root, found[1], import_root)
    if (found := _NOT_DEFINED.match(error)) and rel:
        return _not_defined(root, found[1], rel, module)
    return ""


def _no_name(root: Path, source: str, name: str, import_root: str) -> str:
    rel = _file_of(root, source, import_root)
    tree = _tree(root / rel) if rel else None
    if tree is None or _makes_names(tree):
        return ""
    names = uses.bound(tree.body)
    if name in names:  # under a condition that doesn't hold here
        return ""
    if rel.endswith("__init__.py"):
        inside = f"{rel.rpartition('/')[0]}/{name}"
        if (root / inside).exists() or (root / f"{inside}.py").exists() or _may_be_made(root, inside):
            return ""
    close = get_close_matches(name, sorted(names), 1)
    return f"{rel} has no {name}" + (f"; the closest name it has is {close[0]}" if close else "")


def _no_module(root: Path, name: str, import_root: str) -> str:
    parent, _, last = name.rpartition(".")
    if not parent:
        return ""  # a package: not_asked_for
    folder = "/".join(part for part in (import_root, parent.replace(".", "/")) if part)
    init = _tree(root / folder / "__init__.py")
    if init is None or _makes_names(init):  # with no __init__.py, another package may hold the rest of it (google)
        rel = _file_of(root, parent, import_root)
        return f"{rel} is a module, not a package, so there is no {name}" if rel else ""
    if _may_be_made(root, f"{folder}/{last}"):
        return ""
    return f"your project has no {folder}/{last}.py"


# Names a program gives the files it runs, with no import: Jupyter, Databricks, Snakemake, SCons and PlatformIO, LibreOffice, gettext
_GIVEN = {"_", "ngettext", "get_ipython", "get_config", "display", "dbutils", "spark", "sc", "sqlContext", "snakemake", "Import",
          "Export", "Return", "Environment", "DefaultEnvironment", "ARGUMENTS", "COMMAND_LINE_TARGETS", "BUILD_TARGETS",
          "DEFAULT_TARGETS", "XSCRIPTCONTEXT", "reveal_type"}
# Code that runs the text of files itself, with names of its own: django-split-settings' include("parts/urls.py"), say
_RUNS_TEXT = re.compile(r"\b(?:exec|execfile|run_path|include|SConscript)\(")
# Where names people forget to import come from, besides typing and the standard modules themselves
_FROM = {"dataclass": "dataclasses", "field": "dataclasses", "Enum": "enum", "IntEnum": "enum", "StrEnum": "enum", "auto": "enum",
         "Path": "pathlib", "datetime": "datetime", "date": "datetime", "timedelta": "datetime", "timezone": "datetime",
         "Decimal": "decimal", "Fraction": "fractions", "defaultdict": "collections", "Counter": "collections",
         "deque": "collections", "OrderedDict": "collections", "namedtuple": "collections", "partial": "functools",
         "lru_cache": "functools", "cache": "functools", "wraps": "functools", "reduce": "functools", "ABC": "abc",
         "abstractmethod": "abc", "contextmanager": "contextlib", "suppress": "contextlib"}


def _not_defined(root: Path, name: str, rel: str, module: str) -> str:
    tree = _tree(root / rel)
    if tree is None or name in _GIVEN or name.startswith("__") or _makes_names(tree):
        return ""
    if name in uses.bound(tree.body):
        after = any(name in uses.bound([node]) for node in tree.body
                    if not isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)))
        return f"{rel} uses {name} before it defines it" if after else ""  # else under a condition that doesn't hold here
    source = _FROM.get(name) or ("typing" if name in _TYPING else "")
    if source or name in _standard():
        return f"nothing in {rel} defines {name} ({f'from {source} import {name}' if source else f'import {name}'})"
    # A file that others import has only the names it defines. A script may be given more, by the program that runs it: seldom
    # one written like a constant, though, or one for a file inside a package
    files = [*seeds.source_files(root), *seeds.test_files(root, "conftest.py")]
    imported = bool(module) and any(use.rel != rel for use in uses.users(root, {module}, files))
    script = not (name.isupper() and len(name) > 2 or (root / rel).with_name("__init__.py").is_file())
    if not imported and (script or any(_RUNS_TEXT.search(_text(root / file)) for file in files)):
        return ""
    return f"nothing in {rel} defines {name}"


_TYPING = {"Any", "Optional", "Union", "List", "Dict", "Set", "FrozenSet", "Tuple", "Type", "Callable", "Iterable", "Iterator",
           "Sequence", "Mapping", "MutableMapping", "Generator", "AsyncIterator", "AsyncGenerator", "Awaitable", "Coroutine",
           "Literal", "Final", "ClassVar", "Annotated", "TypedDict", "NamedTuple", "Protocol", "TypeVar", "Generic", "NoReturn",
           "Self", "overload", "cast", "TYPE_CHECKING"}


def _file_of(root: Path, module: str, import_root: str) -> str:
    """The file of a module of yours, by its name; "" where there is none."""
    stem = "/".join(part for part in (import_root, module.replace(".", "/")) if part)
    return next((rel for rel in (f"{stem}.py", f"{stem}/__init__.py") if (root / rel).is_file()), "")


def _tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None


_MAKERS = {"globals", "vars", "locals", "setattr", "exec", "eval", "extend_path", "attach", "attach_stub"}


def _makes_names(tree: ast.Module) -> bool:
    """Whether a module may have names its source doesn't bind."""
    return uses.open_ended(tree) or any(
        isinstance(node, ast.Call) and uses.last_name(node.func) in _MAKERS or
        isinstance(node, (ast.Attribute, ast.Name)) and uses.last_name(node) in ("modules", "__path__") for node in ast.walk(tree))


_BUILDS = re.compile(r"ext_modules|maturin|scikit.build|meson|setuptools.rust|pybind11|nanobind|cffi|mypycify|cythonize|cython", re.I)
_SOURCES = (".pyx", ".pxd", ".pyi", ".c", ".cc", ".cpp", ".cxx", ".rs", ".f", ".f90", ".proto", ".thrift", ".capnp", ".fbs",
            ".g4", ".ui", ".qrc", ".idl", ".in", ".j2", ".jinja", ".tmpl", ".template")


def _may_be_made(root: Path, stem: str) -> bool:
    """Whether a tool may make a module of yours that isn't here: git ignores it, its name is one tools use, another
    file is its source (orders.proto), or your project builds compiled modules."""
    last = stem.rpartition("/")[2]
    if last in ("_version", "version") or last.endswith(("_pb2", "_pb2_grpc")):
        return True
    if gitdiff.ignored(root, [f"{stem}.py", f"{stem}/__init__.py"]):
        return True
    for rel in _files(root):
        name = rel.rpartition("/")[2]
        if name.lower().endswith(_SOURCES) and name.split(".")[0].lstrip("_") == last.lstrip("_"):
            return True
    return any(_BUILDS.search(_text(root / rel)) for rel in ("pyproject.toml", "setup.py", "setup.cfg"))


def _files(root: Path) -> list[str]:
    try:
        return gitdiff.git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    except gitdiff.GitError:
        return []


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- packages

# Where a project says what it needs, and where the commands that install it are
_ASKS = re.compile(r"(?:^|/)(?:pyproject\.toml|setup\.(?:py|cfg)|Pipfile|(?:[\w.-]*requirements[\w.-]*|constraints[\w.-]*)\.(?:txt|in)"
                   r"|requirements/[^/]+\.(?:txt|in)|environment[\w.-]*\.ya?ml|conda[\w.-]*\.ya?ml|meta\.yaml|tox\.ini|noxfile\.py"
                   r"|(?:uv|poetry|pdm|pixi|Pipfile)\.lock|pylock[\w.-]*\.toml|[\w.-]*Dockerfile[\w.-]*|Containerfile|Makefile"
                   r"|justfile|install[\w.-]*\.sh)$|^\.github/workflows/[^/]+\.ya?ml$", re.I)
# Packages whose name on PyPI has nothing of the name code imports
_ALIASES = {"attr": "attrs", "bs4": "beautifulsoup", "crypto": "pycrypto", "cv2": "opencv", "dateutil": "dateutil", "docx": "docx",
            "fitz": "pymupdf", "gi": "pygobject", "google": "protobuf grpcio", "grpc": "grpcio", "igraph": "igraph",
            "imagehash": "imagehash", "kafka": "kafka", "mpltoolkits": "matplotlib", "mysqldb": "mysqlclient", "pil": "pillow",
            "pkgresources": "setuptools", "psycopg": "psycopg", "pylab": "matplotlib", "pythoncom": "pywin32", "pywintypes": "pywin32",
            "skimage": "scikitimage", "sklearn": "scikitlearn", "telebot": "telegrambotapi", "umap": "umaplearn", "usb": "pyusb",
            "win32api": "pywin32", "win32com": "pywin32", "win32con": "pywin32", "win32gui": "pywin32", "xlib": "xlib",
            "googleapiclient": "googleapipythonclient", "apiclient": "googleapipythonclient", "magic": "magic",
            "allauth": "djangoallauth", "corsheaders": "djangocorsheaders", "pytest": "pytest", "yaml": "yaml"}
# Modules only a host program has: nothing asks for them, and the code is right
_HOSTS = {"adsk", "ansible_collections", "arcpy", "awsglue", "bge", "binaryninja", "bmesh", "board", "bpy", "bpy_extras", "burp",
          "busio", "c4d", "clr", "dbutils", "digitalio", "esp32", "FreeCAD", "FreeCADGui", "gdb", "ghidra", "gimp", "gimpfu", "hexchat",
          "hou", "ida_bytes", "ida_funcs", "ida_hexrays", "ida_kernwin", "idaapi", "idautils", "idc", "java", "javax", "js", "lldb",
          "machine", "mathutils", "maya", "micropip", "micropython", "MaxPlus", "nuke", "obspython", "org", "pcbnew", "pymel", "pymxs",
          "pyodide", "qgis", "renpy", "rp2", "sublime", "sublime_plugin", "System", "uasyncio", "unreal", "utime", "vim", "weechat",
          "xbmc", "xbmcaddon", "xbmcgui", "xbmcplugin", "xbmcvfs", "znc"}
# Standard modules a Python may lack: those of another version (the one that runs this may be newer) or another system
_ELSEWHERE = {"aifc", "annotationlib", "asynchat", "asyncore", "audioop", "cgi", "cgitb", "chunk", "compression", "concurrent", "crypt",
             "curses", "distutils", "fcntl", "graphlib", "grp", "imghdr", "imp", "lib2to3", "mailcap", "msilib", "msvcrt", "nis", "nntplib",
             "ossaudiodev", "pipes", "pwd", "readline", "resource", "smtpd", "sndhdr", "spwd", "sunau", "syslog", "telnetlib", "termios",
             "tomllib", "tty", "uu", "winreg", "winsound", "xdrlib", "zoneinfo"}


def not_asked_for(root: Path, error: str, changed: set[str], has: Callable[[list[str]], set[str]]) -> str:
    """A package the change imports that isn't installed here and that no dependency file of yours asks for, as in
    "fastmathx isn't installed here, and pyproject.toml doesn't ask for it". changed: the paths the change touched. has:
    which of these packages the Python that runs your code has."""
    found = _NO_MODULE.match(error)
    name = found[1].split(".")[0] if found else ""
    if not name or name in _standard() or name in _HOSTS or name.startswith("_"):
        return ""
    files = _files(root)
    parts = {part for rel in files for part in (*rel.split("/")[:-1], rel.rpartition("/")[2].partition(".")[0])}
    if name in parts:
        return ""  # a module of yours, which this file finds another way: from its own folder, as a script
    asks = [rel for rel in files if _ASKS.search(rel)]
    if not asks or changed & set(asks) or any(asks_for(name, _text(root / rel)) for rel in asks):
        return ""  # it says nowhere what it needs; the change adds something, by a name that may be this one's; or it asks
    needed, known = _packages(root, [rel for rel in seeds.source_files(root) if rel not in changed], parts)
    if name in known or needed - has(sorted(needed)):
        return ""  # your code used it already, or what your code needs isn't installed here: this one may come with that
    named = next((rel for rel in asks if rel.rpartition("/")[2] in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile")),
                 asks[0])
    return f"{name} isn't installed here, and {named} doesn't ask for it"


@lru_cache(maxsize=1)
def _standard() -> frozenset[str]:
    """The names of the standard modules, of other versions and systems too. Python 3.9 keeps no list of its own: there,
    its folder says."""
    named = getattr(sys, "stdlib_module_names", None)
    if named is None:
        folder = Path(sysconfig.get_paths()["stdlib"])
        named = {*sys.builtin_module_names, *(path.name.partition(".")[0] for path in (*folder.glob("*"), *folder.glob("lib-dynload/*")))}
    return frozenset(named) | _ELSEWHERE


def asks_for(name: str, text: str) -> bool:
    """Whether a dependency file's text asks for a package, by the name code imports it by, or one like it: yaml, in
    "PyYAML==6.0"."""
    short, plain = _plain(name), _plain(text)
    return short in plain or any(_plain(other) in plain for other in _ALIASES.get(short, "").split())


def _plain(text: str) -> str:
    return re.sub(r"[-_.]", "", text).lower()


def _packages(root: Path, files: Iterable[str], own: set[str]) -> tuple[set[str], set[str]]:
    """The packages these files can't be loaded without, and every one they import (uses.packages)."""
    needed: set[str] = set()
    known: set[str] = set()
    for rel in list(files)[:2000]:
        tree = _tree(root / rel)
        if tree is not None:
            to_load, every = uses.packages(tree)
            needed |= to_load
            known |= every
    return needed - own - _standard() - _HOSTS, known
