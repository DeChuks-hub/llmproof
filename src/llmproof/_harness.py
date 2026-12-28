"""Calls changed functions on generated inputs and records exactly what they do.

llmproof copies this file into a temporary folder and runs it with the project's
own Python, so it uses only the standard library and never imports llmproof.

    python llmproof_harness.py JOB.json

The job names a module and the functions to call. The harness either plans new
inputs or replays the inputs it is given, calls each function, and writes what
happened to the job's "out" file. Inputs and results are small JSON "recipes",
so the same input can be rebuilt in another process (the old version of the
code, or a mutant) and written into a test file.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import collections
import collections.abc as cabc
import contextlib
import copy
import copyreg
import dataclasses
import datetime
import decimal
import dis
import enum
import faulthandler
import fractions
import functools
import hashlib
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import inspect
import io
import ipaddress
import itertools
import json
import linecache
import locale
import logging
import mmap
import numbers
import operator
import os
import pathlib
import pkgutil
import random
import re
import struct
import sys
import sysconfig
import textwrap
import threading
import time
import traceback
import types
import typing
import weakref

# ------------------------------------------------------------------ safety

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


def _is_local(host: object) -> bool:
    """This machine's own addresses only: 127.x.x.x and ::1, as numbers, and 0.0.0.0, which stands for each of its own. A name
    that only starts like one (127.attacker.example) is a name for DNS to look up, so it is not local."""
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).strip("[]").split("%")[0].lower()
    if host in _LOCAL_HOSTS:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)  # ::ffff:127.0.0.1
    return address.is_loopback or address.is_unspecified or bool(mapped and mapped.is_loopback)


class Away:
    """How often the code under test reached for another machine, refused here or sent to the run's proxy (which
    refuses it), and the last one it named. What a call that did returned or raised tells nothing about the code, as
    the other machine would have answered it, so the call is left out (_stayed)."""

    times = 0
    host = ""

    @classmethod
    def reached(cls, host: object = "") -> None:
        cls.times += 1
        cls.named(host)

    @classmethod
    def named(cls, host: object) -> None:
        if host:  # what names no machine never erases the name found before it
            cls.host = (host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)).strip("[]")[:100]


class Lacks:
    """What the code under test asked this machine for: a program, a service, an answer at the keyboard, a package, a file,
    an environment variable, each as (kind, name). Run for real, the code has them. So what a call did for want of one
    says nothing about the change, unless the other version asked for the same (outcomes.same_outcome)."""

    tick = 0
    asked: dict = {}  # what it asked for, there or not -> the tick it last did
    missed: dict = {}  # of those, what another program or person would have answered, whatever the code did without it
    started: list = []  # (process, program) for each program the call started
    loading = False  # as the module loads, what only a package it uses asks for isn't noted
    hidden: frozenset = frozenset()  # environment variables that are set, which llmproof keeps from the code (sandbox.scrub)
    # Environment variables that aren't set, which your code asked for with no default of its own -> whether it can't do
    # without (os.environ["X"]): in the call going on, and in every call whose input didn't name them
    blank: dict = {}
    unset: dict = {}
    elsewhere: set = set()  # and those a package it uses asked for

    @classmethod
    def ask(cls, kind: str, name: str = "", missed: bool = False) -> None:
        if cls.loading and not _yours() or _unanswered():  # what it asks for after that came of an answer nobody gave
            return
        cls.tick += 1
        cls.asked[kind, name] = cls.tick
        if missed:
            cls.missed[kind, name] = cls.tick

    @classmethod
    def ended(cls) -> None:
        """Note how each program the call started has ended: one still running has said nothing yet."""
        for process, name in cls.started:
            cls.ask("program", name, missed=bool(process.poll()))
        cls.started.clear()

    @classmethod
    def settle(cls, texts: set) -> None:
        """Keep the variables the call asked for, less those its input named (texts): setting("HOME") asks for HOME."""
        for name, needed in cls.blank.items():
            if not _given(name, texts):
                cls.unset[name] = needed or cls.unset.get(name, False)
        cls.blank.clear()


PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
# How a request sent to a proxy starts: "CONNECT api.example.com:443 HTTP/1.1", "GET http://api.example.com/ HTTP/1.1"
_ASKED_OF_A_PROXY = re.compile(rb"[A-Z]+ (?:[a-z][a-z0-9+.-]*://)?(?:[^\s/@]*@)?(\[[^\]\s]*\]|[^\s/:?#]+)")


def _proxy_ports() -> set:
    """The ports of this machine that the run's proxy settings name: what connects there asks for another machine."""
    from urllib.parse import urlsplit

    found = set()
    for name in PROXY_NAMES:
        try:
            url = urlsplit(os.environ.get(name, ""))
            if url.port and _is_local(url.hostname or ""):
                found.add(url.port)
        except ValueError:  # no URL
            continue
    return found


def block_network() -> None:
    """Refuse connections to anything but this machine. A request sent through the run's proxy (HTTP_PROXY)
    goes to llmproof's own listener on this machine, which refuses it at once (sandbox.Refuser). Each is counted (Away).
    What runs on this machine, your own tests may need. A call on inputs llmproof made up reaches none of it (_programs.py).

    This stops accidental network calls from the code under test. It is not a
    security boundary: code that is trying to get around it can.
    """
    import socket

    proxies = _proxy_ports()
    asking: weakref.WeakSet = weakref.WeakSet()  # connections to the proxy yet to say which machine they are for

    def check(address, sock=None):
        if not isinstance(address, tuple) or not address:
            return
        if not _is_local(address[0]):
            Away.reached(address[0])
            raise OSError(f"llmproof blocked a network connection to {address[0]}")
        if sock is not None and address[1] in proxies:
            Away.reached()
            asking.add(sock)

    def asks(sock, data):
        if sock in asking:
            asking.discard(sock)
            line = _ASKED_OF_A_PROXY.match(bytes(memoryview(data)[:500]))
            if line:
                Away.named(line.group(1))

    def own_name(host) -> bool:  # this machine's own, which a server asks for: its system knows it
        name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
        return name.lower() == socket.gethostname().lower()

    def connects(real):
        def connect(self, address):
            check(address, self)
            return real(self, address)
        return connect

    def sends(real):
        def send(self, data, *args):
            asks(self, data)
            return real(self, data, *args)
        return send

    def looks_up(real):
        def lookup(host, *args, **kwargs):
            if host is not None and not _is_local(host) and not own_name(host):
                Away.reached(host)
                raise socket.gaierror(f"llmproof blocked a network lookup of {host}")
            return real(host, *args, **kwargs)
        return lookup

    # This process's own socket methods, replaced on purpose: the network block (mypy can't see a method set)
    socket.socket.connect = connects(socket.socket.connect)  # type: ignore[method-assign]
    socket.socket.connect_ex = connects(socket.socket.connect_ex)  # type: ignore[method-assign]
    socket.socket.send = sends(socket.socket.send)  # type: ignore[method-assign]
    socket.socket.sendall = sends(socket.socket.sendall)  # type: ignore[method-assign]
    socket.getaddrinfo = looks_up(socket.getaddrinfo)
    socket.gethostbyname = looks_up(socket.gethostbyname)
    socket.gethostbyname_ex = looks_up(socket.gethostbyname_ex)
    socket.gethostbyaddr = looks_up(socket.gethostbyaddr)
    real_sendto = socket.socket.sendto

    def sendto(self, data, *args):  # UDP: sendto(data, address) or sendto(data, flags, address)
        check(args[-1] if args else None)
        return real_sendto(self, data, *args)

    socket.socket.sendto = sendto  # type: ignore[method-assign]  # as connect, above
    if sys.platform != "win32":
        real_sendmsg = socket.socket.sendmsg

        def sendmsg(self, buffers, ancdata=(), flags=0, address=None):
            check(address)
            return real_sendmsg(self, buffers, ancdata, flags, address)

        socket.socket.sendmsg = sendmsg  # type: ignore[method-assign]
    else:  # asyncio connects and sends there through Windows' own calls, never the socket's methods
        from asyncio.windows_events import IocpProactor

        real_connect, real_send, real_send_to = IocpProactor.connect, IocpProactor.send, IocpProactor.sendto

        def connect_ex(self, conn, address):
            check(address, conn)
            return real_connect(self, conn, address)

        def send(self, conn, buf, flags=0):
            asks(conn, buf)
            return real_send(self, conn, buf, flags)

        def send_to(self, conn, buf, flags=0, addr=None):
            check(addr)
            return real_send_to(self, conn, buf, flags, addr)

        IocpProactor.connect = connect_ex  # type: ignore[method-assign]
        IocpProactor.send = send  # type: ignore[method-assign]
        IocpProactor.sendto = send_to  # type: ignore[method-assign]


# ------------------------------------------------------------------ what this machine lacks

FILES: typing.Any = None  # your project's files, as the code that runs here finds them (_files.View); None without a home
PROGRAMS: typing.Any = None  # and what it asks of your machine: no program starts, and none is reached (_programs.Programs)


def find_files(home: dict) -> None:
    """Let the code that runs here find its project's files, and change none of them (_files.install)."""
    global FILES
    import llmproof_files  # beside this file, where llmproof runs it

    FILES = llmproof_files.install(home, Lacks.ask)


def stop_programs(home: dict) -> None:
    """Let the code that runs here find its project's files (find_files), start no program, but for one that only looks, and reach
    none that runs (_programs.py)."""
    global PROGRAMS
    import llmproof_programs  # first: it looks for a program with Python's own functions, not with what stands in for them

    find_files(home)
    PROGRAMS = FILES.programs = llmproof_programs.Programs
    FILES.sees = llmproof_programs.sees
    PROGRAMS.note, PROGRAMS.began, PROGRAMS.folder, PROGRAMS.socket = _asks_a_program, _started, lambda: FILES.cwd, FILES.socket
    PROGRAMS.lacks, PROGRAMS.local, PROGRAMS.away, PROGRAMS.proxies = Lacks.ask, _is_local, Away.reached, frozenset(_proxy_ports())
    os.environ.update(llmproof_programs.UNSEEN)
    llmproof_programs.install(home["root"])
    PROGRAMS.again()


def _asks_a_program(program: str, missed: bool = False) -> None:
    Lacks.ask("program", program, missed)


def _started(process, program: str) -> None:
    if not Lacks.loading or _yours():
        Lacks.started.append((process, program))


def _unanswered() -> str:
    """The program whose answer the call looked at, which nobody gave, or "" where it looked at none."""
    return "" if PROGRAMS is None else PROGRAMS.unknown


def take_part() -> None:
    """In a process your code started with multiprocessing, before any code of yours: what the one that started it has."""
    import llmproof_files

    home = llmproof_files.handed_down()
    if home is not None:
        block_network()
        stop_programs(home)


def watch_variables(hidden: list) -> None:
    """Note each environment variable the code asks for that isn't set (Lacks), and each one llmproof keeps from it."""
    Lacks.hidden = frozenset(name.upper() for name in hidden)
    os.environ.__class__ = _Variables


def watch_the_machine(home: dict, name: str) -> None:
    """Note what the code under test asks this machine for (Lacks), give it its project's files (FILES), and start no program
    for it (PROGRAMS)."""
    stop_programs(home)
    watch_variables(home.get("hidden") or [])
    sys.stdin = io.TextIOWrapper(io.BufferedReader(_Nobody()), encoding="utf-8")
    sys.argv = _Arguments([name])
    sys.meta_path.append(_NoPackage())


def _yours() -> bool:
    """Whether it is your own code that asks."""
    return FILES is not None and FILES.asks()


class _Variables(os._Environ):
    """os.environ, which notes each variable the code asks for that isn't set."""

    def __getitem__(self, name):
        try:
            return super().__getitem__(name)
        except KeyError as error:
            _without(name, needed=True)
            setattr(error, _FOR_WANT_OF, ("variable", name))
            raise

    def __contains__(self, name) -> bool:
        there = self.encodekey(name) in self._data  # type: ignore[attr-defined]  # Mapping's own asks for it by self[name]
        if not there:
            Lacks.ask("variable", name, missed=name.upper() in Lacks.hidden)
        return there

    def get(self, name, default=None):
        try:
            return super().__getitem__(name)
        except KeyError:
            _without(name, needed=False, default=default)
            return default


def _without(name: str, needed: bool, default=None) -> None:
    """Note an environment variable the code asked for that isn't set. A default the code gives is what it does without one."""
    Lacks.ask("variable", name, missed=name.upper() in Lacks.hidden)
    if default is not None and default != "":
        return
    if _yours():
        Lacks.blank[name] = needed or Lacks.blank.get(name, False)
    else:
        Lacks.elsewhere.add(name)


class _Nobody(io.RawIOBase):
    """Standard input with nobody at the keyboard: at its end from the start, and reading it is noted."""

    name = "<stdin>"

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        Lacks.ask("keyboard", missed=True)
        return 0


class _Arguments(list):
    """sys.argv for a program given no arguments, which notes that the code looks for some."""

    def __getitem__(self, place):
        if place != 0:
            Lacks.ask("arguments")
        return super().__getitem__(place)

    def __iter__(self):
        Lacks.ask("arguments")
        return super().__iter__()

    def __len__(self) -> int:
        Lacks.ask("arguments")
        return super().__len__()

    def __reduce__(self):
        """What multiprocessing hands each process your code starts: a plain list, which any process can read."""
        return list, (super().copy(),)


class _NoPackage(importlib.abc.MetaPathFinder):
    """The last of the finders, asked only for a module that none of the others found."""

    def find_spec(self, fullname, path=None, target=None):
        Lacks.ask("package", fullname)
        return None


_FOR_WANT_OF = "llmproof_for_want_of"  # on an error raised here: what it is for want of


def _wanting(error: BaseException, since: int) -> list:
    """What this machine lacks that a call raised for want of: what its error says was missing, or one that led to it."""
    if _unanswered():
        return [["answer", _unanswered()]]
    found: set = set()
    seen: list = []
    todo = [error]
    while todo and len(seen) < 50:
        one = todo.pop()
        if any(one is other for other in seen):
            continue
        seen.append(one)
        try:
            todo += [e for e in (one.__cause__, one.__context__, *getattr(one, "exceptions", ())) if isinstance(e, BaseException)]
            found.update(_want(one, since))
        except Exception:  # an error of the project's own, with attributes that raise
            continue
    return [[kind, name] for kind, name in sorted(found)]


def _want(error: BaseException, since: int) -> list:
    known = getattr(error, _FOR_WANT_OF, None)
    if known is not None:
        return [known] if known else []
    if PROGRAMS is not None and PROGRAMS.asked and str(PROGRAMS.pid) in _safe_str(error):  # a process that never started
        return [("answer", PROGRAMS.last)]
    kind, asked = (type(error).__module__, type(error).__name__), [key for key, tick in Lacks.asked.items() if tick > since]
    if kind[0].partition(".")[0] == "grpc" and "UNAVAILABLE" in _safe_str(error):  # it connects by itself (_programs.UNSEEN)
        return [("machine", "a gRPC server")]
    if isinstance(error, ModuleNotFoundError) and error.name:
        return [] if _known(error.name) else [("package", error.name)]
    if isinstance(error, FileNotFoundError) and isinstance(error.filename, (str, bytes, os.PathLike)):
        frames = traceback.extract_tb(error.__traceback__)
        if FILES is None or frames and os.path.basename(frames[-1].filename) == "subprocess.py":
            return []  # the program, which its start has noted
        place = FILES.place(error.filename)
        if place is None or FILES.made_it(error.filename):
            return []
        return [key for key in asked if key in (("kept file", place[1]), ("shared file", place[1]))] or [place]
    if kind == ("sqlite3", "OperationalError") and str(error).startswith("no such table"):
        return [key for key in asked if key[0] == "database"] or \
            [("database", name) for name in sorted(() if FILES is None else FILES.empty)]
    if kind == ("sqlite3", "OperationalError") and "readonly database" in str(error):
        return [("kept file", name) for name in sorted(() if FILES is None else FILES.big)]
    if isinstance(error, (IndexError, SystemExit)) and ("arguments", "") in asked:
        return [] if isinstance(error, SystemExit) and error.code in (None, 0) else [("arguments", "")]
    if kind[1] == "ZoneInfoNotFoundError" and not sys.modules["zoneinfo"].available_timezones():
        return [("time zones", "")]
    if isinstance(error, locale.Error):
        return [("locale", "")]
    step = error.__traceback__
    while step is not None and step.tb_next is not None:
        step = step.tb_next
    raised = "" if step is None else step.tb_frame.f_code.co_filename
    if FILES is not None and not FILES.is_yours(raised) and _FOR_A_GPU.search(str(error)):
        return [("graphics card", "")]
    if FILES is not None and os.path.basename(raised) == "configparser.py":  # it reads a file that isn't there as an empty one
        return [key for key in asked if key[0] in ("kept file", "shared file") or
                key[0] in ("file", "project file") and not FILES.has(key[1])]
    if isinstance(error, OSError) and step is not None and FILES is not None and FILES.is_pythons(raised) and "ctypes" in raised:
        return [("library", str(step.tb_frame.f_locals.get("name")))]
    if kind[1] == "TclError" and "display" in str(error):
        return [("display", "")]
    if isinstance(error, RuntimeError) and str(error).startswith("Working outside of "):  # Flask's: a request or an application
        return [("context", str(error)[len("Working outside of "):].split(" context")[0])]
    return []


_FOR_A_GPU = re.compile(r"\b(?:CUDA|NVIDIA|NVML|GPUs?\b)")
# Errors about how your code uses a package, which it raises as your module loads: a second route of the same name, a class with
# a field it can't read. Any other error of a package's own may be about this machine.
_OF_USE = {*(("builtins", name) for name in ("TypeError", "ValueError", "AttributeError", "NameError", "KeyError", "IndexError",
                                             "AssertionError")),
           *(("pydantic", name) for name in ("PydanticUserError", "PydanticSchemaGenerationError", "ConfigError")),
           ("pydantic_core", "SchemaError"), ("fastapi", "FastAPIError"), ("jinja2", "TemplateSyntaxError"),
           ("attr", "UnannotatedAttributeError"), ("django", "FieldError"),
           *(("sqlalchemy", name) for name in ("ArgumentError", "InvalidRequestError", "NoForeignKeysError",
                                               "AmbiguousForeignKeysError", "DuplicateColumnError"))}


def _reached() -> list:
    """The other machine your module reached for as it loaded, which llmproof doesn't let it do."""
    return [["machine", Away.host or "another machine"]] if Away.times else []


# Errors a system raises, or that end a program, which another machine may not: a port that is taken, no thread to be had
_OF_THE_MACHINE = (OSError, ImportError, RuntimeError, MemoryError, EOFError, SystemExit, KeyboardInterrupt)


def _not_loaded(error: BaseException) -> dict:
    """Why a module didn't load: the traceback ("detail"), what it asked for that this machine lacks ("lacks"), whether this
    machine may be why, whatever the change did ("elsewhere"), and whether it could load on none ("own"). It is your code's doing
    where a line of yours raised the error, or used Python's own library or a package in a way it refuses: a dataclass whose
    fields are in the wrong order. It may not be where a package raised it as it loaded, or the system did (OSError), or it is
    of a kind a package keeps for itself."""
    text = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    if FILES is None:
        return {"detail": text[-3000:], "lacks": [], "elsewhere": True, "own": False}
    Lacks.loading = False
    Lacks.ended()
    Lacks.blank.update({name: True for name in Lacks.elsewhere if name in _safe_str(error)})  # "set OPENAI_API_KEY", say
    lacks = _wanting(error, 0)
    lacks += [lack for lack in [*([*key] for key in sorted(Lacks.missed)), *_reached()] if lack not in lacks]
    frames = [frame for frame in traceback.extract_tb(error.__traceback__) if not FILES.is_llmproofs(frame.filename)]
    yours = [place for place, frame in enumerate(frames) if FILES.is_yours(frame.filename)]
    if yours and len(text) > 3000:  # what a package did after it can take pages
        text = f"{traceback.format_list([frames[yours[-1]]])[0]}  ...\n{text[-2500:]}"
    after = frames[yours[-1] + 1:] if yours else frames
    of_use = (type(error).__module__.partition(".")[0], type(error).__name__) in _OF_USE or \
        all(FILES.is_pythons(frame.filename) for frame in after)
    unread = isinstance(error, SyntaxError) and os.path.isabs(error.filename or "") and not FILES.is_yours(error.filename)
    elsewhere = not yours or unread or any(frame.name == "<module>" for frame in after) or bool(after) and (
        not of_use or isinstance(error, _OF_THE_MACHINE))
    said = bool(yours) and not after and (frames[-1].line or "").startswith("raise")  # your own code's word for what is wrong
    own = not elsewhere and not said and not isinstance(error, (*_OF_THE_MACHINE, NameError)) and not _of_a_version(error)
    return {"detail": text[-3000:], "lacks": lacks, "elsewhere": elsewhere, "own": own}


def _of_a_version(error: BaseException) -> bool:
    """Whether something has no such attribute in the version of its package that is here, or may be given it as the code runs. A
    module's missing names are the engine's to judge, as undefined ones are (absent.py)."""
    if not isinstance(error, AttributeError):
        return False
    held = getattr(error, "obj", None)  # Python 3.9 doesn't say
    kind = held if isinstance(held, type) else type(held)
    home = getattr(sys.modules.get(kind.__module__), "__file__", None)
    return held is None or isinstance(held, types.ModuleType) or home is not None and FILES.installed(home)


def _known(module: str) -> bool:
    """Whether a missing module is one that no other machine would have either: one of your own project's, or part of a
    package that is here."""
    top, _, inner = module.partition(".")
    if FILES is not None and FILES.has_module(top):
        return True
    return bool(inner) and getattr(sys.modules.get(top), "__file__", None) is not None


def _texts(recipe) -> set:
    """Each text and whole number in an input: what the caller gave."""
    found, todo = set(), [recipe]
    while todo:
        part = todo.pop()
        if isinstance(part, dict):
            for key, value in part.items():
                if key in ("v", "path") and isinstance(value, (str, int)):
                    found.add(str(value).replace("\\", "/"))
                todo.append(value)
        elif isinstance(part, list):
            todo += part
    return found


def _callers(row: list, params: list) -> set:
    """The texts and whole numbers the caller gave: a default the code gives is no word of the caller's."""
    return _texts([value for i, value in enumerate(row) if i >= len(params) or value != params[i].default])


def _pieces(texts) -> set:
    """The words in these texts."""
    return {piece for text in texts for piece in re.findall(r"[\w-]+", text)}


def _given(name: str, texts: set) -> bool:
    """Whether the caller named this, whole or as a part of it: load("a") opens a.json."""
    return any(text == name or any(c.isalnum() for c in text) and
               re.search(rf"(?<![^\W_]){re.escape(text)}(?![^\W_])", name) for text in texts)


def _physical_memory() -> int:
    """This machine's memory in bytes, or 0 when it can't be told."""
    try:
        if sys.platform == "win32":  # only on windows
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in ("total", "free", "page", "page_free", "virtual",
                                                            "virtual_free", "extended")]

            status = Status()
            status.length = ctypes.sizeof(Status)
            return status.total if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else 0
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")  # only on posix
    except (AttributeError, OSError, ValueError):
        return 0


PROCESS_LIMIT = 256  # processes one run of llmproof's may have at once: a fork bomb stops there
KILL_ON_JOB_CLOSE, ACTIVE_PROCESS, PROCESS_MEMORY = 0x2000, 0x8, 0x100  # Windows job object limit flags


def windows_job(flags: int, process_memory: int = 0, active_processes: int = 0):  # only on windows
    """A new Windows job object with these limits (JOBOBJECT_EXTENDED_LIMIT_INFORMATION), or None."""
    if sys.platform != "win32":
        return None  # only on posix
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("user_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6), ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    info = Extended()
    info.basic.flags = flags
    info.basic.processes = active_processes
    info.process_memory = process_memory
    job = kernel32.CreateJobObjectW(None, None)
    if job and kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # extended limits
        return job
    if job:
        kernel32.CloseHandle(job)
    return None


def _windows_memory_limit(limit: int) -> None:  # only on windows
    """Put this process (and anything it starts) in a Windows job object that caps its memory."""
    if sys.platform != "win32":
        return  # only on posix
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = windows_job(PROCESS_MEMORY, process_memory=limit)
    if job:
        kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())


def memory_limit(megabytes: int = 0) -> int:
    """The cap in bytes: ``megabytes``, or by default half the machine's memory, at least 2 GB."""
    return megabytes * 2**20 if megabytes > 0 else max(2 * 2**30, _physical_memory() // 2)


def limit_memory(megabytes: int = 0) -> None:
    """Cap this process's memory at ``megabytes``, or by default at half the machine's (at least 2 GB),
    so a call on a generated input such as [0] * (2**31 - 1) raises MemoryError instead of filling
    the machine. Best effort: where the system offers no such limit, nothing changes."""
    limit = memory_limit(megabytes)
    try:
        if sys.platform == "win32":  # only on windows
            _windows_memory_limit(limit)
            return
        import resource  # only on posix

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)  # only on posix
        if hard != resource.RLIM_INFINITY:  # only on posix
            limit = min(limit, hard)
        if soft == resource.RLIM_INFINITY or soft > limit:  # only on posix
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    except (ImportError, OSError, ValueError, AttributeError):
        pass


def limit_processes() -> None:
    """On Linux, let this process and what it starts make at most PROCESS_LIMIT more processes, so a fork
    bomb stops there (RLIMIT_NPROC counts all of this user's processes). On Windows the job object each run
    gets does the same; on macOS nothing changes."""
    if not sys.platform.startswith("linux"):
        return  # only on windows and macos
    try:  # only on linux
        import resource

        uid = os.getuid()
        mine = 0
        for entry in os.scandir("/proc"):
            if entry.name.isdigit():
                try:
                    mine += os.stat(entry.path).st_uid == uid
                except OSError:
                    continue
        soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
        limit = mine + PROCESS_LIMIT if hard == resource.RLIM_INFINITY else min(hard, mine + PROCESS_LIMIT)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_NPROC, (limit, hard))
    except (ImportError, OSError, ValueError, AttributeError):  # only on linux
        pass


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class _SwappedFileLoader(importlib.machinery.SourceFileLoader):
    """Python's own source loader, reading the module's text from a replacement file.

    The module keeps its real name and path (so tracebacks, relative imports and
    ``__file__`` work), but its source comes from the replacement written by
    llmproof. Bytecode caches are neither read nor written: a stale ``.pyc`` of
    the real file must never stand in for the replacement.
    """

    def __init__(self, fullname: str, path: str, replacement: str):
        super().__init__(fullname, path)
        self._replacement = replacement

    def get_data(self, path):
        if _same_file(path, self.path):
            with open(self._replacement, "rb") as fh:
                return fh.read()
        return super().get_data(path)

    def path_stats(self, path):
        raise OSError("llmproof: skip the bytecode cache for a swapped module")

    def set_data(self, *args, **kwargs):
        return None


class _SwapFinder(importlib.abc.MetaPathFinder):
    def __init__(self, module: str, path: str, replacement: str):
        self.module, self.path, self.replacement = module, path, replacement

    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.module:
            return None
        if not os.path.exists(self.path):
            return self._deleted(fullname, sys.path if path is None else path)
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or not spec.origin or not _same_file(spec.origin, self.path):
            return None
        spec.loader = _SwappedFileLoader(fullname, spec.origin, self.replacement)
        return spec

    def _deleted(self, fullname, folders):
        """The module whose file the change deleted, as Python found it before: in its folder's turn on the path, so
        ahead of whatever that folder holds under the name now, and after a module an earlier folder has."""
        folder = os.path.dirname(self.path)
        package = os.path.basename(self.path) == "__init__.py"
        home, before = os.path.dirname(folder) if package else folder, []
        for entry in folders:
            if isinstance(entry, str) and _same_file(entry or os.curdir, home):
                first = importlib.machinery.PathFinder.find_spec(fullname, before) if before else None
                if first is not None and first.origin:
                    return None
                spec = importlib.machinery.ModuleSpec(fullname, _SwappedFileLoader(fullname, self.path, self.replacement),
                                                      origin=self.path, is_package=package)
                if spec.submodule_search_locations is not None:
                    spec.submodule_search_locations.append(folder)
                spec.has_location = True  # so its __file__ says where it was
                return spec
            before.append(entry)
        return None


def install_override(module: str, path: str, replacement: str) -> None:
    """Make ``import module`` load the source in file ``replacement`` instead of ``path``.

    Neither file is changed. llmproof uses this to run your tests against a
    mutant without touching your working tree. Installed again (llmproof_pytest
    installs each swap before pytest starts, and llmproof's plugin once pytest
    has added its own import hook), the swap moves to the front: one swap, ahead
    of the hooks added since, as when only the plugin installed it.
    """
    sys.meta_path[:] = [finder for finder in sys.meta_path if not (
        isinstance(finder, _SwapFinder) and (finder.module, finder.path, finder.replacement) == (module, path, replacement))]
    sys.meta_path.insert(0, _SwapFinder(module, path, replacement))


SWITCH = "_llmproof_active"  # the global a switched module reads to pick a planted bug (mutate.ACTIVE)


def pick_bug(module, pick) -> None:
    """Make a switched module run planted bug ``pick`` (None: your code). What its functions cached
    with functools is forgotten first, so no planted bug's results carry over to the next."""
    if getattr(module, SWITCH, None) == pick:
        return
    for value in list(vars(module).values()):
        try:  # a module can hold objects that raise on any look inside, such as proxies
            for obj in list(vars(value).values()) if isinstance(value, type) else [value]:
                obj = obj.__func__ if isinstance(obj, (staticmethod, classmethod)) else obj
                if type(obj).__name__ == "_lru_cache_wrapper":
                    getattr(obj, "cache_clear")()  # functools.lru_cache's, known by its type's name
        except Exception:
            continue
    setattr(module, SWITCH, pick)


# ------------------------------------------------------------------ types -> specs
#
# A spec says how to make values for a parameter: ("int",), ("list", ("str",)),
# ("class", Cls, fields, hashable) and so on. ("any",) means the type was not
# declared and llmproof will guess.

_UNION_TYPES = (typing.Union,) + ((types.UnionType,) if hasattr(types, "UnionType") else ())
_LIST_LIKE = (list, cabc.Sequence, cabc.MutableSequence, cabc.Collection, cabc.Iterable, cabc.Reversible)
_ITER_LIKE = (cabc.Iterator, cabc.Generator)
_DICT_LIKE = (dict, cabc.Mapping, cabc.MutableMapping, collections.OrderedDict)
_SET_LIKE = (set, cabc.Set, cabc.MutableSet)
_ANY = ("any",)
_ANYKEY = ("anykey",)
_ALIAS = getattr(typing, "TypeAliasType", None)  # type X = ...: Python 3.12 on
_HASHABLE_KINDS = {"int", "float", "bool", "str", "bytes", "none", "decimal", "fraction", "date",
                   "datetime", "timedelta", "path", "enum", "literal", "anykey", "classes", "callable", "written", "parted", "json"}


def _hashable(spec) -> bool:
    kind = spec[0]
    if kind in _HASHABLE_KINDS:
        return True
    if kind == "tuple" or kind == "union":
        return all(_hashable(s) for s in spec[1])
    if kind in ("tuplevar", "frozenset", "near"):
        return _hashable(spec[1])
    if kind == "class":
        return spec[3]
    return False


def _key_spec(spec):
    return _ANYKEY if spec == _ANY else spec


def describe(tp, depth: int = 0):
    """Turn a type annotation into a spec.

    Returns (spec, declared). spec is None when llmproof cannot make values of
    this type. declared is False when part of the type had to be guessed, so a
    crash on such an input does not prove a bug.
    """
    if depth > 4:
        return _ANY, False
    if tp is inspect.Parameter.empty or tp is typing.Any or tp is object or isinstance(tp, str):
        return _ANY, False
    if tp is None or tp is type(None):
        return ("none",), True
    if isinstance(tp, typing.TypeVar):
        if tp.__bound__ is not None:
            return describe(tp.__bound__, depth + 1)
        if tp.__constraints__:
            return _union([describe(c, depth + 1) for c in tp.__constraints__])
        return _ANY, False
    if getattr(tp, "__supertype__", None) is not None:  # typing.NewType
        return describe(tp.__supertype__, depth + 1)
    if _ALIAS is not None and isinstance(tp, _ALIAS):  # type Grid = list[list[int]]: what it stands for
        return describe(tp.__value__, depth + 1)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if _ALIAS is not None and isinstance(origin, _ALIAS):  # an alias given its parameters: NumPy 2.5's NDArray[X]
        try:
            return describe(origin.__value__[args], depth + 1)
        except TypeError:
            return None, False
    if origin is getattr(typing, "Annotated", object()):
        return describe(args[0], depth + 1)
    if origin in _UNION_TYPES:
        return _union([describe(a, depth + 1) for a in args])
    if origin is typing.Literal:
        values = [a for a in args if isinstance(a, (bool, int, str, bytes, type(None), enum.Enum))]
        return (("literal", values), True) if values else (None, False)
    if origin is tuple:
        if not args or args == ((),):
            return ("tuple", []), True
        if len(args) == 2 and args[1] is Ellipsis:
            inner, ok = describe(args[0], depth + 1)
            return (("tuplevar", inner), ok) if inner else (None, False)
        parts = [describe(a, depth + 1) for a in args]
        if any(p[0] is None for p in parts):
            return None, False
        return ("tuple", [p[0] for p in parts]), all(p[1] for p in parts)
    if origin in _ITER_LIKE or origin in _SET_LIKE or origin is frozenset or origin in _LIST_LIKE:
        inner, ok = describe(args[0], depth + 1) if args else (_ANY, False)
        if inner is None:
            return None, False
        if origin in _ITER_LIKE:
            return ("iter", inner), ok
        if origin in _SET_LIKE or origin is frozenset:
            inner = _key_spec(inner)
            if not _hashable(inner):
                return None, False
            return ("frozenset" if origin is frozenset else "set", inner), ok
        return ("list", inner), ok
    if origin in _DICT_LIKE:
        key, kok = describe(args[0], depth + 1) if args else (_ANY, False)
        val, vok = describe(args[1], depth + 1) if len(args) > 1 else (_ANY, False)
        if key is None or val is None:
            return None, False
        key = _key_spec(key)
        if not _hashable(key):
            return None, False
        return ("dict", key, val), kok and vok
    # A function your code calls back; `f: callable` (the built-in function, written as a type) means the same
    if origin is cabc.Callable or tp is cabc.Callable or tp is callable:
        return _callable(args)
    if _is_ndarray(origin or tp):  # numpy.ndarray, NDArray[numpy.float64]
        return _ndarray_spec(args)
    if origin is type and len(args) == 1:  # type[X]: classes, passed as they are
        return _classes(args[0])
    if origin is not None:
        for abstract, spec in _ABSTRACT:  # typing.Hashable: an alias of the abstract class
            if origin is abstract and not args:
                return spec, True
        return None, False  # generics llmproof cannot build
    if isinstance(tp, type):
        return _describe_class(tp, depth)
    return None, False


def _union(parts):
    usable = [p for p in parts if p[0] is not None]
    if not usable:
        return None, False
    flat = []
    for spec, _ in usable:
        flat.extend(spec[1] if spec[0] == "union" else [spec])
    return (("union", flat) if len(flat) > 1 else flat[0]), all(p[1] for p in usable)


def _describe_class(tp, depth):
    simple = {bool: "bool", int: "int", float: "float", str: "str", bytes: "bytes",
              decimal.Decimal: "decimal", fractions.Fraction: "fraction", datetime.datetime: "datetime",
              datetime.date: "date", datetime.timedelta: "timedelta"}
    if tp in simple:
        return (simple[tp],), True
    if tp is list:
        return ("list", _ANY), False
    if tp is tuple:
        return ("tuplevar", _ANY), False
    if tp is set:
        return ("set", _ANYKEY), False
    if tp is frozenset:
        return ("frozenset", _ANYKEY), False
    if tp is dict:
        return ("dict", _ANYKEY, _ANY), False
    if issubclass(tp, pathlib.PurePath):
        return ("path",), True
    for abstract, spec in _ABSTRACT:  # a value of the kind it names: xarray's dimension names are Hashable
        if tp is abstract:
            return spec, True
    if issubclass(tp, enum.Enum):
        return (("enum", tp), True) if len(tp) else (None, False)
    if issubclass(tp, BaseException) and hasattr(tp.__init__, "__objclass__"):  # made as Python's own errors are
        made = _errors(tp)
        if made is not None:
            return made, True
    if inspect.isabstract(tp) and not getattr(tp, "_is_protocol", False) and _own_module(tp.__module__):
        return _union([_describe_class(c, depth + 1) for c in _concrete(tp)])  # what can be passed: your subclasses
    if tp.__module__ == "builtins" or inspect.isabstract(tp) or getattr(tp, "_is_protocol", False):
        return None, False
    spec, declared = _describe_init(tp, depth)
    if spec is None:
        made = _made(tp)
        if made is not None:
            return made, True  # what your own code makes is a valid value
    return spec, declared


# Errors a function that takes an exception may meet, each made as Python makes it: one that takes an Exception
# may treat a KeyError or a TimeoutError its own way.
_ERRORS = ((ValueError, ("invalid literal for int() with base 10: 'abc'",)), (KeyError, ("missing",)),
           (TypeError, ("unsupported operand type(s) for +: 'int' and 'str'",)), (RuntimeError, ("",)),
           (TimeoutError, ("timed out",)), (ConnectionError, ("connection refused",)),
           (FileNotFoundError, (2, "No such file or directory")), (PermissionError, (13, "Permission denied")),
           (IndexError, ("list index out of range",)), (NotImplementedError, ()),
           (ZeroDivisionError, ("division by zero",)))
_MESSAGES = (("something went wrong",), (), ("bad value: 'x'", 42))


def _errors(tp):
    """A spec for an exception class whose constructor is Python's own (it takes any arguments, and its type hints
    say nothing): ``tp`` made with a message, with none and with two arguments, then the common errors that are a
    ``tp`` too. Each is built once here, and kept only if it really gives a ``tp``."""
    ways = [(tp, args) for args in _MESSAGES] + [(cls, args) for cls, args in _ERRORS
                                                 if cls is not tp and issubclass(cls, tp)]
    recipes: list = []
    for cls, args in ways:
        recipe = {"newp": [cls.__module__, cls.__qualname__, [{"v": a} for a in args], {}]}
        try:
            if recipe not in recipes and isinstance(build(recipe), tp):
                recipes.append(recipe)
        except Exception:
            continue
    return ("made", tp, recipes) if recipes else None


# llmproof's own files, where a check runs them, and what Python itself has in C beside its library on Windows (_hashlib)
_NOT_YOURS = {os.path.normcase(os.path.realpath(path)) for path in (os.path.dirname(os.path.abspath(__file__)), os.path.join(sys.base_prefix, "DLLs"))}


def _own_module(name: str) -> bool:
    """A module of the project being checked: one with a file, outside the standard library and installed packages."""
    path = getattr(sys.modules.get(name), "__file__", None)
    if not path:
        return False
    real, paths = os.path.normcase(os.path.realpath(path)), sysconfig.get_paths()
    if {"site-packages", "dist-packages"} & set(real.split(os.sep)):  # installed: in a venv, the system or your home
        return False
    if os.path.dirname(real) in _NOT_YOURS:
        return False
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        folder = os.path.normcase(os.path.realpath(paths[key])) if paths.get(key) else ""
        if folder and real.startswith(folder.rstrip(os.sep) + os.sep):
            return False
    return True


def _concrete(tp) -> list:
    """The classes of your own that a parameter typed as the abstract class ``tp`` can be given: its subclasses
    that are not abstract, from the modules loaded so far (the changed function's, and those it imports), at most 6."""
    found: list = []
    todo, seen = list(tp.__subclasses__()), set()
    while todo and len(found) < 6:
        cls = todo.pop(0)
        if cls in seen:
            continue
        seen.add(cls)
        todo += cls.__subclasses__()
        if not inspect.isabstract(cls) and "<locals>" not in cls.__qualname__ and _own_module(cls.__module__):
            found.append(cls)
    return found


def _classes(tp):
    """``type[X]``: your subclasses of X that aren't abstract, then X itself if it isn't, at most six, each passed as
    the class itself. ``type[X | Y]`` takes both; ``type[T]``, the class T is bound to. ``type[Any]`` gets object,
    a guess: any class would do."""
    if isinstance(tp, typing.TypeVar):
        tp = tp.__bound__
    found: list = []
    guessed = False
    for part in typing.get_args(tp) if typing.get_origin(tp) in _UNION_TYPES else (tp,):
        if part is typing.Any:  # a class itself since Python 3.11
            part, guessed = object, True
        if not isinstance(part, type):
            return None, False  # type[Any], or a class llmproof can't name
        try:
            subclasses = _concrete(part) if part not in (object, type) else []  # never every class there is
        except TypeError:  # a metaclass's __subclasses__ wants an argument
            subclasses = []
        for cls in [*subclasses, part]:
            if cls not in found and not inspect.isabstract(cls) and "<locals>" not in cls.__qualname__ \
                    and cls.__module__ != "__main__":
                found.append(cls)
    found = found[:6]
    return (("classes", [{"ref": [c.__module__, c.__qualname__]} for c in found]), not guessed) if found else (None, False)


def _is_ndarray(tp) -> bool:
    return isinstance(tp, type) and tp.__name__ == "ndarray" and tp.__module__ == "numpy"


def _ndarray_spec(args):
    """A NumPy array of the dtype the hint names (``NDArray[numpy.int64]``), or of floats where it names none, a
    guess: not declared. Only of numbers and booleans."""
    np = sys.modules.get("numpy")
    if np is None:
        return None, False
    named = typing.get_args(args[1]) if len(args) == 2 else ()
    if named and isinstance(named[0], type) and issubclass(named[0], np.generic):
        try:
            dtype = np.dtype(named[0])
        except TypeError:  # abstract, as numpy.floating is: no dtype of its own
            dtype = np.dtype("int64" if issubclass(named[0], np.integer) else "float64") \
                if issubclass(named[0], np.number) else None
        if dtype is None or dtype.kind not in "biuf":
            return None, False  # text or dates: arrays llmproof doesn't make
        return ("ndarray", str(dtype), dtype.kind), True
    return ("ndarray", "float64", "f"), False  # no dtype named: floats, a guess


def _nd(dtype: str, values) -> dict:
    """The recipe of ``numpy.array(values, dtype=dtype)``, for values in (nested) lists."""
    def item(v):
        if isinstance(v, list):
            return {"l": [item(x) for x in v]}
        return _f(v) if isinstance(v, float) else {"v": v}
    shape, level = [], values
    while isinstance(level, list):
        shape.append(len(level))
        level = level[0] if level else None
    return {"nd": [dtype, shape, item(values)]}


_NAN, _INF = float("nan"), float("inf")
# Arrays a function that takes one meets: none at all, one value, signs, NaN and infinity, two rows. Each fits the
# smallest dtype of its kind (int8, uint8).
_ARRAY_EDGES = {"f": ([], [0.0], [-1.5, 2.5], [_NAN, 1.0], [_INF, -1.0], [[1.0, 2.0], [3.0, 4.0]], [1e-12, 1e12]),
                "i": ([], [0], [-1, 1], [100, -100], [[1, 2], [3, 4]]),
                "u": ([], [0], [1, 255], [[1, 2], [3, 4]]),
                "b": ([], [True], [True, False, True], [[True, False], [False, True]])}
_ARRAY_TYPICAL = {"f": [1.0, 2.0, 3.0], "i": [1, 2, 3], "u": [1, 2, 3], "b": [True, False]}


def _callable(args):
    """``Callable[[A], R]``: a function your code calls back, made as a lambda a test can show. One gives back its
    first argument, where that is what it must return; the others return values of R, made anew at each call. With no
    R, what it returns is a guess (not declared): your code may count on what its callbacks give back."""
    takes, gives = (args[0], args[1]) if len(args) == 2 else (Ellipsis, typing.Any)
    ret, declared = describe(gives)
    if ret is None:
        return None, False
    first = ret == _ANY or (isinstance(takes, (list, tuple)) and len(takes) > 0 and takes[0] == gives)
    return ("callable", ret, first and takes != []), declared


_NO_DEFAULT = object()
_ABSTRACT = ((cabc.Hashable, ("str",)), (numbers.Integral, ("int",)), (numbers.Real, ("float",)),
             (numbers.Rational, ("int",)), (numbers.Number, ("float",)), (numbers.Complex, ("float",)))


def _describe_init(tp, depth):
    """Describe a class by the arguments its constructor takes."""
    if dataclasses.is_dataclass(tp):
        hints = _hints(tp)
        params = [(f.name, hints.get(f.name, inspect.Parameter.empty), _field_default(f))
                  for f in dataclasses.fields(tp) if f.init]
    elif issubclass(tp, tuple) and hasattr(tp, "_fields"):  # NamedTuple
        hints = _hints(tp)
        defaults = getattr(tp, "_field_defaults", {})
        params = [(n, hints.get(n, inspect.Parameter.empty), defaults.get(n, _NO_DEFAULT)) for n in tp._fields]
    else:
        try:
            sig = inspect.signature(tp)
        except (TypeError, ValueError):
            return None, False
        hints = _hints(tp.__init__)
        params = []
        for p in sig.parameters.values():
            if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
                continue
            if p.kind is p.POSITIONAL_ONLY:
                return None, False
            params.append((p.name, hints.get(p.name, p.annotation),
                           p.default if p.default is not p.empty else _NO_DEFAULT))
    fields, declared = [], True
    for name, ann, default in params:
        spec, ok = describe(ann, depth + 1)
        if ann is inspect.Parameter.empty:
            spec, ok = (_spec_of_value(default) if default is not _NO_DEFAULT else _spec_from_name(name)), False
        recipe = to_recipe(default) if default is not _NO_DEFAULT else None
        if spec is None:
            if default is _NO_DEFAULT:
                return None, False
            continue  # leave it at its default
        fields.append((name, spec, recipe))
        declared = declared and ok
    frozen = issubclass(tp, tuple) or (dataclasses.is_dataclass(tp) and tp.__dataclass_params__.frozen)
    return ("class", tp, fields, bool(frozen)), declared


def _field_default(f):
    if f.default is not dataclasses.MISSING:
        return f.default
    if f.default_factory is not dataclasses.MISSING:
        try:
            return f.default_factory()
        except Exception:
            return _NO_DEFAULT
    return _NO_DEFAULT


class _OneHint:
    """Holds a single annotation, so typing can resolve it on its own when its neighbours fail."""

    def __init__(self, name: str, value, namespace: dict):
        self.__annotations__ = {name: value}
        self.__globals__ = namespace


def _hints(obj) -> dict:
    """Type hints of a function or class. If one annotation cannot be resolved, the others still are."""
    try:
        return typing.get_type_hints(obj)
    except Exception:
        pass
    namespace = getattr(obj, "__globals__", None)
    if namespace is None:
        module = sys.modules.get(getattr(obj, "__module__", ""))
        namespace = vars(module) if module is not None else {}
    out = {}
    for key, value in (getattr(obj, "__annotations__", None) or {}).items():
        try:
            out[key] = typing.get_type_hints(_OneHint(key, value, namespace))[key]
        except Exception:
            out[key] = inspect.Parameter.empty if isinstance(value, str) else value
    return out


def _spec_of_value(value):
    """Guess a spec from a default value (used when a parameter has no annotation)."""
    if isinstance(value, enum.Enum):
        return ("enum", type(value))
    if isinstance(value, type):  # a class: it, and your subclasses of it
        return _classes(value)[0] or _ANY
    if isinstance(value, (types.FunctionType, types.BuiltinFunctionType, types.MethodType, functools.partial)):
        return ("callable", _ANY, True)  # a function, as your default is: it, and lambdas in its place
    for kind, cls in (("bool", bool), ("int", int), ("float", float), ("str", str), ("bytes", bytes)):
        if type(value) is cls:
            return (kind,)
    if isinstance(value, (list, tuple)):
        return ("list", _ANY) if isinstance(value, list) else ("tuplevar", _ANY)
    if isinstance(value, dict):
        return ("dict", _ANYKEY, _ANY)
    return _ANY


_NAME_HINTS = (
    (re.compile(r"(^|_)(is|has|can|should|allow|enable|use)(_|$)|^(flag|verbose|strict|enabled|debug|force)$"), ("bool",)),
    (re.compile(r"(^|_)(n|i|j|k|count|num|size|index|idx|limit|offset|age|year|port|qty|quantity|level|depth|width|height|length|retries|days|hours|minutes|seconds)$"), ("int",)),
    (re.compile(r"(^|_)(price|amount|rate|ratio|score|weight|total|percent|percentage|x|y|z|lat|lon|lng|temperature|balance|fee|tax|discount)$"), ("float",)),
    (re.compile(r"(^|_)(s|name|text|string|msg|message|word|title|label|key|url|email|prefix|suffix|sep|separator|line|code|slug|token|query|username|password|path|filename|currency|value)$"), ("str",)),
    (re.compile(r"(^|_)(items|values|xs|nums|numbers|elements|lst|list|arr|array|rows|scores|prices|amounts)$"), ("list", ("int",))),
    (re.compile(r"(^|_)(mapping|config|options|params|headers|data|record|row|payload|d|dct)$"), ("dict", ("str",), _ANY)),
)


_STR_METHODS = frozenset({
    "lower", "upper", "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines", "startswith", "endswith", "replace",
    "encode", "isdigit", "isalpha", "isalnum", "isspace", "isdecimal", "isnumeric", "islower", "isupper", "title",
    "capitalize", "casefold", "swapcase", "partition", "rpartition", "zfill", "center", "ljust", "rjust", "find",
    "rfind", "expandtabs", "removeprefix", "removesuffix"})
_LIST_METHODS = frozenset({"append", "extend", "insert", "sort", "reverse", "remove"})
_DICT_METHODS = frozenset({"items", "keys", "values", "setdefault"})
_MATH = frozenset({"sqrt", "floor", "ceil", "log", "log10", "log2", "log1p", "exp", "expm1", "isnan", "isinf",
                   "isfinite", "sin", "cos", "tan", "fabs", "trunc", "modf", "frexp", "copysign", "isclose", "hypot"})
_USED_AS = {"float": ("float",), "int": ("int",), "str": ("str",), "list": ("list", _ANY),
            "dict": ("dict", _ANYKEY, _ANY)}


def _source_tree(func):
    """The syntax tree of a function's own code, read to see what it does with its parameters (used_as); None when
    there is no source (built in, made at run time) or Python can't read it back."""
    try:
        return ast.parse(textwrap.dedent(inspect.getsource(inspect.unwrap(func))))
    except Exception:
        return None


def used_as(tree, name: str) -> str | None:
    """What a function's code does with a parameter it gives no type: f"{value:.16G}" formats a number (astropy's
    _format_float(value), which the name alone would call a text), value.strip() is a text's, value.items() a dict's,
    math.sqrt(value) a number's. "float", "int", "str", "list" or "dict"; None when the code says nothing, or two
    things. The engine reads the old version's code too: a change can leave only str(value), which says nothing."""
    kinds = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FormattedValue) and isinstance(node.value, ast.Name) and node.value.id == name \
                and isinstance(node.format_spec, ast.JoinedStr):
            written = "".join(part.value for part in node.format_spec.values
                              if isinstance(part, ast.Constant) and isinstance(part.value, str))
            if written[-1:] and written[-1:] in "eEfFgG%n":
                kinds.add("float")
            elif written[-1:] and written[-1:] in "dxXob":
                kinds.add("int")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            owner, attr = node.func.value.id, node.func.attr
            if owner == name:
                kinds.update(kind for kind, names in (("str", _STR_METHODS), ("list", _LIST_METHODS),
                                                      ("dict", _DICT_METHODS)) if attr in names)
            elif owner == "math" and attr in _MATH and any(isinstance(a, ast.Name) and a.id == name for a in node.args):
                kinds.add("float")
    return kinds.pop() if len(kinds) == 1 else None


def _spec_from_name(name: str):
    lowered = name.lower()
    for pattern, spec in _NAME_HINTS:
        if pattern.search(lowered):
            return spec
    return _ANY


# ------------------------------------------------------------------ what a value is, by what the code reads of it
#
# For a parameter that says little of its values (no type hint, dict, list, Any), _shapes.py calls the old version with
# stand-ins and tells what it reads of them: {"is": "record", "of": {"lines": {"is": "list", ...}}}. A record is a dict whose keys the
# code names, an object something whose attributes it does.

_SEEN_AS = {"int": ("int",), "float": ("float",), "str": ("str",), "bytes": ("bytes",), "bool": ("bool",), "none": ("none",), "date": ("date",),
            "datetime": ("datetime",), "timedelta": ("timedelta",), "path": ("path",), "list": ("list", _ANY), "tuple": ("tuplevar", _ANY),
            "dict": ("dict", _ANYKEY, _ANY), "set": ("set", _ANYKEY), "iterator": ("iter", _ANY), "any": _ANY}
_UNKNOWN = ("union", [("str",), ("int",)])  # what a dict or an object holds under a name the code only passes on: a text or a number
_MOMENTS = tuple(datetime.datetime.fromisoformat(text) for text in (
    "2024-03-15T10:30:00", "2024-02-29T23:59:59", "2023-12-31T12:00:00", "2024-01-01T00:00:00", "1999-07-04T08:05:09", "2030-10-11T17:45:00"))


def _vague(spec) -> bool:
    """Whether a spec says little of a value: dict, list or Any somewhere in it, or an object whose constructor has no hints."""
    kind = spec[0]
    if kind in ("list", "iter", "set", "frozenset", "tuplevar"):
        return _vague(spec[1])
    if kind in ("tuple", "union"):
        return any(map(_vague, spec[1]))
    if kind == "dict":
        return _vague(spec[2])
    if kind == "class":
        return bool(_guesses(spec)) or any(_vague(field) for _, field, _ in spec[2])
    return spec == _ANY


def _guesses(spec) -> set:
    """The arguments of a class's constructor with nothing but their names to go by: no hint, and no default that says more."""
    try:
        bare = {p.name for p in inspect.signature(spec[1]).parameters.values() if p.annotation is p.empty}
    except (TypeError, ValueError):
        return set()
    return {name for name, _, default in spec[2] if name in bare and default in (None, {"v": None})}


def _guess(p: Param) -> bool:
    """Whether a parameter has nothing but its name to go by."""
    return p.hint is inspect.Parameter.empty and p.kind != "SELF" and p.default in (None, {"v": None}) and p.spec[0] not in ("class", "made")


def refine(spec, seen: dict, guess: bool = False):
    """``spec`` with what the code reads of the value put where it says little of it, or where it is a guess by a name."""
    kind, shape = spec[0], seen["is"]
    if shape == "plain" and not any(seen[one] for one in ("kinds", "near", "form", "apart", "hashed", "tested", "or")):
        return spec  # the code only passes it on
    if guess or spec == _ANY:
        return seen_spec(seen)
    if not _vague(spec):
        return spec
    if kind == "union":
        parts = [refine(part, seen) if _vague(part) else part for part in spec[1]]
        return _union([(part, True) for part in parts])[0]
    if kind == "dict" and shape == "record":
        return seen_spec(dict(seen, **{"or": []}))
    if kind == "dict" and shape == "table":
        key = _key_spec(seen_spec(seen["key"]))
        return ("dict", key if spec[1] == _ANYKEY and _hashable(key) else spec[1], refine(spec[2], _unnamed(seen["value"], seen)))
    if kind in ("list", "iter", "tuplevar") and shape == "list":
        return (kind, refine(spec[1], _unnamed(seen["item"], seen)), seen["least"])
    if kind in ("list", "tuplevar") and shape == "tuple":
        return ("row" if kind == "list" else "tuple", [refine(spec[1], one) for one in seen["of"]])
    if kind == "class" and shape == "object":
        guesses = _guesses(spec)
        return ("class", spec[1], [(name, refine(field, seen["of"][name], name in guesses) if name in seen["of"] else field, default)
                                   for name, field, default in spec[2]], spec[3])
    return spec


def seen_spec(seen: dict):
    """A spec for a value of which only what the code does with it is known (_shapes.Seen.tree)."""
    shape, spec = seen["is"], None
    if shape == "object" and seen.get("class"):
        try:
            spec = describe(_resolve(*seen["class"]))[0]
        except Exception:  # the change took the class away
            spec = None
        spec = refine(spec, seen) if spec is not None else None
        if spec is not None and spec[0] == "class" and _vague(spec) and not set(seen["of"]) - set(seen["methods"]) <= {name for name, *_ in spec[2]}:
            spec = None  # nothing says what its constructor takes for what the code reads: Account(opening), for account.balance
    if spec is None and shape == "object" and seen["file"]:
        spec = _file_spec(seen)
    if spec is None and shape in ("record", "object"):
        methods, told = seen.get("methods", ()), _LOG.search(seen["name"]) is None  # what a logger is told is no behaviour
        fields = [(name, _spy_spec(one, told) if name in methods else seen_spec(one), name in seen["maybe"]) for name, one in seen["of"].items()]
        does = [(name, ("list", seen_spec(seen["item"])) if name == "__iter__" else seen_spec(seen["enters"]), False)
                for name, part in (("__iter__", "item"), ("__enter__", "enters")) if seen.get(part)]
        spec = (shape, fields + does)
    elif shape == "table":
        key = _key_spec(seen_spec(seen["key"]))
        spec = ("dict", key if _hashable(key) else _ANYKEY, seen_spec(_unnamed(seen["value"], seen)))
    elif shape == "tuple":
        spec = ("tuple", [seen_spec(one) for one in seen["of"]])
    elif shape == "list":
        spec = ("list", seen_spec(_unnamed(seen["item"], seen)), seen["least"])
    elif shape in ("json", "context"):
        spec = (shape, seen_spec(seen["of"]))
    elif shape == "call":
        spec = _called(seen)
    elif spec is None:
        spec = _plain_spec(seen)
    others = [_SEEN_AS[kind] for kind in seen["or"] if kind in _SEEN_AS and _SEEN_AS[kind] != spec]
    return ("union", [spec, *others]) if others else spec


def _unnamed(one: dict, whole: dict) -> dict:
    """What a list or a dict holds (``one``), as seen_spec wants it. Where a name has no word for one of them, as ``data`` and ``lst`` have
    none, it goes by the name of the whole (_shapes.Seen.part): that tells what a ``price`` is, but makes no list of lists."""
    return dict(one, name="") if one["name"] == whole["name"] and _spec_from_name(one["name"])[0] in ("list", "dict") else one


def _called(seen: dict):
    """A function the code calls, by what it does with what that gives. Where that is nothing, what it is told is all there is to see."""
    if not seen["used"] or seen["awaited"]:
        return _spy_spec(seen)
    gives = seen_spec(seen["of"])
    return ("callable", _ANY, True) if gives == _UNKNOWN else ("callable", gives, False)


# What these are told says how the code is doing, and is no part of what it does
_LOG = re.compile(r"(?:^|_)(?:log(?:ger|ging|s)?|metrics?|statsd|telemetry|tracer|span|console|progress|p?bar)$", re.IGNORECASE)


def _file_spec(seen: dict):
    """A file in memory, with what the code reads of it: ("stream", "text" or "bytes", a spec of that or None, whether of each line)."""
    gives = {name: one["of"] for name, one in seen["of"].items() if one["is"] == "call"}
    if "read" in gives:
        return ("stream", seen["file"], seen_spec(gives["read"]), False)
    line = seen["item"] or gives.get("readline") or gives.get("readlines", {}).get("item")
    reads = line is not None or not {"read", "readline", "readlines"}.isdisjoint(seen["of"])
    return ("stream", seen["file"], seen_spec(line) if line else ("str",) if reads else None, True)


def _spy_spec(seen: dict, told: bool = True):
    """A method of an object llmproof makes: a mock, which notes its calls. ("spy", what it gives, and how: "used", where the code uses
    that, "awaited", "quiet", where what it is told doesn't count, "new", where only the change calls it)"""
    used, awaited = seen["is"] == "call" and seen["used"], seen["is"] == "call" and seen["awaited"]
    return ("spy", seen_spec(seen["of"]) if used else ("none",),
            [how for how, so in (("used", used), ("awaited", awaited), ("quiet", not told), ("new", seen.get("new"))) if so])


def _plain_spec(seen: dict):
    """A number, a text, a date: by what is done with it, then by its name, with what the code compares it to."""
    kinds, guess = seen["kinds"], _spec_from_name(seen["name"])
    if seen["apart"]:
        return ("parted", *seen["apart"], bool(seen["form"]))
    if seen["form"]:
        return ("written", seen["form"])
    if not kinds:
        spec = guess if guess != _ANY and (_hashable(guess) or not seen["hashed"]) else _UNKNOWN
        if not seen["tested"]:
            return spec
        return ("union", [("bool",), spec]) if spec == _UNKNOWN else ("union", [spec, ("none",)])  # if user.email: a text, or none
    if guess[0] in kinds:
        spec = guess
    elif "int" in kinds and "float" in kinds:
        spec = ("float",) if any(type(value) is float for value in seen["near"]) else ("union", [("int",), ("float",)])
    else:
        spec = next((_SEEN_AS[kind] for kind in kinds if kind in _SEEN_AS), guess)
    texts = spec == ("str",)
    near = [to_recipe(value) for value in seen["near"] if (type(value) is str) == texts]
    return ("near", spec, near) if near and (texts or "int" in kinds or "float" in kinds) else spec


def _parted(sep: str, count: int, digits: bool) -> list:
    """Texts that come apart at ``sep`` into so many parts, or into any number (0): "1=2", "a=2", "12=7". ``digits``: numbers only."""
    if not count:
        ways = [] if digits else [["a", "b", "c"], ["hello"], ["b", "a"], ["a", "", "b"], [" a ", "b"]]
        return [sep.join(parts) for parts in [*ways, ["1", "2", "3"], ["12"], ["7", "0"], ["3", "3", "1"]]]
    plain = [str(at + 1) for at in range(count)]
    ways = [plain, plain[::-1], ["12", *plain[1:]], [*plain[:-1], "0"], [*plain[:-1], "2.5"], [f" {part} " for part in plain]]
    if not digits:
        ways += [[*plain[:at], word, *plain[at + 1:]] for at in range(count) for word in ("a", "hello")] + [["a", "b", "c", "d", "e", "f", "g", "h", "i"][:count]]
    return list(dict.fromkeys(sep.join(parts) for parts in ways))


def _written(form: str) -> list:
    """Texts written as the code reads them: a whole number, a number, a date or a time as ISO 8601 has it, or by strptime's format."""
    if form == "int":
        return ["12", "0", "7", "-3", "100", "1"]
    if form == "float":
        return ["2.5", "0", "19.99", "-1.5", "100", "0.1"]
    return list(dict.fromkeys(_in_form(moment, form) for moment in _MOMENTS))


def _in_form(moment: datetime.datetime, form: str) -> str:
    return moment.date().isoformat() if form == "date" else moment.isoformat() if form == "datetime" else moment.strftime(form)


def _random_text(spec, rng) -> str:
    """Another text like those of _parted or _written."""
    if spec[0] == "written":
        form, day = spec[1], datetime.datetime(1980 + rng.randrange(60), rng.randint(1, 12), rng.randint(1, 28), rng.randrange(24), rng.randrange(60))
        return str(rng.randint(-1000, 1000)) if form == "int" else str(round(rng.uniform(-1000, 1000), 2)) if form == "float" else _in_form(day, form)
    _, sep, count, digits = spec
    parts = [str(rng.randint(0, 999)) if digits or rng.random() < 0.6 else "".join(rng.choice(_LETTERS) for _ in range(rng.randint(1, 6)))
             for _ in range(count or rng.choice((1, 2, 3, 4)))]
    return sep.join(parts)


def _names_read(seen: dict) -> set:
    """Every key and attribute the code reads in a value, however deep."""
    of = seen.get("of", ())
    named = {} if not of or isinstance(of, list) or "is" in of else of
    held = [*named.values()] if named else [of] if isinstance(of, dict) and of else [*of]
    return {*named}.union(*map(_names_read, [*held, *(seen[part] for part in ("item", "key", "value", "enters") if seen.get(part))]))


def _said_as_values(spec: dict) -> dict | None:
    """The constants in a function's code to make values of: not the keys it reads its arguments by."""
    consts, shapes = spec.get("consts"), spec.get("shapes")
    if not consts or not shapes:
        return consts
    names = set().union(*map(_names_read, shapes.values()))
    return dict(consts, str=[text for text in consts.get("str", []) if text not in names])


def _nths(held: list) -> list[int]:
    """Of a record's keys, how many before each hold values of its kind."""
    kinds = [_plainly(spec) for _, spec, _ in held]
    return [kinds[:at].count(kind) for at, kind in enumerate(kinds)]


def _plainly(spec):
    """What a typical value of it is: a text, of one that may be missing, or that the code only passes on."""
    if spec[0] == "union":
        some = [one for one in spec[1] if one != ("none",)]
        return _plainly(some[0]) if some and (spec == _UNKNOWN or len(some) == 1) else spec
    return spec


def _holding(kind: str, held: list) -> dict:
    """The recipe of a dict with these keys, or of an object with these attributes: [(name, recipe), ...]. One of them may be
    ``__iter__``, what a loop over the object gives, or ``__enter__``, what a with does."""
    if kind == "record":
        return {"d": [[{"v": name}, recipe] for name, recipe in held]}
    does = {name: recipe for name, recipe in held if name.startswith("__")}
    return {"magic": [{name: recipe for name, recipe in held if name not in does}, does]} if does else {"new": ["types", "SimpleNamespace", dict(held)]}


def _spied(spec, gives: dict) -> dict:
    """The recipe of a mock that gives this."""
    return {"mock": {"ret": gives, **({"how": spec[2]} if spec[2] else {})}}


def _poured(spec, held: list) -> dict:
    """The recipe of a file in memory with these texts in it, each a line where the code reads it by lines."""
    texts = [val if key == "v" and type(val) is str else bytes.fromhex(val).decode("utf-8", "replace") if key == "b" else "hello"
             for recipe in held for key, val in recipe.items()]
    text = "".join(one + "\n" * spec[3] for one in texts)
    if spec[1] == "bytes":
        return {"new": ["io", "BytesIO", {"initial_bytes": {"b": text.encode().hex()}} if text else {}]}
    return {"new": ["io", "StringIO", {"initial_value": {"v": text}} if text else {}]}


def _least(spec) -> int:
    """How many items a list must have for what the code takes of it: 1 for row[0]."""
    return spec[2] if len(spec) > 2 else 0


def _entered(recipe: dict) -> dict:
    """What a with gives this of, and nothing else can be done with."""
    return {"new": ["contextlib", "nullcontext", {"enter_result": recipe}]}


def _as_json(recipe: dict) -> dict:
    return {"v": json.dumps(build(recipe), default=str)}


TURNS = 20  # calls in a row that show nothing new, where a parameter takes its values by lot: size is Size.L, behind two other ifs


def _plain(spec) -> bool:
    """Whether a hint says a number, a text, or yes or no. A stand-in for one shows what the code does either way: mode == "slow"."""
    return spec[0] in ("int", "float", "str", "bool", "literal") or \
        spec[0] == "union" and all(part == ("none",) or _plain(part) for part in spec[1])


def _watched(shapes, spec, name: str, guess: bool, roots: list, lots: random.Random, none: bool = False) -> tuple:
    """How to make a value for a call with stand-ins, and how to tell what the code did with it, or None for one whose hint says all.
    ``none``: it may be None, as its default is. ``lots``: which of its values one takes that no stand-in can be."""
    if spec[0] == "class" and not guess and _vague(spec):
        guesses = _guesses(spec)
        parts = {field: _watched(shapes, inner, field, field in guesses, roots, lots, default == {"v": None}) for field, inner, default in spec[2]}
        return (lambda: spec[1](**{field: make() for field, (make, _) in parts.items()}),
                lambda: {"is": "object", "name": name, "of": {field: tell() for field, (_, tell) in parts.items() if tell}, "maybe": [], "or": [],
                         "class": None})
    if guess or _vague(spec) or _plain(spec):
        seen = shapes.Seen(name)
        if not guess:
            seen.expect(spec)
        roots.append(seen)
        none = none or spec[0] == "union" and ("none",) in spec[1]
        return (lambda: None if none and lots.random() < 0.3 else shapes.given(seen)), (None if _plain(spec) and not guess else seen.tree)
    recipes = [Gen(0).typical(spec), *Gen(0).edges(spec)[:8]]
    return (lambda: build(lots.choice(recipes))), None


def watch_reads(target: Target, watchdog: Watchdog, timeout: float, named: list) -> dict:
    """What a function reads of each parameter that says little of its values: the parameter's name -> what _shapes.py saw, with the class of
    yours that has as much, where there is one. ``named``: the texts in its code."""
    import llmproof_shapes as shapes  # beside this file, where llmproof runs it

    roots: list = []
    lots = random.Random(0)
    ways = [(p, *_watched(shapes, p.spec, p.name, _guess(p), roots, lots, p.default == {"v": None})) for p in target.params if not p.seed_only]
    if not any(tell for *_, tell in ways):
        return {}

    def call():
        _start_again()
        watchdog.ready(timeout)
        watchdog.deadline = time.monotonic() + timeout
        made = {p.name: make() for p, make, _ in ways}
        called, args, kwargs = target.bind([made[p.name] if p.name in made else build(p.default) for p in target.params])
        return called(*args, **kwargs)

    try:
        by_lot = len(roots) < len(ways) or any(p.default == {"v": None} for p, *_ in ways)
        shapes.look(roots, call, named, _is_yours, TURNS if by_lot else 2)
    finally:
        watchdog.deadline = None
    trees = {p.name: tell() for p, _, tell in ways if tell is not None}
    for tree in trees.values():
        _name_classes(tree)
    return trees


def _name_classes(seen: dict) -> None:
    """Say, beside what was seen of a value and of what it holds, which class of yours has all that the code reads of it."""
    import llmproof_shapes as shapes  # as in watch_reads

    for one in shapes.within(seen):
        if one["is"] == "object" and "class" not in one:
            one["class"] = _class_with(one)


def _class_with(seen: dict) -> list | None:
    """The class of yours whose objects have every attribute the code reads of a value, and take the calls it makes: the one named as the
    value is, or the one with the fewest others."""
    names = {*seen["of"], *(name for name, part in (("__iter__", "item"), ("__enter__", "enters")) if seen[part])}
    called, found = "".join(filter(str.isalnum, seen["name"])).lower(), []
    for cls in _your_classes():
        if names <= _named_in(cls):
            has = _has(cls)
            if names <= has and all(_takes_call(cls, name, *how) for name, ways in seen["calls"].items() for how in ways):
                found.append((cls.__name__.lower() != called, len(has - names), cls.__module__, cls.__qualname__))
    for *_, name, qualname in sorted(found)[:5]:
        spec, _ = describe(_resolve(name, qualname))
        if spec is not None and spec[0] in ("class", "made"):
            return [name, qualname]
    return None


def _takes_call(cls: type, name: str, count: int, named: list) -> bool:
    """Whether a method of a class can be called with so many arguments, and with these by name. The ``get`` of a dict of yours can't be
    the one of ``client.get(url, timeout=5)``."""
    raw = inspect.getattr_static(cls, name, None)
    try:
        signature = inspect.signature(getattr(cls, name))
    except (AttributeError, TypeError, ValueError):  # set on each object, or in C with no word on what it takes
        return True
    if isinstance(raw, (property, functools.cached_property)):
        return True
    try:
        signature.bind(*([] if isinstance(raw, (staticmethod, classmethod)) else [None]), *range(count), **dict.fromkeys(named))
    except TypeError:
        return False
    return True


_is_yours = functools.lru_cache(maxsize=None)(_own_module)


def _your_classes() -> typing.Iterator[typing.Any]:
    """The classes that the modules of yours loaded so far define, past errors and enums."""
    for module in [one for name, one in list(sys.modules.items()) if name != "__main__" and _is_yours(name)]:
        for cls in list(vars(module).values()):
            if isinstance(cls, type) and cls.__module__ == module.__name__ and not issubclass(cls, (BaseException, enum.Enum)) \
                    and "<locals>" not in cls.__qualname__:
                yield cls


@functools.lru_cache(maxsize=None)
def _named_in(cls: type) -> frozenset:
    """The attributes of a class and of its bases, those they annotate, and every name their methods use."""
    names = {name for name in dir(cls) if not name.startswith("__")}
    for base in cls.__mro__[:-1]:
        with contextlib.suppress(Exception):  # an annotation Python 3.14 works out only now
            names |= {*(getattr(base, "__annotations__", None) or ())}
        names |= {name for code in _codes(base) for name in code.co_names}
    return frozenset(names)


@functools.lru_cache(maxsize=None)
def _has(cls: type) -> frozenset:
    """The attributes an object of this class has, as far as its code says: of the names above, those a method sets, or no method uses."""
    used = {name for base in cls.__mro__[:-1] for code in _codes(base) for name in code.co_names}
    made = {one.argval for base in cls.__mro__[:-1] for code in _codes(base) for one in dis.get_instructions(code) if one.opname == "STORE_ATTR"}
    return frozenset(name for name in _named_in(cls) if name in made or name not in used or hasattr(cls, name))


def _codes(cls: type) -> list:
    """The compiled code of each method a class defines."""
    return [inspect.unwrap(made).__code__ for made in vars(cls).values() if isinstance(made, types.FunctionType)
            and isinstance(inspect.unwrap(made), types.FunctionType)]


# ------------------------------------------------------------------ recipes
#
# A recipe is a one-key dict: {"v": 3}, {"f": "0.1"}, {"l": [...]}, {"new": [module,
# qualname, {arg: recipe}]} and so on. build() turns it into a value; llmproof's
# renderer turns the same recipe into Python source for a test.

def _resolve(module: str, qualname: str):
    obj = importlib.import_module(module)
    for part in qualname.split("."):
        obj = getattr(obj, part)
    return obj


def build(recipe):
    (key, val), = recipe.items()
    if key == "v":
        return val
    if key == "f":
        return float(val)
    if key == "b":
        return bytes.fromhex(val)
    if key == "l":
        return [build(x) for x in val]
    if key == "t":
        return tuple(build(x) for x in val)
    if key == "s":
        return {build(x) for x in val}
    if key == "fs":
        return frozenset(build(x) for x in val)
    if key == "d":
        return {build(k): build(v) for k, v in val}
    if key == "it":
        return iter([build(x) for x in val])
    if key == "e":
        return getattr(_resolve(val[0], val[1]), val[2])
    if key == "new":
        return _resolve(val[0], val[1])(**{k: build(v) for k, v in val[2].items()})
    if key == "newp":
        return _resolve(val[0], val[1])(*[build(a) for a in val[2]], **{k: build(v) for k, v in val[3].items()})
    if key == "obj":  # an object your tests passed, made from the state its pickling records (see _reduced)
        given = [build(a) for a in val[3]] if len(val) > 3 else []
        return _restore(_resolve(val[0], val[1]), build(val[2]), given, called=val[4:] == ["call"])
    if key == "call":
        return _resolve(val[0], val[1])()
    if key == "dec":
        return decimal.Decimal(val)
    if key == "frac":
        return fractions.Fraction(val)
    if key == "date":
        return datetime.date.fromisoformat(val)
    if key == "dt":
        return datetime.datetime.fromisoformat(val)
    if key == "td":
        return datetime.timedelta(seconds=val)
    if key == "path":
        return pathlib.Path(val)
    if key == "ref":  # a class or function itself, by its name: what type[X] or a callback takes
        return _resolve(val[0], val[1])
    if key == "lam":
        return _lambda(val)
    if key == "nd":  # a NumPy array: only ever recorded where your code uses NumPy
        return importlib.import_module("numpy").array(build(val[2]), dtype=val[0]).reshape(val[1])
    if key == "ng":  # a NumPy number
        return importlib.import_module("numpy").dtype(val[0]).type(build(val[1]))
    if key == "mock":
        return _spy(val)
    if key == "magic":
        return _magic(*val)
    raise ValueError(f"unknown recipe {key!r}")


def _spy(val):
    """A callback that records each call (a unittest.mock.Mock), so how your code calls it is compared too: whether,
    how often, and with what. It returns a value (``{"ret": recipe}``), or raises an error (``{"raise": [module,
    class, message]}``), the same error at each call, as a callback that keeps failing does: retries are counted."""
    mock, how = importlib.import_module("unittest.mock"), val.get("how", ())
    told: list = []
    fails = _resolve(*val["raise"][:2])(val["raise"][2]) if "raise" in val else None

    def note(*args, **kwargs):
        if len(told) < _CALLS_KEPT and "quiet" not in how:
            told.append(_told(args, kwargs))
        if fails is not None:
            raise fails
        return mock.DEFAULT

    made = (mock.AsyncMock if "awaited" in how else mock.Mock)(return_value=build(val["ret"]) if "ret" in val else None, side_effect=note)
    vars(made).update(_llmproof_how=how, _llmproof_told=told)  # for canon
    return made


def _told(args: tuple, kwargs: dict) -> list:
    """One call a mock got, as canon records it: [by place, by name]."""
    return [canon(tuple(args), 1, [500]), canon(dict(kwargs), 1, [500])]


def _magic(held: dict, does: dict):
    """An object with these attributes that can be looped over or entered too, which a SimpleNamespace can't: a database's cursor."""
    mock = importlib.import_module("unittest.mock")
    names = [*held, *does, *(["__exit__"] if "__enter__" in does else [])]
    made = mock.MagicMock(spec=names, **{name: build(one) for name, one in held.items()},
                          **{f"{name}.return_value": build(one) for name, one in does.items()})
    vars(made)["_llmproof_held"] = [*held]  # for canon
    return made


def _lambda(val):
    """The function a "lam" recipe stands for, doing what the lambda the test writes does:
    ``lambda first, *args, **kwargs: first``, or ``lambda *args, **kwargs: <value>``, which makes the value anew at
    each call, as the lambda's own expression does."""
    if val[0] == "arg":
        def given_back(first, *args, **kwargs):
            return first
        return given_back
    made = val[1]

    def returns(*args, **kwargs):
        return build(made)
    return returns


_BUILDABLE = {"v", "f", "b", "l", "t", "s", "fs", "d", "it", "e", "new", "newp", "call", "dec", "frac", "date", "dt",
              "td", "path", "ref", "lam", "nd", "ng", "mock", "magic", "obj"}


def _buildable(recipe) -> bool:
    (key, val), = recipe.items()
    if key not in _BUILDABLE:
        return False
    if key in ("l", "t", "s", "fs", "it"):
        return all(_buildable(x) for x in val)
    if key == "newp":
        return all(_buildable(a) for a in val[2]) and all(_buildable(v) for v in val[3].values())
    if key == "obj":
        given = val[3] if len(val) > 3 else []
        return isinstance(val[2], dict) and _buildable(val[2]) and val[4:] in ([], ["call"]) and isinstance(given, list) and \
            all(isinstance(a, dict) and _buildable(a) for a in given)
    if key == "d":
        return all(_buildable(k) and _buildable(v) for k, v in val)
    if key == "lam":
        return val == ["arg"] or (len(val) == 2 and val[0] == "ret" and isinstance(val[1], dict) and _buildable(val[1]))
    if key in ("nd", "ng"):
        return isinstance(val[-1], dict) and _buildable(val[-1])
    if key == "magic":
        return all(_buildable(one) for part in val for one in part.values())
    if key == "mock":
        made = val.get("ret") if isinstance(val, dict) else None
        return isinstance(made, dict) and _buildable(made) or \
            isinstance(val, dict) and isinstance(val.get("raise"), list) and len(val["raise"]) == 3
    return True


def to_recipe(value):
    """A recipe that rebuilds ``value``, or None if llmproof cannot write it down."""
    try:
        recipe = canon(value)
    except Exception:
        return None
    if "dc" in recipe or "nt" in recipe:
        return None
    return recipe if _buildable(recipe) else None


def capture_recipe(value, depth: int = 0):
    """A recipe that rebuilds an argument your tests passed to a changed function, recorded as they ran (see
    _plugin), or None. As to_recipe writes it, without reading an iterator in it, which the call would then find
    empty; and, for an object to_recipe can't write down, as the call its pickling says rebuilds it (sympy's
    ``x + 1``: Add(Integer(1), Symbol('x'))), kept only where the value that call makes is equal to the one passed."""
    if depth == 0:
        _UNREAD[0] = True
    try:
        recipe = to_recipe(value)
        if recipe is not None and type(value) not in _PLAIN and type(build(recipe)) is not type(value):
            recipe = None  # a subclass written down as its base (a list's, NumPy's array): try what keeps its type
        if recipe is not None or depth > 4:
            return recipe
        kind = _CONTAINERS.get(type(value))
        if kind == "d":
            pairs = [[capture_recipe(k, depth + 1), capture_recipe(v, depth + 1)] for k, v in value.items()]
            return None if any(r is None for pair in pairs for r in pair) else {"d": pairs}
        if kind is not None:
            items = [capture_recipe(v, depth + 1) for v in value]
            if any(r is None for r in items):
                return None
            return {kind: sorted(items, key=_sort_key) if kind in ("s", "fs") else items}
        return _dataclass_recipe(value, depth) if dataclasses.is_dataclass(value) else _reduced(value, depth)
    except Exception:
        return None
    finally:
        if depth == 0:
            _UNREAD[0] = False


_CONTAINERS: dict[type, str] = {list: "l", tuple: "t", set: "s", frozenset: "fs", dict: "d"}  # item by item
_PLAIN = (type(None), bool, int, float, complex, str, bytes, list, tuple, dict, set, frozenset)  # to_recipe keeps these


def _dataclass_recipe(value, depth: int):
    """{"new": ...} for a dataclass made from its fields (each one __init__ takes), when it equals the one passed."""
    if isinstance(value, type) or not all(f.init for f in dataclasses.fields(value)):
        return None
    named = _named(type(value))
    fields = {f.name: capture_recipe(getattr(value, f.name), depth + 1) for f in dataclasses.fields(value)}
    if named is None or any(r is None for r in fields.values()):
        return None
    recipe = {"new": [named[0], named[1], fields]}
    rebuilt = build(recipe)
    return recipe if type(rebuilt) is type(value) and (rebuilt == value) is True else None


def _reduced(value, depth: int):
    """For an object to_recipe can't write down, what its pickling says makes it: {"newp": ...}, a call of a class (or
    of a function a test can import) with arguments capture_recipe writes down, and nothing else; or {"obj": ...}, its
    class's __new__, given what __getnewargs__ names if anything (sympy's Float: its digits), and then the state it
    records (its precision), as pickle makes most classes' objects; or, marked "call", such a call and then the state
    it records, as older sympy's own __reduce_ex__ makes a Float (see _restore). Each is kept only when what it makes
    is the same as the one passed: equal by its class's ==, or, for an object made from its state whose class compares
    by identity, by what canon records of it, as llmproof compares results. None for any other: one with items to add
    (a list's or a dict's), or with state and arguments by name (__getnewargs_ex__)."""
    if isinstance(value, (type, types.ModuleType, types.FunctionType, types.MethodType, cabc.Iterator)):
        return None
    made = value.__reduce_ex__(2)
    if not isinstance(made, tuple) or len(made) < 2 or not isinstance(made[1], tuple):
        return None
    maker, args, kwargs = made[0], made[1], typing.cast(dict, {})
    state = made[2] if len(made) > 2 else None
    if any(rest is not None for rest in made[3:]):
        return None
    newobj = getattr(copyreg, "__newobj__", None)
    if maker is newobj and args:  # cls.__new__(cls, *args): from __getnewargs__
        maker, args = args[0], args[1:]
    elif maker is getattr(copyreg, "__newobj_ex__", None) and len(args) == 3:  # from __getnewargs_ex__
        maker, args, kwargs = args
    named = _named(maker)
    if named is None or not isinstance(args, tuple) or not isinstance(kwargs, dict):
        return None
    if state not in (None, {}, ()):
        if made[0] is newobj and isinstance(maker, type):  # cls.__new__(cls, *args), then the state
            how = []
        elif made[0] is maker and maker is not newobj:  # a call, then the state: (Float, (digits,), {"_prec": 53})
            how = ["call"]
        else:
            return None
        held = capture_recipe(state, depth + 1)
        given = [capture_recipe(a, depth + 1) for a in args]
        if held is None or any(a is None for a in given):
            return None
        kept = build(held)
        if not _same_kinds(kept, state):  # set on the object, it would change it: sympy's assumptions, a dict of their own
            return None
        recipe: dict = {"obj": [named[0], named[1], held, *([given] if given or how else []), *how]}
        rebuilt = _restore(maker, kept, [build(a) for a in given], called=bool(how))
    else:
        parts = [capture_recipe(a, depth + 1) for a in args]
        named_parts = {k: capture_recipe(v, depth + 1) for k, v in kwargs.items() if isinstance(k, str)}
        ok = len(named_parts) == len(kwargs) and all(p is not None for p in [*parts, *named_parts.values()])
        if not ok:
            return None
        recipe = {"newp": [named[0], named[1], parts, named_parts]}
        rebuilt = build(recipe)
    if type(rebuilt) is not type(value):
        return None
    if type(value).__eq__ is not object.__eq__:
        return recipe if (rebuilt == value) is True else None
    return recipe if "obj" in recipe and canon(rebuilt) == canon(value) else None


def _restore(cls, state, given=(), called: bool = False):
    """An object of cls made as pickle makes it: by cls.__new__, with what __getnewargs__ named if anything (or,
    ``called``, by a call of cls with them); then given its recorded state, through its class's __setstate__ if it has
    one; else its attributes, and the values of its __slots__ (pickle's (attributes, slots)). Never one that cls hands
    back again for the same arguments, as a cache does: sympy's Symbol('x') is the x a test holds, and setting the
    state recorded for another x on it changed the test's (SWE-bench run 50857832228, sympy-19346)."""
    def make():
        return cls(*given) if called else cls.__new__(cls, *given)

    obj = make()
    if obj is make():
        raise ValueError(f"{cls!r} hands back the same object for the same arguments: its state is not llmproof's")
    setstate = getattr(obj, "__setstate__", None)
    if setstate is not None:
        setstate(state)
        return obj
    attributes, slots = state if isinstance(state, tuple) and len(state) == 2 else (state, None)
    if attributes:
        obj.__dict__.update(attributes)
    for name, item in (slots or {}).items():
        setattr(obj, name, item)
    return obj


def _same_kinds(made, kept) -> bool:
    """Whether a value built from a recipe is of the kinds the recorded one was, into its lists, tuples and dicts. A
    recipe writes a dict of a class of its own as a dict, which compares equal; set on an object as its state, it is
    not the same (sympy's assumptions about a Symbol, a StdFactKB, lost what srepr reads)."""
    if type(made) is not type(kept):
        return False
    if isinstance(kept, dict):
        return made.keys() == kept.keys() and all(_same_kinds(made[k], v) for k, v in kept.items())
    if isinstance(kept, (list, tuple)):
        return len(made) == len(kept) and all(_same_kinds(m, k) for m, k in zip(made, kept))
    return True


_CACHED = {"cached_property", "reify", "lazyproperty", "memoized_property"}  # functools', and other libraries'


@functools.lru_cache(maxsize=None)
def _slots(cls: type) -> tuple:
    """The names in the ``__slots__`` of a class of yours, or of a dataclass, and of those it comes from, as Python keeps them (_Cart__items)."""
    return tuple(name for base in reversed(cls.__mro__) if _is_yours(base.__module__) or "__dataclass_fields__" in vars(base)
                 for name, made in vars(base).items() if isinstance(made, types.MemberDescriptorType))


@functools.lru_cache(maxsize=None)
def _not_its_own(cls: type) -> frozenset:
    """The attributes that say nothing of what an object holds: what a cached property keeps, and what a class of yours has from one of
    _MACHINES, a thread's number, say."""
    kept = {name for base in cls.__mro__ for name, made in vars(base).items() if type(made).__name__ in _CACHED}
    return frozenset(kept | {one.argval for base in cls.__mro__ if _machine(base) for code in _codes(base)
                             for one in dis.get_instructions(code) if one.opname == "STORE_ATTR"})


# Python's own whose objects do something and hold nothing of yours: each is recorded by its class
_MACHINES = {"asyncio", "concurrent", "logging", "multiprocessing", "selectors", "socket", "ssl", "subprocess", "threading"}


def _machine(cls: type) -> bool:
    return cls.__module__.partition(".")[0] in _MACHINES and not _is_yours(cls.__module__)


def _has_attributes(x) -> bool:
    """Whether an object holds things by attribute, in a ``__dict__`` or in slots."""
    cls: typing.Any = type(x)
    return hasattr(x, "__dict__") or bool(_slots(cls))


READS: dict = {}  # {module: {class: what targets.kept_on_objects says of it}}, for the classes the change touched


@functools.lru_cache(maxsize=None)
def _touched(cls: typing.Any) -> tuple[tuple, bool]:
    """Of the objects of a class the change touched, or of one that extends it: the names they hold in either version, and whether their
    fields are the same in both."""
    found = [READS[base.__module__][base.__qualname__] for base in cls.__mro__ if base.__qualname__ in READS.get(base.__module__, {})]
    return tuple(sorted({name for one in found for name in one["names"]})), all(one["fields"] for one in found)


def _held_by(x) -> dict:
    """What an object holds, by attribute: in its ``__dict__`` and in its slots. And what it holds in the other version, where it can be
    read here too: from a property, say, or from its class."""
    cls: typing.Any = type(x)
    held: dict = {}
    for name in _slots(cls):
        with contextlib.suppress(AttributeError):  # one that isn't set
            held[name] = inspect.getattr_static(cls, name).__get__(x, cls)
    if cls is functools.partial:
        held.update(func=x.func, args=x.args, keywords=x.keywords)
    more = _not_its_own(cls)
    held.update({name: one for name, one in (vars(x) if hasattr(x, "__dict__") else {}).items() if name not in more})
    for name in _touched(cls)[0]:
        if name not in held:
            with contextlib.suppress(Exception):
                one = getattr(x, name)
                if not isinstance(one, types.MethodType):  # nobody who read a value there finds it
                    held[name] = one
    return held


def _object(x, depth: int, budget: list, within: tuple) -> dict:
    """What canon records of an object with attributes: its class, and what it holds. One of a library's (an ORM's state, say) can hold all
    there is: it gets a part of the budget, so that what is beside it is recorded too."""
    cls = type(x)
    if _machine(cls):
        return {"o": [cls.__module__, cls.__qualname__, {"d": [[{"v": "name"}, {"v": x.name}]]} if isinstance(x, logging.Logger) else None]}
    if _is_yours(cls.__module__) or cls.__module__ in ("argparse", "functools", "types"):
        return {"o": [cls.__module__, cls.__qualname__, canon(_held_by(x), depth, budget, within)]}
    part = min(budget[0], 1000)
    left = [part]
    held = canon(_held_by(x), depth, left, within)
    budget[0] -= part - max(left[0], 0)
    return {"o": [cls.__module__, cls.__qualname__, held]}


@functools.lru_cache(maxsize=None)
def _by_its_fields(cls: type) -> bool:
    """Whether a dataclass is made from its fields, all of them, and equal to another made from the same: a test can write it out then."""
    fields = dataclasses.fields(cls)  # type: ignore[arg-type]
    try:
        taken = set(inspect.signature(cls).parameters)
    except (TypeError, ValueError):
        return False
    return cls.__eq__ is not object.__eq__ and all(f.init and f.compare for f in fields) and {f.name for f in fields} == taken


def canon(x, depth: int = 0, budget=None, within: tuple = ()):
    """A JSON form of a value, for comparing results across processes and writing them into tests. ``within``: the ids of what holds it."""
    if budget is None:
        budget = [4000]
    budget[0] -= 1
    if budget[0] < 0 or depth > 8:
        return {"trunc": "cut"}
    if x is None or isinstance(x, bool):
        return {"v": x}
    if isinstance(x, str):
        return {"v": x} if len(x) <= 20000 else {"trunc": "str"}
    if isinstance(x, enum.Enum):
        return {"e": [type(x).__module__, type(x).__qualname__, x.name]}
    if isinstance(x, int):
        return {"v": int(x)}
    if isinstance(x, float):
        return {"f": repr(float(x))}
    if isinstance(x, (bytes, bytearray)):
        return {"b": bytes(x).hex()}
    if isinstance(x, decimal.Decimal):
        return {"dec": str(x)}
    if isinstance(x, fractions.Fraction):
        return {"frac": str(x)}
    if isinstance(x, datetime.datetime):
        return {"dt": x.isoformat()}
    if isinstance(x, datetime.date):
        return {"date": x.isoformat()}
    if isinstance(x, datetime.timedelta):
        return {"td": x.total_seconds()}
    if isinstance(x, pathlib.PurePath):
        return {"path": str(x)}
    sub = depth + 1
    named = _named(x)
    if named is not None:
        return {"ref": named}  # a class or function itself, by the name a test imports it by
    if id(x) in within:  # it holds itself, as a child holds its parent
        return {"cycle": [type(x).__module__, type(x).__qualname__]}
    within = (*within, id(x))
    np = sys.modules.get("numpy")  # never imported here: only where your code uses NumPy
    if np is not None and (type(x) is np.ndarray or isinstance(x, np.generic)):
        return _numpy(np, x, sub, budget)
    if _is_spy(x) and "_llmproof_held" in vars(x):  # an object of _magic's: by its attributes
        return {"o": ["unittest.mock", "MagicMock", {"d": [[{"v": name}, canon(getattr(x, name), sub, budget, within)]
                                                            for name in vars(x)["_llmproof_held"]]}]}
    if _is_spy(x):  # a Mock: by the calls it got
        calls, how = x.call_args_list, vars(x).get("_llmproof_how", ())
        if "quiet" in how:
            return {"trunc": "Mock"}
        kept = [_told(c.args, c.kwargs) for c in calls[:_CALLS_KEPT]]
        then = vars(x).get("_llmproof_told") or []  # as each call was made, or awaited where it is to be
        if len(then) == len(kept):  # a list the code changed after it had sent it says nothing of what was sent
            kept = [now if now == was else [_since(*pair) for pair in zip(now, was)] for now, was in zip(kept, then)]
        # and those of what it gives, by the same budget: conn.cursor().execute("SELECT ...")
        gives = canon(vars(x)["_mock_return_value"], sub, budget, within) if "used" in how else None
        more = {**({"used": True} if "used" in how else {}), **({"gives": gives} if _holds_calls(gives) else {}),
                **({"awaited": x.await_count} if "awaited" in how else {}), **({"new": True} if "new" in how else {})}
        return {"calls": [len(calls), kept, *([more] if more else [])]}
    if dataclasses.is_dataclass(x) and not isinstance(x, type) and _by_its_fields(type(x)) and _touched(type(x))[1]:
        return {"dc": [type(x).__module__, type(x).__qualname__, {f.name: canon(getattr(x, f.name), sub, budget, within) for f in dataclasses.fields(x)}]}
    if isinstance(x, tuple) and hasattr(x, "_fields"):
        named = type(x)
        return {"nt": [named.__module__, named.__qualname__, [canon(v, sub, budget, within) for v in x]]}
    if isinstance(x, tuple):
        return {"t": [canon(v, sub, budget, within) for v in x]}
    if isinstance(x, list):
        return {"l": [canon(v, sub, budget, within) for v in x]}
    if isinstance(x, (set, frozenset)):
        items = sorted((canon(v, sub, budget, within) for v in x), key=_sort_key)
        return {"fs" if isinstance(x, frozenset) else "s": items}
    if isinstance(x, dict):
        items = sorted(([canon(k, sub, budget, within), canon(v, sub, budget, within)] for k, v in x.items()),
                       key=lambda kv: _sort_key(kv[0]))
        return {"d": items}
    if isinstance(x, BaseException):  # by its text, and one of yours by what it holds too
        return {"exc": [type(x).__module__, type(x).__qualname__, _safe_str(x),
                        *([canon(_held_by(x), sub, budget, within)] if _is_yours(type(x).__module__) else [])]}
    if isinstance(x, io.IOBase):  # a file or stream: an iterator, but one never read here (see _stream)
        return {"io": [type(x).__module__, type(x).__qualname__, _stream(x, sub, budget)]}
    if isinstance(x, (types.GeneratorType, cabc.Iterator)):
        if _UNREAD[0]:  # an argument as it is before the call (_snapshot): reading it would empty it for the call
            return {"trunc": "iterator"}
        items = list(itertools.islice(x, 1001))
        return {"it": [canon(v, sub, budget, within) for v in items[:1000]]} if len(items) <= 1000 else {"trunc": "iterator"}
    if _has_attributes(x) and not isinstance(x, (type, types.ModuleType, types.FunctionType, types.MethodType)):
        return _object(x, sub, budget, within)
    try:
        text = repr(x)
    except Exception:
        text = " at 0x"
    if " at 0x" in text:
        return {"o": [type(x).__module__, type(x).__qualname__, None]}
    return {"r": text[:2000]}


_ARRAY_ITEMS = 1000  # a longer array is compared by a digest of its bytes, and can't be written in a test
_CALLS_KEPT = 50  # the calls of a Mock recorded one by one; past them, only how many there were


def _since(now: dict, then: dict) -> dict:
    """What a call was given, as canon records its arguments, without those that the code changed after it."""
    (kind, val), (_, was) = *now.items(), *then.items()
    if kind == "t":
        return {"t": [one if one == other else {"trunc": "changed since"} for one, other in zip(val, was)]}
    return {"d": [[name, one if one == other else {"trunc": "changed since"}] for (name, one), (_, other) in zip(val, was)]} if kind == "d" else now


def _holds_calls(recorded) -> bool:
    """Whether what canon recorded of a value holds the calls of a Mock, however deep."""
    if isinstance(recorded, list):
        return any(map(_holds_calls, recorded))
    return isinstance(recorded, dict) and (isinstance(recorded.get("calls"), list) or any(map(_holds_calls, recorded.values())))


def _only_calls(recorded: dict) -> dict:
    """What canon recorded of a value, with nothing but the calls in it."""
    (kind, val), = recorded.items()
    if kind == "calls":
        return recorded
    if kind == "o" and val[2] is not None:
        return {"o": [*val[:2], _only_calls(val[2])]}
    if kind == "d":
        return {"d": [[name, _only_calls(one)] for name, one in val]}
    return {kind: [_only_calls(one) for one in val]} if kind in ("l", "t") else {"trunc": kind}


def _is_spy(value) -> bool:
    """Whether a value is a unittest.mock Mock: a callback llmproof passed, or one your tests did."""
    mock = sys.modules.get("unittest.mock")
    return mock is not None and isinstance(value, mock.NonCallableMock)


def _numpy(np, x, depth: int, budget):
    """A NumPy array by its dtype, shape and values, so arrays are compared by what they hold: their text showed a
    long one's first and last few values only, rounded to 8 digits. Past _ARRAY_ITEMS values, or of a kind a test
    can't write out (dates, complex numbers), a digest of its bytes stands in for the values. A NumPy number, by its
    type and value."""
    kind = x.dtype.kind
    if isinstance(x, np.generic):
        return {"ng": [str(x.dtype), canon(x.item(), depth, budget)]} if kind in "biuf" else {"r": repr(x)[:2000]}
    if kind in "biufUSO" and x.size <= _ARRAY_ITEMS:
        return {"nd": [str(x.dtype), list(x.shape), canon(x.tolist(), depth, budget)]}
    if kind in "biufcmM":
        return {"ndh": [str(x.dtype), list(x.shape), hashlib.sha256(np.ascontiguousarray(x).tobytes()).hexdigest()]}
    return {"trunc": "ndarray"}


def _named(x):
    """[module, qualname] of a class or function a test can import by that name: the name leads back to it. One
    made inside a function, a lambda, one in a script run as __main__, or one a decorator hides has no such name."""
    if not isinstance(x, (type, types.FunctionType, types.BuiltinFunctionType)):
        return None
    module, qualname = getattr(x, "__module__", None), getattr(x, "__qualname__", None)
    if not isinstance(module, str) or not isinstance(qualname, str) or module == "__main__" or "<" in qualname:
        return None
    found = sys.modules.get(module)
    try:
        for part in qualname.split("."):
            found = getattr(found, part)
    except Exception:
        return None
    return [module, qualname] if found is x else None


def _stream(stream, depth: int, budget):
    """What canon records of a file or stream, which it never reads: reading would move it, or fail on one opened
    for writing, which ended the harness (found as llmproof checked its own Watchdog, which holds one). An in-memory
    one is recorded by what it holds, which getvalue() reads without moving it; any other by its mode."""
    try:
        if stream.closed:
            return "closed"
        held = stream.getvalue() if isinstance(stream, (io.StringIO, io.BytesIO)) else None
        mode = getattr(stream, "mode", None)
    except Exception:
        return None
    if held is not None:
        return canon(held, depth, budget) if len(held) <= 20000 else "trunc"
    return mode if isinstance(mode, str) else "open"


_UNREAD = [False]  # while set, canon records an iterator without reading it (see _snapshot)


def _snapshot(value) -> dict:
    """An argument as it is before a call, recorded without reading any iterator in it, which the call would then
    find empty: an iterator is recorded as truncated, and the law that the call leaves the argument alone then says
    nothing about that input (see _pure)."""
    _UNREAD[0] = True
    try:
        return _state(value)
    finally:
        _UNREAD[0] = False


def _state(value) -> dict:
    """An argument as a call left it. Recording it never ends the run: one that can't be read (an iterator in it
    that raises as it is read, say) is recorded as truncated."""
    try:
        return canon(value)
    except Exception:
        return {"trunc": type(value).__name__}


def _sort_key(recipe) -> str:
    return json.dumps(recipe, sort_keys=True)


def _safe_str(exc: BaseException) -> str:
    try:
        return str(exc)[:300]
    except Exception:
        return ""


def _mutable(value) -> bool:
    if isinstance(value, (list, dict, set, bytearray)):
        return True
    np = sys.modules.get("numpy")
    if np is not None and type(value) is np.ndarray:  # no __dict__, yet `values *= 2` changes it
        return True
    return _has_attributes(value) and not isinstance(value, (type, types.ModuleType, types.FunctionType, enum.Enum))


# ------------------------------------------------------------------ input planning

_INT_EDGES = (0, 1, -1, 2, 10, -10, 100, 255, 256, 1000, -1000, 65535, 2**31 - 1, -(2**31), 2**63, 10**18)
_FLOAT_EDGES = ("0.0", "1.0", "-1.0", "0.5", "-0.5", "0.1", "100.0", "1e-09", "1000000000.0", "3.14159",
                "-0.0", "inf", "-inf", "nan")
_STR_EDGES = ("", "a", "0", "1", "-1", " ", "abc", "A", "Hello World", " padded ", "a,b,c", "1,000.50", "3.14",
              "None", "true", "\n", "\t", "ünïcödé", "\U0001f600", "<b>", "'\"\\", "a  b", "x" * 50)
_BYTES_EDGES = ("", "61", "00", "616263", "fffe")
_DATE_EDGES = ("2024-02-29", "2023-12-31", "2024-01-01", "1970-01-01", "2000-02-29", "1999-12-31", "2100-03-01")
_DATETIME_EDGES = ("2024-02-29T23:59:59", "2024-01-01T00:00:00", "1970-01-01T00:00:00", "2023-12-31T12:30:00",
                   "2024-03-10T02:30:00")
_TIMEDELTA_EDGES = (0.0, 1.0, -1.0, 0.5, 60.0, 3600.0, 86400.0, -86400.0)
_DECIMAL_EDGES = ("0", "1", "-1", "0.01", "0.5", "1.005", "2.675", "100", "-100.50", "1E+3", "12345678.90")
_FRACTION_EDGES = ("0", "1", "-1", "1/2", "1/3", "-2/3", "22/7")
_PATH_EDGES = ("data.txt", "a/b/c.txt", "no_extension", "UPPER.TXT", ".hidden", "file.tar.gz", "with space.txt")
_ANY_POOL: tuple[dict, ...] = ({"v": 0}, {"v": 1}, {"v": -1}, {"f": "2.5"}, {"v": ""}, {"v": "a"}, {"v": "abc"}, {"v": None},
             {"v": True}, {"l": []}, {"l": [{"v": 1}, {"v": 2}]}, {"d": [[{"v": "a"}, {"v": 1}]]})
_CALLBACK_RESULTS = ({"v": None}, {"v": True}, {"v": False}, {"v": 0})  # what a callback of no declared type returns
_CALLBACK_ERROR = ("builtins", "RuntimeError", "callback failed")  # what a callback that keeps failing raises
_ANYKEY_POOL = ({"v": 0}, {"v": 1}, {"v": -1}, {"v": ""}, {"v": "a"}, {"v": "abc"}, {"v": None}, {"v": True})
_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_CHARS = _LETTERS + _LETTERS.upper() + "0123456789 .,-_/:@#'\"éß"


def _f(x: float) -> dict:
    return {"f": repr(float(x))}


def _enum_recipe(member) -> dict:
    cls = type(member)
    return {"e": [cls.__module__, cls.__qualname__, member.name]}


def _literal_recipe(value) -> dict:
    if isinstance(value, enum.Enum):
        return _enum_recipe(value)
    if isinstance(value, bytes):
        return {"b": value.hex()}
    return {"v": value}


def _new(spec, kwargs) -> dict:
    cls = spec[1]
    return {"new": [cls.__module__, cls.__qualname__, kwargs]}


# How your own code makes the objects llmproof can't build from type hints alone: class name ->
# [{"args": [recipe, ...], "kwargs": {...}} (a call to the class in your tests), or
#  {"call": [module, name]} (a function of yours that takes nothing and returns one)].
MAKERS: dict = {}


def _factories(tp) -> list[str]:
    """``tp``'s classmethods and staticmethods that take nothing and say they return a ``tp``."""
    names = []
    for name, raw in vars(tp).items():
        if name.startswith("_") or not isinstance(raw, (classmethod, staticmethod)):
            continue
        try:
            params = list(inspect.signature(raw.__func__).parameters.values())
            returns = _hints(raw.__func__).get("return")
        except Exception:
            continue
        params = params[1:] if isinstance(raw, classmethod) else params
        if any(p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in params):
            continue
        if returns is tp or returns == tp.__name__ or repr(returns).endswith(".Self"):
            names.append(name)
    return names


_MADE: dict = {}  # class -> its "made" spec (or None): each way of making one is tried once per process


def _made(tp):
    """A spec for a class llmproof can't build from its constructor's type hints, from how your own
    code makes one: its own factory methods, calls to it in your tests, and your functions that
    return one. Each is built once here, and kept only if it really gives a ``tp``."""
    if tp not in _MADE:
        _MADE[tp] = _make_ways(tp)
    return _MADE[tp]


def _make_ways(tp):
    ways = [{"call": [tp.__module__, f"{tp.__qualname__}.{name}"]} for name in _factories(tp)]
    for maker in MAKERS.get(tp.__name__, []):
        ways.append(maker if "call" in maker else
                    {"newp": [tp.__module__, tp.__qualname__, maker.get("args", []), maker.get("kwargs", {})]})
    recipes = []
    for recipe in ways:
        try:
            if recipe not in recipes and _buildable(recipe) and isinstance(build(recipe), tp):
                recipes.append(recipe)
        except Exception:
            continue
        if len(recipes) >= 8:
            break
    return ("made", tp, recipes) if recipes else None


def _dedupe(recipes):
    seen, out = set(), []
    for r in recipes:
        key = _sort_key(r)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


class Gen:
    """Makes inputs for one function: typical values, edge cases, then seeded random ones."""

    def __init__(self, seed: int, consts: dict | None = None):
        self.rng = random.Random(seed)
        self.consts = consts or {}

    # -- typical values: what a normal call looks like
    def typical(self, spec, depth=0):
        kind = spec[0]
        if kind == "made":  # an object made the way your own code makes one
            return spec[2][0]
        if kind == "classes":
            return spec[1][0]
        if kind == "callable":
            return {"lam": ["arg"]} if spec[2] else {"lam": ["ret", self.typical(spec[1], depth + 1)]}
        if kind == "ndarray":
            return _nd(spec[1], _ARRAY_TYPICAL[spec[2]])
        plain = {"int": {"v": 3}, "float": {"f": "2.5"}, "bool": {"v": True}, "str": {"v": "hello"},
                 "bytes": {"b": "64617461"}, "none": {"v": None}, "decimal": {"dec": "19.99"},
                 "fraction": {"frac": "1/2"}, "date": {"date": "2024-03-15"},
                 "datetime": {"dt": "2024-03-15T10:30:00"}, "timedelta": {"td": 60.0},
                 "path": {"path": "data.txt"}, "any": {"v": 3}, "anykey": {"v": "a"}}
        if kind in plain:
            return plain[kind]
        if kind in ("written", "parted"):
            return self.edges(spec)[0]
        if kind in ("record", "object"):
            return _holding(kind, self._typicals(spec[1], depth))
        if kind == "near":  # what the code compares a text to; of a number, that is one of its edges
            return spec[2][0] if spec[1] == ("str",) else self.typical(spec[1], depth)
        if kind == "json":
            return _as_json(self.typical(spec[1], depth + 1))
        if kind == "spy":
            return _spied(spec, self.typical(spec[1], depth))
        if kind == "context":
            return _entered(self.typical(spec[1], depth))
        if kind == "stream":
            return _poured(spec, [] if spec[2] is None else self.samples(spec[2], 3, depth + 1) if spec[3] else [self.typical(spec[2], depth + 1)])
        if depth > 3:
            return {"l": []} if kind == "list" else self.typical(_ANY)
        if kind in ("list", "iter"):
            held = self.samples(spec[1], 2 if spec[1][0] in ("record", "object") else 3, depth + 1)
            return {"l" if kind == "list" else "it": [*held, *(held[at % len(held)] for at in range(len(held), _least(spec)))]}
        if kind in ("set", "frozenset"):
            return {"s" if kind == "set" else "fs": _dedupe(self.samples(spec[1], 2, depth + 1))}
        if kind == "tuplevar":
            return {"t": self.samples(spec[1], 2, depth + 1)}
        if kind in ("tuple", "row"):
            return {"t" if kind == "tuple" else "l": [self.typical(s, depth + 1) for s in spec[1]]}
        if kind == "dict":
            return {"d": [[self.typical(spec[1], depth + 1), self.typical(spec[2], depth + 1)]]}
        if kind == "union":
            members = [s for s in spec[1] if s[0] != "none"] or spec[1]
            return self.typical(members[0], depth)
        if kind == "literal":
            return _literal_recipe(spec[1][0])
        if kind == "enum":
            return _enum_recipe(next(iter(spec[1])))
        if kind == "class":
            return _new(spec, {n: d if d is not None else self.typical(s, depth + 1) for n, s, d in spec[2]})
        return {"v": None}

    def _typicals(self, held: list, depth: int) -> list:
        """A typical value for each of a record's keys, and for several of one kind one of its own each: first='a', last='b'."""
        kinds, out = [_plainly(spec) for _, spec, _ in held], []
        for (name, spec, _), kind, nth in zip(held, kinds, _nths(held)):
            few = self.samples(kind, 8) if kinds.count(kind) > 1 and kind[0] in ("int", "float", "str") else []
            out.append((name, few[nth % len(few)] if few else self.typical(spec, depth + 1)))
        return out

    def samples(self, spec, count, depth=0):
        """A few distinct, simple values: the contents of a typical list."""
        kind = spec[0]
        if kind == "int":
            return [{"v": n} for n in (1, 2, 3, 4, 5, 6, 7, 8)[:count]]
        if kind == "float":
            return [{"f": s} for s in ("1.5", "2.5", "4.0", "5.5", "7.0", "8.5", "10.0", "11.5")[:count]]
        if kind == "str":
            return [{"v": s} for s in ("a", "b", "c", "d", "e", "f", "g", "h")[:count]]
        if kind in ("record", "object"):  # each with values of its own
            columns = [(name, self.samples(held, 8, depth + 1), nth) for (name, held, _), nth in zip(spec[1], _nths(spec[1]))]
            return [_holding(kind, [(name, held[(at + nth) % len(held)]) for name, held, nth in columns]) for at in range(count)]
        if spec == _UNKNOWN:
            return self.samples(("str",), count)
        if kind == "list" and len(spec) > 2:  # rows, each as long as the code needs it
            held = self.samples(spec[1], 8, depth + 1)
            return [{"l": [held[(at + i) % len(held)] for i in range(spec[2] or 2)]} for at in range(count)]
        if kind in ("spy", "context"):
            return [_spied(spec, one) if kind == "spy" else _entered(one) for one in self.samples(spec[1], count, depth)]
        if kind == "stream":
            return [self.typical(spec, depth)]
        if kind == "near":
            return _dedupe([*spec[2], *self.samples(spec[1], count, depth)])[:count]
        if kind == "union" and [one in (("none",), ("bool",)) for one in spec[1]] in ([True, False], [False, True]):
            # what may be missing, or is asked whether it is anything: first one that is, then one that isn't (["a", "", "b"], [1, None, 2])
            missing, some = sorted(spec[1], key=lambda one: one not in (("none",), ("bool",)))
            first, *rest = self.samples(some, count, depth + 1)
            return [first, {"v": None if missing == ("none",) else "" if some == _UNKNOWN else False}, *rest][:count]
        edges = self.edges(spec, depth)
        return (edges[:count] or [self.typical(spec, depth)])

    # -- edge cases: boundaries first, using the constants in the code
    def edges(self, spec, depth=0):
        kind = spec[0]
        consts = self.consts
        if kind == "made":
            return list(spec[2])
        if kind == "classes":
            return list(spec[1])
        if kind == "callable":
            results = list(_CALLBACK_RESULTS) if spec[1] == _ANY else self.edges(spec[1], depth + 1)[:4]
            spies = [{"mock": {"ret": {"v": None} if spec[1] == _ANY else self.typical(spec[1], depth + 1)}},
                     {"mock": {"raise": list(_CALLBACK_ERROR)}}]
            return _dedupe(([{"lam": ["arg"]}] if spec[2] else []) + spies + [{"lam": ["ret", r]} for r in results])
        if kind == "ndarray":
            return [_nd(spec[1], values) for values in _ARRAY_EDGES[spec[2]]]
        if kind == "int":
            near = []
            for c in consts.get("int", []):
                near += [c, c - 1, c + 1]
            return _dedupe([{"v": n} for n in near + list(_INT_EDGES)])
        if kind == "float":
            near = []
            for c in consts.get("float", []) + consts.get("int", []):
                near += [_f(c), _f(c + 0.5), _f(c - 0.5)]
            return _dedupe(near + [{"f": s} for s in _FLOAT_EDGES])
        if kind == "str":
            near = []
            for c in consts.get("str", []):
                near += [c, c.upper(), c.lower(), c + " ", " " + c, c[:-1]]
            return _dedupe([{"v": s} for s in near + list(_STR_EDGES)])
        if kind == "bool":
            return [{"v": False}, {"v": True}]
        if kind == "bytes":
            return [{"b": h} for h in _BYTES_EDGES]
        if kind == "none":
            return [{"v": None}]
        if kind == "decimal":
            return [{"dec": s} for s in _DECIMAL_EDGES]
        if kind == "fraction":
            return [{"frac": s} for s in _FRACTION_EDGES]
        if kind == "date":
            return [{"date": s} for s in _DATE_EDGES]
        if kind == "datetime":
            return [{"dt": s} for s in _DATETIME_EDGES]
        if kind == "timedelta":
            return [{"td": s} for s in _TIMEDELTA_EDGES]
        if kind == "path":
            return [{"path": s} for s in _PATH_EDGES]
        if kind == "any":
            return list(_ANY_POOL)
        if kind == "anykey":
            return list(_ANYKEY_POOL)
        if kind == "literal":
            return [_literal_recipe(v) for v in spec[1]]
        if kind in ("written", "parted"):
            return [{"v": text} for text in (_written if kind == "written" else _parted)(*spec[1:])]
        if kind == "enum":
            return [_enum_recipe(m) for m in spec[1]]
        if kind == "near":  # past a text the code compares it to, few others go further than that
            return _dedupe([*spec[2], *self._around(spec), *self.edges(spec[1], depth)[:6 if spec[1] == ("str",) else None]])
        if depth > 3:
            return [self.typical(spec, depth)]
        if kind == "json":
            return _dedupe([_as_json(one) for one in self.edges(spec[1], depth + 1)])
        if kind == "spy":
            fails = {"mock": {"raise": list(_CALLBACK_ERROR), **({"how": spec[2]} if spec[2] else {})}}
            return [*(_spied(spec, one) for one in self.edges(spec[1], depth)[:8]), fails]
        if kind == "context":
            return [_entered(one) for one in self.edges(spec[1], depth)[:8]]
        if kind == "stream":
            held = self.edges(spec[2], depth + 1)[:8] if spec[2] is not None else []
            return _dedupe([self.typical(spec, depth), _poured(spec, []), *(_poured(spec, [one]) for one in held), *([_poured(spec, held)] if spec[3] else [])])
        if kind in ("record", "object"):
            return self._holding_edges(spec, depth)
        if kind == "union":
            lists = [self.edges(s, depth + 1) for s in spec[1]]
            mixed = [r for group in itertools.zip_longest(*lists) for r in group if r is not None]
            return _dedupe(mixed)
        if kind in ("list", "iter", "set", "frozenset", "tuplevar"):
            es = self.edges(spec[1], depth + 1)[:6]
            t = self.typical(spec[1], depth + 1)
            shapes = [[], [t]]
            if len(es) >= 2:
                shapes += [[es[1], es[0]], es[:4], list(reversed(es[:4]))]
            shapes += [[t, t], [t] * 12]
            tag = {"list": "l", "iter": "it", "set": "s", "frozenset": "fs", "tuplevar": "t"}[kind]
            if kind in ("set", "frozenset"):
                shapes = [_dedupe(s) for s in shapes]
            if _least(spec):  # row[0]: those with nothing there come last
                shapes = [*(s for s in [[t] * _least(spec), *shapes] if len(s) >= _least(spec)), *(s for s in shapes if len(s) < _least(spec))]
            return _dedupe([{tag: s} for s in shapes])
        if kind in ("tuple", "row"):
            base, tag = [self.typical(s, depth + 1) for s in spec[1]], "t" if kind == "tuple" else "l"
            out = [{tag: base}]
            for i, s in enumerate(spec[1]):
                for e in self.edges(s, depth + 1)[:4]:
                    row = list(base)
                    row[i] = e
                    out.append({tag: row})
            return _dedupe(out)
        if kind == "dict":
            k, v = self.typical(spec[1], depth + 1), self.typical(spec[2], depth + 1)
            keys = self.edges(spec[1], depth + 1)[:3]
            vals = self.edges(spec[2], depth + 1)[:3]
            out = [{"d": []}, {"d": [[k, v]]}]
            out += [{"d": [[k, e]]} for e in vals]
            if len(keys) >= 2:
                out.append({"d": [[keys[0], v], [keys[1], v]]})
            return _dedupe([{"d": _dedupe_keys(r["d"])} for r in out])
        if kind == "class":
            base = {n: d if d is not None else self.typical(s, depth + 1) for n, s, d in spec[2]}
            out = [_new(spec, base)]
            for name, fspec, _ in spec[2]:
                for e in self.edges(fspec, depth + 1)[:3]:
                    kwargs = dict(base)
                    kwargs[name] = e
                    out.append(_new(spec, kwargs))
            return _dedupe(out)[:12]
        return [self.typical(spec, depth)]

    def _holding_edges(self, spec, depth: int) -> list:
        """A record or an object with one of its values at an edge, taken in turn, and without what the code can do without."""
        kind, held = spec
        base = self._typicals(held, depth)
        out, maybe = [_holding(kind, base)], [name for name, _, maybe in held if maybe]
        for gone in [*([name] for name in maybe), maybe]:
            out.append(_holding(kind, [pair for pair in base if pair[0] not in gone]))
        for edges in itertools.zip_longest(*(self.edges(one, depth + 1)[:8] for _, one, _ in held)):
            for at, edge in enumerate(edges):
                if edge is not None:
                    out.append(_holding(kind, [(name, edge if at == i else recipe) for i, (name, recipe) in enumerate(base)]))
        return _dedupe(out)

    def _around(self, spec) -> list:
        """What the code compares a value to, and what is just beside it."""
        out = []
        for recipe in spec[2]:
            (key, val), = recipe.items()
            if isinstance(val, bool) or val is None:
                out.append([recipe])
            elif isinstance(val, int):
                out.append([recipe, {"v": val - 1}, {"v": val + 1}])
            elif key == "f":
                out.append([recipe, _f(float(val) - 0.5), _f(float(val) + 0.5)])
            else:
                out.append([recipe, *({"v": text} for text in (val.upper(), val.lower(), val + " ", val[:-1]))])
        return [one for group in itertools.zip_longest(*out) for one in group if one is not None]

    # -- random values
    def rand(self, spec, depth=0):
        rng, kind = self.rng, spec[0]
        if kind == "near":
            roll, texts = rng.random(), spec[1] == ("str",)
            return rng.choice(spec[2]) if texts and roll < 0.6 else rng.choice(self._around(spec)) if roll < (0.75 if texts else 0.35) else \
                self.rand(spec[1], depth)
        if kind in ("written", "parted"):
            return {"v": _random_text(spec, rng)} if rng.random() < 0.7 else rng.choice(self.edges(spec))
        if kind == "json":
            return _as_json(self.rand(spec[1], depth + 1))
        if kind == "spy":
            return _spied(spec, self.rand(spec[1], depth))
        if kind == "context":
            return _entered(self.rand(spec[1], depth))
        if kind == "stream":
            return _poured(spec, [] if spec[2] is None else [self.rand(spec[2], depth + 1) for _ in range(rng.randint(0, 5) if spec[3] else 1)])
        if kind in ("record", "object"):
            return _holding(kind, [(name, self.rand(held, depth + 1)) for name, held, maybe in spec[1] if not maybe or rng.random() < 0.7])
        if kind == "made":
            return rng.choice(spec[2])
        if kind == "classes":
            return rng.choice(spec[1])
        if kind == "callable":
            if spec[1] != _ANY and rng.random() < 0.5:
                return {"lam": ["ret", self.rand(spec[1], depth + 1)]}
            return rng.choice(self.edges(spec, depth))
        if kind == "ndarray":
            if rng.random() < 0.3:
                return rng.choice(self.edges(spec, depth))
            count, of = rng.choice((1, 2, 3, 5, 8)), spec[2]
            values = [round(rng.uniform(-100, 100), 2) if of == "f" else rng.random() < 0.5 if of == "b" else
                      rng.randint(0, 100) if of == "u" else rng.randint(-100, 100) for _ in range(count)]
            return _nd(spec[1], values)
        if kind == "int":
            roll = rng.random()
            if roll < 0.45:
                return {"v": rng.randint(-10, 10)}
            if roll < 0.85:
                return {"v": rng.randint(-1000, 1000)}
            if roll < 0.95:
                return {"v": rng.randint(-2**40, 2**40)}
            return rng.choice(self.edges(spec))
        if kind == "float":
            roll = rng.random()
            if roll < 0.5:
                return _f(round(rng.uniform(-1000, 1000), 2))
            if roll < 0.7:
                return _f(round(rng.uniform(-1, 1), 4))
            if roll < 0.85:
                return _f(rng.randint(-100, 100))
            return rng.choice(self.edges(spec))
        if kind == "str":
            if rng.random() < 0.2:
                return rng.choice(self.edges(spec))
            alphabet = _LETTERS if rng.random() < 0.6 else _CHARS
            return {"v": "".join(rng.choice(alphabet) for _ in range(rng.choice((0, 1, 2, 3, 5, 8, 13))))}
        if kind == "bytes":
            return {"b": bytes(rng.randrange(256) for _ in range(rng.choice((0, 1, 3, 8)))).hex()}
        if kind == "decimal":
            return {"dec": str(decimal.Decimal(rng.randint(-100000, 100000)) / 100)}
        if kind == "fraction":
            return {"frac": f"{rng.randint(-20, 20)}/{rng.randint(1, 20)}"}
        if kind == "date":
            return {"date": datetime.date.fromordinal(rng.randint(719163, 767010)).isoformat()}
        if kind == "datetime":
            day = datetime.date.fromordinal(rng.randint(719163, 767010))
            moment = datetime.datetime(day.year, day.month, day.day) + datetime.timedelta(seconds=rng.randrange(86400))
            return {"dt": moment.isoformat()}
        if kind == "timedelta":
            return {"td": float(rng.randint(-100000, 100000))}
        if kind == "any":
            return rng.choice(_ANY_POOL)
        if kind == "anykey":
            return rng.choice(_ANYKEY_POOL)
        if kind in ("bool", "none", "path", "literal", "enum"):
            return rng.choice(self.edges(spec))
        if kind == "union":
            return self.rand(rng.choice(spec[1]), depth)
        if depth > 3:
            return self.typical(spec, depth)
        if kind in ("list", "iter", "set", "frozenset", "tuplevar"):
            items = [self.rand(spec[1], depth + 1) for _ in range(max(rng.choice((0, 1, 2, 3, 4, 6, 8)), _least(spec)))]
            tag = {"list": "l", "iter": "it", "set": "s", "frozenset": "fs", "tuplevar": "t"}[kind]
            return {tag: _dedupe(items) if kind in ("set", "frozenset") else items}
        if kind in ("tuple", "row"):
            return {"t" if kind == "tuple" else "l": [self.rand(s, depth + 1) for s in spec[1]]}
        if kind == "dict":
            pairs = [[self.rand(spec[1], depth + 1), self.rand(spec[2], depth + 1)] for _ in range(rng.choice((0, 1, 2, 3)))]
            return {"d": _dedupe_keys(pairs)}
        if kind == "class":
            kwargs = {}
            for name, fspec, default in spec[2]:
                kwargs[name] = default if default is not None and rng.random() < 0.3 else self.rand(fspec, depth + 1)
            return _new(spec, kwargs)
        return self.typical(spec, depth)


def _dedupe_keys(pairs):
    seen, out = set(), []
    for k, v in pairs:
        key = _sort_key(k)
        if key not in seen:
            seen.add(key)
            out.append([k, v])
    return out


def _fits(recipe, param) -> bool:
    """Whether a seed value is one the parameter takes (seeds must never fake a crash)."""
    try:
        return _accepts(build(recipe), recipe, param)
    except Exception:
        return False


def _shaped(recipe: dict, spec) -> bool:
    """Whether a value has what the code reads of it (refine): a record its keys, a list items that do."""
    (tag, val), = recipe.items()
    kind = spec[0]
    if kind == "union":
        return any(_shaped(recipe, one) for one in spec[1])
    if kind == "near":
        return _shaped(recipe, spec[1])
    if kind in ("record", "object"):
        if tag not in (("d",) if kind == "record" else ("new", "magic")):
            return False
        held = {_sort_key(key): one for key, one in val} if tag == "d" else \
            {_sort_key({"v": name}): one for name, one in (val[2] if tag == "new" else {**val[0], **val[1]}).items()}
        return all(maybe if _sort_key({"v": name}) not in held else _shaped(held[_sort_key({"v": name})], one) for name, one, maybe in spec[1])
    if kind == "class":
        return tag == "new" and val[:2] == [spec[1].__module__, spec[1].__qualname__]
    if kind == "dict":
        return tag == "d" and all(_shaped(one, spec[2]) for _, one in val)
    if kind == "list":
        return tag == "l" and all(_shaped(one, spec[1]) for one in val)
    if kind in ("tuple", "row"):
        return tag == ("t" if kind == "tuple" else "l") and len(val) == len(spec[1]) and all(map(_shaped, val, spec[1]))
    if kind in ("spy", "stream"):
        return tag == "mock" if kind == "spy" else tag == "new" and val[0] == "io"
    plain = {"int": int, "str": str, "bool": bool, "none": type(None)}.get(kind)
    return tag == "v" and type(val) is plain if plain else kind != "float" or tag == "f" or tag == "v" and type(val) is int


def _suits(recipe: dict, param) -> bool:
    """Whether a value made of another argument's is one the parameter takes: by its type hint, and by what the code reads of it."""
    return _fits(recipe, param) and (not param.seen or _shaped(recipe, param.spec))


def _accepts(value, recipe, param) -> bool:
    """Whether a parameter's type hint allows a value. For *args, a tuple of such values; for **kwargs, a dict of them, keyed
    by text. Its own default it takes whatever the hint says (``name: str = None``)."""
    if param.default is not None and _sort_key(recipe) == _sort_key(param.default):
        return True
    if param.kind not in _VARIADIC:
        return _allows(param.hint, value)
    many = param.kind == "VAR_POSITIONAL"
    if not isinstance(value, tuple if many else dict) or not all(isinstance(k, str) for k in (() if many else value)):
        return False
    return all(_allows(param.hint, v) for v in (value if many else value.values()))


def _allows(tp, value, budget: list | None = None) -> bool:
    """Whether a type hint allows a value and what it holds: its items, each place of a tuple, a dataclass's fields. True
    where llmproof can't tell, as for a protocol, and past 2,000 values."""
    budget = [2000] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0:
        return True
    try:
        return _mismatch(value, tp) is None and _allows_inside(tp, value, budget)
    except Exception:  # code of the project's own, in a property or an __eq__
        return True


def _allows_inside(tp, value, budget: list) -> bool:
    if getattr(tp, "__supertype__", None) is not None:  # typing.NewType
        return _allows(tp.__supertype__, value, budget)
    if _ALIAS is not None and isinstance(tp, _ALIAS):  # type Grid = list[list[int]]
        return _allows(tp.__value__, value, budget)
    if isinstance(tp, typing.TypeVar):
        ways = tp.__constraints__ or ((tp.__bound__,) if tp.__bound__ is not None else ())
        return not ways or any(_allows(way, value, budget) for way in ways)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is getattr(typing, "Annotated", object()):
        return _allows(args[0], value, budget)
    if origin in _UNION_TYPES:
        return any(_allows(way, value, budget) for way in args)
    if origin is typing.Literal:
        return any(type(way) is type(value) and way == value for way in args)
    if hasattr(tp, "__required_keys__") and hasattr(tp, "__total__"):  # a TypedDict
        hints = _hints(tp)
        return isinstance(value, dict) and tp.__required_keys__ <= set(value) and \
            all(_allows(hints[key], held, budget) for key, held in value.items() if key in hints)
    if origin is tuple and isinstance(value, tuple):
        if len(args) == 2 and args[1] is Ellipsis:
            return all(_allows(args[0], held, budget) for held in value)
        places = () if args == ((),) else args
        return len(places) == len(value) and all(_allows(way, held, budget) for way, held in zip(places, value))
    if args and isinstance(value, dict) and isinstance(origin, type) and issubclass(origin, cabc.Mapping):
        return all(_allows(args[0], key, budget) for key in value) and \
            (len(args) < 2 or all(_allows(args[1], held, budget) for held in value.values()))
    if len(args) == 1 and isinstance(value, (list, tuple, set, frozenset, collections.deque, str, bytes)) \
            and isinstance(origin, type) and issubclass(origin, cabc.Iterable):
        return all(_allows(args[0], held, budget) for held in value)
    if origin is type and len(args) == 1 and isinstance(args[0], type):
        return issubclass(value, args[0])
    fields: list[str] = list(getattr(type(value), "_fields", [])) if isinstance(value, tuple) else []  # a NamedTuple's
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = [f.name for f in dataclasses.fields(value) if f.init]
    hints = _hints(type(value)) if fields else {}
    return all(_allows(hints[name], getattr(value, name), budget) for name in fields if name in hints and hasattr(value, name))


def _seed_rows(params, seeds, typical):
    """Rows from calls found in the project's own tests: {"args": [recipe, ...], "kwargs": {name: recipe}}. Arguments
    past the named ones go to ``*args``, and keywords it doesn't name to ``**kwargs``, where the function has them."""
    rows = []
    offset = 1 if params and params[0].kind == "SELF" else 0
    slots = [i for i in range(offset, len(params)) if params[i].kind in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD")]
    named = {p.name: i for i, p in enumerate(params) if p.kind in ("POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY")}
    many = next((i for i, p in enumerate(params) if p.kind == "VAR_POSITIONAL"), None)
    keywords = next((i for i, p in enumerate(params) if p.kind == "VAR_KEYWORD"), None)
    for seed in seeds or []:
        args, kwargs = seed.get("args", []), seed.get("kwargs", {})
        rest, others = args[len(slots):], {k: v for k, v in kwargs.items() if k not in named}
        if (rest and many is None) or (others and keywords is None):
            continue
        placed = list(zip(slots, args)) + [(named[k], v) for k, v in kwargs.items() if k in named]
        if len({i for i, _ in placed}) < len(placed):
            continue  # one argument given twice: by place and by name
        if rest:
            placed.append((many, {"t": list(rest)}))
        if others:
            placed.append((keywords, {"d": [[{"v": k}, v] for k, v in others.items()]}))
        if all(_fits(recipe, params[i]) for i, recipe in placed):
            row = list(typical)
            for i, recipe in placed:
                row[i] = recipe
            rows.append(row)
    return rows


_ONE_VALUE = frozenset({"f", "b", "dec", "frac", "date", "dt", "td", "path"})  # recipes of one plain value, with "v"


def _leaves(holder, at) -> typing.Iterator[tuple]:
    """Each plain value in a recipe (a number, a text, a date), as (what holds it, where in that, its sort)."""
    (kind, val), = holder[at].items()
    if kind in _ONE_VALUE or (kind == "v" and type(val) in (int, str)):
        yield holder, at, type(val).__name__ if kind == "v" else kind
    elif kind in ("l", "t", "it", "s", "fs"):
        for i in range(len(val)):
            yield from _leaves(val, i)
    elif kind == "d":
        for pair in val:
            for i in (0, 1):
                yield from _leaves(pair, i)
    elif kind in ("new", "newp"):
        for part in val[2:]:
            for i in range(len(part)) if isinstance(part, list) else part:
                yield from _leaves(part, i)


def _sorts(holder, at) -> list:
    return [sort for _, _, sort in _leaves(holder, at)]


def _way(recipe, rng) -> list:
    """The keys and places that lead to one value deep in a table: "ada" and "chess" in users["ada"]["chess"], 1 and 0 in
    grid[1][0]."""
    way: list = []
    while True:
        (kind, val), = recipe.items()
        if kind not in ("d", "l", "t") or not val:
            return way
        at = len(val) - 1 if rng.random() < 0.3 else rng.randrange(len(val))
        way.append(val[at][0] if kind == "d" else {"v": at})
        recipe = val[at][1] if kind == "d" else val[at]


def relate(row, params, rng):
    """The row with values of its arguments taken from one another, as a caller's are: the keys that lead to a value in its
    table, an item its list holds, the first or last part of its text, a text that has it in it, its length, the same table again.
    None where no two arguments hold values of one sort. Made up one by one, ``name`` was a key of ``prices`` in 7 of 200
    inputs."""
    out = copy.deepcopy(row)
    free = [j for j, param in enumerate(params) if not param.seed_only and param.kind != "SELF"]
    tables, how = [i for i, recipe in enumerate(out) if _way(recipe, rng)], rng.random()
    if tables and how < 0.5:
        table = rng.choice(tables)
        way = max((_way(out[table], rng) for _ in range(4)), key=len)
        for j in free:  # users["ada"]["chess"]: the first text of the call is "ada", the next one "chess"
            if j != table and way and _sorts(out, j) == _sorts(way, 0):
                out[j] = way.pop(0)
    else:
        rng.shuffle(free)
        lent: set = set()  # what a value was taken from stays as it is
        for j in free:
            if j not in lent:
                lent |= how > 0.85 and _copied(out, j, params[j], rng) or _borrow(out, j, rng)
    for j in free:
        if _twice(out[j]) or not _suits(out[j], params[j]):
            out[j] = row[j]
    return out if _sort_key(out) != _sort_key(row) else None


def _copied(out: list, j: int, param, rng) -> set:
    """A table or a list ``j`` as another one is, or but for one item: a table before and after. Gives which one, for relate."""
    (kind, val), = out[j].items()
    like = [i for i in range(len(out)) if i != j and kind in ("l", "d", "s", "fs", "new") and kind in out[i] and _suits(out[i], param)]
    if not like:
        return set()
    i = rng.choice(like)
    out[j] = copy.deepcopy(out[i])
    val = out[j][kind]
    if kind != "new" and val and rng.random() < 0.5:
        del val[rng.randrange(len(val))]
    return {i}


def _borrow(out: list, j: int, rng) -> set:
    """Some of the plain values in argument ``j`` replaced by values of the same sort from the others. Gives which others, for
    relate."""
    known, lent = [], set()
    for i, recipe in enumerate(out):
        if i == j:
            continue
        (kind, val), = recipe.items()
        known += [(sort, holder[at], i, holder is out) for holder, at, sort in _leaves(out, i)]
        if kind in ("l", "t", "s", "fs", "d") or (kind == "v" and isinstance(val, str)):
            known += [("int", {"v": size}, i, False) for size in (len(val) - 1, len(val), len(val) - 1)]
    for holder, at, sort in list(_leaves(out, j)):
        others = [one for one in known if one[0] == sort]
        if not others or rng.random() < 0.4:
            continue
        _, taken, i, whole = rng.choice(others)
        if sort == "str" and rng.random() < (0.85 if whole and holder is out else 0.2):
            taken = {"v": _part_of(taken["v"], holder[at]["v"], rng)}
        holder[at] = dict(taken)
        lent.add(i)
    return lent


def _part_of(text: str, own: str, rng) -> str:
    """The first, the last or a middle part of a text; or, of one no longer than ``own``, a text it is a part of."""
    if len(text) > 1 and (len(text) > len(own) or rng.random() < 0.3):
        cut, end = rng.randrange(1, len(text)), rng.randrange(1, len(text))
        return rng.choice([text[:cut], text[cut:], text[min(cut, end):max(cut, end) + 1]])
    return rng.choice([text + own, own + text, text + own + text, own[:1] + text + own[1:]])


def _twice(recipe) -> bool:
    """Whether a dict in a recipe has one key twice, or a set one item."""
    (kind, val), = recipe.items()
    if kind in ("d", "s", "fs"):
        keys = [_sort_key(one[0] if kind == "d" else one) for one in val]
        if len(set(keys)) < len(keys):
            return True
    inner = [one for pair in val for one in pair] if kind == "d" else val if kind in ("l", "t", "it", "s", "fs") else \
        list(val[2].values()) if kind == "new" else []
    return any(map(_twice, inner))


def plan(params, count: int, gen: Gen, seeds=None, replay=None):
    """Inputs for one function, ``count`` at most: inputs that broke it on an earlier run, a typical call, calls from
    your tests, edge cases, then random calls; and, where it takes more than one argument, a fifth of them made of those by
    taking the values of one argument from another (relate)."""
    if not params:
        return [[]]
    typical = [p.default if p.default is not None else gen.typical(p.spec) for p in params]
    rows = [list(row) for row in replay or [] if isinstance(row, list) and len(row) == len(params)
            and all(_fits(recipe, p) for recipe, p in zip(row, params))]
    rows += [typical] + _seed_rows(params, seeds, typical)
    edge_lists = [[p.default] if p.seed_only else gen.edges(p.spec) or [gen.typical(p.spec)] for p in params]
    for k in range(max(len(e) for e in edge_lists)):
        for i, es in enumerate(edge_lists):
            if k < len(es):
                row = list(typical)
                row[i] = es[k]
                rows.append(row)
    for _ in range(count * 3):
        if len(rows) >= count * 2:
            break
        rows.append([p.default if p.seed_only else gen.rand(p.spec) if gen.rng.random() < 0.75 else gen.rng.choice(es)
                     for p, es in zip(params, edge_lists)])
    out: list = []
    seen: set = set()

    def add(source: typing.Iterator, most: int) -> None:
        while len(out) < most:
            row = next(source, None)
            if row is None:
                return
            if _sort_key(row) not in seen:
                seen.add(_sort_key(row))
                out.append(row)

    related, left = count // 5 if len(params) > 1 else 0, iter(rows)
    add(left, count - related)
    rng = random.Random(f"{len(out)}/{len(params)}")
    add(filter(None, (relate(row, params, rng) for row in rng.choices(out, k=count if related else 0))), count)
    add(left, count)  # where too few arguments hold values of one sort
    return out


def to_try(spec: dict, rows: list) -> list[int]:
    """Which of these inputs a function is still to be called with, by number, in this order. Where a call of an earlier run never ended
    ("skip"), those most like it come last, and none of them is tried where the spec is "cautious". Those that are known already
    ("ended"), or that say nothing ("leave"), aren't called."""
    hung, ended = spec.get("skip") or [], spec.get("ended") or []
    known = {*hung, *ended, *(spec.get("leave") or ())}
    left = [i for i in range(len(rows)) if i not in known]
    if not hung or not left:
        return left
    risk = _risk(rows, hung, ended)
    return sorted((i for i in left if not (spec.get("cautious") and risk(i))), key=risk)


def _risk(rows: list, hung: list, ended: list) -> typing.Callable[[int], int]:
    """How much an input has in common with those that never ended: for how many of its arguments one of them held a number as big, above
    zero or below, or a text or a list as long, which none that ended did; or, where size says nothing, the same value."""
    sizes, same = [[_sizes(one) for one in row] for row in rows], [[_sort_key(one) for one in row] for row in rows]
    found: set = set()  # (argument, which of its sizes, how big), or (argument, None, the value)
    for i in hung:
        why: set = {(at, which, size) for at, of in enumerate(sizes[i]) for which, size in enumerate(of)
                    if size > max((sizes[j][at][which] for j in ended), default=0)}
        found |= why or {(at, None, value) for at, value in enumerate(same[i]) if all(same[j][at] != value for j in ended)}
    return lambda i: sum(same[i][at] == what if which is None else sizes[i][at][which] >= what for at, which, what in found)


_NAMING = {"new": 2, "newp": 2, "call": 2, "ref": 2, "e": 3}  # how many names a recipe begins with: a module's, a class's, a member's


def _sizes(recipe) -> list:
    """How big what a recipe holds is: its largest number, its largest below zero, and how many characters and items there are."""
    up, down, many = 0.0, 0.0, 0
    waiting = [recipe]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):  # a recipe, or the fields of an object, one of which may be called "f"
            for kind, held in one.items():
                waiting.append(float(held) if kind == "f" and isinstance(held, str) else held[_NAMING.get(kind, 0):] if isinstance(held, list) else held)
        elif isinstance(one, (list, str)):
            many += len(one)
            waiting.extend(one if isinstance(one, list) else ())
        elif isinstance(one, (int, float)) and one == one:
            up, down = max(up, one), max(down, -one)
    return [up, down, many]


# Near copies of a text: what a comparison most often gets wrong, and where it and the hash part ways
_TWINS: tuple = (str.upper, lambda s: s + " ", lambda s: " " + s, str.lower, str.title, str.strip)


def _twin(recipe, k: int):
    """A near copy of an input: every text in it changed the same small way (case, spaces around), or not at all."""
    (key, val), = recipe.items()
    if key == "v" and isinstance(val, str):
        return {"v": _TWINS[k % len(_TWINS)](val)}
    if key == "new":
        return {"new": [val[0], val[1], {name: _twin(v, k) for name, v in val[2].items()}]}
    if key == "newp":
        return {"newp": [val[0], val[1], [_twin(a, k) for a in val[2]], {n: _twin(v, k) for n, v in val[3].items()}]}
    if key in ("l", "t"):
        return {key: [_twin(x, k) for x in val]}
    return recipe


def twin_rows(rows: list, count: int = 24) -> list:
    """For a comparison (__eq__(self, other), __lt__, ...): rows whose other is the same as self, or a near copy of it,
    first. Unlike two values made apart, which are seldom equal, these are the pairs it has to get right."""
    twins = [[row[0], row[0] if k % 4 == 0 else _twin(row[0], k), *row[2:]] for k, row in enumerate(rows[:count])]
    out, seen = [], set()
    for row in twins + rows:
        key = _sort_key(row)
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


# ------------------------------------------------------------------ searching

SEARCH_TRIES = 400  # nudged inputs the search may call for one function, at most
SEARCH_KEEP = 24  # of those, how many it may add to the function's inputs
SEARCH_PER_LINE = 6  # inputs kept for each changed line it reaches: the first one there may not show a difference
SEARCH_START = 24  # inputs that ran the function, called again to learn which of its lines each one runs
SEARCH_STALL = 150  # nudges in a row that run no line none ran before and add no input: the search ends there


def _steps(recipe, gen) -> list:
    """Small changes to one plain value, each of the same type: a number one more or less, doubled, negated or
    zero; a text a character longer or shorter, or in capitals; a flag the other way. Half the time, where the code
    and the intent hold constants of its type, one of those instead (or a number one either side of it): the values
    its branches compare against."""
    (key, val), = recipe.items()
    consts, aim = gen.consts, gen.rng.random() < 0.5
    if key == "v" and isinstance(val, bool):
        return [{"v": not val}]
    if key == "v" and isinstance(val, int):
        ints = [n + d for n in consts.get("int", []) if isinstance(n, int) and not isinstance(n, bool) for d in (0, 1, -1)]
        near = ints if aim and ints else [val + 1, val - 1, 0, 1, -1, val * 2, -val, val // 2]
        return [{"v": n} for n in dict.fromkeys(near) if n != val]
    if key == "f":
        x = float(val)
        aimed = [float(n) for n in consts.get("float", []) + consts.get("int", [])
                 if isinstance(n, (int, float)) and not isinstance(n, bool)]
        floats = aimed if aim and aimed else [x + 1, x - 1, 0.0, -0.0, x * 2, x / 2, -x, float("inf"), float("-inf"),
                                              float("nan")]
        return [{"f": r} for r in dict.fromkeys(repr(n) for n in floats) if r != repr(x)]
    if key == "v" and isinstance(val, str):
        aimed_texts = [s for s in consts.get("str", []) if isinstance(s, str)]
        texts = aimed_texts if aim and aimed_texts else ["", val + gen.rng.choice(_LETTERS), val[:-1], val[1:],
                                                         val.upper(), val.lower(), val + val, " " + val]
        return [{"v": s} for s in dict.fromkeys(texts) if s != val]
    if key == "b":
        data = bytes.fromhex(val)
        return [{"b": d.hex()} for d in dict.fromkeys((data[:-1], data + b"\x00", b"")) if d != data]
    return []


def nudge(recipe, spec, gen, depth: int = 0):
    """``recipe`` changed a little and kept within its type (``spec``): one value in it stepped (see _steps), a
    collection one item longer or shorter, or, for a value no step fits (a member of a Literal, an enum, a class
    passed as itself), another value of its type. None where nothing about it can change."""
    rng, kind = gen.rng, spec[0]
    (key, val), = recipe.items()
    if depth > 4:
        return None
    if kind == "near":
        return nudge(recipe, spec[1], gen, depth) if rng.random() < 0.5 else gen.rand(spec, depth)
    if kind in ("int", "float", "str", "bytes", "bool"):
        steps = _steps(recipe, gen)
        return rng.choice(steps) if steps else gen.rand(spec, depth)
    if kind in ("record", "object") and key == ("d" if kind == "record" else "new"):
        fields = {name: field for name, field, _ in spec[1]}
        held = [(pair[0]["v"], pair[1]) for pair in val] if kind == "record" else [*val[2].items()]
        at = rng.randrange(len(held)) if held else 0
        changed = nudge(held[at][1], fields[held[at][0]], gen, depth + 1) if held and held[at][0] in fields else None
        return None if changed is None else _holding(kind, [*held[:at], (held[at][0], changed), *held[at + 1:]])
    if kind in ("list", "iter", "set", "frozenset", "tuplevar") and key in ("l", "it", "s", "fs", "t"):
        items, roll = list(val), rng.random()
        if items and roll < 0.4:
            at = rng.randrange(len(items))
            changed = nudge(items[at], spec[1], gen, depth + 1)
            if changed is None:
                return None
            items[at] = changed
        elif items and roll < 0.6:
            del items[rng.randrange(len(items))]
        elif roll < 0.8:
            items.append(gen.rand(spec[1], depth + 1))
        elif items and roll < 0.9:
            items.insert(rng.randrange(len(items) + 1), rng.choice(items))
        else:
            items = []
        return {key: _dedupe(items) if kind in ("set", "frozenset") else items}
    if kind in ("tuple", "row") and key in ("t", "l") and val and len(val) == len(spec[1]):
        at = rng.randrange(len(val))
        changed = nudge(val[at], spec[1][at], gen, depth + 1)
        return None if changed is None else {key: [*val[:at], changed, *val[at + 1:]]}
    if kind == "dict" and key == "d":
        pairs, roll = [list(pair) for pair in val], rng.random()
        if pairs and roll < 0.5:
            at = rng.randrange(len(pairs))
            changed = nudge(pairs[at][1], spec[2], gen, depth + 1)
            if changed is None:
                return None
            pairs[at][1] = changed
        elif pairs and roll < 0.7:
            del pairs[rng.randrange(len(pairs))]
        elif roll < 0.9:
            pairs.append([gen.rand(spec[1], depth + 1), gen.rand(spec[2], depth + 1)])
        else:
            pairs = []
        return {"d": _dedupe_keys(pairs)}
    if kind == "class" and key == "new":
        fields = {name: (field_spec, val[2].get(name, default)) for name, field_spec, default in spec[2]}
        names = [name for name, (_, held) in fields.items() if held is not None]  # what it is made without is at its default
        if not names:
            return None
        name = rng.choice(names)
        changed = nudge(fields[name][1], fields[name][0], gen, depth + 1)
        return None if changed is None else {"new": [val[0], val[1], {**val[2], name: changed}]}
    if key in ("newp", "new"):  # made as your tests or factories make it: what its arguments must be isn't known
        return _nudge_plain(recipe, gen, depth)
    if kind in ("union", "literal", "enum", "none", "path", "classes", "made", "callable", "ndarray", "decimal",
                "fraction", "date", "datetime", "timedelta", "any", "anykey", "class", "json", "record", "object", "spy", "context", "stream"):
        return gen.rand(spec, depth)
    return None


def _nudge_plain(recipe, gen, depth: int = 0):
    """One plain value somewhere in ``recipe`` stepped (see _steps), where nothing says what type it must be: the
    arguments of an object made as your tests make one. Its type stays the same, and no collection changes length."""
    (key, val), = recipe.items()
    if depth > 4:
        return None
    steps = _steps(recipe, gen)
    if steps:
        return gen.rng.choice(steps)
    if key in ("l", "t") and val:
        at = gen.rng.randrange(len(val))
        changed = _nudge_plain(val[at], gen, depth + 1)
        return None if changed is None else {key: [*val[:at], changed, *val[at + 1:]]}
    if key == "newp":
        places = [("args", at) for at in range(len(val[2]))] + [("kwargs", name) for name in val[3]]
        if not places:
            return None
        where, at = gen.rng.choice(places)
        changed = _nudge_plain(val[2][at] if where == "args" else val[3][at], gen, depth + 1)
        if changed is None:
            return None
        if where == "args":
            return {"newp": [val[0], val[1], [*val[2][:at], changed, *val[2][at + 1:]], val[3]]}
        return {"newp": [val[0], val[1], val[2], {**val[3], at: changed}]}
    if key == "new" and val[2]:
        name = gen.rng.choice(list(val[2]))
        changed = _nudge_plain(val[2][name], gen, depth + 1)
        return None if changed is None else {"new": [val[0], val[1], {**val[2], name: changed}]}
    return None


def nudge_row(row, params, gen):
    """``row`` with one to three of its arguments nudged (see nudge): a branch that asks two things of two arguments
    is passed only when both change. None when nothing changed. Each argument is kept only where it still fits the
    parameter's type hint, as a seed must: a value outside its type could make a crash that proves nothing."""
    open_places = [at for at, p in enumerate(params) if not p.seed_only]
    if not open_places:
        return None
    out = list(row)
    for _ in range(gen.rng.choice((1, 1, 2, 3))):
        at = gen.rng.choice(open_places)
        changed = nudge(out[at], params[at].spec, gen)
        if changed is not None and _sort_key(changed) != _sort_key(out[at]) and _fits(changed, params[at]):
            out[at] = changed
    return out if _sort_key(out) != _sort_key(row) else None


def search(target, entry: dict, gen, goals: list, body: list, only, run) -> dict:
    """Inputs for the changed lines no input ran, each line given as the first and last lines of its statement
    (``goals``). It nudges (see nudge_row) inputs that ran the function, as a fuzzer does: a nudge that runs a line
    of the function (``body``: its first and last lines) that none had run is kept to nudge again, and one that runs
    a changed line no input had run joins the function's inputs, a few for each such line, so the old version is
    compared on it like any other, once a second call has given the same result (the first inputs are checked that
    way too: a result that changes by itself proves nothing). ``run(row, lines, at)`` calls the function on a row,
    recording the lines given;
    ``at`` is the row's place in the inputs, where a call that hangs is recorded (a hang only the change makes is a
    finding too), or None for an input already there. Each nudge takes its place before it is called and gives it
    up unless kept. It gives up after SEARCH_STALL nudges in a row that run no line no input ran and add no input.
    Seeded through ``gen``: the same function and inputs get the same search. Returns what it did."""
    inputs, outcomes = entry["inputs"], entry["outcomes"]

    def reached(lines) -> set:
        return {at for at, (first, last) in enumerate(goals) if any(first <= n <= last for n in lines)}

    before = set().union(*(reached((o or {}).get("lines") or ()) for o in outcomes))
    wanted = {at: 0 for at in range(len(goals)) if at not in before}  # changed lines no input ran: inputs kept for each
    done = {"lines": len(wanted), "reached": 0, "tries": 0, "kept": 0}
    ran = [at for at, o in enumerate(outcomes) if o and o.get("k") in ("ok", "raise")]
    if not wanted or not ran:
        return done
    every = frozenset(range(body[0], body[1] + 1)) | frozenset(only or ())
    changed = frozenset(only or ())
    corpus, covered = [], set()
    for at in ran[::max(1, len(ran) // SEARCH_START)][:SEARCH_START]:
        outcome = run(inputs[at], every, None)
        if outcome is None:
            return done
        corpus.append(inputs[at])
        covered |= set(outcome.get("lines") or ())
    seen, found = {_sort_key(row) for row in inputs}, set()
    progress = 0  # the try that last ran a line no input had run, or added an input
    while wanted and done["tries"] < SEARCH_TRIES and done["kept"] < SEARCH_KEEP \
            and done["tries"] - progress < SEARCH_STALL:
        done["tries"] += 1
        recent = gen.rng.random() < 0.5
        parent = corpus[-1 - gen.rng.randrange(min(len(corpus), 4))] if recent else gen.rng.choice(corpus)
        child = left_out(nudge_row(parent, target.params, gen))
        if child is None or _sort_key(child) in seen:
            continue
        seen.add(_sort_key(child))
        inputs.append(child)
        outcomes.append(None)
        outcome = run(child, every, len(inputs) - 1)
        lines = set((outcome or {}).pop("lines", None) or ())
        hits = {at for at in reached(lines) if at in wanted} if outcome and outcome.get("k") in ("ok", "raise") else set()
        if not hits:
            inputs.pop()
            outcomes.pop()
        if outcome is None:  # out of time
            break
        if outcome.get("k") not in ("ok", "raise"):  # it couldn't be made
            continue
        if not lines <= covered:
            covered |= lines
            corpus.append(child)
            progress = done["tries"]
        if hits:
            again = run(child, changed, len(inputs) - 1)
            if again is None or not same(outcome, again):
                inputs.pop()
                outcomes.pop()
                if again is None:
                    break
                continue
            outcome["lines"] = sorted(lines & changed)
            outcomes[-1] = outcome
            done["kept"] += 1
            progress = done["tries"]
            found |= hits
            for at in hits:
                wanted[at] += 1
                if wanted[at] >= SEARCH_PER_LINE:
                    del wanted[at]
            if child not in corpus:
                corpus.append(child)
    done["reached"] = len(found)
    return done


# ------------------------------------------------------------------ calling


class Printed(io.BytesIO):
    """What the code under test prints: its sys.stdout writes here while a call is made (_call_with). Kept up to a limit, as a call may
    print without end, and only from the thread that makes the call, as another's lines come when they come."""

    LIMIT = 10_000  # bytes: some 200 lines

    def __init__(self) -> None:
        super().__init__()
        self.kept, self.more, self.thread = bytearray(), False, 0

    def start(self) -> io.TextIOWrapper:
        """A call starts: what stands in for its sys.stdout. Another each time, as the code may close it or take it apart."""
        self.kept.clear()
        self.more, self.thread = False, threading.get_ident()
        return io.TextIOWrapper(self, encoding="utf-8", newline="", write_through=True)

    def write(self, data) -> int:
        said = bytes(data)
        if threading.get_ident() != self.thread or len(self.kept) + len(said) > self.LIMIT:
            self.more = True
        else:
            self.kept += said
        return len(said)

    def fileno(self) -> int:
        """The real one's: what the code hands it to (subprocess.run(stdout=sys.stdout)) writes where it wrote before."""
        real = sys.__stdout__
        return super().fileno() if real is None else real.fileno()

    def close(self) -> None:
        """The code may close its sys.stdout, as Python does when nothing holds it any longer: what it printed until then is kept."""

    def text(self) -> str | None:
        """What the call printed. None for what no two calls can be expected to print alike: where an object lies in memory, the lines
        of several threads, and more than is kept."""
        said = self.kept.decode("utf-8", "replace")
        return None if self.more or _ADDRESS.search(said) else said


OUTPUT = Printed()
_ADDRESS = re.compile(r"\b0x[0-9A-Fa-f]{6,16}\b")  # <shop.Cart object at 0x000001F2A3B4C5D6>

class _Skip(Exception):
    """This function cannot be called by the harness; the message says why."""


_VARIADIC = ("VAR_POSITIONAL", "VAR_KEYWORD")


class Param:
    def __init__(self, name, kind, spec, declared, default, annotation, hint=inspect.Parameter.empty, inferred=False,
                 seed_only=False):
        self.name, self.kind, self.spec, self.declared = name, kind, spec, declared
        self.default, self.annotation, self.hint = default, annotation, hint
        self.inferred = inferred  # no type given: read from what its code does with it (used_as)
        self.seed_only = seed_only  # *args or **kwargs with no type: only what your tests pass there, else nothing
        self.seen = False  # its spec holds what the code reads of it, where its type says little (refine)
        self.own: object = _NO_DEFAULT  # its default itself, where a call can change it: each call that leaves it out shares it

    def meta(self) -> dict:
        return {"name": self.name, "kind": self.kind, "declared": self.declared, "inferred": self.inferred,
                "default": self.default, "annotation": self.annotation, "moment": of_the_moment(self.default)}


# Special methods that code calls by what they are for, len(cart) and never cart.__len__(), with how many arguments each takes: what the
# object says there is what Python makes of it, False of two objects that don't know how to compare. render.SPOKEN writes them so.
SPOKEN = {
    "__len__": (len, 0), "__str__": (str, 0), "__repr__": (repr, 0), "__bool__": (bool, 0), "__int__": (int, 0), "__float__": (float, 0),
    "__iter__": (iter, 0), "__next__": (next, 0), "__reversed__": (reversed, 0), "__hash__": (hash, 0), "__abs__": (abs, 0),
    "__neg__": (operator.neg, 0), "__getitem__": (operator.getitem, 1), "__contains__": (operator.contains, 1), "__eq__": (operator.eq, 1),
    "__ne__": (operator.ne, 1), "__lt__": (operator.lt, 1), "__le__": (operator.le, 1), "__gt__": (operator.gt, 1), "__ge__": (operator.ge, 1),
    "__add__": (operator.add, 1), "__sub__": (operator.sub, 1), "__mul__": (operator.mul, 1), "__truediv__": (operator.truediv, 1),
    "__floordiv__": (operator.floordiv, 1), "__mod__": (operator.mod, 1), "__and__": (operator.and_, 1), "__or__": (operator.or_, 1)}


class Target:
    def __init__(self, kind, call, params, returns, attr=None, is_generator=False):
        self.kind, self.call, self.params, self.returns = kind, call, params, returns
        self.attr, self.is_generator = attr, is_generator
        self.prints: bool | None = None  # whether a call of it has printed so far; None where nobody asks (_call_with)
        self.files = ""  # whether what a call leaves in files is recorded: "all", "adds" where it also writes some the old one doesn't

    def bind(self, values):
        call, rest, params = self.call, values, self.params
        if self.kind == "property":  # read when the call is made, under its time limit, never before
            owner, attr = values[0], self.attr
            return (lambda: getattr(owner, attr)), [], {}
        if self.kind == "method":
            rest, params = values[1:], params[1:]
            asked, takes = SPOKEN.get(self.attr, (None, -1))
            if takes == len(params) and all(p.kind in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD") for p in params):
                return asked, [values[0], *rest], {}
            call = getattr(values[0], self.attr)
        args, kwargs = [], {}
        for p, v in zip(params, rest):
            if p.kind == "KEYWORD_ONLY":
                kwargs[p.name] = v
            elif p.kind == "VAR_POSITIONAL":
                args.extend(v)
            elif p.kind == "VAR_KEYWORD":
                kwargs.update(v)
            else:
                args.append(v)
        return call, args, kwargs


def _annotation_text(ann) -> str:
    if ann is inspect.Parameter.empty:
        return ""
    if isinstance(ann, str):
        return ann
    try:
        return inspect.formatannotation(ann)
    except Exception:
        return repr(ann)


def _params_of(func, skip_first: bool):
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError) as exc:
        raise _Skip(f"cannot read its signature ({exc})") from None
    hints = _hints(inspect.unwrap(func))
    params = []
    items = list(sig.parameters.values())
    tree: typing.Any = _NO_DEFAULT  # the function's code, read once, when a parameter with no type first needs it
    if skip_first and items:
        items = items[1:]
    gap = False  # a parameter passed by place was left out: what comes after it can't be passed by place
    for p in items:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            if not (gap and p.kind is p.VAR_POSITIONAL):
                params.append(_variadic(p, hints.get(p.name, p.annotation)))
            continue
        ann = hints.get(p.name, p.annotation)
        has_default = p.default is not p.empty
        used = None
        if ann is inspect.Parameter.empty:
            if not has_default:
                tree = _source_tree(func) if tree is _NO_DEFAULT else tree
                kind = used_as(tree, p.name) if tree is not None else None
                used = _USED_AS[kind] if kind else None
            spec = _spec_of_value(p.default) if has_default else used or _spec_from_name(p.name)
            declared = False
        else:
            spec, declared = describe(ann)
        default = to_recipe(p.default) if has_default else None
        if spec is None:
            if has_default:
                gap = gap or p.kind is not p.KEYWORD_ONLY
                continue  # leave it at its default
            raise _Skip(f"llmproof cannot make values for '{p.name}: {_annotation_text(ann)}' yet")
        place = p.kind.name
        if gap and p.kind is p.POSITIONAL_ONLY:
            continue  # it can't be named, and its place is taken: it stays at its default, as Python says it must have
        if gap and p.kind is p.POSITIONAL_OR_KEYWORD:
            place = "KEYWORD_ONLY"  # by name, so it isn't given in the place of the one left out
        params.append(Param(p.name, place, spec, declared, default, _annotation_text(ann), ann,
                            inferred=used is not None))
        if default is not None and _mutable(p.default):
            params[-1].own = p.default
    return params, hints.get("return", inspect.Parameter.empty)


def _variadic(p, ann) -> Param:
    """``*args`` or ``**kwargs``: given nothing, as a plain call gives them, unless your own tests pass something there
    (_seed_rows), or a type hint says what each value is. Values from your tests are no guess (declared)."""
    many = p.kind is p.VAR_POSITIONAL
    inner, declared = describe(ann) if ann is not inspect.Parameter.empty else (None, True)
    if inner is None:
        declared = True  # nothing, as a plain call passes, or what your tests pass
    spec = ("tuplevar", inner or _ANY) if many else ("dict", ("str",), inner or _ANY)
    return Param(p.name, p.kind.name, spec, declared, {"t": []} if many else {"d": []}, _annotation_text(ann), ann,
                 seed_only=inner is None)


def forwards_arguments(module, qualname: str) -> bool:
    """Whether the function takes *args or **kwargs. llmproof passes only what your tests pass there, or values of
    the type they declare, so it can't know all the function passes on through them, or what the callee needs."""
    obj = module
    try:
        for part in qualname.split("."):
            obj = inspect.getattr_static(obj, part) if inspect.isclass(obj) else getattr(obj, part)
        func = obj.__func__ if isinstance(obj, (staticmethod, classmethod)) else obj
        sig = inspect.signature(inspect.unwrap(func))
    except (AttributeError, TypeError, ValueError):
        return False
    return any(p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in sig.parameters.values())


_COMPARISONS = ("__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__")


def resolve_target(module, qualname: str) -> Target:
    parts = qualname.split(".")
    if len(parts) == 1:
        fn = getattr(module, parts[0], None)
        if fn is None or not callable(fn):
            raise _Skip("not found in the module")
        params, returns = _params_of(fn, skip_first=False)
        raw = inspect.unwrap(fn)
        return Target("function", fn, params, returns,
                      is_generator=inspect.isgeneratorfunction(raw) or inspect.isasyncgenfunction(raw))
    if len(parts) != 2:
        raise _Skip("functions inside nested classes are not supported yet")
    cls = getattr(module, parts[0], None)
    if not isinstance(cls, type):
        raise _Skip(f"class {parts[0]} not found in the module")
    attr = parts[1]
    if attr in ("__init__", "__new__"):  # both run when the class is called: Cls(...) makes one
        params, _ = _params_of(getattr(cls, attr), skip_first=True)  # as the class has it, inherited too
        return Target("init", cls, params, inspect.Parameter.empty)
    raw = inspect.getattr_static(cls, attr, None)
    if raw is None:
        raise _Skip("not found on the class")
    if isinstance(raw, (property, functools.cached_property)):  # read, not called: obj.total
        getter = raw.fget if isinstance(raw, property) else raw.func
        if getter is None:
            raise _Skip("a property with nothing to read")
        spec, declared = _describe_class(cls, 0)
        if spec is None or spec[0] not in ("class", "made"):
            raise _Skip(f"llmproof cannot build a {cls.__name__} to read this property on")
        returns = _hints(inspect.unwrap(getter)).get("return", inspect.Parameter.empty)
        return Target("property", None, [Param("self", "SELF", spec, declared, None, cls.__qualname__, cls)],
                      returns, attr=attr)
    if isinstance(raw, (staticmethod, classmethod)):
        func = raw.__func__
        params, returns = _params_of(func, skip_first=isinstance(raw, classmethod))
        return Target("static" if isinstance(raw, staticmethod) else "classmethod", getattr(cls, attr),
                      params, returns, is_generator=inspect.isgeneratorfunction(func))
    if not callable(raw):
        raise _Skip("not callable")
    spec, declared = _describe_class(cls, 0)
    if spec is None or spec[0] not in ("class", "made"):
        raise _Skip(f"llmproof cannot build a {cls.__name__} to call this method on")
    params, returns = _params_of(raw, skip_first=True)
    if attr in _COMPARISONS and params and not params[0].declared:  # what it is compared with: another of the class
        other = params[0]
        params[0] = Param(other.name, other.kind, spec, False, other.default, other.annotation, other.hint)
    params.insert(0, Param("self", "SELF", spec, declared, None, cls.__qualname__, cls))
    return Target("method", None, params, returns, attr=attr, is_generator=inspect.isgeneratorfunction(raw))


def _runtime_classes(tp):
    """[[module, qualname], ...] for an isinstance() check in a test, or None if it cannot be written."""
    if tp is None or tp is type(None):
        return [["builtins", "NoneType"]]
    if getattr(tp, "__supertype__", None) is not None:
        return _runtime_classes(tp.__supertype__)
    origin = typing.get_origin(tp)
    if origin in _UNION_TYPES:
        out = []
        for arg in typing.get_args(tp):
            part = _runtime_classes(arg)
            if part is None:
                return None
            out += part
        return out
    if origin is not None:
        tp = origin
    if not isinstance(tp, type):
        return None
    if tp is float:
        return [["builtins", "int"], ["builtins", "float"]]
    return [[tp.__module__, tp.__qualname__]]


def check_type(value, tp):
    """None if ``value`` fits annotation ``tp`` (or llmproof cannot tell); otherwise what is wrong."""
    wrong = _mismatch(value, tp)
    if wrong is not None:
        return {"where": "result", "expected": wrong, "got": type(value).__qualname__}
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin in (list, set, frozenset, cabc.Sequence, cabc.MutableSequence, cabc.Set) and args:
        if isinstance(value, (list, set, frozenset, tuple)):
            for item in itertools.islice(value, 200):
                wrong = _mismatch(item, args[0])
                if wrong is not None:
                    return {"where": "items", "expected": wrong, "got": type(item).__qualname__}
    if origin in (dict, cabc.Mapping, cabc.MutableMapping) and len(args) == 2 and isinstance(value, dict):
        for part, values in (("keys", value.keys()), ("values", value.values())):
            for item in itertools.islice(values, 200):
                wrong = _mismatch(item, args[0] if part == "keys" else args[1])
                if wrong is not None:
                    return {"where": part, "expected": wrong, "got": type(item).__qualname__}
    return None


def _mismatch(value, tp):
    """The classes ``value`` should have been, if it does not fit ``tp`` at the top level."""
    if tp is inspect.Parameter.empty or tp is typing.Any or tp is object or isinstance(tp, (str, typing.TypeVar)):
        return None
    if getattr(tp, "__supertype__", None) is not None:
        return _mismatch(value, tp.__supertype__)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is getattr(typing, "Annotated", object()):
        return _mismatch(value, args[0])
    if origin in _UNION_TYPES:
        if any(_mismatch(value, a) is None for a in args):
            return None
        return _runtime_classes(tp)
    if origin is typing.Literal:
        return None
    classes = _runtime_classes(tp)
    if classes is None:
        return None
    if tp in (float, complex) and isinstance(value, (int, float)) or tp is complex and isinstance(value, complex):
        return None
    if tp is bytes and isinstance(value, (bytes, bytearray, memoryview)):
        return None
    try:
        runtime = tuple(_resolve(m, q) if m != "builtins" or q != "NoneType" else type(None) for m, q in classes)
        return None if isinstance(value, runtime) else classes
    except Exception:
        return None


def _raised(exc: BaseException) -> dict:
    frames = traceback.extract_tb(exc.__traceback__)
    ours = () if FILES is None else (FILES.source, PROGRAMS and PROGRAMS.source)
    while frames and frames[-1].filename in ours:
        frames.pop()  # what stands in for a function of Python's own, which has no frame
    line, inner = (frames[-1].line or "").strip() if frames else "", len(frames)
    while len(frames) > 1 and FILES is not None and (FILES.is_pythons(frames[-1].filename) or frames[-1].filename in ours):
        frames.pop()  # os.path.join(None) is a mistake of the line that calls it, like len(None), which has no frame
    last, said = frames[-1] if frames else None, _safe_str(exc)
    refused = len(frames) < inner and isinstance(exc, TypeError) and "NoneType" in said  # and so is json.loads(None)
    meant = line == "raise" or line.startswith("raise ")
    if not meant and last is not None and len(frames) == inner and (isinstance(exc, AssertionError) or _RAISES.search(line)):
        meant = _on_purpose(last.filename, last.lineno or 0, tuple(cls.__name__ for cls in type(exc).__mro__))
    held = _carried(exc)
    return {"k": "raise", "x": [type(exc).__module__, type(exc).__qualname__], "msg": said, "deliberate": meant and not refused,
            "at": [last.filename, last.lineno] if last else None, **({} if held is None else {"e": held})}


def _carried(exc: BaseException) -> dict | None:
    """What an error holds for the code that catches it: an HTTP status, a code, the name of a field. That of one of your classes, or that
    your code raises: what a library puts in an error of its own (json, where the text goes wrong) is the library's affair, and None."""
    trace, cls = exc.__traceback__, type(exc)
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    yours = _is_yours(cls.__module__)
    if not yours and (trace is None or not _is_yours(str(trace.tb_frame.f_globals.get("__name__")))):
        return None
    try:
        held = {name: one for name, one in _held_by(exc).items() if not name.startswith("_") and not isinstance(one, types.MethodType)}
        if isinstance(exc, OSError):
            held["errno"] = exc.errno
        if yours and not held:  # class Refused(Exception): pass, and raise Refused(404, "no such item")
            held["args"] = exc.args
        return {"o": [cls.__module__, cls.__qualname__, _but_for_words(canon(held))]}
    except Exception:
        return None  # an attribute that can't be read


_IN_WORDS = {"args", "message", "msg", "detail", "description", "strerror"}  # what an error holds under these is for a reader, one word too


def _but_for_words(recorded, name: str = ""):
    """A recorded value with a mark (varying.py) in the place of each text that is worded for a reader, as its name or the blanks in it
    say: no code goes by that. ``name``: what the value is called."""
    if isinstance(recorded, list):
        return [_but_for_words(one, name) for one in recorded]
    if not isinstance(recorded, dict) or len(recorded) != 1:
        return recorded
    (kind, val), = recorded.items()
    if kind == "v":
        return {"~": {"type": "str"}} if isinstance(val, str) and (name in _IN_WORDS or re.search(r"\s", val)) else recorded
    if kind == "exc":  # the error it came of: by its class, and by what it holds
        return {kind: [*val[:2], "", *(_but_for_words(one) for one in val[3:])]}
    if kind == "d":
        return {kind: [[key, _but_for_words(one, str(key.get("v", name)))] for key, one in val]}
    if kind in ("l", "t", "it", "s", "fs"):
        return {kind: _but_for_words(val, name)}
    if kind in ("o", "nt"):
        return {kind: [*val[:2], _but_for_words(val[2], name)]}
    return {kind: [*val[:2], {field: _but_for_words(one, field) for field, one in val[2].items()}]} if kind == "dc" else recorded


_RAISES = re.compile(r"[:;]\s*raise\b")  # a raise beside its condition
# Reading one of these off a value asks about it; computing with it (total // parts) is the function's own work
_ASKS = frozenset({"len", "int", "float", "str", "bool", "bytes", "type", "list", "tuple", "set", "frozenset", "dict", "sorted", "min",
                   "max", "sum", "abs", "round", "isinstance", "issubclass", "hasattr", "getattr", "callable", "any", "all", "zip",
                   "enumerate", "range", "reversed", "iter", "next", "map", "filter", "repr", "Path", "Decimal"})


@functools.lru_cache(maxsize=256)
def _on_purpose(filename: str, line: int, names: tuple) -> bool:
    """Whether the statement at this line raises the error by design: ``if not items: raise KeyError(name)`` on one line, or an
    assertion about what the function was given (``assert side >= 0``). One about what the function made of it (``assert low +
    high == total``) says what can't happen, so its failure is a bug. ``names``: the error's class and those it derives from."""
    try:
        tree = ast.parse("".join(linecache.getlines(filename)))
    except (SyntaxError, ValueError, RecursionError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and node.lineno <= line <= (node.end_lineno or node.lineno):
            made = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            name = getattr(made, "id", getattr(made, "attr", ""))
            if not name[:1].isupper() or name in names:  # raise, raise err, raise KeyError(n)
                return True
    if names[0] != "AssertionError":
        return False
    around = [fn for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
              and fn.lineno <= line <= (fn.end_lineno or fn.lineno)]
    checks = [node for fn in around[-1:] for node in ast.walk(fn)  # ast.walk gives an inner function after the one it is in
              if isinstance(node, ast.Assert) and node.lineno <= line <= (node.end_lineno or node.lineno)]
    return bool(checks) and _about_the_input(around[-1], checks[0].test)


def _about_the_input(fn, test) -> bool:
    """Whether a condition in a function is about nothing but what the function was given, and names of its module: its
    parameters, and what is only read off them (``count = len(items)``, ``for item in items``)."""
    made: dict[str, list] = {}  # each name the function binds, with what to: None where that is its own work

    def bind(target, value) -> None:
        for node in ast.walk(target):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                made.setdefault(node.id, []).append(value)

    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            bind(node.target, node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            bind(node.target, node.iter)
        elif isinstance(node, (ast.AugAssign, ast.NamedExpr)):
            bind(node.target, None)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bind(item.optional_vars, None)

    def given(node, seen: frozenset = frozenset()) -> bool:
        own = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}  # a comprehension's
        for part in ast.walk(node):
            # A calculation, or a call of a function of yours, in the condition only words what it asks: assert valid(name)
            if seen and (isinstance(part, ast.BinOp) or (isinstance(part, ast.Call) and _works(part.func))):
                return False
            if isinstance(part, ast.Name) and part.id not in own and part.id in made and (part.id in seen or not all(
                    value is not None and given(value, seen | {part.id}) for value in made[part.id])):
                return False
        return True

    return any(isinstance(n, ast.Name) for n in ast.walk(test)) and given(test)


def _works(called) -> bool:
    """Whether what is called may do more than read something off a value: a function of yours, or a method of its own."""
    if isinstance(called, ast.Attribute):
        return isinstance(called.value, ast.Name) and called.value.id in ("self", "cls")
    return getattr(called, "id", "") not in _ASKS


async def _wait_for(given, way: list):
    """What a call comes to: awaited where it is to be, and the items of an async generator as a list, up to those canon keeps of an
    iterator's. ``way`` is told how, for the test that shows it (render._waiting): "run" a coroutine, as asyncio.run takes it, "wait" for
    anything else to await (a future), or read the "items"."""
    if inspect.isawaitable(given):
        way[:] = ["run" if inspect.iscoroutine(given) else "wait"]
        given = await given
    if not _streams(given):
        return given
    way[:], items = ["items"], []
    async for item in given:
        items.append(item)
        if len(items) > 1000:
            return iter(items)  # more than canon keeps
    return items


def _streams(given) -> bool:
    return isinstance(given, cabc.AsyncIterator) and not _is_spy(given)


def _promised(tp, way: list):
    """What a function's annotation says of what its call came to: ``-> Awaitable[int]`` says int of the awaited value, and nothing
    is said of it by ``-> Job``, a class of yours to await, or of a list of its items by ``-> AsyncIterator[int]``."""
    origin, args = typing.get_origin(tp) or tp, typing.get_args(tp)
    if not way or origin is typing.Literal:
        return tp
    if way == ["items"]:
        return inspect.Parameter.empty
    if origin is getattr(typing, "Annotated", object()):
        return _promised(args[0], way)
    if origin in _UNION_TYPES:
        held = [_promised(arg, way) for arg in args]
        return inspect.Parameter.empty if inspect.Parameter.empty in held else typing.Union[tuple(held)]
    if isinstance(origin, type) and issubclass(origin, cabc.Awaitable):
        return args[-1] if args and origin in (cabc.Awaitable, cabc.Coroutine, asyncio.Future, asyncio.Task) else inspect.Parameter.empty
    return tp


HARD_STOP = 3.0  # at most this long past its time limit, faulthandler ends a call that holds the interpreter
# faulthandler's timer, one per process: the harness's own (Watchdog). Taken before the code it checks is imported.
_ARM, _DISARM = faulthandler.dump_traceback_later, faulthandler.cancel_dump_traceback_later


def keep_the_timer() -> None:
    """Code the harness calls gets stand-ins for faulthandler's timer that do nothing. Armed by a function being
    checked with exit=True, the timer ended the harness seconds later and every result for the module was lost
    (found as llmproof checked its own Watchdog.ready); cancelled, it no longer stops a call that holds the
    interpreter."""
    faulthandler.dump_traceback_later = _timer_kept
    faulthandler.cancel_dump_traceback_later = _timer_kept


def _timer_kept(*args, **kwargs) -> None:
    """faulthandler's timer, as the code the harness checks sees it: kept for the harness."""


class Watchdog(threading.Thread):
    """Ends the process when one call runs too long, after saving what has been recorded.

    A call that holds the interpreter keeps this thread from running at all: one long C call, such as
    [0] * (2**31 - 1) where nothing caps memory (macOS), or sum() over a huge range. So faulthandler's timer,
    a thread that needs no interpreter, ends the process instead, between 1 and HARD_STOP seconds past the
    call's time limit, after writing the stack to ``stuck``; the engine then runs the job again, with that
    call recorded as a timeout (see Position). Building the input a call is given counts too: a build that
    takes more than a call's time limit and a second can be ended the same way. Arming the timer starts a
    thread (0.2 ms on Windows), so it is armed again only when less than that is left on it."""

    def __init__(self, on_timeout, stuck=None):
        super().__init__(daemon=True)
        self._until: float | None = None
        self._turn = threading.Lock()  # see deadline
        self.on_timeout = on_timeout
        self.stuck = stuck
        self.hard_until = 0.0  # when faulthandler's timer ends the process, unless it is armed again first

    @property
    def deadline(self) -> float | None:
        """When the call that runs is out of time: set before each call, and to None once it has ended. A call may end by itself just
        after its time, one that held the interpreter most of all, and by then this thread is ending the process. So what sets this
        waits until the process is gone: nothing goes on, and writes over what is being saved."""
        return self._until

    @deadline.setter
    def deadline(self, moment: float | None) -> None:
        with self._turn:
            self._until = moment

    def ready(self, timeout: float) -> None:
        """Before each call, and before the input it is called on is built."""
        now = time.monotonic()
        if self.stuck is not None and self.hard_until - now < timeout + 1.0:
            _ARM(timeout + HARD_STOP, exit=True, file=self.stuck)
            self.hard_until = now + timeout + HARD_STOP

    def rest(self) -> None:
        """After a function's calls: no timer while nothing is called (planning inputs, saving results)."""
        if self.hard_until:
            _DISARM()
            self.hard_until = 0.0

    def run(self):
        while True:
            time.sleep(0.02)
            with self._turn:  # kept until the process is gone, where the call is out of time
                if self._until is not None and time.monotonic() > self._until:
                    try:
                        if self.stuck is not None:
                            _DISARM()  # saving may take longer than it allows
                        self.on_timeout()
                    finally:
                        os._exit(0)


class Position:
    """Which call is running: its function's place in the job (counted from 1) and its input's index, kept in a
    file mapped into memory. When faulthandler ends the process, nothing else is saved; a mapped file keeps
    what was written in it, and writing costs no system call."""

    def __init__(self, path: str | None):
        self.view = None
        if path:
            with open(path, "w+b") as fh:
                fh.write(bytes(16))
                fh.flush()
                self.view = mmap.mmap(fh.fileno(), 16)

    def set(self, number: int, index: int) -> None:
        if self.view is not None:
            self.view[:16] = struct.pack("<qq", number + 1, index)


class LineTrace:
    """Records which lines of one file run during a call: the 'suspect line' in a finding, and, with
    ``only`` (the changed lines), which planted bugs an input can show at all. On Python 3.12+ every other
    line is switched off after it first runs, so recording the changed lines costs next to nothing."""

    _tool = None  # the sys.monitoring tool id, claimed once per process
    _active = None  # the LineTrace recording now, if any
    _kind = None  # the last one started: what to keep listening for between recorded calls

    def __init__(self, path: str, only=None):
        self.path = self._place(path)
        self.only = frozenset(only) if only is not None else None
        self.seen: set = set()
        # Whether code is this file's, by file name. Never by code object: Python counts two functions as equal when
        # their code and first line are, whatever their files (a module, and a vendored copy of it).
        self._by_file: dict = {}

    @staticmethod
    def _place(path: str) -> str:
        """Not by os.path.abspath: that asks which folder this runs in, and your code would seem to (_files.View.from_here)."""
        return os.path.normcase(os.path.normpath(path))

    def _mine(self, code) -> bool:
        hit = self._by_file.get(code.co_filename)
        if hit is None:
            hit = self._by_file[code.co_filename] = self._place(code.co_filename) == self.path
        return hit

    def _local(self, frame, event, arg):
        if event == "line" and (self.only is None or frame.f_lineno in self.only):
            self.seen.add(frame.f_lineno)
        return self._local

    def _global(self, frame, event, arg):
        return self._local if self._mine(frame.f_code) else None

    @staticmethod
    def _on_line(code, line):
        tracer = LineTrace._active or LineTrace._kind
        if tracer is None or not tracer._mine(code) or (tracer.only is not None and line not in tracer.only):
            return sys.monitoring.DISABLE  # never needed by this kind of recording
        if tracer is LineTrace._active:
            tracer.seen.add(line)
        return None

    def _monitor(self) -> bool:
        monitoring = getattr(sys, "monitoring", None)
        if monitoring is None:
            return False
        if LineTrace._tool is None:
            tool = next((t for t in (4, 3, 5, 1, 0, 2) if monitoring.get_tool(t) is None), None)
            if tool is None:
                return False
            monitoring.use_tool_id(tool, "llmproof-lines")
            monitoring.register_callback(tool, monitoring.events.LINE, LineTrace._on_line)
            monitoring.set_events(tool, monitoring.events.LINE)
            LineTrace._tool = tool
        kind = LineTrace._kind
        if kind is None or (kind.path, kind.only) != (self.path, self.only):
            if kind is not None:
                monitoring.restart_events()  # what the last kind switched off, this one may need
            LineTrace._kind = self
        return True

    @staticmethod
    def release() -> None:
        """Give the sys.monitoring tool back. Left on, its callback still runs while Python shuts down, after
        this module's globals are gone. The harness ends with os._exit, so only a longer-lived process needs it."""
        monitoring = getattr(sys, "monitoring", None)
        if monitoring is not None and LineTrace._tool is not None:
            monitoring.set_events(LineTrace._tool, 0)
            monitoring.register_callback(LineTrace._tool, monitoring.events.LINE, None)
            monitoring.free_tool_id(LineTrace._tool)
        LineTrace._tool = LineTrace._kind = LineTrace._active = None

    def start(self) -> None:
        if self._monitor():
            LineTrace._active = self
        else:
            sys.settrace(self._global)

    def stop(self) -> None:
        if LineTrace._active is self:
            LineTrace._active = None
        else:
            sys.settrace(None)


FAULT_MESSAGE = "made to fail by llmproof"


@contextlib.contextmanager
def fault_patch(fault: dict):
    """What makes one thing go wrong for a call. fault["gone"]: a file or a folder of your project's isn't there.
    fault["programs"]: each program fails (1), or isn't installed (None), as _start_again has it. Else each of fault["places"] fails, as unittest.mock.patch names it ("json.loads", "app.config.open"): (its name, whether to create it
    where it is missing, the exception it raises, a built-in one or one named by its module path, and that one's arguments).
    Gives a function that says whether the call met it."""
    from unittest import mock

    if "gone" in fault:
        FILES.take(fault["gone"])
        yield lambda: FILES.sought
        return
    if "programs" in fault:
        yield lambda: PROGRAMS.asked
        return
    with contextlib.ExitStack() as patches:
        made = []
        for where, create, name, args in fault["places"]:
            exc = getattr(builtins, name, None) if "." not in name else pkgutil.resolve_name(name)
            if not (isinstance(exc, type) and issubclass(exc, BaseException)):
                raise _Skip(f"{name} is not an exception")
            made.append(patches.enter_context(mock.patch(where, side_effect=exc(*args), create=create)))
        yield lambda: any(one.called for one in made)


def call_once(target: Target, row, watchdog: Watchdog, timeout: float, trace: str | None = None, only=None,
              fault: dict | None = None, keep: dict | None = None, yours: bool = False) -> dict:
    """One call on an input row. With ``keep``, the values it was given and what it returned are kept there, for
    the laws checked after it (check_laws), and whether it left its arguments as it found them is recorded. With ``yours``,
    a call your tests make, or one the search made of it: "unfit" is recorded where its type hints don't allow what it passes, as
    in ``with pytest.raises(TypeError): total("x")``."""
    before = Away.times, Lacks.tick
    _start_again(fault)
    try:
        values = [build(r) for r in row]
        for i, param in enumerate(target.params[:len(row)]):
            if param.own is not _NO_DEFAULT and _sort_key(row[i]) == _sort_key(param.default):
                values[i] = param.own  # left out by the caller: ``def add(item, items=[])`` shares it with every call
    except BaseException as exc:  # a constructor in the project rejected the input
        return _stayed({"k": "skip", "why": f"could not build the input: {type(exc).__name__}: {_safe_str(exc)}"}, before)
    unfit = yours and not all(_accepts(*given) for given in zip(values, row, target.params))
    outcome = _said(_stayed(call_with(target, values, watchdog, timeout, trace, only, fault, keep=keep), before), row, target.params)
    if unfit:
        outcome["unfit"] = True
    return _wrote(_ran(outcome, row, target.params), target.files)


def _start_again(fault: dict | None = None) -> None:
    """A call starts, from your files as they are, with no program asked for yet. fault: how each one it asks for ends."""
    if FILES is not None:
        FILES.again()
    if PROGRAMS is not None:
        PROGRAMS.again((fault or {}).get("programs", 0))


MOST_PROGRAMS = 100  # of the commands a call asked for, how many its record holds, and then how many more there were


def _ran(outcome: dict, row: list, params: list) -> dict:
    """The outcome, with the programs the call asked for: "told", those that never started, "read", those of them whose answer
    your code read ("given": the words in these that the caller gave), "looked", those that only look, and how your code asked
    ("how", _programs.Programs.how; "others" where a process of its own may have asked for more)."""
    if PROGRAMS is not None and outcome["k"] in ("ok", "raise") and (PROGRAMS.told or PROGRAMS.looked):
        how = {*PROGRAMS.how, *(["others"] if FILES.others else [])}
        told = sorted(PROGRAMS.told) if "thread" in how else PROGRAMS.told
        more = [f"and {len(told) - MOST_PROGRAMS} more"] if len(told) > MOST_PROGRAMS else []
        read = PROGRAMS.questions()[:MOST_PROGRAMS]
        ran = {"told": [*told[:MOST_PROGRAMS], *more], "read": read, "looked": PROGRAMS.looked[:20], "how": sorted(how),
               "given": sorted(_pieces(read) & _pieces(_callers(row, params))) if read else []}
        outcome["ran"] = {name: held for name, held in ran.items() if held}
    return outcome


def _wrote(outcome: dict, hold: str = "") -> dict:
    """The outcome, with the files the call changed, made or removed (_files.View.changed), those it needed, and, where that is asked
    for (Target.files), what it left in them (_files.View.contents), and which of these were there before ("stood")."""
    if FILES is not None and outcome["k"] in ("ok", "raise", "seq"):
        held = FILES.contents() if hold and not FILES.others else {}
        outcome.update({name: found for name, found in (("wrote", FILES.changed()), ("needs", list(FILES.needed)[:20]), ("files", held),
                                                        ("stood", FILES.stood if held else [])) if found})
        if held and hold == "adds":
            outcome["adds"] = True
    return outcome


def _said(outcome: dict, row: list, params: list) -> dict:
    """The outcome, its lacks marked with whether the caller named them: a path that isn't there is an input like any
    other, and no lack of this machine's (engine._settle)."""
    if "lacks" in outcome or Lacks.blank:
        texts = _callers(row, params)
        Lacks.settle(texts)
        if "lacks" in outcome:
            outcome["lacks"] = [[kind, name, kind not in ("kept file", "shared file", "answer") and _given(name, texts)]
                                for kind, name, *_ in outcome["lacks"]]
    return outcome


def _stayed(outcome: dict, before: tuple) -> dict:
    """The outcome of a call, with what the code asked this machine for since ``before`` (Away.times, Lacks.tick) and went
    without; or, when it reached for another machine, a record of just that: llmproof's network block, not the code,
    decided what the call did."""
    times, tick = before
    if Away.times == times or "away" in outcome:
        Lacks.ended()
        asked, unanswered = [[*key] for key, at in Lacks.asked.items() if at > tick], _unanswered()
        if (asked or unanswered) and outcome["k"] in ("ok", "raise"):
            lacks = {(kind, name) for kind, name, *_ in outcome.get("lacks", ())}
            lacks.update(key for key, at in Lacks.missed.items() if at > tick)
            if unanswered:
                lacks.add(("answer", unanswered))
                outcome.pop("law", None)
            outcome.update({"asked": sorted(asked)}, **({"lacks": [[*key] for key in sorted(lacks)]} if lacks else {}))
        return outcome
    left = {"k": "skip", "why": "it reached for another machine", "away": Away.host}
    Away.host = ""
    if "lines" in outcome:  # it did run them
        left["lines"] = outcome["lines"]
    return left


def call_with(target: Target, values: list, watchdog: Watchdog, timeout: float, trace: str | None = None,
              only=None, fault: dict | None = None, state: bool = True, keep: dict | None = None) -> dict:
    """One call on values already built: what it returned or raised, as call_once records it. With
    ``fault``, one thing goes wrong for it while it runs (see fault_patch), and "met" says whether it met that. With
    ``state`` False, what the call left in its arguments is not recorded."""
    patch: contextlib.AbstractContextManager = contextlib.nullcontext(lambda: False)
    if fault is not None:
        patch = fault_patch(fault)
    try:
        met = patch.__enter__()
    except BaseException as exc:  # the fault could not be set up: no outcome of the function's own
        return {"k": "skip", "why": f"could not make it go wrong ({fault}): {type(exc).__name__}: {_safe_str(exc)}"}
    before = Away.times, Lacks.tick
    try:
        outcome = _stayed(_call_with(target, values, watchdog, timeout, trace, only, state, keep), before)
        return dict(outcome, met=True) if met() else outcome
    finally:
        patch.__exit__(None, None, None)


def _call_with(target: Target, values: list, watchdog: Watchdog, timeout: float, trace, only,
               state: bool = True, keep: dict | None = None) -> dict:
    try:
        call, args, kwargs = target.bind(values)
    except (TypeError, ValueError) as exc:  # no tuple where *args goes, no dict where **kwargs goes
        return {"k": "skip", "why": f"the input doesn't fit its parameters: {type(exc).__name__}: {_safe_str(exc)}"}
    # The arguments a caller passes in, as they were before the call: the law that it leaves them alone (see _pure)
    found = {i: _snapshot(values[i]) for i in _passed_in(target, values)} if keep is not None and state else {}
    # And, once it is known to print, everything it could change, its own object too: is printing all it does?
    held = {i: _snapshot(v) for i, v in enumerate(values) if _mutable(v) and i not in _loose(target, values)} if target.prints and state else {}
    tracer, tick = LineTrace(trace, only) if trace else None, Lacks.tick
    way: list[str] = []  # how what the call gave was waited for (_wait_for)
    heard, real = target.prints is not None and state, sys.stdout
    watchdog.ready(timeout)
    watchdog.deadline = time.monotonic() + timeout
    if tracer is not None:
        tracer.start()
    if heard:
        sys.stdout = OUTPUT.start()
    try:
        result = call(*args, **kwargs)
        if inspect.isawaitable(result) or _streams(result):
            result = asyncio.run(_wait_for(result, way))
        if keep is not None:
            keep.update(values=values, result=result)
        out = {"k": "ok", "r": canon(result)}
        if target.returns is not inspect.Parameter.empty and not target.is_generator:
            wrong = check_type(result, _promised(target.returns, way))
            if wrong is not None:
                out["c"] = wrong
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # SystemExit too: it is behaviour worth recording
        out = _raised(exc)
        lacks = _wanting(exc, tick)
        if lacks:
            out["lacks"] = lacks
        Lacks.blank.update({name: True for name in Lacks.elsewhere if name in out["msg"]})  # "set OPENAI_API_KEY", say
    finally:
        sys.stdout = real
        if tracer is not None:
            tracer.stop()
        watchdog.deadline = None
    if way:
        out["awaits"] = way[0]
    if tracer is not None:
        out["lines"] = sorted(tracer.seen)[:500]
    if out["k"] == "ok" and state:
        loose = _loose(target, values)
        changed = {str(i): _state(v) for i, v in enumerate(values) if _mutable(v) and i not in loose}
        if changed:
            out["m"] = changed
        verdict = _pure(found, changed)
        if verdict is not None:
            out["law"] = {"pure": verdict}
    elif out["k"] == "raise" and state:  # how often it called a failing callback before it gave up: its retries
        states = {str(i): _state(v) for i, v in enumerate(values) if _mutable(v)}
        spies = {i: _only_calls(state) for i, state in states.items() if _holds_calls(state)}
        if spies:
            out["m"] = spies
    if heard and (said := OUTPUT.text()) != "":
        out["out"] = said
        if out["k"] == "ok" and _pure(held, out.get("m") or {}) == "broke":
            out["side"] = True  # it does more than print
        target.prints = True
    return out


def fit_rows(rows: list, names, params: list) -> tuple[list, dict | None]:
    """Rows planned for parameters named ``names`` (the new version's), laid out for these (the old version's): each
    value goes to the parameter of its name, and one only these have takes its default. With where each of these sits
    in ``names``, so what a call leaves in its arguments is recorded where the engine looks for it (_relabel). The rows
    as they are, and None, when the names are the same, or when one only these have has no default: then the engine
    doesn't compare the versions (engine._comparable)."""
    own = [p.name for p in params]
    if names is None or own == list(names):
        return rows, None
    at = {name: i for i, name in enumerate(names)}
    if any(p.name not in at and p.default is None for p in params):
        return rows, None
    laid = [[row[at[p.name]] if p.name in at else p.default for p in params]
            if isinstance(row, list) and len(row) == len(at) else row for row in rows]
    return laid, {i: at[p.name] for i, p in enumerate(params) if p.name in at}


_MADE_UP_ID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}|(?<![0-9a-zA-Z])[0-9a-fA-F]{16,}(?![0-9a-zA-Z])")
_DAY_FORMS = ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d", "%Y_%m_%d", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%d-%m-%Y", "%m-%d-%Y", "%b %d", "%d %b", "%B %d", "%d %B")


def of_the_moment(recipe) -> bool:
    """Whether a default is one of the moment it was made at: a time or a day near now, a number or a text that says it (``time.time()``),
    or a made-up id. The next run has another one, so a call passes the one it was seen with: left out of a test, it fails on every
    version."""
    if isinstance(recipe, list):
        return any(of_the_moment(one) for one in recipe)
    if not isinstance(recipe, dict):
        return False
    now = datetime.datetime.now()
    for kind, value in recipe.items():
        if isinstance(value, (list, dict)):
            near = of_the_moment(value)
        elif kind in ("date", "dt"):
            try:
                near = abs((datetime.datetime.fromisoformat(value).replace(tzinfo=None) - now).total_seconds()) < 172800
            except (TypeError, ValueError, OverflowError):
                near = False
        elif kind == "f" or kind == "v" and type(value) is int:
            try:
                near = any(abs(float(value) / scale - time.time()) < 172800 for scale in (1, 1e3, 1e6, 1e9))
            except (ValueError, OverflowError):
                near = False
        elif kind in ("v", "path") and isinstance(value, str) and len(value) >= 5:
            days = [now + datetime.timedelta(days=away) for away in (-1, 0, 1)]
            made_up = _MADE_UP_ID.search(value) is not None and "/" not in value and "\\" not in value  # and no folder's name
            near = made_up or any(day.strftime(form) in value for day in days for form in _DAY_FORMS)
        else:
            near = False
        if near:
            return True
    return False


@functools.lru_cache(maxsize=None)
def _own_defaults(module: str, qualname: str) -> dict:
    """What a class gives each argument that a call leaves out, by name, as text to compare a recipe with. Not one of the moment."""
    try:
        spec = describe(_resolve(module, qualname))[0]
    except Exception:
        return {}
    given = spec[2] if spec is not None and spec[0] == "class" else []
    return {name: _sort_key(default) for name, _, default in given if default is not None and not of_the_moment(default)}


def left_out(recipe):
    """A recipe that makes each object of your classes without what is at its default: ``Offer(price=3)``, and no ``seats=2``. The other
    version then gives it its own default, as it does where your code leaves it out; and it can be made there at all where the
    change adds ``seats``."""
    if isinstance(recipe, list):
        return [left_out(one) for one in recipe]
    if not isinstance(recipe, dict):
        return recipe
    if len(recipe) == 1 and isinstance(recipe.get("new"), list):
        module, name, given = recipe["new"]
        own = _own_defaults(module, name)
        return {"new": [module, name, {arg: left_out(one) for arg, one in given.items() if own.get(arg) != _sort_key(one)}]}
    return {key: left_out(one) for key, one in recipe.items()}


def _classes_made(recipe, found: dict) -> dict:
    """The defaults of each class of yours that recipes make objects of (_own_defaults), by module and name."""
    if isinstance(recipe, list):
        for one in recipe:
            _classes_made(one, found)
    elif isinstance(recipe, dict):
        if len(recipe) == 1 and isinstance(recipe.get("new"), list) and f"{recipe['new'][0]}:{recipe['new'][1]}" not in found:
            found[f"{recipe['new'][0]}:{recipe['new'][1]}"] = _own_defaults(*recipe["new"][:2])
        for one in recipe.values():
            _classes_made(one, found)
    return found


def at_defaults(rows: list, theirs: dict, params: list) -> list:
    """Rows for a version with these parameters. An argument that is at its default in the version they were planned for (``theirs``, by
    name) is one that a call leaves out: it is at the default it has here. Of ``total(prices, off=0)`` turned into ``off=1`` no input
    showed anything, as both versions were handed the 1. A default of the moment stays the one planned with."""
    moved = [(i, _sort_key(theirs[p.name]), p.default) for i, p in enumerate(params) if p.default is not None
             and theirs.get(p.name) is not None and _sort_key(theirs[p.name]) != _sort_key(p.default)
             and not (of_the_moment(theirs[p.name]) and of_the_moment(p.default))]
    if not moved:
        return rows
    laid = [list(row) if isinstance(row, list) else row for row in rows]
    for row in laid:
        for i, default, own in moved:
            if isinstance(row, list) and i < len(row) and _sort_key(row[i]) == default:
                row[i] = own
    return laid


def _relabel(outcome: dict, back: dict) -> None:
    """What a call left in its arguments, keyed by where each sits in the rows the engine planned (fit_rows)."""
    if "m" in outcome:
        moved = {str(back[int(k)]): v for k, v in outcome["m"].items() if int(k) in back}
        if moved:
            outcome["m"] = moved
        else:
            del outcome["m"]


_METHODS: dict = {}  # (class, method) -> its Target, for sequences


def _made_by(how: dict, watchdog: Watchdog, timeout: float):
    """An object that a call of your code makes, or changes: {"call": the function, as the engine knows it, "row": what it is handed, "at":
    which of these the object is in, or None for what the call gives, "way": the steps from there to it (apart.Place)}."""
    key = ("made", how["call"]["module"], how["call"]["qualname"])
    if key not in _METHODS:
        _METHODS[key] = resolve_target(importlib.import_module(key[1]), key[2])
    target, planned = _METHODS[key], {p["name"]: p["default"] for p in how["call"]["params"] if p.get("default") and not p.get("moment")}
    row, = at_defaults([how["row"]], planned, target.params)
    values = [build(one) for one in row]
    call, args, kwargs = target.bind(values)
    watchdog.ready(timeout)
    watchdog.deadline = time.monotonic() + timeout
    try:
        found = call(*args, **kwargs)
        if inspect.isawaitable(found) or _streams(found):
            found = asyncio.run(_wait_for(found, []))
        found = found if how["at"] is None else values[how["at"]]
        for step, *more in how["way"]:
            found = getattr(found, more[0]) if step == "attr" else found[build(more[0])] if step == "item" else list(found)
    finally:
        watchdog.deadline = None
    return found


def run_sequence(module, cls_name: str, sequence: dict, watchdog: Watchdog, timeout: float, defaults: dict | None = None,
                 trace: str | None = None, only=None, left: bool = False, owner: str = "") -> dict:
    """One object, then its methods called on it in turn: {"k": "seq", "steps": [each step's outcome, as
    call_once records it]}. A step that can't be made ends the sequence there; one named ".size" reads that attribute. The programs a step
    asked for are its own and those of the steps before it. ``defaults`` are those each method has in the version the steps were planned
    for (at_defaults). With ``left``, "left" is what the object holds in the end. With ``trace``, "lines" are the lines of that file
    (``only`` of these) that ran, as the object was made and in each step. ``owner`` is the module that has the class, where another has
    the code that makes the object (_made_by)."""
    _start_again()
    tracer = LineTrace(trace, only) if trace else None
    try:
        if tracer is not None:
            tracer.start()
        obj = _made_by(sequence["self"]["made"], watchdog, timeout) if "made" in sequence["self"] else build(sequence["self"])
        module = importlib.import_module(owner) if owner else module
    except BaseException as exc:  # the class's constructor rejected the input
        return {"k": "skip", "why": f"could not build the object: {type(exc).__name__}: {_safe_str(exc)}"}
    finally:
        if tracer is not None:
            tracer.stop()
    steps: list[dict] = []
    lines: set[int] = set(tracer.seen) if tracer is not None else set()
    for name, row in sequence["steps"]:
        try:
            if (cls_name, name) not in _METHODS:
                _METHODS[cls_name, name] = resolve_target(module, f"{cls_name}.{name}") if name[0] != "." else Target(
                    "property", None, [Param("self", "SELF", ("any",), True, None, cls_name)], inspect.Parameter.empty, attr=name[1:])
            row, = at_defaults([row], (defaults or {}).get(name) or {}, _METHODS[cls_name, name].params[1:])
            values = [build(r) for r in row]
        except BaseException as exc:
            steps.append({"k": "skip", "why": f"{type(exc).__name__}: {_safe_str(exc)}"})
            break
        # What a step leaves in the object shows in the steps after it; reading it after each step could change
        # it (an iterator it holds, read to its end), so the next step would find what no caller leaves.
        method = _METHODS[cls_name, name]
        given = [sequence["self"], *row]
        outcome = _ran(_said(call_with(method, [obj, *values], watchdog, timeout, trace, only, state=False), given, method.params), given,
                       method.params)
        outcome.pop("c", None)
        lines.update(outcome.pop("lines", ()))
        steps.append(outcome)
    told: dict = {"k": "seq", "steps": steps}
    if trace:
        told["lines"] = sorted(lines)
    if left and all(step["k"] in ("ok", "raise") for step in steps):
        try:
            told["left"] = canon(obj, budget=[LEFT])
        except Exception:
            pass  # it can't be read (_state)
    return _wrote(told)


LEFT = 300  # of the values an object holds, how many a run of calls says it left there: enough for what a few calls put into it


def _fills(calls: list, outcomes: list) -> bool:
    """Whether one of these calls of a method, each on an object of its own, left it another one than it was."""
    for row, outcome in zip(calls, outcomes):
        now = ((outcome or {}).get("m") or {}).get("0")
        if now is not None and _sort_key(now) != _sort_key(_state(build(row[0]))):
            return True
    return False


# ------------------------------------------------------------------ laws

LAW_INPUTS = 50  # laws are checked on a function's first inputs only: each check costs a call or two more
LAW_BREAKS = 3  # one that broke on as many is asked no more once a check of it took longer than LAW_QUICK
LAW_QUICK = 0.01
LAW_BIG = 10_000  # nor is one of CALLS_ON that broke asked of a result that holds more: total(total(1000)) loops for minutes
CALLS_ON = ("idem", "undo")  # the laws that call again with what a call returned
# Names of functions that undo each other, as (does, undoes): loads(dumps(x)) == x. Each is found as a whole word of
# a function's name (to_dict, encode_url) or, when it is long enough, at the end of one (b64encode).
_UNDO_NAMES = (("dumps", "loads"), ("encode", "decode"), ("serialize", "deserialize"), ("serialise", "deserialise"),
               ("pack", "unpack"), ("compress", "decompress"), ("quote", "unquote"), ("escape", "unescape"),
               ("encrypt", "decrypt"), ("marshal", "unmarshal"), ("stringify", "parse"), ("format", "parse"),
               ("to", "from"))


class _NotApplicable(Exception):
    """The law says nothing about this input: == can't compare the values it needs, say."""


def _passed_in(target: Target, values: list) -> list[int]:
    """The arguments a caller hands the function that it could change: mutable ones, never a method's own object."""
    first = 1 if target.kind in ("method", "property") else 0
    loose = _loose(target, values)
    return [i for i in range(first, len(values)) if _mutable(values[i]) and i not in loose and not _is_spy(values[i])]


def _loose(target: Target, values: list) -> set[int]:
    """Where *args and **kwargs sit: the function gets a tuple and a dict of its own, never the ones the call built. And each argument the
    call leaves out, whose default is the function's own."""
    return {i for i, (p, value) in enumerate(zip(target.params, values)) if p.kind in _VARIADIC or p.own is value}


def _keeps(module, qualname: str, target: Target) -> dict[str, str]:
    """What a function can leave for its next call, each as text, by what to call it: ``the default of items``, a name of its module or
    of the function around it that its code uses, or one that its class holds for every object. And under DICE, what chance is drawn from."""
    cls, _, name = qualname.rpartition(".")
    owner = getattr(module, cls, None) if cls else module
    raw = inspect.getattr_static(owner, name, None)
    func = inspect.unwrap(next((f for f in (getattr(raw, part, None) for part in ("fget", "func", "__func__")) if f is not None), raw))
    code = getattr(func, "__code__", None)
    names, codes = set(), [code]
    while codes:  # its own code, and that of the functions in it
        one = codes.pop()
        if isinstance(one, types.CodeType):
            names |= {*one.co_names}
            codes += one.co_consts
    held: dict[str, typing.Any] = {f"the default of {p.name}": p.own for p in target.params if p.own is not _NO_DEFAULT}
    held.update((n, value) for n, value in getattr(func, "__globals__", {}).items() if n in names)
    for n, cell in zip(getattr(code, "co_freevars", ()), getattr(func, "__closure__", None) or ()):
        with contextlib.suppress(ValueError):  # not filled yet
            held[n] = cell.cell_contents
    held.update((f"{cls}.{n}", value) for n, value in (vars(owner).items() if cls and owner is not None else ()) if n in names)
    dice = [_dice(value) for value in (*held.values(), random._inst, getattr(sys.modules.get("numpy.random.mtrand"), "_rand", None))]
    return {DICE: "".join(filter(None, dice)), **{
        what: _sort_key(_snapshot(value)) for what, value in held.items()
        if not (callable(value) or isinstance(value, types.ModuleType)) and _dice(value) is None}}


DICE = "the dice"


def _dice(value) -> str | None:
    """The state of what draws at random (a random.Random, a NumPy generator) as text, or None for anything else."""
    if isinstance(value, random.Random):
        return repr(value.getstate())
    bits = None if _is_spy(value) else getattr(value, "bit_generator", None) or getattr(value, "_bit_generator", None)
    state = getattr(bits, "state", None)
    return None if state is None else repr(state)


def _pure(before: dict, after: dict) -> str | None:
    """Whether a call left the arguments it was handed as it found them: "held" or "broke"; None when it was handed
    none it could change, or one whose state couldn't be read in full."""
    if not before:
        return None
    pairs = [(was, after.get(str(i), {"trunc": ""})) for i, was in before.items()]
    if any('"trunc":' in _sort_key(one) for pair in pairs for one in pair):
        return None
    return "held" if all(_as_it_was(*pair) for pair in pairs) else "broke"


def _as_it_was(was: dict, now: dict) -> bool:
    """Whether a call left a value as it found it. An attribute that an object has gained takes nothing from it, and a private one, such as
    a total its class keeps once it has worked it out, is the class's own affair."""
    (kind, val), (other, held) = *was.items(), *now.items()
    if kind == other and kind in ("l", "t", "s", "fs"):
        return len(val) == len(held) and all(map(_as_it_was, val, held))
    if kind == other == "d":
        return [key for key, _ in val] == [key for key, _ in held] and all(_as_it_was(one, two) for (_, one), (_, two) in zip(val, held))
    if kind == other and kind in ("o", "dc") and val[:2] == held[:2] and val[2] and held[2]:
        mine, theirs = ({key["v"]: one for key, one in made["d"]} if kind == "o" else made for made in (val[2], held[2]))
        return all(name in theirs and _as_it_was(one, theirs[name]) for name, one in mine.items() if not name.startswith("_"))
    return _sort_key(was) == _sort_key(now)


def _undo_names(name: str) -> list[tuple[str, bool]]:
    """(the name of a function that may undo ``name``'s function or be undone by it, whether ``name``'s is the one
    undone), most likely first."""
    found = []
    pair = re.fullmatch(r"([a-z0-9]+(?:_[a-z0-9]+)*?)_to_([a-z0-9]+(?:_[a-z0-9]+)*)", name)
    if pair:  # rgb_to_hex, undone by hex_to_rgb
        found.append((f"{pair.group(2)}_to_{pair.group(1)}", True))
    for does, undoes in _UNDO_NAMES:
        for this, that, doing in ((undoes, does, False), (does, undoes, True)):  # unescape is not also escape
            hit = re.search(rf"(?<![A-Za-z0-9]){this}(?![A-Za-z0-9])", name)
            if hit is None and len(this) > 4:
                hit = re.search(rf"(?<=[a-z0-9]){this}$", name)
            if hit:
                found.append((name[:hit.start()] + that + name[hit.end():], doing))
                break
    return found


def _takes(func, *args) -> bool:
    try:
        inspect.signature(func).bind(*args)
    except (TypeError, ValueError):
        return False
    return True


def _partner(module, cls, name: str, kind: str, own: list):
    """(what the engine is told, how to call it) for a function that undoes this one or that this one undoes, found by
    name beside it (law_plan), or None. "at" is the argument the round trip starts from."""
    for other, doing in _undo_names(name):
        if kind == "function":
            found = getattr(module, other, None)
            if own and callable(found) and not isinstance(found, type) and _takes(found, None):
                return ({"partner": other, "does": doing, "on": "module", "at": 0},
                        lambda value, row, found=found: (found, (value,)))
            continue
        raw = inspect.getattr_static(cls, other, None) if isinstance(cls, type) else None
        if isinstance(raw, (staticmethod, classmethod)) and _takes(getattr(cls, other), None):
            if kind in ("static", "classmethod") and own:  # Codec.dumps and Codec.loads
                return ({"partner": other, "does": doing, "on": "class", "at": 0},
                        lambda value, row, found=getattr(cls, other): (found, (value,)))
            if kind == "method" and doing:  # point.to_dict(), undone by Point.from_dict
                return ({"partner": other, "does": True, "on": "class", "at": 0},
                        lambda value, row, found=getattr(cls, other): (found, (value,)))
        elif inspect.isfunction(raw):
            if kind == "method" and len(own) >= 1 and _takes(raw, None, None):  # codec.encode(x) and codec.decode(s)
                return ({"partner": other, "does": doing, "on": "object", "at": 1},
                        lambda value, row: (getattr(build(row[0]), other), (value,)))
            if kind in ("static", "classmethod") and not doing and own and _takes(raw, None):  # Point.from_dict(d)
                return ({"partner": other, "does": False, "on": "self", "at": 0},
                        lambda value, row: (_own_method(value, cls, other), ()))
    return None


def _own_method(value, cls, name: str):
    if not isinstance(value, cls):
        raise _NotApplicable
    return getattr(value, name)


def law_plan(module, qualname: str, target: Target) -> dict:
    """{law: (what the engine is told about it, what checking it needs)} for the laws this function could keep. Applied
    to what it returned, it changes nothing more ("idem"); a function beside it undoes it, or it undoes one ("undo");
    two objects built alike are equal and hash alike ("alike"); two a comparison finds equal hash alike ("eqhash");
    the order of its first two arguments makes no difference ("comm"); it leaves the arguments it is handed as it
    found them ("pure", checked with the call itself).
    Each is checked input by input (check_laws). The engine reports a law the old version kept on every input it
    applied to and the new version breaks: proof of a regression that needs no word of what the code should do."""
    parts = qualname.split(".")
    cls = getattr(module, parts[0], None) if len(parts) == 2 else None
    name, kind, params = parts[-1], target.kind, target.params
    free = kind in ("function", "static", "classmethod")
    own = params[1:] if kind == "method" else params
    plan: dict = {"pure": ({}, None)}
    loose = {i for i, p in enumerate(params) if p.kind in _VARIADIC}  # *args, **kwargs: a result never takes their place
    if (kind == "method" or (free and params)) and 0 not in loose:
        plan["idem"] = ({}, None)
    partner = _partner(module, cls, name, kind, own) if kind != "init" else None
    if partner is not None and partner[0]["at"] not in loose:
        plan["undo"] = partner
        if inspect.iscoroutinefunction(getattr(module if kind == "function" else cls, partner[0]["partner"], None)):
            partner[0]["awaits"] = "run"  # as a test waits for it (render._partner)
    if (kind == "init" or (kind == "method" and name in ("__eq__", "__ne__", "__hash__"))) \
            and isinstance(cls, type) and cls.__eq__ is not object.__eq__:
        plan["alike"] = ({}, None)
        if name in ("__eq__", "__ne__") and len(params) >= 2:
            plan["eqhash"] = ({}, None)
    if free and len(params) >= 2 and params[0].spec == params[1].spec and same_role(params[0].name, params[1].name) \
            and all(p.kind in ("POSITIONAL_ONLY", "POSITIONAL_OR_KEYWORD") for p in params[:2]):
        plan["comm"] = ({}, None)
    return plan


# Names of two parameters that play the same part, either way round
_SAME_PART = {frozenset(pair) for pair in (("a", "b"), ("x", "y"), ("u", "v"), ("p", "q"), ("s", "t"),
                                           ("left", "right"), ("lhs", "rhs"), ("first", "second"), ("this", "that"),
                                           ("one", "other"), ("this", "other"))}


def same_role(first: str, second: str) -> bool:
    """Whether two parameters' names say they play the same part: a and b, x1 and x2, left and right, range_a and
    range_b. Only then can their order be a law the old code kept: price(cost, n) gives cost * n either way round,
    and still isn't meant to be called both ways (llmproof's own record of its work found that)."""
    first, second = first.strip("_").lower(), second.strip("_").lower()
    if frozenset((first, second)) in _SAME_PART:
        return True
    start = 0
    while start < min(len(first), len(second)) and first[start] == second[start]:
        start += 1
    end = 0
    while end < min(len(first), len(second)) - start and first[-1 - end] == second[-1 - end]:
        end += 1
    one, two = first[start:len(first) - end], second[start:len(second) - end]
    return bool(one and two) and ((one.isdigit() and two.isdigit()) or frozenset((one, two)) in _SAME_PART)


def _law_call(func, args, kwargs, watchdog: Watchdog, timeout: float):
    """One more call a law needs, under the time limit of any call: what it came to (_wait_for)."""
    watchdog.ready(timeout)
    watchdog.deadline = time.monotonic() + timeout
    try:
        result = func(*args, **kwargs)
        return asyncio.run(_wait_for(result, [])) if inspect.isawaitable(result) or _streams(result) else result
    finally:
        watchdog.deadline = None


def _equal(a, b) -> bool:
    """a == b, as a test asserts it. _NotApplicable when that gives no plain True or False (an array of answers)."""
    same = a == b
    if type(same) is not bool:
        raise _NotApplicable
    return same


def _alike(a, b) -> bool:
    try:
        return _equal(a, b)
    except Exception:
        return False


def _comparable(value) -> None:
    """_NotApplicable unless == compares ``value`` by what it holds: its type has an __eq__ of its own, and it equals
    itself (no NaN)."""
    if type(value).__eq__ is object.__eq__ or not _equal(value, value):
        raise _NotApplicable


def _idem(target: Target, row: list, kept: dict, law, watchdog: Watchdog, timeout: float) -> str:
    """f(f(x)) == f(x), x being its first argument (a method's own object): applied again to what it returned, with
    the rest of the arguments as before, the function changes nothing more."""
    once = kept["result"]
    if type(once) is not type(kept["values"][0]):
        raise _NotApplicable
    _comparable(once)
    call, args, kwargs = target.bind([once, *(build(r) for r in row[1:])])
    twice = _law_call(call, args, kwargs, watchdog, timeout)
    if not _equal(twice, once):
        return "broke"
    return "trivial" if _alike(once, build(row[0])) else "held"


def _undo(target: Target, row: list, kept: dict, law, watchdog: Watchdog, timeout: float) -> str:
    """g(f(x)) == x when g undoes f; when f undoes g, f(g(f(y))) == f(y): what it decodes, encoded and decoded
    again, comes back the same (a weaker law, which also holds when many inputs decode alike)."""
    (info, partner), once, at = law, kept["result"], law[0]["at"]
    if info["does"]:
        start = build(row[at])
        _comparable(start)
        if not _alike(start, build(row[at])):  # == must compare what it holds: two built alike are equal
            raise _NotApplicable
        func, args = partner(once, row)
        if not _equal(_law_call(func, args, {}, watchdog, timeout), start):
            return "broke"
        return "trivial" if _alike(once, start) else "held"
    _comparable(once)
    func, args = partner(once, row)
    values = [build(r) for r in row]
    if target.kind == "method":
        values[0] = kept["values"][0]  # the same object, as the test calls it again
    values[at] = _law_call(func, args, {}, watchdog, timeout)
    call, args, kwargs = target.bind(values)
    if not _equal(_law_call(call, args, kwargs, watchdog, timeout), once):
        return "broke"
    return "trivial" if _alike(once, build(row[at])) else "held"


def _copies(target: Target, row: list, kept: dict, law, watchdog: Watchdog, timeout: float) -> str:
    """a == b and hash(a) == hash(b) for two objects built alike."""
    if target.kind == "init":
        a = kept["result"]
        call, args, kwargs = target.bind([build(r) for r in row])
        b = _law_call(call, args, kwargs, watchdog, timeout)
    else:
        a, b = build(row[0]), build(row[0])
    if not _equal(a, b):
        return "broke"
    return "held" if hash(a) == hash(b) else "broke"


def _eqhash(target: Target, row: list, kept: dict, law, watchdog: Watchdog, timeout: float) -> str:
    """Two objects that compare equal hash alike: the two a comparison is given, __eq__(self, other)."""
    a, b = build(row[0]), build(row[1])
    if type(a) is not type(b):
        raise _NotApplicable
    if not _equal(a, b):
        return "trivial"
    return "held" if hash(a) == hash(b) else "broke"


def _comm(target: Target, row: list, kept: dict, law, watchdog: Watchdog, timeout: float) -> str:
    """f(a, b) == f(b, a): the order of its first two arguments makes no difference."""
    once = kept["result"]
    _comparable(once)
    call, args, kwargs = target.bind([build(row[1]), build(row[0]), *(build(r) for r in row[2:])])
    if not _equal(once, _law_call(call, args, kwargs, watchdog, timeout)):
        return "broke"
    return "trivial" if _alike(build(row[0]), build(row[1])) else "held"


_LAW_CHECKS = {"idem": _idem, "undo": _undo, "alike": _copies, "eqhash": _eqhash, "comm": _comm}


def check_laws(target: Target, row: list, kept: dict, plan: dict, watchdog: Watchdog, timeout: float,
               state: dict) -> dict:
    """Whether a call that returned kept each law of ``plan`` (law_plan) on its input: {law: "held", "trivial" (held,
    but only as nothing changed), "broke" or "raised" (an extra call it needs raised)}. A law that says nothing about
    this input is left out. state["probe"] names the law being checked, so a call that hangs is recorded against the
    law, not the function (see main)."""
    found: dict = {}
    if _unanswered():  # what the call returned came of an answer nobody gave
        return found
    for law, check in _LAW_CHECKS.items():
        if law not in plan:
            continue
        if PROGRAMS is not None:
            PROGRAMS.unknown = ""
        state["probe"], before, tick = law, Away.times, Lacks.tick
        try:
            found[law] = check(target, row, kept, plan[law], watchdog, timeout)
        except _NotApplicable:
            continue
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # SystemExit too: the law broke there, unless it was for want of something
            if not _wanting(exc, tick):
                found[law] = "raised"
        finally:
            watchdog.deadline = None
            Lacks.ended()
            if Away.times != before or _unanswered() or any(at > tick for at in Lacks.missed.values()):  # an extra call reached
                found.pop(law, None)  # for another machine, or for what this one lacks: it says nothing
    state["probe"] = None
    return found


def same(a: dict, b: dict) -> bool:
    """Whether two outcomes count as the same behaviour (used for the determinism check)."""
    if a["k"] != b["k"]:
        return False
    if a["k"] == "raise":
        return a["x"] == b["x"] and _sort_key(a.get("e")) == _sort_key(b.get("e"))
    if a["k"] == "ok":
        return _sort_key(a.get("r")) == _sort_key(b.get("r")) and _sort_key(a.get("m")) == _sort_key(b.get("m"))
    return True


# ------------------------------------------------------------------ main

def _there(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def main(job_path: str) -> None:
    # The harness's own, taken before the code it calls can have others in their places
    write, rename, go_to, pause = open, os.replace, os.chdir, time.sleep
    with open(job_path, encoding="utf-8") as fh:
        job = json.load(fh)
    result: dict[str, typing.Any] = {"targets": {}, "error": None}
    state: dict[str, typing.Any] = {"target": None, "index": None, "probe": None, "flushed": 0.0, "took": 0.0, "began": 0.0}

    def flush(tries: int = 3):
        tmp, began = job["out"] + ".tmp", time.monotonic()
        result["unset"] = dict(Lacks.unset)  # as it is now: a thread that a call left may add to it
        text = json.dumps(result)  # in one piece: json.dump takes ten times as long, 1.8 s for the most a function gives
        for left in reversed(range(tries)):
            try:
                with write(tmp, "w", encoding="utf-8") as fh:
                    fh.write(text)
                rename(tmp, job["out"])
                break
            except OSError:  # Windows refuses that while another program reads the file, a virus scanner say
                if not left:
                    raise
                pause(0.2)
        state["flushed"], state["took"] = time.monotonic(), time.monotonic() - began

    def save():
        """After a function, and before each of its calls: at most every 2 s, and for a tenth of the time, so a run isn't spent writing what
        it found. The next one makes up for one that fails."""
        if time.monotonic() - state["flushed"] > max(2.0, 10 * state["took"]):
            watchdog.rest()  # no call runs, so nothing is to be ended
            with contextlib.suppress(OSError):
                flush(1)

    def on_timeout():
        name, index = state["target"], state["index"]
        if name is not None:
            entry = result["targets"][name]
            if state["probe"]:  # a law's extra call hung, after the call itself was recorded
                entry["outcomes"][index].setdefault("law", {})[state["probe"]] = "timeout"
            else:
                entry["outcomes"][index] = {"k": "timeout"}
            entry["stopped_at"], entry["spent"] = index, time.monotonic() - state["began"]
        result["stopped"] = True  # ended where it says: the engine resumes after that call (see engine._harness)
        flush()

    if job.get("no_network", True):
        block_network()
    limit_memory(int(job.get("memory_mb") or 0))
    limit_processes()
    sys.dont_write_bytecode = True
    MAKERS.update(job.get("makers") or {})
    READS.update(job.get("reads") or {})
    go_to(job["sandbox"])
    for path in reversed(job["paths"]):
        sys.path.insert(0, path)
    if job.get("find") is not None:  # which of these this Python has: none of them is imported (see absent.py)
        result["found"] = [name for name in job["find"] if _there(name)]
        flush()
        return
    override = job.get("override")
    if override:
        install_override(job["module"], override["file"], override["replacement"])
    for swap in job.get("overrides") or []:  # several modules at once: the old version, in place
        install_override(swap["module"], swap["file"], swap["replacement"])
    # Where faulthandler writes the stack of a call it ends (see Watchdog), open until the process ends.
    stuck = open(job["stuck"], "w", encoding="utf-8") if job.get("stuck") else None
    keep_the_timer()
    position = Position(job.get("at"))
    watchdog = Watchdog(on_timeout, stuck)
    watchdog.start()
    if job.get("home"):
        watch_the_machine(job["home"], job["module"].rpartition(".")[2] + ".py")
    Lacks.loading = True
    if FILES is not None:
        FILES.loading = True
    try:
        if job.get("compile"):  # a script: read and compiled, never run (see engine._import_modules)
            spec = importlib.util.find_spec(job["module"])
            loader = spec.loader if spec is not None else None
            if not isinstance(loader, importlib.abc.InspectLoader):
                raise ModuleNotFoundError(f"No module named {job['module']!r}")
            loader.get_code(job["module"])
        else:
            module = importlib.import_module(job["module"])
    except BaseException as exc:  # includes SystemExit from module-level code
        result["error"] = {"kind": "import", **_not_loaded(exc)}
        Lacks.settle(set())
        flush()
        return
    Lacks.loading = False
    Lacks.ended()
    Lacks.settle(set())
    if FILES is not None:
        FILES.settle()
    result["loaded"] = [*([*key] for key in Lacks.asked), *_reached()]
    result["unsaid"] = _unanswered()  # the program whose answer the module looked at as it loaded, which nobody gave
    # Saved now, and after each function: a run that ends on its own (out of memory, or ended by the system or by the
    # code it calls) keeps what it found, and the engine knows the module imported (see engine._harness)
    result["imported"] = True
    flush()
    for number, spec in enumerate(job["targets"]):
        position.set(number, -1)  # setting up its calls: a run that ends now ends outside any call
        name = spec.get("key") or spec["qualname"]  # a key lets one job hold several plans for a function
        if "pick" in spec:  # a switched module: one process tries several planted bugs in turn
            pick_bug(module, spec["pick"])
        # Each function runs in an empty folder of its own, for what a library written in C writes where it runs without
        # asking Python: a file one function writes (a session, a cache) must not change what the next one reads.
        here = os.path.join(job["sandbox"], f"f{number}")
        os.makedirs(here, exist_ok=True)
        go_to(here)
        entry: dict[str, typing.Any] = {"status": "ran", "inputs": [], "outcomes": [], "params": []}
        result["targets"][name] = entry
        if spec.get("sequence"):  # a class's methods called in turn on one object (run_sequence)
            inputs = spec.get("inputs") or []
            entry.update(kind="sequence", inputs=inputs, outcomes=[None] * len(inputs))
            state["began"] = time.monotonic()
            stop_at = state["began"] + spec.get("budget", 20.0)
            for i in spec.get("skip") or ():  # it never ended in an earlier run
                entry["outcomes"][i] = {"k": "timeout"}
            for i in to_try({**spec, "skip": [], "leave": [*(spec.get("leave") or ()), *(spec.get("skip") or ())]}, inputs):
                if time.monotonic() > stop_at:
                    entry["stopped_at"], entry["budget_hit"] = i, True
                    break
                save()
                state["target"], state["index"] = name, i
                position.set(number, i)
                watchdog.ready(spec.get("call_timeout", 2.0))
                entry["outcomes"][i] = run_sequence(
                    module, spec["qualname"], inputs[i], watchdog, spec.get("call_timeout", 2.0), spec.get("defaults"),
                    getattr(module, "__file__", None) if spec.get("trace_lines") else None, spec.get("trace_lines"), bool(spec.get("left")),
                    spec.get("owner", ""))
            state["target"] = None
            watchdog.rest()
            save()
            continue
        try:
            target = resolve_target(module, spec["qualname"])
        except _Skip as exc:
            entry.update(status="skipped", reason=str(exc))
            continue
        except Exception as exc:
            entry.update(status="skipped", reason=f"{type(exc).__name__}: {_safe_str(exc)}")
            continue
        for p in target.params:  # what the old version's code does with it, where this version's says nothing
            kind = (spec.get("used_as") or {}).get(p.name)
            if kind in _USED_AS and not p.declared and not p.inferred and p.default is None and p.kind != "SELF":
                p.spec, p.inferred = _USED_AS[kind], True
        if spec.get("watch") is not None:  # no inputs yet: what does its code read of the parameters that say little?
            entry["shapes"] = watch_reads(target, watchdog, spec.get("call_timeout", 2.0), spec["watch"])
            watchdog.rest()
            save()
            continue
        for p in target.params:
            seen = (spec.get("shapes") or {}).get(p.name)
            if seen is not None and (_guess(p) or _vague(p.spec)):
                known, p.spec = p.spec, refine(p.spec, seen, _guess(p))
                p.seen = p.spec != known
        entry["kind"] = target.kind
        entry["forwards"] = forwards_arguments(module, spec["qualname"])
        entry["params"] = [p.meta() for p in target.params]
        entry["declared"] = all(p.declared for p in target.params)
        entry["returns"] = _annotation_text(target.returns)
        laws: dict = {}
        if spec.get("laws"):  # True, or the laws to check (a finding's input, made simpler)
            laws = law_plan(module, spec["qualname"], target)
            if isinstance(spec["laws"], list):
                laws = {law: plan for law, plan in laws.items() if law in spec["laws"]}
            entry["laws"] = {law: info for law, (info, _) in laws.items()}
        inputs = spec.get("inputs")
        back = None  # where each of this version's parameters sits in the inputs given, when they're laid out otherwise
        if inputs is None:
            inputs = plan(target.params, spec.get("examples", 200), Gen(job.get("seed", 0), _said_as_values(spec)),
                          spec.get("seeds"), spec.get("replay"))
            if target.kind == "method" and target.attr in _COMPARISONS and len(target.params) >= 2 \
                    and target.params[1].spec == target.params[0].spec:
                inputs = twin_rows(inputs)
            calls = inputs = _dedupe([left_out(row) for row in inputs])
        else:
            if spec.get("search_given"):  # the calls your tests make: what these pass is what the class gives, too
                inputs = [left_out(row) for row in inputs]
            own = {p.name for p in target.params}  # a parameter that the other version calls otherwise is this one's, at its place
            called = {new: old for new, old in (spec.get("renamed") or {}).items() if new not in own}
            calls, back = fit_rows(inputs, [called.get(name, name) for name in spec["names"]] if spec.get("names") else None, target.params)
            calls = at_defaults(calls, {called.get(name, name): default for name, default in (spec.get("defaults") or {}).items()}, target.params)
        entry["inputs"] = inputs
        entry["outcomes"] = [None] * len(inputs)
        entry["made"] = {name: own for name, own in _classes_made(inputs, {}).items() if own}
        target.prints = False if spec.get("prints", True) else None
        target.files = spec.get("files", "all")
        repeat = spec.get("repeat", 0)
        timeout = spec.get("call_timeout", 2.0)
        # trace: every line of the module's file each call runs (for a finding's suspect line); trace_lines:
        # which of those lines (the changed ones), so each planted bug is replayed only where it can show
        trace = getattr(module, "__file__", None) if spec.get("trace") or spec.get("trace_lines") else None
        only = spec.get("trace_lines")
        state["began"] = time.monotonic()
        stop_at = state["began"] + spec.get("budget", 20.0)
        laws_until = state["began"] + spec.get("budget", 20.0) / 2  # the calls laws add never take the whole budget
        broke: collections.Counter = collections.Counter()  # law -> on how many inputs it broke
        slow = False  # whether a check of one took long
        for i in spec.get("skip") or ():  # it never ended in an earlier run
            entry["outcomes"][i] = {"k": "timeout"}
        for i in to_try(spec, inputs):
            if time.monotonic() > stop_at:
                entry["stopped_at"], entry["budget_hit"] = i, True
                break
            save()  # what a call that holds the interpreter takes with it is what was found since
            state["target"], state["index"] = name, i
            position.set(number, i)
            watchdog.ready(timeout)
            kept: dict | None = {} if laws and i < LAW_INPUTS and time.monotonic() < laws_until else None
            was = _keeps(module, spec["qualname"], target) if spec.get("keeps") else None
            outcome = call_once(target, calls[i], watchdog, timeout, trace, only, spec.get("fault"), keep=kept,
                                yours=bool(spec.get("search_given") or spec.get("fit")))
            if was is not None:  # what this call changed of what the next one finds
                outcome["keeps"] = [what for what, text in _keeps(module, spec["qualname"], target).items() if text != was.get(what)]
            if i < repeat and not entry.get("nondeterministic"):
                again = call_once(target, calls[i], watchdog, timeout)
                if not same(outcome, again):
                    entry["nondeterministic"] = True
                else:
                    said, then = (one.get("ran", {}).get("told") or [] for one in (outcome, again))
                    if said != then:  # only its commands (docker tag app 5f3a9c): its result is compared all the same, and how many
                        entry["varies"] = "varies" if len(said) == len(then) else "others"  # there are, where that doesn't vary
                    if outcome.get("out", "") != again.get("out", ""):  # nor is what it prints (took 0.03 s), then
                        entry["unsteady"] = True
                    if outcome.get("files") != again.get("files"):  # nor what it writes ("saved at 10:32:07")
                        entry["restless"] = True
            if back is not None:
                _relabel(outcome, back)
            entry["outcomes"][i] = outcome
            if kept and outcome["k"] == "ok":
                asked, big = time.monotonic(), max(_sizes(outcome.get("r"))) > LAW_BIG
                wanted = {law: how for law, how in laws.items() if not (big and broke[law] and law in CALLS_ON)}
                verdicts = check_laws(target, calls[i], kept, wanted, watchdog, timeout, state)
                slow = slow or time.monotonic() - asked > LAW_QUICK
                if verdicts:
                    outcome.setdefault("law", {}).update(verdicts)
                broke.update(law for law, said in (outcome.get("law") or {}).items() if said in ("broke", "raised"))
                for law in list(laws):  # "pure" is told of the call itself, at no cost
                    if broke[law] >= (1 if spec.get("first_break") else LAW_BREAKS if slow and law != "pure" else LAW_INPUTS):
                        del laws[law]
        if spec.get("fills") and target.kind in ("method", "property"):  # to be called before others, on one object (engine._steps)
            entry["fills"] = _fills(calls, entry["outcomes"])
        varies = {entry.get("varies"), spec.get("varies")} - {None}
        for outcome in entry["outcomes"] if varies else ():
            if outcome is not None and "ran" in outcome:
                outcome["ran"]["how"] = sorted({*outcome["ran"].get("how", ()), *varies})
        state["target"] = None
        watchdog.rest()
        save()
        # Changed lines no input ran: a search for inputs that do (see search), after the inputs above are saved.
        # Never in a run that resumes this function after a call that hung: it would run the same search again.
        # Or from inputs given, the calls your tests make (search_given), laid out as this version takes them.
        if spec.get("search") and spec.get("goals") and trace and not entry.get("budget_hit") and \
                (spec.get("inputs") is None or spec.get("search_given") and back is None and not spec.get("ended")) \
                and not entry.get("nondeterministic") and not spec.get("skip"):
            until = min(stop_at, time.monotonic() + spec["search"])  # past its inputs, a search that ends the run
            # (see engine._harness) costs only itself: the inputs above, saved, are kept

            def run(row, lines, at):
                if time.monotonic() > until:
                    return None
                state["target"], state["index"] = (None, None) if at is None else (name, at)
                position.set(number, len(inputs) if at is None else at)
                watchdog.ready(timeout)
                try:
                    return call_once(target, row, watchdog, timeout, trace, lines, yours=bool(spec.get("search_given")))
                finally:
                    state["target"] = None

            entry["searched"] = search(target, entry, Gen(job.get("seed", 0) + 1, spec.get("consts")), spec["goals"],
                                       spec.get("body") or [0, -1], only, run)
            watchdog.rest()
            save()
    result["done"] = True
    flush()


if __name__ == "__main__":
    main(sys.argv[1])
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # do not wait for threads the code under test may have started
elif __name__ == "__mp_main__":
    take_part()
