"""Your project's files, as the code llmproof runs finds them.

For all that code can tell, it runs in your project's folder and each file is where it is. But nothing it does reaches a file of
yours: what it changes, it changes in a copy, which is what it finds there from then on, and every call starts again from your
files as they are. The old version of your code finds each file the change touched as the old commit has it, the modules it
imports among them. Files of secrets are there for neither version (_PRIVATE).

This stops what your code does by accident, such as saving its data when llmproof calls it on made-up input. It is no security
boundary, as --isolate is: a library written in C that opens files itself still reaches them.

llmproof copies this file next to its harness, which loads it, so it too uses only the standard library.
"""

from __future__ import annotations

import builtins
import errno
import functools
import importlib
import importlib.machinery
import io
import itertools
import json
import os
import re
import shutil
import stat
import sys
import sysconfig
import threading
import types
import typing
import urllib.parse

# os's functions that only look at a file, those that change one, and the others
_LOOKS = ("stat", "lstat", "access", "readlink", "getxattr", "listxattr", "statvfs", "pathconf")
_ALTERS = ("truncate", "chmod", "chown", "utime", "lchmod", "lchown", "chflags", "lchflags", "setxattr", "removexattr")
_MAKES = ("mkdir", "mkfifo", "mknod")
_OTHERS = ("open", "listdir", "scandir", "rmdir", "remove", "unlink", "rename", "replace", "link", "symlink", "getcwd", "getcwdb",
           "chdir", "fchdir")
# Python's own, as they are before install() puts others in their places. What llmproof does itself, it does with these.
real: typing.Any = types.SimpleNamespace(
    file=io.open, **{name: getattr(os, name) for name in (*_LOOKS, *_ALTERS, *_MAKES, *_OTHERS) if hasattr(os, name)})

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
_LARGEST = 20_000_000  # bytes: a bigger file isn't copied for the code to change, which it then can't
MOST_FILES, MOST_HELD = 10, 20_000  # of the files a call changed, how many its record holds, and how many bytes of each (contents)
# How a file starts that says when it was made, or how: a zip (.xlsx, .docx), gzip, a PDF, a database, a picture, a pickle
_SEALED = (b"PK\x03\x04", b"\x1f\x8b", b"%PDF", b"SQLite format 3\x00", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"\x80\x02", b"\x80\x03",
           b"\x80\x04", b"\x80\x05")
# Files of secrets stay out of the code's sight, as variables that look like secrets do (sandbox.scrub), unless git keeps them
_PRIVATE = re.compile(r"(?:^|/)(?:\.env[^/]*|\.netrc|\.pypirc|\.npmrc|\.git-credentials|id_[a-z0-9]+|"
                      r"[^/]*\.(?:pem|key|p12|pfx|jks|keystore)|[^/]*(?:credential|secret)[^/]*|"
                      r"\.(?:ssh|aws|azure|gnupg|kube|docker)/.*)$", re.IGNORECASE)
_MODULES = (".py", ".pyc", ".pyd", ".so")
# Folders whose contents your code's results shouldn't rest on: what tools keep there changes from one run to the next
_APART = frozenset({".git", ".hg", ".svn", ".llmproof", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
                    ".ruff_cache", ".tox", ".nox", ".venv", "venv"})


def _key(path: str) -> str:
    """A path as the system tells one from another: Windows and macOS ignore case."""
    key = path.lower() if sys.platform == "darwin" else os.path.normcase(path)
    return key if len(key) == len(path) else path


_INSTALLED = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)
_STDLIB = tuple({_key(sysconfig.get_paths()[name]) + os.sep for name in ("stdlib", "platstdlib")})
_HERE = _key(os.path.dirname(os.path.abspath(__file__)))
_DEVICE = re.compile(r"\\\\(?:\.|\?\\pipe)\\|(?:.*[\\/])?(?:nul|con|aux|prn|conin\$|conout\$|(?:com|lpt)\d):?$" if os.name == "nt"
                     else r"/dev/(?!shm/)|/proc/|/sys/", re.IGNORECASE)
# Those your code opens: what is never full and always empty, the terminal, and to read, what the system says of itself. No serial
# port, disk or camera, nor another program's pipe
_OPENED = re.compile(r"(?:\\\\\.\\|.*[\\/])?(?:nul|con|conin\$|conout\$):?$" if os.name == "nt" else
                     r"/dev/(?:null|zero|full|u?random|tty|ptmx|std(?:in|out|err)|(?:fd|pts)/\d+)$", re.IGNORECASE)
# What changes a file, as Python's audit events name it, and where each says which: what no function here stands in for (a
# function another module took before, io.FileIO) is refused outside llmproof's own folder
_CHANGES = {"open": (0,), "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.rename": (0, 1), "os.link": (0, 1),
            "os.symlink": (1,), "os.truncate": (0,), "os.chmod": (0,), "os.chown": (0,), "os.utime": (0,), "os.chflags": (0,),
            "os.setxattr": (0,), "os.removexattr": (0,), "sqlite3.connect": (0,), "_winapi.CopyFile2": (1,),
            "_winapi.CreateJunction": (1,)}
_REGISTRY = ("winreg.CreateKey", "winreg.DeleteKey", "winreg.DeleteValue", "winreg.SetValue", "winreg.SaveKey", "winreg.LoadKey")
_ITSELF = {"follow_symlinks": False} if real.chmod in os.supports_follow_symlinks else {}
REFUSED = "llmproof keeps the code it runs from changing your files"
_HANDED_DOWN = "llmproof-home.json"  # what gives a process your code starts with multiprocessing the same view
_trusted = threading.local()  # while Python is given an opener of the code's own, whose files are seen to one by one


def _inside(path: str, folder: str) -> str | None:
    """A full path as one inside a folder, with / between its parts, or None when it is elsewhere."""
    full, top = _key(path), _key(folder).rstrip(os.sep) + os.sep
    return path[len(top):].replace(os.sep, "/") if full.startswith(top) else None


def _in_full(name: str) -> bool:
    """Whether a path, as View._called names it, is one outside your project and your home folder."""
    return os.path.isabs(name) or name[1:2] == ":"


def _there(path: str) -> bool:
    try:
        real.lstat(path)
    except (OSError, ValueError):
        return False
    return True


def _is_link(path: str | None) -> bool:
    try:
        return path is not None and stat.S_ISLNK(real.lstat(path).st_mode)
    except (OSError, ValueError):
        return False


def _is_plain(path: str) -> bool:
    """Whether a file with something to copy is there: no folder, no pipe, no link that leads nowhere."""
    try:
        return stat.S_ISREG(real.stat(path).st_mode)
    except (OSError, ValueError):
        return False


def _is_folder(path: str, itself: bool = False) -> bool:
    """Whether a folder is there. itself: never a link to one."""
    try:
        return stat.S_ISDIR((real.lstat if itself else real.stat)(path).st_mode)
    except (OSError, ValueError):
        return False


def _alike(one: str, other: str | None) -> bool:
    """Whether two files hold the same, whatever that is."""
    if other is None or real.stat(one).st_size != real.stat(other).st_size:
        return False
    with real.file(one, "rb") as first, real.file(other, "rb") as second:
        while True:
            data = first.read(1 << 20)
            if data != second.read(1 << 20):
                return False
            if not data:
                return True


def _copy(source: str, target: str, whole: bool = True) -> None:
    """A file as it is, or only its mode (whole=False)."""
    info = real.stat(source)
    with real.file(target, "wb") as kept:
        if whole:
            with real.file(source, "rb") as found:
                shutil.copyfileobj(found, kept, 1 << 20)
        mode = os.fstat(kept.fileno()).st_mode
    if whole:
        real.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    if mode != info.st_mode:
        real.chmod(target, stat.S_IMODE(info.st_mode))


def _clear(path: str) -> None:
    """Remove a file or a folder of llmproof's own, as far as it can be: what the code still holds open goes later."""
    try:
        return real.unlink(path)
    except OSError:
        pass
    try:
        if stat.S_ISDIR(real.lstat(path).st_mode):
            for entry in list(real.scandir(path)):
                _clear(entry.path)
            real.rmdir(path)
        else:
            real.chmod(path, stat.S_IREAD | stat.S_IWRITE, **_ITSELF)
            real.unlink(path)
    except OSError:
        pass


def _caller() -> types.FrameType | None:
    """The code that called what is in this file."""
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    return frame


def _of(frame: types.FrameType | None, *packages: str) -> bool:
    """Whether it is code of one of these packages."""
    return frame is not None and str(frame.f_globals.get("__name__")).partition(".")[0] in packages


def private(rel: str) -> bool:
    """Whether a file's path, from your project's folder or from ~, says that it holds secrets."""
    return bool(_PRIVATE.search(rel)) and not rel.endswith(_MODULES)


class _StandIn:
    """What is called in the place of a function of Python's own that is written in C. Like one, it is no method of a class that
    holds it (class Store: _open = open)."""

    def __init__(self, module: str, original: typing.Callable, function: typing.Callable):
        functools.update_wrapper(self, original)
        self.__module__, self._function = module, function  # where it is, for pickle to find it

    def __call__(self, *args, **kwargs):
        __tracebackhide__ = True
        return self._function(*args, **kwargs)

    def __repr__(self) -> str:
        return repr(self.__wrapped__)  # type: ignore[attr-defined]

    def __reduce__(self):
        return self.__name__  # type: ignore[attr-defined]


class _Asked(typing.NamedTuple):
    """A file or a folder the code names: as it gave it (text or bytes), as text, and in full."""

    given: str | bytes
    text: str
    full: str


class _Entry:
    """What os.scandir gives for one thing in a folder, by the path the code asked for the folder by."""

    __slots__ = ("name", "path", "_place", "_entry")

    def __init__(self, name, path, place: str, entry=None):
        self.name, self.path, self._place, self._entry = name, path, place, entry

    def __fspath__(self):
        return self.path

    def __repr__(self) -> str:
        return f"<DirEntry {self.name!r}>"

    def stat(self, *, follow_symlinks: bool = True):
        if self._entry is not None:
            return self._entry.stat(follow_symlinks=follow_symlinks)
        return (real.stat if follow_symlinks else real.lstat)(self._place)

    def _is(self, kind, follow_symlinks: bool) -> bool:
        try:
            return kind(self.stat(follow_symlinks=follow_symlinks).st_mode)
        except FileNotFoundError:
            return False

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return self._is(stat.S_ISDIR, follow_symlinks)

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return self._is(stat.S_ISREG, follow_symlinks)

    def is_symlink(self) -> bool:
        return self._is(stat.S_ISLNK, False)

    def is_junction(self) -> bool:
        return self._entry is not None and hasattr(self._entry, "is_junction") and self._entry.is_junction()

    def inode(self) -> int:
        return self._entry.inode() if self._entry is not None else real.lstat(self._place).st_ino


class _Listing:
    """What os.scandir gives: its entries one by one, and something to close."""

    def __init__(self, entries):
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def __enter__(self):
        return self

    def __exit__(self, *error) -> None:
        self.close()

    def close(self) -> None:
        self._entries = iter(())


class View:
    """What stands where, for the code that runs in this process."""

    def __init__(self, home: dict, ask: typing.Callable):
        self.root, self.folders = home["root"], home["folders"]  # where the code runs, and where its imports start from
        self.alias = os.path.realpath(self.root)  # the same folder, by a name the code may have for it
        self.workspace = [home["workspace"], os.path.realpath(home["workspace"])]  # llmproof's own folder: written to as it is
        self.home = os.path.expanduser("~")
        self.shared = frozenset(_key(rel) for rel in home.get("shared") or ())  # kept by git, whatever its name says
        self.withheld: set[str] = set()  # what the old commit has and llmproof has no copy of
        self.base = home.get("base") or ""  # a copy of the old commit, for the old version
        self.ask = ask  # notes what the code asks for: (kind, name, whether it went without)
        self.loading = False  # as the module loads, what a package it uses writes outside your project is its own cache
        self.others = False  # whether the code has a process of its own running: neither sees what the other changes
        self.family = False  # whether it has started any. Each writes down which files it changes, in a file
        self.told: str | None = None  # of its own (None in the process that llmproof started, which reads them)
        self.read: dict[str, int] = {}  # and how much of each this one had read as the call started
        self.from_here = False  # whether the code asked which folder it runs in
        self.cwd = self.root
        self.at: dict[str, tuple[str | None, str]] = {}  # path -> where what the code finds there is (None: nothing), the path
        self.made: set[str] = set()  # the paths the code itself changed something at
        self.through: list[str] = []  # what this call changed through a link of yours that it then removed
        self.links: dict[str, str | bytes] = {}  # where a link the code made is kept -> what it leads to, as the code gave it
        self.descriptors: dict[int, str] = {}  # an open folder -> its path
        self.empty: set[str] = set()  # databases that were not there, and that asking for them made
        self.big: set[str] = set()  # those too big to copy, which the code can only read
        self.said: dict[str, str] = {}  # a path in full -> as this call last gave it
        self.inner = ""  # the folder inside your project, one its imports start from, that this call found a file in by its name
        self.needed: dict[str, None] = {}  # what this call read, removed, listed or asked about of your project, by its path there
        self.taken: list[str] = []  # what this call goes without, to see what the code does then (take)
        self.sought = False  # whether it looked for any of that
        self.programs: typing.Any = None  # the programs the code asked for, none of which started (_programs.Programs)
        self.sees: typing.Any = None  # what refuses a socket an address of your machine's or another's (_programs.sees)
        self.copies = os.path.join(real.getcwd(), f"files-{os.getpid()}")  # llmproof's folder for them, with
        if home.get("child"):
            self.tells()
        self.numbers, self.first = itertools.count(1), 1  # a number before each name, and the first of this call's
        self.new: list[str] = []  # what this call made there
        self.sockets: set[str] = set()  # and the sockets the code made, each in a folder of their own (socket)
        self.kept: set[str] = set()  # the folders there that are made
        if self.base:
            self._as_it_was(home["touched"], home.get("withheld") or ())
        self.settle()

    # ---------------------------------------------------------------- the start of each call

    def settle(self) -> None:
        """The module has loaded: each call starts from how that left your files."""
        self.loading = self.moved = False
        self._start = dict(self.at), set(self.made), self.cwd
        self.first, self.new = next(self.numbers), []

    def again(self) -> None:
        """A call starts, from your files as they are and as the module left them."""
        at, made, self.cwd = self._start
        for place in self.new:
            _clear(place)
        self.others = self.others and bool(sys.modules["multiprocessing"].active_children())
        self.read = {name: len(told) for name, told in self.theirs().items()}
        if self.moved:
            self.at, self.made, self.moved = dict(at), set(made), False
        self.first, self.new = next(self.numbers), []
        self.said.clear()
        self.needed.clear()
        self.through.clear()
        self.inner, self.taken, self.sought = "", [], False

    def take(self, rel: str) -> None:
        """This call finds nothing at this path of your project's: no file, or no folder and nothing that is in it."""
        full = os.path.normpath(os.path.join(self.root, rel))
        self.drop(full)
        self.put(full, None)
        self.taken.append(_key(full))

    def without(self, full: str) -> bool:
        """Whether it is something this call goes without."""
        return any(_key(full) == path or _key(full).startswith(path + os.sep) for path in self.taken)

    def needs(self, full: str, place: str | None) -> None:
        """Note that what this call does may rest on what your project has here: a file it reads or removes, a folder it lists,
        or either where it asks whether it is there."""
        rel = _inside(full, self.root)
        if rel and place is not None and not rel.endswith(_MODULES) and not self.installed(full) and \
                _there(self.stand_in(full, self._start[0]) or ""):  # and not one that the call itself made
            self.needed[rel] = None

    def fresh(self, name: str) -> str:
        """A path for something of this name that this call makes, in llmproof's own folder."""
        self._keep(self.copies)
        if len(name) > 200:  # a number before it would make it longer than a name can be
            self.new.append(os.path.join(self.copies, f"{next(self.numbers)}-"))
            self._keep(self.new[-1])
            return os.path.join(self.new[-1], name)
        self.new.append(os.path.join(self.copies, f"{next(self.numbers)}-{name}"))
        return self.new[-1]

    def ours(self, place: str) -> bool:
        """Whether it is one that this call made."""
        if place in self.sockets:
            return True
        rel = _inside(place, self.copies)
        return rel is not None and int(rel.partition("-")[0]) >= self.first

    def starts_another(self) -> None:
        """The code starts a process of its own, which has copies of its own. So whatever either finds in a file from now on may
        be for want of what the other did there, as may what the new one finds where this call changed something already."""
        self.others = True
        self.family = True
        for key, (place, full) in list(self.at.items()):
            if self._start[0].get(key) != (place, full):
                self.keeps_back(full, "shared file")

    def in_another(self) -> None:
        """This is a process the code forked: what it changes, it changes in a folder of its own."""
        self.copies, self.new = f"{self.copies}-{os.getpid()}", []
        self.kept.clear()
        self.tells()

    def tells(self) -> None:
        """This is a process the code started: it writes down which files it changes."""
        self.told = os.path.join(os.path.dirname(self.copies), f"changed-{os.getpid()}")

    def theirs(self) -> dict[str, list[str]]:
        """Which files each process that the code has started changed, as it wrote them down."""
        found = {}
        for entry in list(real.scandir(os.path.dirname(self.copies))) if self.family else ():
            if entry.name.startswith("changed-"):
                with real.file(entry.path, encoding="utf-8") as file:
                    found[entry.name] = [json.loads(line) for line in file if line.endswith("\n")]
        return found

    def changed(self) -> list[str]:
        """The files and folders the call changed, made or removed: from your project's folder, from ~, or in full. Not one it
        made and removed again, unless a process of its own did."""
        theirs = {path for name, told in self.theirs().items() for path in told[self.read.get(name, 0):]}
        return [self._called(path) for path in sorted({*self._altered(), *self.through, *theirs})]

    def _altered(self) -> list[str]:
        """The same by their paths in full, and none that lies in another of them, unless that was a link: the folder it led to is still
        there."""
        if not self.moved:
            return []
        start = self._start[0]
        paths = [full for _, (place, full) in sorted(self.at.items()) if place != self.stand_in(full, start) and not self.without(full)
                 and (place is not None and _there(place) or _there(self.stand_in(full, start) or ""))]
        folders = [path for path in paths if not _is_link(self.stand_in(path, start))]
        return [path for path in paths if not any(_inside(path, folder) for folder in folders)]

    def contents(self) -> dict[str, list]:
        """What the call left in each file that it changed, by the name changed() gives it, those in a folder it made one by one:
        ["text", it], ["bytes", it in hex], ["gone"] for one it removed, ["folder"] for an empty one it made, ["link", name] for a link to
        what has that name, and ["other"] for one whose contents no test compares: too big, of secrets, or of a kind that says when it was
        made (_SEALED). Not a file that holds what it held before, nor one outside your project and your home folder. ``stood`` names
        those that were there before the call."""
        found: dict[str, list] = {}
        self.stood: list[str] = []

        def hold(full: str) -> None:
            name, place, was = self._called(full), self.stand_in(full), self.stand_in(full, self._start[0])
            if len(found) >= MOST_FILES or _in_full(name):
                return
            if place is not None and place not in self.links and _is_folder(place):
                stood = was is not None and _is_folder(was)
                inner = self.entries(full)
                for one in {**inner, **(self.entries(full, self._start[0]) if stood else {})}:
                    hold(os.path.join(full, one))
                if not inner and not stood:
                    found[name] = ["folder"]
                return
            now = self._leads(full, place) if place in self.links else \
                self._held(full, place) if place is not None and _there(place) else ["gone"]
            if was is None or not _is_plain(was) or self._held(full, was) != now or now == ["other"] and not _alike(was, place):
                found[name] = now
                if was is not None and _there(was):
                    self.stood.append(name)

        for path in self._altered():
            hold(path)
        return found

    def _leads(self, full: str, place: str) -> list:
        """Where a link that the code made leads to (contents)."""
        name = self._called(os.path.normpath(os.path.join(os.path.dirname(full), os.fsdecode(self.links[place]))))
        return ["other"] if _in_full(name) else ["link", name]

    def _held(self, full: str, place: str) -> list:
        """What a file holds (contents)."""
        try:
            with real.file(place, "rb") as file:
                data = file.read(MOST_HELD + 1)
        except OSError:
            return ["other"]
        if len(data) > MOST_HELD or data.startswith(_SEALED) or self.private(full):
            return ["other"]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return ["bytes", data.hex()]
        return ["bytes", data.hex()] if "\0" in text else ["text", text.replace("\r\n", "\n").replace("\r", "\n")]

    def _called(self, full: str) -> str:
        for folder, start in ((self.root, ""), (self.home, "~/")):
            rel = _inside(full, folder)
            if rel is not None:
                return start + rel
        return full.replace(os.sep, "/")

    # ---------------------------------------------------------------- where things are

    def _as_it_was(self, touched: list, withheld) -> None:
        """Put each file the change touched back as the old commit has it."""
        kept = []
        for rel in sorted(touched):
            full, then = os.path.normpath(os.path.join(self.root, rel)), os.path.normpath(os.path.join(self.base, rel))
            if _there(then):
                kept.append((full, then))
            else:
                self.at[_key(full)] = None, full
                if rel in withheld:
                    self.withheld.add(_key(full))
        for _, added_file in list(self.at.values()):  # a folder of nothing but what the change added wasn't there
            folder = os.path.dirname(added_file)
            while (rel := _inside(folder, self.root)) and _key(folder) not in self.at and \
                    not _is_folder(os.path.join(self.base, rel)) and self._all_new(folder):
                self.at[_key(folder)] = None, folder
                folder = os.path.dirname(folder)
        for full, then in kept:
            while not _is_folder(os.path.dirname(full)):  # its folder went with it
                full, then = os.path.dirname(full), os.path.dirname(then)
            self.at[_key(full)] = then, full

    def _all_new(self, folder: str) -> bool:
        for entry in itertools.islice(real.scandir(folder), 1000):
            if entry.name != "__pycache__" and self.at.get(_key(entry.path), ("",))[0] is not None and \
                    not (entry.is_dir(follow_symlinks=False) and self._all_new(entry.path)):
                return False
        return True

    def reach(self, path, dir_fd=None, itself: bool = False) -> _Asked | None:
        """What the code names, or None for what is no file: a number, a device, or what Python itself refuses. itself: a link,
        rather than what it leads to."""
        try:
            given = os.fspath(path)
        except TypeError:
            return None
        text = os.fsdecode(given)
        if not text or "\0" in text or _DEVICE.match(text) or dir_fd is not None and dir_fd not in self.descriptors:
            return None
        full = self.full(text if dir_fd is None else os.path.join(self.descriptors[dir_fd], text))
        return _Asked(given, text, self.follow(full, itself) if self.links else full)

    def keeps_from(self, path, writes: bool) -> None:
        """Refuse to open a device of your machine's, as where there is none."""
        text = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
        if _DEVICE.match(text) and not _OPENED.match(text) and (writes or not text.startswith(("/proc/", "/sys/"))):
            self.ask("device", f"the device {text}", True)
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)

    def follow(self, full: str, itself: bool) -> str:
        """A path with each link the code made on the way replaced by what it leads to."""
        for _ in range(40):  # as many as the system itself follows
            path, rest = (os.path.dirname(full), [os.path.basename(full)]) if itself else (full, [])
            while self.at.get(_key(path), ("",))[0] not in self.links:
                path, name = os.path.split(path)
                if not name:
                    return full
                rest.append(name)
            leads = os.fsdecode(self.links[str(self.at[_key(path)][0])])
            full = os.path.normpath(os.path.join(os.path.dirname(path), leads, *reversed(rest)))
        return full

    def full(self, path: str) -> str:
        """A path in full: from the folder the code runs in, your project's, or from one its imports start from where your
        project has it only there (src/data.json, for "data.json")."""
        if path.startswith("\\\\?\\") and path[5:6] == ":":
            path = path[4:]
        full = os.path.normpath(os.path.join(self.cwd, path))
        if self.alias != self.root and (rel := _inside(full, self.alias)) is not None:
            return os.path.join(self.root, *rel.split("/"))
        if os.path.isabs(path) or self.cwd != self.root or len(self.folders) < 2:
            return full
        spots = {os.path.normpath(os.path.join(folder, path)): folder for folder in self.folders}
        found = [spot for spot in spots if self.found(spot) is not None] or \
            [spot for spot in spots if os.path.dirname(path) and self.is_folder(os.path.dirname(spot))]
        if not found or found[0] == full:
            return full
        self.inner = self._called(spots[found[0]])
        return found[0]

    def stand_in(self, full: str, at: dict | None = None) -> str | None:
        """Where what the code finds at a path is: there, or in a copy, or in the old commit's; None where nothing is."""
        at, path = self.at if at is None else at, full
        rest: list[str] = []
        while at:
            found = at.get(_key(path))
            if found is not None:
                return found[0] if found[0] is None or not rest else os.path.join(found[0], *reversed(rest))
            path, name = os.path.split(path)
            if not name:
                break
            rest.append(name)
        return full

    def found(self, full: str) -> str | None:
        place = self.stand_in(full)
        return None if place is None or not _there(place) or not self.direct(place) and self.private(place) else place

    def is_folder(self, full: str) -> bool:
        place = self.stand_in(full)
        return place is not None and _is_folder(place)

    def private(self, full: str) -> bool:
        rel = _inside(full, self.root)
        if rel is None:
            rel = _inside(full, self.home)
        elif _key(rel) in self.shared:
            return False
        return rel is not None and private(rel) and not self.installed(full)

    @staticmethod
    def installed(full: str) -> bool:
        """Whether it is a package's own, or Python's."""
        return any(part in full for part in _INSTALLED) or _key(full).startswith(_STDLIB)

    def direct(self, full: str) -> bool:
        """Whether it is in llmproof's own folder, where the code's temporary files go too: changed as it is."""
        return any(_inside(full, folder) is not None for folder in self.workspace)

    def asks(self) -> bool:
        """Whether it is your own code that asks: the nearest code that is neither Python's own nor llmproof's."""
        frame: types.FrameType | None = sys._getframe(1)
        while frame is not None:
            name = frame.f_code.co_filename
            if not name.startswith("<frozen") and _key(os.path.dirname(name)) != _HERE:
                if any(part in name for part in _INSTALLED):
                    return False
                if _inside(name, self.root) is not None:
                    return True
                if not _key(name).startswith(_STDLIB):
                    return False
            frame = frame.f_back
        return False

    @property
    def source(self) -> str:
        """This file, as a traceback names it."""
        return __file__

    def is_yours(self, filename: str) -> bool:
        """Whether a frame of a traceback runs code of your project's."""
        return _inside(filename, self.root) is not None and not self.installed(filename) and not self.is_pythons(filename)

    @staticmethod
    def is_llmproofs(filename: str) -> bool:
        """Whether it runs llmproof's own code."""
        return _key(os.path.dirname(filename)) == _HERE

    @staticmethod
    def is_pythons(filename: str) -> bool:
        """Whether a frame of a traceback runs Python's own library, some of which is frozen into it."""
        return filename.startswith("<frozen ") or \
            _key(filename).startswith(_STDLIB) and not any(part in filename for part in _INSTALLED)

    def has_module(self, name: str) -> bool:
        """Whether a folder your imports start from has a module, or a package, of this name."""
        return any(self.found(os.path.join(folder, f"{name}.py")) is not None or
                   self.is_folder(inside := os.path.join(folder, name)) and any(e.endswith(".py") for e in self.entries(inside))
                   for folder in self.folders)

    def has(self, name: str) -> bool:
        """Whether something is at a path, named as note() names it."""
        return self.found(os.path.normpath(os.path.join(self.root, os.path.expanduser(name)))) is not None

    def made_it(self, path) -> bool:
        """Whether the code itself made this file, or removed it."""
        return _key(self.full(os.fsdecode(path))) in self.made

    # ---------------------------------------------------------------- what the code asked for

    def place(self, path, full: str | None = None) -> tuple[str, str] | None:
        """What the code calls a file or a folder, alike for both versions: ("file", its path from your project's folder),
        whether written so or made from the folder the code runs in; ("project file", that path), for one named by where the
        code is; ("file", ~/its path, or the whole of it) for any other. None in the temporary folder, where what is missing is
        the code's own doing."""
        text = os.fsdecode(path)
        full = self.full(text) if full is None else full
        if self.direct(full) or _DEVICE.match(text):
            return None
        if not os.path.isabs(text) and self.cwd == self.root:
            return "file", os.path.normpath(text).replace(os.sep, "/")
        rel = "." if _key(full) == _key(self.root) else _inside(full, self.root)
        if rel is not None:
            return "file" if self.from_here or not os.path.isabs(text) else "project file", rel
        return "file", self._called(full)

    def note(self, asked: _Asked, there: bool, missed: bool = False, inside: bool = False) -> None:
        """Note what the code asks for: what isn't there, and what it takes from the folder it runs in, which is only what
        llmproof goes by. missed: it is there, and llmproof keeps it back. inside: it asks what a folder holds."""
        self.said[asked.full] = asked.text
        if self.taken and not there and self.without(asked.full):
            self.sought = True
            return
        place = None if asked.text.endswith(_MODULES) else self.place(asked.text, asked.full)
        if place is None or place[1] == ".":
            return
        kind, name = place
        if missed or self.others and (inside or not there or not self.is_folder(asked.full)):  # that a folder is there is no news
            self.ask("kept file" if missed else "shared file", name, True)
        elif not there or kind == "file" and not os.path.isabs(name) and name[:2] != "~/":
            self.ask(kind, name)

    def keeps_back(self, full: str, kind: str = "kept file") -> None:
        """Note that the code goes without something here, or without what it holds, by llmproof's doing: it keeps it back
        ("kept file"), or each process has a copy of its own ("shared file")."""
        place = self.place(self.said.get(full, full), full)
        if place is not None:
            self.ask(kind, place[1], True)

    def look(self, asked: _Asked, inside: bool = False) -> str | None:
        """Where to look at what the code names, or at what it holds (inside), and None where there is nothing for it."""
        place = self.found(asked.full)
        kept_back = place is None and (_key(asked.full) in self.withheld or
                                       self.stand_in(asked.full) == asked.full and _there(asked.full))
        self.note(asked, place is not None, missed=kept_back, inside=inside)
        return place

    def watch(self, full: str, there: bool, inside: bool = False, fails: bool = True) -> None:
        """The code looks at a file or a folder, or at what a folder holds (inside): a program it asked for, which never started,
        may have been to make that, or to change it (_programs.Programs.looks_at). Not where Python's own library looks on the way
        to making something there, or to removing it. fails: where nothing is there, what the code does fails."""
        if self.programs is None or not self.programs.writer or self.taken and self.without(full):
            return
        frame = _caller()
        while _of(frame, "genericpath", "posixpath", "ntpath"):
            frame = frame and frame.f_back
        name = frame.f_code.co_name if frame is not None else ""
        if (_of(frame, "shutil", "tempfile") or _of(frame, "os") and name == "makedirs") and (
                there or not fails and not name.startswith(("rmtree", "_rmtree"))):
            return
        self.programs.looks_at(full, there, inside)

    def missing(self, full: str) -> str:
        """A path where nothing is, in a folder that is there if this one's is: asked for, it fails as this one does."""
        folder, name = os.path.split(full)
        if self.is_folder(folder):
            self._keep(self.copies, os.path.join(self.copies, "0-missing"))
            return os.path.join(self.copies, "0-missing", name)
        while self.found(folder) is None and os.path.dirname(folder) != folder:
            folder = os.path.dirname(folder)
        file = self.found(folder) is not None and not self.is_folder(folder)  # where a folder would have to be
        return os.path.join(self.like(folder) if file else os.path.join(self.copies, "0-nowhere"), name)

    def like(self, full: str) -> str:
        """Something of the kind the code finds at a path, in a folder of its own, or a path where nothing is: to try a step on
        before the view takes it, for what the system refuses there it refuses here, in its own words."""
        place = self.found(full)
        if place is None and not self.is_folder(os.path.dirname(full)):
            return self.missing(full)
        made = self.fresh(os.path.basename(full))
        if place is not None and _is_folder(place, itself=True):
            real.mkdir(made)
            if self.entries(full):
                real.mkdir(os.path.join(made, "x"))
        elif place is not None and stat.S_ISLNK(real.lstat(place).st_mode):
            real.symlink("nowhere", made, target_is_directory=_is_folder(place))
        elif place is not None:
            _copy(place, made, whole=False)
        return made

    def tried(self, function: typing.Callable, *asked: _Asked, **kwargs) -> None:
        """Take a step on the like of what it is about. Raises what the step itself would."""
        __tracebackhide__ = True
        likes = [self.like(one.full) for one in asked]
        try:
            _call(function, asked, likes, **kwargs)
        finally:
            for made in likes:
                _clear(made)

    def _keep(self, *folders: str) -> None:
        for folder in folders:
            if folder not in self.kept:
                self.kept.add(folder)
                try:
                    real.mkdir(folder)
                except FileExistsError:
                    pass

    # ---------------------------------------------------------------- what the code changes

    def put(self, full: str, place: str | None) -> None:
        key = _key(full)
        self.at[key], self.moved = (place, full), True
        self.made.add(key)
        if self.told:
            with real.file(self.told, "a", encoding="utf-8") as file:
                file.write(json.dumps(full) + "\n")

    def drop(self, full: str) -> dict[str, str | None]:
        """Forget what stood in this folder, giving it back: {its path in the folder: where it was}."""
        top = _key(full) + os.sep
        found = [self.at.pop(key) for key in [key for key in self.at if key.startswith(top)]]
        if found and _is_link(self.stand_in(full, self._start[0])):
            self.through += [path for _, path in found]
        return {path[len(top):]: place for place, path in found}

    def own(self, full: str, keep: bool = True, beside: tuple = (), fresh: bool = False) -> str:
        """Where the code changes what is at a path: a copy, made now unless this call has one, which it finds there from then
        on. keep: with what is there now; else empty. beside: how the names end of what goes with it (a database's log).
        fresh: nothing is made there yet."""
        place = self.stand_in(full)
        if place is not None and self.ours(place) and not fresh:
            return place
        if not self.is_folder(os.path.dirname(full)):
            return self.missing(full)
        made = self.fresh(os.path.basename(full))
        for end in ("", *beside):
            here, there = made + end, self.found(full + end)
            if there is not None and not fresh and _is_plain(there):
                if keep and real.stat(there).st_size > _LARGEST:
                    self.keeps_back(full + end)
                    raise OSError(errno.EFBIG, "llmproof copies no file this big for the code it runs to change", full + end)
                _copy(there, here, whole=keep)
            if not end or there is not None:
                self.put(full + end, here)
            if end:
                self.new.append(here)
        return made

    def short(self) -> str:
        """A folder of llmproof's for sockets: the system makes one itself, and takes no path much longer than a hundred characters."""
        folder = os.path.join(self.workspace[0], "s")
        self._keep(folder)
        return folder

    def socket(self, path: str, binds: bool = False) -> str:
        """Where the socket is that the code calls by this path. binds: it makes one there, which the code finds at that path."""
        asked = self.reach(path)
        there = asked and self.found(asked.full)
        if asked is None or not binds and there in (None, asked.full):
            return path
        if not binds:
            return typing.cast(str, there)
        if there is not None:
            raise OSError(errno.EADDRINUSE, os.strerror(errno.EADDRINUSE))
        if not self.is_folder(os.path.dirname(asked.full)):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
        if self.direct(asked.full):
            return path
        place = os.path.join(self.short(), f"{os.getpid()}-{next(self.numbers)}")
        self.new.append(place)
        self.sockets.add(place)
        self.put(asked.full, place)
        return place

    def to_write(self, asked: _Asked, create: bool, keep: bool, only_new: bool = False) -> str:
        """Where the code writes what it opens at a path."""
        if self.direct(asked.full):
            return asked.full
        there = self.look(asked)
        if there is None:
            return self.own(asked.full, keep) if create else self.missing(asked.full)
        if only_new or _is_folder(there):
            return self.like(asked.full)  # refused
        if not create:
            self.needs(asked.full, there)
        if not real.access(there, os.W_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), asked.given)
        return self.own(asked.full, keep)

    def move(self, source: str, target: str, place: str) -> None:
        moved = self.drop(source)
        self.drop(target)
        self.put(source, None)
        for rest, found in {"": place, **moved}.items():
            self.put(os.path.join(target, rest) if rest else target, found)

    def lets(self, full: str) -> bool:
        """Whether a change goes through: coverage's record of this process, or what an installed package keeps for itself
        outside your project as it loads (matplotlib's list of fonts)."""
        if _of(_caller(), "coverage"):
            return True
        return self.loading and _inside(full, self.root) is None and not self.asks()

    def guard(self, event: str, args: tuple) -> None:  # pragma: no cover - the audit hook
        """Refuse a change to a file outside llmproof's own folder that none of the functions here stands in for."""
        if event in _REGISTRY:
            self.ask("device", "the Windows registry", True)
            raise PermissionError(errno.EACCES, "llmproof keeps the code it runs from changing the Windows registry")
        if event in ("socket.connect", "socket.sendto", "socket.sendmsg") and self.sees is not None:
            self.sees(event, *args)
        if event not in _CHANGES or getattr(_trusted, "now", False) or \
                event == "open" and not (isinstance(args[2], int) and args[2] & _WRITES):
            return
        for path in [args[n] for n in _CHANGES[event]]:
            if not isinstance(path, (str, bytes, os.PathLike)):
                continue  # a file that is open already
            text = os.fsdecode(path)
            full = os.path.normpath(os.path.join(real.getcwd(), text))
            if not text or text == ":memory:" or _DEVICE.match(text) or self.direct(full) or _is_folder(full) and event == "open":
                continue
            frame: types.FrameType | None = sys._getframe(1)
            while frame is not None and not _of(frame, "coverage"):
                frame = frame.f_back
            if frame is None and not self.lets(full):
                self.note(_Asked(text, text, full), there=True, missed=True)
                raise PermissionError(errno.EACCES, REFUSED, text)

    # ---------------------------------------------------------------- folders

    def entries(self, full: str, at: dict | None = None) -> dict[str, _Entry]:
        """{name: what is there} for each thing the code finds in a folder. Raises as listing it does."""
        at = self.at if at is None else at
        folder = self.stand_in(full, at)
        found = {} if folder is None else {entry.name: _Entry(entry.name, "", entry.path, entry) for entry in real.scandir(folder)}
        key = _key(full)
        ours = [(place, os.path.basename(path)) for held, (place, path) in at.items() if os.path.dirname(held) == key != held]
        for place, name in ours:
            there = "" if place is None or not _there(place) else place
            for other in [other for other in found if _key(other) == _key(name)]:
                if other != name or not there:
                    del found[other]
            if there:
                found[name] = _Entry(name, "", there)
        if ours and os.name == "nt":  # Windows lists a folder by name
            return dict(sorted(found.items(), key=lambda item: item[0].upper()))
        return found

    def listed(self, asked: _Asked) -> dict[str, _Entry]:
        """A folder's entries, less what llmproof keeps back. pytest, which looks for the proofs in one of _APART, finds them."""
        there = self.look(asked, inside=True) is not None
        self.watch(asked.full, there, inside=True)
        if not there:
            real.listdir(self.missing(asked.full))  # raises
        rel = _inside(asked.full, self.root)
        if rel is not None and not self.installed(asked.full + os.sep) and not _of(_caller(), "_pytest") and (
                _APART.intersection(rel.split("/")) or _there(os.path.join(asked.full, "pyvenv.cfg"))):
            self.note(asked, there=True, missed=True)
            return {}
        found = self.entries(asked.full)
        self.needs(asked.full, self.stand_in(asked.full))
        self.sought = self.sought or any(os.path.dirname(path) == _key(asked.full) for path in self.taken)
        for name in [name for name in found if self.private(os.path.join(asked.full, name))]:
            path = os.path.join(asked.full, name)
            if self.stand_in(path) == path:
                self.note(_Asked(path, os.path.join(asked.text, name), path), there=True, missed=True)
                del found[name]
        return found


def _call(function, asked, places, *args, **kwargs):
    """The function on what stands at a path, or at two: an error names each as the code gave it."""
    __tracebackhide__ = True
    asked, places = (asked, places) if isinstance(places, list) else ((asked,), [places])
    try:
        return function(*places, *args, **kwargs)
    except OSError as error:
        if error.filename is not None:
            error.filename = asked[0].given
        if error.filename2 is not None:
            error.filename2 = asked[-1].given
        raise


def _looks(view: View, function: typing.Callable, itself: bool = False) -> typing.Callable:
    """What stands in for a function that only looks at a file or a folder. itself: at a link, not at what it leads to."""
    def look(path, *args, dir_fd=None, **kwargs):
        __tracebackhide__ = True
        asked = view.reach(path, dir_fd, itself or kwargs.get("follow_symlinks") is False)
        if asked is None:
            return function(path, *args, **({} if dir_fd is None else {"dir_fd": dir_fd}), **kwargs)
        there = view.look(asked)
        view.watch(asked.full, there is not None, fails=False)
        if not itself:
            view.needs(asked.full, there)
        return _call(function, asked, there or view.missing(asked.full), *args, **kwargs)
    return look


def _functions(view: View) -> dict[str, typing.Callable]:
    """{name: what stands in for os's function of that name}"""
    found: dict[str, typing.Callable] = {}
    makers = [getattr(real, name) for name in _MAKES if hasattr(real, name)]  # which find nothing where they make something

    def changes(function, itself: bool = False):
        """For a function that changes one path: what comes of it is step(the path, its arguments)."""
        def of(step):
            def change(path, *args, dir_fd=None, **kwargs):
                __tracebackhide__ = True
                asked = view.reach(path, dir_fd, itself or kwargs.get("follow_symlinks") is False)
                if asked is None:
                    return function(path, *args, **({} if dir_fd is None else {"dir_fd": dir_fd}), **kwargs)
                if view.found(asked.full) is None and function not in makers:
                    view.watch(asked.full, there=False)
                if view.direct(asked.full) or view.lets(asked.full):
                    return _call(function, asked, asked.full, *args, **kwargs)
                return step(asked, *args, **kwargs)
            return change
        return of

    def alters(function):
        @changes(function)
        def alter(asked, *args, **kwargs):
            __tracebackhide__ = True
            there = view.look(asked)
            if there is not None and _is_folder(there) and not view.ours(there):
                return None  # a folder's own mode or time: left as it is
            return _call(function, asked, view.missing(asked.full) if there is None else view.own(asked.full), *args, **kwargs)
        return alter

    def moves(function):
        def move(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
            __tracebackhide__ = True
            first, second = view.reach(src, src_dir_fd, itself=True), view.reach(dst, dst_dir_fd, itself=True)
            if first is None or second is None:
                return function(src, dst)
            if view.found(first.full) is None:
                view.watch(first.full, there=False)
            if view.direct(first.full) and view.direct(second.full) or view.lets(second.full):
                return _call(function, (first, second), [first.full, second.full])
            source = view.look(first)
            if _key(first.full) != _key(second.full) or source is None:
                view.tried(function, first, second)
            view.needs(first.full, source)
            if view.direct(second.full):
                if _is_folder(source):
                    shutil.copytree(first.full, second.full, dirs_exist_ok=True)
                else:
                    shutil.copy2(first.full, second.full)
                view.drop(first.full)
                return view.put(first.full, None)
            if view.direct(first.full):
                view.drop(second.full)
                return _call(function, (first, second), [source, view.own(second.full, fresh=True)])
            view.move(first.full, second.full, source)
        return move

    def lists(function, give):
        def listing(path="."):
            __tracebackhide__ = True
            asked = view.reach(path)
            if asked is None and isinstance(path, int) and path in view.descriptors:
                asked = _Asked("", "", view.descriptors[path])
            if asked is None:
                return function(path) if path is not None else listing()
            try:
                return give(asked, view.listed(asked))
            except OSError as error:
                error.filename = asked.given
                raise
        return listing

    def names(asked, entries):
        return [os.fsencode(name) for name in entries] if isinstance(asked.given, bytes) else list(entries)

    def scan(asked, entries):
        found = []
        for name, entry in entries.items():
            name = os.fsencode(name) if isinstance(asked.given, bytes) else name
            found.append(_Entry(name, os.path.join(asked.given, name), entry._place, entry._entry))
        return _Listing(found)

    def opens(path, flags, mode=0o777, *, dir_fd=None):
        __tracebackhide__ = True
        asked = view.reach(path, dir_fd)
        if asked is None:
            view.keeps_from(path, bool(flags & _WRITES))
        if asked is None or flags & _WRITES and view.lets(asked.full):
            return real.open(path, flags, mode, **({} if dir_fd is None else {"dir_fd": dir_fd}))
        if flags & _WRITES:
            place = view.to_write(asked, bool(flags & os.O_CREAT), keep=not flags & os.O_TRUNC, only_new=bool(flags & os.O_EXCL))
        else:
            place = view.look(asked) or view.missing(asked.full)
            view.watch(asked.full, view.found(asked.full) is not None)
            view.needs(asked.full, view.found(asked.full))
        opened = _call(real.open, asked, place, flags, mode)
        view.descriptors.pop(opened, None)
        if os.name != "nt" and stat.S_ISDIR(os.fstat(opened).st_mode):
            view.descriptors[opened] = asked.full
        return opened

    def makes(function):
        @changes(function, itself=True)
        def make(asked, *args, **kwargs):
            __tracebackhide__ = True
            place = view.own(asked.full) if view.look(asked) is None else view.like(asked.full)  # refused
            return _call(function, asked, place, *args, **kwargs)
        return make

    def removes(function):
        @changes(function, itself=True)
        def remove(asked):
            __tracebackhide__ = True
            there = view.look(asked)
            view.tried(function, asked)
            view.needs(asked.full, there)
            view.drop(asked.full)
            view.put(asked.full, None)
        return remove

    def links(function, soft: bool):
        def link(src, dst, *args, dir_fd=None, src_dir_fd=None, dst_dir_fd=None, **kwargs):
            __tracebackhide__ = True
            second = view.reach(dst, dir_fd if soft else dst_dir_fd, itself=True)
            source = view.reach(os.path.join(os.path.dirname(second.full), os.fsdecode(src)) if soft and second else src, src_dir_fd)
            if source is None or second is None or view.direct(second.full):
                return function(src, dst, *args, **kwargs)
            there = view.look(source)
            if not soft or view.found(second.full) is not None:
                view.tried(function, source._replace(given=os.fspath(src)), second)
            place = view.own(second.full)
            if not soft:
                return _copy(there, place)
            leads = view.missing(source.full) if there is None else view.like(source.full)  # what follows it is the view, not it
            _call(function, (source._replace(given=os.fspath(src)), second), [leads, place], *args, **kwargs)
            view.links[place] = os.fspath(src)
        return link

    reads = _looks(view, real.readlink, itself=True)

    def reads_link(path, *, dir_fd=None):
        __tracebackhide__ = True
        asked = view.reach(path, dir_fd, itself=True)
        place = None if asked is None else view.stand_in(asked.full)
        return view.links[place] if place in view.links else reads(path, dir_fd=dir_fd)

    def runs_in():
        if not _of(_caller(), "ntpath") and view.asks():  # whose realpath asks whatever the path is
            view.from_here = True
        return view.cwd

    def goes_to(path):
        __tracebackhide__ = True
        asked = view.reach(path)
        if asked is None and isinstance(path, int) and path in view.descriptors:
            asked = _Asked("", "", view.descriptors[path])
        if asked is None:
            return real.chdir(path)
        place = view.look(asked)
        if place is None:
            view.watch(asked.full, there=False)
        if place is None or not _is_folder(place):
            return _call(real.chdir, asked, place or view.missing(asked.full))  # refused
        view.cwd = asked.full

    found.update({name: _looks(view, getattr(real, name), itself=name == "lstat") for name in _LOOKS if hasattr(real, name)})
    found.update({name: alters(getattr(real, name)) for name in _ALTERS if hasattr(real, name)})
    found.update({name: makes(getattr(real, name)) for name in _MAKES if hasattr(real, name)})
    found.update(open=opens, listdir=lists(real.listdir, names), scandir=lists(real.scandir, scan),
                 rmdir=removes(real.rmdir), remove=removes(real.remove), unlink=removes(real.unlink), rename=moves(real.rename),
                 replace=moves(real.replace), readlink=reads_link, getcwd=runs_in,
                 getcwdb=lambda: os.fsencode(runs_in()), chdir=goes_to)
    if hasattr(real, "fchdir"):
        found["fchdir"] = goes_to
    for name, soft in (("link", False), ("symlink", True)):
        if hasattr(real, name):
            found[name] = links(getattr(real, name), soft)
    return found


def _opens(view: View) -> typing.Callable:
    """What stands in for open()."""
    def opens(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
        __tracebackhide__ = True
        asked = None if opener is not None or not isinstance(mode, str) else view.reach(file)
        if asked is None and isinstance(mode, str):
            view.keeps_from(file, any(c in mode for c in "wxa+"))
        writes = asked is not None and any(c in mode for c in "wxa+")
        if asked is None or writes and view.lets(asked.full):
            before, _trusted.now = getattr(_trusted, "now", False), opener is not None or writes
            try:
                return real.file(file, mode, buffering, encoding, errors, newline, closefd, opener)
            finally:
                _trusted.now = before
        if writes:
            place = view.to_write(asked, "r" not in mode, keep="w" not in mode, only_new="x" in mode)
        else:
            there = view.look(asked)
            view.watch(asked.full, there is not None)
            view.needs(asked.full, there)
            place = there or view.missing(asked.full)
        opened = _call(real.file, asked, place, mode, buffering, encoding, errors, newline, closefd)
        if place != asked.given:
            under = getattr(opened, "buffer", opened)
            getattr(under, "raw", under).name = asked.given
        return opened
    return opens


def _databases(view: View, sqlite3: typing.Any) -> typing.Callable:
    """What stands in for sqlite3.connect: SQLite opens its files itself, so a database is copied first, with its log."""
    connect = sqlite3.connect

    def connects(database, *args, **kwargs):
        __tracebackhide__ = True
        uri, query = kwargs["uri"] if "uri" in kwargs else len(args) > 6 and args[6], ""
        text = os.fsdecode(database) if isinstance(database, (str, bytes, os.PathLike)) else ""
        if uri and text.startswith("file:"):
            text, _, query = text[5:].partition("#")[0].partition("?")
            text = urllib.parse.unquote(re.sub(r"^//[^/]*(?=/)", "", text))
            text = text[1:] if os.name == "nt" and re.match(r"/[A-Za-z]:", text) else text
        asked = None if text == ":memory:" or "mode=memory" in query else view.reach(text)
        if asked is not None:
            view.watch(asked.full, view.found(asked.full) is not None)
        if asked is None or view.direct(asked.full) or view.lets(asked.full):
            return _trusting(connect, database, *args, **kwargs)
        place = view.place(asked.text, asked.full)
        if view.look(asked) is None and place is not None:
            view.empty.add(place[1])
        if place is not None and place[1] in view.empty:
            view.ask("database", place[1])
        there = view.found(asked.full)
        big = there is not None and _is_plain(there) and real.stat(there).st_size > _LARGEST
        copy = typing.cast(str, there) if big else view.own(asked.full, beside=("-wal", "-journal", "-shm"))
        if big:  # read where it is: SQLite then changes nothing there, and refuses what the code would change
            view.big.add(typing.cast(tuple, place)[1])
            query, args, kwargs = "immutable=1", args[:6], {**kwargs, "uri": True}
        if uri or big:
            copy = "file:" + urllib.parse.quote(("/" if os.name == "nt" else "") + copy.replace(os.sep, "/"), safe="/:") + (
                "?" + query if query else "")
        opened = _trusting(connect, copy, *args, **kwargs)
        try:  # a copy that goes when the call ends needn't wait for the disk
            sqlite3.Connection.execute(opened, "pragma synchronous=off")
        except (sqlite3.Error, TypeError):  # inside a transaction, on no database, or a connection of the code's own making
            pass
        return opened
    return connects


def _keyed(view: View, function: typing.Callable) -> typing.Callable:
    """What stands in for the open() of dbm.gnu and dbm.ndbm: a database it could change is copied first."""
    def opens(filename, flags="r", *args):
        __tracebackhide__ = True
        asked = view.reach(filename)
        if asked is None or view.direct(asked.full):
            return function(filename, flags, *args)
        ends = [end for end in (".db", ".pag", ".dir") if view.found(asked.full + end) is not None]
        there = view.look(asked) if view.found(asked.full) is not None or not ends else view.stand_in(asked.full)
        place = view.missing(asked.full) if there is None and str(flags)[:1] in "rw" else view.own(asked.full, beside=tuple(ends))
        return _call(function, asked, place, flags, *args)
    return opens


def _trusting(function, *args, **kwargs):
    before, _trusted.now = getattr(_trusted, "now", False), True
    try:
        return function(*args, **kwargs)
    finally:
        _trusted.now = before


def _in_the_end(view: View, function: typing.Callable) -> typing.Callable:
    """What stands in for Windows' own answer to where a path leads, which os.path.realpath asks for: what the code made isn't
    there for Windows to find."""
    def final(path):
        __tracebackhide__ = True
        asked = view.reach(path)
        place = None if asked is None else view.look(asked)
        if asked is None or place == asked.full:
            return function(path)
        if place is None:
            return _call(function, asked, view.missing(asked.full))
        folder, name = os.path.split(asked.full)
        found = os.path.join(final(folder), name)  # not a link: reach() has followed those
        return os.fsencode(found) if isinstance(path, bytes) else found
    return final


def _from_here(view: View, function: typing.Callable) -> typing.Callable:
    """For what makes a full path of a relative one: that starts from the folder the code runs in."""
    @functools.wraps(function)
    def full(path, *args, **kwargs):
        path = os.fspath(path)
        if not os.path.isabs(path):
            view.from_here = view.from_here or view.asks()
            path = os.path.join(os.fsencode(view.cwd) if isinstance(path, bytes) else view.cwd, path)
        return function(path, *args, **kwargs)
    return full


def _import_from(view: View) -> None:
    """Python's own imports find what the code finds: the old version loads the old commit's modules, from where they were."""
    inner: typing.Any = importlib._bootstrap_external  # type: ignore[attr-defined]
    loader: typing.Any = importlib.machinery.SourceFileLoader
    path_stat, system, get_data, path_stats = inner._path_stat, inner._os, loader.get_data, loader.path_stats

    def other(path) -> str | None:
        """Where a path in your project is kept, when that is elsewhere."""
        text = str(path)
        if _inside(text, view.root) is None:
            return None
        full = os.path.normpath(text)
        place = view.stand_in(full)
        return None if place == full else place or view.missing(full)

    def listdir(path):
        full = os.path.normpath(path)
        return list(view.entries(full)) if _inside(full + os.sep, view.root) is not None else system.listdir(path)

    def data(self, path):
        place = other(path)
        if place is None:
            return get_data(self, path)
        with real.file(place, "rb") as fh:
            return fh.read()

    def stats(self, path):
        if other(path) is not None:
            raise OSError("llmproof: skip the bytecode cache for a module of the old commit's")
        return path_stats(self, path)

    inner._path_stat = lambda path: path_stat(other(path) or path)
    inner._os = types.SimpleNamespace(**{name: getattr(system, name) for name in dir(system)})
    inner._os.listdir = listdir
    loader.get_data, loader.path_stats = data, stats
    sys.path_importer_cache.clear()


def _in_children(view: View, home: dict, spawn: typing.Any) -> None:
    """A process your code starts with multiprocessing has the same view. Python runs its parent's main module in it, before
    your code: the harness, or this file, and both take part there (_harness.take_part)."""
    prepare, folder = spawn.get_preparation_data, real.getcwd()

    @functools.wraps(prepare)
    def prepared(name):
        view.starts_another()
        with real.file(os.path.join(folder, _HANDED_DOWN), "w", encoding="utf-8") as fh:
            json.dump({**home, "child": True}, fh)
        found = dict(prepare(name), dir=folder)  # it starts there
        if "init_main_from_path" not in found:
            found.pop("init_main_from_name", None)
            found["init_main_from_path"] = os.path.abspath(__file__)
        return found

    spawn.get_preparation_data = prepared


def handed_down() -> dict | None:
    """In a process your code started with multiprocessing, as it begins: what install() was given in the one that did."""
    try:
        with open(_HANDED_DOWN, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def install(home: dict, ask: typing.Callable) -> View:
    """Give the code that runs in this process its view of your project's files. home: the project's folder (root), those its
    imports start from (folders), llmproof's own (workspace), the files git keeps whose names say they hold secrets (shared),
    and for the old version a copy of the old commit (base), what the change touched, and what of that commit has no copy there
    (withheld)."""
    try:
        from multiprocessing import spawn  # now: as it loads, it notes which folder it is in
    except ImportError:  # a Python without it
        spawn = None  # type: ignore[assignment]
    view = View(home, ask)
    swaps: dict[int, typing.Callable] = {}

    def swap(module, name: str, function: typing.Callable) -> None:
        original = getattr(module, name)
        swaps[id(original)] = _StandIn(module.__name__, original, function)
        setattr(module, name, swaps[id(original)])
        for can in (os.supports_dir_fd, os.supports_fd, os.supports_follow_symlinks, os.supports_effective_ids):
            if original in can:
                can.add(swaps[id(original)])

    for name, function in _functions(view).items():
        swap(os, name, function)
    for name in ("exists", "lexists", "isfile", "isdir", "islink", "isjunction"):
        found = getattr(os.path, name, None)
        if isinstance(found, types.BuiltinFunctionType):  # Windows' own; the others ask os.stat
            swap(os.path, name, _looks(view, found, itself=name in ("lexists", "islink", "isjunction")))
    if hasattr(os.path, "_getfinalpathname"):
        swap(os.path, "_getfinalpathname", _in_the_end(view, getattr(os.path, "_getfinalpathname")))
    # Windows says itself where a path leads. Elsewhere realpath asks lstat, readlink, getcwd and abspath, all stood in for here:
    # handed a full path, it would name what isn't there in full, which Python 3.12 and older don't
    for name in ("abspath", "realpath") if os.name == "nt" else ("abspath",):
        setattr(os.path, name, _from_here(view, getattr(os.path, name)))
    swap(io, "open_code", _looks(view, io.open_code))
    swap(io, "open", _opens(view))
    builtins.open = io.open  # the same one
    _swap_copies(swaps)
    if hasattr(shutil, "_use_fd_functions"):
        shutil._use_fd_functions = False  # it removes a folder by its files' paths
    _more(view)
    if home.get("base"):
        _import_from(view)
    if spawn is not None:
        _in_children(view, home, spawn)
        if os.name != "nt":  # only on posix: where it puts its sockets, which the processes it starts reach too
            sys.modules["multiprocessing.process"].current_process()._config["tempdir"] = view.short()
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(before=view.starts_another, after_in_child=view.in_another)
    sys.addaudithook(view.guard)
    return view


def _swap_copies(swaps: dict) -> None:
    """Python's own modules that took one of these functions for themselves as they loaded get what stands in for it."""
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if not isinstance(module, types.ModuleType) or not file or not _key(file).startswith(_STDLIB) \
                or _key(os.path.dirname(file)) == _HERE:
            continue
        for name, value in list(vars(module).items()):
            if id(value) in swaps:
                setattr(module, name, swaps[id(value)])
            elif isinstance(value, type) and value.__module__ == module.__name__ and \
                    module.__name__.startswith(("pathlib", "glob", "tempfile")):
                for key, held in list(vars(value).items()):  # pathlib's in Python 3.9 and 3.10, glob's from 3.13 on
                    held = held.__func__ if isinstance(held, staticmethod) else held
                    if id(held) in swaps:
                        setattr(value, key, swaps[id(held)])
                    elif isinstance(held, types.FunctionType) and held.__defaults__:  # what removes tempfile's files
                        held.__defaults__ = tuple(swaps.get(id(default), default) for default in held.__defaults__)


def _more(view: View) -> None:
    """What reaches files without going through os or open()."""
    if os.name == "nt" and sys.version_info < (3, 10):  # which asks Windows itself where a relative path is
        import pathlib

        resolve = pathlib.Path.resolve
        setattr(pathlib.Path, "resolve", lambda self, strict=False: resolve(self.absolute(), strict))
    keyed = []  # written in C, which opens its files itself
    try:
        import dbm.gnu

        keyed.append(dbm.gnu)
    except ImportError:
        pass
    try:
        import dbm.ndbm

        keyed.append(dbm.ndbm)
    except ImportError:
        pass
    for module in keyed:
        opens = getattr(module, "open")
        setattr(module, "open", _StandIn(module.__name__, opens, _keyed(view, opens)))
    try:
        import sqlite3

        sqlite3.connect = sqlite3.dbapi2.connect = _StandIn("sqlite3", sqlite3.connect, _databases(view, sqlite3))
    except ImportError:  # a Python built without it
        pass
    if sys.platform == "win32":  # shutil.copy2's, from Python 3.12 on
        import _winapi

        copy = getattr(_winapi, "CopyFile2", None)
        if copy is not None:
            def copies(source, target, flags, progress=None):
                __tracebackhide__ = True
                first, second = view.reach(source), view.reach(target)
                if first is None or second is None or view.lets(second.full):
                    return copy(source, target, flags, progress)
                return copy(view.look(first) or view.missing(first.full), view.to_write(second, True, False), flags, progress)

            _winapi.CopyFile2 = copies  # type: ignore[attr-defined]


if __name__ == "__mp_main__":
    import llmproof_harness

    llmproof_harness.take_part()
