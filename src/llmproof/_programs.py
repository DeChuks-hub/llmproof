"""What your code asks of your machine while llmproof calls it: no program starts, and none that runs is reached.

llmproof calls your functions on inputs it makes up, and a `git push`, a `shutdown` or a `kill 100` would really be carried out. So
each program ends at once, as if it had done what it was asked. To see what your code does then, it can also fail, or not be
installed (Programs.ends). The commands are noted as text, and compared between two versions as results are. What a program would
have said, or written, nobody knows: once your code looks at that (Programs.unknown), what it goes on to do proves nothing.

A program that only looks does start, where it is installed: `git log`, `node --version`. So does one that Python's own library
asks about the system, or a package as it loads.

A database that runs on your machine would lose real rows to a call on a made-up id, and a mail program would send a real mail. So
your code finds nothing there: it can't connect to what listens on this machine, but for a server of its own, through a socket or
a driver written in C (_running, _PACKAGES), nor reach another application, your screen, a serial port or the clipboard. What
clicks, types or speaks is noted as a command is.

The harness puts these stand-ins in place (_harness.watch_the_machine), and so does the conftest.py beside llmproof's proofs, which
has a copy of this file beside it. So it uses only the standard library.
"""

from __future__ import annotations

import asyncio
import binascii
import builtins
import contextlib
import enum
import errno
import functools
import importlib.machinery
import io
import ipaddress
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import types
import typing
import warnings
import weakref
import webbrowser

PID = 4194305  # a process that never started: Linux numbers none higher than 4194304
SAID = b"error: made to fail by llmproof\n"  # what a program that is to fail says
_HERE = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
_STDLIB = tuple({os.path.normcase(sysconfig.get_paths()[name]) + os.sep for name in ("stdlib", "platstdlib")})
_INSTALLED = (os.sep + "site-packages" + os.sep, os.sep + "dist-packages" + os.sep)
_ASKERS = ("platform.py", "uuid.py", os.path.join("ctypes", "util.py"), "_osx_support.py")  # Python's own, about the system it is on
_stat = os.stat  # the system's own, whatever stands in for it later


class Programs:
    """What the call going on asks other programs for, and how each of them ends."""

    on = False  # whether the stand-ins are in place
    ends: int | None = 0  # 0: it did what it was asked; 1: it failed; None: none is installed
    told: list = []  # the commands, as text
    looked: list = []  # and those of programs that only look
    how: set = set()  # "shell": a shell was to read one; "package": one your code uses gave one; "thread": another thread did;
    # "unfound": a shell was to find one where none is installed, which ends as any other that fails; "checked": your code looked at
    # how one ended that failed (checks)
    asked = False  # whether it asked for any at all
    last = ""  # the last program it asked for
    unknown = ""  # the program whose answer your code looked at, which nobody gave
    read: tuple = ()  # where in told its commands are (_place), if your code read what it said
    writer = ""  # the last program that was to make a file, or to change one, as far as anyone can tell
    paths: set = set()  # and the files and folders such a one was told of, in full
    roots: tuple = ()  # your project's folder, by each of its names: a command names what is in it from there
    others: tuple = ()  # the temporary folder and your home folder, by each of their names, with what stands for them in a command
    pid, source = PID, __file__  # what each that never started is numbered, and this file, as a traceback names it
    process = thread = 0  # where your code runs: what it forks off is another process
    own: set = set()  # the processes it started itself, which it may end
    held: dict = {}  # what the call put where your machine keeps things, the clipboard say: (where, under what) -> it
    # The harness's: to note each program asked for, and whether it isn't here; to note each that did start; the folder your
    # code runs in; to note what else it asked for, and whether it can't do without; whether a machine is this one, to note that
    # it reached for another, which the harness refuses itself, and the ports that stand for others
    note: typing.Any = staticmethod(lambda program, missed=False: None)
    began: typing.Any = staticmethod(lambda process, program: None)
    folder: typing.Any = staticmethod(os.getcwd)
    lacks: typing.Any = staticmethod(lambda kind, name, needed: None)
    local: typing.Any = staticmethod(lambda host: True)
    away: typing.Any = staticmethod(lambda host: None)
    proxies: frozenset = frozenset()
    socket: typing.Any = staticmethod(lambda path, binds=False: path)  # where the socket at a path is (_files.View.socket)

    @classmethod
    def again(cls, ends: int | None = 0) -> list:
        """A call starts, and every program it asks for ends so. Gives the list its commands go to."""
        cls.ends, cls.told, cls.looked, cls.how, cls.paths = ends, [], [], set(), set()
        cls.asked, cls.last, cls.unknown, cls.read, cls.writer, cls.thread = False, "", "", (), "", threading.get_ident()
        cls.held, _bound[:] = {}, [ref for ref in _bound if ref() is not None]
        _see_to_late()
        return cls.told

    @classmethod
    def unsure(cls, program: str, place: tuple = ()) -> None:
        """Your code looks at an answer that this program never gave: what it said (place: its commands), or what it was to make."""
        if not cls.unknown:
            cls.unknown, cls.read = program, place

    @classmethod
    def questions(cls) -> list:
        """The commands your code read the answer to: it may have wanted nothing else of them."""
        told, first, last = cls.read or (None, 0, 0)
        return cls.told[first:last] if told is cls.told else []

    @classmethod
    def checks(cls, asks: types.FrameType | None = None) -> None:
        """Your code is given how a program ended, as a number, and so checks whether it failed. Not where it does nothing with it:
        asks is where it makes the call that gives it, if a call does."""
        if cls.ends != 0 and not (asks is not None and _unused(asks)):
            cls.how.add("checked")

    @classmethod
    def looks_at(cls, path: str, there: bool, inside: bool = False) -> None:
        """Your code looks at a file or a folder by its full path, or at what a folder holds (inside). What isn't there, in your
        project or in the temporary folder, may be what a program was to make, and one it was told of what it was to change."""
        full = os.path.normcase(path)
        if cls.writer and (any(_holds(one, full) or inside and _holds(full, one) for one in cls.paths) or
                           not there and any(_holds(os.path.normcase(folder), full) for folder in (
                               *cls.roots, *(folder for folder, stands in cls.others if stands == "<temp>/")))):
            cls.unsure(cls.writer)


def _holds(folder: str, path: str) -> bool:
    """Whether a path is this folder, or in it."""
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


# ---------------------------------------------------------------- a command, as text

# In a text for a shell: where a command reads from or writes to, what joins two commands, a word, and anything else
_PIECE = re.compile(r"""[^\S\n]*(?:((?:\d?>>?|&>>?|<)\s*(?:&\d|"[^"]*"|'[^']*'|[^\s|&;<>()"']+))|(\|\|?|&&?|;|\n)|"""
                    r"""((?:\\.|"(?:[^"\\]|\\.)*"|'[^']*'|[^\s|&;<>()"'\\])+)|(.))""", re.DOTALL)
_PLAIN = re.compile(r"[\w ./:=@,+\"'-]*")  # a text of which a shell reads words, and nothing else
_SHELL = re.compile(r"(?:.*[\\/])?(?:(?:ba|z|da)?sh|cmd)(?:\.exe)?")
_MADE_UP = re.compile(r"(?<![A-Za-z0-9])tmp[a-z0-9_]{8}(?![a-z0-9_])")  # a name tempfile makes
_LONGEST, _MOST = 1000, 1000  # characters of a command that are noted, and commands of a call


class _ShellText(str):
    """A text your code gave a shell to read. None gets to: what it asks for is noted, and a program that only looks starts by its
    words."""


def _split(text: str) -> list:
    """The commands in a text for a shell, each as its words, without the variables set for them or where they write."""
    found: list = [[]]
    for _, joins, word, _ in _PIECE.findall(text):
        if joins:
            found.append([])
        elif word and (found[-1] or not re.match(r"\w+=", word)):
            try:
                found[-1] += shlex.split(word.replace("\\", "\\\\") if os.name == "nt" else word)
            except ValueError:  # a quotation mark with no other
                found[-1].append(word)
    return [words for words in found if words]


def _for_a_shell(args, shell: bool) -> str | None:
    """The text a shell is to read, where one is: all of what your code gives, or what it gives a shell of its own."""
    given = [os.fsdecode(word) for word in (args if isinstance(args, list) else [args])]
    if len(given) == 3 and _SHELL.fullmatch(given[0]) and given[1] in ("-c", "-lc", "-ec", "/c"):
        return given[2]
    if isinstance(args, _ShellText) or shell and not (os.name == "nt" and len(given) > 1):
        return given[0]
    return None


def _commands(args, shell: bool) -> list:
    """The commands your code gives to start, each as its words: several where a shell is to read them."""
    text = _for_a_shell(args, shell)
    if text is not None:
        return _split(text)
    if not isinstance(args, list) and os.name == "nt":  # which finds the words itself
        return _split(os.fsdecode(args))
    return [[os.fsdecode(word) for word in (args if isinstance(args, list) else [args])]]


def _written(args, shell: bool) -> list:
    """The files a text for a shell has its commands write to."""
    found = (re.match(r"(?:\d?|&)>>?\s*[\"']?([^&\"'][^\"']*)", place) for place, *_ in _PIECE.findall(_for_a_shell(args, shell) or ""))
    return [where[1] for where in found if where and where[1].lower() not in ("/dev/null", "nul")]


def _is_plain(args) -> bool:
    """Whether a shell reads this command as its words, if one is to read it."""
    if isinstance(args, list):
        return not _SHELL.fullmatch(os.fsdecode(args[0]))
    return _PLAIN.fullmatch(os.fsdecode(args)) is not None


def _kind(path: str) -> int:
    """What is at a path, as the system says: nothing (0), a file or a folder."""
    try:
        return stat.S_IFMT(_stat(path).st_mode)
    except (OSError, ValueError):
        return 0


def _refuse(args, cwd, env) -> str:
    """The folder a command is to run in. Raises what starting it raises on every machine: for a word that is no text, a null in
    one, a folder that isn't there."""
    words = args if isinstance(args, list) else [args]
    for word in [*words, *(part for pair in (env or {}).items() for part in pair)]:
        if not isinstance(word, (str, bytes, os.PathLike)):
            raise TypeError(f"expected str, bytes or os.PathLike object, not {type(word).__name__}")
        if "\0" in os.fsdecode(word):
            raise ValueError("embedded null byte")
    if not words:
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL)) if os.name == "nt" else IndexError("list index out of range")
    if cwd is None:
        return Programs.folder()
    if not os.path.isdir(cwd):
        why = errno.ENOTDIR if os.name == "nt" or os.path.exists(cwd) else errno.ENOENT
        raise OSError(why, os.strerror(why), os.fsdecode(cwd))
    return os.path.normpath(os.path.join(Programs.folder(), os.fsdecode(cwd)))


@functools.lru_cache(maxsize=8)
def _folders(*folders: tuple) -> list:
    flags = re.IGNORECASE if os.name == "nt" or sys.platform == "darwin" else 0
    return [(re.compile(rf"(?<![\w.]){inside}(?:[\\/]([^\s\"'=:;,]*)|(?![\w.-]))", flags), stands) for folder, stands in folders
            if len(folder) > 3 and (inside := r"[\\/]".join(map(re.escape, re.split(r"[\\/]", folder.rstrip("\\/")))))]


def _named(word: str) -> str:
    """A word of a command, alike on every machine and in every run: a path into your project from there, one into a temporary or
    a home folder without where that is."""
    for pattern, stands in _folders(*((root, "") for root in Programs.roots), *Programs.others):
        word = pattern.sub(lambda found: (stands + (found[1] or "").replace("\\", "/")).rstrip("/") or ".", word)
    return _MADE_UP.sub("tmp", word)


def _name(program: str) -> str:
    """A program by its name, whichever folder it is in, unless that is one of your project's."""
    if os.path.normcase(program) == os.path.normcase(sys.executable):
        return "python"
    name = _named(program)
    if os.path.isabs(program) and (name.startswith(("~/", "<temp>/")) or name == program):
        name = re.split(r"[\\/]", name)[-1]
    return name[:-4] if name.lower().endswith((".exe", ".cmd", ".bat")) else name


# Programs that make or change no file of your project's, and git's commands that don't
_LEAVES = {"kill", "pkill", "killall", "taskkill", "open", "xdg-open", "start", "notify-send", "say", "systemctl", "service", "shutdown",
           "reboot", "echo", "printf", "true", "sleep", "clear", "cls", "ping", "ssh", "mail", "sendmail"}
_GIT_LEAVES = {"add", "commit", "push", "tag", "fetch", "branch", "remote", "config", "gc"}


def _leaves_files(words: list) -> bool:
    name = _name(words[0]).lower()
    return name in _LEAVES or name == "git" and next((word for word in words[1:] if word[:1] != "-"), "") in _GIT_LEAVES


def _paths(words: list, folder: str) -> list:
    """The files and folders a command's words may name, in full. Not your project's folder itself, nor one that holds it: `git add .`
    is about none in particular."""
    named = [part for word in words for part in (word, word.partition("=")[2]) if part and part[0] != "-"]
    full = [os.path.normcase(os.path.normpath(os.path.join(folder, part))) for part in named]
    return [path for path in full if not any(_holds(path, os.path.normcase(root)) for root in Programs.roots)]


def _cut(text: str) -> str:
    """A command short enough to keep, still told from any other."""
    return text if len(text) <= _LONGEST else \
        f"{text[:_LONGEST - 100]}... ({len(text)} characters, {binascii.crc32(text.encode('utf-8', 'replace')):08x})"


def _tell(commands: list, folder: str = "", looks: bool = False, writes: list | tuple = ()) -> None:
    """Note these commands, unless your code asks for them after it looked at an answer nobody gave. looks: one that only looks.
    writes: the files a shell was to write to."""
    Programs.asked = True
    for words in commands:
        Programs.last = _name(words[0])
        Programs.note(Programs.last)
        if words[0] == "cd" and len(words) > 1 and len(commands) > 1:
            folder = os.path.normpath(os.path.join(folder, words[-1]))
        elif not Programs.unknown:
            here = _named(folder) if folder else "."
            said, noted = shlex.join([Programs.last, *map(_named, words[1:])]), Programs.looked if looks else Programs.told
            if len(noted) < _MOST:
                noted.append(_cut(said if here == "." else f"cd {shlex.quote(here)} && {said}"))
            if Programs.ends == 0 and not looks and (writes or not _leaves_files(words)):
                Programs.writer = Programs.last
                Programs.paths.update(_paths([".", *words[1:], *writes], folder))
    if threading.get_ident() != Programs.thread:
        Programs.how.add("thread")


# ---------------------------------------------------------------- those that only look

_VERSION = {"--version", "-version", "-V"}
_DASH_V = {"node", "npm", "npx", "yarn", "pnpm", "php", "ruby", "nginx", "tsc", "deno", "bun"}  # what -v alone asks its version
# What tells about the system, and the words each may be given ("": none)
_SYSTEM = {"uname": r"-[a-z]+", "whoami": "", "hostname": "", "arch": "", "nproc": "--all", "sw_vers": r"-\w+", "lscpu": r"-\w+",
           "id": r"-[ugnG]+", "groups": "", "lsb_release": r"-\w+", "getconf": r"\w+", "fc-list": r".*", "fc-match": r".*",
           "kpsewhich": r"[^-].*", "pkg-config": r".*", "which": r"[^-].*", "where": r"[^/].*", "ldconfig": "-p", "locale": "-a",
           "nvidia-smi": r"-L|-q|-i|\d+|--(?:query|format|id)\S*"}
# git's commands that change nothing, and those that change something unless they are asked this way
_GIT = {"rev-parse", "status", "log", "show", "diff", "describe", "ls-files", "ls-tree", "cat-file", "rev-list", "merge-base",
        "blame", "shortlog", "name-rev", "for-each-ref", "show-ref", "grep", "diff-tree", "diff-index", "version"}
_LISTS = r"(?:(?:--sort=\S+|--format=\S+|--no-color|--color=\w+|--column\S*|-i|--ignore-case{})(?: |$))*"
_WHICH = r"(?:(?:--list|-l|--contains|--merged|--no-merged|--points-at{})(?: .*)?)?"
_GIT_ASKS = {
    "config": r"(?:(?:--(?:global|local|system|null|includes|bool|int|path|type=\w+)|-z) )*(?:--list|-l|list|--get(?:-\w+)? .+|get .+|"
              r"[\w-]+\.[\w./:@-]+)",
    "branch": _LISTS.format("|--show-current|-a|--all|-r|--remotes|-vv?|--verbose") + _WHICH.format(""),
    "tag": _LISTS.format("") + _WHICH.format(r"|-n\d*"),
    "remote": r"(?:-v|--verbose|get-url (?:--all |--push )?[\w./-]+)?",
    "symbolic-ref": r"(?:(?:--short|-q|--quiet) )*(?:HEAD|refs/\S+)"}
_GIT_CHANGES = re.compile(r"--(?:output|open-files-in-pager|delete|edit|force|move|copy)|-[OdDmMcCfu]")
_GIT_SETS = re.compile(r"(?:core\.(?:quotepath|autocrlf|safecrlf|longpaths|abbrev|precomposeunicode)|color\.\w+|log\.\w+|i18n\.\w+"
                       r"|safe\.directory|advice\.\w+)=", re.IGNORECASE)


def _only_looks(words: list) -> bool:
    """Whether a program does no more with these words than tell what is there."""
    program, rest = _name(words[0]), words[1:]
    if re.search(r"[\\/]", program):  # one of your project's own
        return False
    if len(rest) == 1 and (rest[0] in _VERSION or rest[0] == "-v" and program in _DASH_V):
        return True
    if program in _SYSTEM:
        return all(_SYSTEM[program] and re.fullmatch(_SYSTEM[program], word) for word in rest)
    if program != "git":
        return False
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if rest and (flag == "-C" or flag == "-c" and _GIT_SETS.match(rest[0])):
            rest.pop(0)
        elif flag not in ("--no-pager", "--bare", "--no-optional-locks") and not flag.startswith(("--git-dir=", "--work-tree=")):
            return False
    if not rest:
        return False
    if rest[0] in _GIT:
        return not any(re.match(r"--(?:output|open-files-in-pager)|-O", word) for word in rest)
    return rest[0] in _GIT_ASKS and not any(rest[0] != "config" and _GIT_CHANGES.match(word) for word in rest[1:]) and \
        re.fullmatch(_GIT_ASKS[rest[0]], " ".join(rest[1:])) is not None


@functools.lru_cache(maxsize=64)
def _found(program: str, path: str) -> str:
    """Where a program is on this machine, by its name as Python starts it."""
    end = ".exe" if os.name == "nt" and not program.lower().endswith(".exe") else ""
    places = (os.path.join(folder, program + end) for folder in path.split(os.pathsep) if folder)
    return next((place for place in places if _kind(place) == stat.S_IFREG), "")


def _can_look(args, commands: list, folder: str) -> bool:
    """Whether what your code asks for starts: a program that only looks, is here, and is none of your project's. Once your code
    asked for something else, which wasn't done, what this one would say isn't what it would find then."""
    if Programs.ends != 0 or Programs.told or not _is_plain(args) or _kind(folder) != stat.S_IFDIR:
        return False
    place = os.path.normcase(_found(commands[0][0], os.environ.get("PATH", "")))
    return place == os.path.normcase(sys.executable) or \
        bool(place) and not any(place.startswith(os.path.normcase(root) + os.sep) for root in Programs.roots)


# ---------------------------------------------------------------- who asks

def _who_asks() -> str:
    """Who asks for a program: "" for your own code, "package" for one it uses, and "itself" for what gets it: Python's own library
    about the system it is on, or a package as it loads."""
    frame: types.FrameType | None = sys._getframe(2)
    who = ""
    while frame is not None:
        name, calls = frame.f_code.co_filename, frame.f_back
        if any(part in name for part in _INSTALLED):
            if frame.f_code.co_name == "<module>" and calls is not None and "importlib" in calls.f_code.co_filename:
                return "itself"
            who = "package"
        elif not name.startswith("<frozen") and os.path.normcase(os.path.dirname(name)) != _HERE:
            if not os.path.normcase(name).startswith(_STDLIB):
                break  # your own
            if name.endswith(_ASKERS):
                return "itself"
        frame = calls
    return who


def _pythons_own() -> bool:
    """Whether Python's own library asks, about a process it started: multiprocessing ends one of its own."""
    frame: types.FrameType | None = sys._getframe(2)
    while frame is not None and os.path.normcase(os.path.dirname(frame.f_code.co_filename)) == _HERE:
        frame = frame.f_back
    name = os.path.normcase(frame.f_code.co_filename) if frame is not None else ""
    return name.startswith(_STDLIB) and not any(part in name for part in _INSTALLED)


# ---------------------------------------------------------------- subprocess

# A program that never started, where it says nothing -> who that is: its name, and where in told its commands are
_silent: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class _Silence(io.RawIOBase):
    """The output of a program that never started. Your code reading it asks for an answer nobody gave; handing it to another
    program, or closing it, doesn't. Nor does os.popen of Python 3.9, asking for its number to learn how it is written."""

    def __init__(self, pipe, who: tuple):
        super().__init__()
        self._pipe, self._who = pipe, who

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        Programs.unsure(*self._who)
        return 0

    def fileno(self) -> int:
        if sys._getframe(1).f_globals.get("__name__") not in ("subprocess", "os"):
            Programs.unsure(*self._who)
        return self._pipe.fileno()

    def close(self) -> None:
        self._pipe.close()
        super().close()


class _Input(io.RawIOBase):
    """The input of a program that never started. What your code writes there is part of what it asks for."""

    def __init__(self, place: int | None):
        super().__init__()
        self._told, self._place, self._text = Programs.told, place, ""
        self._command = "" if place is None else self._told[place]

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self._text = (self._text + _named(bytes(data).decode("utf-8", "replace").replace("\r", "")))[:100 * _LONGEST]
        if self._place is not None and self._place < len(self._told) and not Programs.unknown:
            self._told[self._place] = _cut(f"{self._command} <<< {self._text}")
        return len(data)


def _instead(stream, raw):
    """What stands in for a pipe subprocess opened, with its settings."""
    raw = raw if raw.writable() else io.BufferedReader(raw)
    return io.TextIOWrapper(raw, stream.encoding, stream.errors, write_through=True) if isinstance(stream, io.TextIOWrapper) else raw


class _NoText(str):
    """What a program that never started said, until your code looks at it (_heard)."""

    who: tuple = ("",)


class _NoBytes(bytes):
    who: tuple = ("",)


_AWAITS = {"SEND", "YIELD_FROM", "YIELD_VALUE", "RESUME", "JUMP_BACKWARD_NO_INTERRUPT", "END_SEND"}  # the steps of an await


@functools.lru_cache(maxsize=256)
def _next_step(code: types.CodeType, at: int) -> str:
    """What this code does with what the call it is at, or what it awaits, gives: the name of that step."""
    import dis

    steps = list(dis.get_instructions(code))
    now = max(number for number, step in enumerate(steps) if step.offset <= at)  # at may be past where its step starts
    awaits = steps[now].opname in ("SEND", "YIELD_FROM")
    return next((step.opname for step in steps[now + 1:] if not (awaits and step.opname in _AWAITS)), "")


def _unused(frame: types.FrameType) -> bool:
    """Whether the call this frame is at, or what it awaits, is a statement of its own: your code does nothing with what it gives."""
    return _next_step(frame.f_code, frame.f_lasti) == "POP_TOP"


def _is_subprocess(frame: types.FrameType | None, name: str = "") -> bool:
    """Whether this is a frame of subprocess's own, or of this function of it."""
    return frame is not None and frame.f_globals.get("__name__") == "subprocess" and name in ("", frame.f_code.co_name)


def _caller() -> types.FrameType | None:
    """The code that called what is in this file."""
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__") == __name__:
        frame = frame.f_back
    return frame


def _awaiter() -> types.FrameType | None:
    """The code that awaits a coroutine of this file, or None where that runs as a task of its own."""
    frame = _caller()
    return frame if frame is not None and frame.f_code.co_flags & 0x380 else None  # an async function, or a generator that is one


def _heard(name: str) -> property:
    """What subprocess gives of a program: its stdout or stderr, where your code looking at it asks for an answer nobody gave, or its
    returncode, where it checks whether the program failed."""
    def get(self):
        if name not in vars(self):
            raise AttributeError(name)
        value, asks = vars(self)[name], sys._getframe(1)
        if isinstance(value, (_NoText, _NoBytes)):
            if not (_is_subprocess(asks, "check_output") and _unused(asks.f_back)):
                Programs.unsure(*value.who)
            return "" if isinstance(value, str) else b""
        if name == "returncode" and not _is_subprocess(asks) and asks.f_globals.get("__name__") != __name__:
            Programs.checks()
        return value

    def put(self, value):
        vars(self)[name] = value
    return property(get, put)


def _not_started(name: str) -> FileNotFoundError:
    error = FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
    setattr(error, "llmproof_for_want_of", ())  # of nothing this machine lacks (_harness._want)
    return error


def _starts(real):
    @functools.wraps(real)
    def start(self, args, executable, preexec_fn, close_fds, pass_fds, cwd, env, startupinfo, creationflags, shell,
              p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite, *rest):
        __tracebackhide__ = True

        def really(args, cwd, env):
            return real(self, args, executable, preexec_fn, close_fds, pass_fds, cwd, env, startupinfo, creationflags, shell,
                        p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite, *rest)

        who = _who_asks()
        if who == "itself":
            return really(args, cwd, env)
        args = args if isinstance(args, (str, bytes, os.PathLike)) else list(args)
        folder = _refuse(args, cwd, env)
        commands, before = _commands(args, shell), len(Programs.told)
        first = commands[0][0] if commands else ""
        writes = _written(args, shell)
        looks = len(commands) == 1 and not writes and _only_looks(commands[0])
        if looks and _can_look(args, commands, folder):
            _tell(commands, folder, looks)
            really(commands[0] if isinstance(args, _ShellText) else args, folder,
                   dict(os.environ if env is None else env, GIT_OPTIONAL_LOCKS="0"))  # git leaves no lock behind
            Programs.own.add(self.pid)
            return Programs.began(self, Programs.last)
        shell = shell or isinstance(args, _ShellText)
        if not shell and os.name != "nt" and not isinstance(args, list) and re.search(r"\s", first) and \
                not _kind(os.path.join(folder, first)):
            raise _not_started(first)  # "git push": a name no program has
        _tell(commands, folder, looks, writes)
        Programs.how.update([who] if who else [], [] if _is_plain(args) else ["shell"])
        if Programs.ends is None:
            if not shell:
                raise _not_started(first)
            Programs.how.add("unfound")
        given = sys._getframe(1).f_locals.get("stderr")
        if Programs.ends != 0 and given is not None and not (given == subprocess.STDOUT and c2pwrite == -1):
            _say(errwrite)
        self._close_pipe_fds(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite)
        self.pid, self.returncode = PID, _code(shell)
        if self.stdin is not None:
            self.stdin.close()
            self.stdin = _instead(self.stdin, _Input(before if len(Programs.told) > before else None))
        if Programs.ends == 0:
            _silent[self] = Programs.last, (Programs.told, before, len(Programs.told))
            for name in ("stdout", "stderr"):
                pipe = getattr(self, name)
                if pipe is not None:
                    setattr(self, name, _instead(pipe, _Silence(pipe, _silent[self])))
        return None
    return start


def _code(shell: bool = True) -> int:
    """What a program ends with. A shell that doesn't find it says so by its own number."""
    if Programs.ends is None:
        return 127 if shell and os.name != "nt" else 1
    return Programs.ends


def _say(end) -> None:
    """Have a program that fails say so, where your code hears it."""
    if sys.platform != "win32":
        os.write(end, SAID)
        return
    import msvcrt

    said = msvcrt.open_osfhandle(end.Detach(), os.O_WRONLY)
    os.write(said, SAID)
    os.close(said)


def _talks(real):
    @functools.wraps(real)
    def communicate(self, input=None, timeout=None):
        silent, asks = _silent.get(self), sys._getframe(1)
        if isinstance(asks.f_locals.get("self"), _Process):  # asyncio's, which hands it on
            asks = _awaiter()
        if self.pid != PID:
            return real(self, input, timeout)
        if self.stdin is not None:
            if input:
                self.stdin.write(input)
            self.stdin.close()
        said: list = []
        for stream in (self.stdout, self.stderr):
            if stream is None:
                said.append(None)
                continue
            text = isinstance(stream, io.TextIOWrapper)
            if not silent:
                said.append(stream.read())
            elif _is_subprocess(asks):  # run()'s, which hands it on
                said.append(_NoText() if text else _NoBytes())
                said[-1].who = silent
            else:
                if asks is None or not _unused(asks):
                    Programs.unsure(*silent)
                said.append("" if text else b"")
            stream.close()
        return tuple(said)
    return communicate


def _polls(real):
    @functools.wraps(real)
    def poll(self):
        asks = sys._getframe(1)
        if not _is_subprocess(asks):
            if self in _silent:
                Programs.unsure(_silent[self][0])  # whether it is done yet, nobody knows
            Programs.checks(asks)
        return real(self)
    return poll


def _ends(real):
    @functools.wraps(real)
    def wait(self, timeout=None):
        asks = sys._getframe(1)
        asks = asks.f_back if _is_subprocess(asks, "call") else asks  # subprocess.call, which hands it on
        if not _is_subprocess(asks) and asks.f_globals.get("__name__") != __name__:
            Programs.checks(asks)
        return real(self, timeout)
    return wait


def _checked(real):
    """CalledProcessError, which subprocess makes where your code has it check whether a program failed."""
    @functools.wraps(real)
    def make(self, *args, **options):
        Programs.checks()
        real(self, *args, **options)
    return make


# ---------------------------------------------------------------- the other ways to start a program, or to end one

class _StandIn:
    """What is called in the place of a function written in C. Like one, it is no method of a class that holds it."""

    _llmproofs = True

    def __init__(self, original: typing.Callable, function: typing.Callable):
        functools.update_wrapper(self, original)
        self._function = function

    def __call__(self, *args, **kwargs):
        __tracebackhide__ = True
        return self._function(*args, **kwargs)


def _system(real):
    def system(command):
        __tracebackhide__ = True
        code = subprocess.run(_ShellText(os.fsdecode(command))).returncode
        Programs.checks(_caller())
        return code if os.name == "nt" else code << 8
    return system


def _spawns(real):
    def spawn(mode, file, args, *env):
        __tracebackhide__ = True
        try:
            process = subprocess.Popen([file, *list(args)[1:]], env=env[0] if env else None)
        except FileNotFoundError:
            if os.name == "nt":
                raise
            Programs.checks(_caller())
            return 127
        if mode in (os.P_NOWAIT, os.P_NOWAITO):
            return process.pid
        Programs.checks(_caller())
        return process.wait()
    return spawn


def _posix_spawns(real):
    def spawn(path, argv, env, **options):
        __tracebackhide__ = True
        if _pythons_own():  # subprocess, for a program that does start
            return real(path, argv, env, **options)
        return subprocess.Popen([path, *list(argv)[1:]], env=env).pid
    return spawn


def _becomes(real):
    def execute(path, argv, *env):
        __tracebackhide__ = True
        if os.getpid() != Programs.process:  # one your code forked off, to become the program
            os._exit(_code())
        raise SystemExit(subprocess.run([path, *list(argv)[1:]], env=env[0] if env else None).returncode)
    return execute


def _forks(real):
    def fork():
        pid = real()
        if pid:
            Programs.own.add(pid)
        return pid
    return fork


def _is_own(pid) -> bool:
    """Whether it is the process your code runs in, or one it started itself."""
    workers = sys.modules.get("multiprocessing")
    return pid == os.getpid() or pid in Programs.own or \
        workers is not None and any(pid == worker.pid for worker in workers.active_children())


def _signals(group: str, real):
    def kill(pid, sig):
        __tracebackhide__ = True
        if pid == PID:
            return None
        if _is_own(pid) or _pythons_own() or sig == 0 and os.name != "nt":  # 0: whether there is such a process
            return real(pid, sig)
        for number in (pid, sig):
            if not isinstance(number, int):
                raise TypeError(f"'{type(number).__name__}' object cannot be interpreted as an integer")
        name = next((one.name.replace("SIG", "") for one in signal.Signals if one == sig), str(int(sig)))
        _tell([["kill", f"-{name}", f"{group}{pid}"]])
        if Programs.ends == 1:
            raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH))
        return None
    return kill


def _waits(real):
    def wait(pid, options):
        if pid != PID:
            return real(pid, options)
        Programs.checks(_caller())
        return PID, _code() << 8
    return wait


def _groups(real):
    def group(pid):
        return PID if pid == PID else real(pid)
    return group


def _opens(real):
    def startfile(filepath, operation="open", *rest, **options):
        __tracebackhide__ = True
        path = os.fsdecode(filepath)
        if not re.match(r"[a-z]{2,}:", path) and not os.path.exists(path):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
        _tell([["start", path, *([] if operation == "open" else [f"({operation})"])]])
    return startfile


_WAYS: dict = {
    "system": _system, "spawnv": _spawns, "spawnve": _spawns, "spawnvp": _spawns, "spawnvpe": _spawns, "posix_spawn": _posix_spawns,
    "posix_spawnp": _posix_spawns, "execv": _becomes, "execve": _becomes, "fork": _forks, "kill": functools.partial(_signals, ""),
    "killpg": functools.partial(_signals, "-"), "waitpid": _waits, "getpgid": _groups, "startfile": _opens}


def _browses(real):
    @functools.wraps(real)
    def browse(url, new=0, autoraise=True):
        __tracebackhide__ = True
        _tell([["open", str(url), "in", "a", "browser"]])
        return Programs.ends == 0
    return browse


def _finds(real):
    @functools.wraps(real)
    def which(cmd, *args, **kwargs):
        Programs.asked = True
        if Programs.ends is None:
            return None
        path = real(cmd, *args, **kwargs)
        Programs.note(_name(os.fsdecode(cmd)), path is None)
        return path
    return which


# ---------------------------------------------------------------- asyncio

class _Pipe:
    """A pipe to or from a program that never started, as asyncio hands one out: at its end from the start."""

    def __init__(self, stream):
        self._stream = stream

    async def read(self, n=-1):
        return self._stream.read(n)

    async def readline(self):
        return self._stream.readline()

    async def readuntil(self, separator=b"\n"):
        raise asyncio.IncompleteReadError(self._stream.read(), None)

    async def readexactly(self, n):
        raise asyncio.IncompleteReadError(self._stream.read(), n)

    def at_eof(self) -> bool:
        return True

    def __aiter__(self):
        return self

    async def __anext__(self):
        line = await self.readline()
        if not line:
            raise StopAsyncIteration
        return line

    def write(self, data) -> None:
        self._stream.write(data)

    def writelines(self, lines) -> None:
        self._stream.writelines(lines)

    def close(self) -> None:
        self._stream.close()

    write_eof = close

    def is_closing(self) -> bool:
        return self._stream.closed

    async def drain(self) -> None:
        await asyncio.sleep(0)

    wait_closed = drain


class _Process(asyncio.subprocess.Process):
    """A program that never started, as asyncio hands one out."""

    def __init__(self, process: subprocess.Popen):
        self._process, self.pid = process, process.pid
        self.stdin, self.stdout, self.stderr = (
            typing.cast(typing.Any, None if one is None else _Pipe(one)) for one in (process.stdin, process.stdout, process.stderr))

    @property
    def returncode(self) -> int:
        Programs.checks()
        return self._process.returncode

    async def wait(self) -> int:
        Programs.checks(_awaiter())
        await asyncio.sleep(0)
        return self._process.wait()

    async def communicate(self, input=None):
        await asyncio.sleep(0)
        return self._process.communicate(input)

    def send_signal(self, signal) -> None:
        pass

    def terminate(self) -> None:
        pass

    kill = terminate


_SOON = ("create_subprocess_exec", "create_subprocess_shell")


def _starts_soon(real, shell: bool):
    @functools.wraps(real)
    async def create(program, *args, stdin=None, stdout=None, stderr=None, limit=2 ** 16, **options):
        __tracebackhide__ = True
        command = _ShellText(os.fsdecode(program)) if shell else [program, *args]
        folder = _refuse(command, options.get("cwd"), options.get("env"))
        commands = _commands(command, shell)
        if len(commands) == 1 and _only_looks(commands[0]) and _can_look(command, commands, folder):
            return await real(program, *args, stdin=stdin, stdout=stdout, stderr=stderr, limit=limit, **options)
        options.pop("loop", None)  # Python 3.9's
        await asyncio.sleep(0)
        return _Process(subprocess.Popen(command, stdin=stdin, stdout=stdout, stderr=stderr, **options))
    return create


# ---------------------------------------------------------------- what runs on your machine already

_bound: list = []  # weak references to the sockets your code gave an address of their own: who listens there is itself
_unheard: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # a socket whose messages reach nobody -> whom they were for


def sees(event: str, sock, address) -> None:  # pragma: no cover - only the audit hook calls it (_files.View.guard)
    """A socket is to reach an address: one that none of the stand-ins here knows of, as gevent and eventlet make their own."""
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None and os.path.normcase(os.path.dirname(frame.f_code.co_filename)) == _HERE:
        if frame.f_globals.get("__name__") == __name__:  # one of them lets it, for who asks (_running)
            return
        frame = frame.f_back
    name = _running(address)
    host = address[0] if isinstance(address, tuple) and address and isinstance(address[0], (str, bytes)) else None
    if name and (sock.type != socket.SOCK_DGRAM or event != "socket.connect"):
        Programs.lacks("service", name, True)
        raise _refused(address)
    if host is not None and not Programs.local(host):
        Programs.away(host)
        raise OSError(f"llmproof blocked a network connection to {os.fsdecode(host)}")


def _keep(sock) -> None:
    if all(ref() is not sock for ref in _bound):
        _bound.append(weakref.ref(sock))


def _placed(address, binds: bool = False):
    """An address as the system is to have it: where the socket is that a path names."""
    if not isinstance(address, (str, bytes)) or not address or os.fsdecode(address)[:1] == "\0":
        return address
    return Programs.socket(os.fsdecode(address), binds)


def _whole(path: str) -> str:
    """A socket's path in full. One that starts with a null is no file's."""
    return path if path[:1] == "\0" else os.path.normpath(os.path.join(Programs.folder(), path))


def _is_yours(place: int | str) -> bool:
    """Whether your code itself has a socket at this port, or at this path."""
    for sock in [ref() for ref in _bound]:
        try:
            at: typing.Any = None if sock is None else sock.getsockname()
        except OSError:  # it closed it
            continue
        if at and place == (at[1] if isinstance(at, tuple) else _whole(os.fsdecode(at))):
            return True
    return False


def _running(address) -> str:
    """The program of your machine's own that an address is of, by its port or its path. "" where your code may reach it: a server
    of its own, a path it put something at, what multiprocessing started for it, llmproof's proxy. Another machine is for the
    harness to refuse."""
    if isinstance(address, (str, bytes)) and address:
        path, asks = os.fsdecode(address), _caller()
        if _placed(path) != path or _is_yours(_whole(path)) or asks is not None and str(asks.f_globals.get("__name__")).startswith("multiprocessing."):
            return ""
        return _named(path).replace("\0", "@")
    if not (isinstance(address, tuple) and len(address) > 1 and isinstance(address[0], (str, bytes)) and isinstance(address[1], int)):
        return ""  # what Python itself refuses, or no network's
    host, port = address[:2]
    return "" if not Programs.local(host) or port in Programs.proxies or _is_yours(port) else f"localhost:{port}"


def _refused(address=()) -> OSError:
    """What connecting raises where nothing listens."""
    if isinstance(address, (str, bytes)):
        return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
    if os.name == "nt":
        return OSError(0, "No connection could be made because the target machine actively refused it", None, 10061)
    return ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))


def _is_any(host) -> bool:
    """Whether an address stands for each of this machine's own: a server there is one for other machines too."""
    try:
        return host == "" or isinstance(host, str) and ipaddress.ip_address(host).is_unspecified
    except ValueError:  # a name
        return False


def _binds(real):
    @functools.wraps(real)
    def bind(self, address):
        __tracebackhide__ = True
        if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and address and _is_any(address[0]):
            address = ("::1" if self.family == socket.AF_INET6 else "127.0.0.1", *address[1:])  # no other machine reaches it
        real(self, _placed(address, True))
        _keep(self)
    return bind


def _connects(real, gives: bool = False):
    """gives: connect_ex, which gives the error's number instead of raising it."""
    @functools.wraps(real)
    def connect(self, address):
        __tracebackhide__ = True
        name = _running(address)
        if name and self.type != socket.SOCK_DGRAM:
            Programs.lacks("service", name, True)
            error = _refused(address)
            if gives:
                return error.errno
            raise error
        found = real(self, _placed(address))  # for messages: none is sent yet
        if name:
            _unheard[self] = name
        elif self.type == socket.SOCK_DGRAM:
            _unheard.pop(self, None)
            _keep(self)
        return found
    return connect


def _whose(sock) -> str:
    """The program of your machine's own that what this socket sends goes to, or "" for none."""
    try:
        return _unheard.get(sock, "") and sock.getpeername() and _unheard[sock]
    except OSError:  # it sends to one address after another
        return ""


def _lost(sock, name: str, parts) -> int:
    """A message to such a program, a counter for the agent that collects them, say: it goes nowhere. Gives how long it is."""
    size = 0
    for part in parts:
        try:
            size += memoryview(part).nbytes
        except TypeError:
            raise TypeError(f"a bytes-like object is required, not {type(part).__name__!r}") from None
    _unheard[sock] = name
    Programs.lacks("service", name, False)
    return size


def _sends(real, gives: bool = True):
    """gives: send, which gives how much of it was sent. sendall doesn't."""
    @functools.wraps(real)
    def send(self, data, *flags):
        __tracebackhide__ = True
        name = _whose(self)
        if not name:
            return real(self, data, *flags)
        size = _lost(self, name, [data])
        return size if gives else None
    return send


def _sends_to(real):
    @functools.wraps(real)
    def sendto(self, data, *where):
        __tracebackhide__ = True
        name = _running(where[-1]) if where else ""
        if name:
            return _lost(self, name, [data])
        size = real(self, data, *where[:-1], *map(_placed, where[-1:]))
        _keep(self)  # and what answers it may
        return size
    return sendto


def _sends_parts(real):
    @functools.wraps(real)
    def sendmsg(self, buffers, ancdata=(), flags=0, address=None):
        __tracebackhide__ = True
        name = _whose(self) if address is None else _running(address)
        return _lost(self, name, buffers) if name else real(self, buffers, ancdata, flags, _placed(address))
    return sendmsg


def _hears(real):
    @functools.wraps(real)
    def receive(self, *args, **options):
        __tracebackhide__ = True
        name = _unheard.get(self)
        if not name:
            return real(self, *args, **options)
        Programs.lacks("service", name, True)
        wait = self.gettimeout()
        if wait is None:  # it would wait for ever
            raise _refused()
        raise socket.timeout("timed out") if wait else BlockingIOError(errno.EWOULDBLOCK, os.strerror(errno.EWOULDBLOCK))
    return receive


_SOCKETS: dict = {
    "bind": _binds, "connect": _connects, "connect_ex": functools.partial(_connects, gives=True), "send": _sends,
    "sendall": functools.partial(_sends, gives=False), "sendto": _sends_to, "sendmsg": _sends_parts, "recv": _hears,
    "recv_into": _hears, "recvfrom": _hears, "recvfrom_into": _hears, "recvmsg": _hears, "recvmsg_into": _hears}


def _by_windows(swap: typing.Callable) -> None:
    """On Windows, asyncio connects and sends through the system's own calls, never the socket's methods."""
    if sys.platform != "win32":
        return
    from asyncio import windows_events

    proactors = windows_events.IocpProactor
    real_connect, real_send, real_send_to = proactors.connect, proactors.send, proactors.sendto

    def sent(proactor, size: int):
        future = proactor._loop.create_future()
        future.set_result(size)
        return future

    def connect(self, conn, address):
        name = _running(address)
        if name and conn.type != socket.SOCK_DGRAM:
            Programs.lacks("service", name, True)
            raise _refused(address)
        if name:
            _unheard[conn] = name
        return real_connect(self, conn, address)

    def send(self, conn, buf, flags=0):
        name = _whose(conn)
        return sent(self, _lost(conn, name, [buf])) if name else real_send(self, conn, buf, flags)

    def send_to(self, conn, buf, flags=0, addr=None):
        name = _running(addr)
        return sent(self, _lost(conn, name, [buf])) if name else real_send_to(self, conn, buf, flags, addr)

    async def connect_pipe(self, address):
        Programs.lacks("service", os.fsdecode(address), True)
        raise _refused(address)

    for name, function in (("connect", connect), ("send", send), ("sendto", send_to), ("connect_pipe", connect_pipe)):
        swap(proactors, name, function)


# ---------------------------------------------------------------- packages that reach something by themselves

def _its_own(module, name: str, *said) -> Exception:
    """The error a package raises, of a class of its own, or of Python's where it has none of this name."""
    kind: typing.Any = getattr(module, name, None) or getattr(builtins, name, OSError)
    try:
        return kind(*said)
    except TypeError:  # which this version of the package makes from something else
        return OSError(*said[-1:])


# Where the words for a database's driver say which machine it is on, and the port: "db.example.com", "db,1433", "[::1]:5432"
_A_HOST = re.compile(r"(?:tcp:)?([\w.-]+|\[[^\]]*\])(?:\\[^,:]*)?(?:[,:]\s*(\d+))?", re.IGNORECASE)
_A_URL = re.compile(r"[a-z][\w+.-]*://(?:[^/?#]*@)?([^/?#@]*)", re.IGNORECASE)
_HOST_IS = re.compile(r"(?:^|[\s;(])(?:host|hostaddr|hostname|server|data source|address|addr)\s*=\s*'?([^\s;'()]+)", re.IGNORECASE)
_PORT_IS = re.compile(r"(?:^|[\s;(])port\s*=\s*'?(\d+)", re.IGNORECASE)


def _server(args: tuple, options: dict, port: int, place: int) -> tuple[str, int]:
    """The machine a database is asked for at, and the port: your own, and the driver's, where its words name none. Nothing else
    is taken from them, as a password may be among them. place: which of the arguments says where."""
    given = {str(name).lower(): value for name, value in options.items() if value}
    said = (given.get("dsn"), given.get("conninfo"), *args[place:place + 1], *(one for one in args[:1] if "@" in str(one)))
    text = next((os.fsdecode(one) for one in said if one and isinstance(one, (str, bytes))), "")
    named = _A_URL.match(text) or (_HOST_IS.search(text) if "=" in text else None)
    where = named[1] if named else "" if "=" in text else text.rpartition("@")[2].lstrip("/").partition("/")[0]
    where = next((str(given[name]) for name in ("host", "hostaddr", "server") if name in given), where)
    host = _A_HOST.match(where)
    ports = (given.get("port"), host and host[2], (_PORT_IS.search(text) or ("", ""))[1], port)
    return (host[1].strip("[].") if host else "") or "localhost", int(next(str(one) for one in ports if str(one).isdigit()))


def _database(module, path: str, real, port: int, place: int = 0, first: tuple = ()):
    """A driver written in C, or that hands its work to a library that is. first: what its errors hold before their text."""
    def connect(*args, **options):
        __tracebackhide__ = True
        host, at = _server(args, options, port, place)
        if Programs.local(host):
            Programs.lacks("service", f"localhost:{at}", True)
            why = f'connection to server at "{host}", port {at} failed: Connection refused'
        else:
            Programs.away(host)
            why = f"llmproof blocked a network connection to {host}"
        raise _its_own(module, "OperationalError", *first, why)
    return connect


def _mongo(module, path: str, real):
    """pymongo connects through sockets, in threads of its own, and waits 30 seconds for one of its servers to answer."""
    def selects(self, *args, **options):
        __tracebackhide__ = True
        for host, port in sorted(self._settings.seeds, key=str):
            if Programs.local(host):
                Programs.lacks("service", f"localhost:{port}", True)
            else:
                Programs.away(host)
        raise _its_own(module, "ServerSelectionTimeoutError", f"{host}:{port}: [Errno {errno.ECONNREFUSED}] Connection refused")
    return selects


def _application(module, path: str, real):
    """Another application, which Windows starts for your code, or finds running (COM): Outlook, Excel, a shell."""
    def asks(*args, **options):
        __tracebackhide__ = True
        name = next((one for one in (*args, *options.values()) if isinstance(one, str)), "with no name")
        Programs.lacks("application", _named(name)[:100], True)
        if hasattr(module, "pythoncom"):
            raise module.pythoncom.com_error(-2147221005, "Invalid class string", None, None)
        raise OSError(0, "Invalid class string", None, -2147221005)
    return asks


def _shown(value) -> str:
    """An argument as text, alike in every run."""
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    if isinstance(value, (str, os.PathLike)):
        return repr(_named(os.fsdecode(value)))
    if isinstance(value, (list, tuple)):
        return f"({', '.join(map(_shown, value))})"
    return repr(value) if value is None or isinstance(value, (bytes, bool, int, float)) else f"<{type(value).__name__}>"


def _do(name: str, args, options: dict) -> None:
    """Note what is to be done to your machine, as the call of it: pyautogui.click(10, 20). Nobody does it."""
    if not Programs.unknown and len(Programs.told) < _MOST:
        given = [*map(_shown, args), *(f"{key}={_shown(value)}" for key, value in options.items())]
        Programs.told.append(_cut(f"{name}({', '.join(given)})"))
    if threading.get_ident() != Programs.thread:
        Programs.how.add("thread")


def _is_method(path: str, real) -> bool:
    return "." in path and isinstance(real, types.FunctionType)


def _acts(module, path: str, real, gives=None):
    """What clicks, types, speaks, or tells the system something: noted as a command is, and as little done."""
    def act(*args, **options):
        _do(f"{module.__name__}.{path}", args[1:] if _is_method(path, real) else args, options)
        return gives
    return act


def _asks_you(module, path: str, real, gives=None):
    """What waits for you to press a key, or to answer: nobody does."""
    def asks(*args, **options):
        Programs.lacks("device", "the keyboard", True)
        return gives
    return asks


def _device(module, path: str, real, what: str, error: tuple):
    """Something your machine has: it isn't there for your code, which gets the error it gets where there is none."""
    def asks(*args, **options):
        __tracebackhide__ = True
        Programs.lacks("device", what, True)
        raise _its_own(module, *error)
    return asks


def _puts(module, path: str, real, what: str, key: int = 0):
    """What puts something where your machine keeps it, by the first arguments (key): it is there for the rest of the call alone."""
    act = _acts(module, path, real)

    def puts(*args, **options):
        act(*args, **options)
        Programs.held[what, tuple(map(str, args[:key]))] = args[key] if len(args) > key else None
    return puts


def _takes(module, path: str, real, what: str, key: int = 0, empty=None):
    """What takes it from there: what the call itself put there, and nothing of yours."""
    def takes(*args, **options):
        place = what, tuple(map(str, args[:key]))
        if place not in Programs.held:
            Programs.lacks("device", what, True)
        return Programs.held.get(place, empty)
    return takes


def _window(module, path: str, real):
    def create(*args):
        __tracebackhide__ = True
        if not args[5:6] or not args[5]:  # Tcl alone, which opens none
            return real(*args)
        Programs.lacks("display", "", True)
        raise _its_own(module, "TclError", "no display name and no $DISPLAY environment variable")
    return create


def _camera(module, path: str, real):
    def capture(*args, **options):
        if not isinstance(args[0] if args else options.get("index"), int):  # a film, or none yet
            return real(*args, **options)
        Programs.lacks("device", "the camera", True)
        return real()
    return capture


def _port(module, path: str, real):
    def opens(self):
        __tracebackhide__ = True
        Programs.lacks("device", f"the serial port {self.port}", True)
        raise _its_own(module, "SerialException", f"could not open port {self.port!r}: {os.strerror(errno.ENOENT)}")
    return opens


def _pipe(module, path: str, real):
    def create(name, *args, **options):
        __tracebackhide__ = True
        if not re.match(r"\\\\[.?]\\pipe\\", str(name), re.IGNORECASE):
            return real(name, *args, **options)
        Programs.lacks("service", str(name), True)
        raise _its_own(module, "error", 2, "CreateFile", "The system cannot find the file specified.")
    return create


def _native(module, path: str, real):
    """What Windows' own libraries, and C's, have that acts outside your code (_NATIVE), as ctypes finds it."""
    def finds(self, name):
        found = real(self, name)
        if name not in _NATIVE:
            return found

        def act(*args):
            if not Programs.on:
                return found(*args)
            library = re.split(r"[\\/]", str(self._name or "C"))[-1]
            _do(f"{library}.{name}", [getattr(arg, "value", arg) for arg in args], {})
            return 0 if name == "system" else 42  # done, as each of them says so: ShellExecute by a number over 32
        return _Native(found, act)
    return finds


class _Native(_StandIn):
    """One of them, as ctypes gives it. Its types go to the real one, for when the stand-ins are gone."""

    def __setattr__(self, name, value):
        if name in ("argtypes", "restype", "errcheck"):
            setattr(vars(self)["__wrapped__"], name, value)
        super().__setattr__(name, value)


def _by_asyncio(module, path: str, real):
    """uvloop connects by itself. asyncio's own loops do what its do, through Python's sockets."""
    def makes(*args, **options):
        if path == "install":  # they are what your code has already
            return None
        if path == "run":
            options.pop("loop_factory", None)
            return asyncio.run(*args, **options)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return asyncio.new_event_loop() if path == "new_event_loop" else asyncio.DefaultEventLoopPolicy()
    return makes


def _spares(module, path: str, real):
    """psutil ends another process by no function of Python's own on Windows. None but your code's own ends, or stops."""
    def end(self, *args):
        if _is_own(self.pid):
            return real(self, *args)
        if self.pid != PID:
            name = path.rpartition(".")[2]
            _tell([["kill", *([] if name == "kill" else [f"({name})"]), str(self.pid)]])
        return None
    return end


_postgres, _mysql, _oracle, _of_microsoft = (functools.partial(_database, port=port) for port in (5432, 3306, 1521, 1433))
_clicks = ("click leftClick rightClick middleClick doubleClick tripleClick moveTo move moveRel dragTo drag dragRel mouseDown mouseUp "
           "scroll hscroll vscroll write typewrite press keyDown keyUp hotkey")
_NO_SOUND = "the loudspeaker or the microphone"
# What each reaches by itself, by no socket, program or file of Python's own: the names of what does -> what stands in for it
_PACKAGES: dict = {
    "psutil": {_spares: "Process.suspend Process.resume Process.terminate Process.kill Process.send_signal"},
    # the drivers of databases
    "psycopg2": {_postgres: "connect"},
    "psycopg": {_postgres: "connect Connection.connect AsyncConnection.connect"},
    "MySQLdb": {functools.partial(_mysql, first=(2003,)): "connect Connect Connection"},
    "mysql.connector": {_mysql: "connect"},
    "pymssql": {_of_microsoft: "connect"},
    "pyodbc": {functools.partial(_of_microsoft, first=("08001",)): "connect"},
    "oracledb": {_oracle: "connect connect_async create_pool create_pool_async"},
    "cx_Oracle": {functools.partial(_oracle, place=2): "connect Connection SessionPool"},
    "ibm_db_dbi": {functools.partial(_database, port=50000): "connect pconnect"},
    **dict.fromkeys(("pymongo.topology", "pymongo.synchronous.topology", "pymongo.asynchronous.topology"),
                    {_mongo: "Topology.select_servers"}),
    # asyncio's loops, written in C
    "uvloop": {_by_asyncio: "install run new_event_loop EventLoopPolicy"},
    "winloop": {_by_asyncio: "install run new_event_loop EventLoopPolicy"},
    # other applications, and other programs' pipes, on Windows
    "win32com.client": {_application: "Dispatch DispatchEx DispatchWithEvents GetActiveObject GetObject"},
    "comtypes.client": {_application: "CreateObject GetActiveObject CoGetObject"},
    "win32file": {_pipe: "CreateFile"},
    "ctypes": {_native: "CDLL.__getitem__"},
    "win32service": {_acts: "StartService ControlService CreateService DeleteService ChangeServiceConfig"},
    # the screen, the mouse and the keyboard
    "_tkinter": {_window: "create"},
    "cv2": {_acts: "imshow namedWindow moveWindow resizeWindow setWindowTitle setMouseCallback createTrackbar destroyWindow "
                   "destroyAllWindows", functools.partial(_asks_you, gives=-1): "waitKey waitKeyEx pollKey", _camera: "VideoCapture"},
    "PIL.ImageGrab": {functools.partial(_device, what="the screen", error=("OSError", "screen grab failed")): "grab",
                      functools.partial(_takes, what="the clipboard"): "grabclipboard"},
    "pyautogui": {_acts: _clicks, functools.partial(_acts, gives=contextlib.nullcontext()): "hold",
                  _asks_you: "alert confirm prompt password"},
    "pydirectinput": {_acts: _clicks},
    "keyboard": {_acts: "send press release press_and_release write hook on_press on_release add_hotkey block_key remap_key",
                 _asks_you: "read_event wait", functools.partial(_asks_you, gives=""): "read_key read_hotkey",
                 functools.partial(_asks_you, gives=False): "is_pressed"},
    "mouse": {_acts: "click double_click right_click press release move drag wheel hook on_click"},
    "pynput.keyboard": {_acts: "Controller.press Controller.release Controller.type Controller.touch"},
    "pynput.mouse": {_acts: "Controller.press Controller.release Controller.click Controller.move Controller.scroll "
                            "Controller._position_set"},
    "win32api": {functools.partial(_acts, gives=1): "MessageBox MessageBoxEx ShellExecute", _acts: (
        "keybd_event mouse_event SetCursorPos TerminateProcess ExitWindowsEx InitiateSystemShutdown")},
    "win32gui": {functools.partial(_acts, gives=1): "MessageBox PostMessage SendMessage SetForegroundWindow ShowWindow MoveWindow "
                                                    "SetWindowPos Shell_NotifyIcon"},
    # what else a machine has one of
    "winsound": {_acts: "Beep PlaySound MessageBeep"},
    "playsound": {_acts: "playsound"},
    "pyttsx3": {functools.partial(_device, what="the loudspeaker", error=("RuntimeError", "no audio device")): "init"},
    "sounddevice": {functools.partial(_device, what=_NO_SOUND, error=("PortAudioError", "Error querying device -1")): (
        "play rec playrec Stream InputStream OutputStream RawStream RawInputStream RawOutputStream")},
    "pyaudio": {functools.partial(_device, what=_NO_SOUND, error=(
        "OSError", -9996, "Invalid input device (no default output device)")): "PyAudio.open"},
    "serial": {_port: "Serial.open"},
    "pyperclip": {functools.partial(_puts, what="the clipboard"): "copy",
                  functools.partial(_takes, what="the clipboard", empty=""): "paste"},
    "win32clipboard": {functools.partial(_device, what="the clipboard", error=("error", 5, "OpenClipboard", "Access is denied.")):
                       "OpenClipboard"},
    "win32print": {functools.partial(_device, what="the printer", error=("error", 1801, "OpenPrinter", "The printer name is invalid.")):
                   "OpenPrinter"},
    "keyring": {functools.partial(_puts, what="the password store", key=2): "set_password delete_password",
                functools.partial(_takes, what="the password store", key=2): "get_password get_credential"},
    "syslog": {_acts: "syslog"},
}
_NATIVE = set(
    "MessageBoxA MessageBoxW MessageBoxExA MessageBoxExW MessageBeep Beep SystemParametersInfoA SystemParametersInfoW LockWorkStation "
    "ExitWindowsEx InitiateSystemShutdownW SetSuspendState mouse_event keybd_event SendInput SetCursorPos SetWindowsHookExA "
    "SetWindowsHookExW BlockInput ShellExecuteA ShellExecuteW ShellExecuteExW Shell_NotifyIconA Shell_NotifyIconW TerminateProcess "
    "WinExec SHEmptyRecycleBinA SHEmptyRecycleBinW OpenClipboard EmptyClipboard SetClipboardData mciSendStringA mciSendStringW "
    "system reboot".split())
# What keeps a package written in C from your screen, your loudspeaker, and what runs on your machine, told by the environment
UNSEEN = {"MPLBACKEND": "Agg", "QT_QPA_PLATFORM": "offscreen", "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy",
          "DBUS_SESSION_BUS_ADDRESS": "unix:path=/llmproof/none", "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/llmproof/none",
          "grpc_proxy": "http://127.0.0.1:9", "no_grpc_proxy": "none.invalid"}


def _in_its_place(path: str, real, function: typing.Callable):
    """What a package has in the place of something of its own, for as long as the stand-ins are there: a class where that is one,
    for your code to make its own of, and a method where that is one."""
    if isinstance(real, type) and real.__flags__ & 1 << 10:  # one that others can be made of (Py_TPFLAGS_BASETYPE)
        def makes(cls, *args, **options):
            __tracebackhide__ = True
            return (function if Programs.on else real)(*args, **options)
        return type(real.__name__, (real,), {"__new__": makes, "__module__": real.__module__, "__doc__": real.__doc__, "_llmproofs": True})
    if not _is_method(path, real):
        def stands(*args, **options):
            __tracebackhide__ = True
            return (function if Programs.on else real)(*args, **options)
        return _StandIn(real, stands)

    @functools.wraps(real)
    def method(self, *args, **options):
        __tracebackhide__ = True
        return (function if Programs.on else real)(self, *args, **options)
    setattr(method, "_llmproofs", True)
    return method


_late: set = set()  # those of _PACKAGES written in C, whose names may not be there yet as they load


def _see_to_late() -> None:
    for name in list(_late):
        if name in sys.modules:
            loaded(name)
            _late.discard(name)


def loaded(name: str, module=None, swap: typing.Callable = setattr) -> None:
    """One of _PACKAGES has loaded: put in place what stands in for what it has."""
    module = module or sys.modules[name]
    for maker, paths in _PACKAGES[name].items():
        for path in paths.split():
            *holders, last = path.split(".")
            try:
                holder = functools.reduce(getattr, holders, module)
                real = getattr(holder, last)
            except AttributeError:  # another version of it, or its names aren't there yet
                continue
            if not getattr(real, "_llmproofs", False):
                swap(holder, last, _in_its_place(path, real, maker(module, path, real)))


class _Loads(importlib.machinery.SourceFileLoader):
    """Loads one of _PACKAGES from its file, with a call of loaded() at the end of it."""

    def path_stats(self, path):
        raise OSError("llmproof: this text isn't the file's own, so no bytecode kept for the file is either")

    def get_data(self, path):
        ends = f"\n\nimport sys\nsys.modules[{__name__!r}].loaded({self.name!r})\n".encode()
        return super().get_data(path) + (ends if path == self.path else b"")


class _LoadsNative(importlib.machinery.ExtensionFileLoader):
    """Loads one written in C, most of which have their names from the start."""

    def create_module(self, spec):
        module = super().create_module(spec)
        loaded(self.name, module)
        return module


class _Finder:
    """The first of the finders, for _PACKAGES alone."""

    def find_spec(self, fullname, path=None, target=None):
        if _late:
            _see_to_late()
        if fullname not in _PACKAGES:
            return None
        for finder in sys.meta_path:
            find = getattr(finder, "find_spec", None) if finder is not self else None
            spec = find(fullname, path, target) if find is not None else None
            if spec is not None:
                for loader in (_Loads, _LoadsNative):
                    if type(spec.loader) is loader.__base__:
                        spec.loader = loader(spec.loader.name, spec.loader.path)
                if type(spec.loader) is not _Loads:  # the others get theirs a step later: seen to as anything else is imported,
                    _late.add(fullname)  # or as the next call starts
                return spec
        return None


# ---------------------------------------------------------------- put in place

def _by_each_name(path: str) -> tuple:
    return tuple({os.path.abspath(path): None, os.path.realpath(path): None})


def install(root, swap: typing.Callable = setattr) -> None:
    """Put the stand-ins in place, unless they are. root: your project's folder. swap: what puts each there, as monkeypatch.setattr
    does, which takes them away when a test ends."""
    if Programs.on:
        return
    with contextlib.suppress(ImportError):  # now, so that what stands in for it is there from the first call on
        if sys.platform == "win32":
            import winsound  # noqa: F401
        else:
            import syslog  # noqa: F401
    places: dict = {}  # id of what was somewhere -> that, and what stands in for it now

    def put(holder, name: str, made) -> None:
        was = getattr(holder, name, None)
        swap(holder, name, made)
        if was is not None:
            places[id(was)] = was, made

    swap(Programs, "on", True)
    Programs.roots, Programs.process = _by_each_name(root), os.getpid()
    Programs.others = tuple((path, stands) for folder, stands in ((tempfile.gettempdir(), "<temp>/"), (os.path.expanduser("~"), "~/"))
                            for path in _by_each_name(folder))
    popen: typing.Any = subprocess.Popen
    for name, stands_in in (("_execute_child", _starts), ("communicate", _talks), ("poll", _polls), ("wait", _ends)):
        swap(popen, name, stands_in(getattr(popen, name)))
    swap(popen, "returncode", _heard("returncode"))
    for name in ("stdout", "stderr", "returncode"):
        swap(subprocess.CompletedProcess, name, _heard(name))
    swap(subprocess.CalledProcessError, "__init__", _checked(subprocess.CalledProcessError.__init__))
    for name, stands_in in _WAYS.items():
        if hasattr(os, name):
            put(os, name, _StandIn(getattr(os, name), stands_in(getattr(os, name))))
    put(webbrowser, "open", _browses(webbrowser.open))
    put(shutil, "which", _finds(shutil.which))
    for name in _SOON:
        made = _starts_soon(getattr(asyncio, name), name.endswith("shell"))
        for module in (asyncio, asyncio.subprocess):
            put(module, name, made)
    for name, stands_in in _SOCKETS.items():
        if hasattr(socket.socket, name):
            swap(socket.socket, name, stands_in(getattr(socket.socket, name)))
    _by_windows(swap)
    for name in _PACKAGES:
        if name in sys.modules:
            loaded(name, swap=put)
    swap(sys, "meta_path", [_Finder(), *sys.meta_path])
    for module in list(sys.modules.values()):  # from os import system: a name of its own for the function
        for name, value in list(getattr(module, "__dict__", {}).items()) if isinstance(module, types.ModuleType) else ():
            if id(value) in places and module.__name__ != __name__:
                swap(module, name, places[id(value)][1])
